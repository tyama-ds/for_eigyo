"""調査: テーマを観点（小さな質問）に分け、観点ごとに文書を調べて、出典付きの報告書にまとめる。

相談は 1 つの質問に資料 8 件ほどで数十秒で答える。調査は 1 つのテーマを観点に分け、数十件の資料から事実を
集めて、数分〜十数分かけて報告書にする（バックグラウンドで進み、画面を閉じても続く）。

  依頼 ─▶ 計画（LLM 1 回）─▶ 計画の確認（人が観点を直す）─▶ 観点ごとの調査 ─▶ 執筆 ─▶ 報告書
                                                              │
       ┌──────────────────────────────────────────────────────┘
       ▼
     検索: 相談の検索のうち LLM を使わない方式（全文 BM25・埋め込み・GraphRAG の PPR）を RRF で統合
     事実の抜き出し: 上位の段落を 6 段落ずつ LLM に渡し、観点に答える事実（主張と、段落からそのまま
                     写した引用）と、まだ分からないこと・次の検索文を返させる
     引用の確認: 引用が段落の本文にあるかを文字列で確かめ、無い事実は捨てる（作り話を報告書に入れない）
     追加の検索: まだ分からないことがあり、深さの回数が残っていれば、次の検索文で上をもう一度

執筆: 観点ごとの節（LLM 1 回ずつ）と要旨（1 回）。各文に出典の印 [S1] を付けさせ、印の無い文には
「〔出典なし〕」を付ける。報告書は Markdown（要旨・観点ごとの節・資料で分からなかったこと・出典）。

LLM の呼び出しの上限: 深さ（浅い・標準・深い）ごとに設定で決める。執筆の分（観点の数＋1 回）を残して事実を
集め、残りの回数を観点に均等に割り当てる。上限で事実集めを打ち切っても、集めた事実で報告書を書く。執筆の分も
足りなければ、LLM を使わずに事実の一覧で書く。中止したときも、集めた事実で（LLM を使わずに）報告書を作る。

社外秘: 範囲に社外秘の文書が 1 件でもあれば（自動）、計画・抜き出し・執筆をすべてローカル LLM で行う。
クラウドモードでは公開文書だけを範囲にする。LLM クライアント（llm.py）も社外秘のクラウド送信を拒む。
相談を優先する: 相談が回答を書いている間は、次の呼び出しを待つ。取り込みとは LLM の枠（設定の「取り込みで
同時に送る数」）を分け合う。同時に走る調査は 1 件で、2 件目以降は順番待ちにする。
再起動したら、順番待ち・調査中だった調査を続きから進める（済んだ観点はやり直さない）。
"""
from __future__ import annotations

import json
import math
import re
import threading
import time
import traceback
import unicodedata
from collections import deque

from . import db, folders, rag
from .config import RESEARCH_DEPTHS, load_config
from .llm import LLM, LLMError
from .retrieval import load_chunks
from .textutil import as_str_list

DEPTHS: dict[str, dict] = {
    "shallow": {"label": "浅い", "aspects": 4, "chunks": 6, "followups": 0},
    "standard": {"label": "標準", "aspects": 6, "chunks": 12, "followups": 1},
    "deep": {"label": "深い", "aspects": 8, "chunks": 12, "followups": 2},
}
BATCH = 6                 # 事実の抜き出し 1 回で渡す段落の数
FOLLOW_CHUNKS = 6         # 追加の検索 1 回で確かめる段落の数
MAX_ASPECTS = 12
PER_CHUNK = 3             # 1 段落から抜き出す事実の数の上限
SECONDS_PER_CALL = {"local": 20, "cloud": 4}     # 時間の目安（1 回あたり）
FORMS = {"overview": {"label": "概要", "desc": "要旨と観点ごとの節"}}
STATUS_LABEL = {"planning": "計画を作成中", "plan": "計画待ち", "queued": "順番待ち", "running": "調査中",
                "done": "完了", "stopped": "中止", "failed": "失敗"}
ACTIVE = ("planning", "queued", "running")
NO_SOURCE = "〔出典なし〕"
SYSTEM_JSON = "指示された JSON だけを出力してください。"
SYSTEM_WRITE = "あなたは社内文書の調査報告書を書く担当者です。与えられた事実だけを使い、日本語で簡潔に書きます。"

PLAN_PROMPT = """[TASK:research_plan]
社内文書を調べて報告書を作ります。次の依頼を、文書で調べられる小さな質問（観点）に分けてください。

# 依頼
テーマ: {theme}
目的: {purpose}
報告書の形: {form}（{form_desc}）

# 調べる文書（{n_docs} 件。題名と要約の冒頭）
{docs}

# 出力
次の JSON だけを出力してください。観点は {n} 個。
{{"title": "調査の題名（25 字以内）", "aspects": [{{"title": "報告書の節の見出し（15 字以内）", "question": "文書で調べる質問", "keywords": ["検索語（固有名詞・型番・専門用語）"]}}]}}
- 観点は互いに重ならないように、テーマ全体を覆うように分けます
- question は単独で意味の通る質問にします（「それ」などの代名詞を使わない）"""

EXTRACT_PROMPT = """[TASK:research_extract]
調査の観点（質問）に答える事実を、次の段落から抜き出してください。

# 調査のテーマ
{theme}

# 観点（質問）
{question}
{known}
# 段落
{passages}

# 出力
次の JSON だけを出力してください。
{{"facts": [{{"i": 1, "claim": "観点に答える事実を 1 文で（数値・日付・固有名詞は段落の表記どおり）", "quote": "根拠の文を段落からそのまま写す（言い換えない）"}}], "missing": "観点のうち、まだ分からないこと（無ければ空）", "query": "それを探すための検索文（無ければ空）"}}
- i は段落の番号です。観点に関係しない段落からは抜き出しません
- 1 段落から最大 {per_chunk} 件。quote は段落の文をそのまま写します（写せない事実は書きません）"""

SECTION_PROMPT = """[TASK:research_section]
次の事実だけを使い、調査報告書の節「{title}」の本文を書いてください。

# 調査のテーマ
{theme}

# この節で答える問い
{question}

# 事実（先頭の [S1] などが出典の番号）
{facts}

# 書き方
- 3〜8 文。経緯や一覧は箇条書きにしてもよい。見出しは付けない
- 各文の末尾に、根拠にした事実の出典番号を [S1] のように付ける（複数可）
- 事実に無いことは書かない。事実どうしが食い違うときは両方を書く"""

SUMMARY_PROMPT = """[TASK:research_summary]
次の調査報告書の各節を読み、報告書の冒頭に置く要旨を書いてください。

# テーマ
{theme}

# 各節
{sections}

# 書き方
- 3〜5 文。テーマへの答えになる要点を先に書く。見出しは付けない
- 各文の末尾に、節に付いている出典番号を [S1] のように残す
- 節に書かれていないことは書かない"""

GENERIC_ASPECTS = [
    ("概要", "{t}の概要は？"), ("経緯", "{t}の経緯（いつ何があったか）は？"),
    ("関係する人・組織", "{t}に関わる人・組織は？"), ("数値・実績", "{t}に関する数値や実績は？"),
    ("課題・問題点", "{t}の課題・問題点は？"), ("決定事項・今後", "{t}について決まったこと・今後の予定は？"),
    ("対応・対策", "{t}への対応・対策は？"), ("その他", "{t}について他に分かることは？"),
]


class Stopped(Exception):
    """中止された。"""


class Skipped(Exception):
    """この観点を飛ばすよう指示された。"""


class Budget(Exception):
    """LLM の呼び出し回数の上限に達した。"""


# ---------------------------------------------------------------- 上限と目安

def budget_for(cfg: dict, depth: str) -> int:
    depth = depth if depth in DEPTHS else "standard"
    return int(cfg.get("research", {}).get(f"calls_{depth}") or 26)


def calls_needed(depth: str, n_aspects: int) -> int:
    """深さと観点の数から、上限に当たらないときの呼び出し回数（計画 1・抜き出し・追加の検索・節・要旨 1）。"""
    d = DEPTHS[depth]
    return 1 + n_aspects * (math.ceil(d["chunks"] / BATCH) + d["followups"]) + n_aspects + 1


def depth_catalog(cfg: dict) -> list[dict]:
    out = []
    for key in RESEARCH_DEPTHS:
        d = DEPTHS[key]
        calls = budget_for(cfg, key)
        out.append({"id": key, "label": d["label"], "aspects": d["aspects"], "chunks": d["chunks"],
                    "followups": d["followups"], "calls": calls,
                    "minutes": {p: max(1, round(calls * s / 60)) for p, s in SECONDS_PER_CALL.items()}})
    return out


# ---------------------------------------------------------------- 保存

JSON_FIELDS = {"scope": {}, "plan": {}, "sources": [], "stats": {}, "warnings": []}


def _row(r) -> dict:
    d = dict(r)
    for key, empty in JSON_FIELDS.items():
        try:
            d[key] = json.loads(d.get(key) or json.dumps(empty))
        except ValueError:
            d[key] = type(empty)()
    d["auto_start"] = bool(d.get("auto_start"))
    d["status_label"] = STATUS_LABEL.get(d["status"], d["status"])
    return d


def get(rid: str) -> dict | None:
    r = db.one("SELECT * FROM research WHERE id=?", (rid,))
    return _row(r) if r else None


def update(rid: str, **fields) -> None:
    for key in JSON_FIELDS:
        if key in fields and not isinstance(fields[key], str):
            fields[key] = json.dumps(fields[key], ensure_ascii=False)
    if "auto_start" in fields:
        fields["auto_start"] = int(bool(fields["auto_start"]))
    fields["updated_at"] = db.now()
    cols = ", ".join(f"{k}=?" for k in fields)
    db.write(f"UPDATE research SET {cols} WHERE id=?", (*fields.values(), rid))


def log(rid: str, stage: str, text: str) -> None:
    db.write("INSERT INTO research_log(research_id,at,stage,text) VALUES(?,?,?,?)",
             (rid, db.now(), stage, text[:500]))


def logs(rid: str, limit: int = 300) -> list[dict]:
    rows = db.query("SELECT at,stage,text FROM research_log WHERE research_id=? ORDER BY at, rowid", (rid,))
    return [dict(r) for r in rows][-limit:]


def facts_of(rid: str, *, verified: bool | None = True) -> list[dict]:
    sql = "SELECT * FROM research_facts WHERE research_id=?"
    if verified is not None:
        sql += f" AND verified={1 if verified else 0}"
    out = []
    for r in db.query(sql + " ORDER BY created_at, rowid", (rid,)):
        d = dict(r)
        try:
            d["why"] = json.loads(d["why"] or "{}")
        except ValueError:
            d["why"] = {}
        d["verified"] = bool(d["verified"])
        out.append(d)
    return out


def patch_aspect(rid: str, aid: str, **fields) -> dict | None:
    """計画の観点 1 件を書き換える（画面の「飛ばす」と調査の進み具合が同時に書いても消し合わない）。"""
    with db._write_lock:
        r = get(rid)
        if not r:
            return None
        plan = r["plan"]
        for a in plan.get("aspects") or []:
            if a["id"] == aid:
                a.update(fields)
                update(rid, plan=plan)
                return a
    return None


# ---------------------------------------------------------------- 範囲・区分・LLM

def scope_docs(scope: dict, mode: str) -> tuple[set[str], dict[str, str]]:
    """範囲（フォルダ・文書）とモードから調べる文書。クラウドモードでは公開文書だけ。"""
    return rag.allowed_docs({"scope": scope}, mode)


def data_sensitivity(allowed: set[str], doc_sens: dict[str, str]) -> str:
    return "internal" if any(doc_sens.get(d) != "public" for d in allowed) else "public"


def choose_profile(llm: LLM, mode: str, sens: str) -> str | None:
    """社外秘を含む・ローカルのみ → ローカル。クラウド → クラウド。自動で公開のみ → クラウド（無ければローカル）。"""
    if sens != "public" or mode == "local":
        return "local" if llm.ready("local") else None
    if mode == "cloud":
        return "cloud" if llm.ready("cloud") else None
    for name in ("cloud", "local"):
        if llm.ready(name):
            return name
    return None


def no_llm_reason(llm: LLM, mode: str, sens: str) -> str:
    if (sens != "public" or mode == "local") and llm.ready("cloud"):
        return "範囲に社外秘の文書があるためローカル LLM が必要ですが、未設定です（設定タブ）"
    return "LLM が未設定です（設定タブで接続先を登録してください）"


def _wait_for_chat(check) -> None:
    """相談が回答を書いている間は、次の呼び出しを待つ（取り込みと同じく最大 CHAT_WAIT_MAX 秒）。"""
    from .indexer import CHAT_WAIT_MAX, INDEXER
    start = time.time()
    while INDEXER.chat_active > 0 and time.time() - start < CHAT_WAIT_MAX:
        check()
        time.sleep(0.5)


class Caller:
    """調査の LLM 呼び出し: 回数を数えて上限を守り、相談を優先し、取り込みと LLM の枠を分け合い、
    待てば通るエラーはやり直す（取り込みの Patient と同じ）。"""

    def __init__(self, rid: str, cfg: dict, prof: str, budget: int, used: int, check):
        from .indexer import Patient, llm_slots
        self.rid = rid
        self.prof = prof
        self.budget = int(budget)
        self.used = int(used)
        self.check = check
        self.llm = LLM(cfg)
        base = float(cfg["profiles"][prof].get("timeout") or 180)
        self.patient = Patient(self.llm, base, check=check, slots=llm_slots(cfg, prof), priority=1)

    @property
    def left(self) -> int:
        return self.budget - self.used

    def _before(self) -> None:
        self.check()
        if self.used >= self.budget:
            raise Budget()
        _wait_for_chat(self.check)
        self.used += 1
        update(self.rid, calls=self.used)

    def json(self, prompt: str, *, sensitivity: str, max_tokens: int = 2048):
        self._before()
        return self.patient.chat_json(self.prof, prompt, sensitivity=sensitivity, system=SYSTEM_JSON,
                                      max_tokens=max_tokens, purpose="grade")

    def text(self, prompt: str, *, sensitivity: str, max_tokens: int | None = None) -> str:
        self._before()
        return self.patient.chat(self.prof, prompt, sensitivity=sensitivity, system=SYSTEM_WRITE,
                                 max_tokens=max_tokens, purpose="answer")


# ---------------------------------------------------------------- 依頼・計画

def _clean_aspect(a: dict, n: int, used_ids: set[str]) -> dict | None:
    question = str(a.get("question") or "").strip()[:300]
    title = str(a.get("title") or "").strip()[:40]
    if not question and title:
        question = title
    if not question:
        return None
    aid = str(a.get("id") or "")
    if not re.fullmatch(r"a\d{1,3}", aid) or aid in used_ids:
        aid = next(f"a{i}" for i in range(1, 1000) if f"a{i}" not in used_ids)
    used_ids.add(aid)
    return {"id": aid, "title": title or question[:20], "question": question,
            "keywords": as_str_list(a.get("keywords") or [], limit=6, maxlen=40),
            "status": "waiting", "skip": False}


def clean_aspects(items, limit: int = MAX_ASPECTS) -> list[dict]:
    out: list[dict] = []
    used: set[str] = set()
    for a in items if isinstance(items, list) else []:
        if isinstance(a, dict):
            c = _clean_aspect(a, len(out), used)
            if c:
                out.append(c)
        if len(out) >= limit:
            break
    return out


def generic_aspects(theme: str, n: int) -> list[dict]:
    t = theme.strip()[:60]
    return clean_aspects([{"title": title, "question": q.format(t=t), "keywords": []}
                          for title, q in GENERIC_ASPECTS[:n]])


def create(body: dict) -> dict:
    """依頼を受けて登録し、計画を作り始める（裏で LLM 1 回）。"""
    cfg = load_config()
    theme = str(body.get("theme") or "").strip()[:1000]
    if not theme:
        raise ValueError("テーマを入れてください")
    depth = body.get("depth") if body.get("depth") in DEPTHS else cfg["research"].get("depth", "standard")
    mode = body.get("mode") if body.get("mode") in ("auto", "local", "cloud") else cfg["policy"]["chat_mode"]
    form = body.get("form") if body.get("form") in FORMS else "overview"
    scope = folders.clean_scope(body.get("scope") if isinstance(body.get("scope"), dict) else {})
    allowed, doc_sens = scope_docs(scope, mode)
    if not allowed:
        raise ValueError("範囲に調べられる文書がありません（文書を取り込むか、範囲・モードを見直してください）")
    rid = db.new_id("r")
    t = db.now()
    db.write("INSERT INTO research(id,title,theme,purpose,scope,form,depth,mode,status,budget,sensitivity,"
             "auto_start,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (rid, theme.replace("\n", " ")[:40], theme, str(body.get("purpose") or "").strip()[:300],
              json.dumps(scope, ensure_ascii=False), form, depth, mode, "planning", budget_for(cfg, depth),
              data_sensitivity(allowed, doc_sens), int(bool(body.get("auto_start"))), t, t))
    log(rid, "依頼", f"テーマ「{theme[:80]}」・{DEPTHS[depth]['label']}・範囲 {len(allowed)} 文書")
    _start_planning(rid)
    return get(rid)


def _start_planning(rid: str) -> None:
    def job():
        try:
            make_plan(rid)
        except Exception as e:  # noqa: BLE001 - 計画の失敗は画面に出す
            traceback.print_exc()
            update(rid, status="failed", error=f"計画の作成で内部エラー: {e}")
        finally:
            db.close()
    threading.Thread(target=job, name=f"docvault-research-plan-{rid}", daemon=True).start()


def _doc_lines(allowed: set[str], limit: int = 40) -> tuple[str, int]:
    docs = [d for d in db.list_docs() if d["id"] in allowed]
    lines = []
    for d in docs[:limit]:
        s = (d.get("summary") or "").replace("\n", " ")[:120]
        lines.append(f"- {d['title'][:60]}" + (f"（{d['folder']}）" if d.get("folder") else "") + (f": {s}" if s else ""))
    if len(docs) > limit:
        lines.append(f"- ほか {len(docs) - limit} 件")
    return "\n".join(lines), len(docs)


def make_plan(rid: str) -> None:
    r = get(rid)
    if not r or r["status"] != "planning":
        return
    cfg = load_config()
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens)
    llm = LLM(cfg)
    prof = choose_profile(llm, r["mode"], sens)
    n = DEPTHS[r["depth"]]["aspects"]
    warnings: list[str] = []
    title, aspects, calls = "", [], 0
    if not allowed:
        update(rid, status="failed", error="範囲に調べられる文書がありません")
        return
    if prof:
        docs, n_docs = _doc_lines(allowed)
        form = FORMS[r["form"]]
        prompt = PLAN_PROMPT.format(theme=r["theme"], purpose=r["purpose"] or "（指定なし）", form=form["label"],
                                    form_desc=form["desc"], n_docs=n_docs, docs=docs, n=n)
        caller = Caller(rid, cfg, prof, max(1, r["budget"]), 0, lambda: None)
        try:
            data, info = caller.json(prompt, sensitivity=sens)
            calls = caller.used
            if isinstance(data, dict):
                title = str(data.get("title") or "").strip()[:40]
                aspects = clean_aspects(data.get("aspects"), limit=min(MAX_ASPECTS, n + 2))
            if not aspects:
                warnings.append("LLM の計画を読み取れなかったため、決まった観点で計画しました"
                                + (f"（{info.get('reason')}）" if isinstance(info, dict) and info.get("reason") else ""))
        except LLMError as e:
            calls = caller.used
            warnings.append(f"計画の作成に LLM を使えなかったため、決まった観点で計画しました: {e}")
    else:
        warnings.append(no_llm_reason(llm, r["mode"], sens))
    if not aspects:
        aspects = generic_aspects(r["theme"], n)
    cur = get(rid)
    if not cur or cur["status"] != "planning":          # 計画の作成中に中止・削除された
        return
    update(rid, title=title or r["title"], plan={"aspects": aspects}, calls=calls, sensitivity=sens,
           profile=prof or "", status="plan", warnings=warnings)
    log(rid, "計画", f"観点 {len(aspects)} 件（{'LLM が提案' if title or calls else '決まった観点'}）")
    if r["auto_start"]:
        start(rid)


def edit_plan(rid: str, body: dict) -> dict:
    """計画を直す（計画待ちのとき）。調査中・順番待ちのときは「この観点を飛ばす」だけ受け付ける。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    skip = body.get("skip")
    if skip:
        ids = [skip] if isinstance(skip, str) else [str(x) for x in skip] if isinstance(skip, list) else []
        if r["status"] not in ("plan", "queued", "running"):
            raise ValueError("終わった調査の観点は飛ばせません")
        for aid in ids:
            a = patch_aspect(rid, aid, skip=True)
            if a:
                log(rid, "指示", f"観点「{a['title']}」を飛ばす")
        return get(rid)
    if r["status"] != "plan":
        raise ValueError("計画を直せるのは、調査を始める前（計画待ち）だけです")
    fields: dict = {}
    if "aspects" in body:
        aspects = clean_aspects(body.get("aspects"))
        if not aspects:
            raise ValueError("観点を 1 つ以上入れてください")
        fields["plan"] = {"aspects": aspects}
    if isinstance(body.get("title"), str) and body["title"].strip():
        fields["title"] = body["title"].strip()[:60]
    if body.get("depth") in DEPTHS:
        fields["depth"] = body["depth"]
        fields["budget"] = budget_for(load_config(), body["depth"])
    if fields:
        update(rid, **fields)
    return get(rid)


def start(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] != "plan":
        raise ValueError(f"この調査は始められません（{r['status_label']}）")
    cfg = load_config()
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens)
    llm = LLM(cfg)
    if not choose_profile(llm, r["mode"], sens):
        raise ValueError(no_llm_reason(llm, r["mode"], sens))
    if not [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]:
        raise ValueError("調べる観点がありません")
    update(rid, status="queued", queued_at=db.now(), budget=budget_for(cfg, r["depth"]), error="")
    log(rid, "開始", "順番待ちに入れました" if RUNNER.busy() else "調査を始めます")
    RUNNER.enqueue(rid)
    return get(rid)


def stop(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] == "running":
        RUNNER.request_stop(rid)
        log(rid, "指示", "中止（集めた事実で報告書を作ります）")
    elif r["status"] in ("queued", "planning", "plan"):
        RUNNER.dequeue(rid)
        if r["status"] == "queued" and facts_of(rid):
            write_report(rid, None, stopped=True)        # 再起動の後に順番待ちだった調査
        update(rid, status="stopped", finished_at=db.now())
        log(rid, "中止", "調査を中止しました")
    else:
        raise ValueError("終わった調査は止められません")
    return get(rid)


def delete(rid: str) -> None:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] in ("queued", "running"):
        raise ValueError("調査中・順番待ちの調査は削除できません（先に中止してください）")
    db.write_many([("DELETE FROM research_facts WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_log WHERE research_id=?", (rid,)),
                   ("DELETE FROM research WHERE id=?", (rid,))])


# ---------------------------------------------------------------- 検索・事実の抜き出し・引用の確認

_QUOTE_STRIP = re.compile(r"[\s「」『』\"'“”‘’（）()、。，．,.・:：;；!！?？]")


def _norm(s: str) -> str:
    return _QUOTE_STRIP.sub("", unicodedata.normalize("NFKC", s or "")).lower()


def quote_in(quote: str, text: str) -> bool:
    """引用が段落の本文にそのままあるか（空白・句読点・全角半角の違いは無視。「…」で省いた引用は順に探す）。"""
    parts = [_norm(p) for p in re.split(r"…+|\.\.\.+|（中略）", quote or "")]
    parts = [p for p in parts if p]
    if not parts or sum(len(p) for p in parts) < 4:
        return False
    body = _norm(text)
    pos = 0
    for p in parts:
        i = body.find(p, pos)
        if i < 0:
            return False
        pos = i + len(p)
    return True


def _passages(chunks: list[dict], limit: int = 1200) -> str:
    return "\n\n".join(f"[{i}] （文書「{c['doc_title']}」{c.get('locator') or ''}）{c['text'][:limit]}"
                       for i, c in enumerate(chunks, 1))


def _search_ctx(r: dict, cfg: dict, sens: str) -> rag.Ctx:
    """相談の検索のうち LLM を使わない方式（全文・埋め込み・GraphRAG の PPR）で探す文脈。
    社外秘を含む調査では、観点の文をクラウドの埋め込みにも送らない。"""
    cfg = dict(cfg, rag=dict(cfg["rag"], top_k=max(8, int(cfg["rag"]["top_k"]))))
    chat = {"mode": r["mode"], "scope": r["scope"], "strategy": "fast", "touched_internal": sens != "public"}
    ctx = rag.Ctx(chat, cfg)
    ctx.touched = sens != "public"
    return ctx


def _search(ctx: rag.Ctx, question: str, keywords: list[str], allowed, doc_sens) -> dict:
    plan = {"standalone": question, "keywords": list(keywords)[:6], "entities": [], "type": "relation"}
    return rag.retrieve(ctx, plan, allowed, doc_sens)


def _extract(caller: Caller, r: dict, a: dict, chunks: list[dict], known: list[str], follow: bool) -> dict:
    sens = "internal" if any(c["sensitivity"] != "public" for c in chunks) else "public"
    known_block = ""
    if known:
        known_block = "\n# これまでに分かったこと\n" + "\n".join(f"- {k[:160]}" for k in known[-12:]) + "\n"
    if follow:
        known_block += "（追加の検索の結果です）\n"
    prompt = EXTRACT_PROMPT.format(theme=r["theme"], question=a["question"], known=known_block,
                                   passages=_passages(chunks), per_chunk=PER_CHUNK)
    out = {"facts": [], "missing": "", "query": "", "error": ""}
    try:
        data, info = caller.json(prompt, sensitivity=sens)
    except LLMError as e:
        out["error"] = str(e)
        return out
    if not isinstance(data, dict):
        out["error"] = (info or {}).get("reason") or "結果（JSON）を読み取れませんでした"
        return out
    per: dict[int, int] = {}
    rows = data.get("facts") if isinstance(data.get("facts"), list) else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("i")) - 1
        except (TypeError, ValueError):
            continue
        claim = str(row.get("claim") or "").strip()[:300]
        quote = str(row.get("quote") or "").strip().strip("「」")[:500]
        if not (0 <= i < len(chunks)) or not claim or per.get(i, 0) >= PER_CHUNK:
            continue
        per[i] = per.get(i, 0) + 1
        out["facts"].append({"chunk": chunks[i], "claim": claim, "quote": quote,
                             "verified": quote_in(quote, chunks[i]["text"])})
    out["missing"] = str(data.get("missing") or "").strip()[:300]
    out["query"] = str(data.get("query") or "").strip()[:200]
    return out


def _save_facts(rid: str, aid: str, got: dict, rank: dict[str, int], why: dict, round_: int) -> tuple[int, int]:
    rows = []
    kept = dropped = 0
    t = db.now()
    for f in got["facts"]:
        ch = f["chunk"]
        if f["verified"]:
            kept += 1
        else:
            dropped += 1
        rows.append((db.new_id("f"), rid, aid, f["claim"], f["quote"], ch["id"], ch["doc_id"],
                     round(1.0 / (1 + rank.get(ch["id"], 50)), 4), round_, int(f["verified"]),
                     json.dumps(why.get(ch["id"]) or {}, ensure_ascii=False), t))
    if rows:
        db.executemany("INSERT INTO research_facts(id,research_id,aspect,claim,quote,chunk_id,doc_id,score,round,"
                       "verified,why,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return kept, dropped


def research_aspect(rid: str, r: dict, a: dict, ctx, allowed, doc_sens, caller: Caller, allowance: int,
                    log_fn=log) -> dict:
    """1 つの観点を調べる: 検索 → 事実の抜き出し（6 段落ずつ）→ 引用の確認 → 追加の検索。
    allowance はこの観点に使ってよい呼び出しの回数。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    db.write("DELETE FROM research_facts WHERE research_id=? AND aspect=?", (rid, a["id"]))   # 途中から再開したとき
    res = {"facts": 0, "dropped": 0, "chunks": 0, "calls": 0, "missing": "", "cut": False, "rounds": 0}
    known: list[str] = []
    tested: set[str] = set()
    ev = _search(ctx, a["question"], a.get("keywords") or [], allowed, doc_sens)
    cands = ev["passages"][:depth["chunks"]]
    rank = {p["id"]: i for i, p in enumerate(ev["passages"])}
    why = dict(ev.get("why") or {})
    log_fn(rid, "検索", f"「{a['title']}」: 段落 {len(cands)} 件（{' + '.join(ev.get('via') or []) or '該当なし'}）")
    next_q = ""

    def run_batch(batch: list[dict], round_: int, follow: bool) -> dict:
        got = _extract(caller, r, a, batch, known, follow)
        res["calls"] += 1
        tested.update(c["id"] for c in batch)
        kept, dropped = _save_facts(rid, a["id"], got, rank, why, round_)
        res["facts"] += kept
        res["dropped"] += dropped
        known.extend(f["claim"] for f in got["facts"] if f["verified"])
        msg = f"「{a['title']}」: 段落 {len(batch)} 件から事実 {kept} 件"
        if dropped:
            msg += f"（引用を本文で確かめられなかった {dropped} 件は捨てた）"
        if got["error"]:
            msg += f"・読み取れなかった: {got['error'][:80]}"
        log_fn(rid, "追加の検索" if follow else "抜き出し", msg)
        patch_aspect(rid, a["id"], facts=res["facts"], chunks=len(tested), calls=res["calls"])
        return got

    for i in range(0, len(cands), BATCH):
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        got = run_batch(cands[i:i + BATCH], 0, False)
        if got["missing"] or got["query"]:
            res["missing"], next_q = got["missing"], got["query"]
        elif not got["error"]:
            res["missing"], next_q = "", ""
    for n in range(depth["followups"]):
        if not next_q:
            break
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        ev2 = _search(ctx, next_q, [], allowed, doc_sens)
        for j, p in enumerate(ev2["passages"]):
            rank.setdefault(p["id"], len(rank) + j)
        for cid, w in (ev2.get("why") or {}).items():
            why.setdefault(cid, dict(w, followup=next_q[:80]))
        new = [p for p in ev2["passages"] if p["id"] not in tested][:FOLLOW_CHUNKS]
        if not new:
            log_fn(rid, "追加の検索", f"「{a['title']}」: 「{next_q[:40]}」で新しい段落は見つかりませんでした")
            break
        log_fn(rid, "追加の検索", f"「{a['title']}」: まだ分からないこと「{res['missing'][:60]}」→「{next_q[:40]}」で検索")
        prev = next_q
        got = run_batch(new, n + 1, True)
        res["rounds"] = n + 1
        res["missing"] = got["missing"] if (got["missing"] or not got["error"]) else res["missing"]
        next_q = got["query"] if got["query"] and got["query"] != prev else ""
    res["chunks"] = len(tested)
    return res


# ---------------------------------------------------------------- 執筆

_REF_LIST = re.compile(r"\[(S\d+(?:\s*[,、，]\s*S?\d+)+)\]")
_SENT = re.compile(r"[^。！？!?]*[。！？!?](?:\s*\[S\d+\])*|[^。！？!?]+$")


def clean_refs(text: str, valid: set[str]) -> str:
    """[S1, S2] → [S1][S2]。存在しない出典番号は消す。"""
    def split(m):
        refs = [x.strip() for x in re.split(r"[,、，]", m.group(1))]
        return "".join(f"[{x if x.startswith('S') else 'S' + x}]" for x in refs)
    text = _REF_LIST.sub(split, text or "")
    return re.sub(r"\s?\[(S\d+)\]", lambda m: m.group(0) if m.group(1) in valid else "", text)


def mark_unsourced(text: str) -> str:
    """出典の印が無い文（12 字以上）の末尾に〔出典なし〕を付ける。見出し・表の行は対象外。"""
    out = []
    for line in (text or "").split("\n"):
        s = line.strip()
        if not s or s.startswith(("#", "|", ">")):
            out.append(line)
            continue
        lead = line[:len(line) - len(line.lstrip())]
        bullet = re.match(r"^([-*・●]|\d+[.)．])\s+", s)
        prefix = bullet.group(0) if bullet else ""
        body = s[len(prefix):]
        parts = []
        for sent in _SENT.findall(body):
            if len(sent.strip()) >= 12 and not re.search(r"\[S\d+\]", sent) and NO_SOURCE not in sent:
                sent = sent.rstrip() + NO_SOURCE
            parts.append(sent)
        out.append(lead + prefix + "".join(parts))
    return "\n".join(out)


def _fact_list(facts: list[dict], refs: dict[str, str]) -> str:
    return "\n".join(f"- {f['claim']} [{refs[f['chunk_id']]}]" for f in facts[:20])


def _cited(text: str) -> set[str]:
    return set(re.findall(r"\[(S\d+)\]", text or ""))


def _source_line(s: dict) -> str:
    loc = s["locator"] if s["locator"] and s["locator"] != s["doc_title"] else ""
    return f"- [{s['ref']}] {s['doc_title']} {loc}".rstrip()


def write_report(rid: str, caller: Caller | None, *, stopped: bool = False) -> dict:
    """集めた事実（引用を確かめた分）から報告書（Markdown）と出典の一覧を作る。caller が None なら LLM を使わない。"""
    r = get(rid)
    aspects = [a for a in r["plan"].get("aspects") or []]
    facts = facts_of(rid)
    order = {a["id"]: i for i, a in enumerate(aspects)}
    facts.sort(key=lambda f: (order.get(f["aspect"], 99), f["round"], -f["score"]))
    refs: dict[str, str] = {}
    for f in facts:
        if f["chunk_id"] not in refs:
            refs[f["chunk_id"]] = f"S{len(refs) + 1}"
    valid = set(refs.values())
    sens = "internal" if r["sensitivity"] != "public" else "public"
    use_llm = caller is not None
    notes: list[str] = []
    sections: list[tuple[dict, str]] = []

    def llm_ok(need: int) -> bool:
        return use_llm and caller is not None and caller.left >= need

    for a in aspects:
        fs = [f for f in facts if f["aspect"] == a["id"]]
        if not fs:
            text = "（この観点は飛ばしました）" if a.get("status") == "skipped" or a.get("skip") \
                else "資料からは分かりませんでした。"
            sections.append((a, text))
            continue
        text = ""
        if llm_ok(2):                                  # この節と要旨の分
            lines = "\n".join(f"- [{refs[f['chunk_id']]}] {f['claim']}（引用: 「{f['quote'][:120]}」）"
                              for f in fs[:24])
            try:
                text = caller.text(SECTION_PROMPT.format(title=a["title"], theme=r["theme"],
                                                         question=a["question"], facts=lines), sensitivity=sens)
            except (LLMError, Budget) as e:
                notes.append(f"節「{a['title']}」は LLM で書けなかったため事実の一覧にしました: {e}")
            except Stopped:
                use_llm = False
        text = re.sub(r"^#+\s.*$", "", text or "", flags=re.M).strip()
        if not text:
            text = _fact_list(fs, refs)
        sections.append((a, mark_unsourced(clean_refs(text, valid))))
        log(rid, "執筆", f"節「{a['title']}」（事実 {len(fs)} 件）")

    with_facts = [(a, t) for a, t in sections if _cited(t)]
    summary = ""
    if with_facts and llm_ok(1):
        body = "\n\n".join(f"## {a['title']}\n{t[:1200]}" for a, t in with_facts)
        try:
            summary = caller.text(SUMMARY_PROMPT.format(theme=r["theme"], sections=body), sensitivity=sens)
        except (LLMError, Budget, Stopped) as e:
            notes.append(f"要旨は LLM で書けませんでした: {e}")
    summary = re.sub(r"^#+\s.*$", "", summary or "", flags=re.M).strip()
    if not summary:
        why = "中止したため" if stopped else "LLM の回数の上限のため" if caller is not None else "LLM を使わずに作ったため"
        firsts = [re.split(r"(?<=。)|\n", t.strip().lstrip("-・ "), maxsplit=1)[0] for _, t in with_facts[:4]]
        summary = (f"（{why}、要旨は各節の冒頭から作りました）\n" + "\n".join(f"- {s}" for s in firsts if s)) \
            if firsts else "資料から、このテーマに答える事実は見つかりませんでした。"
    summary = mark_unsourced(clean_refs(summary, valid))

    # 出典の番号を、報告書で引用した順（要旨 → 節）に振り直す。引用していない出典は後ろへ
    seen = list(dict.fromkeys(re.findall(r"\[(S\d+)\]", "\n".join([summary] + [t for _, t in sections]))))
    order_refs = seen + [x for x in refs.values() if x not in seen]
    renum = {old: f"S{i}" for i, old in enumerate(order_refs, 1)}

    def apply(text: str) -> str:
        return re.sub(r"\[(S\d+)\]", lambda m: f"[{renum.get(m.group(1), m.group(1))}]", text)
    summary = apply(summary)
    sections = [(a, apply(t)) for a, t in sections]
    refs = {cid: renum[ref] for cid, ref in sorted(refs.items(), key=lambda kv: int(renum[kv[1]][1:]))}

    missing = []
    for a in aspects:
        if a.get("skip") and not any(f["aspect"] == a["id"] for f in facts):
            missing.append(f"「{a['title']}」: 飛ばしました")
        elif not any(f["aspect"] == a["id"] for f in facts):
            missing.append(f"「{a['title']}」: 資料に答える記述が見つかりませんでした")
        elif a.get("missing"):
            missing.append(f"「{a['title']}」: {a['missing']}")
        if a.get("cut"):
            missing.append(f"「{a['title']}」: LLM の回数の上限のため、調べる段落を減らしました")

    chunks = load_chunks(list(refs))
    folder_of = {d["id"]: d["folder"] for d in db.list_docs()}
    title_of = {a["id"]: a["title"] for a in aspects}
    full = "\n".join([summary] + [t for _, t in sections])
    cited = _cited(full)
    sources = []
    for cid, ref in refs.items():
        ch = chunks.get(cid)
        fs = [f for f in facts if f["chunk_id"] == cid]
        why = dict(fs[0]["why"] or {}) if fs else {}
        why.update(position=int(ref[1:]), research=True,
                   facts=list(dict.fromkeys(f["claim"][:120] for f in fs))[:4],
                   aspects=sorted({title_of.get(f["aspect"], "") for f in fs} - {""}))
        sources.append({"ref": ref, "kind": "chunk", "chunk_id": cid,
                        "doc_id": ch["doc_id"] if ch else fs[0]["doc_id"],
                        "doc_title": ch["doc_title"] if ch else "（削除された文書）",
                        "locator": ch["locator"] if ch else "", "page": ch["page"] if ch else None,
                        "ext": ch["ext"] if ch else "", "folder": folder_of.get(ch["doc_id"], "") if ch else "",
                        "snippet": (ch["text"] if ch else fs[0]["quote"])[:300],
                        "quotes": list(dict.fromkeys(f["quote"][:200] for f in fs))[:4],
                        "sensitivity": ch["sensitivity"] if ch else "internal",
                        "used": ref in cited, "why": why})
    # 社外秘の段落を読んだ調査は、引用した出典が公開だけでも社外秘として扱う（「分からなかったこと」などは読んだ段落から書くため）
    report_sens = "internal" if r["sensitivity"] != "public" or any(s["sensitivity"] != "public" for s in sources) \
        else "public"

    scope = folders.describe_scope(r["scope"])
    head = [f"# {r['title'] or r['theme'][:40]}", "",
            f"- テーマ: {r['theme']}"]
    if r["purpose"]:
        head.append(f"- 目的: {r['purpose']}")
    used_calls = caller.used if caller is not None else r["calls"]
    head.append(f"- 範囲: {scope['full']}（{scope['docs']} 文書）・深さ: {DEPTHS[r['depth']]['label']}"
                f"・LLM {used_calls}/{r['budget']} 回・{time.strftime('%Y-%m-%d %H:%M')}")
    if stopped:
        head.append("- 途中で中止したため、集めた事実だけで作った報告書です")
    parts = head + ["", "## 要旨", summary]
    for a, t in sections:
        parts += ["", f"## {a['title']}", t]
    parts += ["", "## 資料で分からなかったこと"] + ([f"- {m}" for m in missing] or ["- （なし）"])
    parts += ["", "## 出典"] + ([_source_line(s) for s in sources if s["used"]] or ["- （なし）"])
    unused = [_source_line(s) for s in sources if not s["used"]]
    if unused:
        parts += ["", "### 事実を抜き出したが本文で引用していない資料"] + unused
    report = "\n".join(parts).strip() + "\n"
    stats = {"facts": len(facts), "dropped": len(facts_of(rid, verified=False)),
             "sources": len(sources), "docs": len({s["doc_id"] for s in sources}),
             "chunks": sum(int(a.get("chunks") or 0) for a in aspects), "unsourced": report.count(NO_SOURCE)}
    update(rid, report=report, sources=sources, stats=stats, sensitivity=report_sens,
           warnings=list(dict.fromkeys(r["warnings"] + notes)))
    return get(rid)


# ---------------------------------------------------------------- 実行（バックグラウンド）

def run(rid: str, runner: "Runner") -> None:
    r = get(rid)
    if not r or r["status"] not in ("queued", "running"):
        return
    cfg = load_config()
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens)
    llm = LLM(cfg)
    prof = choose_profile(llm, r["mode"], sens)
    if not allowed or not prof:
        update(rid, status="failed", finished_at=db.now(),
               error="範囲に調べられる文書がありません" if not allowed else no_llm_reason(llm, r["mode"], sens))
        return
    resumed = r["status"] == "running"
    update(rid, status="running", started_at=r["started_at"] or db.now(), profile=prof, sensitivity=sens)
    log(rid, "再開" if resumed else "開始",
        f"{'ローカル' if prof == 'local' else 'クラウド'} LLM・上限 {r['budget']} 回（使用済み {r['calls']} 回）"
        + ("・社外秘を含むためローカルだけで処理" if sens != "public" else ""))

    def check() -> None:
        if runner.stop_requested(rid):
            raise Stopped()

    caller = Caller(rid, cfg, prof, r["budget"], r["calls"], check)
    ctx = _search_ctx(r, cfg, sens)
    stopped = False
    warnings = list(r["warnings"])
    try:
        aspects = r["plan"].get("aspects") or []
        for idx, a0 in enumerate(aspects):
            plan_now = get(rid)["plan"].get("aspects") or []
            a = next((x for x in plan_now if x["id"] == a0["id"]), a0)
            if a.get("status") in ("done", "skipped"):
                continue
            if a.get("skip"):
                patch_aspect(rid, a["id"], status="skipped")
                continue
            rest = [x for x in plan_now[idx:] if not x.get("skip") and x.get("status") not in ("done", "skipped")]
            writing = sum(1 for x in plan_now if not x.get("skip")) + 1        # 節ごと＋要旨
            free = caller.left - writing
            allowance = max(0, free // max(1, len(rest)))
            if free > 0 and allowance == 0:
                allowance = 1
            patch_aspect(rid, a["id"], status="running", started=db.now())

            def check_aspect(aid=a["id"]) -> None:
                check()
                cur = get(rid)
                if cur and any(x["id"] == aid and x.get("skip") for x in cur["plan"].get("aspects") or []):
                    raise Skipped()
            caller.check = check_aspect
            caller.patient.check = check_aspect
            try:
                res = research_aspect(rid, r, a, ctx, allowed, doc_sens, caller, allowance)
            except Skipped:
                patch_aspect(rid, a["id"], status="skipped")
                log(rid, "指示", f"観点「{a['title']}」を飛ばしました")
                continue
            except Budget:
                res = {"facts": len([f for f in facts_of(rid) if f["aspect"] == a["id"]]), "cut": True,
                       "missing": "", "chunks": 0}
            finally:
                caller.check = check
                caller.patient.check = check
            patch_aspect(rid, a["id"], status="done", facts=res["facts"], chunks=res["chunks"],
                         missing=res["missing"], cut=bool(res["cut"]), calls=res.get("calls", 0))
        for w in ctx.warnings:
            if w not in warnings:
                warnings.append(w)
    except Stopped:
        stopped = True
        for a in get(rid)["plan"].get("aspects") or []:
            if a.get("status") == "running":
                patch_aspect(rid, a["id"], status="stopped")
        log(rid, "中止", "調査を中止しました（集めた事実で報告書を作ります）")
    if warnings != r["warnings"]:
        update(rid, warnings=warnings)
    if not stopped:
        log(rid, "執筆", f"報告書を書きます（残り {caller.left} 回）")
    write_report(rid, None if stopped else caller, stopped=stopped)
    done = get(rid)
    update(rid, status="stopped" if stopped else "done", finished_at=db.now())
    log(rid, "完了" if not stopped else "中止",
        f"事実 {done['stats'].get('facts', 0)} 件・出典 {done['stats'].get('sources', 0)} 件・LLM {caller.used} 回")


class Runner:
    """調査のワーカー（1 本）。同時に走る調査は 1 件で、2 件目以降は順番待ちにする。"""

    def __init__(self):
        self._cv = threading.Condition()
        self.queue: deque[str] = deque()
        self.current: str | None = None
        self._stop: set[str] = set()
        self._thread: threading.Thread | None = None
        self.idle = threading.Event()
        self.idle.set()

    def _ensure(self) -> None:
        if not (self._thread and self._thread.is_alive()):
            self._thread = threading.Thread(target=self._worker, name="docvault-research", daemon=True)
            self._thread.start()

    def enqueue(self, rid: str) -> None:
        with self._cv:
            if rid != self.current and rid not in self.queue:
                self.queue.append(rid)
            self.idle.clear()
            self._cv.notify_all()
        self._ensure()

    def dequeue(self, rid: str) -> None:
        with self._cv:
            if rid in self.queue:
                self.queue.remove(rid)
            self._check_idle()

    def request_stop(self, rid: str) -> None:
        with self._cv:
            self._stop.add(rid)

    def stop_requested(self, rid: str) -> bool:
        return rid in self._stop

    def busy(self) -> bool:
        with self._cv:
            return bool(self.current or self.queue)

    def status(self) -> dict:
        with self._cv:
            return {"current": self.current, "queue": list(self.queue)}

    def wait_idle(self, timeout: float = 60.0) -> bool:
        return self.idle.wait(timeout)

    def _check_idle(self) -> None:
        if not self.current and not self.queue:
            self.idle.set()

    def _worker(self) -> None:
        while True:
            with self._cv:
                while not self.queue:
                    self._cv.wait()
                rid = self.queue.popleft()
                self.current = rid
            try:
                run(rid, self)
            except Exception as e:  # noqa: BLE001 - ワーカーは止めない
                traceback.print_exc()
                try:
                    if facts_of(rid):
                        write_report(rid, None, stopped=True)
                    update(rid, status="failed", error=f"内部エラー: {e}", finished_at=db.now())
                except Exception:  # noqa: BLE001
                    traceback.print_exc()
            finally:
                with self._cv:
                    self.current = None
                    self._stop.discard(rid)
                    self._check_idle()
                    self._cv.notify_all()


RUNNER = Runner()


def resume() -> int:
    """起動時: 計画の作成中・順番待ち・調査中だった調査を続きから進める（済んだ観点はやり直さない）。"""
    n = 0
    for row in db.query("SELECT id,status FROM research WHERE status IN ('planning','queued','running') "
                        "ORDER BY COALESCE(queued_at, created_at)"):
        rid = row["id"]
        if row["status"] == "planning":
            _start_planning(rid)
        else:
            r = get(rid)
            for a in r["plan"].get("aspects") or []:
                if a.get("status") == "running":
                    patch_aspect(rid, a["id"], status="waiting")
            RUNNER.enqueue(rid)
        n += 1
    return n


# ---------------------------------------------------------------- 画面・API 向け

def summary_row(r: dict) -> dict:
    aspects = r["plan"].get("aspects") or []
    return {"id": r["id"], "title": r["title"], "theme": r["theme"], "status": r["status"],
            "status_label": r["status_label"], "depth": r["depth"], "mode": r["mode"],
            "sensitivity": r["sensitivity"], "calls": r["calls"], "budget": r["budget"],
            "aspects": len(aspects), "aspects_done": sum(1 for a in aspects if a.get("status") in ("done", "skipped")),
            "created_at": r["created_at"], "updated_at": r["updated_at"], "finished_at": r["finished_at"]}


def list_all() -> dict:
    cfg = load_config()
    rows = [summary_row(_row(x)) for x in db.query("SELECT * FROM research ORDER BY created_at DESC LIMIT 200")]
    return {"research": rows, "depths": depth_catalog(cfg), "default_depth": cfg["research"]["depth"],
            "forms": FORMS, "runner": RUNNER.status()}


def detail(rid: str) -> dict | None:
    r = get(rid)
    if not r:
        return None
    r["scope_info"] = folders.describe_scope(r["scope"])
    r["needed"] = calls_needed(r["depth"], len([a for a in r["plan"].get("aspects") or [] if not a.get("skip")]))
    r["depth_label"] = DEPTHS[r["depth"]]["label"]
    r["seconds_per_call"] = SECONDS_PER_CALL
    r["queue_position"] = (RUNNER.status()["queue"].index(rid) + 1) if rid in RUNNER.status()["queue"] else 0
    facts = facts_of(rid, verified=None)
    chunks = load_chunks(list({f["chunk_id"] for f in facts}))
    return {"research": r, "log": logs(rid),
            "facts": [{"id": f["id"], "aspect": f["aspect"], "claim": f["claim"], "quote": f["quote"],
                       "verified": f["verified"], "round": f["round"], "chunk_id": f["chunk_id"],
                       "doc_id": f["doc_id"], "doc_title": (chunks.get(f["chunk_id"]) or {}).get("doc_title", ""),
                       "locator": (chunks.get(f["chunk_id"]) or {}).get("locator", "")} for f in facts]}


def export_markdown(rid: str) -> tuple[str, str]:
    """(ファイル名, 本文)。社外秘の資料を使った報告書は、先頭に社外秘の印を入れる。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("まだ報告書がありません")
    text = r["report"].rstrip("\n")
    quoted = [s for s in r["sources"] if s.get("used") and s.get("quotes")]
    if quoted:          # 書き出した文書だけで根拠を確かめられるように、出典ごとの引用を付ける
        text += "\n\n## 引用（出典ごと）\n"
        for s in quoted:
            text += f"\n- [{s['ref']}] {s['doc_title']}\n" + "".join(f"  > {q}\n" for q in s["quotes"])
    text = text.rstrip("\n") + "\n"
    if r["sensitivity"] != "public":
        text = "**【社外秘】この報告書は社外秘の資料を含みます。社外へ出さないでください。**\n\n" + text
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", r["title"] or "調査").strip("_")[:60] or "調査"
    return f"{name}.md", text

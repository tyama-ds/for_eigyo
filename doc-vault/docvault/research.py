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

外部の事実（v0.14.0）: 「社内＋Web」の観点は、社内の資料を調べた後に Web を検索してページを取り（websearch.py。
外へ出るのは検索語と URL だけ）、「外部資料」フォルダに保存したページから同じように事実と引用を抜き出して、
引用をページの本文で確かめる。依頼で渡した URL・ファイルは、すべての観点の材料にする。外部の出典は W1 のように
社内（S1）と分けて番号を振り、節は社内の事実を先に書いて外部の事実で補う。食い違えば両方を書いて〔食い違い〕の印。
社外秘の文書にしか出ない語を含む検索語は送らない。検索できなくても社内の資料だけで報告書まで作る。

執筆: 観点ごとの節（LLM 1 回ずつ）と要旨（1 回）。各文に出典の印 [S1] を付けさせ、印の無い文には
「〔出典なし〕」を付ける。同じ事実が複数の観点で見つかったら、点数の高い観点の節でだけ使う（要旨は除く）。
報告書は節の並び（body: 要旨・観点ごとの節・資料で分からなかったこと）で持ち、画面・Markdown・Word はここから作る。
節は人が手直しでき（元の文を残して戻せる）、指示を添えて LLM に書き直させることもできる（1 回）。

LLM の呼び出しの上限: 深さ（浅い・標準・深い）ごとに設定で決める。執筆の分（観点の数＋1 回）を残して事実を
集め、残りの回数を観点に均等に割り当てる。上限で事実集めを打ち切っても、集めた事実で報告書を書く。執筆の分も
足りなければ、LLM を使わずに事実の一覧で書く。中止したときも、集めた事実で（LLM を使わずに）報告書を作る。

根拠マップ（v0.18.0）: 節を書くとき、各文の終わりに使った事実の番号 {F3} も付けさせ、コードで読み取って本文から
消し、節の links（文 → 事実）に残す（research_trace.py）。報告書の文から、使った事実・引用・文書の場所をたどれる。
人は確かめで落ちた事実を「使う」と決めたり、事実に「誤り」の印を付けたりでき（誰がいつ）、誤りの事実は材料から外す。

報告書の形（v0.15.0）: 概要のほかに比較表（対象 × 項目）と時系列（年表）。調べる部分は同じで、計画・抜き出す
事実の形・報告書の組み立てだけを形ごとに変える（research_forms.py）。表のマスと年表の日付はプログラムで組み、
LLM は節と要旨だけを書く。終わった調査は、観点 1 つの調べ直し・観点（対象・項目・出来事）を足した追調査が
できる（job。その観点の分だけ回数を割り当て、ほかの観点の事実と節はそのまま使う）。

社外秘: 範囲に社外秘の文書が 1 件でもあれば（自動）、計画・抜き出し・執筆をすべてローカル LLM で行う。
クラウドモードでは公開文書だけを範囲にする。LLM クライアント（llm.py）も社外秘のクラウド送信を拒む。
相談を優先する: 相談が回答を書いている間は、次の呼び出しを待つ。取り込みとは LLM の枠（設定の「取り込みで
同時に送る数」）を分け合う。同時に走る調査は 1 件で、2 件目以降は順番待ちにする。
再起動したら、順番待ち・調査中だった調査を続きから進める（済んだ観点はやり直さない）。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
import traceback
import unicodedata
from collections import deque

from . import db, folders, rag, websearch
from . import research_forms as forms
from . import research_ledger as ledger
from . import research_reuse as reuse
from . import research_time as rtime
from . import research_trace as trace
from .config import RESEARCH_DEPTHS, load_config
from .llm import LLM, LLMError, classify_failure
from .retrieval import load_chunks
from .textutil import as_str_list

DEPTHS: dict[str, dict] = {   # web_*: 「社内＋Web」の観点で取るページ・読む段落・送る検索語の数
    "shallow": {"label": "浅い", "aspects": 4, "chunks": 6, "followups": 0,
                "web_pages": 3, "web_chunks": 6, "web_queries": 1},
    "standard": {"label": "標準", "aspects": 6, "chunks": 12, "followups": 1,
                 "web_pages": 5, "web_chunks": 6, "web_queries": 2},
    "deep": {"label": "深い", "aspects": 8, "chunks": 12, "followups": 2,
             "web_pages": 5, "web_chunks": 12, "web_queries": 2},
}
BATCH = 6                 # 事実の抜き出し 1 回で渡す段落の数
FOLLOW_CHUNKS = 6         # 追加の検索 1 回で確かめる段落の数
MAX_ASPECTS = 12
PER_CHUNK = 3             # 1 段落から抜き出す事実の数の上限
SECONDS_PER_CALL = {"local": 20, "cloud": 4}     # 時間の目安（1 回あたり）
WEB_SECONDS = 10          # 「社内＋Web」の観点 1 つの検索とページの取得にかかる時間の目安
FORMS = {   # 報告書の形。unit は計画の単位（観点・対象・出来事の種類）の呼び名
    "overview": {"label": "概要", "desc": "要旨と観点ごとの節", "ready": True, "unit": "観点"},
    "compare": {"label": "比較表", "desc": "対象 × 項目の表", "ready": True, "unit": "対象", "since": "v0.15.0"},
    "timeline": {"label": "時系列", "desc": "出来事を日付順に", "ready": True, "unit": "出来事", "since": "v0.15.0"},
}
# テーマの言葉から向いている形を選ぶ（画面も同じ式を使う）
FORM_HINTS = {"compare": r"比較|比べ|違い|差異|対比|\b[Vv][Ss]\b|ＶＳ",
              "timeline": r"経緯|推移|変遷|時系列|沿革|歴史|経過|いつ(?!も)"}
STATUS_LABEL = {"planning": "計画を作成中", "plan": "計画待ち", "queued": "順番待ち", "running": "調査中",
                "done": "完了", "stopped": "中止", "failed": "失敗", "paused": "止まった"}
ACTIVE = ("planning", "queued", "running")
NO_SOURCE = "〔出典なし〕"
TIMEUP_NOTE = "時間の上限のため読みきれませんでした"
CONFLICT = forms.CONFLICT   # 資料によって値や日付が食い違う文・マスの頭に付ける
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
{{"title": "調査の題名（25 字以内）", "aspects": [{{"title": "報告書の節の見出し（15 字以内）", "question": "文書で調べる質問", "keywords": ["検索語（固有名詞・型番・専門用語）"]{web_schema}}}]}}
- 観点は互いに重ならないように、テーマ全体を覆うように分けます
- question は単独で意味の通る質問にします（「それ」などの代名詞を使わない）{web_rules}"""

PLAN_WEB_SCHEMA = ', "web": true, "web_queries": ["Web で調べる検索語"]'
PLAN_WEB_RULES = """
- web は、社外の情報（市場・競合・規格・法規・技術動向・公的な統計など）が要る観点だけ true にします
- web_queries は Web 検索に使う検索語（1〜2 個）。テーマと観点の質問の言葉だけで作り、上の文書の題名・要約にある
  固有名詞（顧客名・社内の型番・案件名・人名など）は入れません。web が false なら空にします"""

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

# 事実（先頭の F1 などが事実の番号、[S1] などが出典の番号。S は社内資料、W は外部（Web のページなど））
{facts}

# 書き方
- 3〜8 文。経緯や一覧は箇条書きにしてもよい。見出しは付けない
- 各文の末尾に、根拠にした事実の出典番号を [S1] や [W1] のように付ける（複数可）
- 出典番号に続けて、その文で使った事実の番号を {{F3}} のように付ける（複数可。例: 〜でした。[S1]{{F3}}{{F5}}）
- 事実に無いことは書かない。事実どうしが食い違うときは両方を書く{web_rules}"""

SECTION_WEB_RULES = """
- 社内資料（S）の事実を先に書き、外部（W）の事実はそれを補う形で後に書く
- 社内資料と外部で数値・日付などが食い違うときは、両方を書き、その文の頭に〔食い違い〕を付ける"""

SUMMARY_PROMPT = """[TASK:research_summary]
次の調査報告書の各節を読み、報告書の冒頭に置く要旨を書いてください。

# テーマ
{theme}

# 各節
{sections}

# 書き方
- 3〜5 文。テーマへの答えになる要点を先に書く。見出しは付けない
- 各文の末尾に、節に付いている出典番号を [S1] や [W1] のように残す
- 節の文の末尾の事実の番号 {{F3}} も、その文を使った文に残す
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


class TimeUp(Budget):
    """時間の上限（v0.27.0）: 執筆の分を残した時刻を過ぎたので、読むのをやめて執筆へ移る。"""


class Paused(Exception):
    """LLM の失敗が続いたので止める（v0.24.0）。info: kind・reason（何が起きたか）・fix（直し方）・setting・count。"""

    def __init__(self, info: dict):
        super().__init__(info.get("reason") or "LLM の失敗が続きました")
        self.info = dict(info)


PAUSE_CONFIG = 2      # 設定で直る失敗（思考で上限・つながらない・毎回タイムアウトなど）がこの回数続いたら止める
PAUSE_ANY = 3         # どの失敗でも、この回数続いたら止める


class Deferred(ValueError):
    """自動の更新: その日の上限（設定）では足りないため、翌日に回す。"""


# ---------------------------------------------------------------- 上限と目安

def budget_for(cfg: dict, depth: str) -> int:
    depth = depth if depth in DEPTHS else "standard"
    return int(cfg.get("research", {}).get(f"calls_{depth}") or 26)


def web_calls(depth: str) -> int:
    """外部の事実を調べる観点 1 つで増える呼び出しの回数（ページの段落からの抜き出し）。"""
    return math.ceil(DEPTHS[depth]["web_chunks"] / batch_size())


def writing_calls(form: str, n_aspects: int) -> int:
    """執筆に取り置く回数: 概要・比較表は節（観点・対象）ごと＋要旨、時系列は時期の分（PERIOD_RESERVE）＋要旨。"""
    return forms.PERIOD_RESERVE + 1 if form == "timeline" else n_aspects + 1


def aspect_calls(depth: str) -> int:
    """観点 1 つの事実集め（抜き出し＋追加の検索）の回数。"""
    d = DEPTHS[depth]
    return math.ceil(d["chunks"] / batch_size()) + d["followups"]


def calls_needed(depth: str, n_aspects: int, n_external: int = 0, form: str = "overview") -> int:
    """深さと観点の数から、上限に当たらないときの呼び出し回数（計画 1・抜き出し・追加の検索・節・要旨 1）。
    n_external は外部の事実を調べる観点の数（「社内＋Web」の観点。URL・ファイルを渡したときはすべての観点）。"""
    return 1 + n_aspects * aspect_calls(depth) + writing_calls(form, n_aspects) + n_external * web_calls(depth)


def has_materials(external: dict, web_on: bool) -> bool:
    ext = external or {}
    return bool(ext.get("doc_ids") or (web_on and ext.get("urls")))


def needs_external(a: dict, external: dict, web_on: bool) -> bool:
    return not a.get("skip") and ((web_on and bool(a.get("web"))) or has_materials(external, web_on))


def total_budget(cfg: dict, depth: str, aspects: list[dict], external: dict) -> int:
    """深さの上限に、外部の事実の分（観点ごとの抜き出し）を足した上限。"""
    web_on = websearch.enabled(cfg)
    return budget_for(cfg, depth) + sum(1 for a in aspects if needs_external(a, external, web_on)) * web_calls(depth)


def seconds_per_call() -> dict[str, float]:
    """1 回あたりの時間の目安。点検（v0.19.0）で測った LLM は、その中央値を使う。"""
    from . import research_check
    measured = research_check.measured_seconds()
    return {p: measured.get(p, s) for p, s in SECONDS_PER_CALL.items()}


def counts_for(depth: str, n_aspects: int, n_external: int = 0, form: str = "overview", *, plan: bool = True,
               limit: int | None = None) -> dict:
    """見込みの回数を仕事の種類に分ける（v0.27.0。calls_needed と同じ式）: 計画・抜き出し（追加の検索・外部の事実を含む）・
    執筆（sections は並べて書ける節の数。要旨は除く）。limit（残りの上限）を超える分は、抜き出しから減らす
    （調査は執筆の分を先に取り置くため）。"""
    depth = depth if depth in DEPTHS else "standard"
    ext = n_aspects * aspect_calls(depth) + n_external * web_calls(depth)
    write = writing_calls(form, n_aspects)
    p = 1 if plan else 0
    if limit is not None:
        over = p + ext + write - max(0, int(limit))
        if over > 0:
            ext = max(0, ext - over)
    return {"plan": p, "extract": ext, "write": write, "sections": max(0, write - 1)}


def prof_of(r: dict, cfg: dict) -> str:
    """調査で使う（使った）LLM のプロファイル。決まっていなければ、範囲とモードから選ぶ。"""
    if r.get("profile") in ("local", "cloud"):
        return r["profile"]
    sens = r.get("sensitivity") or "internal"
    try:
        got = choose_profile(LLM(cfg), r.get("mode") or "auto", sens)
    except Exception:  # noqa: BLE001 - 見込みのためだけなので、決められなければ区分で選ぶ
        got = None
    return got or ("cloud" if sens == "public" and r.get("mode") == "cloud" else "local")


def timing_of(cfg: dict, prof: str) -> dict:
    """LLM 1 回の時間（仕事の種類ごと。v0.27.0）。記録が少ない LLM は点検の中央値か既定の目安。"""
    from .indexer import ingest_parallel
    model = str((cfg["profiles"].get(prof) or {}).get("model") or "")
    pc = rtime.per_call(reuse.llm_key(prof, model), seconds_per_call().get(prof, SECONDS_PER_CALL.get(prof, 20)),
                        ingest_parallel(cfg, prof))
    pc.update(prof=prof, model=model)
    return pc


def estimate_of(r: dict, cfg: dict | None = None, *, saved: int = 0, timing: dict | None = None) -> dict:
    """計画（計画待ち）の調査の見込み（v0.27.0）: 残りの回数を仕事の種類に分け、記録の中央値の和で出す。
    saved は読み済みで省ける抜き出しの回数（reuse_estimate）。time_limit（分）を超えそうなら over を付ける。"""
    cfg = cfg or load_config()
    aspects = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    web_on = websearch.enabled(cfg)
    n_ext = sum(1 for a in aspects if needs_external(a, r.get("external") or {}, web_on))
    n_web = sum(1 for a in aspects if web_on and a.get("web"))
    form = r["form"] if r["form"] in FORMS else "overview"
    planned = r["status"] not in ("planning",)
    left = int(r.get("budget") or 0) - int(r.get("calls") or 0) if planned else int(r.get("budget") or 0)
    counts = counts_for(r["depth"], len(aspects), n_ext, form, plan=not planned, limit=left)
    pc = timing or timing_of(cfg, prof_of(r, cfg))
    est = rtime.breakdown(pc, counts, saved=min(int(saved or 0), counts["extract"]), form=form,
                          web_seconds=n_web * WEB_SECONDS, aspects=len(aspects))
    limit = rtime.clean_limit(r["plan"].get("time_limit"))
    if limit:
        est["time_limit"] = limit
        est["over"] = est["seconds"] > limit * 60
    return est


def depth_catalog(cfg: dict) -> list[dict]:
    """深さの選択肢。minutes はプロファイルごとの見込み（v0.27.0: 仕事の種類ごとの記録の中央値。記録が少なければ目安）。"""
    timing = {p: timing_of(cfg, p) for p in SECONDS_PER_CALL}
    out = []
    for key in RESEARCH_DEPTHS:
        d = DEPTHS[key]
        calls = budget_for(cfg, key)
        extra = d["aspects"] * web_calls(key)        # すべての観点で Web を使ったときに増える回数
        est = {p: rtime.breakdown(pc, counts_for(key, d["aspects"], limit=calls), aspects=d["aspects"])
               for p, pc in timing.items()}
        out.append({"id": key, "label": d["label"], "aspects": d["aspects"], "chunks": d["chunks"],
                    "followups": d["followups"], "calls": calls, "web_calls": extra, "web_per": web_calls(key),
                    "web_pages": d["web_pages"],
                    "minutes": {p: e["minutes"] for p, e in est.items()},
                    "estimate": est,
                    "web_minutes": {p: max(1, round((extra * pc["kinds"]["extract"]["sec"] / pc["parallel"]
                                                     if pc["parallel"] >= 2 else extra * pc["kinds"]["extract"]["sec"])
                                                    / 60 + d["aspects"] * WEB_SECONDS / 60))
                                    for p, pc in timing.items()}})
    return out


# ---------------------------------------------------------------- 保存

JSON_FIELDS = {"scope": {}, "plan": {}, "sources": [], "stats": {}, "warnings": [], "body": {}, "origin": {},
               "external": {}, "job": {}, "pause": {}}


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


def sent(rid: str, kind: str, aspect: str, value: str, *, engine: str = "", ok: bool = True, note: str = "") -> None:
    """外へ送ったもの（kind: search=検索語・fetch=URL）と、送らなかったもの（blocked=社外秘の語を含む検索語・
    skipped=社内のアドレスの URL）を記録する。報告書の画面の「外へ送ったもの」で見られる。"""
    db.write("INSERT INTO research_sent(research_id,at,kind,aspect,value,engine,ok,note) VALUES(?,?,?,?,?,?,?,?)",
             (rid, db.now(), kind, aspect, value[:500], engine, int(bool(ok)), note[:300]))


def sent_of(rid: str) -> list[dict]:
    return [dict(r, ok=bool(r["ok"])) for r in db.query(
        "SELECT at,kind,aspect,value,engine,ok,note FROM research_sent WHERE research_id=? ORDER BY at, rowid", (rid,))]


def logs(rid: str, limit: int = 300) -> list[dict]:
    rows = db.query("SELECT at,stage,text FROM research_log WHERE research_id=? ORDER BY at, rowid", (rid,))
    return [dict(r) for r in rows][-limit:]


def exports_of(rid: str) -> list[dict]:
    """書き出した記録（誰が・いつ・どの形式で。v0.21.0）。調査の記録の「書き出し」の行だけ（古い順）。"""
    return [dict(r) for r in db.query("SELECT at,stage,text FROM research_log WHERE research_id=? AND stage='書き出し' "
                                      "ORDER BY at, rowid", (rid,))]


def facts_of(rid: str, *, verified: bool | None = True, excluded: bool | None = False,
             wrong: bool | None = None) -> list[dict]:
    """事実。既定は引用を確かめた分（人が確かめて使うと決めた分を含む）で、人が節から外した事実（元の文書が範囲から
    無くなった）は含めない。wrong=False で人が誤りの印を付けた事実を除く（執筆・書き直しの材料）。"""
    sql = "SELECT * FROM research_facts WHERE research_id=?"
    if verified is not None:
        sql += f" AND verified={1 if verified else 0}"
    if excluded is not None:
        sql += f" AND excluded={1 if excluded else 0}"
    if wrong is not None:
        sql += f" AND wrong={1 if wrong else 0}"
    out = []
    for r in db.query(sql + " ORDER BY created_at, rowid", (rid,)):
        d = dict(r)
        try:
            d["why"] = json.loads(d["why"] or "{}")
        except ValueError:
            d["why"] = {}
        d["verified"] = bool(d["verified"])
        d["excluded"] = bool(d.get("excluded"))
        d["version"] = int(d.get("version") or 1)
        d["wrong"] = bool(d.get("wrong"))
        try:
            d["data"] = json.loads(d.get("data") or "{}")
        except ValueError:
            d["data"] = {}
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


_GROWN_LOGGED: set[tuple] = set()


class Caller:
    """調査の LLM 呼び出し: 回数を数えて上限を守り、相談を優先し、取り込みと LLM の枠を分け合い、
    待てば通るエラーはやり直す（取り込みの Patient と同じ）。

    v0.27.0: 観点を 2 つずつ並べて読む・節を並べて書くため、2 つのスレッドから呼べる。回数・失敗の数は共有し（鍵）、
    Patient（やり直しの数・枠の待ち）と check（観点を飛ばす指示の見張り）はスレッドごとに持つ。
    read_deadline（時間の上限から執筆の分を引いた時刻）を過ぎたら、計画・抜き出しの呼び出しの前に TimeUp を出す。
    think_off（プロファイルの「調査での思考: 止める」）なら、計画・抜き出しの呼び出しにだけ思考を止める指定を付ける。"""

    def __init__(self, rid: str, cfg: dict, prof: str, budget: int, used: int, check, *, count: bool = True,
                 pause_config: int = PAUSE_CONFIG, pause_any: int = PAUSE_ANY):
        from .indexer import llm_slots
        self.rid = rid
        self.count = count               # False: 調査の回数（上限）に数えない（報告書の書き直し）
        # 失敗が続いたら止める（v0.24.0）: streak は最後に読めてから続いた失敗の種類（config / chance）。
        # 執筆では止めない（pause_on=False。書けない節は事実の一覧で埋める）
        self.pause_on = True
        self.pause_config = int(pause_config)
        self.pause_any = int(pause_any)
        self.streak: list[str] = []
        self.failures = 0
        self.last_failure: dict | None = None
        prof_cfg = cfg["profiles"].get(prof) or {}
        self.model = str(prof_cfg.get("model") or "")
        self.prof = prof
        self.llm_key = reuse.llm_key(prof, self.model)
        self.budget = int(budget)
        self.used = int(used)
        self.llm = LLM(cfg)
        self._timeout = float(prof_cfg.get("timeout") or 180)
        self._slots = llm_slots(cfg, prof)
        self._lock = threading.RLock()
        self._tl = threading.local()
        self._check0 = check
        self.fact_nums = bool(cfg["research"].get("fact_nums", True))
        self.reuse: Reuse | None = None  # 読みの使い回し（v0.26.0。調査・調べ直し・更新で run が入れる）
        self.read_deadline: float | None = None      # 時間の上限（v0.27.0）: この時刻を過ぎたら読まない
        self.think_off = think_setting(cfg, prof) == "off"
        self.by_aspect: dict[str, int] = {}          # 観点ごとに使った回数（並べて読むときの割り当て）

    @property
    def check(self):
        return getattr(self._tl, "check", None) or self._check0

    @check.setter
    def check(self, fn) -> None:
        self._tl.check = fn

    @property
    def patient(self):
        """このスレッドの Patient（やり直し・枠の待ちの数はスレッドごと）。"""
        from .indexer import Patient
        p = getattr(self._tl, "patient", None)
        if p is None:
            p = self._tl.patient = Patient(self.llm, self._timeout, check=self.check, slots=self._slots, priority=1)
        return p

    @property
    def aspect(self) -> str:
        return getattr(self._tl, "aspect", "")

    @aspect.setter
    def aspect(self, aid: str) -> None:
        self._tl.aspect = aid

    @property
    def left(self) -> int:
        return self.budget - self.used

    def _record(self, prompt: str, started: float, got: int, shape: str, note: str = "", *, think: int = 0,
                grown: bool = False) -> None:
        """LLM を呼んだ記録（v0.19.0）: 仕事・秒数（枠が空くのを待った分を除く）・読み直し・字数・形。
        v0.27.0: LLM（プロファイル:モデル。見込みを LLM ごとに出す）・思考の字数・上限を広げたか。"""
        m = _TASK.search(prompt)
        pt = self.patient
        try:
            db.write("INSERT INTO research_calls(research_id,at,task,seconds,retries,sent,got,shape,note,llm,think,grown) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (self.rid, db.now(), m.group(1) if m else "",
                      round(max(0.0, time.time() - started - pt.wait_seconds), 2),
                      max(0, int(pt.attempts) - 1), len(prompt), int(got or 0), shape, str(note or "")[:200],
                      self.llm_key, int(think or 0), int(bool(grown))))
        except Exception:  # noqa: BLE001 - 記録に失敗しても調査は続ける
            traceback.print_exc()

    def _before(self, *, read: bool = False) -> None:
        self.check()
        with self._lock:
            if self.used >= self.budget:
                raise Budget()
            if read and self.read_deadline is not None and time.time() >= self.read_deadline:
                raise TimeUp()
            self.used += 1                       # 並べて呼んでも上限を超えないよう、待つ前に 1 回分を取る
            aid = self.aspect
            if aid:
                self.by_aspect[aid] = self.by_aspect.get(aid, 0) + 1
        try:
            _wait_for_chat(self.check)
        except BaseException:
            with self._lock:
                self.used -= 1
                if aid:
                    self.by_aspect[aid] -= 1
            raise
        if self.count:
            update(self.rid, calls=self.used)

    def json(self, prompt: str, *, sensitivity: str, max_tokens: int | None = None):
        """JSON を書かせる。上限は設定の Max Tokens（v0.21.1。以前は 2048 に固定で、推論モデルが思考で使い切った）。
        推論モデルが思考だけで上限に達したら llm.chat_json が上限を広げてやり直す。広げたら記録に 1 行残す。
        計画・抜き出し（JSON の呼び出し）だけが読む呼び出し: 時間の上限・「調査での思考: 止める」はここにだけ効く。"""
        self._before(read=True)
        started = time.time()
        try:
            data, info = self.patient.chat_json(self.prof, prompt, sensitivity=sensitivity, system=SYSTEM_JSON,
                                                max_tokens=max_tokens, purpose="grade",
                                                think=False if self.think_off else None)
        except LLMError as e:
            self._record(prompt, started, 0, "error", str(e))
            self._fail(classify_failure(err=e))
            raise
        info = info if isinstance(info, dict) else {}
        shape = ("unreadable" if data is None else "salvaged" if info.get("salvaged")
                 else "cut" if info.get("finish") == "length" else "")
        note = info.get("reason") or ""
        if info.get("grown"):
            before, after = info["grown"]
            note = note or f"思考で上限に達したため {before:,} → {after:,} トークンに広げてやり直した"
            self._log_grown(before, after)
        self._record(prompt, started, info.get("content_chars") or 0, shape, note,
                     think=int(info.get("think_chars") or 0), grown=bool(info.get("grown")))
        if data is None:
            self._fail(classify_failure(info=info))
        else:
            self._ok()
        return data, info

    def _fail(self, f: dict) -> None:
        """失敗を数え、続いたら Paused で止める（設定で直る失敗は pause_config 回・どれでも pause_any 回）。"""
        with self._lock:
            self.failures += 1
            self.last_failure = dict(f)
            self.streak.append(f.get("kind") or "chance")
            if not self.pause_on:
                return
            run = 0
            for k in reversed(self.streak):
                if k != "config":
                    break
                run += 1
            if run >= self.pause_config or len(self.streak) >= self.pause_any:
                raise Paused(dict(f, count=len(self.streak)))

    def _ok(self) -> None:
        with self._lock:
            self.streak.clear()

    def _log_grown(self, before: int, after: int) -> None:
        """上限を広げたことを調査の記録に 1 回だけ残す（同じ広げ方は繰り返し書かない）。"""
        key = (self.rid, int(before), int(after))
        if key in _GROWN_LOGGED:
            return
        _GROWN_LOGGED.add(key)
        try:
            log(self.rid, "LLM", f"LLM が思考だけで出力の上限（{before:,} トークン）に達したため、"
                                 f"上限を {after:,} トークンに広げてやり直しました（このモデルでは次から広げた上限で始めます）")
        except Exception:  # noqa: BLE001 - 記録に失敗しても調査は続ける
            traceback.print_exc()

    def text(self, prompt: str, *, sensitivity: str, max_tokens: int | None = None) -> str:
        self._before()
        if not self.fact_nums:          # 点検のおすすめ「事実の番号を頼まない」: 番号を付ける指示の行を外す
            prompt = drop_fact_rules(prompt)
        started = time.time()
        try:
            out = self.patient.chat(self.prof, prompt, sensitivity=sensitivity, system=SYSTEM_WRITE,
                                    max_tokens=max_tokens, purpose="answer")
        except LLMError as e:
            self._record(prompt, started, 0, "error", str(e))
            self._fail(classify_failure(err=e))
            raise
        self._record(prompt, started, len(out or ""), "")
        self._ok()
        return out


def think_setting(cfg: dict, prof: str) -> str:
    """プロファイルの「調査での思考」（v0.27.0）: "" そのまま / "off" 止める（計画・抜き出しだけ。執筆では止めない）。"""
    v = str(((cfg.get("profiles") or {}).get(prof) or {}).get("research_think") or "")
    return "off" if v == "off" else ""


def lanes_for(cfg: dict, prof: str) -> int:
    """並べて読む観点・書く節の数（v0.27.0）: プロファイルの「同時に送る数」（取り込みと共用）が 2 以上なら 2。"""
    from .indexer import ingest_parallel
    return rtime.lanes(ingest_parallel(cfg, prof))


class _LaneHalt(Exception):
    """並べて読んでいるもう 1 つの観点が止まった・中止された: この観点は途中のまま抜ける（続きから読める）。"""


def run_lanes(items: list, fn, n: int) -> None:
    """items を fn で処理する。n が 2 以上なら n 本のスレッドで並べ、先頭から順に取る（観点の順は保つ）。
    どれかが例外を出したら、ほかは次を取らずに今の観点の途中で抜け（_LaneHalt）、最初の例外を出し直す。"""
    if n <= 1 or len(items) <= 1:
        for it in items:
            fn(it, None)
        return
    lock = threading.Lock()
    queue = list(items)
    errors: list[BaseException] = []
    halt = threading.Event()

    def halted() -> None:
        if halt.is_set():
            raise _LaneHalt()

    def worker() -> None:
        try:
            while not halt.is_set():
                with lock:
                    if not queue:
                        return
                    it = queue.pop(0)
                try:
                    fn(it, halted)
                except _LaneHalt:
                    return
                except BaseException as e:  # noqa: BLE001 - 呼んだ側で出し直す
                    with lock:
                        errors.append(e)
                    halt.set()
                    return
        finally:
            db.close()                   # このスレッドの DB の接続を閉じる

    threads = [threading.Thread(target=worker, daemon=True, name=f"research-lane-{i}") for i in range(min(n, len(items)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]


# ---------------------------------------------------------------- 読みの記録・止まった調査（v0.24.0）

def chunk_hash(text: str) -> str:
    return reuse.chunk_hash(text)


def reads_of(rid: str, aid: str | None = None) -> dict[str, int]:
    """読めた段落（段落 → 読んだ回。0 = 最初の検索・1〜 = 追加の検索）。aid=None は調査のすべての観点。"""
    if aid is None:
        rows = db.query("SELECT chunk_id, round FROM research_reads WHERE research_id=?", (rid,))
    else:
        rows = db.query("SELECT chunk_id, round FROM research_reads WHERE research_id=? AND aspect=?", (rid, aid))
    return {r["chunk_id"]: int(r["round"]) for r in rows}


def mark_read(rid: str, aid: str, chunks: list[dict], round_: int, model: str = "") -> None:
    """LLM が読めた段落を残す（止まったあとの［続きから］で、読めた段落は読み直さない）。"""
    now = db.now()
    db.write_many([("INSERT OR REPLACE INTO research_reads(research_id,aspect,chunk_id,chunk_hash,round,model,at) "
                    "VALUES(?,?,?,?,?,?,?)", (rid, aid, c["id"], chunk_hash(c.get("text") or ""), int(round_), model, now))
                   for c in chunks])


def clear_reads(rid: str, aid: str) -> None:
    db.write("DELETE FROM research_reads WHERE research_id=? AND aspect=?", (rid, aid))


def pause_info(info: dict, *, stage: str, facts: int = 0, aspect: str = "") -> dict:
    """画面に出す止まった理由（stage: plan = 計画の前・read = 事実を集める途中）。"""
    return {"stage": stage, "kind": info.get("kind") or "chance", "reason": str(info.get("reason") or "")[:400],
            "fix": str(info.get("fix") or "")[:400], "setting": info.get("setting") or "llm",
            "count": int(info.get("count") or 0), "facts": int(facts), "aspect": aspect, "at": db.now()}


def _pause_line(p: dict) -> str:
    n = p.get("count") or 0
    what = "計画を作る LLM の呼び出しが失敗しました" if p.get("stage") == "plan" else f"LLM の失敗が {n} 回続きました"
    return f"{what}: {p.get('reason')}。直し方: {p.get('fix')}"


_TASK = re.compile(r"\[TASK:([a-z0-9_]+)\]")


def drop_fact_rules(prompt: str) -> str:
    """文の末尾に事実の番号 {F3} を付ける・残す指示の行を外す（番号は出典の番号から推定する）。"""
    return "\n".join(line for line in prompt.split("\n") if "{F3}" not in line)


def batch_size(cfg: dict | None = None) -> int:
    """事実の抜き出し 1 回で渡す段落の数（設定 › 調査。点検のおすすめで減らせる。3〜6）。"""
    try:
        return max(3, min(BATCH, int((cfg or load_config())["research"].get("batch") or BATCH)))
    except (TypeError, ValueError):
        return BATCH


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
    web = a.get("web") is True or str(a.get("web")).lower() == "true"
    return {"id": aid, "title": title or question[:20], "question": question,
            "keywords": as_str_list(a.get("keywords") or [], limit=6, maxlen=40),
            "web": web, "web_queries": as_str_list(a.get("web_queries") or [], limit=3, maxlen=80) if web else [],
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


# ---------------------------------------------------------------- 形ごとの計画（比較表・時系列）

def clean_items(items, limit: int = forms.ITEMS[1]) -> list[str]:
    """比較表の項目（表の行）: 空・重複（表記の揺れも）を除く。"""
    out: list[str] = []
    for x in items if isinstance(items, list) else []:
        s = re.sub(r"\s+", " ", str((x.get("name") or x.get("title")) if isinstance(x, dict) else x or "")).strip()[:30]
        if s and not any(forms._loose(s) == forms._loose(y) for y in out):
            out.append(s)
        if len(out) >= limit:
            break
    return out


def target_question(name: str, items: list[str]) -> str:
    return f"{name}の{'・'.join(items[:8])}は？" if items else f"{name}の特徴は？"


def event_question(subject: str, title: str) -> str:
    return f"{subject}について、{title}はいつ何があったか？"


def compare_aspects(targets, items: list[str]) -> list[dict]:
    """比較表の計画: 対象ごとに観点を 1 つ（見出しは対象の名前。質問は対象と項目から作る）。"""
    raw: list[dict] = []
    for t in targets if isinstance(targets, list) else []:
        t = dict(t) if isinstance(t, dict) else {"name": t}
        name = re.sub(r"\s+", " ", str(t.get("name") or t.get("title") or "")).strip()[:40]
        if not name or any(forms._loose(name) == forms._loose(x["title"]) for x in raw):
            continue
        kw = [name] + [k for k in as_str_list(t.get("keywords") or [], limit=5, maxlen=40) if k != name]
        raw.append({**t, "title": name, "question": target_question(name, items), "keywords": kw[:6]})
    return clean_aspects(raw, limit=forms.TARGETS[1])


_TARGET_TAIL = re.compile(r"(?:の|を|と|で)?(?:比較|違い|差異|対比|比べ|見比べ|について|に関して).*$")
_TARGET_SPLIT = re.compile(r"\s*(?:と|、|，|,|／|/|\b[Vv][Ss]\.?\b|ＶＳ|対)\s*")


def split_targets(theme: str) -> list[dict]:
    """LLM を使えないときの比べる対象: テーマの「A と B の比較」「A vs B」から A・B を取り出す。"""
    head = _TARGET_TAIL.sub("", (theme or "").strip())
    names = [x.strip(" 　。、の") for x in _TARGET_SPLIT.split(head)]
    names = [x for x in names if 1 <= len(x) <= 40]
    return [{"name": x} for x in names[:forms.TARGETS[1]]] if len(names) >= 2 else []


def n_items(depth: str) -> int:
    return max(forms.ITEMS[0], min(forms.ITEMS[1], DEPTHS[depth]["aspects"]))


def n_events(depth: str) -> int:
    return max(2, min(forms.EVENTS[1], DEPTHS[depth]["aspects"] - 2))


def plan_targets(r: dict) -> list[str]:
    """比較表の対象（表の列）: 飛ばしていない観点の見出し。"""
    return [a["title"] for a in r["plan"].get("aspects") or [] if not a.get("skip")]


def _plan_prompt(r: dict, docs: str, n_docs: int, web_on: bool) -> str:
    form = r["form"]
    common = dict(theme=r["theme"], purpose=r["purpose"] or "（指定なし）", n_docs=n_docs, docs=docs,
                  web_schema=(forms.WEB_SCHEMA if form != "overview" else PLAN_WEB_SCHEMA) if web_on else "",
                  web_rules=PLAN_WEB_RULES if web_on else "")
    if form == "compare":
        return forms.PLAN_COMPARE.format(t_min=forms.TARGETS[0], t_max=forms.TARGETS[1], i_min=forms.ITEMS[0],
                                         i_max=n_items(r["depth"]), **common)
    if form == "timeline":
        return forms.PLAN_TIMELINE.format(n=n_events(r["depth"]), **common)
    f = FORMS[form]
    return PLAN_PROMPT.format(form=f["label"], form_desc=f["desc"], n=DEPTHS[r["depth"]]["aspects"], **common)


def _plan_from(r: dict, data: dict) -> tuple[list[dict], dict]:
    """LLM の計画（JSON）を観点の並びと形ごとの項目（比較表の項目・年表の対象と期間）にする。"""
    form, n = r["form"], DEPTHS[r["depth"]]["aspects"]
    if form == "compare":
        items = clean_items(data.get("items"), limit=n_items(r["depth"]))
        targets = compare_aspects(data.get("targets"), items)
        return (targets if len(targets) >= 2 else []), ({"items": items} if items else {})
    if form == "timeline":
        extra = {"subject": str(data.get("subject") or "").strip()[:60],
                 "period": {"from": str(data.get("from") or "").strip()[:30], "to": str(data.get("to") or "").strip()[:30]}}
        return clean_aspects(data.get("events"), limit=min(forms.EVENTS[1], n_events(r["depth"]) + 2)), extra
    return clean_aspects(data.get("aspects"), limit=min(MAX_ASPECTS, n + 2)), {}


def _plan_fallback(r: dict, extra: dict) -> tuple[list[dict], dict]:
    """LLM を使えない・読み取れないときの計画（決まった観点・テーマから取り出した対象・決まった出来事）。"""
    form = r["form"]
    if form == "compare":
        items = extra.get("items") or list(forms.GENERIC_ITEMS)[:n_items(r["depth"])]
        return compare_aspects(split_targets(r["theme"]), items), {"items": items}
    if form == "timeline":
        subject = extra.get("subject") or r["theme"].replace("\n", " ")[:60]
        events = [{"title": t, "question": q.format(t=subject)} for t, q in forms.GENERIC_EVENTS]
        return clean_aspects(events), {"subject": subject,
                                       "period": extra.get("period") or {"from": "", "to": ""}}
    return generic_aspects(r["theme"], DEPTHS[r["depth"]]["aspects"]), {}


def guess_form(theme: str) -> str:
    """テーマの言葉から向いている形（「比較」「違い」→ 比較表、「経緯」「推移」「いつ」→ 時系列、ほかは概要）。"""
    for form, pattern in FORM_HINTS.items():
        if re.search(pattern, theme or ""):
            return form
    return "overview"


def usable_form(form: str) -> str:
    return form if form in FORMS and FORMS[form]["ready"] else "overview"


def _origin(body: dict) -> dict:
    """相談から始めた調査: その相談と回答（報告書の頭と一覧に出す）。"""
    src = body.get("from_chat") if isinstance(body.get("from_chat"), dict) else {}
    chat = db.get_chat(str(src.get("chat_id") or "")) if src.get("chat_id") else None
    if not chat:
        return {}
    return {"kind": "chat", "chat_id": chat["id"], "message_id": str(src.get("message_id") or "")[:40],
            "title": chat["title"][:80]}


def create(body: dict) -> dict:
    """依頼を受けて登録し、計画を作り始める（裏で LLM 1 回）。"""
    cfg = load_config()
    theme = str(body.get("theme") or "").strip()[:1000]
    if not theme:
        raise ValueError("テーマを入れてください")
    depth = body.get("depth") if body.get("depth") in DEPTHS else cfg["research"].get("depth", "standard")
    mode = body.get("mode") if body.get("mode") in ("auto", "local", "cloud") else cfg["policy"]["chat_mode"]
    form = usable_form(body.get("form") if body.get("form") in FORMS else guess_form(theme))
    scope = folders.clean_scope(body.get("scope") if isinstance(body.get("scope"), dict) else {})
    allowed, doc_sens = scope_docs(scope, mode)
    if not allowed:
        raise ValueError("範囲に調べられる文書がありません（文書を取り込むか、範囲・モードを見直してください）")
    external = clean_external(body.get("external"), cfg)
    rid = db.new_id("r")
    t = db.now()
    origin = _origin(body)
    db.write("INSERT INTO research(id,title,theme,purpose,scope,form,depth,mode,status,budget,sensitivity,"
             "auto_start,origin,external,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (rid, theme.replace("\n", " ")[:40], theme, str(body.get("purpose") or "").strip()[:300],
              json.dumps(scope, ensure_ascii=False), form, depth, mode, "planning", budget_for(cfg, depth),
              data_sensitivity(allowed, doc_sens), int(bool(body.get("auto_start"))),
              json.dumps(origin, ensure_ascii=False), json.dumps(external, ensure_ascii=False), t, t))
    opts = plan_opts(body)
    if opts:                            # 前に読んだ段落も読み直す（v0.26.0）・時間の上限（v0.27.0）。計画の画面でも変えられる
        update(rid, plan=opts)
    log(rid, "依頼", f"テーマ「{theme[:80]}」・{DEPTHS[depth]['label']}・範囲 {len(allowed)} 文書"
        + (f"・相談「{origin['title'][:30]}」から" if origin else "")
        + (f"・指定資料（URL {len(external['urls'])} 件・ファイル {len(external['doc_ids'])} 件）"
           if external["urls"] or external["doc_ids"] else ""))
    _start_planning(rid)
    return get(rid)


def plan_opts(body: dict) -> dict:
    """依頼の選択のうち計画に残すもの: reread（前に読んだ段落も読み直す）・time_limit（時間の上限。分）。"""
    out: dict = {}
    if body.get("reread"):
        out["reread"] = True
    limit = rtime.clean_limit(body.get("time_limit"))
    if limit:
        out["time_limit"] = limit
    return out


def create_planned(body: dict, plan: dict, warnings: list[str], origin: dict) -> dict:
    """計画のできた依頼を登録する（ひな形から。計画を作る LLM は使わず、計画の確認から始める）。
    plan: {aspects: [{title, question, keywords, web, web_queries}], items（比較表）, subject（時系列）}"""
    cfg = load_config()
    theme = str(body.get("theme") or "").strip()[:1000]
    if not theme:
        raise ValueError("テーマを入れてください")
    depth = body.get("depth") if body.get("depth") in DEPTHS else cfg["research"].get("depth", "standard")
    mode = body.get("mode") if body.get("mode") in ("auto", "local", "cloud") else cfg["policy"]["chat_mode"]
    form = usable_form(body.get("form") if body.get("form") in FORMS else guess_form(theme))
    scope = folders.clean_scope(body.get("scope") if isinstance(body.get("scope"), dict) else {})
    allowed, doc_sens = scope_docs(scope, mode)
    if not allowed:
        raise ValueError("範囲に調べられる文書がありません（文書を取り込むか、範囲・モードを見直してください）")
    raw = [dict(a) for a in plan.get("aspects") or [] if isinstance(a, dict)]
    extra: dict = {}
    if form == "compare":
        items = clean_items(plan.get("items")) or list(forms.GENERIC_ITEMS)[:n_items(depth)]
        aspects = compare_aspects([dict(a, name=a.get("title")) for a in raw], items)
        extra = {"items": items}
    elif form == "timeline":
        subject = str(plan.get("subject") or "").strip()[:60] or theme.replace("\n", " ")[:60]
        aspects = clean_aspects([dict(a, question=str(a.get("question") or "").strip()
                                      or event_question(subject, str(a.get("title") or "")))
                                 for a in raw], limit=forms.EVENTS[1])
        extra = {"subject": subject, "period": {"from": "", "to": ""}}
    else:
        aspects = clean_aspects(raw)
    if not aspects:
        raise ValueError(f"ひな形に{FORMS[form]['unit']}がありません")
    web_on = websearch.enabled(cfg)
    fill_queries(theme, aspects, web_on)
    rid = db.new_id("r")
    t = db.now()
    sens = data_sensitivity(allowed, doc_sens)
    db.write("INSERT INTO research(id,title,theme,purpose,scope,form,depth,mode,status,plan,budget,sensitivity,"
             "origin,warnings,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (rid, theme.replace("\n", " ")[:40], theme, str(body.get("purpose") or "").strip()[:300],
              json.dumps(scope, ensure_ascii=False), form, depth, mode, "plan",
              json.dumps({"aspects": aspects, **extra, **plan_opts(body)}, ensure_ascii=False),
              total_budget(cfg, depth, aspects, {}), sens, json.dumps(origin, ensure_ascii=False),
              json.dumps(list(warnings), ensure_ascii=False), t, t))
    unit = FORMS[form]["unit"]
    log(rid, "依頼", f"テーマ「{theme[:80]}」・{DEPTHS[depth]['label']}・範囲 {len(allowed)} 文書"
        + (f"・ひな形「{origin.get('title', '')[:30]}」から" if origin.get("kind") == "template" else ""))
    log(rid, "計画", f"{unit} {len(aspects)} 件" + (f"・項目 {len(extra.get('items') or [])} 件" if form == "compare" else "")
        + "（ひな形の計画。LLM は使いません）"
        + (f"・社内＋Web {sum(1 for a in aspects if a.get('web'))} 件" if any(a.get("web") for a in aspects) else ""))
    return get(rid)


def clean_external(value, cfg: dict, old: dict | None = None) -> dict:
    """依頼で渡した URL（最大 10 件）・ファイル（取り込み済みの文書）。URL は Web を入れたときだけ受け付ける。"""
    value = value if isinstance(value, dict) else {}
    old = dict(old or {})
    urls: list[str] = []
    for u in value.get("urls") or [] if isinstance(value.get("urls"), list) else []:
        u = str(u or "").strip()
        if not u:
            continue
        try:
            u = websearch.check_url(u)
        except websearch.WebError as e:
            raise ValueError(str(e)) from e
        if u not in urls:
            urls.append(u)
    if len(urls) > websearch.MAX_URLS:
        raise ValueError(f"URL は {websearch.MAX_URLS} 件までです")
    if urls and not websearch.enabled(cfg):
        raise ValueError("URL を使うには、設定 › 調査 › 外部の事実 で Web 検索を入れてください")
    ids = []
    for d in value.get("doc_ids") or [] if isinstance(value.get("doc_ids"), list) else []:
        d = str(d or "")
        doc = db.get_doc(d) if d and d not in ids else None
        if not doc:
            continue
        if doc.get("sensitivity") != "public":      # 外部の資料は公開の文書だけ（社外秘は範囲に入れて調べる）
            raise ValueError(f"「{doc['title'][:40]}」は社外秘の文書のため、外部の資料には使えません。"
                             "社外秘の資料は調べる範囲に入れてください")
        websearch.register_file(d)
        ids.append(d)
    return {"urls": urls, "doc_ids": ids[:20], "fetched": dict(old.get("fetched") or {}),
            "notes": list(old.get("notes") or [])}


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
    warnings: list[str] = []
    title, aspects, extra, calls = "", [], {}, 0
    if not allowed:
        update(rid, status="failed", error="範囲に調べられる文書がありません")
        return
    web_on = websearch.enabled(cfg)
    form = r["form"] if r["form"] in FORMS else "overview"
    r["form"] = form
    unit = FORMS[form]["unit"]
    if prof:
        docs, n_docs = _doc_lines(allowed)
        # 設定で直る失敗（思考で上限・つながらない・毎回タイムアウトなど）は 1 回で止める。決まった観点に逃げて
        # 読み始めると、同じ失敗で回数を使い切るため（v0.24.0）。たまたまの失敗は、いままでどおり決まった観点で続ける
        used = int(r["calls"] or 0)
        caller = Caller(rid, cfg, prof, used + max(1, r["budget"]), used, lambda: None, pause_config=1)
        try:
            data, info = caller.json(_plan_prompt(r, docs, n_docs, web_on), sensitivity=sens)
            calls = caller.used
            if isinstance(data, dict):
                title = str(data.get("title") or "").strip()[:40]
                aspects, extra = _plan_from(r, data)
            if not aspects:
                warnings.append(f"LLM の計画を読み取れなかったため、決まった{unit}で計画しました"
                                + (f"（{info.get('reason')}）" if isinstance(info, dict) and info.get("reason") else ""))
        except Paused as pz:
            cur = get(rid)
            if cur and cur["status"] == "planning":
                pinfo = pause_info(pz.info, stage="plan")
                update(rid, status="paused", pause=pinfo, calls=caller.used, sensitivity=sens, profile=prof,
                       finished_at=db.now())
                log(rid, "止まりました", _pause_line(pinfo))
            return
        except LLMError as e:
            calls = caller.used
            warnings.append(f"計画の作成に LLM を使えなかったため、決まった{unit}で計画しました: {e}")
    else:
        warnings.append(no_llm_reason(llm, r["mode"], sens))
    _finish_plan(rid, r, cfg, title=title, aspects=aspects, extra=extra, calls=calls, sens=sens, prof=prof,
                 warnings=warnings, web_on=web_on)


def _finish_plan(rid: str, r: dict, cfg: dict, *, title: str, aspects: list[dict], extra: dict, calls: int,
                 sens: str, prof: str | None, warnings: list[str], web_on: bool) -> None:
    """計画を保存して「計画待ち」にする（計画が無ければ決まった観点）。依頼で自動で始める指定なら始める。"""
    form = r["form"]
    unit = FORMS[form]["unit"]
    fallback = not aspects
    if fallback:
        aspects, extra = _plan_fallback(r, extra)
        if form == "compare" and len(aspects) < 2:
            warnings.append("比べる対象を決められませんでした。計画の画面で対象を 2 つ以上入れてください")
    fill_queries(r["theme"], aspects, web_on)
    cur = get(rid)
    if not cur or cur["status"] != "planning":          # 計画の作成中に中止・削除された
        return
    keep = {k: v for k, v in (cur.get("plan") or {}).items() if k in ("reread", "time_limit") and v}
    update(rid, title=title or r["title"], plan={"aspects": aspects, **extra, **keep}, calls=calls, sensitivity=sens,
           profile=prof or "", status="plan", warnings=warnings,
           budget=total_budget(cfg, r["depth"], aspects, r["external"]) + max(0, int(calls or 0) - 1))
    n_web = sum(1 for a in aspects if a.get("web"))
    log(rid, "計画", f"{unit} {len(aspects)} 件"
        + (f"・項目 {len(extra.get('items') or [])} 件" if form == "compare" else "")
        + f"（{'決まった' + unit if fallback else 'LLM が提案'}）"
        + (f"・社内＋Web {n_web} 件" if n_web else ""))
    if r["auto_start"]:
        try:
            start(rid)
        except ValueError as e:                     # 比較表で対象が足りないなど: 計画の画面で直してもらう
            log(rid, "開始", f"自動では始めませんでした: {e}")


def fill_queries(theme: str, aspects: list[dict], web_on: bool) -> None:
    """「社内＋Web」の観点に検索語が無ければ、観点の質問から作る。Web を切ってあれば「社内だけ」にする。"""
    for a in aspects:
        if not web_on:
            a["web"], a["web_queries"] = False, []
        elif a.get("web") and not a.get("web_queries"):
            q = websearch.fallback_query(theme, a)
            a["web_queries"] = [q] if q else []


def edit_plan(rid: str, body: dict) -> dict:
    """計画を直す（計画待ちのとき）。調査中・順番待ちのときは「この観点を飛ばす」だけ受け付ける。
    比較表は対象（観点）と項目、時系列は年表の対象・期間・拾う出来事の種類（観点）を直せる。"""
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
                log(rid, "指示", f"{FORMS.get(r['form'], FORMS['overview'])['unit']}「{a['title']}」を飛ばす")
        return get(rid)
    if r["status"] != "plan":
        raise ValueError("計画を直せるのは、調査を始める前（計画待ち）だけです")
    cfg = load_config()
    form = r["form"] if r["form"] in FORMS else "overview"
    fields: dict = {}
    plan = dict(r["plan"])
    aspects = plan.get("aspects") or []
    changed = False
    if form == "compare" and "items" in body:
        items = clean_items(body.get("items"))
        if not items:
            raise ValueError("比べる項目を 1 つ以上入れてください")
        plan["items"] = items
        changed = True
    if form == "timeline":
        old_subject = plan.get("subject") or r["theme"][:60]
        if isinstance(body.get("subject"), str):
            plan["subject"] = body["subject"].strip()[:60]
            changed = True
            new_subject = plan["subject"] or r["theme"][:60]
            for a in aspects:                   # 決まった形の質問は、対象に合わせて作り直す
                if a.get("question") == event_question(old_subject, a["title"]):
                    a["question"] = event_question(new_subject, a["title"])
        if isinstance(body.get("period"), dict):
            plan["period"] = {k: str(body["period"].get(k) or "").strip()[:30] for k in ("from", "to")}
            changed = True
    if "aspects" in body:
        raw = body.get("aspects")
        if form == "compare":
            aspects = compare_aspects(raw, plan.get("items") or [])
            if len(aspects) < 1:
                raise ValueError("比べる対象を入れてください")
        elif form == "timeline":
            old = {a["id"]: a for a in aspects}
            subject = plan.get("subject") or r["theme"][:60]
            fixed = []
            for a in raw if isinstance(raw, list) else []:
                if not isinstance(a, dict):
                    continue
                a = dict(a)
                o = old.get(str(a.get("id") or ""))
                title = str(a.get("title") or "").strip()
                if not str(a.get("question") or "").strip() or \
                        (o and o["title"] != title and str(a.get("question") or "") == o["question"]):
                    a["question"] = event_question(subject, title)
                fixed.append(a)
            aspects = clean_aspects(fixed, limit=forms.EVENTS[1])
        else:
            aspects = clean_aspects(raw)
        if not aspects:
            raise ValueError(f"{FORMS[form]['unit']}を 1 つ以上入れてください")
        changed = True
    elif form == "compare" and "items" in body:
        aspects = compare_aspects(aspects, plan["items"])          # 質問を項目に合わせる
    if changed:
        fill_queries(r["theme"], aspects, websearch.enabled(cfg))
        plan["aspects"] = aspects
        fields["plan"] = plan
    if isinstance(body.get("reread"), bool):       # 前に読んだ段落も読み直す（v0.26.0）
        if body["reread"]:
            plan["reread"] = True
        else:
            plan.pop("reread", None)
        fields["plan"] = plan
    if "time_limit" in body:                       # 時間の上限（v0.27.0。分。0・空は上限なし）
        limit = rtime.clean_limit(body.get("time_limit"))
        if limit:
            plan["time_limit"] = limit
        else:
            plan.pop("time_limit", None)
        fields["plan"] = plan
    if isinstance(body.get("title"), str) and body["title"].strip():
        fields["title"] = body["title"].strip()[:60]
    depth = r["depth"]
    if body.get("depth") in DEPTHS:
        fields["depth"] = depth = body["depth"]
    external = r["external"]
    if isinstance(body.get("external"), dict):
        fields["external"] = external = clean_external(body["external"], cfg, r["external"])
    if fields:
        fields["budget"] = total_budget(cfg, depth, aspects, external)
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
    active = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    if r["form"] == "compare":
        if len(active) < forms.TARGETS[0]:
            raise ValueError(f"比べる対象を {forms.TARGETS[0]} つ以上入れてください")
        if not r["plan"].get("items"):
            raise ValueError("比べる項目を 1 つ以上入れてください")
    if not active:
        raise ValueError(f"調べる{FORMS.get(r['form'], FORMS['overview'])['unit']}がありません")
    update(rid, status="queued", queued_at=db.now(), error="",
           budget=total_budget(cfg, r["depth"], r["plan"].get("aspects") or [], r["external"])
           + max(0, int(r["calls"] or 0) - 1))      # 計画で止まって続けたときの、失敗した計画の呼び出しの分
    log(rid, "開始", "順番待ちに入れました" if RUNNER.busy() else "調査を始めます")
    RUNNER.enqueue(rid)
    return get(rid)


def _pause_research(rid: str, info: dict, *, used: int) -> None:
    """LLM の失敗が続いたので止める: 調べていた観点を「止まった」にし、理由と直し方を残す（v0.24.0）。
    集めた事実と読めた段落はそのまま。報告書は書かない（［ここまでで書く］で書く）。"""
    r = get(rid)
    aid = ""
    ids = set((r.get("job") or {}).get("aspects") or []) or None
    for a in r["plan"].get("aspects") or []:
        if a.get("status") == "running":
            patch_aspect(rid, a["id"], status="paused")
            aid = a["id"]
        elif a.get("status") == "done" and a.get("unread") and (ids is None or a["id"] in ids):
            patch_aspect(rid, a["id"], status="paused")      # 続いた失敗の前の分（読めなかった段落がある観点）
    pz = pause_info(info, stage="read", facts=len(facts_of(rid)), aspect=aid)
    if info.get("empty"):
        pz["empty"] = True
    update(rid, status="paused", pause=pz, calls=used, finished_at=db.now())
    job = r.get("job") or {}
    log(rid, "止まりました", (f"{job.get('label')}: " if job.get("label") else "") + _pause_line(pz)
        + (f"（事実 {pz['facts']} 件・読めた段落はそのまま。直してから［続きから］で続けられます）"
           if not info.get("empty") else "（事実を 1 件も集められませんでした）"))


def _paused(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] != "paused":
        raise ValueError("止まっている調査ではありません")
    return r


def continue_research(rid: str) -> dict:
    """止まった調査を続きから: 計画の前で止まったら計画を作り直し、事実を集める途中なら、止まった観点の
    読めなかった段落から読む（読めた段落と事実はそのまま。回数は止まるまでに使った分を引いた残り）。"""
    with db._write_lock:
        r = _paused(rid)
        pz = r["pause"] or {}
        if pz.get("stage") == "plan":
            update(rid, status="planning", pause={}, error="", finished_at=None)
            log(rid, "続きから", "計画を作り直します")
            planning = True
        else:
            plan = r["plan"]
            if pz.get("empty"):              # 事実が 1 件も無い: 調べ終えた観点も、読めなかった段落を読み直す
                ids = set((r.get("job") or {}).get("aspects") or []) or None
                for a in plan.get("aspects") or []:
                    if (ids is None or a["id"] in ids) and a.get("status") == "done" and not a.get("skip"):
                        a["status"] = "paused"
            back = max(0, int(pz.get("count") or 0))       # 止まる原因になった失敗の分は、続きからの上限に足す
            job = r.get("job") or {}
            if job:
                job = dict(job, allot=int(job.get("allot") or 0) + back)
            update(rid, plan=plan, status="queued", pause={}, error="", queued_at=db.now(), finished_at=None,
                   budget=int(r["budget"]) + back, job=job)
            planning = False
    if planning:
        _start_planning(rid)
    else:
        RUNNER.enqueue(rid)
    return get(rid)


def finish_paused(rid: str) -> dict:
    """止まった調査を［ここまでで書く］: 残りは読まずに、集めた事実で報告書（調べ直しはその節）を書く。
    計画の前で止まったときは、決まった観点で計画する（計画の画面で直してから始める）。"""
    with db._write_lock:
        r = _paused(rid)
        pz = r["pause"] or {}
        if pz.get("stage") == "plan":
            cfg = load_config()
            allowed, doc_sens = scope_docs(r["scope"], r["mode"])
            sens = data_sensitivity(allowed, doc_sens)
            update(rid, status="planning", pause={}, error="", finished_at=None)
            r = get(rid)
            r["form"] = r["form"] if r["form"] in FORMS else "overview"
            warnings = list(r["warnings"]) + [f"計画を作る LLM が止まったため、決まった{FORMS[r['form']]['unit']}で計画しました"
                                              f"（{pz.get('reason') or ''}）"]
            log(rid, "計画", "決まった観点で計画します（LLM は使いません）")
            planning = True
        else:
            if not r.get("job") and not facts_of(rid):
                raise ValueError("まだ事実がありません。直してから［続きから］で読むか、［やめる］で終えてください")
            update(rid, status="queued", pause=dict(pz, finish=True), queued_at=db.now(), finished_at=None)
            planning = False
    if planning:
        _finish_plan(rid, r, cfg, title="", aspects=[], extra={}, calls=int(r["calls"] or 0), sens=sens,
                     prof=r["profile"] or None, warnings=warnings, web_on=websearch.enabled(cfg))
    else:
        RUNNER.enqueue(rid)
    return get(rid)


def abandon(rid: str) -> dict:
    """止まった調査を［やめる］: 報告書を作らずに終える（集めた事実は残る。調べ直しは［続きから］か［ここまでで書く］）。"""
    with db._write_lock:
        r = _paused(rid)
        if r.get("job"):
            raise ValueError("止まった調べ直しは、［続きから］か［ここまでで書く］で終えてください（報告書はそのまま残ります）")
        pz = r["pause"] or {}
        update(rid, status="failed", pause={}, finished_at=db.now(),
               error=f"LLM が止まったため、報告書を作らずに終えました: {pz.get('reason') or ''}"[:500])
    log(rid, "中止", "止まった調査を、報告書を作らずに終えました")
    return get(rid)


def stop(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] == "running":
        RUNNER.request_stop(rid)
        log(rid, "指示", "中止（報告書は前の版のままにします）" if (r.get("job") or {}).get("kind") == "update"
            else "中止（集めた事実で報告書を作ります）")
    elif r["status"] == "paused":
        return abandon(rid)
    elif r["status"] in ("queued", "planning", "plan"):
        RUNNER.dequeue(rid)
        if r["status"] == "queued" and r.get("job"):       # 始まる前の調べ直し・追調査: 取りやめて元に戻す
            _cancel_job(rid)
            return get(rid)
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
    keys = [x["ledger"] for x in db.query("SELECT DISTINCT ledger FROM research_facts WHERE research_id=? AND "
                                          "checked_at>0", (rid,))]
    db.write_many([("DELETE FROM research_facts WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_log WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_sent WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_calls WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_reads WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_versions WHERE research_id=?", (rid,)),
                   ("DELETE FROM research_schedules WHERE research_id=?", (rid,)),
                   ("DELETE FROM research WHERE id=?", (rid,))])
    ledger.forget(rid, keys)        # 誤りの印は台帳に残る。人が確かめた印は残りの調査から作り直す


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


NEAR_USE = 0.9           # 近い引用（v0.19.0）: これ以上なら、引用を本文の言葉に差し替えて使う
NEAR_SHOW = 0.7          # これ以上なら、落とした事実に「近い」の印を付けて人へ回す（3-3 の［使う］）
_NEAR_NUM = re.compile(r"\d+")
_NEAR_NEG = re.compile(r"な(?:い|く|かっ|し)|ませ|ず|未|不|無|非")     # 打ち消しの言葉（「した」と「しなかった」を分ける）


def _norm_map(text: str) -> tuple[str, list[int]]:
    """_norm と同じ正規化をした文字列と、その各文字が元の文字列の何文字目から来たか。"""
    out, pos = [], []
    for i, ch in enumerate(text or ""):
        for c in unicodedata.normalize("NFKC", ch).lower():
            if not _QUOTE_STRIP.match(c):
                out.append(c)
                pos.append(i)
    return "".join(out), pos


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _near_parts(s: str) -> tuple[list[str], int]:
    t = unicodedata.normalize("NFKC", s or "").replace(",", "")
    return sorted(_NEAR_NUM.findall(t)), len(_NEAR_NEG.findall(t))


def near_quote(quote: str, text: str) -> dict | None:
    """引用が本文にそのまま無いとき、本文のいちばん近い区間（LLM 0 回）。
    近さ = 引用と、本文の同じくらいの長さの区間との、2 文字ずつの重なり（ダイス係数 0〜1）のうち最大のもの。
    戻り値: {score, span（本文の言葉そのまま）, why（"num" 数字が違う・"neg" 打ち消しが違う・"" 同じ）} / 近い所が無ければ None。
    「…」で省いた引用は扱わない（順に探す確認だけ）。"""
    if not quote or re.search(r"…|\.\.\.|（中略）", quote):
        return None
    q = _norm(quote)
    if len(q) < 6:
        return None
    body, pos = _norm_map(text)
    if not body:
        return None
    qg = _bigrams(q)
    n = len(q)
    grams = [body[i:i + 2] for i in range(len(body) - 1)]
    best, at, size = 0.0, 0, n

    def dice(i: int, L: int) -> float:
        w = set(grams[i:i + L - 1])
        return 2 * len(qg & w) / max(1, len(qg) + len(w))

    for i in range(0, max(1, len(body) - n + 1)):          # まず同じ長さで探し、
        s = dice(i, n)
        if s > best:
            best, at = s, i
    if best < NEAR_SHOW - 0.15:
        return None
    d = max(1, n // 8)                                     # 見つかった所の前後で、始まりと長さを少しずつ動かす
    for i in range(max(0, at - d), min(len(body) - 1, at + d) + 1):
        for L in range(max(2, n - d), n + d + 1):
            if i + L > len(body):
                break
            s = dice(i, L)
            if s > best + 1e-9:
                best, at, size = s, i, L
    if best < NEAR_SHOW:
        return None
    a, b = pos[at], pos[min(len(pos) - 1, at + size - 1)] + 1
    stops = "。、，,．！？!?\n"
    a2 = a        # 語の途中で切れないよう、近くの句読点まで広げる（数字・打ち消しの言葉はまたがない）
    while a2 > 0 and a - a2 < 4 and text[a2 - 1] not in stops:
        a2 -= 1
    if (a2 == 0 or text[a2 - 1] in stops) and _near_parts(text[a2:a]) == ([], 0):
        a = a2
    else:                                   # 前に句読点が無ければ、区間の頭の切れ端（「生し、」）を落とす
        cut = next((k for k in range(a, min(b, a + 4)) if text[k] in stops), -1)
        if cut >= 0:
            a = cut + 1
    b2 = b
    while b2 < len(text) and b2 - b < 4 and text[b2] not in stops:
        b2 += 1
    if (b2 == len(text) or text[b2] in stops) and _near_parts(text[b:b2]) == ([], 0):
        b = b2
    if b < len(text) and text[b] in "。！？!?":            # 文の終わりの句点も含める
        b += 1
    if "\n" not in quote.strip():          # 引用が 1 行なら、端で改行をまたいだ切れ端（見出し等）を落とす
        edge = max(8, (b - a) // 4)
        k = text.find("\n", a, b)
        if 0 <= k and k - a <= edge and text[k + 1:b].strip():
            a = k + 1
        k = text.rfind("\n", a, b)
        if 0 <= k and b - k <= edge and text[a:k].strip():
            b = k
    if not re.search(r"[。！？!?]", quote.strip().rstrip("。！？!? ")):   # 引用が 1 文なら、文の終わりをまたいだ切れ端
        edge = max(8, (b - a) // 4)                    # （LLM の言い回し「…とのこと」の分だけ次の文の頭まで入った等）を落とす
        ends = [m.end() for m in re.finditer(r"[。！？!?]", text[a:b])]
        if ends and a + ends[-1] < b and b - (a + ends[-1]) <= edge and text[a:a + ends[-1]].strip():
            b = a + ends[-1]
        ends = [m.end() for m in re.finditer(r"[。！？!?]", text[a:b])]
        if ends and a + ends[0] < b and ends[0] <= edge and text[a + ends[0]:b].strip():
            a = a + ends[0]
    span = text[a:b].strip()
    if not span or not quote_in(span, text):
        return None
    nq, gq = _near_parts(quote)
    ns, gs = _near_parts(span)
    why = "num" if nq != ns else "neg" if gq != gs else ""
    return {"score": round(best, 3), "span": span[:500], "why": why}


def check_quote(quote: str, text: str) -> tuple[bool, str, dict | None]:
    """引用の確認（v0.19.0）: (使うか, 報告書に載せる引用, 近い引用の情報)。
    そのまま本文にある → 使う。近さ 0.9 以上で数字・打ち消しが同じ → 本文の言葉に差し替えて使う。
    0.7 以上 → 落とすが「近い」の印（人が［使う］で拾える）。それより遠い → 落とす。"""
    if quote_in(quote, text):
        return True, quote, None
    near = near_quote(quote, text)
    if not near:
        return False, quote, None
    info = {"score": near["score"], "llm": quote[:500], "span": near["span"], "why": near["why"]}
    if near["score"] >= NEAR_USE and not near["why"]:
        return True, near["span"], dict(info, used=True)
    return False, quote, dict(info, used=False)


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


_REF_DATES: dict[str, tuple | None] = {}


def doc_ref_date(doc_id: str) -> tuple | None:
    """年の無い日付を補う、文書の日付（題名・冒頭・Web のページの公開日の順に探し、無ければ取り込んだ日）。"""
    if doc_id in _REF_DATES:
        return _REF_DATES[doc_id]
    if len(_REF_DATES) > 5000:
        _REF_DATES.clear()
    doc = db.get_doc(doc_id) or {}
    head = db.one("SELECT text FROM chunks WHERE doc_id=? ORDER BY ord LIMIT 1", (doc_id,))
    e = websearch.external_docs([doc_id]).get(doc_id) or {}
    ref = forms.ref_date(doc.get("title") or "", (head["text"] if head else "")[:400], e.get("published") or "")
    if not ref and doc.get("created_at"):
        t = time.localtime(float(doc["created_at"]))
        ref = (t.tm_year, t.tm_mon)
    _REF_DATES[doc_id] = ref
    return ref


def _value_ok(value: str, quote: str) -> bool:
    """比較表の値の数値が、引用（本文にあると確かめた文）にあるか（1,200 と 1200 は同じとみなす）。"""
    nums = lambda s: set(re.findall(r"\d+(?:\.\d+)?", forms.value_key(s)))     # noqa: E731
    return nums(value) <= nums(quote)


def _bullets(xs: list[str]) -> str:
    return "\n".join(f"- {x}" for x in xs)


def _extract(caller: Caller, r: dict, a: dict, chunks: list[dict], known: list[str], follow: bool,
             items: list[str] | None = None) -> dict:
    """段落から事実を抜き出す。形ごとに頼む形を変える: 概要は主張と引用、比較表は対象・項目・値・引用、
    時系列は日付・出来事・引用（日付はプログラムで読み直す）。事実ごとの data に形ごとの値を入れる。"""
    # 外部のページ（公開）でも、これまでに分かったこと（社内の事実）を一緒に渡すので、調査の区分に従う
    sens = "internal" if r["sensitivity"] != "public" or any(c["sensitivity"] != "public" for c in chunks) \
        else "public"
    known_block = ""
    if known:
        known_block = "\n# これまでに分かったこと\n" + "\n".join(f"- {k[:160]}" for k in known[-12:]) + "\n"
    if follow:
        known_block += "（追加の検索の結果です）\n"
    form = r.get("form") if r.get("form") in FORMS else "overview"
    per_chunk = forms.PER_CHUNK.get(form, PER_CHUNK)
    targets: list[str] = []
    item_names: list[str] = []
    if form == "compare":
        targets = plan_targets(r) or [a["title"]]
        item_names = list(items or r["plan"].get("items") or [])
        prompt = forms.EXTRACT_COMPARE.format(theme=r["theme"], targets=_bullets(targets), items=_bullets(item_names),
                                              known=known_block, passages=_passages(chunks), per_chunk=per_chunk)
    elif form == "timeline":
        p = r["plan"].get("period") or {}
        period = (f"\n# 期間\n{p.get('from') or '（始めの指定なし）'}〜{p.get('to') or '（終わりの指定なし）'}\n"
                  if p.get("from") or p.get("to") else "")
        prompt = forms.EXTRACT_TIMELINE.format(theme=r["theme"], subject=r["plan"].get("subject") or r["theme"],
                                               question=a["question"], period=period, known=known_block,
                                               passages=_passages(chunks), per_chunk=per_chunk)
    else:
        prompt = EXTRACT_PROMPT.format(theme=r["theme"], question=a["question"], known=known_block,
                                       passages=_passages(chunks), per_chunk=per_chunk)
    out = {"facts": [], "missing": "", "query": "", "error": "", "rows": [], "partial": False}
    try:
        data, info = caller.json(prompt, sensitivity=sens)
    except LLMError as e:
        out["error"] = str(e)
        return out
    if not isinstance(data, dict):
        out["error"] = (info or {}).get("reason") or "結果（JSON）を読み取れませんでした"
        return out
    info = info if isinstance(info, dict) else {}
    rows = [row for row in (data.get("facts") if isinstance(data.get("facts"), list) else []) if isinstance(row, dict)]
    out["rows"] = rows
    # 途中で切れて取り出した結果（後ろの段落の事実が欠けているかもしれない）は、読みの記録に残さない（v0.26.0）
    out["partial"] = bool(info.get("salvaged") or info.get("finish") == "length")
    out["facts"] = _facts_from_rows(r, a, chunks, rows, items)
    out["missing"] = str(data.get("missing") or "").strip()[:300]
    out["query"] = str(data.get("query") or "").strip()[:200]
    return out


def _facts_from_rows(r: dict, a: dict, chunks: list[dict], rows: list[dict], items: list[str] | None = None) -> list[dict]:
    """LLM が返した事実の行（i は段落の番号）を事実にする: 引用を本文で確かめ、形ごとの値（比較表の対象・項目・値、
    時系列の日付）を読む。読みを使い回すとき（v0.26.0）も同じ処理で、引用はいまの本文でもう一度確かめる。"""
    form = r.get("form") if r.get("form") in FORMS else "overview"
    per_chunk = forms.PER_CHUNK.get(form, PER_CHUNK)
    targets: list[str] = []
    item_names: list[str] = []
    if form == "compare":
        targets = plan_targets(r) or [a["title"]]
        item_names = list(items or r["plan"].get("items") or [])
    facts: list[dict] = []
    per: dict[int, int] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("i")) - 1
        except (TypeError, ValueError):
            continue
        quote = str(row.get("quote") or "").strip().strip("「」")[:500]
        if not (0 <= i < len(chunks)) or per.get(i, 0) >= per_chunk:
            continue
        verified, quote, near = check_quote(quote, chunks[i]["text"])
        extra: dict = {}
        if form == "compare":
            t = forms.match_name(str(row.get("target") or ""), targets)
            it = forms.match_name(str(row.get("item") or ""), item_names)
            value = re.sub(r"\s+", " ", str(row.get("value") or "")).strip().strip("。")[:80]
            if not (t and it and value):        # 一覧に無い対象・項目、値の無いマスは捨てる（推測で埋めない）
                continue
            claim = f"{t}の{it}: {value}"
            extra = {"target": t, "item": it, "value": value}
            verified = verified and _value_ok(value, quote)
        elif form == "timeline":
            claim = str(row.get("event") or row.get("claim") or "").strip()[:300]
            said = str(row.get("date") or "").strip()[:40]
            if not claim:
                continue
            d = forms.pick_date(quote, said, chunks[i]["text"], doc_ref_date(chunks[i]["doc_id"]))
            # 資料での書き方: 引用・段落にそのまま出る書き方を残す（読み取りは全角半角をそろえた文で行う）
            orig = said if said and (said in quote or said in chunks[i]["text"]) else (d or {}).get("text") or said
            extra = {"date": d, "date_text": orig, "inferred": bool(d and d.get("inferred"))}
        else:
            claim = str(row.get("claim") or "").strip()[:300]
            if not claim:
                continue
        if near:                                # 近い引用: LLM の言葉・近さ・本文の区間を残す（根拠の欄・落ちた事実に出す）
            extra["near"] = near
        per[i] = per.get(i, 0) + 1
        facts.append({"chunk": chunks[i], "claim": claim, "quote": quote, "verified": verified, "data": extra})
    return facts


# ---------------------------------------------------------------- 読んだ段落の使い回し（v0.26.0）

def read_key(r: dict, a: dict, items: list[str] | None = None) -> str:
    """読みを使い回す問いの鍵: 形・テーマ・観点の問い。比較表は対象と項目の組、時系列は対象と期間も入れる
    （抜き出しの指示に入るものがすべて同じときだけ同じ鍵）。"""
    form = r.get("form") if r.get("form") in FORMS else "overview"
    if form == "compare":
        targets = sorted(reuse.norm(t) for t in (plan_targets(r) or [a["title"]]))
        names = sorted(reuse.norm(x) for x in (items or r["plan"].get("items") or []))
        parts = [form, r["theme"], "|".join(targets), "|".join(names)]
    elif form == "timeline":
        p = r["plan"].get("period") or {}
        parts = [form, r["theme"], r["plan"].get("subject") or r["theme"], a["question"],
                 p.get("from") or "", p.get("to") or ""]
    else:
        parts = [form, r["theme"], a["question"]]
    return reuse.key(parts)


class Reuse:
    """1 回の調査・調べ直し・更新での読みの使い回し。同じ段落（中身のハッシュ）・同じ問い・同じ形・同じ LLM で
    読んだことがあれば、LLM に読ませ直さずにそのときの事実を使う。reread=True（「前に読んだ段落も読み直す」）は
    使い回さずにすべて LLM で読む（読めた結果は記録を新しくする）。chunks は使い回した段落、calls は省いた回数の見積もり。"""

    def __init__(self, rid: str, caller: "Caller", *, reread: bool = False):
        self.rid = rid
        self.reread = bool(reread)
        self.model = caller.model
        self.llm = reuse.llm_key(caller.prof, caller.model)
        self.chunks = 0
        self.calls = 0

    def split(self, r: dict, a: dict, chunks: list[dict], items: list[str] | None = None,
              per_call: int | None = None) -> tuple[list[dict], dict]:
        """読み済みの段落を分ける: (LLM で読む段落, 使い回した結果)。結果は _extract と同じ形（facts・missing・query）に
        chunks（使い回した段落）と saved（省いた回数。per_call は 1 回で読む段落の数）を足したもの。"""
        got = {"facts": [], "missing": "", "query": "", "error": "", "chunks": [], "saved": 0}
        if self.reread or not chunks:
            return list(chunks), got
        try:
            memo = reuse.lookup(read_key(r, a, items), self.llm, chunks)
        except Exception:  # noqa: BLE001 - 記録が読めなくても、LLM で読めばよい
            traceback.print_exc()
            return list(chunks), got
        if not memo:
            return list(chunks), got
        hits = [c for c in chunks if c["id"] in memo]
        rest = [c for c in chunks if c["id"] not in memo]
        for c in hits:
            m = memo[c["id"]]
            facts = _facts_from_rows(r, a, [c], [dict(row, i=1) for row in m["rows"]], items)
            for f in facts:
                f["data"]["reuse"] = {"at": m["at"], "research_id": m["research_id"], "title": (m["title"] or "")[:60],
                                      "model": self.model}
            got["facts"].extend(facts)
            if m["query"] and not got["query"]:         # まだ分からないこと・次の検索語: 上位の段落の記録から
                got["missing"], got["query"] = m["missing"], m["query"]
            elif m["missing"] and not got["missing"]:
                got["missing"] = m["missing"]
        n = max(1, int(per_call or batch_size()))
        got["chunks"] = hits
        got["saved"] = math.ceil(len(chunks) / n) - math.ceil(len(rest) / n)
        self.chunks += len(hits)
        self.calls += got["saved"]
        return rest, got

    def remember(self, r: dict, a: dict, batch: list[dict], got: dict, items: list[str] | None = None) -> None:
        """LLM が読めた段落の結果を残す（読めなかった・途中で切れた読みは残さない）。事実の無かった段落も残す。"""
        if got.get("error") or got.get("partial"):
            return
        per: dict[int, list[dict]] = {}
        for row in got.get("rows") or []:
            try:
                i = int(row.get("i")) - 1
            except (TypeError, ValueError):
                continue
            if 0 <= i < len(batch):
                per.setdefault(i, []).append(row)
        form = r.get("form") if r.get("form") in FORMS else "overview"
        try:
            reuse.save(read_key(r, a, items), self.llm, form, a.get("question") or a.get("title") or "",
                       [(c, per.get(i, [])) for i, c in enumerate(batch)], got.get("missing") or "",
                       got.get("query") or "", self.rid)
        except Exception:  # noqa: BLE001 - 記録に失敗しても調査は続ける
            traceback.print_exc()


def reuse_estimate(rid: str) -> dict:
    """計画の見込み（v0.26.0）: 最初の検索で読む段落（total）のうち、前に同じ問い・同じ LLM で読んだ段落（chunks）と、
    省ける LLM の回数（calls）。記録の無い問いばかりなら検索もしない（LLM は 0 回）。reread は「読み直す」を選んだか。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    out = {"chunks": 0, "total": 0, "calls": 0, "aspects": 0, "reread": bool(r["plan"].get("reread"))}
    aspects = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    if not aspects:
        return out
    cfg = load_config()
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    if not allowed:
        return out
    sens = data_sensitivity(allowed, doc_sens)
    prof = choose_profile(LLM(cfg), r["mode"], sens)
    if not prof:
        return out
    llm_key = reuse.llm_key(prof, str((cfg["profiles"].get(prof) or {}).get("model") or ""))
    items = list(r["plan"].get("items") or [])
    keys = {a["id"]: read_key(r, a, items or None) for a in aspects}
    have = reuse.known_keys(llm_key, keys.values())
    if not have:
        return out
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    bs = batch_size(cfg)
    ctx = _search_ctx(r, cfg, sens)
    sent: set[str] = set()
    for a in aspects:
        if r["form"] == "compare":              # 比較表は、ほかの対象で読む段落を除く（調査と同じ）
            cands = _target_cands(ctx, a, items, depth["chunks"], sent, allowed, doc_sens)[0]
            sent.update(c["id"] for c in cands)
        else:
            cands = _search(ctx, a["question"], a.get("keywords") or [], allowed, doc_sens)["passages"][:depth["chunks"]]
        out["total"] += len(cands)
        if keys[a["id"]] not in have or not cands:
            continue
        memo = reuse.lookup(keys[a["id"]], llm_key, cands)
        n = sum(1 for c in cands if c["id"] in memo)
        if n:
            out["chunks"] += n
            out["aspects"] += 1
            out["calls"] += math.ceil(len(cands) / bs) - math.ceil((len(cands) - n) / bs)
    return out


def _save_facts(rid: str, aid: str, got: dict, rank: dict[str, int], why: dict, round_: int) -> tuple[int, int]:
    """事実を保存する。外部資料（保存した Web のページ・依頼で渡したファイル）の事実は origin=web（出典の印は W）。"""
    rows = []
    kept = dropped = 0
    t = db.now()
    ext = websearch.external_docs({f["chunk"]["doc_id"] for f in got["facts"]}) if got["facts"] else {}
    ver = _fact_version(rid) if got["facts"] else 1
    for f in got["facts"]:
        ch = f["chunk"]
        if f["verified"]:
            kept += 1
        else:
            dropped += 1
        rows.append((db.new_id("f"), rid, aid, f["claim"], f["quote"], ch["id"], ch["doc_id"],
                     round(1.0 / (1 + rank.get(ch["id"], 50)), 4), round_, int(f["verified"]),
                     json.dumps(why.get(ch["id"]) or {}, ensure_ascii=False),
                     "web" if ch["doc_id"] in ext else "vault", json.dumps(f.get("data") or {}, ensure_ascii=False),
                     ver, ledger.key_of({"doc_id": ch["doc_id"], "quote": f["quote"], "claim": f["claim"],
                                         "data": f.get("data")}), t))
    if rows:
        db.executemany("INSERT INTO research_facts(id,research_id,aspect,claim,quote,chunk_id,doc_id,score,round,"
                       "verified,why,origin,data,version,ledger,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       rows)
        ledger.apply(rid)       # 事実の台帳（v0.20.0）: ほかの調査で誤りと印を付けた事実は、この調査でも使わない
    return kept, dropped


def _fact_version(rid: str) -> int:
    """事実を見つけた版: 更新の途中なら次の版、それ以外はいまの版（版がまだ無ければ第 1 版）。"""
    row = db.one("SELECT version, job FROM research WHERE id=?", (rid,))
    if not row:
        return 1
    try:
        job = json.loads(row["job"] or "{}")
    except ValueError:
        job = {}
    if job.get("kind") == "update" and job.get("to"):
        return int(job["to"])
    return max(1, int(row["version"] or 0))


def research_aspect(rid: str, r: dict, a: dict, ctx, allowed, doc_sens, caller: Caller, allowance: int,
                    log_fn=log, *, resume: bool = False) -> dict:
    """1 つの観点を調べる: 検索 → 事実の抜き出し（6 段落ずつ）→ 引用の確認 → 追加の検索。
    allowance はこの観点に使ってよい呼び出しの回数。resume=True（止まった・再起動で途中だった観点の続き。v0.24.0）は、
    集めた事実を消さず、読めた段落（research_reads）は読み直さず、追加の検索も済んだ回の次から続ける。
    前に同じ問い・同じ LLM で読んだ段落（v0.26.0。ほかの調査・調べ直し・前の版）は、LLM に読ませ直さずに使い回す。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    res = {"facts": 0, "dropped": 0, "chunks": 0, "calls": 0, "missing": "", "cut": False, "rounds": 0,
           "reused": int(a.get("reused") or 0) if resume else 0,
           "reused_calls": int(a.get("reused_calls") or 0) if resume else 0}
    memo = caller.reuse
    known: list[str] = []
    done: dict[str, int] = reads_of(rid, a["id"]) if resume else {}
    if resume:
        have = [f for f in facts_of(rid, verified=None) if f["aspect"] == a["id"]]
        res["facts"] = sum(1 for f in have if f["verified"])
        res["dropped"] = len(have) - res["facts"]
        known = [f["claim"] for f in have if f["verified"]]
    else:
        db.write("DELETE FROM research_facts WHERE research_id=? AND aspect=?", (rid, a["id"]))
        clear_reads(rid, a["id"])
    tested: set[str] = set(done)
    ev = _search(ctx, a["question"], a.get("keywords") or [], allowed, doc_sens)
    cands = ev["passages"][:depth["chunks"]]
    rank = {p["id"]: i for i, p in enumerate(ev["passages"])}
    why = dict(ev.get("why") or {})
    again = sum(1 for c in cands if c["id"] in done)
    log_fn(rid, "検索", f"「{a['title']}」: 段落 {len(cands)} 件（{' + '.join(ev.get('via') or []) or '該当なし'}）"
           + (f"・止まる前に読めた {again} 件は読み直さない" if again else ""))
    next_q = str(a.get("next_q") or "") if resume else ""
    if resume:
        res["missing"] = str(a.get("missing") or "")

    def use_memo(chunks: list[dict], round_: int, per_call: int | None = None) -> tuple[list[dict], dict | None]:
        """前に読んだ段落を使い回す（LLM 0 回。引用はいまの本文で確かめ直す）。残りの段落と、使い回した結果を返す。"""
        if memo is None:
            return list(chunks), None
        rest, got = memo.split(r, a, chunks, per_call=per_call)
        hits = got["chunks"]
        if not hits:
            return rest, None
        tested.update(c["id"] for c in hits)
        mark_read(rid, a["id"], hits, round_, caller.model)
        kept, dropped = _save_facts(rid, a["id"], got, rank, why, round_)
        res["facts"] += kept
        res["dropped"] += dropped
        res["reused"] += len(hits)
        res["reused_calls"] += got["saved"]
        known.extend(f["claim"] for f in got["facts"] if f["verified"])
        log_fn(rid, "使い回し", f"「{a['title']}」: 前に読んだ段落 {len(hits)} 件は読み直さずに使った（事実 {kept} 件）")
        patch_aspect(rid, a["id"], facts=res["facts"], chunks=len(tested), reused=res["reused"],
                     reused_calls=res["reused_calls"])
        return rest, got

    def run_batch(batch: list[dict], round_: int, follow: bool) -> dict:
        got = _extract(caller, r, a, batch, known, follow)
        res["calls"] += 1
        tested.update(c["id"] for c in batch)
        if not got["error"]:
            mark_read(rid, a["id"], batch, round_, caller.model)
        else:
            res["unread"] = res.get("unread", 0) + len(batch)
        if memo is not None:
            memo.remember(r, a, batch, got)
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
        patch_aspect(rid, a["id"], facts=res["facts"], chunks=len(tested), calls=res["calls"],
                     unread=res.get("unread", 0))
        return got

    bs = batch_size()
    first = [c for c in cands if c["id"] not in done]
    first, mgot = use_memo(first, 0)
    if mgot and (mgot["missing"] or mgot["query"]):       # すべて使い回したときは、記録の検索語で追加の検索をする
        res["missing"], next_q = mgot["missing"], mgot["query"]
        patch_aspect(rid, a["id"], next_q=next_q, missing=res["missing"])
    for i in range(0, len(first), bs):
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        got = run_batch(first[i:i + bs], 0, False)
        if got["missing"] or got["query"]:
            res["missing"], next_q = got["missing"], got["query"]
        elif not got["error"]:
            res["missing"], next_q = "", ""
        patch_aspect(rid, a["id"], next_q=next_q, missing=res["missing"])
    start_round = int(a.get("rounds") or 0) if resume else 0
    res["rounds"] = start_round
    for n in range(start_round, depth["followups"]):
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
        new, mgot = use_memo(new, n + 1, per_call=len(new))
        if new:
            got = run_batch(new, n + 1, True)
            if got["error"] and mgot:
                got = dict(got, missing=mgot["missing"], query=mgot["query"])
        else:
            got = mgot or {"facts": [], "missing": "", "query": "", "error": ""}
        res["rounds"] = n + 1
        res["missing"] = got["missing"] if (got["missing"] or not got["error"]) else res["missing"]
        next_q = got["query"] if got["query"] and got["query"] != prev else ""
        patch_aspect(rid, a["id"], rounds=res["rounds"], next_q=next_q, missing=res["missing"])
    res["chunks"] = len(tested)
    return res


def _target_facts(rid: str, name: str, item: str | None = None) -> list[dict]:
    return [f for f in facts_of(rid) if (f.get("data") or {}).get("target") == name
            and (item is None or f["data"].get("item") == item)]


def _target_cands(ctx, a: dict, items: list[str], limit: int, sent: set[str], allowed, doc_sens) -> tuple:
    """比較表の対象 1 つの段落: 「対象 + 項目」の組ごとに検索し（LLM なし）、項目ごとに上位から集める。
    sent（ほかの対象で LLM に渡した段落）は除く。(段落, 順位, 選んだ理由, 検索の方式, 除いた数) を返す。"""
    name = a["title"]
    kw = [k for k in a.get("keywords") or [] if k != name][:3]
    per_item = max(2, math.ceil(limit / max(1, len(items))))
    rank: dict[str, int] = {}
    why: dict[str, dict] = {}
    pools: list[list[dict]] = []
    via: set[str] = set()
    for it in items:
        ev = _search(ctx, f"{name}の{it}", [name, it] + kw, allowed, doc_sens)
        pools.append(ev["passages"])
        via.update(ev.get("via") or [])
        for j, p in enumerate(ev["passages"]):
            rank[p["id"]] = min(rank.get(p["id"], j), j)
        for cid, w in (ev.get("why") or {}).items():
            why.setdefault(cid, w)
    cands: list[dict] = []
    seen: set[str] = set()
    for cap in (per_item, limit):                  # 項目ごとに上位から。余りは残りの段落で埋める
        for pool in pools:
            n = sum(1 for c in cands if c in pool)
            for p in pool:
                if len(cands) >= limit or n >= cap:
                    break
                if p["id"] in seen or p["id"] in sent:
                    continue
                seen.add(p["id"])
                cands.append(p)
                n += 1
    skipped = len({p["id"] for pool in pools for p in pool if p["id"] in sent} - seen)
    return cands, rank, why, via, skipped


def research_target(rid: str, r: dict, a: dict, ctx, allowed, doc_sens, caller: Caller, allowance: int, *,
                    items: list[str], keep: bool = False, sent: set[str] | None = None, log_fn=log,
                    resume: bool = False) -> dict:
    """比較表の対象 1 つを調べる: 「対象 + 項目」の組ごとに検索して段落を集め（LLM なし）、対象・項目・値・引用を
    抜き出す。抜き出しにはすべての対象を渡すので、同じ段落は調査の中で 1 回だけ LLM に渡す（sent）。
    空の項目が残れば、その項目で追加の検索。keep=True（項目を足した追調査）は、これまでの事実を消さない。
    resume=True（止まった・再起動で途中だった対象の続き。v0.24.0）も事実を消さず、読めた段落（呼ぶ側が sent に入れる）は
    読み直さない。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    if not keep and not resume:
        db.write("DELETE FROM research_facts WHERE research_id=? AND aspect=?", (rid, a["id"]))
        clear_reads(rid, a["id"])
    sent = sent if sent is not None else set()
    name = a["title"]
    res = {"facts": 0, "dropped": 0, "chunks": 0, "calls": 0, "missing": "", "cut": False, "rounds": 0,
           "reused": int(a.get("reused") or 0) if resume else 0,
           "reused_calls": int(a.get("reused_calls") or 0) if resume else 0}
    memo = caller.reuse
    kw = [k for k in a.get("keywords") or [] if k != name][:3]
    limit = min(depth["chunks"], batch_size() * max(1, len(items))) if keep else depth["chunks"]
    cands, rank, why, via, skipped = _target_cands(ctx, a, items, limit, sent, allowed, doc_sens)
    log_fn(rid, "検索", f"「{name}」: 項目 {len(items)} 件で段落 {len(cands)} 件（{' + '.join(sorted(via)) or '該当なし'}）"
           + (f"・ほかの対象で読んだ段落 {skipped} 件は読み直さない" if skipped else ""))
    known = [f["claim"] for f in _target_facts(rid, name)][-12:]
    have = {(f["chunk_id"], f["data"].get("target"), f["data"].get("item"), forms.value_key(f["data"].get("value") or ""))
            for f in facts_of(rid, verified=None) if (f.get("data") or {}).get("target")}
    tested: set[str] = set()

    def take(facts: list[dict]) -> list[dict]:
        fresh = []
        for f in facts:
            d = f["data"]
            k = (f["chunk"]["id"], d["target"], d["item"], forms.value_key(d["value"]))
            if k not in have:                       # 同じ段落の同じ値（調べ直しで読み直した分）は入れない
                have.add(k)
                fresh.append(f)
        return fresh

    def use_memo(chunks: list[dict], round_: int, per_call: int | None = None) -> list[dict]:
        """前に読んだ段落を使い回す（v0.26.0。LLM 0 回）。残りの段落（LLM で読む）を返す。"""
        if memo is None:
            return list(chunks)
        rest, got = memo.split(r, a, chunks, items=items, per_call=per_call)
        hits = got["chunks"]
        if not hits:
            return rest
        sent.update(c["id"] for c in hits)
        tested.update(c["id"] for c in hits)
        mark_read(rid, a["id"], hits, round_, caller.model)
        got["facts"] = take(got["facts"])
        kept, dropped = _save_facts(rid, a["id"], got, rank, why, round_)
        res["dropped"] += dropped
        res["reused"] += len(hits)
        res["reused_calls"] += got["saved"]
        known.extend(f["claim"] for f in got["facts"] if f["verified"] and f["data"]["target"] == name)
        log_fn(rid, "使い回し", f"「{name}」: 前に読んだ段落 {len(hits)} 件は読み直さずに使った（値 {kept} 件）")
        patch_aspect(rid, a["id"], facts=len(_target_facts(rid, name)), chunks=len(tested), reused=res["reused"],
                     reused_calls=res["reused_calls"])
        return rest

    def run_batch(batch: list[dict], round_: int, follow: bool) -> dict:
        sent.update(c["id"] for c in batch)
        got = _extract(caller, r, a, batch, known, follow, items=items)
        res["calls"] += 1
        tested.update(c["id"] for c in batch)
        if got["error"]:
            sent.difference_update(c["id"] for c in batch)     # 読めなかった段落は、ほかの対象・続きからで読む
            res["unread"] = res.get("unread", 0) + len(batch)
        else:
            mark_read(rid, a["id"], batch, round_, caller.model)
        if memo is not None:
            memo.remember(r, a, batch, got, items)
        got["facts"] = take(got["facts"])
        kept, dropped = _save_facts(rid, a["id"], got, rank, why, round_)
        res["facts"] += kept
        res["dropped"] += dropped
        known.extend(f["claim"] for f in got["facts"] if f["verified"] and f["data"]["target"] == name)
        others = sum(1 for f in got["facts"] if f["verified"] and f["data"]["target"] != name)
        msg = f"「{name}」: 段落 {len(batch)} 件から値 {kept} 件" + (f"（うちほかの対象 {others} 件）" if others else "")
        if dropped:
            msg += f"（引用や値を本文で確かめられなかった {dropped} 件は捨てた）"
        if got["error"]:
            msg += f"・読み取れなかった: {got['error'][:80]}"
        log_fn(rid, "追加の検索" if follow else "抜き出し", msg)
        patch_aspect(rid, a["id"], facts=len(_target_facts(rid, name)), chunks=len(tested), calls=res["calls"],
                     unread=res.get("unread", 0))
        return got

    bs = batch_size()
    cands = use_memo(cands, 0)
    for i in range(0, len(cands), bs):
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        run_batch(cands[i:i + bs], 0, False)

    def empty_items() -> list[str]:
        return [it for it in items if not _target_facts(rid, name, it)]

    for n in range(depth["followups"]):
        empty = empty_items()
        if not empty:
            break
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        new: list[dict] = []
        each = max(1, math.ceil(FOLLOW_CHUNKS / len(empty)))
        for it in empty:
            ev2 = _search(ctx, f"{name} {it} {' '.join(kw)}".strip(), [name, it], allowed, doc_sens)
            got_n = 0
            for p in ev2["passages"]:
                if got_n >= each:
                    break
                if p["id"] in tested or p["id"] in sent or any(p["id"] == q["id"] for q in new):
                    continue
                rank.setdefault(p["id"], len(rank))
                why.setdefault(p["id"], dict((ev2.get("why") or {}).get(p["id"]) or {}, followup=f"{name} {it}"[:80]))
                new.append(p)
                got_n += 1
        new = new[:FOLLOW_CHUNKS]
        if not new:
            log_fn(rid, "追加の検索", f"「{name}」: 空の項目（{'・'.join(empty)}）で新しい段落は見つかりませんでした")
            break
        log_fn(rid, "追加の検索", f"「{name}」: まだ分からない項目「{'・'.join(empty)}」で検索")
        new = use_memo(new, n + 1, per_call=len(new))
        if new:
            run_batch(new, n + 1, True)
        res["rounds"] = n + 1
    empty = empty_items()
    res["missing"] = ("・".join(f"「{x}」" for x in empty) + " は見つかりませんでした") if empty else ""
    res["facts"] = len(_target_facts(rid, name))
    res["chunks"] = len(tested)
    return res


# ---------------------------------------------------------------- 外部の事実（Web のページ・依頼で渡した資料）

def _wait_ready(doc_id: str, check, timeout: float = 180.0) -> bool:
    """依頼で渡したファイルのテキスト抽出が済むのを待つ。"""
    start = time.time()
    while time.time() - start < timeout:
        doc = db.get_doc(doc_id)
        if not doc or doc["status"] == "error":
            return False
        if doc["status"] == "ready" and doc["chars"]:
            return True
        check()
        time.sleep(0.5)
    return False


def prepare_materials(rid: str, r: dict, cfg: dict, web_on: bool, check) -> list[str]:
    """依頼で渡した URL を取り（保存済みなら取り直さない）、ファイルと合わせて材料の文書を返す。
    取れなかった URL・読めなかったファイルは external.notes に残す（「資料で分からなかったこと」に出す）。"""
    ext = dict(r["external"] or {})
    if not (ext.get("urls") or ext.get("doc_ids")):
        return []
    fetched = dict(ext.get("fetched") or {})
    notes: list[str] = []
    docs: list[str] = []
    for d in ext.get("doc_ids") or []:
        if (db.get_doc(d) or {}).get("sensitivity", "public") != "public":     # 依頼の後で社外秘に変えた資料
            notes.append(f"ファイル「{db.get_doc(d)['title'][:40]}」: 社外秘に変わったため使いませんでした")
            continue
        if _wait_ready(d, check):
            docs.append(d)
        else:
            doc = db.get_doc(d)
            notes.append(f"ファイル「{(doc or {}).get('title', d)[:40]}」: 読めませんでした"
                         + (f"（{doc['error'][:60]}）" if doc and doc.get("error") else ""))
    for url in ext.get("urls") or []:
        check()
        if fetched.get(url) and db.get_doc(fetched[url]):
            docs.append(fetched[url])
            continue
        saved = websearch.find_saved(url)
        if saved:
            fetched[url] = saved["doc_id"]
            docs.append(saved["doc_id"])
            log(rid, "指定資料", f"保存済みのページを使います: {saved['title'][:40]}")
            continue
        if not web_on:
            notes.append(f"URL「{url[:60]}」: Web を切ってあるため取りませんでした")
            continue
        try:
            got = websearch.fetch(cfg, url)
        except websearch.WebError as e:
            sent(rid, "fetch", "", url, ok=False, note=str(e))
            notes.append(f"URL「{url[:60]}」: {e}")
            continue
        try:
            page = websearch.save_page(got)
        except websearch.WebError as e:
            sent(rid, "fetch", "", url, note=f"指定の URL。取れたが保存しなかった: {e}")
            notes.append(f"URL「{url[:60]}」: {e}")
            continue
        sent(rid, "fetch", "", url, note=f"指定の URL: {page['title'][:60]}")
        fetched[url] = page["doc_id"]
        docs.append(page["doc_id"])
        log(rid, "指定資料", f"ページを取って保存しました: {page['title'][:40]}（{page['site']}）")
    ext.update(fetched=fetched, notes=notes)
    update(rid, external=ext)
    r["external"] = ext
    return list(dict.fromkeys(docs))


def _web_pages(rid: str, r: dict, a: dict, cfg: dict, depth: dict, check, notes: list[str]) -> list[str]:
    """観点の検索語で Web を検索し、上位のページを取って保存する（同じ URL は取り直さない）。保存した文書の一覧。"""
    wc = websearch.settings(cfg)
    engine = wc.get("engine") or "duckduckgo"
    queries = [q for q in a.get("web_queries") or [] if q.strip()][:depth["web_queries"]] \
        or [websearch.fallback_query(r["theme"], a)]
    sets = websearch.term_sets()
    lists: list[list[dict]] = []
    for q in queries:
        check()
        bad = websearch.blocked_in(q, cfg, sets)
        if bad:
            sent(rid, "blocked", a["id"], q, ok=False, note="社外秘の文書にしか出ない語: " + "・".join(bad))
            log(rid, "Web 検索", f"「{a['title']}」: 検索語「{q[:40]}」は送りませんでした（社外秘の文書にしか出ない語"
                f"「{'・'.join(bad)}」を含む）")
            notes.append(f"検索語「{q[:40]}」は社外秘の文書にしか出ない語を含むため送りませんでした")
            continue
        try:
            rows = websearch.search(cfg, q, depth["web_pages"] * 2)
        except websearch.WebError as e:
            sent(rid, "search", a["id"], q, engine=engine, ok=False, note=str(e))
            log(rid, "Web 検索", f"「{a['title']}」: 「{q[:40]}」で検索できませんでした: {str(e)[:100]}")
            notes.append(f"Web を検索できませんでした（{str(e)[:80]}）")
            continue
        sent(rid, "search", a["id"], q, engine=engine, note=f"{len(rows)} 件")
        log(rid, "Web 検索", f"「{a['title']}」: 「{q[:40]}」で {len(rows)} 件")
        lists.append(rows)
    urls: list[str] = []
    for i in range(max((len(x) for x in lists), default=0)):     # 検索語ごとの上位を交互に
        for rows in lists:
            if i < len(rows) and rows[i]["url"] not in urls:
                urls.append(rows[i]["url"])
    docs: list[str] = []
    todo: list[str] = []
    for url in urls:
        saved = websearch.find_saved(url)
        if saved:
            docs.append(saved["doc_id"])
        else:
            try:
                todo.append(websearch.check_url(url))
            except websearch.WebError as e:
                sent(rid, "skipped", a["id"], url, ok=False, note=str(e))
        if len(docs) + len(todo) >= depth["web_pages"] * 2:
            break
    got_pages: dict[str, dict | Exception] = {}
    if todo and len(docs) < depth["web_pages"]:
        from concurrent.futures import ThreadPoolExecutor

        def get_one(u):
            try:
                return u, websearch.fetch(cfg, u)
            except websearch.WebError as e:
                return u, e
        check()
        with ThreadPoolExecutor(max_workers=4) as pool:
            for u, res in pool.map(get_one, todo[:depth["web_pages"] * 2]):
                got_pages[u] = res
    saved_n = 0
    for u in todo:
        if len(docs) >= depth["web_pages"]:
            break
        res = got_pages.get(u)
        if res is None:
            continue
        if isinstance(res, Exception):
            sent(rid, "fetch", a["id"], u, ok=False, note=str(res))
            continue
        try:
            page = websearch.save_page(res)
        except websearch.WebError as e:
            sent(rid, "fetch", a["id"], u, note=f"取れたが保存しなかった: {e}")
            log(rid, "ページ取得", f"「{a['title']}」: {u[:60]} を読めませんでした: {str(e)[:80]}")
            continue
        sent(rid, "fetch", a["id"], u, note=page["title"][:80])
        docs.append(page["doc_id"])
        saved_n += 1
    docs = list(dict.fromkeys(docs))[:depth["web_pages"]]
    if lists:
        log(rid, "ページ取得", f"「{a['title']}」: ページ {len(docs)} 件（新しく取った {saved_n} 件・保存済み "
            f"{len(docs) - saved_n} 件）")
    if lists and not docs:
        notes.append("Web で使えるページが見つかりませんでした")
    return docs


def _pick_chunks(doc_ids: list[str], a: dict, theme: str, n: int) -> list[dict]:
    """外部の資料の段落から、観点に合うものを選ぶ（BM25。1 つの資料から偏らないように上限を付ける）。"""
    from .textutil import BM25Index
    idx = BM25Index()
    owner: dict[str, str] = {}
    for d in doc_ids:
        if (db.get_doc(d) or {}).get("sensitivity") != "public":     # 外部の資料は公開の文書だけ
            continue
        for c in db.doc_chunks(d):
            idx.add(c["id"], f"{c.get('heading') or ''} {c['text']}")
            owner[c["id"]] = d
    if not owner:
        return []
    query = " ".join([a["question"], a.get("title") or "", " ".join(a.get("keywords") or []),
                      " ".join(a.get("web_queries") or []), theme[:80]])
    per = max(2, math.ceil(n / max(1, len(doc_ids))))
    count: dict[str, int] = {}
    ids: list[str] = []
    for cid, _ in idx.search(query, k=400):
        if count.get(owner[cid], 0) >= per:
            continue
        count[owner[cid]] = count.get(owner[cid], 0) + 1
        ids.append(cid)
        if len(ids) >= n:
            break
    chunks = load_chunks(ids)
    ext = websearch.external_docs(doc_ids)
    out = []
    for cid in ids:
        c = chunks.get(cid)
        if not c:
            continue
        e = ext.get(c["doc_id"]) or {}
        label = f"Web・{e['site']}" if e.get("kind") == "web" else "依頼で渡した資料"
        out.append(dict(c, locator=label, rank=len(out)))
    return out


def research_external(rid: str, r: dict, a: dict, cfg: dict, materials: list[str], caller: Caller, allowance: int,
                      web_on: bool, items: list[str] | None = None, skip: set[str] | None = None) -> dict:
    """1 つの観点の外部の事実: 「社内＋Web」なら Web を検索してページを取り、依頼で渡した資料と合わせて、
    観点に合う段落から事実と引用を抜き出す（引用はページの本文で確かめる）。
    skip は読まない段落（報告書の更新で Web を検索し直すとき: 前に事実を抜き出した段落）。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    res = {"facts": 0, "dropped": 0, "pages": 0, "calls": 0, "note": ""}
    notes: list[str] = []
    docs: list[str] = []
    if web_on and a.get("web"):
        docs = _web_pages(rid, r, a, cfg, depth, caller.check, notes)
    res["pages"] = len(docs)
    pool = list(dict.fromkeys(docs + list(materials)))
    chunks = _pick_chunks(pool, a, r["theme"], depth["web_chunks"]) if pool else []
    if skip:
        chunks = [c for c in chunks if c["id"] not in skip]
    known = [f["claim"] for f in facts_of(rid) if f["aspect"] == a["id"]][-12:]
    rank = {c["id"]: 10 + c["rank"] for c in chunks}
    bs = batch_size()
    memo = caller.reuse
    if memo is not None and chunks:              # 前に読んだページの段落（中身が同じ）は使い回す（v0.26.0）
        chunks, mgot = memo.split(r, a, chunks, items=items)
        hits = mgot["chunks"]
        if hits:
            mark_read(rid, a["id"], hits, 0, caller.model)
            kept, dropped = _save_facts(rid, a["id"], mgot, rank, {}, 0)
            res["facts"] += kept
            res["dropped"] += dropped
            res["reused"] = len(hits)
            known.extend(f["claim"] for f in mgot["facts"] if f["verified"])
            cur = next((x for x in get(rid)["plan"].get("aspects") or [] if x["id"] == a["id"]), {})
            patch_aspect(rid, a["id"], reused=int(cur.get("reused") or 0) + len(hits),
                         reused_calls=int(cur.get("reused_calls") or 0) + mgot["saved"])
            log(rid, "使い回し", f"「{a['title']}」: 外部の資料の段落 {len(hits)} 件は前に読んだので読み直さずに使った"
                              f"（事実 {kept} 件）")
    for i in range(0, len(chunks), bs):
        if res["calls"] >= allowance:
            notes.append("LLM の回数の上限のため、外部の資料の段落を減らしました")
            break
        batch = chunks[i:i + bs]
        got = _extract(caller, r, a, batch, known, False, items=items)
        res["calls"] += 1
        if not got["error"]:
            mark_read(rid, a["id"], batch, 0, caller.model)
        if memo is not None:
            memo.remember(r, a, batch, got, items)
        kept, dropped = _save_facts(rid, a["id"], got, rank, {}, 0)
        res["facts"] += kept
        res["dropped"] += dropped
        known.extend(f["claim"] for f in got["facts"] if f["verified"])
        msg = f"「{a['title']}」: 外部の資料の段落 {len(batch)} 件から事実 {kept} 件"
        if dropped:
            msg += f"（引用をページで確かめられなかった {dropped} 件は捨てた）"
        if got["error"]:
            msg += f"・読み取れなかった: {got['error'][:80]}"
        log(rid, "外部の事実", msg)
    res["note"] = "。".join(dict.fromkeys(notes))
    patch_aspect(rid, a["id"], web_pages=res["pages"], web_facts=res["facts"], web_note=res["note"])
    return res


# ---------------------------------------------------------------- 執筆

_REF_LIST = re.compile(r"\[([SW]\d+(?:\s*[,、，]\s*[SW]?\d+)+)\]")
_REF = re.compile(r"\[([SW]\d+)\]")
_SENT = re.compile(r"[^。！？!?]*[。！？!?](?:\s*\[[SW]\d+\])*|[^。！？!?]+$")


def clean_refs(text: str, valid: set[str]) -> str:
    """[S1, S2] → [S1][S2]（[W1, 2] → [W1][W2]）。存在しない出典番号は消す。S は社内資料、W は外部。"""
    def split(m):
        refs = [x.strip() for x in re.split(r"[,、，]", m.group(1))]
        out, prefix = [], "S"
        for x in refs:
            prefix = x[0] if x[0] in "SW" else prefix
            out.append(f"[{x if x[0] in 'SW' else prefix + x}]")
        return "".join(out)
    text = _REF_LIST.sub(split, text or "")
    return re.sub(r"\s?\[([SW]\d+)\]", lambda m: m.group(0) if m.group(1) in valid else "", text)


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
            if len(sent.strip()) >= 12 and not _REF.search(sent) and NO_SOURCE not in sent:
                sent = sent.rstrip() + NO_SOURCE
            parts.append(sent)
        out.append(lead + prefix + "".join(parts))
    return "\n".join(out)


def fact_key(f: dict) -> str:
    """出典の単位: 社内資料は段落（S1）、外部は資料（ページ・ファイル）ごと（W1）。"""
    return f"web:{f['doc_id']}" if f.get("origin") == "web" else f["chunk_id"]


def _fact_list(facts: list[dict], refs: dict[str, str], fn: "trace.FactNums | None" = None) -> str:
    return "\n".join(f"- {f['claim']} [{refs[fact_key(f)]}]" + (f"{{{fn.tag(f['id'])}}}" if fn else "")
                     for f in facts[:20])


def _cited(text: str) -> set[str]:
    return set(_REF.findall(text or ""))


def _ref_sort(ref: str) -> tuple:
    return (ref[0] != "S", int(ref[1:]))


def _source_line(s: dict) -> str:
    if s.get("kind") == "web":
        where = "・".join(x for x in (s.get("site"), s.get("site_type_label"),
                                      f"取得日 {s['fetched']}" if s.get("fetched") else "") if x)
        return f"- [{s['ref']}] {s['doc_title']}（{where}）" + (f" {s['url']}" if s.get("url") else "")
    loc = s["locator"] if s["locator"] and s["locator"] != s["doc_title"] else ""
    return f"- [{s['ref']}] {s['doc_title']} {loc}".rstrip()


def _dedupe_keys(f: dict) -> list[tuple]:
    keys = []
    quote = _norm(f.get("quote") or "")
    if quote:
        keys.append(("quote", f["chunk_id"], quote))
    claim = _norm(f.get("claim") or "")
    if claim:
        keys.append(("claim", claim))
    return keys


def assign_facts(facts: list[dict], aspects: list[dict]) -> tuple[dict[str, list[dict]], dict[str, list[str]]]:
    """同じ事実（同じ段落の同じ引用、または同じ主張）が複数の観点で見つかったら、点数の高い観点の節でだけ使う。
    戻り値: (観点 → その節で使う事実, 観点 → 事実を移した先の観点)。"""
    order = {a["id"]: i for i, a in enumerate(aspects)}
    owner: dict[tuple, str] = {}
    keep: set[str] = set()
    moved: dict[str, list[str]] = {}
    for f in sorted(facts, key=lambda f: (-f["score"], order.get(f["aspect"], 99), f["round"])):
        keys = _dedupe_keys(f)
        first = next((owner[k] for k in keys if k in owner), None)
        if first is None:
            keep.add(f["id"])
            first = f["aspect"]
        elif first != f["aspect"] and first not in moved.setdefault(f["aspect"], []):
            moved[f["aspect"]].append(first)
        for k in keys:
            owner.setdefault(k, first)
    by: dict[str, list[dict]] = {a["id"]: [] for a in aspects}
    for f in sorted(facts, key=lambda f: (order.get(f["aspect"], 99), f["round"], -f["score"])):
        if f["id"] in keep and f["aspect"] in by:
            by[f["aspect"]].append(f)
    return by, moved


def _section(key: str, heading: str, kind: str, text: str, **extra) -> dict:
    """報告書の節。original は人や LLM が直す前の文（戻すときに使う。直していなければ空）。"""
    return {"key": key, "heading": heading, "kind": kind, "text": text, "original": "", "edited": False,
            "rewritten": False, "instruction": "", "edited_at": 0, "busy": False, "error": "", **extra}


def _fmt_time(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(t))) if t else ""


_KEY_TOKEN = re.compile(r"\[\[k:([^\]]+)\]\]")


def _to_keys(text: str, key_of_ref: dict[str, str]) -> str:
    """[S1] → [[k:段落の id]]（出典の番号が振り直されても、同じ出典を指せるように）。"""
    return _REF.sub(lambda m: f"[[k:{key_of_ref[m.group(1)]}]]" if m.group(1) in key_of_ref else "", text or "")


def _from_keys(text: str, refs: dict[str, str]) -> str:
    return _KEY_TOKEN.sub(lambda m: f"[{refs[m.group(1)]}]" if m.group(1) in refs else "", text or "")


def _sig(rows: list[dict]) -> str:
    raw = json.dumps([[x["date"], x["text"], sorted(x["keys"])] for x in rows], ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


_SENT_K = re.compile(r"[^。！？!?\n]*[。！？!?](?:\s*\[\[k:[^\]]+\]\])*|[^。！？!?\n]+")


def _drop_lost(text: str, valid: set[str]) -> str:
    """出典の印（[[k:…]] の形）のうち valid に無いものを消す。印がすべて消える文（外した事実だけで書いた文）は
    文ごと除く。表の行・見出しは印だけ消す。空になった行（箇条書きの印だけの行など）は除く。"""
    def strip(t: str) -> str:
        return _KEY_TOKEN.sub(lambda m: m.group(0) if m.group(1) in valid else "", t)
    out = []
    for line in (text or "").split("\n"):
        keys = _KEY_TOKEN.findall(line)
        if not keys or all(k in valid for k in keys):
            out.append(line)
            continue
        if line.lstrip().startswith(("|", "#")):
            out.append(strip(line))
            continue
        parts = []
        for m in _SENT_K.finditer(line):
            ks = _KEY_TOKEN.findall(m.group(0))
            if ks and not any(k in valid for k in ks):
                continue
            parts.append(strip(m.group(0)))
        new = "".join(parts).rstrip()
        if new.strip(" \t-・*　0123456789.") == "":
            continue
        out.append(new)
    return "\n".join(out).strip()


def write_report(rid: str, caller: Caller | None, *, stopped: bool = False, job: dict | None = None) -> dict:
    """集めた事実（引用を確かめた分）から報告書（節の並び body と Markdown）と出典の一覧を作る。
    caller が None なら LLM を使わない。書けた節から保存するので、執筆中も画面で読める。
    形ごとに組み立てを変える: 概要は観点ごとの節、比較表は表（プログラムで組む）と対象ごとの節、
    時系列は年表（プログラムで組む）と時期ごとの流れ。job（調べ直し・追調査）のときは、job の観点の節と要旨だけを
    書き直し、ほかの節はそのまま使う（出典の番号は振り直す）。"""
    r = get(rid)
    form = r["form"] if r["form"] in FORMS else "overview"
    aspects = [a for a in r["plan"].get("aspects") or []]
    facts = facts_of(rid, wrong=False)          # 人が誤りの印を付けた事実は使わない
    order = {a["id"]: i for i, a in enumerate(aspects)}
    facts.sort(key=lambda f: (order.get(f["aspect"], 99), f["round"], -f["score"]))
    refs: dict[str, str] = {}
    counter = {"S": 0, "W": 0}
    for f in facts:
        k = fact_key(f)
        if k not in refs:
            kind = "W" if f.get("origin") == "web" else "S"
            counter[kind] += 1
            refs[k] = f"{kind}{counter[kind]}"
    valid = set(refs.values())
    sens = "internal" if r["sensitivity"] != "public" else "public"
    use_llm = [caller is not None]
    notes: list[str] = []
    title_of = {a["id"]: a["title"] for a in aspects}
    job = job or {}
    kind = job.get("kind") or ""
    prev_secs = {x["key"]: x for x in (r["body"].get("sections") or [])} if job else {}
    prev_ref_key = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in r["sources"]} if job else {}
    redo = {a["id"] for a in aspects} if kind == "item" else set(job.get("aspects") or [])
    # 報告書の更新（update）: 新しい事実（この版で見つけた事実）が入る節だけを書き直す。人が直した節は書き直さず、
    # 入れられる新しい事実を「足せる事実」（candidates）として添える。外す（exclude）: LLM を使わずに、外した事実の
    # 文を節から除く（表・年表は組み直す）
    if kind in ("update", "exclude"):
        redo = set()
    fresh_ids = {f["id"] for f in facts if kind == "update" and f.get("version") == int(job.get("to") or 0)}
    renewed: list[str] = []
    ref_of = refs.get
    fn = trace.FactNums()           # プロンプトで事実に振る番号（文 → 事実のつながりを読み取る）

    def linked(text: str, fallback: str) -> tuple[str, dict]:
        """LLM の本文（無ければ一覧）から事実の番号を読み取って消し、出典の印を整える。"""
        body, links = trace.take_links(text or fallback, fn)
        return mark_unsourced(clean_refs(body, valid)), links

    def llm_ok(need: int) -> bool:
        return use_llm[0] and caller is not None and caller.left >= need

    def llm_text(prompt: str, need: int, fail: str) -> str:
        if not llm_ok(need):
            return ""
        try:
            text = caller.text(prompt, sensitivity=sens)
        except (LLMError, Budget) as e:
            notes.append(f"{fail}: {e}")
            return ""
        except Stopped:
            use_llm[0] = False
            return ""
        return re.sub(r"^#+\s.*$", "", text or "", flags=re.M).strip()

    def reuse(key: str, any_kind: bool = False) -> dict | None:
        """前の報告書の節を使い回す（出典の番号を今の番号に直す。外したときは、外した事実だけの文を除く）。"""
        x = prev_secs.get(key)
        if not x or (not any_kind and x.get("kind") in ("table", "timeline", "missing")):
            return None
        y = dict(x, busy=False, error="")
        for f in ("text", "original"):
            if y.get(f):
                t = _to_keys(y[f], prev_ref_key)
                if kind == "exclude":
                    t = _drop_lost(t, set(refs))
                y[f] = _from_keys(t, refs)
        if kind == "exclude" and not y["text"].strip():
            y["text"] = "資料からは分かりませんでした（元の文書が範囲から無くなったため、その事実を外しました）。"
        return y

    def touched(y: dict | None) -> bool:
        return bool(y and (y.get("edited") or y.get("rewritten")))

    def offer(y: dict, ids) -> dict:
        """人が直した節に、入れられる新しい事実を添える（前の更新で添えた分も残す）。"""
        y["candidates"] = list(dict.fromkeys(list(y.get("candidates") or []) + list(ids)))
        return y

    secs: list[dict | None] = []
    pending: list[tuple] = []        # 書く節（v0.27.0）: (secs の位置, プロンプト, 要る回数, 書けなかったときの注, 仕上げ)
    n_lanes = lanes_for(load_config(), caller.prof) if caller is not None else 1

    def draft(sec: dict, at: int | None = None) -> None:
        if at is None:
            secs.append(sec)
        else:
            secs[at] = sec
        if not job:                 # 調べ直しの間は、前の報告書を見せたままにする
            update(rid, body={"sections": [x for x in secs if x], "draft": True})

    def later(prompt: str, need: int, fail: str, finish) -> None:
        """LLM で書く節を予約する（並べて書くため。順番は予約した位置のまま）。finish(本文) が節を返す。"""
        secs.append(None)
        pending.append((len(secs) - 1, prompt, need, fail, finish))

    def write_pending() -> None:
        """予約した節を書く。同時に送る数が 2 以上なら 2 つずつ並べて LLM に送る（回数の使い方は 1 つずつと同じ:
        どの節を LLM で書くかを、残りの回数から先に決める）。仕上げ（事実の番号の読み取り・保存）は順番どおり。"""
        if not pending:
            return
        if n_lanes <= 1 or len(pending) <= 1:
            for at, prompt, need, fail, finish in pending:
                draft(finish(llm_text(prompt, need, fail)), at)
            pending.clear()
            return
        left = caller.left if use_llm[0] and caller is not None else 0
        ok = []
        for _, _, need, _, _ in pending:
            ok.append(left >= need)
            if left >= need:
                left -= 1

        def one(prompt: str, fail: str) -> str:
            try:
                return llm_text(prompt, 0, fail) if use_llm[0] else ""
            finally:
                db.close()               # このスレッドの DB の接続を閉じる
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=n_lanes, thread_name_prefix="research-write") as ex:
            futs = [ex.submit(one, prompt, fail) if go else None
                    for (_, prompt, _, fail, _), go in zip(pending, ok)]
            for (at, _, _, _, finish), fut in zip(pending, futs):
                draft(finish(fut.result() if fut is not None else ""), at)
        pending.clear()

    def aspect_notes() -> list[str]:
        out = []
        for a in aspects:
            has = any(f["aspect"] == a["id"] for f in facts)
            if a.get("skip") and not has:
                out.append(f"「{a['title']}」: 飛ばしました")
            elif form != "compare" and not has:
                out.append(f"「{a['title']}」: 資料に答える記述が見つかりませんでした")
            elif form != "compare" and a.get("missing"):
                out.append(f"「{a['title']}」: {a['missing']}")
            if a.get("cut"):
                out.append(f"「{a['title']}」: LLM の回数の上限のため、調べる段落を減らしました")
            if a.get("halted"):
                out.append(f"「{a['title']}」: LLM が止まったため、途中までに集めた事実で書きました")
            if a.get("timeup"):
                out.append(f"「{a['title']}」: {TIMEUP_NOTE}（［調べ直す］で足せます）")
            if a.get("web_note"):
                out.append(f"「{a['title']}」: {a['web_note']}"
                           + ("。社内の資料だけで書きました" if a.get("web") and not a.get("web_facts") else ""))
        return out

    # ---- 概要: 観点ごとの節
    def build_overview() -> tuple[list[str], dict, object]:
        by, moved = assign_facts(facts, aspects)
        if kind == "update":
            redo.update(a for a, fs in by.items() if any(f["id"] in fresh_ids for f in fs))
        for a in aspects:
            if job and a["id"] not in redo:
                y = reuse(a["id"])
                if y:
                    secs.append(y)
                    continue
            if kind == "update":
                y = reuse(a["id"])
                if touched(y):
                    secs.append(offer(y, [f["id"] for f in by.get(a["id"]) or [] if f["id"] in fresh_ids]))
                    continue
                renewed.append(a["id"])
            fs = by.get(a["id"]) or []
            if not fs:
                found = any(f["aspect"] == a["id"] for f in facts)
                if found and moved.get(a["id"]):
                    text = ("この観点で見つかった事実は" + "・".join(f"「{title_of.get(x, x)}」" for x in moved[a["id"]])
                            + "の節にまとめました。")
                elif a.get("status") == "skipped" or a.get("skip"):
                    text = "（この観点は飛ばしました）"
                elif a.get("timeup"):
                    text = f"（{TIMEUP_NOTE}）"
                else:
                    text = "資料からは分かりませんでした。"
                secs.append(_section(a["id"], a["title"], "aspect", text, aspect=a["id"], question=a["question"],
                                     facts=0, **({"timeup": True} if a.get("timeup") else {})))
                continue
            fs = sorted(fs, key=lambda f: f.get("origin") == "web")          # 社内の事実を先に（外部は補い）
            lines = "\n".join(f"- {fn.tag(f['id'])} [{refs[fact_key(f)]}] {f['claim']}（引用: 「{f['quote'][:120]}」）"
                              for f in fs[:24])
            web_rules = SECTION_WEB_RULES if any(f.get("origin") == "web" for f in fs[:24]) else ""

            def done_overview(text: str, a=a, fs=fs) -> dict:
                text, links = linked(text, _fact_list(fs, refs, fn))
                log(rid, "執筆", f"節「{a['title']}」（事実 {len(fs)} 件）")
                return _section(a["id"], a["title"], "aspect", text, links=links,
                                aspect=a["id"], question=a["question"], facts=len(fs),
                                web_facts=sum(1 for f in fs if f.get("origin") == "web"),
                                **({"timeup": True} if a.get("timeup") else {}))
            later(SECTION_PROMPT.format(title=a["title"], theme=r["theme"], question=a["question"],
                                        facts=lines, web_rules=web_rules), 2,       # この節と要旨の分
                  f"節「{a['title']}」は LLM で書けなかったため事実の一覧にしました", done_overview)
        kept = sum(len(v) for v in by.values())
        return aspect_notes(), {"merged": len(facts) - kept}, \
            lambda body: SUMMARY_PROMPT.format(theme=r["theme"], sections=body)

    # ---- 比較表: 表（プログラムで組む）と対象ごとの節
    def build_compare() -> tuple[list[str], dict, object]:
        cols = [a for a in aspects if not a.get("skip")
                or any((f.get("data") or {}).get("target") == a["title"] for f in facts)]
        names = [a["title"] for a in cols]
        items = list(r["plan"].get("items") or [])
        cells = forms.build_cells(names, items, facts, fact_key)
        table = forms.table_markdown(names, items, cells, ref_of) if names and items else "（比べる対象・項目がありません）"
        n_empty = sum(1 for it in items for t in names if not cells[it][t]["values"])
        n_conf = sum(1 for it in items for t in names if cells[it][t]["conflict"])
        new_cells = [f for f in facts if f["id"] in fresh_ids and (f.get("data") or {}).get("target") in names
                     and f["data"].get("item") in items]
        old_table = reuse("table", any_kind=True) if kind in ("update", "exclude") else None
        if touched(old_table):        # 人が直した表は組み直さない（新しい値は「足せる事実」に）
            secs.append(offer(old_table, [f["id"] for f in new_cells]) if kind == "update" else old_table)
        else:
            draft(_section("table", "比較表", "table", table, targets=names, items=items))
            if new_cells:
                renewed.append("table")
        if kind == "update":
            redo.update(a["id"] for a in cols if any(f["id"] in fresh_ids and (f.get("data") or {}).get("target")
                                                      == a["title"] for f in facts))
        for a in cols:
            if job and a["id"] not in redo:
                y = reuse(a["id"])
                if y:
                    secs.append(y)
                    continue
            if kind == "update":
                y = reuse(a["id"])
                if touched(y):
                    secs.append(offer(y, [f["id"] for f in facts if f["id"] in fresh_ids
                                          and (f.get("data") or {}).get("target") == a["title"]]))
                    continue
                renewed.append(a["id"])
            fs = [f for f in facts if (f.get("data") or {}).get("target") == a["title"]]
            fs.sort(key=lambda f: (f.get("origin") == "web",
                                   items.index(f["data"]["item"]) if f["data"].get("item") in items else 99))
            if not fs:
                text = ("（この対象は飛ばしました）" if a.get("skip") else f"（{TIMEUP_NOTE}）" if a.get("timeup")
                        else "資料からは分かりませんでした。")
                secs.append(_section(a["id"], a["title"], "aspect", text, aspect=a["id"], question=a["question"],
                                     facts=0, target=a["title"], **({"timeup": True} if a.get("timeup") else {})))
                continue
            lines = "\n".join(f"- {fn.tag(f['id'])} [{refs[fact_key(f)]}] 項目「{f['data']['item']}」: "
                              f"{f['data']['value']}（引用: 「{f['quote'][:120]}」）" for f in fs[:24])
            def done_target(text: str, a=a, fs=fs) -> dict:
                text, links = linked(text, "\n".join(f"- {f['data']['item']}: {f['data']['value']} [{refs[fact_key(f)]}]"
                                                     f"{{{fn.tag(f['id'])}}}" for f in fs[:24]))
                log(rid, "執筆", f"節「{a['title']}」（値 {len(fs)} 件）")
                return _section(a["id"], a["title"], "aspect", text, links=links,
                                aspect=a["id"], question=a["question"], facts=len(fs), target=a["title"],
                                web_facts=sum(1 for f in fs if f.get("origin") == "web"),
                                **({"timeup": True} if a.get("timeup") else {}))
            later(forms.TARGET_PROMPT.format(target=a["title"], theme=r["theme"], items="・".join(items),
                                             facts=lines), 2,
                  f"節「{a['title']}」は LLM で書けなかったため値の一覧にしました", done_target)
        missing = forms.empty_notes(names, items, cells) + aspect_notes()
        if n_conf:
            missing.append(f"資料によって値が食い違うマスが {n_conf} か所あります（両方の値と出典を載せ、「食い違い」の印を付けました）")
        stats = {"cells": len(names) * len(items), "empty_cells": n_empty, "conflict_cells": n_conf}
        return missing, stats, lambda body: forms.SUMMARY_COMPARE.format(theme=r["theme"], table=table, sections=body)

    # ---- 時系列: 年表（プログラムで組む）と時期ごとの流れ
    def build_timeline() -> tuple[list[str], dict, object]:
        period = r["plan"].get("period") or {}
        pf, pt = forms.period_bounds(period)
        events_all, undated = forms.build_events(facts, fact_key)
        events = [e for e in events_all if forms.in_period(e["date"], pf, pt)]
        outside = len(events_all) - len(events)
        max_p = forms.PERIODS_MAX if caller is None else \
            max(forms.PERIOD_RESERVE, min(forms.PERIODS_MAX, caller.left - 1))
        if kind in ("update", "exclude"):     # 時期の分け方を前の版にそろえる（書き直す時期を少なくする）
            n_prev = sum(1 for x in prev_secs.values() if x.get("kind") == "period")
            max_p = max(forms.PERIOD_RESERVE, min(forms.PERIODS_MAX, n_prev or max_p))
        periods = forms.group_periods(events, max_p)
        table = forms.timeline_markdown(events, ref_of) if events else "（日付の分かる出来事は見つかりませんでした）"
        fresh_keys = {fact_key(f) for f in facts if f["id"] in fresh_ids} - \
            {fact_key(f) for f in facts if f["id"] not in fresh_ids}
        old_table = reuse("timeline", any_kind=True) if kind in ("update", "exclude") else None
        if touched(old_table):
            secs.append(offer(old_table, [f["id"] for f in facts if f["id"] in fresh_ids])
                        if kind == "update" else old_table)
        else:
            draft(_section("timeline", "年表", "timeline", table, events=len(events)))
            if any(set(e["keys"]) & fresh_keys for e in events):
                renewed.append("timeline")
        for p in periods:
            rows = [{"date": forms.date_label(e["date"]), "sort": list(forms.date_sort(e["date"])), "text": e["text"],
                     "orig": e["orig"], "inferred": e["inferred"], "conflict": e["conflict"],
                     "conflict_with": e["conflict_with"], "keys": e["keys"], "ids": e["fact_ids"]}
                    for e in p["events"]]
            sig = _sig(rows)
            y = reuse(p["key"]) if job else None
            if y and y.get("sig") == sig:
                y.update(rows=rows, heading=p["label"])
                secs.append(y)
                continue
            if y and (kind in ("exclude", "rebuild") or (kind == "update" and touched(y))):
                # 人が直した時期（外すときはすべての時期）は文を残し、出来事の行だけ入れ替える
                keys = {k for row in rows for k in row["keys"]}
                y.update(rows=rows, heading=p["label"], sig=sig, facts=len(p["events"]))
                if kind == "update":
                    offer(y, [f["id"] for f in facts if f["id"] in fresh_ids and fact_key(f) in keys])
                secs.append(y)
                continue
            if kind == "update":
                renewed.append(p["key"])
            lines = "\n".join(f"- {fn.tag(e['fact_ids'])} " + forms.event_line(e, ref_of) for e in p["events"])
            def done_period(text: str, p=p, rows=rows, sig=sig) -> dict:
                text, links = linked(text, "\n".join("- " + forms.event_line(e, ref_of) + f"{{{fn.tag(e['fact_ids'])}}}"
                                                     for e in p["events"]))
                log(rid, "執筆", f"時期「{p['label']}」（出来事 {len(p['events'])} 件）")
                return _section(p["key"], p["label"], "period", text, links=links, period=p["key"],
                                rows=rows, sig=sig, facts=len(p["events"]))
            later(forms.PERIOD_PROMPT.format(label=p["label"], theme=r["theme"], events=lines), 2,
                  f"時期「{p['label']}」は LLM で書けなかったため出来事の一覧にしました", done_period)
        missing = []
        if undated:
            missing.append(f"日付を読めなかった事実 {len(undated)} 件は年表に載せていません: "
                           + "・".join(f"「{f['claim'][:30]}」" for f in undated[:3]) + (" ほか" if len(undated) > 3 else ""))
        if outside:
            missing.append(f"期間（{period.get('from') or '始め'}〜{period.get('to') or '終わり'}）の外の出来事 {outside} 件は"
                           "年表に載せていません")
        conflicts = sum(1 for e in events if e["conflict"])
        if conflicts:
            missing.append(f"資料によって日付が食い違う出来事が {conflicts} 件あります（両方の日付を載せ、「食い違い」の印を付けました）")
        inferred = sum(1 for e in events if e["inferred"])
        if inferred:
            missing.append(f"年の書かれていない日付 {inferred} 件は、文書の日付から年を補い「推定」の印を付けました")
        missing += aspect_notes()
        dated = len(facts) - len(undated)
        stats = {"events": len(events), "periods": len(periods), "inferred": inferred, "date_conflicts": conflicts,
                 "undated": len(undated), "outside": outside, "merged": max(0, dated - len(events_all))}
        return missing, stats, lambda body: forms.SUMMARY_TIMELINE.format(theme=r["theme"], sections=body)

    builder = {"compare": build_compare, "timeline": build_timeline}.get(form, build_overview)
    missing, form_stats, summary_prompt = builder()
    write_pending()

    with_facts = [x for x in secs if x["kind"] in ("aspect", "period") and _cited(x["text"])]
    summary_heading = "違いの要旨" if form == "compare" else "要旨"
    prev_sum = reuse("summary") if job else None
    keep_sum = prev_sum and (prev_sum.get("edited") or caller is None    # 人が直した要旨・LLM なしの調べ直しは残す
                             or (kind == "update" and (prev_sum.get("rewritten") or not renewed)))
    if keep_sum:
        summary_sec = dict(prev_sum, heading=summary_heading)
        if kind == "update" and renewed and touched(prev_sum):
            summary_sec["outdated"] = True        # 節が変わったが、人が直した要旨なので書き直していない
    else:
        summary = ""
        if with_facts:
            body = "\n\n".join(f"## {x['heading']}\n{trace.with_nums(x['text'][:1200], x.get('links'), fn)}"
                                for x in with_facts)
            summary = llm_text(summary_prompt(body), 1, "要旨は LLM で書けませんでした")
        if not summary:
            why = "中止したため" if stopped else "LLM の回数の上限のため" if caller is not None else "LLM を使わずに作ったため"
            firsts = [(re.split(r"(?<=。)|\n", x["text"].strip().lstrip("-・ "), maxsplit=1)[0], x)
                      for x in with_facts[:4]]
            summary = (f"（{why}、要旨は各節の冒頭から作りました）\n"
                       + "\n".join(f"- {trace.with_nums(s, x.get('links'), fn)}" for s, x in firsts if s)) \
                if firsts else "資料から、このテーマに答える事実は見つかりませんでした。"
        summary, sum_links = linked(summary, "")
        summary_sec = _section("summary", summary_heading, "summary", summary, links=sum_links)
        if kind == "update":
            renewed.append("summary")

    # 出典の番号を、報告書で引用した順（要旨 → 節）に振り直す（社内 S・外部 W それぞれ）。引用していない出典は後ろへ
    seen = list(dict.fromkeys(_REF.findall("\n".join([summary_sec["text"]] + [x["text"] for x in secs]))))
    order_refs = seen + [x for x in refs.values() if x not in seen]
    renum: dict[str, str] = {}
    counter = {"S": 0, "W": 0}
    for old in order_refs:
        counter[old[0]] += 1
        renum[old] = f"{old[0]}{counter[old[0]]}"

    def apply(text: str) -> str:
        return _REF.sub(lambda m: f"[{renum.get(m.group(1), m.group(1))}]", text)
    for x in [summary_sec] + secs:
        x["text"] = apply(x["text"])
        if x.get("original"):
            x["original"] = apply(x["original"])
    refs = {k: renum[ref] for k, ref in sorted(refs.items(), key=lambda kv: _ref_sort(renum[kv[1]]))}
    for x in secs:
        for row in x.get("rows") or []:
            row["refs"] = [refs[k] for k in row["keys"] if k in refs]

    missing += list((r.get("external") or {}).get("notes") or [])
    for x in [summary_sec] + secs:
        trace.prune(x)

    chunks = load_chunks([k for k in refs if not k.startswith("web:")])
    ext = websearch.external_docs({f["doc_id"] for f in facts if f.get("origin") == "web"})
    folder_of = {d["id"]: d["folder"] for d in db.list_docs()}
    title_of_doc = {d["id"]: d["title"] for d in db.list_docs()}
    sources = []
    for cid, ref in refs.items():
        if cid.startswith("web:"):
            sources.append(_web_source(cid, ref, [f for f in facts if fact_key(f) == cid], ext, title_of_doc,
                                       title_of, r))
            continue
        ch = chunks.get(cid)
        fs = [f for f in facts if f["chunk_id"] == cid and f.get("origin") != "web"]
        why = dict(fs[0]["why"] or {}) if fs else {}
        why.update(position=int(ref[1:]), research=True,
                   facts=list(dict.fromkeys(f["claim"][:120] for f in fs))[:4],
                   aspects=sorted({title_of.get(f["aspect"], "") for f in fs} - {""}))
        sources.append({"ref": ref, "key": cid, "kind": "chunk", "chunk_id": cid,
                        "doc_id": ch["doc_id"] if ch else fs[0]["doc_id"],
                        "doc_title": ch["doc_title"] if ch else "（削除された文書）",
                        "locator": ch["locator"] if ch else "", "page": ch["page"] if ch else None,
                        "ext": ch["ext"] if ch else "", "folder": folder_of.get(ch["doc_id"], "") if ch else "",
                        "snippet": (ch["text"] if ch else fs[0]["quote"])[:300],
                        "quotes": list(dict.fromkeys(f["quote"][:200] for f in fs))[:4],
                        "sensitivity": ch["sensitivity"] if ch else "internal",
                        "used": False, "why": why})
    # 社外秘の段落を読んだ調査は、引用した出典が公開だけでも社外秘として扱う（「分からなかったこと」などは読んだ段落から書くため）
    report_sens = "internal" if r["sensitivity"] != "public" or any(s["sensitivity"] != "public" for s in sources) \
        else "public"
    body = {"sections": [summary_sec] + secs
            + [_section("missing", "資料で分からなかったこと", "missing",
                        "\n".join(f"- {m}" for m in missing) or "- （なし）")],
            "form": form,
            "meta": {"calls": caller.used if caller is not None else r["calls"],
                     "at": time.strftime("%Y-%m-%d %H:%M"), "stopped": stopped,
                     **({"timeup": [a["title"] for a in aspects if a.get("timeup")],
                         "time_limit": rtime.clean_limit(r["plan"].get("time_limit"))}
                        if any(a.get("timeup") for a in aspects) else {}),
                     **({"job": job.get("label") or ""} if job else {}),
                     **({"renewed": renewed, "version": int(job.get("to") or 0)} if kind == "update" else {})}}
    out = sent_of(rid)
    dropped_fs = facts_of(rid, verified=False)
    stats = {"facts": len(facts), "dropped": len(dropped_fs), "merged": 0,
             "near_used": len({f["quote"] for f in facts                  # 観点の間で重なった事実は 1 つに数える
                               if ((f.get("data") or {}).get("near") or {}).get("used")}),
             "near_shown": sum(1 for f in dropped_fs if (f.get("data") or {}).get("near")),
             "sources": len(sources), "docs": len({s["doc_id"] for s in sources}),
             "chunks": sum(int(a.get("chunks") or 0) for a in aspects),
             "rewrites": int((r.get("stats") or {}).get("rewrites") or 0) if job else 0,
             "web_facts": sum(1 for f in facts if f.get("origin") == "web"),
             "web_sources": sum(1 for s in sources if s.get("kind") == "web"),
             "sent_queries": sum(1 for x in out if x["kind"] == "search"),
             "sent_urls": sum(1 for x in out if x["kind"] == "fetch"),
             "blocked": sum(1 for x in out if x["kind"] == "blocked"),
             # 読みの使い回し（v0.26.0）: 読み直さずに使った段落・省いた LLM の回数・使い回した事実
             "reused": sum(int(a.get("reused") or 0) for a in aspects),
             "reused_calls": sum(int(a.get("reused_calls") or 0) for a in aspects),
             "reused_facts": sum(1 for f in facts if (f.get("data") or {}).get("reuse")), **form_stats}
    r.update(body=body, sources=sources, stats=stats, sensitivity=report_sens)
    _recompose(r)
    update(rid, report=r["report"], body=body, sources=sources, stats=r["stats"], sensitivity=report_sens,
           warnings=list(dict.fromkeys(r["warnings"] + notes)))
    return get(rid)


def _web_source(key: str, ref: str, fs: list[dict], ext: dict, title_of_doc: dict, title_of: dict, r: dict) -> dict:
    """外部の出典（ページ・依頼で渡したファイル）: URL・サイト・サイトの種類・取得日・引用。"""
    doc_id = key[4:]
    e = ext.get(doc_id) or {}
    mats = set((r.get("external") or {}).get("doc_ids") or []) | set(((r.get("external") or {}).get("fetched")
                                                                         or {}).values())
    ch = load_chunks([fs[0]["chunk_id"]]).get(fs[0]["chunk_id"]) if fs else None
    return {"ref": ref, "key": key, "kind": "web", "chunk_id": fs[0]["chunk_id"] if fs else "", "doc_id": doc_id,
            "doc_title": title_of_doc.get(doc_id) or e.get("title") or "（削除された資料）",
            "locator": "", "page": None, "ext": "", "folder": websearch.FOLDER,
            "url": e.get("final_url") or e.get("url") or "", "site": e.get("site") or "",
            "site_type": e.get("site_type") or "other", "site_type_label": e.get("site_type_label") or
            websearch.SITE_TYPES["other"], "fetched": e.get("fetched") or "", "published": e.get("published") or "",
            "material": doc_id in mats, "file": e.get("kind") == "file",
            "snippet": ((ch or {}).get("text") or (fs[0]["quote"] if fs else ""))[:300],
            "quotes": list(dict.fromkeys(f["quote"][:200] for f in fs))[:4], "sensitivity": "public",
            "used": False, "why": {"research": True, "web": True, "position": int(ref[1:]),
                                   "facts": list(dict.fromkeys(f["claim"][:120] for f in fs))[:4],
                                   "aspects": sorted({title_of.get(f["aspect"], "") for f in fs} - {""})}}


# ---------------------------------------------------------------- 報告書の組み立て（画面・Markdown・Word 共通）

def _recompose(r: dict) -> dict:
    """節の並び（body）から、出典の「本文で引用したか」・数・Markdown の報告書を作り直す（直すたびに呼ぶ）。"""
    secs = r["body"].get("sections") or []
    cited = _cited("\n".join(x["text"] for x in secs))
    for s in r["sources"]:
        s["used"] = s["ref"] in cited
    r["stats"] = dict(r["stats"], unsourced=sum(x["text"].count(NO_SOURCE) for x in secs),
                      conflicts=sum(x["text"].count(CONFLICT) for x in secs),
                      edited=sum(1 for x in secs if x.get("edited") or x.get("rewritten")))
    r["report"] = compose_markdown(r)
    return r


def _change_line(x: dict) -> str:
    when = _fmt_time(x.get("edited_at"))
    if x.get("rewritten"):
        return f"- 「{x['heading']}」: LLM で書き直し（指示「{x.get('instruction') or '読みやすく'}」・{when}）"
    return f"- 「{x['heading']}」: 人が手直し（{when}。手直しした文には〔出典なし〕の印を付けていません）"


def header_lines(r: dict) -> list[str]:
    """報告書の頭に置く説明（テーマ・目的・相談から・範囲・深さ・LLM の回数・日時）。"""
    meta = r["body"].get("meta") or {}
    scope = folders.describe_scope(r["scope"])
    out = [f"テーマ: {r['theme']}"]
    if r["purpose"]:
        out.append(f"目的: {r['purpose']}")
    if (r.get("origin") or {}).get("kind") == "chat":
        out.append(f"相談「{r['origin'].get('title', '')}」から始めた調査です")
    elif (r.get("origin") or {}).get("kind") == "template":
        out.append(f"ひな形「{r['origin'].get('title', '')}」から始めた調査です")
    plan = r.get("plan") or {}
    if r.get("form") == "compare":
        out.append(f"形: 比較表（対象 {len(plan_targets(r))}・項目 {len(plan.get('items') or [])}）")
    elif r.get("form") == "timeline":
        per = plan.get("period") or {}
        out.append(f"形: 時系列（{plan.get('subject') or r['theme'][:40]}"
                   + (f"・期間 {per.get('from') or '…'}〜{per.get('to') or '…'}" if per.get("from") or per.get("to") else "")
                   + "）")
    out.append(f"範囲: {scope['full']}（{scope['docs']} 文書）・深さ: {DEPTHS[r['depth']]['label']}"
               f"・LLM {meta.get('calls', r['calls'])}/{r['budget']} 回・{meta.get('at', '')}".rstrip("・"))
    total = int(r.get("version") or 0)
    if total >= 2:
        n = int(r.get("view_version") or total)
        out.append(f"版: 第 {n} 版（全 {total} 版）" + ("・いまの版ではありません" if n != total else ""))
    st = r.get("stats") or {}
    ext = r.get("external") or {}
    if ext.get("urls") or ext.get("doc_ids"):
        out.append(f"依頼で渡した資料: URL {len(ext.get('urls') or [])} 件・ファイル {len(ext.get('doc_ids') or [])} 件")
    if st.get("sent_queries") or st.get("sent_urls"):
        out.append(f"外部: 検索語 {st.get('sent_queries', 0)} 件・URL {st.get('sent_urls', 0)} 件を外へ送りました"
                   "（社内文書の本文は送っていません）"
                   + (f"。社外秘の語を含む検索語 {st['blocked']} 件は送りませんでした" if st.get("blocked") else ""))
    if meta.get("stopped"):
        out.append("途中で中止したため、集めた事実だけで作った報告書です")
    if meta.get("timeup"):
        unit = FORMS.get(r.get("form"), FORMS["overview"])["unit"]
        lim = rtime.limit_label(meta.get("time_limit") or 0)
        out.append(f"時間の上限{f'（{lim}）' if meta.get('time_limit') else ''}のため読みきれなかった{unit}: "
                   + "・".join(f"「{t}」" for t in meta["timeup"]) + "（調べ直しで足せます）")
    return out


def _source_groups(sources: list[dict], used: bool) -> list[tuple[str, list[dict]]]:
    """出典を「社内資料」と「外部」に分ける（外部が無ければ 1 つのまま）。"""
    xs = [s for s in sources if bool(s.get("used")) == used]
    web = [s for s in xs if s.get("kind") == "web"]
    if not web:
        return [("", xs)]
    return [(name, g) for name, g in (("社内資料", [s for s in xs if s.get("kind") != "web"]), ("外部", web)) if g]


def compose_markdown(r: dict) -> str:
    secs = r["body"].get("sections") or []
    parts = [f"# {r['title'] or r['theme'][:40]}", ""] + [f"- {x}" for x in header_lines(r)]
    for x in secs:
        parts += ["", f"## {x['heading']}", x["text"]]
    changed = [x for x in secs if x.get("edited") or x.get("rewritten")]
    if changed:
        parts += ["", "## 手直しした節"] + [_change_line(x) for x in changed]
    parts += ["", "## 出典"]
    groups = _source_groups(r["sources"], True)
    if not any(g for _, g in groups):
        parts.append("- （なし）")
    for name, g in groups:
        if name:
            parts += ["", f"### {name}"]
        parts += [_source_line(s) for s in g]
    unused = _source_groups(r["sources"], False)
    if any(g for _, g in unused):
        parts += ["", "### 事実を抜き出したが本文で引用していない資料"]
        for name, g in unused:
            parts += [_source_line(s) for s in g]
    return "\n".join(parts).strip() + "\n"


def parse_report(r: dict) -> dict:
    """v0.12 までの報告書（Markdown）を節の並びに直す。要旨が見つからなければ legacy（元の表示のまま）。"""
    aspects = list(r["plan"].get("aspects") or [])
    by, _ = assign_facts(facts_of(r["id"]), aspects)
    free = list(aspects)
    secs: list[dict] = []
    blocks = re.split(r"^## (.+)$", r["report"], flags=re.M)
    head = blocks[0]
    for heading, text in zip(blocks[1::2], blocks[2::2]):
        heading, text = heading.strip(), text.strip()
        if heading in ("出典", "引用（出典ごと）"):
            break
        if heading == "要旨":
            secs.append(_section("summary", "要旨", "summary", text))
        elif heading == "資料で分からなかったこと":
            secs.append(_section("missing", heading, "missing", text))
        else:
            a = next((x for x in free if x["title"] == heading), None)
            if a:
                free.remove(a)
                secs.append(_section(a["id"], heading, "aspect", text, aspect=a["id"], question=a["question"],
                                     facts=len(by.get(a["id"]) or [])))
            else:
                secs.append(_section(f"x{len(secs)}", heading, "aspect", text, facts=0))
    if not any(x["key"] == "summary" for x in secs):
        return {"legacy": True}
    m = re.search(r"LLM (\d+)/\d+ 回・(\d{4}-\d\d-\d\d \d\d:\d\d)", head)
    return {"sections": secs, "meta": {"calls": int(m.group(1)) if m else r["calls"], "at": m.group(2) if m else "",
                                       "stopped": "途中で中止" in head, "migrated": True}}


_REWRITING: set[tuple[str, str]] = set()


def ensure_body(r: dict) -> dict:
    """節の並びの無い報告書（v0.12 まで）を移す。書き直しの途中で再起動したときの印も外す。"""
    if r["report"] and not r["body"].get("sections") and not r["body"].get("legacy"):
        r["body"] = parse_report(r)
        db.write("UPDATE research SET body=? WHERE id=?", (json.dumps(r["body"], ensure_ascii=False), r["id"]))
    stale = [x for x in r["body"].get("sections") or [] if x.get("busy") and (r["id"], x["key"]) not in _REWRITING]
    if stale:
        with db._write_lock:
            cur = get(r["id"])
            for x in cur["body"].get("sections") or []:
                if x.get("busy") and (r["id"], x["key"]) not in _REWRITING:
                    x.update(busy=False, error="書き直しの途中で止まりました（もう一度お試しください）")
            db.write("UPDATE research SET body=? WHERE id=?", (json.dumps(cur["body"], ensure_ascii=False), r["id"]))
            r["body"] = cur["body"]
    return r


# ---------------------------------------------------------------- 報告書を直す・書き直す

REWRITE_PROMPT = """[TASK:research_rewrite]
調査報告書の節「{heading}」を、指示に従って書き直してください。

# 調査のテーマ
{theme}

# 指示
{instruction}

# いまの本文
{text}

# 使える材料（先頭の F1 などが事実の番号、[S1] などが出典の番号。S は社内資料、W は外部）
{material}

# 書き方
- 材料にあることだけを書く。各文の末尾に、根拠にした材料の出典番号を [S1] や [W1] のように付ける（複数可）
- 出典番号に続けて、その文で使った材料の事実の番号を {{F3}} のように付ける（複数可。例: 〜でした。[S1]{{F3}}）
- 社内資料と外部で食い違う文の頭の〔食い違い〕の印は残す
- 見出しは付けない。指示に無いところは、いまの本文の内容を保つ"""


def _editable(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] in ACTIVE or not r["report"]:
        raise ValueError("報告書ができてから直せます")
    r = ensure_body(r)
    if not r["body"].get("sections"):
        raise ValueError("この報告書は古い形式のため直せません（調べ直すと直せるようになります）")
    return r


def _find(r: dict, key: str) -> dict:
    x = next((x for x in r["body"]["sections"] if x["key"] == key), None)
    if not x:
        raise LookupError("節が見つかりません")
    return x


def _save_body(r: dict) -> dict:
    _recompose(r)
    update(r["id"], body=r["body"], report=r["report"], sources=r["sources"], stats=r["stats"])
    return get(r["id"])


def edit_section(rid: str, key: str, text: str) -> dict:
    """人が節を手直しする。知らない出典番号は消す。〔出典なし〕の印は付けない（手直し済みの印を出す）。"""
    text = str(text or "").replace("\r\n", "\n").strip()[:20000]
    if not text:
        raise ValueError("本文を入れてください")
    with db._write_lock:
        r = _editable(rid)
        x = _find(r, key)
        if x.get("busy"):
            raise ValueError("書き直しの途中です。終わってから直してください")
        text = clean_refs(text, {s["ref"] for s in r["sources"]})
        if text == x["text"]:
            return get(rid)
        if not (x["edited"] or x["rewritten"]):
            x["original"] = x["text"]
        x.update(text=text, edited=True, rewritten=False, instruction="", edited_at=db.now(), error="")
        trace.prune(x)
        r = _save_body(r)
    log(rid, "手直し", f"節「{x['heading']}」を手直ししました")
    return r


def revert_section(rid: str, key: str) -> dict:
    """手直し・書き直しの前の文に戻す。"""
    with db._write_lock:
        r = _editable(rid)
        x = _find(r, key)
        if x.get("busy"):
            raise ValueError("書き直しの途中です")
        if not (x["edited"] or x["rewritten"]):
            return get(rid)
        x.update(text=x["original"] or x["text"], original="", edited=False, rewritten=False, instruction="",
                 edited_at=0, error="")
        r = _save_body(r)
    log(rid, "手直し", f"節「{x['heading']}」を元に戻しました")
    return r


def _material(r: dict, x: dict, fn: "trace.FactNums", ann: dict | None = None) -> str:
    """書き直しに使う材料（先頭に事実の番号 F1…）: 観点・対象の節はその節の事実（いまの出典番号で）、時期の節は
    その時期の出来事、要旨は各節の本文（比較表は表も）。人が誤りの印を付けた事実は入れない。ann（節ごとの文の事実）を
    渡せば、要旨の材料から誤りの事実を使った文を除く。人が確かめて使うと決めた事実は入る。"""
    secs = r["body"]["sections"]
    if x["kind"] == "summary":
        def body(y: dict) -> str:
            text = trace.without_wrong(y, (ann or {}).get(y["key"])) if ann else y["text"]
            return trace.with_nums(text[:1200], y.get("links"), fn)
        parts = [f"## 比較表\n{y['text'][:3000]}" for y in secs if y["kind"] == "table"]
        parts += [f"## {y['heading']}\n{body(y)}" for y in secs
                  if y["kind"] in ("aspect", "period") and _cited(y["text"])]
        return "\n\n".join(parts)
    ref_of = {s.get("key") or s["chunk_id"]: s["ref"] for s in r["sources"]}
    usable = {f["id"] for f in facts_of(r["id"], wrong=False)}
    if x["kind"] == "period":
        rows = [row for row in x.get("rows") or [] if not row.get("ids") or set(row["ids"]) & usable]
        return "\n".join(f"- {fn.tag([i for i in row.get('ids') or [] if i in usable] or row['date'])} "
                         f"{row['date']}{forms.INFERRED if row.get('inferred') else ''}: {row['text'].rstrip('。')}。"
                         + "".join(f"[{ref_of[k]}]" for k in row.get("keys") or [] if k in ref_of)
                         for row in rows)
    if x["kind"] != "aspect" or not x.get("aspect"):
        return ""
    if r["form"] == "compare":
        name = x.get("target") or x["heading"]
        fs = sorted([f for f in facts_of(r["id"], wrong=False) if (f.get("data") or {}).get("target") == name],
                    key=lambda f: f.get("origin") == "web")
        return "\n".join(f"- {fn.tag(f['id'])} [{ref_of[fact_key(f)]}] 項目「{f['data']['item']}」: {f['data']['value']}"
                         f"（引用: 「{f['quote'][:120]}」）" for f in fs[:24] if fact_key(f) in ref_of)
    aspects = r["plan"].get("aspects") or []
    by, _ = assign_facts(facts_of(r["id"], wrong=False), aspects)
    fs = sorted(by.get(x["aspect"]) or [], key=lambda f: f.get("origin") == "web")
    return "\n".join(f"- {fn.tag(f['id'])} [{ref_of[fact_key(f)]}] {f['claim']}（引用: 「{f['quote'][:120]}」）"
                      for f in fs[:24] if fact_key(f) in ref_of)


def ensure_source(rid: str, f: dict) -> str:
    """人が確かめて使うと決めた事実の出典が、まだ出典の一覧に無ければ足す（次の書き直しで引用できるように）。
    戻り値は出典の番号。"""
    with db._write_lock:
        r = get(rid)
        k = fact_key(f)
        hit = next((x for x in r["sources"] if (x.get("key") or x.get("chunk_id")) == k), None)
        if hit:
            return hit["ref"]
        kind = "W" if f.get("origin") == "web" else "S"
        n = max([int(x["ref"][1:]) for x in r["sources"] if x["ref"][0] == kind] or [0]) + 1
        ref = f"{kind}{n}"
        title_of = {a["id"]: a["title"] for a in r["plan"].get("aspects") or []}
        if kind == "W":
            ext = websearch.external_docs({f["doc_id"]})
            title_of_doc = {d["id"]: d["title"] for d in db.list_docs()}
            src = _web_source(k, ref, [f], ext, title_of_doc, title_of, r)
        else:
            ch = load_chunks([k]).get(k)
            doc = db.get_doc(f["doc_id"]) or {}
            src = {"ref": ref, "key": k, "kind": "chunk", "chunk_id": k, "doc_id": f["doc_id"],
                   "doc_title": ch["doc_title"] if ch else "（削除された文書）", "locator": ch["locator"] if ch else "",
                   "page": ch["page"] if ch else None, "ext": ch["ext"] if ch else "", "folder": doc.get("folder", ""),
                   "snippet": (ch["text"] if ch else f["quote"])[:300], "quotes": [f["quote"][:200]],
                   "sensitivity": ch["sensitivity"] if ch else "internal", "used": False,
                   "why": dict(f.get("why") or {}, position=n, research=True, facts=[f["claim"][:120]],
                               aspects=[title_of[f["aspect"]]] if f["aspect"] in title_of else [], checked=True)}
        sources = r["sources"] + [src]
        sens = r["sensitivity"]
        if src.get("sensitivity", "internal") != "public":
            sens = "internal"
        update(rid, sources=sources, sensitivity=sens)
    return ref


def rewrite_section(rid: str, key: str, instruction: str, *, wait: bool = False,
                    clear_candidates: bool = False, drop_wrong: bool = False) -> dict:
    """指示を添えて LLM に節を書き直させる（1 回。調査の回数には数えない）。裏で進み、終わると節が入れ替わる。
    社外秘の資料を使った報告書はローカル LLM で書き直す。"""
    instruction = str(instruction or "").strip()[:300] or \
        ("誤りと分かった事実を使った文を除き、残りの材料だけで書き直す" if drop_wrong else "読みやすく書き直す")
    fn = trace.FactNums()
    with db._write_lock:
        r = _editable(rid)
        x = _find(r, key)
        if x.get("busy"):
            raise ValueError("この節は書き直しの途中です")
        if x["kind"] in ("table", "timeline", "missing"):
            raise ValueError("この節はプログラムで組んだため、LLM では書き直せません（「直す」で手直しはできます）")
        ann = trace.annotate(r, facts_of(rid, verified=None, excluded=None)) if drop_wrong else None
        material = _material(r, x, fn, ann)
        if not material:
            raise ValueError("この節には書き直しに使える事実がありません")
        current = trace.without_wrong(x, ann.get(key)) if ann else x["text"]
        cfg = load_config()
        llm = LLM(cfg)
        sens = "internal" if r["sensitivity"] != "public" else "public"
        prof = choose_profile(llm, r["mode"], sens)
        if not prof:
            raise ValueError(no_llm_reason(llm, r["mode"], sens))
        x.update(busy=True, error="")
        update(rid, body=r["body"])
        _REWRITING.add((rid, key))
    prompt = REWRITE_PROMPT.format(heading=x["heading"], theme=r["theme"], instruction=instruction,
                                   text=trace.with_nums(current, x.get("links"), fn) or "（なし）",
                                   material=material)

    def job() -> None:
        text, err = "", ""
        try:
            caller = Caller(rid, cfg, prof, 1, 0, lambda: None, count=False)
            text = caller.text(prompt, sensitivity=sens)
            text = re.sub(r"^#+\s.*$", "", text or "", flags=re.M).strip()
            if not text:
                err = "LLM の答えが空でした"
        except (LLMError, Budget) as e:
            err = f"書き直せませんでした: {e}"
        except Exception as e:  # noqa: BLE001 - 失敗は節に出す
            traceback.print_exc()
            err = f"書き直せませんでした（内部エラー: {e}）"
        try:
            with db._write_lock:
                cur = get(rid)
                y = next((y for y in (cur["body"].get("sections") or []) if y["key"] == key), None) if cur else None
                if y is not None:
                    if err:
                        y.update(busy=False, error=err)
                        update(rid, body=cur["body"])
                    else:
                        if not (y["edited"] or y["rewritten"]):
                            y["original"] = y["text"]
                        text, links = trace.take_links(text, fn)
                        y.update(text=mark_unsourced(clean_refs(text, {s["ref"] for s in cur["sources"]})),
                                 rewritten=True, edited=False, instruction=instruction, edited_at=db.now(),
                                 busy=False, error="")
                        trace.merge(y, links)
                        if clear_candidates:
                            y["candidates"] = []
                        cur["stats"] = dict(cur["stats"], rewrites=int(cur["stats"].get("rewrites") or 0) + 1)
                        _save_body(cur)
            log(rid, "書き直し", f"節「{x['heading']}」" + (f": {err}" if err else f"を書き直しました（指示「{instruction[:40]}」）"))
        finally:
            _REWRITING.discard((rid, key))
            if not wait:
                db.close()

    if wait:
        job()
    else:
        threading.Thread(target=job, name=f"docvault-research-rewrite-{rid}", daemon=True).start()
    return get(rid)


def rename(rid: str, title: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    title = str(title or "").strip().replace("\n", " ")[:60]
    if not title:
        raise ValueError("名前を入れてください")
    if r["body"].get("sections"):
        r["title"] = title
        _recompose(r)
        update(rid, title=title, report=r["report"])
    else:
        update(rid, title=title)
    return get(rid)


# ---------------------------------------------------------------- 相談とのつながり

def prefill_from_chat(chat_id: str, message_id: str = "") -> dict:
    """相談の回答から調査の依頼を作る下書き: テーマは回答の前の質問、範囲・モードは相談のもの。
    相談がクラウドで範囲に社外秘があれば、調査はローカルにする（社外秘をクラウドへ送らない）。"""
    chat = db.get_chat(chat_id)
    if not chat:
        raise LookupError("相談が見つかりません")
    msgs = db.chat_messages(chat_id)
    idx = next((i for i, m in enumerate(msgs) if m["id"] == message_id), len(msgs))
    question = next((m["content"] for m in reversed(msgs[:idx + 1]) if m["role"] == "user"), "") \
        or next((m["content"] for m in reversed(msgs) if m["role"] == "user"), "")
    theme = re.sub(r"\s+", " ", question).strip()[:200] or chat["title"]
    scope = folders.clean_scope(chat["scope"])
    mode = chat["mode"] if chat["mode"] in ("auto", "local", "cloud") else "auto"
    note = ""
    if mode == "cloud":
        allowed, doc_sens = scope_docs(scope, "auto")
        if data_sensitivity(allowed, doc_sens) != "public":
            mode = "local"
            note = "相談はクラウドでしたが、範囲に社外秘の文書があるため、調査はローカル LLM で行います"
    return {"theme": theme, "purpose": f"相談「{chat['title'][:40]}」から", "scope": scope, "mode": mode,
            "note": note, "form": guess_form(theme),
            "from_chat": {"chat_id": chat_id, "message_id": message_id, "title": chat["title"]},
            "scope_info": folders.describe_scope(scope)}


def open_chat(rid: str) -> dict:
    """この報告書について相談する: 引用した資料を範囲にした相談を作る（モードは調査と同じ）。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("報告書ができてから相談できます")
    docs = {d["id"] for d in db.list_docs()}
    ids = list(dict.fromkeys(s["doc_id"] for s in r["sources"] if s.get("used") and s["doc_id"] in docs)) \
        or list(dict.fromkeys(s["doc_id"] for s in r["sources"] if s["doc_id"] in docs))
    scope = {"folders": [], "doc_ids": ids[:200], "tags": []} if ids else folders.clean_scope(r["scope"])
    cfg = load_config()
    chat = db.create_chat(f"{(r['title'] or r['theme'])[:30]}について", r["mode"], scope,
                          cfg["rag"].get("default_strategy", "auto"), list(cfg["rag"].get("custom_methods") or []))
    log(rid, "相談", f"報告書について相談を始めました（資料 {len(ids)} 件）")
    chat["scope_info"] = folders.describe_scope(chat["scope"])
    return chat


# ---------------------------------------------------------------- 実行（バックグラウンド）

def run(rid: str, runner: "Runner") -> None:
    r = get(rid)
    if not r or r["status"] not in ("queued", "running"):
        return
    cfg = load_config()
    job = r.get("job") or {}
    if job.get("kind") == "update":
        run_update(rid, r, runner, cfg)
        return
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens)
    llm = LLM(cfg)
    prof = choose_profile(llm, r["mode"], sens)
    base_docs = _snap(d for d in _scope_now(r).values() if _doc_ready(d)) if not job else {}
    if not allowed or not prof:
        err = "範囲に調べられる文書がありません" if not allowed else no_llm_reason(llm, r["mode"], sens)
        if job:                                  # 調べ直しができないだけ: 報告書はそのまま
            _cancel_job(rid, note=f"{job.get('label') or '調べ直し'}をできませんでした: {err}")
        else:
            update(rid, status="failed", finished_at=db.now(), error=err)
        return
    form = r["form"] if r["form"] in FORMS else "overview"
    ids = set(job.get("aspects") or []) if job else None
    budget = int(job.get("base") or 0) + int(job.get("allot") or 0) if job else r["budget"]
    resumed = r["status"] == "running"
    finish = bool((r.get("pause") or {}).get("finish"))        # 止まった調査の［ここまでで書く］
    # 途中だった観点（止まった・再起動の前に調べていた）は、読めた段落と事実を残して続きから（v0.24.0）
    resume_ids = {a["id"] for a in r["plan"].get("aspects") or [] if a.get("status") in ("running", "paused")}
    continued = any(a.get("status") == "paused" for a in r["plan"].get("aspects") or [])
    update(rid, status="running", started_at=r["started_at"] or db.now(), profile=prof, sensitivity=sens,
           finished_at=None)
    if finish:
        log(rid, "執筆", "止まったところまでに集めた事実で書きます")
    log(rid, "再開" if resumed else "続きから" if continued else "調べ直し" if job else "開始",
        (f"{job.get('label')}・この分の上限 {job.get('allot')} 回・" if job else "")
        + f"{'ローカル' if prof == 'local' else 'クラウド'} LLM・上限 {budget} 回（使用済み {r['calls']} 回）"
        + ("・社外秘を含むためローカルだけで処理" if sens != "public" else ""))

    def check() -> None:
        if runner.stop_requested(rid):
            raise Stopped()

    caller = Caller(rid, cfg, prof, budget, r["calls"], check)
    reread = bool(job.get("reread")) if job else bool(r["plan"].get("reread"))
    caller.reuse = Reuse(rid, caller, reread=reread)
    if reread and not finish:
        log(rid, "使い回し", "前に読んだ段落も LLM で読み直します（「前に読んだ段落も読み直す」を選んだため）")
    ctx = _search_ctx(r, cfg, sens)
    stopped = False
    warnings = list(r["warnings"])
    web_on = websearch.enabled(cfg)
    ext_per = web_calls(r["depth"]) if r["depth"] in DEPTHS else 1
    items = list(r["plan"].get("items") or [])
    job_items = [job["item"]] if job.get("kind") == "item" and job.get("item") else None
    sent_chunks: set[str] = set()         # 比較表: 調査の中で LLM に渡した段落（同じ段落は 1 回だけ）
    if form == "compare" and resume_ids:
        sent_chunks.update(reads_of(rid))   # 続きから: 止まる前に読めた段落は、どの対象でも読み直さない
    halted: dict | None = None
    unit = FORMS[form]["unit"]
    n_lanes = lanes_for(cfg, prof) if form != "compare" else 1   # 比較表は対象どうしで段落を分け合うので 1 つずつ
    timeup_ids: list[str] = []
    # 時間の上限（v0.27.0）: 上限から執筆の分を引いた時刻を過ぎたら、残りの観点は読まずに執筆へ移る
    t_limit = rtime.clean_limit(job.get("time_limit") if job else r["plan"].get("time_limit"))
    if t_limit and not finish:
        n_all = sum(1 for x in r["plan"].get("aspects") or [] if not x.get("skip"))
        n_w = writing_calls(form, len(ids) if job and job.get("kind") != "item" else n_all)
        w_sec = rtime.writing_seconds(timing_of(cfg, prof), n_w, n_w - 1)
        t0 = time.time()
        caller.read_deadline = t0 + t_limit * 60 - w_sec
        log(rid, "時間", f"時間の上限 {rtime.limit_label(t_limit)}: {rtime.clock(t0 + t_limit * 60)} までに終えます"
                       f"（執筆の分 約 {rtime.sec_label(w_sec)} を残し、{rtime.clock(caller.read_deadline)} を過ぎたら"
                       f"残りの{unit}は読まずに書きます）")
    if n_lanes >= 2 and not finish:
        log(rid, "同時に読む", f"「同時に送る数」が 2 以上のため、{unit}を {n_lanes} つずつ並べて読みます")
    running: dict[str, int] = {}          # 並べて読んでいる観点 → 割り当てた回数（外部の事実の分を含む）
    alloc_lock = threading.Lock()
    try:
        materials = prepare_materials(rid, r, cfg, web_on, check) if not finish else []
        aspects = r["plan"].get("aspects") or []
        todo = [a0 for a0 in aspects if ids is None or a0["id"] in ids]

        def have_facts(a: dict) -> int:
            return (len(_target_facts(rid, a["title"])) if form == "compare"
                    else sum(1 for f in facts_of(rid) if f["aspect"] == a["id"]))

        def do_aspect(a0: dict, halted_fn) -> None:
            plan_now = get(rid)["plan"].get("aspects") or []
            a = next((x for x in plan_now if x["id"] == a0["id"]), a0)
            if a.get("status") in ("done", "skipped"):
                return
            if finish:                     # ［ここまでで書く］: 残りは読まずに、集めた事実で書く
                patch_aspect(rid, a["id"], status="done", halted=True, facts=have_facts(a))
                return
            resume = a["id"] in resume_ids
            if a.get("skip"):
                patch_aspect(rid, a["id"], status="skipped")
                return
            if caller.read_deadline is not None and time.time() >= caller.read_deadline:
                patch_aspect(rid, a["id"], status="done", timeup=True, facts=have_facts(a))
                timeup_ids.append(a["id"])
                return
            with alloc_lock:                 # 回数の分け方はいまと同じ（並べて読む観点の残りの割り当ては取り置く）
                others = dict(running)
                rest = [x for x in plan_now if (ids is None or x["id"] in ids) and not x.get("skip")
                        and x.get("status") not in ("done", "skipped") and x["id"] not in others]
                if not any(x["id"] == a["id"] for x in rest):
                    rest.append(a)
                n_active = sum(1 for x in plan_now if not x.get("skip"))
                writing = writing_calls(form, len(ids) if job and job.get("kind") != "item" else n_active)
                ext_of = {x["id"]: (web_on and bool(x.get("web"))) or bool(materials) for x in rest}
                ext_rest = ext_per * sum(1 for v in ext_of.values() if v)        # 外部の事実の分（観点ごと）

                def reserved() -> int:
                    return sum(max(0, n - caller.by_aspect.get(k, 0)) for k, n in running.items() if k != a["id"])
                free = caller.left - writing - ext_rest - reserved()
                allowance = max(0, free // max(1, len(rest)))
                if free > 0 and allowance == 0:
                    allowance = 1
                caller.by_aspect[a["id"]] = 0
                running[a["id"]] = allowance + (ext_per if ext_of.get(a["id"]) else 0)
            patch_aspect(rid, a["id"], status="running", started=db.now(),
                         **({} if resume else {"unread": 0, "reused": 0, "reused_calls": 0, "timeup": False}))

            def check_aspect(aid=a["id"]) -> None:
                check()
                if halted_fn:
                    halted_fn()
                cur = get(rid)
                if cur and any(x["id"] == aid and x.get("skip") for x in cur["plan"].get("aspects") or []):
                    raise Skipped()
            caller.check = check_aspect
            caller.patient.check = check_aspect
            caller.aspect = a["id"]
            timed = False
            try:
                if form == "compare":
                    res = research_target(rid, r, a, ctx, allowed, doc_sens, caller, allowance,
                                          items=job_items or items, keep=bool(job_items), sent=sent_chunks,
                                          resume=resume)
                else:
                    res = research_aspect(rid, r, a, ctx, allowed, doc_sens, caller, allowance, resume=resume)
                if ext_of.get(a["id"]):
                    with alloc_lock:
                        ext_allow = min(ext_per, max(0, caller.left - writing - (ext_rest - ext_per) - reserved()))
                    if ext_allow > 0:
                        got = research_external(rid, r, a, cfg, materials, caller, ext_allow, web_on, items=job_items,
                                                skip=set(reads_of(rid, a["id"])) if resume else None)
                        res["facts"] = res.get("facts", 0) + got["facts"]
                        res["calls"] = res.get("calls", 0) + got["calls"]
                    else:
                        patch_aspect(rid, a["id"], web_note="LLM の回数の上限のため、外部の事実は調べませんでした")
            except Skipped:
                patch_aspect(rid, a["id"], status="skipped")
                log(rid, "指示", f"{unit}「{a['title']}」を飛ばしました")
                return
            except TimeUp:                   # 時間の上限: この観点は読めた分まで（集めた事実はそのまま）
                cur_a = next((x for x in get(rid)["plan"].get("aspects") or [] if x["id"] == a["id"]), a)
                res = {"facts": have_facts(a), "cut": False, "missing": str(cur_a.get("missing") or ""),
                       "chunks": int(cur_a.get("chunks") or 0), "calls": int(cur_a.get("calls") or 0)}
                timed = True
            except Budget:
                res = {"facts": len([f for f in facts_of(rid) if f["aspect"] == a["id"]]), "cut": True,
                       "missing": "", "chunks": 0}
            finally:
                caller.check = check
                caller.patient.check = check
                caller.aspect = ""
                with alloc_lock:
                    running.pop(a["id"], None)
            if form == "compare":
                res["facts"] = len(_target_facts(rid, a["title"]))
            patch_aspect(rid, a["id"], status="done", facts=res["facts"], chunks=res["chunks"],
                         missing=res["missing"], cut=bool(res["cut"]), calls=res.get("calls", 0),
                         **({"timeup": True} if timed else {}))
            if timed:
                timeup_ids.append(a["id"])

        run_lanes(todo, do_aspect, n_lanes if not finish else 1)
        for w in ctx.warnings:
            if w not in warnings:
                warnings.append(w)
    except Stopped:
        stopped = True
        for a in get(rid)["plan"].get("aspects") or []:
            if a.get("status") == "running":
                patch_aspect(rid, a["id"], status="stopped" if not job else "done")
        log(rid, "中止", f"{job.get('label') or '調査'}を中止しました（集めた事実で報告書を作ります）")
    except Paused as pz:
        halted = pz.info
    caller.read_deadline = None
    if timeup_ids:
        log(rid, "時間", f"時間の上限のため、{unit} {len(timeup_ids)} 個は読みきれませんでした"
                       f"（読めた分で書きます。報告書の［調べ直す］で足せます）: "
                       + "・".join(f"「{a['title']}」" for a in get(rid)["plan"].get("aspects") or []
                                  if a["id"] in timeup_ids))
    if caller.reuse.chunks:
        log(rid, "使い回し", f"前に読んだ段落 {caller.reuse.chunks} 件は読み直さずに使いました"
                          f"（LLM {caller.reuse.calls} 回分）")
    if warnings != r["warnings"]:
        update(rid, warnings=warnings)
    # 事実が 1 件も無く、LLM の失敗があった: 空の報告書を書かずに止める（執筆の回数も使わない）
    if halted is None and not stopped and not finish and caller.failures and caller.last_failure \
            and not job and not facts_of(rid):
        halted = dict(caller.last_failure, count=len(caller.streak) or caller.failures, empty=True)
    if halted is not None:
        _pause_research(rid, halted, used=caller.used)
        return
    caller.pause_on = False                       # 執筆では止めない（書けない節は事実の一覧で埋める）
    if not stopped:
        log(rid, "執筆", f"報告書を書きます（残り {caller.left} 回）")
    if job:
        write_report(rid, None if stopped else caller, job=job)
        done = get(rid)
        w = list(done["warnings"])
        if stopped:
            w.append(f"{job.get('label') or '調べ直し'}は途中で中止しました（集めた事実で節を作りました）")
        update(rid, status="done", job={}, finished_at=db.now(), warnings=list(dict.fromkeys(w)), pause={})
        log(rid, "完了", f"{job.get('label') or '調べ直し'}: 事実 {done['stats'].get('facts', 0)} 件・"
            f"LLM {caller.used - int(job.get('base') or 0)} 回（上限 {job.get('allot')} 回）")
        return
    write_report(rid, None if stopped else caller, stopped=stopped)
    done = get(rid)
    _save_version(rid, 1, base_docs, calls=caller.used)       # 第 1 版（範囲の文書は調査を始めたときのもの）
    _set_version(rid, 1)
    update(rid, status="stopped" if stopped else "done", finished_at=db.now(), pause={})
    log(rid, "完了" if not stopped else "中止",
        f"事実 {done['stats'].get('facts', 0)} 件・出典 {done['stats'].get('sources', 0)} 件・LLM {caller.used} 回")


# ---------------------------------------------------------------- 調べ直し・追調査（終わった調査に足す）

def _job_ready(rid: str) -> dict:
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if r["status"] in ACTIVE:
        raise ValueError("調査中・順番待ちのあいだは調べ直せません")
    if r["status"] == "paused":
        raise ValueError("止まっている調査があります。［続きから］か［ここまでで書く］で終えてから使ってください")
    if not r["report"]:
        raise ValueError("報告書ができてから調べ直せます")
    r = ensure_body(r)
    if not r["body"].get("sections"):
        raise ValueError("この報告書は古い形式のため調べ直せません")
    if any(x.get("busy") for x in r["body"]["sections"]):
        raise ValueError("節の書き直しの途中です。終わってから調べ直してください")
    return ensure_version(r)


def job_allot(r: dict, ids: list[str], kind: str, web_on: bool) -> int:
    """調べ直し・追調査に割り当てる回数: job の観点の事実集め（項目を足すときは 1 回＋追加の検索）と外部の事実の分、
    執筆（job の節＋要旨。項目を足すときはすべての対象の節＋要旨、時系列は時期の分＋要旨）。"""
    depth = r["depth"] if r["depth"] in DEPTHS else "standard"
    per = 0
    for a in r["plan"].get("aspects") or []:
        if a["id"] in ids:
            per += (1 + DEPTHS[depth]["followups"]) if kind == "item" else aspect_calls(depth)
            per += web_calls(depth) if needs_external(dict(a, skip=False), r["external"], web_on) else 0
    n_active = sum(1 for a in r["plan"].get("aspects") or [] if not a.get("skip"))
    return per + writing_calls(r["form"], n_active if kind == "item" else len(ids))


def _start_job(r: dict, kind: str, ids: list[str], label: str, item: str = "", reread: bool = False) -> dict:
    """job を登録して順番待ちに入れる（r["plan"] は呼ぶ側で直したもの）。reread: 前に読んだ段落も読み直す。"""
    cfg = load_config()
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens)
    llm = LLM(cfg)
    if not choose_profile(llm, r["mode"], sens):
        raise ValueError(no_llm_reason(llm, r["mode"], sens))
    allot = job_allot(r, ids, kind, websearch.enabled(cfg))
    job = {"kind": kind, "aspects": ids, "item": item, "allot": allot, "base": int(r["calls"]), "label": label,
           "at": db.now(), "prev": {a["id"]: a.get("status") for a in r["plan"].get("aspects") or [] if a["id"] in ids},
           **({"reread": True} if reread else {})}
    for a in r["plan"].get("aspects") or []:
        if a["id"] in ids:
            a.update(status="waiting", skip=False, cut=False, web_note="")
            if kind != "item":
                a.update(missing="")
    update(r["id"], plan=r["plan"], job=job, status="queued", queued_at=db.now(), error="",
           budget=max(int(r["budget"]), int(r["calls"]) + allot))
    return job


def _cancel_job(rid: str, note: str = "") -> None:
    """始まる前の job を取りやめる: 足した観点・項目を外し、観点の状態を戻す（報告書はそのまま）。"""
    with db._write_lock:
        r = get(rid)
        job = r.get("job") or {}
        plan = r["plan"]
        if job.get("kind") == "add":
            plan["aspects"] = [a for a in plan.get("aspects") or [] if a["id"] not in set(job.get("aspects") or [])]
        elif job.get("kind") == "item" and job.get("item"):
            plan["items"] = [x for x in plan.get("items") or [] if x != job["item"]]
            for a in plan.get("aspects") or []:
                a["question"] = target_question(a["title"], plan["items"])
        prev = job.get("prev") or {}
        for a in plan.get("aspects") or []:
            if a["id"] in prev:
                a["status"] = prev[a["id"]] or "done"
        warnings = list(r["warnings"]) + ([note] if note else [])
        update(rid, plan=plan, job={}, status="done", finished_at=db.now(), warnings=warnings)
    log(rid, "中止", note or f"{job.get('label') or '調べ直し'}を取りやめました（報告書はそのままです）")
    if job.get("auto"):
        from . import research_auto
        research_auto.finished(rid, job, "stopped", int(job.get("from") or 0), {}, 0,
                               note or "始まる前に取りやめました")


def rerun_aspect(rid: str, aid: str, body: dict | None = None) -> dict:
    """観点 1 つ（比較表は対象 1 つ・時系列は出来事の種類 1 つ）を調べ直す。その観点の事実を集め直し、
    その節と要旨だけを書き直す（ほかの観点の事実と節はそのまま）。回数はその観点の分だけ割り当てる。
    前に読んだ段落は読み直さず、検索で新しく見つかった段落だけを LLM で読む（v0.26.0）。
    body.reread=True（前に読んだ段落も読み直す）は、すべて LLM で読み直す。"""
    reread = bool((body or {}).get("reread"))
    with db._write_lock:
        r = _job_ready(rid)
        a = next((x for x in r["plan"].get("aspects") or [] if x["id"] == aid), None)
        if not a:
            raise LookupError(f"{FORMS.get(r['form'], FORMS['overview'])['unit']}が見つかりません")
        job = _start_job(r, "rerun", [aid], f"「{a['title']}」の調べ直し", reread=reread)
    log(rid, "調べ直し", f"「{a['title']}」を調べ直します（この分の上限 {job['allot']} 回"
        + ("・前に読んだ段落も読み直す" if reread else "") + "）")
    RUNNER.enqueue(rid)
    return get(rid)


def add_aspect(rid: str, body: dict) -> dict:
    """終わった調査に観点を足して、その観点だけを調べる（追調査）。比較表は対象（列）か項目（行）、
    時系列は拾う出来事の種類を足す。項目を足したときは、すべての対象でその項目だけを調べる。"""
    with db._write_lock:
        r = _job_ready(rid)
        form = r["form"] if r["form"] in FORMS else "overview"
        unit = FORMS[form]["unit"]
        plan = r["plan"]
        aspects = plan.setdefault("aspects", [])
        cfg = load_config()
        if form == "compare" and str(body.get("item") or "").strip():
            got = clean_items([body["item"]])
            items = plan.setdefault("items", [])
            if not got:
                raise ValueError("項目を入れてください")
            item = got[0]
            if any(forms._loose(item) == forms._loose(x) for x in items):
                raise ValueError(f"項目「{item}」はもうあります（調べ直すときは対象の「調べ直す」を使ってください）")
            if len(items) >= forms.ITEMS[1]:
                raise ValueError(f"項目は {forms.ITEMS[1]} 個までです")
            items.append(item)
            for a in aspects:
                a["question"] = target_question(a["title"], items)
            ids = [a["id"] for a in aspects if not a.get("skip")]
            if not ids:
                raise ValueError("調べる対象がありません")
            job = _start_job(r, "item", ids, f"項目「{item}」の追調査", item=item)
            title = item
        else:
            title = re.sub(r"\s+", " ", str(body.get("title") or "")).strip()[:40]
            if not title:
                raise ValueError(f"足す{unit}を入れてください")
            if any(forms._loose(title) == forms._loose(a["title"]) for a in aspects):
                raise ValueError(f"「{title}」はもうあります（調べ直すときは「調べ直す」を使ってください）")
            question = str(body.get("question") or "").strip()[:300]
            if form == "compare":
                if sum(1 for a in aspects if not a.get("skip")) >= forms.TARGETS[1]:
                    raise ValueError(f"比べる対象は {forms.TARGETS[1]} つまでです")
                raw = {"title": title, "question": target_question(title, plan.get("items") or []), "keywords": [title]}
            elif form == "timeline":
                if len(aspects) >= forms.EVENTS[1]:
                    raise ValueError(f"拾う出来事の種類は {forms.EVENTS[1]} つまでです")
                raw = {"title": title, "question": question or event_question(plan.get("subject") or r["theme"][:60],
                                                                               title)}
            else:
                if len(aspects) >= MAX_ASPECTS:
                    raise ValueError(f"観点は {MAX_ASPECTS} 個までです")
                raw = {"title": title, "question": question or f"{r['theme'][:80]}について、{title}は？"}
            raw.update(keywords=raw.get("keywords") or as_str_list(body.get("keywords") or [], limit=6, maxlen=40),
                       web=bool(body.get("web")))
            new = _clean_aspect(raw, len(aspects), {a["id"] for a in aspects})
            fill_queries(r["theme"], [new], websearch.enabled(cfg))
            aspects.append(new)
            job = _start_job(r, "add", [new["id"]], f"「{title}」の追調査")
    log(rid, "追調査", f"{'項目' if job['kind'] == 'item' else unit}「{title}」を足して調べます"
        f"（この分の上限 {job['allot']} 回）")
    RUNNER.enqueue(rid)
    return get(rid)


# ---------------------------------------------------------------- 報告書の更新と版（v0.16.0）
#
# 版: 報告書ができたら第 1 版として、範囲の文書（id と中身の sha256）と節・出典を残す。範囲に文書が増えたら
# 「更新する」で、増えた文書だけを調べて第 2 版を作る（観点ごとに、増えた文書から観点の検索語を含む段落を探し、
# 無ければ LLM を使わない）。新しい事実が入る節と要旨だけを書き直し、表・年表はプログラムで組み直す。人が直した節は
# 書き直さず、入れられる新しい事実を「足せる事実」として添える（入れる・捨てる・指示で書き直す）。
# 範囲から無くなった文書の事実は印を付け、節から外すか残すかを人が選ぶ。版はすべて残し、2 つの版を節ごとに比べられる。

def _doc_ready(d: dict) -> bool:
    return d.get("status") == "ready" and bool(d.get("chars"))


def _in_folder(folder: str, name: str) -> bool:
    return folder == name or folder.startswith(name + "/")


def _scope_now(r: dict, docs: list[dict] | None = None) -> dict[str, dict]:
    """いま範囲に入る文書 {doc_id: 文書}（取り込み中を含む。検索と同じ決まり: フォルダ・個別の文書・タグ、
    クラウドモードは公開だけ）。Web から保存したページ（外部資料フォルダ）と依頼で渡した資料は、範囲で名指し
    していなければ入れない（調査が自分で保存したページを「新しい文書」に数えない）。"""
    docs = docs if docs is not None else db.list_docs()
    scope = r.get("scope") or {}
    picked = set(scope.get("doc_ids") or [])
    ext_named = any(_in_folder(f, websearch.FOLDER) for f in folders.scope_folders(scope))
    ext = r.get("external") or {}
    mats = set(ext.get("doc_ids") or []) | set((ext.get("fetched") or {}).values())
    out = {}
    for d in docs:
        if d["status"] not in ("ready", "processing", "queued") or not folders.in_scope(d, scope):
            continue
        if r.get("mode") == "cloud" and d["sensitivity"] != "public":
            continue
        if d["id"] not in picked and (d["id"] in mats or (_in_folder(d["folder"], websearch.FOLDER) and not ext_named)):
            continue
        out[d["id"]] = d
    return out


def _snap(docs) -> dict[str, dict]:
    """版に残す範囲の文書: {doc_id: {sha, title, folder, file}}（中身が変われば sha256 が変わる）。"""
    return {d["id"]: {"sha": d.get("sha256") or "", "title": d.get("title") or "", "folder": d.get("folder") or "",
                      "file": d.get("filename") or ""} for d in docs}


_VDOCS: dict[tuple[str, int], dict] = {}     # 版の範囲の文書（一覧のバッジ用。版の行は書き換えないので覚えておく）


def _version_row(rid: str, n: int, *, full: bool = True) -> dict | None:
    cols = "*" if full else "research_id,n,docs,changes,calls,created_at"
    row = db.one(f"SELECT {cols} FROM research_versions WHERE research_id=? AND n=?", (rid, int(n)))
    if not row:
        return None
    d = dict(row)
    for key, empty in (("docs", {}), ("body", {}), ("sources", []), ("stats", {}), ("changes", {})):
        if key in d:
            try:
                d[key] = json.loads(d[key] or json.dumps(empty))
            except ValueError:
                d[key] = type(empty)()
    return d


def _version_docs(rid: str, n: int) -> dict:
    if (rid, n) not in _VDOCS:
        if len(_VDOCS) > 500:
            _VDOCS.clear()
        row = db.one("SELECT docs FROM research_versions WHERE research_id=? AND n=?", (rid, int(n)))
        try:
            _VDOCS[(rid, n)] = json.loads(row["docs"]) if row else {}
        except ValueError:
            _VDOCS[(rid, n)] = {}
    return _VDOCS[(rid, n)]


def _save_version(rid: str, n: int, docs: dict, changes: dict | None = None, calls: int = 0,
                  at: float | None = None) -> None:
    """版を残す（いまの節・出典・統計・Markdown と、範囲の文書・前の版からの変わった点）。"""
    r = get(rid)
    db.write("INSERT OR REPLACE INTO research_versions(research_id,n,docs,body,sources,stats,report,changes,calls,"
             "created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
             (rid, int(n), json.dumps(docs, ensure_ascii=False), json.dumps(r["body"], ensure_ascii=False),
              json.dumps(r["sources"], ensure_ascii=False), json.dumps(r["stats"], ensure_ascii=False), r["report"],
              json.dumps(changes or {}, ensure_ascii=False), int(calls), float(at or db.now())))
    _VDOCS.pop((rid, int(n)), None)


def _freeze_version(rid: str, n: int) -> None:
    """更新で書き換える前に、いまの報告書（版を作った後の手直しを含む）を第 n 版の行に写す。"""
    r = get(rid)
    db.write("UPDATE research_versions SET body=?, sources=?, stats=?, report=? WHERE research_id=? AND n=?",
             (json.dumps(r["body"], ensure_ascii=False), json.dumps(r["sources"], ensure_ascii=False),
              json.dumps(r["stats"], ensure_ascii=False), r["report"], rid, int(n)))


def _set_version(rid: str, n: int) -> None:
    db.write("UPDATE research SET version=? WHERE id=?", (int(n), rid))     # 更新日時は変えない


def ensure_version(r: dict, docs: list[dict] | None = None) -> dict:
    """版の無い報告書（v0.15 まで）を第 1 版にする: 範囲の文書は、いま範囲にあって報告書の後に取り込んだもの
    でない文書（報告書の後に増えた文書は「新しい文書」になる）。"""
    if int(r.get("version") or 0) >= 1 or r["status"] in ACTIVE or not r.get("report") \
            or not (r.get("body") or {}).get("sections"):
        return r
    until = float(r.get("finished_at") or r.get("updated_at") or 0) + 1
    got = [d for d in _scope_now(r, docs).values() if _doc_ready(d) and float(d["created_at"] or 0) <= until]
    with db._write_lock:
        if int((db.one("SELECT version FROM research WHERE id=?", (r["id"],)) or {"version": 0})["version"] or 0):
            r["version"] = 1
            return r
        _save_version(r["id"], 1, _snap(got), at=r.get("finished_at") or r.get("updated_at"))
        _set_version(r["id"], 1)
    r["version"] = 1
    return r


def _fact_counts(rid: str) -> dict[str, int]:
    return {row["doc_id"]: row["n"] for row in db.query(
        "SELECT doc_id, COUNT(*) AS n FROM research_facts WHERE research_id=? AND verified=1 AND excluded=0 "
        "GROUP BY doc_id", (rid,))}


def news(r: dict, docs: list[dict] | None = None, *, brief: bool = False) -> dict:
    """前の版の後の範囲の変化: 増えた文書（new・取り込み済み）・取り込み中の文書（waiting）・範囲から無くなった
    文書のうち事実を使っているもの（gone）・同じ名前で差し替わった文書（replaced）と、更新にかかる回数の目安。"""
    n = int(r.get("version") or 0)
    out = {"version": n, "new": [], "waiting": [], "gone": [], "replaced": [], "since": 0}
    if n < 1:
        return out
    base = _version_docs(r["id"], n)
    now = _scope_now(r, docs)
    new = [d for i, d in now.items() if _doc_ready(d)
           and (i not in base or (base[i].get("sha") and base[i]["sha"] != d.get("sha256")))]
    new.sort(key=lambda d: d["created_at"])
    out["new"] = [{"id": d["id"], "title": d["title"], "folder": d["folder"], "created_at": d["created_at"],
                   "sensitivity": d["sensitivity"]} for d in new]
    out["waiting"] = [{"id": d["id"], "title": d["title"], "status": d["status"]} for i, d in now.items()
                      if i not in base and not _doc_ready(d)]
    if brief:
        return out
    counts = _fact_counts(r["id"])
    out["gone"] = [{"id": i, "title": b.get("title") or "（削除された文書）", "folder": b.get("folder") or "",
                    "facts": counts[i]} for i, b in base.items() if i not in now and counts.get(i)]
    # 差し替わった文書: 増えた文書と同じフォルダ・同じファイル名（か題名）の、前の版の文書
    for d in new:
        if d["id"] in base:
            continue
        old = next((i for i, b in base.items() if i != d["id"] and b.get("folder") == d["folder"]
                    and ((b.get("file") and b["file"] == d.get("filename")) or (b.get("title") and b["title"] == d["title"]))),
                   None)
        if old:
            out["replaced"].append({"new": d["id"], "old": old, "title": d["title"], "facts": counts.get(old, 0)})
    row = _version_row(r["id"], n, full=False)
    out["since"] = (row or {}).get("created_at") or 0
    cfg = load_config()
    web_on = websearch.enabled(cfg)
    out["estimate"] = {"calls": update_allot(r, len(new), False),
                       "calls_web": update_allot(r, len(new), True) if web_on else 0,
                       "web_aspects": sum(1 for a in r["plan"].get("aspects") or [] if not a.get("skip") and a.get("web"))
                       if web_on else 0, "web_seconds": WEB_SECONDS,
                       "aspects": sum(1 for a in r["plan"].get("aspects") or [] if not a.get("skip"))}
    return out


def _update_per_aspect(r: dict, n_new: int) -> int:
    """更新で観点 1 つの事実の抜き出しに使う回数: 増えた文書 6 件ごとに 1 回（深さの段落の数まで）。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    bs = batch_size()
    return min(math.ceil(depth["chunks"] / bs), max(1, math.ceil(n_new / bs))) if n_new else 0


def update_allot(r: dict, n_new: int, web: bool) -> int:
    """更新に割り当てる回数: 観点ごとの抜き出し（増えた文書の分）＋執筆（節＋要旨）＋Web を検索し直す分。"""
    depth = r["depth"] if r["depth"] in DEPTHS else "standard"
    active = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    extract = _update_per_aspect(r, n_new) * len(active)
    n_web = sum(1 for a in active if a.get("web")) if web else 0
    ext = n_web * web_calls(depth)
    if not (extract or ext):
        return 0
    return extract + ext + writing_calls(r["form"] if r["form"] in FORMS else "overview", len(active))


def auto_allot(r: dict, n_new: int, web: bool, cap: int, left: int) -> dict:
    """自動の更新に割り当てる回数: 1 回は cap（深さの上限の半分）まで。ただし観点ごとに 1 回読む分と執筆の分は
    下回らない。その日の残り（left）に収まらなければ翌日に回す（Deferred）。足りなければ Web を省き、
    観点ごとに読む段落を減らす。"""
    depth = r["depth"] if r["depth"] in DEPTHS else "standard"
    form = r["form"] if r["form"] in FORMS else "overview"
    active = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    n = len(active)
    writing = writing_calls(form, n)
    per_full = _update_per_aspect(r, n_new)
    ext = sum(1 for a in active if a.get("web")) * web_calls(depth) if web else 0
    floor = n + writing
    limit = min(max(int(cap), floor), int(left))
    if limit < floor:
        raise Deferred(f"今日の自動の更新の残り（{max(0, int(left))} 回）では足りないため、翌日に回しました"
                       f"（この報告書の更新には {floor} 回以上）")
    notes = []
    if ext and limit < floor + ext:
        web, ext = False, 0
        notes.append("上限のため、今回は Web を検索し直しません")
    per = max(1, min(per_full, (limit - writing - ext) // n)) if n else per_full
    if n and per < per_full:
        notes.append(f"上限のため、観点ごとに新しい段落を {per * batch_size()} 件まで読みます")
    return {"allot": per * n + ext + writing, "per": per, "web": web, "notes": notes}


def start_update(rid: str, body: dict, *, auto: dict | None = None) -> dict:
    """報告書を更新する: 前の版の後に範囲に増えた文書だけを調べて、次の版を作る（裏で進み、その間も報告書は読める）。
    web=True なら「社内＋Web」の観点で Web も検索し直す（前に読んだページの段落は読み直さない）。
    auto（自動の更新）: {cap, left, late, slot}。回数を auto_allot で決め、終わったら research_auto に知らせる。"""
    want_web = bool((body or {}).get("web"))
    with db._write_lock:
        r = _job_ready(rid)
        info = news(r)
        if not info["new"] and not info["gone"]:
            raise ValueError("前の版の後に、範囲の文書は増えていません" + (
                f"（取り込み中の文書が {len(info['waiting'])} 件あります。取り込みが済んでから更新してください）"
                if info["waiting"] else ""))
        cfg = load_config()
        web = want_web and websearch.enabled(cfg)
        allot = update_allot(r, len(info["new"]), web)
        per, notes = 0, []
        if auto is not None and allot:
            got = auto_allot(r, len(info["new"]), web, int(auto.get("cap") or 0), int(auto.get("left") or 0))
            allot, per, web, notes = got["allot"], got["per"], got["web"], got["notes"]
        if allot:
            allowed, doc_sens = scope_docs(r["scope"], r["mode"])
            sens = data_sensitivity(allowed, doc_sens)
            llm = LLM(cfg)
            if not choose_profile(llm, r["mode"], sens):
                raise ValueError(no_llm_reason(llm, r["mode"], sens))
        n = int(r["version"] or 1)
        active = [a["id"] for a in r["plan"].get("aspects") or [] if not a.get("skip")]
        job = {"kind": "update", "label": f"報告書の更新（第 {n + 1} 版）", "from": n, "to": n + 1,
               "new": [d["id"] for d in info["new"]], "new_info": info["new"][:200], "gone": info["gone"],
               "replaced": info["replaced"], "web": web, "aspects": active, "allot": allot,
               "base": int(r["calls"]), "at": db.now(),
               "prev": {a["id"]: a.get("status") for a in r["plan"].get("aspects") or [] if a["id"] in active}}
        if per:
            job["per"] = per
        t_limit = rtime.clean_limit((body or {}).get("time_limit"))
        if t_limit:
            job["time_limit"] = t_limit
        if auto is not None:
            job["auto"] = {"slot": auto.get("slot"), "late": bool(auto.get("late")), "now": auto.get("now")}
        for a in r["plan"].get("aspects") or []:
            if a["id"] in active:
                a.update(status="waiting", new_facts=0)
        update(rid, plan=r["plan"], job=job, status="queued", queued_at=db.now(), error="",
               budget=max(int(r["budget"]), int(r["calls"]) + allot))
    log(rid, "自動の更新" if auto is not None else "更新", f"第 {n + 1} 版を作ります: 新しい文書 {len(info['new'])} 件"
        + (f"・範囲から無くなった文書 {len(info['gone'])} 件" if info["gone"] else "")
        + ("・Web も検索し直す" if web else "") + f"（この分の上限 {allot} 回）"
        + "".join(f"・{x}" for x in notes)
        + ("（前回の予定に間に合わず、起動時に更新）" if auto and auto.get("late") else ""))
    RUNNER.enqueue(rid)
    return get(rid)


def _anchors(r: dict, a: dict) -> list[str]:
    """増えた文書の段落が観点に関係するかを見る言葉: 観点の検索語（比較表は対象の名前、時系列は主題も）。"""
    words = list(a.get("keywords") or [])
    if r["form"] == "compare":
        words.append(a["title"])
    elif r["form"] == "timeline":
        words.append(r["plan"].get("subject") or "")
    words = [w.strip() for w in words if len(w.strip()) >= 2]
    if not words:
        words = [w for w in re.split(r"[\s、。・，,/／「」『』（）()]+|について|における|の", r["theme"]) if len(w) >= 2][:6]
    return list(dict.fromkeys(words))


def _anchored(p: dict, anchors: list[str]) -> bool:
    if not anchors:
        return True
    text = _norm(f"{p.get('doc_title') or ''} {p.get('heading') or ''} {p.get('text') or ''}")
    return any(_norm(w) and _norm(w) in text for w in anchors)


def update_aspect(rid: str, r: dict, a: dict, ctx, new_docs: set[str], doc_sens, caller: Caller | None,
                  allowance: int, read: set[str], sent: set[str]) -> dict:
    """更新で観点 1 つを調べる: 増えた文書だけを検索し、観点の言葉を含む段落から事実を抜き出す。関係する段落が
    無ければ LLM を使わない。read は事実を抜き出したことのある段落、sent はこの更新で LLM に渡した段落。"""
    depth = DEPTHS.get(r["depth"]) or DEPTHS["standard"]
    res = {"facts": 0, "dropped": 0, "chunks": 0, "calls": 0, "cut": False}
    if not new_docs or caller is None or (allowance <= 0 and caller.reuse is None):
        return res
    form = r["form"] if r["form"] in FORMS else "overview"
    items = list(r["plan"].get("items") or []) if form == "compare" else None
    ev = _search(ctx, a["question"], (a.get("keywords") or []) + ([a["title"]] if form == "compare" else []),
                 new_docs, doc_sens)
    anchors = _anchors(r, a)
    cands = [p for p in ev["passages"] if p["doc_id"] in new_docs and p["id"] not in read and p["id"] not in sent
             and _anchored(p, anchors)]
    bs = batch_size()
    cands = cands[:depth["chunks"]]
    if not cands:
        log(rid, "更新", f"「{a['title']}」: 新しい文書に関係する段落はありません（LLM は使いません）")
        return res
    rank = {p["id"]: i for i, p in enumerate(ev["passages"])}
    why = dict(ev.get("why") or {})
    known = [f["claim"] for f in facts_of(rid) if f["aspect"] == a["id"]
             or (form == "compare" and (f.get("data") or {}).get("target") == a["title"])][-12:]
    have = {(f["chunk_id"], f["data"].get("target"), f["data"].get("item"), forms.value_key(f["data"].get("value") or ""))
            for f in facts_of(rid, verified=None) if (f.get("data") or {}).get("target")} if form == "compare" else set()

    def take(facts: list[dict]) -> list[dict]:
        if form != "compare":
            return facts
        fresh = []
        for f in facts:
            d = f["data"]
            k = (f["chunk"]["id"], d["target"], d["item"], forms.value_key(d["value"]))
            if k not in have:
                have.add(k)
                fresh.append(f)
        return fresh

    memo = caller.reuse
    if memo is not None:            # 前に読んだ段落（差し替えた文書の変わっていない段落など）は使い回す（v0.26.0）
        cands, mgot = memo.split(r, a, cands, items=items)
        hits = mgot["chunks"]
        if hits:
            sent.update(c["id"] for c in hits)
            mgot["facts"] = take(mgot["facts"])
            kept, dropped = _save_facts(rid, a["id"], mgot, rank, why, 0)
            res["facts"] += kept
            res["dropped"] += dropped
            res["chunks"] += len(hits)
            res["reused"] = len(hits)
            known.extend(f["claim"] for f in mgot["facts"] if f["verified"])
            log(rid, "使い回し", f"「{a['title']}」: 新しい文書の段落 {len(hits)} 件は前に読んだので読み直さずに使った"
                              f"（事実 {kept} 件）")
            patch_aspect(rid, a["id"], new_facts=res["facts"])
    cands = cands[:bs * max(0, allowance)]
    for i in range(0, len(cands), bs):
        if res["calls"] >= allowance:
            res["cut"] = True
            break
        batch = cands[i:i + bs]
        sent.update(c["id"] for c in batch)
        got = _extract(caller, r, a, batch, known, False, items=items)
        res["calls"] += 1
        if memo is not None:
            memo.remember(r, a, batch, got, items)
        got["facts"] = take(got["facts"])
        kept, dropped = _save_facts(rid, a["id"], got, rank, why, 0)
        res["facts"] += kept
        res["dropped"] += dropped
        res["chunks"] += len(batch)
        known.extend(f["claim"] for f in got["facts"] if f["verified"])
        msg = f"「{a['title']}」: 新しい文書の段落 {len(batch)} 件から事実 {kept} 件"
        if dropped:
            msg += f"（引用を本文で確かめられなかった {dropped} 件は捨てた）"
        if got["error"]:
            msg += f"・読み取れなかった: {got['error'][:80]}"
        log(rid, "更新", msg)
        patch_aspect(rid, a["id"], new_facts=res["facts"])
    return res


def run_update(rid: str, r: dict, runner: "Runner", cfg: dict) -> None:
    """更新（job.kind=update）を進める。中止・失敗したら新しい事実を消して、報告書を前の版のままにする。"""
    job = r["job"]
    to, frm = int(job["to"]), int(job["from"])
    form = r["form"] if r["form"] in FORMS else "overview"
    allowed, doc_sens = scope_docs(r["scope"], r["mode"])
    sens = data_sensitivity(allowed, doc_sens) if allowed else r["sensitivity"]
    llm = LLM(cfg)
    prof = choose_profile(llm, r["mode"], sens)
    new_docs = set(job.get("new") or []) & allowed
    web = bool(job.get("web")) and websearch.enabled(cfg)
    resumed = r["status"] == "running"
    if resumed:                     # 再起動の後: 済んでいない観点の新しい事実を消して、続きから
        done_ids = {a["id"] for a in r["plan"].get("aspects") or [] if a.get("status") == "done"}
        for f in facts_of(rid, verified=None):
            if f["version"] == to and f["aspect"] not in done_ids:
                db.write("DELETE FROM research_facts WHERE id=?", (f["id"],))
    if (new_docs or web) and not prof:
        _abort_update(rid, f"報告書を更新できませんでした: {no_llm_reason(llm, r['mode'], sens)}", error=True)
        return
    base = int(job.get("base") or 0)
    budget = base + int(job.get("allot") or 0)
    update(rid, status="running", started_at=r["started_at"] or db.now(), profile=prof or r["profile"],
           sensitivity=sens)
    log(rid, "再開" if resumed else "更新",
        f"{job.get('label')}: 新しい文書 {len(new_docs)} 件" + (f"・{'ローカル' if prof == 'local' else 'クラウド'} LLM"
                                                              if prof else "")
        + f"・この分の上限 {job.get('allot')} 回" + ("・社外秘を含むためローカルだけで処理" if sens != "public" else ""))

    def check() -> None:
        if runner.stop_requested(rid):
            raise Stopped()

    caller = Caller(rid, cfg, prof, budget, r["calls"], check) if prof else None
    if caller is not None:
        caller.reuse = Reuse(rid, caller)
    ctx = _search_ctx(r, cfg, sens)
    active = [a for a in r["plan"].get("aspects") or [] if a["id"] in set(job.get("aspects") or [])]
    per = int(job.get("per") or 0) or _update_per_aspect(r, len(new_docs))     # 自動の更新は上限で減らすことがある
    ext_per = web_calls(r["depth"]) if r["depth"] in DEPTHS else 1
    writing = writing_calls(form, len(active))
    read = {f["chunk_id"] for f in facts_of(rid, verified=None)}
    sent_chunks: set[str] = set()         # 比較表だけ観点をまたいで共有する（概要・時系列は観点ごとに読む）
    timeup_ids: list[str] = []
    t_limit = rtime.clean_limit(job.get("time_limit"))      # 時間の上限（v0.27.0。自動の更新で付けられる）
    if caller is not None and t_limit:
        w_sec = rtime.writing_seconds(timing_of(cfg, prof), writing, writing - 1)
        t0 = time.time()
        caller.read_deadline = t0 + t_limit * 60 - w_sec
        log(rid, "時間", f"時間の上限 {rtime.limit_label(t_limit)}: {rtime.clock(t0 + t_limit * 60)} までに終えます"
                       f"（{rtime.clock(caller.read_deadline)} を過ぎたら、残りの{FORMS[form]['unit']}は新しい文書を読まずに書きます）")
    try:
        materials = prepare_materials(rid, r, cfg, True, check) if web else []
        for idx, a0 in enumerate(active):
            a = next((x for x in get(rid)["plan"].get("aspects") or [] if x["id"] == a0["id"]), a0)
            if a.get("status") == "done":
                continue
            if caller is not None and caller.read_deadline is not None and time.time() >= caller.read_deadline:
                patch_aspect(rid, a["id"], status="done", timeup=True, new_facts=0)
                timeup_ids.append(a["id"])
                continue
            patch_aspect(rid, a["id"], status="running", started=db.now(), timeup=False)
            timed = False
            web_rest = sum(1 for x in active[idx:] if web and x.get("web")) * ext_per
            try:
                left = caller.left - writing - web_rest if caller else 0
                res = update_aspect(rid, r, a, ctx, new_docs, doc_sens, caller, min(per, max(0, left)),
                                    read, sent_chunks if form == "compare" else set())
                if web and a.get("web") and caller:
                    ext_allow = min(ext_per, max(0, caller.left - writing - (web_rest - ext_per)))
                    if ext_allow > 0:
                        got = research_external(rid, r, a, cfg, materials, caller, ext_allow, True,
                                                items=list(r["plan"].get("items") or []) if form == "compare" else None,
                                                skip=read)
                        res["facts"] += got["facts"]
            except TimeUp:
                res = {"facts": 0, "cut": False}
                timed = True
            except Budget:
                res = {"facts": 0, "cut": True}
            total = len(_target_facts(rid, a["title"])) if form == "compare" else \
                sum(1 for f in facts_of(rid) if f["aspect"] == a["id"])
            fresh = sum(1 for f in facts_of(rid) if f["version"] == to and (
                (f.get("data") or {}).get("target") == a["title"] if form == "compare" else f["aspect"] == a["id"]))
            patch_aspect(rid, a["id"], status="done", facts=total, new_facts=fresh, **({"timeup": True} if timed else {}))
            if timed:
                timeup_ids.append(a["id"])
        if caller is not None:
            caller.read_deadline = None
        if timeup_ids:
            log(rid, "時間", f"時間の上限のため、{FORMS[form]['unit']} {len(timeup_ids)} 個は新しい文書を読みきれませんでした"
                           "（報告書の［調べ直す］で足せます）: "
                           + "・".join(f"「{a['title']}」" for a in active if a["id"] in timeup_ids))
        for w in ctx.warnings:
            if w not in r["warnings"]:
                r["warnings"].append(w)
        n_fresh = sum(1 for f in facts_of(rid) if f["version"] == to)
        if caller is not None and caller.reuse is not None and caller.reuse.chunks:
            log(rid, "使い回し", f"前に読んだ段落 {caller.reuse.chunks} 件は読み直さずに使いました"
                              f"（LLM {caller.reuse.calls} 回分）")
        log(rid, "執筆", f"新しい事実 {n_fresh} 件で報告書を書き直します" + (f"（残り {caller.left} 回）" if caller else ""))
        _freeze_version(rid, frm)
        cur = get(rid)
        update(rid, job=dict(cur["job"], frozen=True), warnings=r["warnings"])
        write_report(rid, caller, job=job)
        if runner.stop_requested(rid):
            raise Stopped()
    except Stopped:
        _abort_update(rid, f"{job.get('label')}を中止しました（報告書は第 {frm} 版のままです）")
        return
    except Paused as pz:      # LLM の失敗が続いた: 新しい事実を消して前の版のまま（直してから、もう一度更新する）
        info = pause_info(pz.info, stage="read")
        _abort_update(rid, f"{job.get('label')}は止まりました（報告書は第 {frm} 版のままです）。{_pause_line(info)}",
                      error=True)
        return
    used = (caller.used - base) if caller else 0
    auto = bool(job.get("auto"))
    with db._write_lock:
        changes = _update_changes(rid, job, used, web)
        prev_docs = _version_docs(rid, frm)
        now = _scope_now(get(rid))
        if auto and not changes["counts"]["facts"]:
            _auto_keep(rid, job, frm, now)              # 自動の更新で新しい事実が無い: 版を作らない
        else:
            gone_ids = {g["id"] for g in job.get("gone") or []}
            snap = {i: b for i, b in prev_docs.items() if i not in gone_ids and i in now}
            snap.update(_snap([now[i] for i in job.get("new") or [] if i in now]))
            _set_version(rid, to)
            cur = get(rid)
            _recompose(cur)
            update(rid, report=cur["report"], stats=cur["stats"], status="done", job={}, finished_at=db.now())
            _save_version(rid, to, snap, changes, used)
    if auto and not changes["counts"]["facts"]:
        note = f"新しい文書 {len(new_docs)} 件に、報告書に足す事実はありませんでした（版はそのまま）"
        log(rid, "完了", f"自動の更新: {note}・LLM {used} 回")
        from . import research_auto
        research_auto.finished(rid, job, "nochange", frm, changes["counts"], used, note)
        return
    log(rid, "完了", f"第 {to} 版: 新しい事実 {changes['counts']['facts']} 件・書き直した節 {changes['counts']['renewed']} 件"
        f"・LLM {used} 回（上限 {job.get('allot')} 回）")
    if auto:
        from . import research_auto
        research_auto.finished(rid, job, "updated", to, changes["counts"], used)


def _auto_keep(rid: str, job: dict, frm: int, now: dict) -> None:
    """自動の更新で新しい事実が無かった: 報告書を第 frm 版のままにし、確かめた新しい文書を第 frm 版の範囲の文書に
    足す（次の更新で「新しい文書」に数えない）。引用を確かめられなかった事実は第 frm 版のものにする。"""
    to = int(job.get("to") or 0)
    r = get(rid)
    row = _version_row(rid, frm)
    fields = dict(body=row["body"], sources=row["sources"], stats=row["stats"], report=row["report"]) if row else {}
    prev = job.get("prev") or {}
    for a in r["plan"].get("aspects") or []:
        if a["id"] in prev:
            a["status"] = prev[a["id"]] or "done"
            a.pop("new_facts", None)
    db.write("UPDATE research_facts SET version=? WHERE research_id=? AND version=?", (int(frm), rid, to))
    docs = dict(_version_docs(rid, frm))
    docs.update(_snap([now[i] for i in job.get("new") or [] if i in now]))
    db.write("UPDATE research_versions SET docs=? WHERE research_id=? AND n=?",
             (json.dumps(docs, ensure_ascii=False), rid, int(frm)))
    _VDOCS.pop((rid, int(frm)), None)
    update(rid, plan=r["plan"], job={}, status="done", finished_at=db.now(), **fields)


def _abort_update(rid: str, note: str, *, error: bool = False) -> None:
    """更新を取りやめる: この更新で見つけた事実を消し、書き換えていれば節を前の版に戻し、観点の状態を戻す。"""
    with db._write_lock:
        r = get(rid)
        job = r.get("job") or {}
        to, frm = int(job.get("to") or 0), int(job.get("from") or 0)
        if to:
            db.write("DELETE FROM research_facts WHERE research_id=? AND version=?", (rid, to))
        fields: dict = {}
        if job.get("frozen"):
            row = _version_row(rid, frm)
            if row:
                fields.update(body=row["body"], sources=row["sources"], stats=row["stats"], report=row["report"])
        prev = job.get("prev") or {}
        for a in r["plan"].get("aspects") or []:
            if a["id"] in prev:
                a["status"] = prev[a["id"]] or "done"
                a.pop("new_facts", None)
        warnings = list(r["warnings"]) + ([note] if error else [])
        update(rid, plan=r["plan"], job={}, status="done", finished_at=db.now(), warnings=warnings, **fields)
    log(rid, "中止", note)
    if job.get("auto"):
        from . import research_auto
        research_auto.finished(rid, job, "error" if error else "stopped", frm, {},
                               max(0, int(r.get("calls") or 0) - int(job.get("base") or 0)), note)


def _update_changes(rid: str, job: dict, calls: int, web: bool) -> dict:
    """前の版からの変わった点: 新しい事実（節ごと）・書き直した節・表のマスの変化・年表の新しい出来事・
    範囲から無くなった文書（事実と節）・差し替わった文書。出典は事実の単位（key）で持ち、画面でいまの番号に直す。"""
    r = get(rid)
    to = int(job["to"])
    form = r["form"] if r["form"] in FORMS else "overview"
    facts = facts_of(rid)
    fresh = [f for f in facts if f["version"] == to]
    fresh_ids = {f["id"] for f in fresh}
    secs = r["body"].get("sections") or []
    renewed = list((r["body"].get("meta") or {}).get("renewed") or [])
    where: dict[str, str] = {}               # 新しい事実 → 載る節
    if form == "overview":
        by, _ = assign_facts(facts, r["plan"].get("aspects") or [])
        for aid, fs in by.items():
            for f in fs:
                if f["id"] in fresh_ids:
                    where[f["id"]] = aid
    elif form == "compare":
        key_of_name = {a["title"]: a["id"] for a in r["plan"].get("aspects") or []}
        for f in fresh:
            where[f["id"]] = key_of_name.get((f.get("data") or {}).get("target"), "table")
    else:
        for x in secs:
            if x["kind"] == "period":
                keys = {k for row in x.get("rows") or [] for k in row["keys"]}
                for f in fresh:
                    if fact_key(f) in keys:
                        where.setdefault(f["id"], x["key"])
    if form == "overview":                   # 観点の間で重なった事実は、節に載る 1 件だけを数える
        fresh = [f for f in fresh if f["id"] in where]
    else:
        seen: set[tuple[str, str]] = set()
        fresh = [f for f in fresh if not ((fact_key(f), f["claim"].strip()) in seen
                                          or seen.add((fact_key(f), f["claim"].strip())))]
    new_facts = [{"id": f["id"], "key": fact_key(f), "section": where.get(f["id"], ""), "claim": f["claim"][:200],
                  "origin": f.get("origin") or "vault", "doc_id": f["doc_id"]} for f in fresh]
    cells, events = [], []
    if form == "compare":
        names = [a["title"] for a in r["plan"].get("aspects") or [] if not a.get("skip")]
        items = list(r["plan"].get("items") or [])
        before = forms.build_cells(names, items, [f for f in facts if f["id"] not in fresh_ids], fact_key)
        after = forms.build_cells(names, items, facts, fact_key)
        for it in items:
            for t in names:
                b, a = before[it][t]["values"], after[it][t]["values"]
                if [v["value"] for v in b] != [v["value"] for v in a] or \
                        [sorted(v["keys"]) for v in b] != [sorted(v["keys"]) for v in a]:
                    cells.append({"item": it, "target": t, "before": b, "after": a,
                                  "conflict": after[it][t]["conflict"]})
    elif form == "timeline":
        old_keys = {fact_key(f) for f in facts if f["id"] not in fresh_ids}
        evs, _ = forms.build_events(facts, fact_key)
        for e in evs:
            if e["keys"] and not set(e["keys"]) & old_keys:
                events.append({"date": forms.date_label(e["date"]), "text": e["text"], "keys": e["keys"],
                               "inferred": e["inferred"], "conflict": e["conflict"]})
    sections = []
    for x in secs:
        if x["kind"] == "missing":
            continue
        n_new = len(cells) if x["kind"] == "table" else len(events) if x["kind"] == "timeline" else \
            sum(1 for k in where.values() if k == x["key"])
        if n_new or x["key"] in renewed or x.get("candidates") or x.get("outdated"):
            sections.append({"key": x["key"], "heading": x["heading"], "kind": x["kind"], "new": n_new,
                             "renewed": x["key"] in renewed, "candidates": len(x.get("candidates") or []),
                             "outdated": bool(x.get("outdated"))})
    # 範囲から無くなった文書: その事実と、その事実を引用している節
    gone = []
    ref_doc = {s["ref"]: s["doc_id"] for s in r["sources"]}
    for g in job.get("gone") or []:
        refs = {ref for ref, d in ref_doc.items() if d == g["id"]}
        gone.append(dict(g, sections=[x["heading"] for x in secs if x["kind"] != "missing" and _cited(x["text"]) & refs]))
    prev = _version_row(rid, int(job["from"]), full=False) or {}
    superseded = list(dict.fromkeys(list((prev.get("changes") or {}).get("superseded") or [])
                                    + [x["old"] for x in job.get("replaced") or []]))
    counts = {"facts": len(fresh), "docs": len(job.get("new") or []), "renewed": len(renewed),
              "candidates": sum(len(x.get("candidates") or []) for x in secs), "cells": len(cells),
              "events": len(events), "gone": len(gone), "web": sum(1 for f in fresh if f.get("origin") == "web")}
    return {"from": int(job["from"]), "to": to, "new_docs": list(job.get("new_info") or []), "gone_docs": gone,
            "gone_state": "", "replaced": list(job.get("replaced") or []), "superseded": superseded,
            "sections": sections, "new_facts": new_facts[:300], "renewed": renewed, "cells": cells[:200],
            "events": events[:200], "web": web, "calls": int(calls), "counts": counts,
            "nothing": not (fresh or gone or renewed)}


def gone_action(rid: str, action: str) -> dict:
    """範囲から無くなった文書の事実を節から外す（exclude: LLM を使わずに、その事実だけで書いた文を除き、表・年表を
    組み直す）か、残す（keep）。"""
    if action not in ("exclude", "keep"):
        raise ValueError("選び方が正しくありません")
    with db._write_lock:
        r = _editable(rid)
        if any(x.get("busy") for x in r["body"]["sections"]):
            raise ValueError("節の書き直しの途中です。終わってから選んでください")
        n = int(r.get("version") or 0)
        row = _version_row(rid, n, full=False) if n else None
        ch = (row or {}).get("changes") or {}
        if not ch.get("gone_docs"):
            raise ValueError("範囲から無くなった文書はありません")
        if ch.get("gone_state") == "excluded":
            raise ValueError("もう節から外しました")
        ids = [g["id"] for g in ch["gone_docs"]]
        if action == "exclude":
            db.write(f"UPDATE research_facts SET excluded=1 WHERE research_id=? AND doc_id IN ({','.join('?' * len(ids))})",
                     (rid, *ids))
            write_report(rid, None, job={"kind": "exclude", "label": "範囲から無くなった文書の事実を外す"})
        ch["gone_state"] = "excluded" if action == "exclude" else "kept"
        db.write("UPDATE research_versions SET changes=? WHERE research_id=? AND n=?",
                 (json.dumps(ch, ensure_ascii=False), rid, n))
    log(rid, "更新", "範囲から無くなった文書の事実を節から外しました" if action == "exclude"
        else "範囲から無くなった文書の事実を残しました")
    return get(rid)


def _candidate_line(r: dict, x: dict, f: dict, ref: str) -> str:
    d = f.get("data") or {}
    if r["form"] == "compare" and d.get("item"):
        return f"- {d['item']}: {d.get('value') or f['claim']} [{ref}]"
    if r["form"] == "timeline" and d.get("date"):
        return f"- {forms.date_label(d['date'])}: {f['claim'].rstrip('。')}。[{ref}]"
    return f"- {f['claim'].rstrip('。')}。[{ref}]"


def candidate_action(rid: str, key: str, action: str, fid: str = "", instruction: str = "") -> dict:
    """人が直した節の「足せる事実」: add=節の末尾に箇条書きで足す・drop=捨てる・rewrite=足せる事実を入れて
    LLM に書き直させる（1 回）・rebuild=表・年表をプログラムで組み直す（手直しは消える）。"""
    if action not in ("add", "drop", "rewrite", "rebuild"):
        raise ValueError("選び方が正しくありません")
    if action == "rewrite":
        with db._write_lock:
            r = _editable(rid)
            x = _find(r, key)
            facts = {f["id"]: f for f in facts_of(rid, wrong=False)}
            ref_of = {(s.get("key") or s["chunk_id"]): s["ref"] for s in r["sources"]}
            refs = list(dict.fromkeys(ref_of[fact_key(facts[i])] for i in x.get("candidates") or []
                                      if i in facts and fact_key(facts[i]) in ref_of))
            if not refs:
                raise ValueError("足せる事実がありません")
        text = (instruction.strip().rstrip("。") + "。" if instruction.strip() else "") + \
            "新しい事実 " + "".join(f"[{x}]" for x in refs[:20]) + " を本文に入れる"
        return rewrite_section(rid, key, text, clear_candidates=True)
    with db._write_lock:
        r = _editable(rid)
        x = _find(r, key)
        if x.get("busy"):
            raise ValueError("書き直しの途中です")
        cands = list(x.get("candidates") or [])
        if action == "rebuild":
            if x["kind"] not in ("table", "timeline"):
                raise ValueError("組み直せるのは表と年表だけです")
            x.update(edited=False, rewritten=False, original="", candidates=[], instruction="")
            r = _save_body(r)
            write_report(rid, None, job={"kind": "rebuild", "label": f"「{x['heading']}」を組み直す"})
            log(rid, "手直し", f"「{x['heading']}」をプログラムで組み直しました")
            return get(rid)
        if fid not in cands:
            raise LookupError("足せる事実が見つかりません")
        cands.remove(fid)
        if action == "add":
            if x["kind"] in ("table", "timeline"):
                raise ValueError("表・年表には「組み直す」で入れてください")
            f = next((f for f in facts_of(rid) if f["id"] == fid), None)
            ref = next((s["ref"] for s in r["sources"] if f and (s.get("key") or s["chunk_id"]) == fact_key(f)), "")
            if not f or not ref:
                raise LookupError("事実が見つかりません")
            if not (x["edited"] or x["rewritten"]):
                x["original"] = x["text"]
            line = _candidate_line(r, x, f, ref)
            x.update(text=x["text"].rstrip() + "\n" + line, edited=True, edited_at=db.now())
            trace.merge(x, {trace.sig(line): [f["id"]]})
        x["candidates"] = cands
        r = _save_body(r)
    log(rid, "手直し", f"節「{x['heading']}」: 足せる事実を{'入れました' if action == 'add' else '捨てました'}")
    return r


def versions_brief(rid: str) -> list[dict]:
    out = []
    for row in db.query("SELECT n, calls, created_at, changes FROM research_versions WHERE research_id=? ORDER BY n",
                        (rid,)):
        try:
            ch = json.loads(row["changes"] or "{}")
        except ValueError:
            ch = {}
        c = ch.get("counts") or {}
        out.append({"n": row["n"], "at": row["created_at"], "calls": row["calls"], "docs": c.get("docs", 0),
                    "facts": c.get("facts", 0), "renewed": c.get("renewed", 0), "gone": c.get("gone", 0)})
    return out


def version_view(r: dict, n: int | None) -> dict:
    """第 n 版の報告書（いまの版はいまの報告書。前の版は残した節・出典・統計で）。"""
    latest = int(r.get("version") or 0)
    if not n or int(n) == latest:
        return dict(r, view_version=latest)
    row = _version_row(r["id"], int(n))
    if not row:
        raise LookupError(f"第 {n} 版が見つかりません")
    v = dict(r, body=row["body"], sources=row["sources"], stats=row["stats"], view_version=int(n),
             version_at=row["created_at"])
    _recompose(v)
    return v


def changes_of(rid: str) -> dict:
    """いまの版の「前回からの変わった点」と、いまの版の後の範囲の変化（画面の帯）。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    r = ensure_version(ensure_body(r))
    n = int(r.get("version") or 0)
    ch = ((_version_row(rid, n, full=False) or {}).get("changes") or {}) if n >= 2 else {}
    return {"version": n, "changes": ch, "news": news(r) if r["status"] not in ACTIVE and n else {}}


def version_detail(rid: str, n: int) -> dict:
    """第 n 版の報告書（画面で前の版を読む）。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    v = version_view(ensure_body(r), n)
    trace.attach(v, facts_of(rid, verified=None, excluded=None))
    row = _version_row(rid, n, full=False) or {}
    return {"n": int(n), "latest": int(r.get("version") or 0), "at": row.get("created_at") or 0,
            "body": v["body"], "sources": v["sources"], "stats": v["stats"], "report": v["report"],
            "changes": row.get("changes") or {}}


def _diff_units(v: dict) -> dict[str, dict]:
    key_of_ref = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in v["sources"]}
    out = {}
    for x in v["body"].get("sections") or []:
        units = []
        for line in (x.get("text") or "").split("\n"):
            if not line.strip():
                continue
            if x["kind"] in ("table", "timeline") or line.lstrip().startswith("|"):
                parts = [line]
            else:
                parts = [m.group(0) for m in _SENT.finditer(line) if m.group(0).strip()]
            for s in parts:
                keyed = _to_keys(s.strip(), key_of_ref)
                units.append((re.sub(r"\s+", "", keyed), keyed))
        out[x["key"]] = {"heading": x["heading"], "kind": x["kind"], "units": units}
    return out


def diff_versions(rid: str, a: int, b: int) -> dict:
    """2 つの版を節ごとに比べる（文の単位。出典の番号の振り直しは違いに数えない）。文は新しい方（b）の出典番号で
    示し、b に無い出典は「第 a 版の S3」のように示す。"""
    import difflib
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    va, vb = version_view(r, a), version_view(r, b)
    ua, ub = _diff_units(va), _diff_units(vb)
    ref_a = {(s.get("key") or s.get("chunk_id")): s["ref"] for s in va["sources"]}
    ref_b = {(s.get("key") or s.get("chunk_id")): s["ref"] for s in vb["sources"]}

    def show(keyed: str) -> str:
        return _KEY_TOKEN.sub(lambda m: f"[{ref_b[m.group(1)]}]" if m.group(1) in ref_b else
                              (f"[第{a}版 {ref_a[m.group(1)]}]" if m.group(1) in ref_a else ""), keyed)
    keys = list(ub) + [k for k in ua if k not in ub]
    sections = []
    for key in keys:
        xa, xb = ua.get(key) or {"units": []}, ub.get(key) or {"units": []}
        sm = difflib.SequenceMatcher(a=[u[0] for u in xa["units"]], b=[u[0] for u in xb["units"]], autojunk=False)
        ops = []
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag == "equal":
                ops += [{"op": "same", "text": show(xb["units"][j][1])} for j in range(j1, j2)]
                continue
            ops += [{"op": "del", "text": show(xa["units"][i][1])} for i in range(i1, i2)]
            ops += [{"op": "add", "text": show(xb["units"][j][1])} for j in range(j1, j2)]
        sections.append({"key": key, "heading": (ub.get(key) or ua.get(key))["heading"],
                         "kind": (ub.get(key) or ua.get(key))["kind"], "only": "a" if key not in ub else
                         "b" if key not in ua else "", "added": sum(1 for o in ops if o["op"] == "add"),
                         "removed": sum(1 for o in ops if o["op"] == "del"), "ops": ops})
    return {"a": int(a), "b": int(b), "sections": sections,
            "changed": sum(1 for x in sections if x["added"] or x["removed"])}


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
                    job = (get(rid) or {}).get("job") or {}
                    if job.get("kind") == "update":     # 更新の失敗: 報告書を前の版のままにする
                        _abort_update(rid, f"{job.get('label') or '報告書の更新'}は内部エラーで止まりました: {e}",
                                      error=True)
                    elif job:             # 調べ直しの失敗: 前の報告書を残す
                        try:
                            write_report(rid, None, job=job)
                        except Exception:  # noqa: BLE001
                            traceback.print_exc()
                        cur = get(rid)
                        update(rid, status="done", job={}, finished_at=db.now(),
                               warnings=list(cur["warnings"]) + [f"{job.get('label') or '調べ直し'}は内部エラーで止まりました: {e}"])
                    else:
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
            RUNNER.enqueue(rid)     # 調べていた観点は running のまま: 読めた段落と事実を残して続きから（v0.24.0）
        n += 1
    return n


# ---------------------------------------------------------------- 画面・API 向け

def progress_of(r: dict) -> float:
    """一覧の小さな進み具合の棒（0〜1）: 観点の調査で 85%、節の執筆で残り。調べ直しは job の観点だけで数える。"""
    if r["status"] in ("done", "stopped", "failed"):
        return 1.0
    if r["status"] == "paused":
        aspects = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")] or [None]
        done = sum(1 for a in aspects if a and a.get("status") in ("done", "skipped"))
        return round(min(0.85, 0.08 + 0.77 * done / len(aspects)), 3)
    if r["status"] != "running":
        return 0.03 if r["status"] == "planning" else 0.06
    ids = set((r.get("job") or {}).get("aspects") or [])
    aspects = [a for a in r["plan"].get("aspects") or [] if not a.get("skip") and (not ids or a["id"] in ids)] or [None]
    done = sum(1 for a in aspects if a and a.get("status") in ("done", "skipped"))
    drafts = len(r["body"].get("sections") or []) if r["body"].get("draft") else 0
    return round(min(0.99, 0.08 + 0.77 * done / len(aspects) + 0.15 * min(1, drafts / len(aspects))), 3)


def status_brief() -> dict:
    """画面の上の段（数秒ごとに読む）向け: 進行中の調査と、この 1 日に終わった調査（終わったらお知らせする）。
    auto はこの 1 日の自動の更新の結果（変化があったときだけ知らせる。変化なし・中止は知らせない）。"""
    from . import research_auto
    rows = db.query("SELECT id,title,theme,status,finished_at FROM research WHERE status IN ('planning','queued','running') "
                    "OR finished_at > ? ORDER BY created_at DESC LIMIT 30", (db.now() - 86400,))
    auto = research_auto.auto_brief()
    titles = {r["id"]: r["title"] or r["theme"][:40] for r in rows}
    for rid in [x for x in auto if x not in titles]:
        row = db.one("SELECT title,theme FROM research WHERE id=?", (rid,))
        if row:
            titles[rid] = row["title"] or row["theme"][:40]
    return {"active": [r["id"] for r in rows if r["status"] in ACTIVE],
            "finished": [{"id": r["id"], "title": r["title"] or r["theme"][:40], "status": r["status"],
                          "finished_at": r["finished_at"]} for r in rows if r["status"] not in ACTIVE],
            "auto": {rid: dict(a, title=titles.get(rid, "")) for rid, a in auto.items() if rid in titles}}


def summary_row(r: dict, schedule: dict | None = None) -> dict:
    aspects = r["plan"].get("aspects") or []
    return {"id": r["id"], "title": r["title"], "theme": r["theme"], "status": r["status"],
            "status_label": r["status_label"], "depth": r["depth"], "mode": r["mode"], "form": r["form"],
            "sensitivity": r["sensitivity"], "calls": r["calls"], "budget": r["budget"],
            "aspects": len(aspects), "aspects_done": sum(1 for a in aspects if a.get("status") in ("done", "skipped")),
            "unit": FORMS.get(r["form"], FORMS["overview"])["unit"], "job": (r.get("job") or {}).get("label", ""),
            "items": len(r["plan"].get("items") or []),
            "progress": progress_of(r), "origin": (r.get("origin") or {}).get("kind", ""),
            "writing": bool(r["body"].get("draft")) and r["status"] == "running",
            "version": int(r.get("version") or 0), "news": int(r.get("news_count") or 0), "schedule": schedule,
            "template": (r.get("origin") or {}).get("title", "") if (r.get("origin") or {}).get("kind") == "template" else "",
            "pause": (r.get("pause") or {}).get("reason", "") if r["status"] == "paused" else "",
            "created_at": r["created_at"], "updated_at": r["updated_at"], "finished_at": r["finished_at"]}


def list_all() -> dict:
    from . import research_auto
    cfg = load_config()
    docs = db.list_docs()
    scheds = research_auto.schedules_brief()
    rows = []
    for x in db.query("SELECT * FROM research ORDER BY created_at DESC LIMIT 200"):
        r = _row(x)
        if r["status"] not in ACTIVE and r["report"]:
            try:        # 範囲に増えた文書の数（一覧の「新しい文書」の印）
                r = ensure_version(ensure_body(r), docs)
                r["news_count"] = len(news(r, docs, brief=True)["new"])
            except Exception:  # noqa: BLE001 - 一覧は止めない
                traceback.print_exc()
        rows.append(summary_row(r, scheds.get(r["id"])))
    wc = websearch.settings(cfg)
    return {"research": rows, "depths": depth_catalog(cfg), "default_depth": cfg["research"]["depth"],
            "forms": FORMS, "form_hints": FORM_HINTS, "runner": RUNNER.status(),
            "form_limits": {"targets": forms.TARGETS, "items": forms.ITEMS, "events": forms.EVENTS},
            "event_suggest": forms.EVENT_SUGGEST, "generic_items": forms.GENERIC_ITEMS,
            "web": {"enabled": bool(wc.get("enabled")), "engine": wc.get("engine"), "max_urls": websearch.MAX_URLS,
                    "folder": websearch.FOLDER},
            "templates": research_auto.list_templates(),
            "auto": {"daily_limit": int(cfg["research"].get("auto_daily_limit", 60)),
                     "used_today": research_auto.usage_today()}}


def detail(rid: str) -> dict | None:
    r = get(rid)
    if not r:
        return None
    r = ensure_body(r)
    docs = db.list_docs()
    r = ensure_version(r, docs)
    cfg = load_config()
    web_on = websearch.enabled(cfg)
    aspects = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    r["scope_info"] = folders.describe_scope(r["scope"], docs)
    r["versions"] = versions_brief(rid)
    from . import research_auto
    r["schedule"] = research_auto.get_schedule(rid)
    if r["status"] not in ACTIVE and r["version"] >= 1:
        r["news"] = news(r, docs)
    ch = {}
    if int(r["version"] or 0) >= 2:
        ch = (_version_row(rid, r["version"], full=False) or {}).get("changes") or {}
        r["changes"] = ch
    r["needed"] = int(r["job"]["allot"]) if r.get("job") else \
        calls_needed(r["depth"], len(aspects), sum(1 for a in aspects if needs_external(a, r["external"], web_on)),
                     r["form"])
    r["unit"] = FORMS.get(r["form"], FORMS["overview"])["unit"]
    r["form_limits"] = {"targets": forms.TARGETS, "items": forms.ITEMS, "events": forms.EVENTS}
    r["aspect_calls"] = aspect_calls(r["depth"]) if r["depth"] in DEPTHS else 0
    wc = websearch.settings(cfg)
    r["web"] = {"enabled": web_on, "engine": wc.get("engine"), "web_calls": web_calls(r["depth"]),
                "pages": DEPTHS[r["depth"]]["web_pages"], "queries": DEPTHS[r["depth"]]["web_queries"],
                "seconds": WEB_SECONDS}
    if r["status"] in ("plan", "queued", "running") and web_on:    # 計画の画面: 送らない検索語に印を付ける
        qs = [q for a in aspects if a.get("web") for q in a.get("web_queries") or []]
        r["guard"] = websearch.guard(qs, cfg) if qs else {}
    mats = list((r["external"] or {}).get("doc_ids") or []) + list(((r["external"] or {}).get("fetched") or {}).values())
    ext = websearch.external_docs(mats)
    r["materials"] = [dict(ext[d], status=(db.get_doc(d) or {}).get("status", "deleted")) for d in mats if d in ext]
    r["depth_label"] = DEPTHS[r["depth"]]["label"]
    r["seconds_per_call"] = seconds_per_call()
    # 見込み（v0.27.0）: LLM 1 回の時間（仕事の種類ごとの記録の中央値）。計画の画面はこれで内訳を出す
    r["timing"] = timing_of(cfg, prof_of(r, cfg))
    r["time_limits"] = list(rtime.LIMITS)
    if r["status"] == "plan":
        r["estimate"] = estimate_of(r, cfg, timing=r["timing"])
    r["progress"] = progress_of(r)
    r["queue_position"] = (RUNNER.status()["queue"].index(rid) + 1) if rid in RUNNER.status()["queue"] else 0
    ledger.ready()                      # 事実の台帳（v0.20.0）: 鍵・印の移し替え（一度だけ）・元の文書が変わった
    ledger.refresh_changed()
    facts = facts_of(rid, verified=None, excluded=None)
    lx = ledger.for_research(rid, facts)
    r["ledger"] = ledger.summary(lx, facts)
    chunks = load_chunks(list({f["chunk_id"] for f in facts}))
    in_scope = set(_scope_now(r, docs))
    all_ids = {d["id"] for d in docs}
    base = _version_docs(rid, r["version"]) if r["version"] else {}
    superseded = set(ch.get("superseded") or [])
    newest = int(r["version"] or 0) if int(r["version"] or 0) >= 2 else -1
    if r["form"] == "overview":
        by, _ = assign_facts([f for f in facts if f["verified"] and not f["excluded"] and not f["wrong"]],
                             r["plan"].get("aspects") or [])
        used = {f["id"] for fs in by.values() for f in fs}       # 重なった事実は、点数の高い観点の節でだけ使う
        used |= {f["id"] for f in facts if f["wrong"]}
    else:
        used = {f["id"] for f in facts}
    if r.get("report"):
        trace.attach(r, facts)          # 文ごとの事実・節ごとの確かさ（LLM 0 回）
    aid_of = {a["title"]: a["id"] for a in r["plan"].get("aspects") or []}
    ext = websearch.external_docs({f["doc_id"] for f in facts if f.get("origin") == "web"})
    return {"research": r, "log": logs(rid), "sent": sent_of(rid), "exports": exports_of(rid),
            "facts": [{"id": f["id"], "aspect": f["aspect"], "claim": f["claim"], "quote": f["quote"],
                       "verified": f["verified"], "dup": f["verified"] and not f["excluded"] and f["id"] not in used,
                       "version": f["version"], "new": f["version"] == newest, "excluded": f["excluded"],
                       "gone": f.get("origin") != "web" and f["doc_id"] not in in_scope
                       and (f["doc_id"] in base or f["doc_id"] not in all_ids),
                       "superseded": f["doc_id"] in superseded,
                       "round": f["round"], "chunk_id": f["chunk_id"], "origin": f.get("origin") or "vault",
                       "data": f.get("data") or {},
                       "group": aid_of.get((f.get("data") or {}).get("target"), f["aspect"])
                       if r["form"] == "compare" else f["aspect"],
                       "url": (ext.get(f["doc_id"]) or {}).get("final_url") or (ext.get(f["doc_id"]) or {}).get("url", ""),
                       "site": (ext.get(f["doc_id"]) or {}).get("site", ""),
                       "doc_id": f["doc_id"], "doc_title": (chunks.get(f["chunk_id"]) or {}).get("doc_title", ""),
                       "locator": (chunks.get(f["chunk_id"]) or {}).get("locator", ""),
                       "page": (chunks.get(f["chunk_id"]) or {}).get("page"), **trace.fact_marks(f),
                       "ledger": lx.get(f["id"]) or {},
                       # 確かめで落ちた事実: 引用と見比べる段落の本文（引用に最もよく重なるところ）
                       **({"original": trace.excerpt(f["quote"], (chunks.get(f["chunk_id"]) or {}).get("text", ""))}
                          if not f["verified"] or f.get("checked_at") else {})} for f in facts]}


def trace_of(rid: str, key: str, n: int | None = None, cell: tuple[int, int] | None = None,
             version: int | None = None) -> dict:
    """報告書の文（n）・表のマス（cell）・節から、使った事実・引用・文書の場所をたどる（LLM 0 回）。"""
    return trace.trace_of(rid, key, n, cell, version)


def check_fact(rid: str, fid: str, action: str, by: str = "") -> dict:
    """人の確かめ: adopt（落ちた事実を使う）・unadopt・wrong（誤りの印）・unwrong。誰が・いつを残す。"""
    return trace.check(rid, fid, action, by)


def fix_wrong(rid: str, key: str) -> dict:
    """誤りの事実を使った節を直す: 文の節は誤りの事実を除いて LLM で書き直す（1 回）、表・年表はプログラムで組み直す。"""
    r = _editable(rid)
    x = _find(r, key)
    if x["kind"] in ("table", "timeline"):
        if x.get("busy"):
            raise ValueError("書き直しの途中です")
        with db._write_lock:
            r = _editable(rid)
            x = _find(r, key)
            x.update(edited=False, rewritten=False, original="", candidates=[], instruction="")
            _save_body(r)
        write_report(rid, None, job={"kind": "rebuild", "label": f"「{x['heading']}」を組み直す"})
        log(rid, "人の確かめ", f"「{x['heading']}」を、誤りの事実を除いて組み直しました")
        return get(rid)
    return rewrite_section(rid, key, "", drop_wrong=True)


def _file_name(r: dict, ext: str) -> str:
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", r["title"] or "調査").strip("_")[:60] or "調査"
    if int(r.get("version") or 0) >= 2:
        name += f"_第{int(r.get('view_version') or r['version'])}版"
    return ("【社外秘】" if r["sensitivity"] != "public" else "") + name + ext


def _ready(rid: str, version: int | None = None) -> dict:
    """書き出す報告書（version を渡せばその版）。"""
    r = get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("まだ報告書がありません")
    r = ensure_body(r)
    if int(r.get("version") or 0) >= 2:
        r = version_view(r, version)
    elif version and int(version) != max(1, int(r.get("version") or 0)):
        raise LookupError(f"第 {version} 版が見つかりません")
    return r


def export_markdown(rid: str, version: int | None = None) -> tuple[str, str]:
    """(ファイル名, 本文)。社外秘の資料を使った報告書は、先頭とファイル名に社外秘の印を入れる。"""
    r = _ready(rid, version)
    text = r["report"].rstrip("\n")
    notes: list[str] = []
    if r["body"].get("sections"):         # 人が確かめた事実・誤りの事実を使った文に脚注 [^1]
        def mark(note: str) -> str:
            notes.append(note)
            return f"[^{len(notes)}]"
        secs = trace.footnoted(r, facts_of(rid, verified=None, excluded=None), mark)
        if notes:
            text = compose_markdown(dict(r, body=dict(r["body"], sections=secs))).rstrip("\n")
            text += "\n\n## 注（人の確かめ）\n\n" + "\n".join(f"[^{i}]: {n}" for i, n in enumerate(notes, 1))
    quoted = [s for s in r["sources"] if s.get("used") and s.get("quotes")]
    if quoted:          # 書き出した文書だけで根拠を確かめられるように、出典ごとの引用を付ける
        text += "\n\n## 引用（出典ごと）\n"
        for s in quoted:
            text += f"\n- [{s['ref']}] {s['doc_title']}" + (f" {s['url']}" if s.get("url") else "") + "\n" \
                + "".join(f"  > {q}\n" for q in s["quotes"])
    text = text.rstrip("\n") + "\n"
    if r["sensitivity"] != "public":
        text = "**【社外秘】この報告書は社外秘の資料を含みます。社外へ出さないでください。**\n\n" + text
    return _file_name(r, ".md"), text


def export_docx(rid: str, version: int | None = None) -> tuple[str, bytes]:
    """(ファイル名, Word の中身)。題名・説明・目次・節・分からなかったこと・手直しした節・出典の表。
    社外秘の資料を使った報告書は、各ページの上とファイル名に社外秘の印を入れる。"""
    from .docx_writer import Docx
    r = _ready(rid, version)
    internal = r["sensitivity"] != "public"
    doc = Docx(title=r["title"] or r["theme"][:40],
               header="【社外秘】社外へ出さないでください" if internal else "")
    doc.title(r["title"] or r["theme"][:40])
    for line in header_lines(r):
        doc.para(line, style="Note")
    if internal:
        doc.para("【社外秘】この報告書は社外秘の資料を含みます。社外へ出さないでください。", style="Note", bold=True)
    secs = r["body"].get("sections") or []
    if not secs:                    # 古い形式で節に分けられなかった報告書は、Markdown をそのまま並べる
        doc.markdown(re.sub(r"\A# .*\n", "", r["report"]))
        return _file_name(r, ".docx"), doc.save()
    secs = trace.footnoted(r, facts_of(rid, verified=None, excluded=None), doc.footnote)    # 人の確かめは脚注に
    changed = [x for x in secs if x.get("edited") or x.get("rewritten")]
    toc = [x["heading"] for x in secs] + (["手直しした節"] if changed else []) + ["出典"]
    doc.para("目次", style="TocTitle")
    doc.numbered(toc)
    for x in secs:
        doc.heading(x["heading"], 1)
        if x.get("rewritten"):
            doc.para(f"（LLM で書き直した節・指示「{x.get('instruction') or '読みやすく'}」）", style="Note")
        elif x.get("edited"):
            doc.para("（人が手直しした節）", style="Note")
        doc.markdown(x["text"])
    if changed:
        doc.heading("手直しした節", 1)
        doc.bullets([_change_line(x)[2:] for x in changed])
    doc.heading("出典", 1)
    groups = _source_groups(r["sources"], True)
    if not any(g for _, g in groups):
        doc.para("（なし）")
    for name, g in groups:
        if name:
            doc.heading(name, 2)
        if name == "外部":
            doc.table(["番号", "ページ・サイト", "URL・取得日", "引用"],
                      [[s["ref"], f"{s['doc_title']}\n{s.get('site', '')}（{s.get('site_type_label', '')}）",
                        (s.get("url") or "依頼で渡したファイル") + f"\n取得日 {s.get('fetched', '')}",
                        "\n".join(f"「{q}」" for q in s.get("quotes") or [])] for s in g],
                      widths=[8, 26, 26, 40])
        else:
            doc.table(["番号", "資料", "箇所", "引用"],
                      [[s["ref"], s["doc_title"], s["locator"] if s["locator"] != s["doc_title"] else "",
                        "\n".join(f"「{q}」" for q in s.get("quotes") or [])] for s in g],
                      widths=[8, 26, 18, 48])
    unused = [s for s in r["sources"] if not s["used"]]
    if unused:
        doc.heading("事実を抜き出したが本文で引用していない資料", 2)
        doc.table(["番号", "資料", "箇所"],
                  [[s["ref"], s["doc_title"], (s.get("url") or "") if s.get("kind") == "web" else
                    (s["locator"] if s["locator"] != s["doc_title"] else "")] for s in unused],
                  widths=[10, 50, 40])
    return _file_name(r, ".docx"), doc.save()


_CELL_REFS = re.compile(r"\s*\[([SW]\d+)\]")


def _split_cell(text: str) -> tuple[str, str, bool, bool]:
    """表のマスの文を (値, 出典, 食い違いか, 空か) に分ける（人が手直しした表も読む）。"""
    text = (text or "").strip()
    conflict = text.startswith(CONFLICT)
    refs = list(dict.fromkeys(_CELL_REFS.findall(text)))
    value = _CELL_REFS.sub("", text).strip()
    value = value.replace(" ／ ", "\n").replace("／", "\n")
    return value, ", ".join(refs), conflict, value in ("", forms.EMPTY_CELL)


def export_xlsx(rid: str, version: int | None = None) -> tuple[str, bytes]:
    """(ファイル名, Excel の中身)。比較表の報告書だけ。シート「比較表」（マスの右に出典の列・〔食い違い〕は橙・
    資料に記載なしは灰・見出し行を固定・下に違いの要旨）と「出典」（番号・種類・資料・箇所や URL・取得日・引用）。
    社外秘の資料を使った報告書は、各ページの上とファイル名に社外秘の印を入れる。"""
    from . import xlsx_writer as xw
    r = _ready(rid, version)
    if r["form"] != "compare":
        raise ValueError("Excel で書き出せるのは比較表の報告書だけです")
    notes: list[str] = []

    def mark(note: str) -> str:                 # 人が確かめた事実・誤りの事実を使ったマス・文に ※1 の注
        notes.append(note)
        return f" ※{len(notes)}"
    secs = trace.footnoted(r, facts_of(rid, verified=None, excluded=None), mark) if r["body"].get("sections") else []
    table = next((x for x in secs if x["kind"] == "table"), None)
    rows = forms.parse_table(table["text"]) if table else []
    if len(rows) < 2:
        raise ValueError("比較表が見つかりません")
    internal = r["sensitivity"] != "public"
    wb = xw.Workbook(header="【社外秘】社外へ出さないでください" if internal else "")
    sh = wb.sheet("比較表")
    head, body = rows[0], rows[1:]
    targets = head[1:]
    sh.row([r["title"] or r["theme"][:40]], xw.TITLE)
    for line in header_lines(r):
        sh.row([line], xw.NOTE)
    if internal:
        sh.row(["【社外秘】この表は社外秘の資料を含みます。社外へ出さないでください。"], xw.SECRET)
    sh.row(["〔食い違い〕（橙）は資料によって値が違うマス、「資料に記載なし」（灰）は資料に無いマスです。"
            "出典の番号はシート「出典」にあります。"], xw.NOTE)
    sh.blank()
    sh.row([head[0] or "項目"] + [x for t in targets for x in (t, f"{t} の出典")], xw.HEAD)
    sh.freeze_row = len(sh.rows)
    for row in body:
        values, styles = [row[0]], [xw.HEAD]
        for i in range(len(targets)):
            value, refs, conflict, empty = _split_cell(row[i + 1] if i + 1 < len(row) else "")
            values += [value or forms.EMPTY_CELL, refs]
            styles += [xw.CONFLICT if conflict else xw.EMPTY if empty else xw.CELL, xw.CELL]
        sh.row(values, styles=styles)
    summary = next((x for x in secs if x["kind"] == "summary"), None)
    if summary:
        sh.blank()
        sh.row([summary["heading"]], xw.HEAD)
        for line in [x for x in summary["text"].split("\n") if x.strip()]:
            sh.row([line.strip()], xw.NORMAL)
    if notes:
        sh.blank()
        sh.row(["注（人の確かめ）"], xw.HEAD)
        for i, n in enumerate(notes, 1):
            sh.row([f"※{i} {n}"], xw.NOTE)
    sh.widths = [18] + [w for _ in targets for w in (30, 10)]
    src = wb.sheet("出典")
    src.row(["出典"], xw.TITLE)
    src.blank()
    src.row(["番号", "種類", "資料", "箇所・URL", "取得日", "引用", "本文で引用"], xw.HEAD)
    src.freeze_row = len(src.rows)
    for s in sorted(r["sources"], key=lambda s: (not s.get("used"), _ref_sort(s["ref"]))):
        web = s.get("kind") == "web"
        kind = ("外部（依頼で渡したファイル）" if s.get("file") else f"外部（{s.get('site_type_label') or 'Web'}）") if web \
            else "社内資料"
        where = (s.get("url") or s.get("site") or "") if web else (s["locator"] if s["locator"] != s["doc_title"] else "")
        src.row([s["ref"], kind, s["doc_title"], where, s.get("fetched") or "" if web else "",
                 "\n".join(f"「{q}」" for q in s.get("quotes") or []), "はい" if s.get("used") else "いいえ"], xw.CELL)
    src.widths = [7, 18, 32, 32, 12, 60, 10]
    return _file_name(r, ".xlsx"), wb.save()

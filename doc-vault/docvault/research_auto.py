"""調査のひな形と、報告書の自動の更新（v0.17.0）。

ひな形: 終わった報告書の形・計画（観点・比較の項目・年表の出来事の種類）・範囲（フォルダ名だけ）・深さ・Web の設定を
保存し、テーマの中の名前を空欄（［顧客］）にしておく。使うときは空欄だけを入れて計画の確認から始める（計画を作る
LLM の 1 回は要らない。調べる部分の回数はふつうの調査と同じ）。最初から 3 つ入れておく。ファイルに書き出して人に
渡せる（入るのは範囲のフォルダ名と観点だけで、文書の中身・事実は入れない）。

自動の更新: 報告書ごとに 毎日・毎週（曜日）・毎月（日）と時刻を決め、その時刻に報告書の更新（範囲に増えた文書だけを
調べて次の版を作る。research.start_update）を行う。ワーカーは 1 分ごとに予定を見て、時刻の来た報告書を 1 件ずつ
調査の順番に入れる。
  - 予定の時刻に Doc Vault が止まっていたら、次の起動時に 1 回だけ更新する（間に合わなかった回の数だけはしない）。
    記録と一覧に「前回の予定に間に合わず、起動時に更新」と出す
  - 新しい文書が無ければ LLM を使わずに「変化なし」と記録する。新しい文書に関係する事実が無かったときも版を作らない
  - 相談の回答中・取り込み中は待つ（最大 BUSY_WAIT_MAX 秒）。ほかの調査が動いている間も待つ（1 件ずつ）
  - 1 回の更新は深さの上限の半分まで（観点ごとに 1 回読む分と執筆の分は下回らない）。1 日の合計は設定の上限まで
    （既定 60 回。足りない分は翌日に回す）
  - Web は既定では検索しない。入れたときは計画で確かめた検索語だけを送る（社外秘の語を止める仕組みも同じ）
  - 決めたフォルダに、更新のたびに Word（比較表は Excel も）を置ける。ファイル名に日付と版。上書きしない。
    社外秘の報告書を Doc Vault のデータの外に置くときは、設定するときに確かめる
  - 知らせるのは変化があったときだけ（画面: 右下の知らせ・調査タブの数・許可があればブラウザの通知）
"""
from __future__ import annotations

import calendar
import json
import os
import re
import threading
import time
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

from . import db, folders, research, websearch
from . import research_forms as forms
from .config import load_config
from .textutil import as_str_list

# ---------------------------------------------------------------- ひな形

PH = re.compile(r"［([^［］\n]{1,20})］")       # 空欄（使うときに入れる言葉）
TEMPLATES_SHOWN = 6                               # 依頼の画面に並べる数（最近使った順）
EXPORT_KIND = "docvault-research-template"

BUILTINS = [
    {"builtin": "customer", "name": "顧客の概要と取引の経緯", "form": "overview",
     "theme": "［顧客］の概要と取引の経緯",
     "blanks": [{"label": "顧客", "hint": "例: 〇〇工業"}],
     "plan": {"aspects": [
         {"title": "会社の概要", "question": "［顧客］はどんな会社か（事業・規模・拠点）？", "keywords": ["［顧客］", "会社概要"]},
         {"title": "取引の経緯", "question": "［顧客］との取引はいつ始まり、どう推移してきたか？", "keywords": ["［顧客］", "取引"]},
         {"title": "主な製品・案件", "question": "［顧客］と取引している主な製品・案件は何か？", "keywords": ["［顧客］", "案件"]},
         {"title": "窓口と関係者", "question": "［顧客］側の窓口・関係者と、社内の担当は誰か？", "keywords": ["［顧客］", "担当"]},
         {"title": "課題と要望", "question": "［顧客］から出ている課題・要望・クレームは何か？", "keywords": ["［顧客］", "要望"]},
         {"title": "今後の予定", "question": "［顧客］との今後の予定・商談・決定事項は何か？", "keywords": ["［顧客］", "予定"]}]}},
    {"builtin": "compare", "name": "製品の比較", "form": "compare",
     "theme": "［製品A］と［製品B］の比較",
     "blanks": [{"label": "製品A", "hint": "例: 製品 X100"}, {"label": "製品B", "hint": "例: 製品 Y200"}],
     "plan": {"aspects": [{"title": "［製品A］"}, {"title": "［製品B］"}],
              "items": ["概要", "仕様・性能", "価格・費用", "納期・時期", "保証・サポート", "実績"]}},
    {"builtin": "timeline", "name": "不具合・案件の経緯", "form": "timeline",
     "theme": "［対象］の経緯",
     "blanks": [{"label": "対象", "hint": "例: 〇〇の不具合、△△案件"}],
     "plan": {"subject": "［対象］", "aspects": [
         {"title": "発生・発覚"}, {"title": "調査・原因"}, {"title": "対策・処置"},
         {"title": "顧客への説明・対応"}, {"title": "決定事項"}, {"title": "今後の予定"}]}},
]


def _strings(plan: dict, fn) -> dict:
    """計画の文字（観点の見出し・質問・検索語・Web の検索語、比較の項目、年表の対象）に fn をかける。"""
    out = {"aspects": []}
    for a in plan.get("aspects") or []:
        if not isinstance(a, dict):
            continue
        out["aspects"].append({"title": fn(str(a.get("title") or "")), "question": fn(str(a.get("question") or "")),
                               "keywords": [fn(str(k)) for k in a.get("keywords") or []],
                               "web": bool(a.get("web")), "web_queries": [fn(str(q)) for q in a.get("web_queries") or []]})
    if plan.get("items"):
        out["items"] = [fn(str(x)) for x in plan["items"]]
    if plan.get("subject"):
        out["subject"] = fn(str(plan["subject"]))
    return out


def _clean_plan(plan, form: str) -> dict:
    plan = plan if isinstance(plan, dict) else {}
    aspects = []
    limit = forms.TARGETS[1] if form == "compare" else forms.EVENTS[1] if form == "timeline" else research.MAX_ASPECTS
    for a in plan.get("aspects") or []:
        if not isinstance(a, dict):
            continue
        title = str(a.get("title") or "").strip()[:40]
        question = str(a.get("question") or "").strip()[:300]
        if not title and not question:
            continue
        web = a.get("web") is True
        aspects.append({"title": title or question[:20], "question": question,
                        "keywords": as_str_list(a.get("keywords") or [], limit=6, maxlen=40), "web": web,
                        "web_queries": as_str_list(a.get("web_queries") or [], limit=3, maxlen=80) if web else []})
        if len(aspects) >= limit:
            break
    out: dict = {"aspects": aspects}
    if form == "compare":
        out["items"] = research.clean_items(plan.get("items"))
    if form == "timeline":
        out["subject"] = str(plan.get("subject") or "").strip()[:60]
    return out


def _blanks_of(t: dict, hints: list | None = None) -> list[dict]:
    """テーマ・目的・計画に出てくる空欄（出てくる順）。hint（入れる例）は前の値を引き継ぐ。"""
    old = {str(b.get("label") or ""): str(b.get("hint") or "")[:40] for b in hints or [] if isinstance(b, dict)}
    seen: list[str] = []
    texts = [t.get("theme") or "", t.get("purpose") or ""]
    _strings(t.get("plan") or {}, lambda s: texts.append(s) or s)
    for s in texts:
        for m in PH.finditer(s):
            if m.group(1) not in seen:
                seen.append(m.group(1))
    return [{"label": x, "hint": old.get(x, "")} for x in seen[:6]]


def _clean_template(data: dict) -> dict:
    """ひな形の中身をそろえる（保存・読み込みのとき）。範囲はフォルダ名とタグだけ（個別の文書は持たない）。"""
    data = data if isinstance(data, dict) else {}
    name = re.sub(r"\s+", " ", str(data.get("name") or "")).strip()[:40]
    theme = str(data.get("theme") or "").strip()[:1000]
    if not name:
        raise ValueError("ひな形の名前を入れてください")
    if not theme:
        raise ValueError("ひな形のテーマがありません")
    form = research.usable_form(str(data.get("form") or ""))
    plan = _clean_plan(data.get("plan"), form)
    if not plan["aspects"]:
        raise ValueError(f"ひな形に{research.FORMS[form]['unit']}がありません")
    scope = data.get("scope") if isinstance(data.get("scope"), dict) else {}
    scope = folders.clean_scope({"folders": scope.get("folders") or [], "tags": scope.get("tags") or []})
    scope.pop("doc_ids", None)
    t = {"name": name, "form": form, "theme": theme, "purpose": str(data.get("purpose") or "").strip()[:300],
         "plan": plan, "scope": scope,
         "depth": data.get("depth") if data.get("depth") in research.DEPTHS else "standard",
         "mode": data.get("mode") if data.get("mode") in ("auto", "local", "cloud") else "auto",
         "web": any(a["web"] for a in plan["aspects"]) or data.get("web") is True}
    t["blanks"] = _blanks_of(t, data.get("blanks") if isinstance(data.get("blanks"), list) else [])
    return t


def _plan_summary(plan: dict, form: str) -> str:
    n = len(plan.get("aspects") or [])
    return (f"対象 {n}・項目 {len(plan.get('items') or [])}" if form == "compare"
            else f"出来事の種類 {n}" if form == "timeline" else f"観点 {n}")


def _tpl_row(row) -> dict:
    d = dict(row)
    for key, empty in (("plan", {}), ("scope", {}), ("blanks", [])):
        try:
            d[key] = json.loads(d.get(key) or json.dumps(empty))
        except ValueError:
            d[key] = type(empty)()
    d["web"] = bool(d.get("web"))
    d["summary"] = _plan_summary(d["plan"], d["form"])
    d["form_label"] = research.FORMS.get(d["form"], research.FORMS["overview"])["label"]
    d["depth_label"] = research.DEPTHS.get(d["depth"], research.DEPTHS["standard"])["label"]
    d["scope_label"] = "、".join((d["scope"].get("folders") or [])[:3]) or "すべての文書"
    return d


def _insert_template(t: dict, *, builtin: str = "") -> dict:
    if not builtin:
        _seed()                   # 最初のひな形を先に入れる（作った順の並びをそろえる）
    tid = db.new_id("t")
    now = db.now()
    db.write("INSERT INTO research_templates(id,name,form,theme,purpose,plan,scope,depth,mode,web,blanks,builtin,"
             "used_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
             (tid, t["name"], t["form"], t["theme"], t["purpose"], json.dumps(t["plan"], ensure_ascii=False),
              json.dumps(t["scope"], ensure_ascii=False), t["depth"], t["mode"], int(t["web"]),
              json.dumps(t["blanks"], ensure_ascii=False), builtin, 0, now, now))
    return get_template(tid)


def _seed() -> None:
    """最初のひな形を 1 度だけ入れる（消したものは、設定の「最初のひな形を入れ直す」まで戻さない）。"""
    if db.one("SELECT 1 FROM meta WHERE key='research_templates_v1'"):
        return
    with db._write_lock:
        if db.one("SELECT 1 FROM meta WHERE key='research_templates_v1'"):
            return
        restore_builtins()
        db.write("INSERT OR REPLACE INTO meta(key,value) VALUES('research_templates_v1','1')")


def restore_builtins() -> int:
    """最初から入れておくひな形のうち、無いものを入れ直す。入れた数を返す。"""
    have = {r["builtin"] for r in db.query("SELECT builtin FROM research_templates WHERE builtin != ''")}
    n = 0
    for b in BUILTINS:
        if b["builtin"] not in have:
            _insert_template(_clean_template(b), builtin=b["builtin"])
            n += 1
    return n


def list_templates() -> list[dict]:
    """ひな形（最近使った順。使っていないものは作った順）。"""
    _seed()
    return [_tpl_row(r) for r in db.query(
        "SELECT * FROM research_templates ORDER BY used_at DESC, created_at ASC, rowid ASC")]


def get_template(tid: str) -> dict | None:
    row = db.one("SELECT * FROM research_templates WHERE id=?", (tid,))
    return _tpl_row(row) if row else None


def _need_template(tid: str) -> dict:
    t = get_template(tid)
    if not t:
        raise LookupError("ひな形が見つかりません")
    return t


def _unique_name(name: str, skip: str = "") -> str:
    names = {r["name"] for r in db.query("SELECT id,name FROM research_templates") if r["id"] != skip}
    if name not in names:
        return name
    i = 2
    while f"{name}（{i}）" in names:
        i += 1
    return f"{name}（{i}）"


_GENERIC = re.compile(r"^(概要|経緯|比較|課題|状況|動向|推移|対策|一覧|まとめ|調査|報告|内容|現状|今後|予定|"
                      r"要点|全体|主な|取引|関係|問題|対応|違い|特徴|方針|結果|件|こと|もの)$")


def template_draft(rid: str) -> dict:
    """報告書からひな形を作る画面の下書き: 名前・テーマと、空欄にする言葉の候補（比較表は対象・時系列は年表の対象・
    概要はテーマの言葉のうち観点の質問に繰り返し出てくるもの）。"""
    r = research.get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("報告書ができてからひな形にできます")
    theme = r["theme"]
    active = [a for a in r["plan"].get("aspects") or [] if not a.get("skip")]
    cands: list[dict] = []

    def add(text: str, label: str) -> None:
        text = text.strip()
        if 2 <= len(text) <= 40 and text in theme and not any(c["text"] == text for c in cands):
            cands.append({"text": text, "label": label})

    if r["form"] == "compare":
        for i, a in enumerate(active[:forms.TARGETS[1]]):
            add(a["title"], f"対象{'ABCDE'[i]}")
    elif r["form"] == "timeline":
        add(str(r["plan"].get("subject") or ""), "対象")
    words = [w.strip() for w in re.split(r"[、。・，,/／「」『』（）()]+|について|における|に関する|に関して|との|から|"
                                         r"まで|の|と|を|は|が|で|に|や|へ", theme)]
    words = [w for w in words if len(w) >= 2 and not _GENERIC.match(w)]
    text_of = [f"{a['title']} {a['question']} {' '.join(a.get('keywords') or [])}" for a in active]
    scored = sorted(((sum(1 for t in text_of if w in t), -theme.index(w), w) for w in dict.fromkeys(words)), reverse=True)
    for score, _, w in scored:
        if score >= max(1, len(active) // 2) and len(cands) < 4:
            add(w, "対象" if not cands else f"言葉{len(cands) + 1}")
    fields = _from_report_fields(r, [])
    return {"name": (r["title"] or theme)[:40], "theme": theme, "purpose": r["purpose"], "form": r["form"],
            "candidates": cands, "summary": _plan_summary(fields["plan"], fields["form"]),
            "form_label": research.FORMS.get(r["form"], research.FORMS["overview"])["label"],
            "scope": folders.scope_folders(r["scope"]), "tags": list(r["scope"].get("tags") or []), "dropped_docs": len(r["scope"].get("doc_ids") or []),
            "web": any(a.get("web") for a in active), "depth": r["depth"],
            "depth_label": research.DEPTHS.get(r["depth"], research.DEPTHS["standard"])["label"]}


def _from_report_fields(r: dict, blanks: list[dict]) -> dict:
    """報告書の依頼と計画から、ひな形の中身を作る（blanks の言葉を ［ラベル］ に置き換える。長い言葉から）。"""
    pairs = sorted(((b["text"], b["label"]) for b in blanks), key=lambda x: -len(x[0]))

    def sub(s: str) -> str:
        for text, label in pairs:
            s = s.replace(text, f"［{label}］")
        return s

    plan = r["plan"]
    form = r["form"] if r["form"] in research.FORMS else "overview"
    base = {"aspects": [a for a in plan.get("aspects") or [] if not a.get("skip")],
            "items": plan.get("items") if form == "compare" else None,
            "subject": plan.get("subject") if form == "timeline" else None}
    new_plan = _strings(base, sub)
    if form == "compare":           # 比較表の質問は、使うときに対象と項目から作り直す
        for a in new_plan["aspects"]:
            a["question"] = ""
            a["keywords"] = [k for k in a["keywords"] if k != a["title"]]
    if form == "timeline":
        subject = str(plan.get("subject") or r["theme"][:60])
        for a, a0 in zip(new_plan["aspects"], base["aspects"]):
            if a0.get("question") == research.event_question(subject, a0["title"]):
                a["question"] = ""                      # 決まった形の質問は、使うときに対象から作り直す
    scope = folders.clean_scope(r["scope"])
    return {"form": form, "theme": sub(r["theme"]), "purpose": sub(r["purpose"] or ""), "plan": new_plan,
            "scope": {"folders": scope["folders"], "tags": scope["tags"]}, "depth": r["depth"], "mode": r["mode"],
            "web": any(a.get("web") for a in base["aspects"])}


def template_from_report(rid: str, body: dict) -> dict:
    """終わった報告書をひな形にする。body: {name, blanks: [{text: "A社", label: "顧客"}]}。"""
    r = research.get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("報告書ができてからひな形にできます")
    blanks = []
    for b in body.get("blanks") or [] if isinstance(body.get("blanks"), list) else []:
        if not isinstance(b, dict):
            continue
        text = str(b.get("text") or "").strip()[:40]
        label = re.sub(r"[［］\[\]\s]+", "", str(b.get("label") or ""))[:20]
        if not text:
            continue
        if not label:
            raise ValueError(f"「{text}」の空欄の名前を入れてください")
        if text not in r["theme"]:
            raise ValueError(f"「{text}」はテーマにありません（空欄にできるのはテーマの中の言葉です）")
        if any(x["label"] == label for x in blanks):
            raise ValueError(f"空欄の名前「{label}」が重なっています")
        blanks.append({"text": text, "label": label})
    fields = _from_report_fields(r, blanks)
    t = _clean_template({**fields, "name": str(body.get("name") or r["title"] or r["theme"])[:40]})
    t["name"] = _unique_name(t["name"])
    out = _insert_template(t)
    research.log(rid, "ひな形", f"ひな形「{out['name']}」にしました"
                 + (f"（空欄: {'・'.join('［' + b['label'] + '］' for b in blanks)}）" if blanks else ""))
    return out


def rename_template(tid: str, name: str) -> dict:
    _need_template(tid)
    name = re.sub(r"\s+", " ", name or "").strip()[:40]
    if not name:
        raise ValueError("名前を入れてください")
    db.write("UPDATE research_templates SET name=?, updated_at=? WHERE id=?", (_unique_name(name, tid), db.now(), tid))
    return get_template(tid)


def delete_template(tid: str) -> None:
    _need_template(tid)
    db.write("DELETE FROM research_templates WHERE id=?", (tid,))


def export_template(tid: str) -> tuple[str, bytes]:
    """(ファイル名, JSON)。範囲のフォルダ名と計画（観点）だけ。文書の中身・事実・個別の文書は入れない。"""
    t = _need_template(tid)
    data = {"kind": EXPORT_KIND, "version": 1, "name": t["name"], "form": t["form"], "theme": t["theme"],
            "purpose": t["purpose"], "plan": t["plan"], "scope": t["scope"], "depth": t["depth"], "mode": t["mode"],
            "web": t["web"], "blanks": t["blanks"], "exported": date.today().isoformat()}
    name = re.sub(r'[\\/:*?"<>|\s]+', "_", t["name"]).strip("_")[:40] or "ひな形"
    return f"ひな形_{name}.json", json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")


def import_template(data) -> dict:
    """書き出したひな形を読み込む（同じ名前があれば「（2）」を付ける）。"""
    if not isinstance(data, dict) or data.get("kind") != EXPORT_KIND:
        raise ValueError("Doc Vault の調査のひな形のファイルではありません")
    t = _clean_template(data)
    t["name"] = _unique_name(t["name"])
    return _insert_template(t)


def use_template(tid: str, body: dict) -> dict:
    """ひな形で調査を始める: 空欄に言葉を入れ、計画の確認（計画待ち）の調査を作る（LLM は使わない）。"""
    t = _need_template(tid)
    raw = body.get("values") if isinstance(body.get("values"), dict) else {}
    values = {}
    for b in t["blanks"]:
        v = re.sub(r"\s+", " ", str(raw.get(b["label"]) or "")).strip()[:40]
        if not v:
            raise ValueError(f"「{b['label']}」を入れてください")
        values[b["label"]] = v

    def fill(s: str) -> str:
        return PH.sub(lambda m: values.get(m.group(1), m.group(1)), s or "")

    plan = _strings(t["plan"], fill)
    warnings: list[str] = []
    scope = body.get("scope") if isinstance(body.get("scope"), dict) else dict(t["scope"])
    scope = folders.clean_scope(scope)
    if not isinstance(body.get("scope"), dict) and scope["folders"]:
        have = {f["path"] for f in folders.tree()}
        missing = [f for f in scope["folders"] if f not in have]
        if missing:
            scope["folders"] = [f for f in scope["folders"] if f in have]
            warnings.append(f"ひな形の範囲のフォルダ「{'」「'.join(missing[:3])}」が無いため、範囲から外しました"
                            + ("（範囲はすべての文書です）" if not scope["folders"] else ""))
    r = research.create_planned({"theme": fill(t["theme"]), "purpose": fill(t["purpose"]), "scope": scope,
                                 "form": t["form"], "depth": body.get("depth") or t["depth"],
                                 "mode": body.get("mode") or t["mode"], "reread": bool(body.get("reread")),
                                 "time_limit": body.get("time_limit")},
                                plan, warnings, {"kind": "template", "template_id": t["id"], "title": t["name"]})
    db.write("UPDATE research_templates SET used_at=? WHERE id=?", (db.now(), tid))
    return r


# ---------------------------------------------------------------- 自動の更新

EVERY = {"daily": "毎日", "weekly": "毎週", "monthly": "毎月"}
WEEKDAYS = "月火水木金土日"
STARTED_AT = time.time()          # このプロセスが起動した時刻（これより前の予定は「止まっていて間に合わなかった」）
LATE_NOTE = "前回の予定に間に合わず、起動時に更新"
BUSY_WAIT_MAX = 3600              # 相談の回答中・取り込み中に待つ長さの上限（秒。過ぎたら更新を始める）
HISTORY = 12                      # 残す記録の数
STATUS_LABEL = {"running": "更新中", "updated": "更新あり", "nochange": "変化なし", "deferred": "翌日に回した",
                "stopped": "中止", "error": "できなかった"}
_tick_lock = threading.Lock()
_stop = threading.Event()
_thread: threading.Thread | None = None


def _hm(text: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise ValueError("時刻は 8:00 のように入れてください")
    return int(m.group(1)), int(m.group(2))


def next_run(s: dict, after: float) -> float:
    """after より後の、最初の予定の時刻（その PC の時刻。毎月の日は月末を超えれば月末）。"""
    h, mi = _hm(s.get("time") or "08:00")
    base = datetime.fromtimestamp(after)
    every = s.get("every") or "weekly"
    if every == "daily":
        cand = datetime.combine(base.date(), datetime.min.time()).replace(hour=h, minute=mi)
        if cand.timestamp() <= after:
            cand = datetime.combine(base.date() + timedelta(days=1), datetime.min.time()).replace(hour=h, minute=mi)
        return cand.timestamp()
    if every == "weekly":
        wd = int(s.get("weekday") or 0) % 7
        d = base.date() + timedelta(days=(wd - base.weekday()) % 7)
        cand = datetime.combine(d, datetime.min.time()).replace(hour=h, minute=mi)
        if cand.timestamp() <= after:
            cand = datetime.combine(d + timedelta(days=7), datetime.min.time()).replace(hour=h, minute=mi)
        return cand.timestamp()
    day = max(1, min(31, int(s.get("day") or 1)))
    y, mo = base.year, base.month
    for _ in range(14):
        cand = datetime(y, mo, min(day, calendar.monthrange(y, mo)[1]), h, mi)
        if cand.timestamp() > after:
            return cand.timestamp()
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    raise ValueError("次の予定を決められません")


def label_of(s: dict) -> str:
    h, mi = _hm(s.get("time") or "08:00")
    t = f"{h}:{mi:02d}"
    every = s.get("every") or "weekly"
    if every == "daily":
        return f"毎日 {t}"
    if every == "weekly":
        return f"毎週 {WEEKDAYS[int(s.get('weekday') or 0) % 7]}曜 {t}"
    return f"毎月 {int(s.get('day') or 1)} 日 {t}"


def when_label(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d.month}/{d.day}（{WEEKDAYS[d.weekday()]}）{d.hour}:{d.minute:02d}"


def _sched_row(row) -> dict:
    d = dict(row)
    for key, empty in (("export", {}), ("last", {}), ("history", [])):
        try:
            d[key] = json.loads(d.get(key) or json.dumps(empty))
        except ValueError:
            d[key] = type(empty)()
    d["web"] = bool(d.get("web"))
    d["label"] = label_of(d)
    d["next_label"] = when_label(d["next_at"])
    last = d["last"]
    if last:
        last["label"] = STATUS_LABEL.get(last.get("status"), last.get("status") or "")
    return d


def get_schedule(rid: str) -> dict | None:
    row = db.one("SELECT * FROM research_schedules WHERE research_id=?", (rid,))
    return _sched_row(row) if row else None


def schedules_brief() -> dict[str, dict]:
    """一覧の印: {調査 id: {label, next_at, next_label, web, last: {status, at, late, version, label}}}。"""
    out = {}
    for row in db.query("SELECT * FROM research_schedules"):
        s = _sched_row(row)
        last = s["last"]
        out[s["research_id"]] = {"label": s["label"], "next_at": s["next_at"], "next_label": s["next_label"],
                                 "web": s["web"], "export": bool((s["export"] or {}).get("dir")),
                                 "last": {k: last.get(k) for k in ("status", "label", "at", "late", "version", "facts",
                                                                   "note")} if last else {}}
    return out


def _inside_vault(path: Path) -> bool:
    try:
        path.resolve().relative_to(Path(db.DATA_DIR).resolve())
        return True
    except ValueError:
        return False


class NeedConfirm(ValueError):
    """社外秘の報告書を Doc Vault の外のフォルダに置く: 画面で確かめてもらう。"""


def _clean_export(value, r: dict, old: dict | None = None) -> dict:
    value = value if isinstance(value, dict) else {}
    folder = str(value.get("dir") or "").strip().strip('"')[:400]
    if not folder:
        return {}
    p = Path(os.path.expanduser(folder))
    if not p.is_absolute():
        raise ValueError("置き場のフォルダは C:\\Users\\… のように、ドライブ（/）から書いてください")
    if not p.is_dir():
        raise ValueError(f"置き場のフォルダが見つかりません: {folder}")
    if not os.access(p, os.W_OK):
        raise ValueError(f"置き場のフォルダに書き込めません: {folder}")
    out = {"dir": str(p), "confirmed": False}
    if r["sensitivity"] != "public" and not _inside_vault(p):
        same = (old or {}).get("dir") == str(p) and (old or {}).get("confirmed")
        if not (value.get("confirm") is True or same):
            raise NeedConfirm("この報告書は社外秘の資料を含みます。Doc Vault の外のフォルダに、社外秘の印の付いた Word"
                              + ("・Excel" if r["form"] == "compare" else "") + " を置きます。社外秘の扱いに合うフォルダですか？")
        out["confirmed"] = True
    return out


def set_schedule(rid: str, body: dict, now: float | None = None) -> dict:
    """自動の更新を付ける・変える。body: {every, weekday(0=月), day(1〜31), time("8:00"), web, export: {dir, confirm}}。"""
    r = research.get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    if not r["report"]:
        raise ValueError("報告書ができてから自動で更新できます")
    now = time.time() if now is None else now
    old = get_schedule(rid)
    every = body.get("every") if body.get("every") in EVERY else "weekly"
    try:
        weekday = int(body.get("weekday") if body.get("weekday") is not None else 0) % 7
        day = max(1, min(31, int(body.get("day") or 1)))
    except (TypeError, ValueError) as e:
        raise ValueError("曜日・日の指定が正しくありません") from e
    h, mi = _hm(str(body.get("time") or "8:00"))
    s = {"every": every, "weekday": weekday, "day": day, "time": f"{h:02d}:{mi:02d}"}
    web = body.get("web") is True
    t_limit = research.rtime.clean_limit(body.get("time_limit"))     # 時間の上限（v0.27.0。分。0 は上限なし）
    export = _clean_export(body.get("export"), r, (old or {}).get("export"))
    nxt = next_run(s, now)
    t = db.now()
    db.write("INSERT INTO research_schedules(research_id,every,weekday,day,time,web,export,next_at,last,history,"
             "waiting_since,created_at,updated_at,time_limit) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
             "ON CONFLICT(research_id) DO UPDATE SET "
             "every=excluded.every, weekday=excluded.weekday, day=excluded.day, time=excluded.time, web=excluded.web, "
             "export=excluded.export, next_at=excluded.next_at, waiting_since=0, updated_at=excluded.updated_at, "
             "time_limit=excluded.time_limit",
             (rid, every, weekday, day, s["time"], int(web), json.dumps(export, ensure_ascii=False), nxt, "{}", "[]",
              0, t, t, t_limit))
    research.log(rid, "自動の更新", f"{label_of(s)} に自動で更新します（次は {when_label(nxt)}）"
                 + ("・Web も検索し直す" if web else "") + (f"・置き場 {export['dir']}" if export else "")
                 + (f"・時間の上限 {research.rtime.limit_label(t_limit)}" if t_limit else ""))
    return get_schedule(rid)


def delete_schedule(rid: str) -> None:
    if db.one("SELECT 1 FROM research_schedules WHERE research_id=?", (rid,)):
        db.write("DELETE FROM research_schedules WHERE research_id=?", (rid,))
        if research.get(rid):
            research.log(rid, "自動の更新", "自動の更新をやめました")


def _day(now: float) -> str:
    return datetime.fromtimestamp(now).strftime("%Y-%m-%d")


def usage_today(now: float | None = None) -> int:
    row = db.one("SELECT calls FROM research_auto_usage WHERE day=?", (_day(time.time() if now is None else now),))
    return int(row["calls"]) if row else 0


def _add_usage(n: int, now: float) -> None:
    if n > 0:
        db.write("INSERT INTO research_auto_usage(day,calls) VALUES(?,?) ON CONFLICT(day) DO UPDATE SET "
                 "calls=calls+excluded.calls", (_day(now), int(n)))


def _record(rid: str, result: dict, next_at: float | None = None, *, history: bool = True) -> None:
    """前回の結果を書き、記録（新しい順に HISTORY 件）に足す。"""
    with db._write_lock:
        row = db.one("SELECT history FROM research_schedules WHERE research_id=?", (rid,))
        if not row:
            return
        try:
            hist = json.loads(row["history"] or "[]")
        except ValueError:
            hist = []
        if history:
            hist = ([result] + [h for h in hist if not (h.get("status") == "running" and h.get("slot") == result.get("slot"))])[:HISTORY]
        sql, params = "UPDATE research_schedules SET last=?, history=?, waiting_since=0", \
            [json.dumps(result, ensure_ascii=False), json.dumps(hist, ensure_ascii=False)]
        if next_at is not None:
            sql += ", next_at=?"
            params.append(next_at)
        db.write(sql + " WHERE research_id=?", (*params, rid))


def _next_day(s: dict, now: float) -> float:
    """翌日の予定の時刻（その日の上限に達したとき）。"""
    h, mi = _hm(s.get("time") or "08:00")
    d = datetime.fromtimestamp(now).date() + timedelta(days=1)
    return datetime.combine(d, datetime.min.time()).replace(hour=h, minute=mi).timestamp()


def _run_due(s: dict, r: dict, now: float) -> dict:
    """時刻の来た報告書 1 件: 新しい文書が無ければ「変化なし」（LLM 0 回）。あれば上限の中で更新を始める。"""
    rid = r["id"]
    late = s["next_at"] < STARTED_AT
    base = {"at": now, "slot": s["next_at"], "late": late}
    nxt = next_run(s, now)
    tail = f"（{LATE_NOTE}）" if late else ""
    try:
        r = research.ensure_version(research.ensure_body(r))
        if not r["report"] or int(r.get("version") or 0) < 1:
            raise ValueError("報告書がありません")
        info = research.news(r)
        if not info["new"]:
            note = "前の版の後に、範囲の文書は増えていません" + (
                f"・取り込み中の文書 {len(info['waiting'])} 件は次の回に" if info["waiting"] else "") + (
                f"・範囲から無くなった文書 {len(info['gone'])} 件（報告書の画面で選べます）" if info["gone"] else "")
            res = dict(base, status="nochange", version=int(r["version"]), calls=0, note=note)
            research.log(rid, "自動の更新", f"変化なし: {note}（LLM は使いません）{tail}")
            _record(rid, res, nxt)
            return res
        cfg = load_config()
        limit = int(cfg["research"].get("auto_daily_limit", 60))
        left = limit - usage_today(now)
        cap = research.budget_for(cfg, r["depth"]) // 2
        try:
            research.start_update(rid, {"web": s["web"], "time_limit": s.get("time_limit") or 0},
                                  auto={"cap": cap, "left": left, "late": late,
                                                                 "slot": s["next_at"], "now": now})
        except research.Deferred as e:
            nxt = _next_day(s, now)
            res = dict(base, status="deferred", version=int(r["version"]), calls=0, note=str(e))
            research.log(rid, "自動の更新", f"翌日に回しました: {e}{tail}")
            _record(rid, res, nxt)
            return res
        res = dict(base, status="running", version=int(r["version"]), calls=0, note="")
        _record(rid, res, nxt, history=False)
        return res
    except (ValueError, LookupError) as e:
        res = dict(base, status="error", version=int(r.get("version") or 0), calls=0, note=str(e))
        research.log(rid, "自動の更新", f"更新できませんでした: {e}{tail}")
        _record(rid, res, nxt)
        return res


def _busy() -> bool:
    from .indexer import INDEXER
    st = INDEXER.status()
    return st.get("chat_active", 0) > 0 or st.get("busy", 0) > 0


def tick(now: float | None = None) -> list[dict]:
    """予定を見る（1 分ごと・起動時）。時刻の来た報告書を、古い予定から 1 件ずつ更新の順番に入れる。
    「変化なし」・できなかった報告書は続けて次を見る。ほかの調査・相談の回答・取り込みの間は待つ。"""
    now = time.time() if now is None else now
    out: list[dict] = []
    if not _tick_lock.acquire(blocking=False):
        return out
    try:
        rows = db.query("SELECT * FROM research_schedules WHERE next_at <= ? ORDER BY next_at", (now,))
        if not rows or research.RUNNER.busy():
            return out
        busy = _busy()
        for row in rows:
            s = _sched_row(row)
            r = research.get(s["research_id"])
            if not r:
                db.write("DELETE FROM research_schedules WHERE research_id=?", (s["research_id"],))
                continue
            if r["status"] in research.ACTIVE:
                continue                          # 計画・調査・調べ直しの途中: 終わってから
            if busy:
                since = float(s.get("waiting_since") or 0)
                if not since:
                    db.write("UPDATE research_schedules SET waiting_since=? WHERE research_id=?", (now, r["id"]))
                    research.log(r["id"], "自動の更新", "相談の回答・文書の取り込みが終わるのを待っています")
                    return out
                if now - since < BUSY_WAIT_MAX:
                    return out
            res = _run_due(s, r, now)
            out.append(dict(res, research_id=r["id"]))
            if res["status"] == "running":
                break                             # 1 件ずつ
    finally:
        _tick_lock.release()
    return out


def finished(rid: str, job: dict, status: str, version: int, counts: dict | None, calls: int, note: str = "",
             now: float | None = None) -> None:
    """自動の更新が終わった（research.run_update・_abort_update から）: 使った回数を数え、結果を記録し、
    版ができたら置き場にファイルを置く。"""
    auto = job.get("auto") or {}
    now = time.time() if now is None else now
    try:
        _add_usage(int(calls or 0), float(auto.get("now") or now))      # 始めた日の使用量に数える
        s = get_schedule(rid)
        if not s:
            return
        counts = counts or {}
        res = {"at": now, "slot": auto.get("slot"), "late": bool(auto.get("late")), "status": status,
               "version": int(version or 0), "calls": int(calls or 0), "facts": int(counts.get("facts") or 0),
               "docs": int(counts.get("docs") or len(job.get("new") or [])), "note": note}
        if status == "updated" and (s["export"] or {}).get("dir"):
            try:
                res["files"] = export_files(rid, s["export"], now)
                research.log(rid, "自動の更新", f"置き場に置きました: {'、'.join(res['files'])}")
            except (OSError, ValueError, LookupError) as e:
                res["export_error"] = str(e)[:200]
                research.log(rid, "自動の更新", f"置き場に置けませんでした: {e}")
        _record(rid, res)
    except Exception:  # noqa: BLE001 - 記録の失敗で更新の結果を壊さない
        traceback.print_exc()


def export_files(rid: str, export: dict, now: float | None = None) -> list[str]:
    """置き場に Word（比較表は Excel も）を置く。ファイル名に版と日付。同じ名前があれば (2) を付けて上書きしない。"""
    d = Path(export.get("dir") or "")
    if not d.is_dir():
        raise ValueError(f"置き場のフォルダが見つかりません: {d}")
    r = research.get(rid)
    if r["sensitivity"] != "public" and not _inside_vault(d) and not export.get("confirmed"):
        raise ValueError("社外秘の報告書を Doc Vault の外に置く確認がありません（自動の更新の設定で確かめてください）")
    stamp = datetime.fromtimestamp(time.time() if now is None else now).strftime("%Y-%m-%d")
    files = [research.export_docx(rid)]
    if r["form"] == "compare":
        files.append(research.export_xlsx(rid))
    out = []
    for name, data in files:
        stem, ext = os.path.splitext(name)
        p = d / f"{stem}_{stamp}{ext}"
        i = 2
        while p.exists():
            p = d / f"{stem}_{stamp}({i}){ext}"
            i += 1
        p.write_bytes(data)
        out.append(p.name)
    return out


def auto_brief(now: float | None = None) -> dict:
    """画面の上の段向け: この 1 日の自動の更新 {調査 id: {status, at, version, facts}}（変化があれば知らせる。
    running は結果を書く前で、画面はその調査の「報告書ができました」を出さずに待つ）。"""
    now = time.time() if now is None else now
    out = {}
    for row in db.query("SELECT research_id,last FROM research_schedules"):
        try:
            last = json.loads(row["last"] or "{}")
        except ValueError:
            continue
        if last.get("at") and last["at"] > now - 86400:
            out[row["research_id"]] = {"status": last.get("status"), "at": last["at"],
                                       "version": last.get("version"), "facts": last.get("facts", 0)}
    return out


def start_scheduler(interval: float = 60.0) -> None:
    """1 分ごとに予定を見るワーカー（起動時にすぐ 1 回）。"""
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()

    def loop() -> None:
        while not _stop.is_set():
            try:
                tick()
            except Exception:  # noqa: BLE001 - ワーカーは止めない
                traceback.print_exc()
            _stop.wait(interval)

    _thread = threading.Thread(target=loop, name="docvault-research-schedule", daemon=True)
    _thread.start()


def stop_scheduler() -> None:
    _stop.set()


def web_ready() -> bool:
    return websearch.enabled(load_config())

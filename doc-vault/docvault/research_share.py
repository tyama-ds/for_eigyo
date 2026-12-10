"""報告書を根拠ごと渡す（v0.21.0）。LLM は使わない（保存した報告書・事実・出典から組む）。

- 共有用の HTML（根拠つき）: 1 つのファイルで、ブラウザで開くだけで読める（ネットにつながなくてよく、外のファイルも
  読まない）。報告書の本文・目次・節ごとの確かさに加えて、文（表のマス）を押すと根拠の欄（文 → 使った事実 → 引用 →
  文書の名前と場所）が開く。引用は前後 200 文字まで入れ、文書そのものは入れない。人の確かめ（人が確かめた・誤り）・版・
  書き出した日・外部の事実の URL と取得日も残す。読むだけで、印を付けたり書き直したりはできない。
  社外秘の報告書は先頭と各節の上・ファイル名に【社外秘】。quotes=False（「引用を入れない」）では、社内の資料の引用と
  その前後の本文を入れず、文書の名前と場所だけにする（外部のページの引用は残す）。
- PowerPoint: 1 枚目に題名と要旨、節ごとに 1 枚（見出し・文を 5 つまで・出典の番号。6 文を超える節は 5 文ずつ
  「続き」に分ける）、比較表と年表は表のスライド、最後に出典の一覧。文は報告書の文をそのまま使い（縮めない）、
  各文の出典（文書の名前と場所）と人の確かめはノートに入れる。社外秘の報告書はスライドの右上とファイル名に【社外秘】。
- 書き出したことは、誰が・いつ・どの形式で（版・社外秘・引用を入れたか）を調査の記録に残す（record）。
"""
from __future__ import annotations

import html
import json
import re
import time

from . import __version__
from . import research as R
from . import research_forms as forms
from . import research_ledger as ledger
from . import research_trace as trace

CONTEXT = 200                       # 引用の前後に入れる本文の字数
SECRET = "【社外秘】"
SECRET_NOTE = "【社外秘】この報告書は社外秘の資料を含みます。社外へ出さないでください。"
FORMATS = {"html": "共有用の HTML（根拠つき）", "pptx": "PowerPoint", "docx": "Word", "xlsx": "Excel",
           "md": "Markdown"}
_JUNK = re.compile(r"\[\[k:[^\]]+\]\]|\s?" + trace._FTOKEN)
_REFS = re.compile(r"\[([SW]\d+)\]")
_SPAN = re.compile(re.escape(trace.START) + r"(\d+)" + re.escape(trace.MID) + "(.*?)" + re.escape(trace.END))
_URL = re.compile(r"https?://", re.I)
HOWS = {"llm": "執筆のとき LLM が文に付けた事実の番号から出しています。",
        "ref": "文の出典の番号と、言葉の重なりから推定した事実です（LLM が事実の番号を付けなかった文）。",
        "none": "この文には根拠の事実がありません（出典の番号が無い文）。",
        "cell": "マスの出典と、対象・項目が合う事実です。"}


def _clean(s: str) -> str:
    return _JUNK.sub("", s or "").strip()


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _load(rid: str, version: int | None) -> tuple[dict, list[dict]]:
    r = R._ready(rid, version)
    return r, R.facts_of(rid, verified=None, excluded=None)


def _versions(r: dict) -> tuple[int, int]:
    total = max(1, int(r.get("version") or 0))
    return int(r.get("view_version") or total), total


# ---------------------------------------------------------------- データ（HTML・確かめ・テストで共通）

def _fact_view(f: dict, src: dict, ch: dict | None, ext: dict, lg: dict, quotes: bool) -> dict:
    place = trace._place(f, src, ch, ext)
    vault = place["kind"] != "web"
    keep = quotes or not vault
    sens = "public" if not vault else ((ch or {}).get("sensitivity") or src.get("sensitivity") or "internal")
    labels = []
    w = lg.get("wrong") or {}
    if f.get("wrong"):
        if w:
            labels.append(("wrong", f"誤り: ほかの調査「{w.get('title', '')}」で {w.get('by') or '人'} が "
                                    f"{trace.fmt_day(w.get('at'))} に誤りと印を付けました（同じ事実を使うすべての調査に伝わります）"))
        else:
            labels.append(("wrong", f"誤り: {f.get('wrong_by') or '人'} が {trace.fmt_day(f.get('wrong_at'))} に"
                                    "誤りと印を付けました（この文は書き直しが必要です）"))
    elif w.get("skipped"):
        labels.append(("skip", f"この調査では誤りではない（{w.get('skip_by') or '人'}・{trace.fmt_day(w.get('skip_at'))}）。"
                               f"ほかの調査「{w.get('title', '')}」では {w.get('by') or '人'} が誤りと印を付けています"))
    if f.get("checked_at"):
        labels.append(("checked", f"人が確かめた: 引用を本文で機械的に確かめられなかったため、{f.get('checked_by') or '人'} が "
                                  f"{trace.fmt_day(f.get('checked_at'))} に資料と見比べて確かめて使いました"))
    near = (f.get("data") or {}).get("near") or {}
    if near and (near.get("used") or f.get("checked_at")):
        t = f"近い引用（近さ {float(near.get('score') or 0):.2f}）: LLM の引用が本文と少し違ったため、本文の言葉に差し替えて使いました"
        if keep and near.get("llm"):
            t += f"。LLM の言葉:「{str(near['llm'])[:200]}」"
        labels.append(("near", t))
    chg = lg.get("changed")
    if chg:
        labels.append(("changed", f"元の文書が変わった: 同じ名前の新しい文書「{chg.get('title', '')}」の本文に、この引用が"
                                  f"見つかりません（{trace.fmt_day(chg.get('at'))}）"))
    around = None
    q = f.get("quote") or ""
    if keep and q:
        body = (ch or {}).get("text") or ""
        i = body.find(q) if body else -1
        if i >= 0:
            a, b = max(0, i - CONTEXT), min(len(body), i + len(q) + CONTEXT)
            around = {"before": body[a:i], "hit": q, "after": body[i + len(q):b], "head": a > 0, "tail": b < len(body)}
        else:
            around = {"before": "", "hit": q, "after": "", "head": False, "tail": False}
    loc = place["locator"] if place["locator"] != place["doc_title"] else ""
    return {"id": f["id"], "claim": f["claim"], "ref": src.get("ref") or "", "web": not vault, "sens": sens,
            "labels": [{"k": k, "t": t} for k, t in labels], "around": around, "quoteless": not keep,
            "wrong": bool(f.get("wrong")), "checked": bool(f.get("checked_at")),
            "place": {"title": place["doc_title"], "folder": place["folder"], "locator": loc, "page": place["page"],
                      "url": place["url"] if _URL.match(place.get("url") or "") else "", "site": place["site"],
                      "site_type": place["site_type_label"], "fetched": place["fetched"], "file": place["file"],
                      "deleted": place["deleted"]}}


def _source_view(s: dict, quotes: bool) -> dict:
    web = s.get("kind") == "web"
    keep = quotes or web
    return {"ref": s["ref"], "title": s.get("doc_title") or "", "web": web, "used": bool(s.get("used")),
            "folder": s.get("folder") or "", "page": s.get("page"),
            "locator": s.get("locator") if s.get("locator") and s.get("locator") != s.get("doc_title") else "",
            "url": s.get("url") if _URL.match(s.get("url") or "") else "", "site": s.get("site") or "",
            "site_type": s.get("site_type_label") or "", "fetched": s.get("fetched") or "", "file": bool(s.get("file")),
            "sens": "public" if web else (s.get("sensitivity") or "internal"),
            "quotes": list(s.get("quotes") or []) if keep else []}


def share_data(rid: str, version: int | None = None, quotes: bool = True) -> dict:
    """共有用の HTML に入れるもの: 節（本文・確かさ）・文とマスの事実・事実（引用と前後・文書の場所・人の確かめ）・出典。"""
    from . import websearch
    from .retrieval import load_chunks
    r, facts = _load(rid, version)
    by_id = {f["id"]: f for f in facts}
    secs = (r.get("body") or {}).get("sections") or []
    ann = trace.annotate(r, facts) if secs else {}
    usable = [f for f in facts if f["verified"] and not f.get("excluded")]
    key_of_ref = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in r.get("sources") or []}
    sents: dict[str, dict] = {}
    cells: dict[str, dict] = {}
    sections = []
    for x in secs:
        a = ann.get(x["key"]) or {}
        item = {"key": x["key"], "heading": x["heading"], "kind": x["kind"], "text": x.get("text") or "",
                "edited": bool(x.get("edited")), "rewritten": bool(x.get("rewritten")),
                "instruction": x.get("instruction") or "", "trust": a.get("trust") or {}}
        if x["kind"] in trace.TEXT_KINDS and a.get("sents"):
            texts, marked = trace.split(x.get("text") or "")
            item["marked"] = marked
            for n, s in enumerate(texts):
                info = a["sents"][n] if n < len(a["sents"]) else {"facts": [], "how": "none"}
                fs = trace.unique_facts(info["facts"], by_id)
                sents[f"{x['key']}:{n}"] = {"sec": x["key"], "n": n, "text": _clean(s), "how": info["how"],
                                             "facts": [f["id"] for f in fs], "wrong": any(f.get("wrong") for f in fs),
                                             "checked": any(f.get("checked_at") for f in fs)}
        elif x["kind"] in ("table", "timeline") and a:
            head, rows = trace._table_cells(x.get("text") or "")
            item["head"], item["rows"] = head, rows
            cols = range(1, len(head)) if x["kind"] == "table" else [1]
            for ri, row in enumerate(rows):
                for j in cols:
                    text = row[j] if j < len(row) else ""
                    if not text.strip() or text.strip() == forms.EMPTY_CELL:
                        continue
                    ids = trace._cell_ids(r, x, head, row, j, usable, key_of_ref)
                    fs = trace.unique_facts(ids, by_id)
                    label = f"{row[0]} × {head[j]}" if x["kind"] == "table" and j < len(head) else row[0]
                    cells[f"{x['key']}:{ri}:{j}"] = {"sec": x["key"], "label": label, "text": _clean(text), "how": "cell",
                                                      "facts": [f["id"] for f in fs],
                                                      "wrong": any(f.get("wrong") for f in fs),
                                                      "checked": any(f.get("checked_at") for f in fs)}
        sections.append(item)
    need = list(dict.fromkeys(i for d in (*sents.values(), *cells.values()) for i in d["facts"]))
    fs = [by_id[i] for i in need]
    src = {(s.get("key") or s.get("chunk_id")): s for s in r.get("sources") or []}
    chs = load_chunks(list({f["chunk_id"] for f in fs}))
    ext = websearch.external_docs({f["doc_id"] for f in fs if f.get("origin") == "web"})
    lx = ledger.for_research(rid, facts) if fs else {}
    views = {f["id"]: _fact_view(f, src.get(R.fact_key(f)) or {}, chs.get(f["chunk_id"]), ext, lx.get(f["id"]) or {},
                                 quotes) for f in fs}
    n, total = _versions(r)
    return {"id": r["id"], "title": r["title"] or r["theme"][:40], "theme": r["theme"], "form": r.get("form") or "overview",
            "internal": r["sensitivity"] != "public", "quotes": bool(quotes), "version": n, "versions": total,
            "header": R.header_lines(r), "exported_at": _now(), "app": __version__, "legacy": not secs,
            "report": r["report"] if not secs else "", "sections": sections, "sents": sents, "cells": cells,
            "facts": views, "sources": [_source_view(s, quotes) for s in sorted(r.get("sources") or [],
                                                                                 key=lambda s: R._ref_sort(s["ref"]))]}


def check(rid: str, version: int | None = None) -> dict:
    """書き出す前の確かめ: 社外秘の報告書か・入る社外秘の文書の引用の数（同じ文書の同じ引用は 1 つ）・文とマスの数。"""
    d = share_data(rid, version, quotes=True)
    secret, all_q = set(), set()
    for f in d["facts"].values():
        if f.get("around"):
            k = (f["place"]["title"], f["around"]["hit"])
            all_q.add(k)
            if f["sens"] != "public":
                secret.add(k)
    for s in d["sources"]:
        for q in s["quotes"]:
            all_q.add((s["title"], q))
            if s["sens"] != "public":
                secret.add((s["title"], q))
    return {"internal": d["internal"], "secret_quotes": len(secret), "quotes": len(all_q), "sentences": len(d["sents"]),
            "cells": len(d["cells"]), "facts": len(d["facts"]), "version": d["version"], "versions": d["versions"]}


def record(rid: str, fmt: str, by: str = "", version: int | None = None, quotes: bool = True) -> None:
    """書き出したことを調査の記録に残す（誰が・いつ・どの形式で・版・社外秘・引用を入れたか）。"""
    r = R.get(rid)
    if not r:
        return
    parts = []
    if version:
        parts.append(f"第 {int(version)} 版")
    if r["sensitivity"] != "public":
        parts.append("社外秘")
    if fmt == "html":
        parts.append("社内の引用を入れた" if quotes else "社内の引用を入れない（文書の名前と場所だけ）")
    R.log(rid, "書き出し", f"{trace.who(by)} が {FORMATS.get(fmt, fmt)} で書き出しました"
                          + (f"（{'・'.join(parts)}）" if parts else ""))


# ---------------------------------------------------------------- HTML

def _e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def _inline(esc_text: str) -> str:
    """エスケープ済みの文: 出典の番号を出典の一覧へのリンクに、**太字**、〔…〕の印に色。"""
    s = _REFS.sub(lambda m: f'<a class="ref" href="#src-{m.group(1)}">{m.group(1)}</a>', esc_text)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    s = s.replace(_e(R.NO_SOURCE), f'<span class="tag nosrc">{_e(R.NO_SOURCE)}</span>')
    s = s.replace(_e(forms.CONFLICT), f'<span class="tag conflict">{_e(forms.CONFLICT)}</span>')
    s = s.replace(_e(forms.INFERRED), f'<span class="tag est">{_e(forms.INFERRED)}</span>')
    return s


def _sent_html(line: str, sents: dict | None, key: str) -> str:
    out, at = [], 0
    for m in _SPAN.finditer(line):
        out.append(_inline(_e(_clean_keep(line[at:m.start()]))))
        sid = f"{key}:{m.group(1)}"
        info = (sents or {}).get(sid) or {}
        cls = "s" + (" wrong" if info.get("wrong") else "") + (" checked" if info.get("checked") else "") \
            + ("" if info.get("facts") else " nofact")
        out.append(f'<span class="{cls}" data-s="{_e(sid)}" tabindex="0" role="button">'
                   f'{_inline(_e(_clean_keep(m.group(2))))}</span>')
        at = m.end()
    out.append(_inline(_e(_clean_keep(line[at:]))))
    return "".join(out)


def _clean_keep(s: str) -> str:
    return _JUNK.sub("", s or "")


def _table_html(head: list[str], rows: list[list[str]], key: str = "", cells: dict | None = None,
                cols=()) -> str:
    th = "".join(f"<th scope=\"col\">{_inline(_e(_clean(h)))}</th>" for h in head)
    body = []
    for ri, row in enumerate(rows):
        tds = []
        for j in range(len(head)):
            text = row[j] if j < len(row) else ""
            inner = _inline(_e(_clean(text))).replace(" ／ ", "<br>")
            if j == 0:
                tds.append(f'<th scope="row">{inner}</th>')
                continue
            info = (cells or {}).get(f"{key}:{ri}:{j}")
            if info is not None and j in cols:
                cls = "c" + (" wrong" if info.get("wrong") else "") + (" checked" if info.get("checked") else "") \
                    + ("" if info.get("facts") else " nofact")
                tds.append(f'<td class="{cls}" data-c="{_e(key)}:{ri}:{j}" tabindex="0" role="button">{inner}</td>')
            else:
                cls = ' class="empty"' if text.strip() == forms.EMPTY_CELL else ""
                tds.append(f"<td{cls}>{inner}</td>")
        body.append("<tr>" + "".join(tds) + "</tr>")
    return f'<div class="tbl"><table><thead><tr>{th}</tr></thead><tbody>{"".join(body)}</tbody></table></div>'


def _lines_html(text: str, key: str = "", sents: dict | None = None) -> str:
    """節の本文（Markdown の簡単な書き方: 見出し・箇条書き・番号・引用・表）を HTML に。文は押せる印つきで。"""
    out, lst, tbl = [], "", []

    def close_list():
        nonlocal lst
        if lst:
            out.append(f"</{lst}>")
            lst = ""

    def close_table():
        if tbl:
            from .research_forms import parse_table
            rows = parse_table("\n".join(tbl))
            if rows:
                out.append(_table_html(rows[0], rows[1:]))
            tbl.clear()
    for raw in (text or "").split("\n"):
        s = raw.strip()
        if s.startswith("|"):
            close_list()
            tbl.append(s)
            continue
        close_table()
        if not s:
            close_list()
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", s)
        if m:
            close_list()
            out.append(f"<h4>{_inline(_e(_clean(m.group(2))))}</h4>")
            continue
        if s.startswith(">"):
            close_list()
            out.append(f"<blockquote>{_sent_html(s.lstrip('> '), sents, key)}</blockquote>")
            continue
        m = re.match(r"^(?:[-*・●])\s+(.*)$", s) or re.match(r"^\d+[.)．]\s+(.*)$", s)
        if m:
            kind = "ol" if re.match(r"^\d", s) else "ul"
            if lst != kind:
                close_list()
                out.append(f"<{kind}>")
                lst = kind
            out.append(f"<li>{_sent_html(m.group(1), sents, key)}</li>")
            continue
        close_list()
        out.append(f"<p>{_sent_html(s, sents, key)}</p>")
    close_list()
    close_table()
    return "".join(out)


def _trust_html(t: dict) -> str:
    if not t:
        return ""
    lvl = "bad" if t.get("wrong") else "none" if not t.get("sources") else "mid" if t.get("conflicts") or t.get("estimates") \
        else "ok"
    parts = [f"出典 {t.get('sources', 0)}" + (f"（社内 {t.get('internal', 0)}・外部 {t['external']}）" if t.get("external") else "")]
    for k, label in (("conflicts", "食い違い"), ("estimates", "推定"), ("checked", "人が確かめた"), ("wrong", "誤り")):
        if t.get(k):
            parts.append(f"{label} {t[k]}")
    if t.get("how") == "ref":
        parts.append("文と事実のつながりは出典の番号から推定")
    return f'<span class="trust t-{lvl}" title="この節の確かさ"><i aria-hidden="true"></i>{_e("・".join(parts))}</span>'


def _section_html(x: dict, d: dict) -> str:
    key = x["key"]
    head = [f'<h2>{_e(x["heading"])}</h2>', _trust_html(x.get("trust") or {})]
    if x.get("rewritten"):
        head.append(f'<span class="badge">LLM で書き直した節（指示「{_e(x.get("instruction") or "読みやすく")}」）</span>')
    elif x.get("edited"):
        head.append('<span class="badge">人が手直しした節</span>')
    parts = [f'<section class="sec" id="sec-{_e(key)}" aria-labelledby="h-{_e(key)}">']
    if d["internal"]:
        parts.append(f'<div class="secret-s">{SECRET}</div>')
    parts.append(f'<div class="sec-head" id="h-{_e(key)}">{"".join(head)}</div>')
    t = x.get("trust") or {}
    if t.get("wrong"):
        parts.append(f'<div class="band wrong" role="note">⚠ この節は、人が誤りと印を付けた事実を {t["wrong"]} 件使っています。'
                     '黄色の印の文を押すと、誰がいつ印を付けたかが出ます。</div>')
    if x["kind"] in ("table", "timeline") and x.get("head"):
        text = x.get("text") or ""
        lines = text.split("\n")
        first = next((i for i, ln in enumerate(lines) if ln.strip().startswith("|")), len(lines))
        last = first
        while last < len(lines) and lines[last].strip().startswith("|"):
            last += 1
        cols = range(1, len(x["head"])) if x["kind"] == "table" else [1]
        parts.append(_lines_html("\n".join(lines[:first])))
        parts.append(_table_html(x["head"], x["rows"], key, d["cells"], set(cols)))
        parts.append(_lines_html("\n".join(lines[last:])))
    else:
        parts.append(_lines_html(x.get("marked") or x.get("text") or "", key, d["sents"]))
    parts.append("</section>")
    return "".join(parts)


def _sources_html(d: dict) -> str:
    def item(s: dict) -> str:
        if s["web"]:
            where = [x for x in (s["site"] + (f"（{s['site_type']}）" if s["site_type"] else ""),
                                 f"取得日 {s['fetched']}" if s["fetched"] else "") if x]
            link = (f'<a href="{_e(s["url"])}" rel="noopener noreferrer" target="_blank">{_e(s["url"])}</a>'
                    if s["url"] else ("依頼で渡したファイル" if s["file"] else ""))
            head = f'🌐 <b>{_e(s["title"])}</b> <span class="muted">{_e("・".join(where))}</span><div class="url">{link}</div>'
        else:
            where = [x for x in (s["folder"], s["locator"], f"p.{s['page']}" if s.get("page") else "") if x]
            head = (f'📄 <b>{_e(s["title"])}</b> <span class="muted">{_e("・".join(where))}</span>'
                    + (' <span class="tag secret">社外秘</span>' if s["sens"] != "public" else ""))
        qs = "".join(f"<blockquote>「{_e(q)}」</blockquote>" for q in s["quotes"])
        return f'<li id="src-{_e(s["ref"])}"><span class="refno">{_e(s["ref"])}</span><div>{head}{qs}</div></li>'
    used = [s for s in d["sources"] if s["used"]]
    unused = [s for s in d["sources"] if not s["used"]]
    out = [f'<section class="sec" id="sec-sources">' + (f'<div class="secret-s">{SECRET}</div>' if d["internal"] else "")
           + '<div class="sec-head"><h2>出典</h2></div>']
    if not d["quotes"]:
        out.append('<p class="muted">社内の資料の引用は入れていません（文書の名前と場所だけ）。</p>')
    out.append(f'<ol class="srcs">{"".join(item(s) for s in used)}</ol>' if used else '<p class="muted">（なし）</p>')
    if unused:
        out.append(f'<details><summary>事実を抜き出したが本文で引用していない資料（{len(unused)}）</summary>'
                   f'<ol class="srcs">{"".join(item(s) for s in unused)}</ol></details>')
    out.append("</section>")
    return "".join(out)


def render_html(d: dict) -> str:
    title = (SECRET if d["internal"] else "") + d["title"]
    toc = "".join(f'<li><a href="#sec-{_e(x["key"])}">{_e(x["heading"])}</a></li>' for x in d["sections"]) \
        + '<li><a href="#sec-sources">出典</a></li>'
    secs = "".join(_section_html(x, d) for x in d["sections"]) if not d["legacy"] else \
        f'<section class="sec"><p class="muted">古い形式の報告書のため、文から根拠をたどれません。</p>{_lines_html(d["report"])}</section>'
    meta = "".join(f"<li>{_e(m)}</li>" for m in d["header"])
    ver = f"第 {d['version']} 版" + (f"（全 {d['versions']} 版）" if d["versions"] >= 2 else "")
    data = {k: d[k] for k in ("sents", "cells", "facts", "internal", "quotes")}
    data["heads"] = {x["key"]: x["heading"] for x in d["sections"]}
    data["hows"] = HOWS
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/").replace("<!--", "<\\!--")
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:">
<meta name="generator" content="Doc Vault {_e(d['app'])}">
<title>{_e(title)}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="wrap" id="wrap">
<header class="top">
{f'<div class="secret">{_e(SECRET_NOTE)}</div>' if d["internal"] else ""}
<h1>{_e(d['title'])}</h1>
<p class="ver">{_e(ver)}・書き出した日 {_e(d['exported_at'])}・Doc Vault v{_e(d['app'])} で書き出した読むだけの写し</p>
<ul class="meta">{meta}</ul>
{"" if d["quotes"] else '<p class="band info">この HTML には社内の資料の引用を入れていません（根拠の欄には文書の名前と場所だけが出ます）。</p>'}
<p class="help">下線の付いた<span class="s demo">文</span>（表のマス）を押すと、根拠の欄（文 → 使った事実 → 引用 → 文書の名前と場所）が開きます。キーボードでは Tab で文に移って Enter。</p>
<nav class="toc" aria-label="目次"><b>目次</b><ol>{toc}</ol></nav>
</header>
<main>{secs}{_sources_html(d)}</main>
<footer class="foot">Doc Vault v{_e(d['app'])} で {_e(d['exported_at'])} に書き出しました。読むだけの写しで、印を付ける・直す・書き直すは Doc Vault で行います。
文書そのものは入れていません（引用と、その前後 {CONTEXT} 文字まで）。LLM は使っていません。</footer>
</div>
<aside class="pane" id="pane" hidden aria-label="根拠をたどる">
<div class="pane-head"><b>根拠をたどる</b><span class="spacer"></span>
<button type="button" id="pv-prev" aria-label="前の文">‹</button><button type="button" id="pv-next" aria-label="次の文">›</button>
<button type="button" id="pv-close">閉じる</button></div>
<div class="pane-body" id="pane-body" aria-live="polite"></div>
</aside>
<script type="application/json" id="dv-data">{blob}</script>
<script>{_JS}</script>
</body>
</html>
"""


def export_html(rid: str, version: int | None = None, quotes: bool = True) -> tuple[str, bytes]:
    d = share_data(rid, version, quotes)
    r = R._ready(rid, version)
    return R._file_name(r, "_根拠つき.html"), render_html(d).encode("utf-8")


# ---------------------------------------------------------------- PowerPoint

def chunks(items: list, size: int = 5, lone: int = 6) -> list[list]:
    """スライドに載せる文の分け方: 6 文までは 1 枚、それを超える節は 5 文ずつ（続きの 1 枚へ）。"""
    if len(items) <= lone:
        return [items]
    return [items[i:i + size] for i in range(0, len(items), size)]


def _src_line(s: dict) -> str:
    if s.get("kind") == "web":
        site = s.get("site") or ""
        kind = s.get("site_type_label") or ""
        bits = [site + (f"（{kind}）" if kind else ""), s.get("url") or ("依頼で渡したファイル" if s.get("file") else ""),
                f"取得日 {s['fetched']}" if s.get("fetched") else ""]
        return f"{s['ref']} {s.get('doc_title') or ''}　" + "・".join(b for b in bits if b)
    loc = s.get("locator") if s.get("locator") and s.get("locator") != s.get("doc_title") else ""
    bits = [s.get("folder") or "", loc, f"p.{s['page']}" if s.get("page") else ""]
    where = "・".join(b for b in bits if b)
    return f"{s['ref']} {s.get('doc_title') or ''}" + (f"（{where}）" if where else "")


def export_pptx(rid: str, version: int | None = None) -> tuple[str, bytes]:
    """(ファイル名, PowerPoint の中身)。"""
    from .pptx_writer import Pptx
    r, facts = _load(rid, version)
    secs = (r.get("body") or {}).get("sections") or []
    if not secs:
        raise ValueError("節に分けられない古い報告書は PowerPoint で書き出せません（Word か Markdown で書き出してください）")
    by_id = {f["id"]: f for f in facts}
    ann = trace.annotate(r, facts)
    src_of = {s["ref"]: s for s in r.get("sources") or []}
    src_key = {(s.get("key") or s.get("chunk_id")): s for s in r.get("sources") or []}
    internal = r["sensitivity"] != "public"
    n, total = _versions(r)
    title = r["title"] or r["theme"][:40]
    p = Pptx(title=title, corner="【社外秘】社外へ出さないでください" if internal else "",
             footer=f"{title}・第 {n} 版")

    def items_of(x: dict) -> list[dict]:
        a = ann.get(x["key"]) or {}
        texts = trace.split(x.get("text") or "")[0]
        out = []
        for k, s in enumerate(texts):
            info = (a.get("sents") or [])[k] if k < len(a.get("sents") or []) else {"facts": []}
            fs = trace.unique_facts(info.get("facts") or [], by_id)
            refs = list(dict.fromkeys(_REFS.findall(s)))
            if not refs:
                refs = list(dict.fromkeys(src_key[R.fact_key(f)]["ref"] for f in fs if R.fact_key(f) in src_key))
            out.append({"text": _clean(s), "refs": refs, "facts": fs, "wrong": any(f.get("wrong") for f in fs)})
        return out

    def notes_of(items: list[dict]) -> str:
        lines = []
        for k, it in enumerate(items, 1):
            lines.append(f"{k}. {_REFS.sub('', it['text']).strip()}")
            srcs = [_src_line(src_of[ref]) for ref in it["refs"] if ref in src_of]
            lines.append("   出典: " + (" ／ ".join(srcs) if srcs else "なし"))
            note = trace.note_of(it["facts"])
            if note:
                lines.append(f"   ※ {note}")
        return "\n".join(lines)

    def lines_of(items: list[dict]) -> tuple[list[str], set[int]]:
        return ([it["text"] + (" ※" if it["wrong"] else "") for it in items],
                {k for k, it in enumerate(items) if it["wrong"]})

    summary = next((x for x in secs if x["kind"] == "summary"), None)
    sum_items = items_of(summary) if summary else []
    parts = chunks(sum_items)
    meta = [f"テーマ: {r['theme']}", f"第 {n} 版" + (f"（全 {total} 版）" if total >= 2 else "")
            + f"・書き出した日 {_now()}・Doc Vault v{__version__}"]
    if internal:
        meta.append(SECRET_NOTE)
    first = parts[0] if parts else []
    p.title_slide(title, lines_of(first)[0], meta, notes=notes_of(first),
                  label=summary["heading"] if summary else "要旨")
    for part in parts[1:]:
        ls, warn = lines_of(part)
        p.bullets_slide(f"{summary['heading']}（続き）", ls, notes=notes_of(part), warn=warn)
    for x in secs:
        if x is summary:
            continue
        if x["kind"] in ("table", "timeline"):
            head, rows = trace._table_cells(x.get("text") or "")
            if not head:
                continue
            groups = [rows[i:i + 7] for i in range(0, len(rows), 7)] or [[]]
            sub = ("〔食い違い〕は資料によって値が違うマス、「資料に記載なし」は資料に無いマスです" if x["kind"] == "table"
                   else "日付は資料の書き方から読みました。（推定）は年を文書の日付で補った出来事です")
            for k, grp in enumerate(groups):
                note = []
                for row in grp:
                    refs = list(dict.fromkeys(_REFS.findall(" ".join(row[1:]))))
                    srcs = [_src_line(src_of[ref]) for ref in refs if ref in src_of]
                    note.append(f"{_clean(row[0])}: " + (" ／ ".join(srcs) if srcs else "出典なし"))
                p.table_slide(x["heading"] + ("（続き）" if k else ""), [_clean(h) for h in head],
                              [[_clean(c) for c in row] for row in grp], notes="\n".join(note), sub=sub)
            continue
        if x["kind"] in trace.TEXT_KINDS:
            items = items_of(x)
        else:                               # 資料で分からなかったこと など: 行をそのまま
            items = [{"text": _clean(re.sub(r"^\s*(?:[-*・●]|\d+[.)．])\s+", "", ln)), "refs": [], "facts": [],
                      "wrong": False} for ln in (x.get("text") or "").split("\n") if ln.strip()]
        groups = chunks(items) or [[]]
        for k, grp in enumerate(groups):
            ls, warn = lines_of(grp)
            p.bullets_slide(x["heading"] + ("（続き）" if k else ""), ls or ["（なし）"], notes=notes_of(grp), warn=warn)
    used = [s for s in sorted(r.get("sources") or [], key=lambda s: R._ref_sort(s["ref"])) if s.get("used")]
    for k in range(0, len(used), 10):
        p.bullets_slide("出典" + ("（続き）" if k else ""), [_src_line(s) for s in used[k:k + 10]],
                        notes="本文の文の末尾の [S1]（社内の資料）・[W1]（外部のページ）が、この一覧の番号です。")
    return R._file_name(r, ".pptx"), p.save()


def slide_plan(rid: str, version: int | None = None) -> list[str]:
    """スライドの見出しの並び（テストで枚数を確かめる）。export_pptx と同じ分け方。"""
    r, facts = _load(rid, version)
    secs = (r.get("body") or {}).get("sections") or []
    out = []
    summary = next((x for x in secs if x["kind"] == "summary"), None)
    sum_n = len(trace.split(summary.get("text") or "")[0]) if summary else 0
    out += [r["title"] or r["theme"][:40]] + [f"{summary['heading']}（続き）"] * (len(chunks(list(range(sum_n)))) - 1 if summary else 0)
    for x in secs:
        if x is summary:
            continue
        if x["kind"] in ("table", "timeline"):
            head, rows = trace._table_cells(x.get("text") or "")
            if head:
                out += [x["heading"]] + [f"{x['heading']}（続き）"] * (max(1, -(-len(rows) // 7)) - 1)
            continue
        if x["kind"] in trace.TEXT_KINDS:
            k = len(trace.split(x.get("text") or "")[0])
        else:
            k = sum(1 for ln in (x.get("text") or "").split("\n") if ln.strip())
        out += [x["heading"]] + [f"{x['heading']}（続き）"] * (len(chunks(list(range(k)))) - 1)
    used = sum(1 for s in r.get("sources") or [] if s.get("used"))
    out += ["出典" + ("（続き）" if k else "") for k in range(0, used, 10)]
    return out


# ---------------------------------------------------------------- HTML の見た目と動き（外のファイルを読まない）

_CSS = r"""
:root{--bg:#F5F7FA;--surface:#fff;--ink:#16202E;--ink2:#465366;--muted:#6F7A8C;--rule:#DCE1E8;--accent:#2B5C8F;
--accent-soft:#E3ECF6;--warn:#8A5300;--warn-bg:#FFF3D6;--ok:#1F8A4C;--bad:#B42318;--secret:#B42318;--secret-bg:#FDECEC;
--mark:#FFE58A;--chk:#E3F4EA;color-scheme:light}
@media (prefers-color-scheme:dark){:root{--bg:#0F141B;--surface:#171E27;--ink:#E5EAF1;--ink2:#B3BDCB;--muted:#8793A5;
--rule:#2A3441;--accent:#86AEDB;--accent-soft:#1D2B3C;--warn:#F0B454;--warn-bg:#3A2B12;--ok:#4CC27E;--bad:#F97066;
--secret:#F97066;--secret-bg:#3B1716;--mark:#6B5A12;--chk:#16301F;color-scheme:dark}}
*{box-sizing:border-box}
html{scroll-padding-top:16px}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.8 "Hiragino Sans","Yu Gothic UI","Yu Gothic","Meiryo",
system-ui,sans-serif;-webkit-text-size-adjust:100%}
.wrap{max-width:900px;margin:0 auto;padding:28px 20px 64px;transition:margin .15s}
body.open .wrap{margin-left:max(20px,calc((100vw - 900px - 460px)/2))}
h1{font-size:26px;line-height:1.4;margin:6px 0 4px;text-wrap:balance}
h2{font-size:19px;margin:0}
h4{font-size:15px;margin:14px 0 4px}
a{color:var(--accent)}
.muted{color:var(--muted)}
.secret{background:var(--secret-bg);color:var(--secret);border:1px solid var(--secret);border-radius:8px;padding:8px 12px;
font-weight:700;margin-bottom:10px}
.secret-s{color:var(--secret);font-size:12px;font-weight:700;letter-spacing:.04em}
.ver{color:var(--ink2);font-size:13px;margin:0 0 6px}
.meta{margin:0 0 10px;padding:0;list-style:none;color:var(--muted);font-size:13px}
.help{font-size:13px;color:var(--ink2);background:var(--accent-soft);border-radius:8px;padding:8px 12px}
.band{border-radius:8px;padding:8px 12px;font-size:13px;margin:8px 0}
.band.info{background:var(--accent-soft)}
.band.wrong{background:var(--warn-bg);color:var(--warn);border:1px solid color-mix(in srgb,var(--warn) 40%,transparent)}
.toc{background:var(--surface);border:1px solid var(--rule);border-radius:10px;padding:10px 16px;margin:12px 0 20px;font-size:14px}
.toc ol{margin:6px 0 0;padding-left:22px;columns:2;column-gap:28px}
.sec{background:var(--surface);border:1px solid var(--rule);border-radius:12px;padding:16px 20px;margin:0 0 16px}
.sec-head{display:flex;flex-wrap:wrap;align-items:center;gap:6px 10px;margin-bottom:6px}
.sec p{margin:6px 0}
.sec ul,.sec ol{margin:6px 0;padding-left:22px}
blockquote{margin:6px 0;padding:4px 12px;border-left:3px solid var(--rule);color:var(--ink2)}
.trust{display:inline-flex;align-items:center;gap:6px;font-size:12px;border:1px solid var(--rule);border-radius:999px;
padding:1px 10px;color:var(--ink2)}
.trust i{width:8px;height:8px;border-radius:50%;background:var(--muted)}
.t-ok i{background:var(--ok)}.t-mid i{background:#C98A1A}.t-bad i{background:var(--bad)}.t-none i{background:var(--muted)}
.badge{font-size:12px;color:var(--muted);border:1px dashed var(--rule);border-radius:6px;padding:0 6px}
.tag{font-size:12px;border-radius:4px;padding:0 4px}
.tag.nosrc{color:var(--bad)}.tag.conflict{color:var(--warn);background:var(--warn-bg)}.tag.est{color:var(--muted)}
.tag.secret{color:var(--secret);border:1px solid var(--secret)}
.refchip{font-size:11px;background:var(--surface);border-radius:4px;padding:0 4px;margin-left:4px;color:var(--accent)}
a.ref{font-size:11px;vertical-align:1px;text-decoration:none;background:var(--accent-soft);border-radius:4px;padding:0 4px;
margin-left:2px}
.s{cursor:pointer;border-bottom:1px dotted color-mix(in srgb,var(--accent) 60%,transparent);border-radius:2px}
.s:hover,.s:focus-visible,.c:hover,.c:focus-visible{background:var(--accent-soft);outline:none}
.s.on,.c.on{background:color-mix(in srgb,var(--accent) 22%,transparent);box-shadow:0 0 0 2px var(--accent)}
.s.wrong,.c.wrong{background:var(--mark)}
.s.checked::after,.c.checked::after{content:"✔";font-size:11px;color:var(--ok);margin-left:2px}
.s.nofact{border-bottom-style:dashed;border-bottom-color:var(--rule)}
.s.demo{cursor:default}
.tbl{overflow-x:auto;margin:8px 0}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{border:1px solid var(--rule);padding:6px 8px;vertical-align:top;text-align:left}
thead th{background:var(--accent-soft)}
tbody th{background:color-mix(in srgb,var(--accent-soft) 50%,transparent);white-space:nowrap}
td.c{cursor:pointer}td.empty{color:var(--muted)}
.srcs{padding-left:0;list-style:none;margin:0}
.srcs li{display:flex;gap:10px;padding:8px 0;border-top:1px solid var(--rule)}
.srcs li:first-child{border-top:0}
.srcs li:target{background:var(--accent-soft)}
.refno{font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;color:var(--accent);min-width:28px}
.url{font-size:12px;word-break:break-all}
details summary{cursor:pointer;color:var(--ink2);margin-top:8px}
.foot{color:var(--muted);font-size:12px;margin-top:24px}
.pane{position:fixed;top:0;right:0;bottom:0;width:440px;max-width:100%;background:var(--surface);border-left:1px solid var(--rule);
box-shadow:-6px 0 24px rgba(0,0,0,.12);display:flex;flex-direction:column;z-index:10}
.pane[hidden]{display:none}
.pane-head{display:flex;align-items:center;gap:6px;padding:10px 14px;border-bottom:1px solid var(--rule)}
.pane-head .spacer{flex:1}
.pane-head button{font:inherit;font-size:13px;color:var(--ink);background:var(--bg);border:1px solid var(--rule);border-radius:6px;
padding:2px 10px;cursor:pointer;min-height:32px;min-width:32px}
.pane-body{overflow-y:auto;padding:14px;flex:1}
.step{border:1px solid var(--rule);border-radius:10px;padding:10px 12px;position:relative;margin-left:10px}
.step+.step{margin-top:18px}
.step+.step::before{content:"";position:absolute;left:18px;top:-19px;height:18px;border-left:2px solid var(--accent)}
.step .lbl{font-size:12px;color:var(--muted);font-weight:700}
.step.sent{background:var(--accent-soft);border-color:transparent}
.step.fact.wrong{border-color:var(--warn);background:var(--warn-bg)}
.step p{margin:2px 0}
.mk{font-size:12px;border-radius:6px;padding:3px 8px;margin:4px 0}
.mk.wrong{background:var(--warn-bg);color:var(--warn)}.mk.checked{background:var(--chk);color:var(--ok)}
.mk.skip,.mk.near,.mk.changed{background:var(--bg);color:var(--ink2)}
.q mark{background:var(--mark);color:inherit;border-radius:2px}
.q{font-size:13px;white-space:pre-wrap;word-break:break-word}
.group{border-left:2px solid var(--rule);padding-left:10px;margin-top:14px}
@media (max-width:1100px){body.open .wrap{margin-left:auto}}
@media (max-width:900px){.pane{top:auto;left:0;width:auto;height:62vh;border-left:0;border-top:1px solid var(--rule);
border-radius:14px 14px 0 0;box-shadow:0 -6px 24px rgba(0,0,0,.18)}body.open .wrap{padding-bottom:64vh}
.toc ol{columns:1}.wrap{padding:18px 16px 48px}.sec{padding:14px}}
@media print{.pane,.help{display:none}.s{border:0}.sec{break-inside:avoid-page;border-color:#bbb}body{background:#fff}}
"""

_JS = r"""
(function(){
"use strict";
var D=JSON.parse(document.getElementById("dv-data").textContent);
var pane=document.getElementById("pane"),body=document.getElementById("pane-body");
var order=[].slice.call(document.querySelectorAll("[data-s],[data-c]"));
var cur=-1;
function esc(s){return String(s==null?"":s).replace(/[&<>"']/g,function(c){return{"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c];});}
function info(el){return el.dataset.s?D.sents[el.dataset.s]:D.cells[el.dataset.c];}
function place(p,f){
  if(f.web){
    var bits=[p.site+(p.site_type?"（"+p.site_type+"）":""),p.fetched?"取得日 "+p.fetched:""].filter(Boolean).join("・");
    var link=p.url?'<a href="'+esc(p.url)+'" rel="noopener noreferrer" target="_blank">'+esc(p.url)+'</a>':(p.file?"依頼で渡したファイル":"");
    return '🌐 <b>'+esc(p.title)+'</b><br><span class="muted">'+esc(bits)+'</span><div class="url">'+link+'</div>';
  }
  var where=[p.folder,p.locator,p.page?"p."+p.page:""].filter(Boolean).join("・");
  return '📄 <b>'+esc(p.title)+'</b>'+(f.sens!=="public"?' <span class="tag secret">社外秘</span>':"")+
    (where?'<br><span class="muted">'+esc(where)+'</span>':"")+(p.deleted?'<br><span class="muted">（Doc Vault から消された文書です）</span>':"");
}
function factHtml(id){
  var f=D.facts[id];if(!f)return"";
  var marks=f.labels.map(function(m){return '<div class="mk '+esc(m.k)+'">'+(m.k==="wrong"?"⚠ ":m.k==="checked"?"✔ ":"")+esc(m.t)+'</div>';}).join("");
  var q="";
  if(f.around){var a=f.around;q='<div class="step"><div class="lbl">引用（資料の本文）</div><div class="q">'+(a.head?"…":"")+esc(a.before)+
    '<mark>'+esc(a.hit)+'</mark>'+esc(a.after)+(a.tail?"…":"")+'</div></div>';}
  else if(f.quoteless){q='<div class="step"><div class="lbl">引用</div><p class="muted">社内の資料の引用は入れていません（文書の名前と場所だけ）。</p></div>';}
  return '<div class="group"><div class="step fact'+(f.wrong?" wrong":"")+'"><div class="lbl">事実'+(f.ref?" "+esc(f.ref):"")+'</div><p>'+esc(f.claim)+'</p>'+marks+'</div>'+
    q+'<div class="step"><div class="lbl">文書の名前と場所</div>'+place(f.place,f)+'</div></div>';
}
function open(i,focusPane){
  if(i<0||i>=order.length)return;
  if(cur>=0&&order[cur])order[cur].classList.remove("on");
  cur=i;var el=order[i],d=info(el);if(!d)return;
  el.classList.add("on");
  var head=D.heads[d.sec]||"";
  var where=el.dataset.s?"節「"+head+"」の "+(d.n+1)+" 文目":"「"+head+"」の "+(d.label||"マス");
  var text=esc(d.text).replace(/\*\*/g,"").replace(/\s?\[([SW]\d+)\]/g,'<span class="refchip">$1</span>');
  var html='<div class="step sent"><div class="lbl">'+(el.dataset.s?"文":"マス")+"（"+esc(where)+"）</div><p>"+text+"</p></div>";
  html+='<p class="muted" style="font-size:12px;margin:8px 0 0 10px">'+esc(D.hows[d.how]||"")+"</p>";
  if(d.facts.length){html+=d.facts.map(factHtml).join("");}
  else{html+='<p class="muted" style="margin-left:10px">'+(el.dataset.s?"この文":"このマス")+"には根拠の事実がありません。</p>";}
  body.innerHTML=html;body.scrollTop=0;
  pane.hidden=false;document.body.classList.add("open");
  if(window.matchMedia("(max-width:900px)").matches){   // 下から出る欄に隠れないよう、文を上の見える所へ
    var r=el.getBoundingClientRect(),room=window.innerHeight-pane.offsetHeight;
    if(r.top<8||r.bottom>room-8)window.scrollBy(0,r.top-Math.max(8,(room-r.height)/2));
  }else el.scrollIntoView({block:"nearest"});
  if(focusPane)document.getElementById("pv-close").focus();
  try{history.replaceState(null,"","#"+(el.dataset.s?"s="+el.dataset.s:"c="+el.dataset.c));}catch(e){}
}
function close(){
  pane.hidden=true;document.body.classList.remove("open");
  if(cur>=0&&order[cur]){order[cur].classList.remove("on");order[cur].focus();}
  cur=-1;try{history.replaceState(null,"",location.pathname+location.search);}catch(e){}
}
document.addEventListener("click",function(ev){
  if(ev.target.closest("a"))return;
  var t=ev.target.closest("[data-s],[data-c]");
  if(t){open(order.indexOf(t),false);return;}
  if(ev.target.closest("#pv-close")){close();return;}
  if(ev.target.closest("#pv-prev")){open(cur-1,false);return;}
  if(ev.target.closest("#pv-next")){open(cur+1,false);return;}
});
document.addEventListener("keydown",function(ev){
  var t=ev.target.closest&&ev.target.closest("[data-s],[data-c]");
  if(t&&(ev.key==="Enter"||ev.key===" ")){ev.preventDefault();open(order.indexOf(t),false);return;}
  if(ev.key==="Escape"&&!pane.hidden){close();return;}
  if(!pane.hidden&&pane.contains(ev.target)&&(ev.key==="ArrowLeft"||ev.key==="ArrowRight")){open(cur+(ev.key==="ArrowLeft"?-1:1),false);}
});
var m=/^#(s|c)=(.+)$/.exec(location.hash);
if(m){var k=decodeURIComponent(m[2]);for(var i=0;i<order.length;i++){if((m[1]==="s"?order[i].dataset.s:order[i].dataset.c)===k){open(i,false);break;}}}
})();
"""

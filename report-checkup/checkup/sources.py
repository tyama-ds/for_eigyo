"""検査 B: 出典の実在（外部の確認）。文献一覧の 1 件ずつと、本文に直接書かれた URL を確かめる。

確かめる順（文献 1 件につき）:
  1. DOI があれば Crossref で引く（登録が無ければ「実在しない」。題名が合わなければ「要確認」）
  2. URL・arXiv の番号があればページを取る（HTTP → だめなら Selenium。ファイルなら落として読む）
  3. どちらも無ければ、題名で検索して探す（見つからなければ「要確認」。見つからないことは無いことの証明ではない）

取れた本文は、主張との照合（検査 C）の根拠に使う。
"""
from __future__ import annotations

from . import quotes

STATUS_VERDICT = {"ok": "support", "missing": "nosource", "mismatch": "review", "notfound": "review",
                  "blocked": "unknown", "error": "unknown", "skipped": "unknown"}


def title_ok(title: str, page_title: str, text: str = "") -> bool:
    """文献の題名が、ページの題名か本文の頭に見当たるか。"""
    if not title:
        return True
    return quotes.quote_in(title, page_title + "\n" + text[:4000]) or quotes.dice(title, page_title) >= 0.45


def _label(ref: dict) -> str:
    head = f"[{ref['num']}] " if ref.get("num") is not None else ""
    return head + (ref.get("title") or ref.get("text") or (ref.get("urls") or [""])[0])[:60]


def check(web, ref: dict) -> dict:
    """文献 1 件を確かめる。{status, url, title, units, route, note, tried, downloaded}。"""
    out = {"status": "skipped", "url": "", "title": "", "units": [], "route": "", "note": "", "tried": [],
           "downloaded": False}
    target = ""
    if ref.get("doi"):
        info = web.doi(ref["doi"])
        out["tried"].append({"route": "crossref", "result": info["note"]})
        if info["status"] == "missing":
            return out | {"status": "missing", "note": f"DOI {ref['doi']} は {info['note']}"}
        if info["status"] == "ok":
            out.update(status="ok", url=info["url"], title=info["title"], route="crossref",
                       note=f"DOI は Crossref に登録があります（{info['title'][:60]}、{info['year']}）")
            probe, body = ref.get("title") or "", ref.get("text") or ""
            matches = quotes.quote_in(info["title"], body) or bool(probe and title_ok(probe, info["title"])) \
                or quotes.dice(body, info["title"]) >= 0.35
            if info["title"] and not matches:
                out.update(status="mismatch",
                           note=f"DOI は実在しますが、登録の題名は「{info['title'][:80]}」で、文献一覧の記述と合いません")
            target = (ref.get("urls") or [""])[0] or info["url"]
        else:
            target = (ref.get("urls") or [""])[0] or web.engine("doi")["search"].format(q=ref["doi"])
    elif ref.get("urls"):
        target = ref["urls"][0]
    elif ref.get("arxiv"):
        target = web.engine("arxiv")["search"].format(q=ref["arxiv"])
    found_by_search = ""
    if not target:
        query = ref.get("title") or ""
        if len(query) < 8:
            return out | {"note": "URL・DOI・題名が無いので、外部では確かめられません"}
        got = web.search(query)
        out["tried"] += got["tried"]
        if got["error"]:
            return out | {"status": "error", "note": got["error"]}
        best = max(got["results"], key=lambda r: quotes.dice(query, r["title"]), default=None)
        if best is None or (quotes.dice(query, best["title"]) < 0.5 and not quotes.quote_in(query, best["title"])):
            return out | {"status": "notfound",
                          "note": f"題名で検索しましたが、同じ題名のページが見つかりません（{got['engine']}）"}
        target, found_by_search = best["url"], got["engine"]
    page = web.fetch(target, hint=ref.get("title") or "")
    out["tried"] += page["tried"]
    if page["status"] == "ok":
        note = page["note"] or ("HTTP で取りました" if page["route"] == "http" else "ブラウザで取りました")
        if found_by_search:
            note = f"題名を {found_by_search} で検索して見つけました。" + note
        base = out if out["status"] in ("ok", "mismatch") else out | {"status": "ok"}
        result = base | {"url": page["final_url"], "title": page["title"] or out["title"], "units": page["units"],
                         "route": page["route"], "downloaded": page["downloaded"],
                         "note": (out["note"] + "。" if out["note"] else "") + note}
        text = "\n".join(u["text"] for u in page["units"][:8])
        if result["status"] == "ok" and ref.get("title") and not ref.get("doi") \
                and not title_ok(ref["title"], page["title"], text):
            result.update(status="mismatch",
                          note=f"ページは開けましたが、文献の題名「{ref['title'][:60]}」が見当たりません"
                               f"（ページの題名: {page['title'][:60] or '無し'}）")
        return result
    if out["status"] in ("ok", "mismatch"):        # DOI は確かめられたが、本文は取れなかった
        return out | {"note": out["note"] + f"。本文は取れませんでした（{page['note']}）"}
    status = page["status"] if page["status"] in ("missing", "blocked") else "error"
    return out | {"status": status, "url": target, "route": page["route"], "note": page["note"]}


def verify(web, parsed: dict, *, limit: int = 40, on_progress=None, cancelled=None) -> tuple[list[dict], dict]:
    """(指摘の一覧, 出典ごとの結果)。出典の id: 文献一覧は R1…、本文の URL は U1…。"""
    items = [dict(r) for r in parsed["refs"]]
    seen = {u for r in items for u in r.get("urls", [])}
    for i, u in enumerate(parsed["urls"], 1):
        if u["url"] in seen:
            continue
        seen.add(u["url"])
        items.append({"id": f"U{i}", "num": None, "text": u["url"], "title": "", "urls": [u["url"]], "doi": "",
                      "arxiv": "", "page": u["page"], "start": u["start"], "end": u["end"]})
    findings, results = [], {}
    for i, ref in enumerate(items):
        if cancelled and cancelled():
            break
        if i >= limit:
            results[ref["id"]] = {"status": "skipped", "note": f"出典が多いので {limit} 件までで止めました", "units": []}
            continue
        if on_progress:
            on_progress(i, min(len(items), limit), ref)
        r = check(web, ref)
        label = _label(ref)
        for u in r["units"]:
            u.update(label=label, url=r["url"])
        results[ref["id"]] = r | {"label": label, "num": ref.get("num"), "ref_url": (ref.get("urls") or [""])[0]}
        verdict = STATUS_VERDICT[r["status"]]
        reason = {"ok": "出典は実在します", "missing": "出典が実在しません", "mismatch": "出典の題名が合いません",
                  "notfound": "出典が見つかりません", "blocked": "出典を開けませんでした（断られた）",
                  "error": "出典を開けませんでした", "skipped": "出典を確かめられません"}[r["status"]]
        findings.append({
            "check": "B", "kind": "source_" + r["status"], "verdict": verdict, "page": ref["page"],
            "start": ref["start"], "end": ref["end"], "quote": (ref.get("text") or "")[:300],
            "reason": f"{reason}（{r['note']}）" if r["note"] else reason, "source": ref["id"],
            "detail": {"route": r["route"], "tried": r["tried"], "downloaded": r["downloaded"]},
            "evidence": [{"label": label, "url": r["url"], "quote": r["title"]}] if r["url"] else [],
        })
    return findings, results

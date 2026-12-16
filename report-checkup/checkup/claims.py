"""主張の抜き出し（LLM）。抜いた文が本文にそのままあるかを文字列で確かめ、無いものは捨てる。

1 ページ（長いページは 1,600 字ごと）につき LLM を 1 回呼び、主張を 1 文ずつ抜き出す。
同じ呼び出しで、主張の値を伏せた質問（層 3 の目隠しで使う）も書かせる。
"""
from __future__ import annotations

import re

from . import numbers as N
from . import quotes, refs
from .textutil import extract_json

KINDS = ("number", "date", "name", "causal", "opinion")
CHECKABLE = ("number", "date", "name", "causal")        # 根拠と照合する種類（意見・予定・提案は照合しない）
WINDOW = 1600

PROMPT = """[TASK:rc_extract]
調査報告書の一部から、事実として確かめられる主張を抜き出します。

決まり:
- quote: 主張が書かれている文を、本文から一字一句そのまま写します（1 文。書き換えない・つなげない）
- kind: number（数値）/ date（日付・年）/ name（固有名詞・出来事）/ causal（因果・評価）/ opinion（意見・予定・提案）
- 数値・日付の主張は、subject（何の）・item（どの項目が）・value（いくつ。本文の表記どおり）・unit（単位）・time（いつ時点。無ければ空）を書きます
- question: 主張の値や答えを伏せた質問にします（例: 主張「橋の完成は1987年」→ 質問「橋の完成年はいつですか」）。値・答えを質問に入れません
- 1 回に最大 {limit} 件。見出し・目次・あいさつ・出典の一覧・表の行は抜き出しません

JSON だけを返します:
{{"claims": [{{"quote": "…", "kind": "number", "subject": "…", "item": "…", "value": "…", "unit": "…", "time": "…", "question": "…"}}]}}

# 本文（{locator}）
{text}
"""


def windows(text: str, size: int = WINDOW) -> list[tuple[int, str]]:
    """長いページを、文の切れ目で size 字ごとに分ける。(開始位置, 文字列)。"""
    out, start = [], 0
    while start < len(text):
        end = min(len(text), start + size)
        if end < len(text):
            cut = max(text.rfind("。", start, end), text.rfind("\n", start, end))
            if cut > start + size // 2:
                end = cut + 1
        out.append((start, text[start:end]))
        start = end
    return out


def _leaks(question: str, value: str) -> bool:
    """質問に主張の値（数値）が入ってしまっているか。"""
    vals = N.find_numbers(N.nfkc(value))
    qs = N.find_numbers(N.nfkc(question))
    return any(N.same(v, q) for v in vals for q in qs)


def fallback_question(c: dict) -> str:
    """値が漏れた質問の代わり（対象と項目から作る）。作れなければ空。"""
    if c.get("subject") and c.get("item"):
        when = f"（{c['time']}）" if c.get("time") else ""
        tail = "いつですか" if c.get("kind") == "date" else "いくつですか"
        return f"{c['subject']}の{c['item']}{when}は{tail}"
    return ""


def extract(llm, pages: list[dict], *, sensitivity: str, per_page: int = 8, max_claims: int = 200,
            on_progress=None, cancelled=None, min_chars: int = 30) -> tuple[list[dict], dict]:
    """(主張の一覧, 統計)。主張: {id, page, start, end, quote, kind, subject, item, value, unit, time, question, cites}。"""
    claims: list[dict] = []
    stats = {"calls": 0, "dropped": 0, "failed": 0, "leaked": 0, "truncated": False}
    jobs = [(p, off, part) for p in pages for off, part in windows(p["text"]) if len(part.strip()) >= min_chars]
    seen: set[tuple[int, int]] = set()
    for i, (p, off, part) in enumerate(jobs):
        if cancelled and cancelled():
            break
        if len(claims) >= max_claims:
            stats["truncated"] = True
            break
        if on_progress:
            on_progress(i, len(jobs), p)
        prompt = PROMPT.format(limit=per_page, locator=p.get("locator") or f"p.{p['page']}", text=part)
        stats["calls"] += 1
        data = extract_json(llm.chat(prompt, sensitivity=sensitivity, task="extract"))
        rows = data.get("claims") if isinstance(data, dict) else data if isinstance(data, list) else None
        if not isinstance(rows, list):
            stats["failed"] += 1
            continue
        for row in rows[:per_page]:
            if not isinstance(row, dict):
                continue
            quote = str(row.get("quote") or "").strip()
            span = quotes.locate(quote, p["text"]) if len(quote) >= 6 else None
            if span is None:                         # 本文に無い文は主張にしない
                stats["dropped"] += 1
                continue
            start, end = span
            if (p["page"], start) in seen:
                continue
            seen.add((p["page"], start))
            kind = str(row.get("kind") or "").strip().lower()
            c = {"page": p["page"], "start": start, "end": end, "quote": p["text"][start:end],
                 "kind": kind if kind in KINDS else "name"}
            for k in ("subject", "item", "value", "unit", "time", "question"):
                c[k] = re.sub(r"\s+", " ", str(row.get(k) or "")).strip()[:200]
            if c["kind"] in ("number", "date") and not N.find_numbers(N.nfkc(c["value"])):
                got = N.find_numbers(N.nfkc(c["quote"]))        # 値が無ければ文の数値から補う（1 つだけのとき）
                c["value"] = got[0]["text"] if len(got) == 1 else c["value"]
            if c["question"] and c["value"] and _leaks(c["question"], c["value"]):
                stats["leaked"] += 1
                c["question"] = fallback_question(c)
            tail = p["text"][end:end + 14]                        # 文の後ろに付いた印「。[3]」も含める
            scan = c["quote"] + (tail if refs.CITE_RE.match(tail.lstrip("。.  ")) else "")
            c["cites"] = sorted({n for x in refs.find_cites(scan) for n in x["nums"]})
            c["urls"] = [u["url"] for u in refs.find_urls(c["quote"])]
            claims.append(c)
            if len(claims) >= max_claims:
                stats["truncated"] = True
                break
    claims.sort(key=lambda c: (c["page"], c["start"]))
    for i, c in enumerate(claims, 1):
        c["id"] = f"C{i}"
    return claims, stats

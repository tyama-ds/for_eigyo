"""主張の抜き出し（LLM）。抜いた文が本文にそのままあるかを文字列で確かめ、無いものは捨てる。

1 ページ（長いページは 1,600 字ごと）につき LLM を 1 回呼び、主張を 1 文ずつ抜き出す。
同じ呼び出しで、主張の値を伏せた質問（層 3 の目隠しで使う）も書かせる。

LLM が書いた値・時点は、そのまま信じない（settle）:
  - 値がその文に書かれていなければ、文の値が 1 つに決まるときだけ本文の値に直し、直したことを fixed に残す
  - 決まらなければ unsure に理由を入れる（照合せず「要確認」に回す。黙って捨てない・誤った値で照合しない）
同じ文から、項目や時点の違う主張がいくつ出てもよい（同じ位置で、同じ値・同じ項目のものだけを重複として除く）。
"""
from __future__ import annotations

import re

from . import bind as B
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


def _when(time: dict) -> str:
    return "・".join([f"{y}年" for y in sorted(time["year"])] + [f"{m}月" for m in sorted(time["month"])] + sorted(time["term"]))


def settle(c: dict, stats: dict) -> None:
    """LLM が抜き出した値・時点が、主張の文に書かれているとおりかを確かめる（c を書き換える）。"""
    c.setdefault("fixed", "")
    c.setdefault("unsure", "")
    if c["kind"] not in ("number", "date"):
        return
    tgt = B.target(c)
    old = c["value"]
    if tgt["num"] is None:                           # 値が無い・数値として読めない
        pool = B.facts(c["quote"], dates=c["kind"] == "date") or B.facts(c["quote"], dates=c["kind"] != "date")
        if len(pool) == 1:
            c["value"], c["unit"] = pool[0]["text"], ""
        elif pool and not old:
            c["unsure"] = "この文には数値がいくつもあり、どの値の主張かを LLM が示していません"
            stats["unsure"] += 1
        return
    num = tgt["num"]
    pool = B.facts(c["quote"], dates=tgt["date"], keep_unit=num["unit"])
    hit = [f for f in pool if N.same(f["num"], num)]
    if not hit:
        peers = [f for f in pool if f["num"]["unit"] == num["unit"]] or pool
        if peers and all(N.same(peers[0]["num"], f["num"]) for f in peers):
            c["value"], c["unit"] = peers[0]["text"], ""
            c["fixed"] = f"LLM の抜き出した値は「{old}」でしたが、本文には「{peers[0]['text']}」とあるので、本文の値で照合しました"
            stats["fixed"] += 1
            hit = peers[:1]
        else:
            c["unsure"] = f"LLM が抜き出した値「{old}」が、この文にありません"
            stats["unsure"] += 1
            return
    f = max(hit, key=lambda x: len((tgt["subject"] | tgt["item"]) & x["own"]))
    stated = B.time_of(c["time"])
    if f["time_src"] in ("own", "topic") and not tgt["date"]:
        if stated["year"] and f["time"]["year"] and not stated["year"] & f["time"]["year"]:
            was, c["time"] = c["time"], _when(f["time"])
            c["fixed"] = (c["fixed"] + "。" if c["fixed"] else "") + f"時点は本文に合わせました（LLM の抜き出しは「{was}」、本文は「{c['time']}」）"
            stats["fixed"] += 1
            if set(re.findall(r"(?:19|20)\d{2}", N.nfkc(c["question"]))) - {str(y) for y in f["time"]["year"]}:
                c["question"] = fallback_question(c)      # 質問に別の年が入っているので作り直す（作れなければ空 = 照合しない）
        elif not c["time"]:
            c["time"] = _when(f["time"])


def _twin(a: dict, b: dict) -> bool:
    """同じ位置から抜かれた、同じ主張か（値が同じで、項目も同じか片方が空）。"""
    if (a["page"], a["start"]) != (b["page"], b["start"]) or a["kind"] != b["kind"]:
        return False
    na, nb = N.find_numbers(N.nfkc(a["value"])), N.find_numbers(N.nfkc(b["value"]))
    if bool(na) != bool(nb) or (na and not N.same(na[0], nb[0])):
        return False
    ya, yb = B.time_of(a["time"])["year"], B.time_of(b["time"])["year"]
    if ya and yb and not ya & yb:
        return False
    ia, ib = (re.sub(r"\s", "", N.nfkc(x["item"])).lower() for x in (a, b))
    return not ia or not ib or ia in ib or ib in ia


def extract(llm, pages: list[dict], *, sensitivity: str, per_page: int = 8, max_claims: int = 200,
            on_progress=None, cancelled=None, min_chars: int = 30) -> tuple[list[dict], dict]:
    """(主張の一覧, 統計)。

    主張: {id, page, start, end, quote, kind, subject, item, value, unit, time, question, cites, urls, fixed, unsure}
    統計: calls LLM の回数 / dropped 本文に無くて捨てた文 / failed 答えを読めなかった回 / leaked 質問に値が入っていた件 /
          fixed 値・時点を本文に合わせて直した件 / unsure 値を決められず照合しない件 / merged 重複として除いた件 /
          truncated 上限に達した
    """
    claims: list[dict] = []
    stats = {"calls": 0, "dropped": 0, "failed": 0, "leaked": 0, "fixed": 0, "unsure": 0, "merged": 0, "truncated": False}
    jobs = [(p, off, part) for p in pages for off, part in windows(p["text"]) if len(part.strip()) >= min_chars]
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
            kind = str(row.get("kind") or "").strip().lower()
            c = {"page": p["page"], "start": start, "end": end, "quote": p["text"][start:end],
                 "kind": kind if kind in KINDS else "name"}
            for k in ("subject", "item", "value", "unit", "time", "question"):
                c[k] = re.sub(r"\s+", " ", str(row.get(k) or "")).strip()[:200]
            before = dict(stats)
            settle(c, stats)                         # 値・時点が、この文に書かれているとおりかを確かめる
            if any(_twin(c, x) for x in claims):     # 同じ位置の、同じ値・同じ項目の主張だけを重複として除く
                stats.update(before, merged=stats["merged"] + 1)
                continue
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
    claims.sort(key=lambda c: (c["page"], c["start"]))      # 同じ位置の主張は、抜き出した順のまま
    for i, c in enumerate(claims, 1):
        c["id"] = f"C{i}"
    return claims, stats

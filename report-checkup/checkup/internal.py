"""検査 A: 資料の中の整合（プログラムだけ。LLM 0 回）。

- 表の合計・小計の検算（「合計」「小計」などの行を、上の行の足し算と比べる）
- 構成比の合計（% の列が 100% から外れている）
- 増減率・倍率の検算（「A から B に N% 増」「A から B へ N 倍」）
- 同じ項目の値の食い違い（LLM が抜き出した {対象, 項目, 時点} が同じなのに値が違う）

どの指摘も、検算の式と元の文の位置を持つ。丸めの範囲（表示の桁の半分）は誤りにしない。
"""
from __future__ import annotations

import re
import unicodedata

from . import numbers as N

TOTAL_RE = re.compile(r"(合\s?計|総\s?計|総\s?額|^計$|\b(?:grand\s+)?total\b|\bsum\b)", re.I)
SUB_RE = re.compile(r"(小\s?計|\bsub\s?total\b)", re.I)
RATIO_HINT = re.compile(r"構成比|シェア|割合|内訳|比率|占有率")


def _lines(text: str) -> list[tuple[int, str]]:
    """(本文中の開始位置, 行) の一覧。"""
    out, pos = [], 0
    for line in text.split("\n"):
        out.append((pos, line))
        pos += len(line) + 1
    return out


def _row(line: str) -> dict | None:
    """表の行として読めれば {label, nums}。見出し（ラベルが無い・数値が無い）は None。"""
    s = N.nfkc(line)
    cells = [c.strip() for c in s.split("|")] if "|" in s else None
    if cells:
        label = cells[0]
        nums = []
        for c in cells[1:]:
            got = N.find_numbers(c)
            # セルに数値がちょうど 1 つで、ほかの文字がほとんど無いものだけを数値のセルとみなす
            if len(got) == 1 and len(re.sub(r"[\s約およそ()（）]", "", c)) <= len(got[0]["text"]) + 2:
                nums.append(got[0])
            else:
                nums.append(None)
    else:
        got = N.find_numbers(s)
        if not got:
            return None
        label = s[:got[0]["start"]].strip()
        tail = s[got[0]["start"]:]
        rest = tail
        for g in N.find_numbers(tail):
            rest = rest.replace(g["text"], " ", 1)
        if re.sub(r"[\s約およそ()（）,、:：]", "", rest):        # 数値の後ろに文が続くなら表の行ではない
            return None
        nums = got
    label = re.sub(r"^[\s・\-－*●■□◆▶]+", "", label)
    if not label or N.find_numbers(label) and not re.search(r"[^\d\s年月度期,.\-/FYQ第四半]", label):
        return None                                      # 「2023年度」だけの行は見出し
    if not any(nums):
        return None
    return {"label": label[:60], "nums": nums}


def _blocks(text: str) -> list[list[dict]]:
    """数値の列の数がそろった、3 行以上続く行のまとまり（表）。各行に start / end（本文中の位置）を足す。"""
    blocks, cur = [], []
    for pos, line in _lines(text):
        row = _row(line) if line.strip() else None
        if row and (not cur or len(row["nums"]) == len(cur[-1]["nums"])):
            row.update(start=pos, end=pos + len(line), line=line)
            cur.append(row)
            continue
        if len(cur) >= 3:
            blocks.append(cur)
        cur = []
        if row:
            row.update(start=pos, end=pos + len(line), line=line)
            cur = [row]
    if len(cur) >= 3:
        blocks.append(cur)
    return blocks


def _sum_ok(total: dict, parts: list[dict]) -> tuple[bool, float]:
    s = sum(p["value"] for p in parts)
    tol = 0.5 * (sum(p["step"] for p in parts) + total["step"])       # 各行の丸めの幅を足し合わせる
    return abs(s - total["value"]) <= tol + 1e-9, s


def check_tables(text: str, page: int) -> list[dict]:
    out = []
    for block in _blocks(text):
        cols = len(block[0]["nums"])
        seg_start = 0                      # 直前の小計・合計の次の行
        subtotals: list[int] = []
        has_total = False
        for i, row in enumerate(block):
            is_sub = bool(SUB_RE.search(row["label"]))
            is_total = not is_sub and bool(TOTAL_RE.search(row["label"]))
            if not (is_sub or is_total):
                continue
            has_total = has_total or is_total
            plain = [r for j, r in enumerate(block[:i]) if j not in subtotals
                     and not TOTAL_RE.search(r["label"])]
            since = [r for j, r in enumerate(block[seg_start:i], seg_start) if j not in subtotals]
            for c in range(cols):
                total = row["nums"][c]
                if total is None:
                    continue
                tries = []
                if is_sub:
                    tries.append(("上の行", since))
                else:
                    tries.append(("上の行", plain))
                    if subtotals:
                        tries.append(("小計", [block[j] for j in subtotals]))
                    if since and since is not plain and len(since) != len(plain):
                        tries.append(("直前の区切りからの行", since))
                results = []
                for name, rows in tries:
                    parts = [r["nums"][c] for r in rows if r["nums"][c] is not None]
                    if len(parts) < 2 or any(p["unit"] != parts[0]["unit"] for p in parts):
                        continue
                    results.append((name, parts, *_sum_ok(total, parts)))
                if not results or any(ok for _, _, ok, _ in results):
                    continue
                name, parts, _, s = results[0]
                formula = " + ".join(p["text"] for p in parts) + f" = {N.fmt(s)}{parts[0]['unit']}"
                out.append({
                    "check": "A", "kind": "table_sum", "verdict": "refute", "page": page,
                    "start": row["start"], "end": row["end"], "quote": row["line"].strip(),
                    "reason": f"「{row['label']}」が{name}の合計と合いません（表は {total['text']}、検算は {N.fmt(s)}{parts[0]['unit']}）",
                    "detail": {"formula": formula, "stated": total["text"], "computed": N.fmt(s) + parts[0]["unit"],
                               "column": c + 1, "rows": [r["label"] for r in (plain if name == "上の行" and not is_sub else since)]},
                })
            if is_sub:
                subtotals.append(i)
            seg_start = i + 1
        if not has_total:
            out += _check_ratio(block, text, page)
    return out


def _check_ratio(block: list[dict], text: str, page: int) -> list[dict]:
    """合計の行が無い % の列: 足して 100% の近く（±5 pt）なのに丸めの範囲を外れていれば「要確認」。"""
    out = []
    head = text[max(0, block[0]["start"] - 120):block[0]["start"]]
    for c in range(len(block[0]["nums"])):
        parts = [r["nums"][c] for r in block if r["nums"][c] is not None]
        if len(parts) != len(block) or any(p["unit"] != "%" for p in parts):
            continue
        s = sum(p["value"] for p in parts)
        tol = 0.5 * sum(p["step"] for p in parts)
        if abs(s - 100) <= tol + 1e-9 or abs(s - 100) > 5:
            continue
        if not RATIO_HINT.search(head) and abs(s - 100) > 2:
            continue
        out.append({
            "check": "A", "kind": "ratio_sum", "verdict": "review", "page": page,
            "start": block[0]["start"], "end": block[-1]["end"],
            "quote": "\n".join(r["line"].strip() for r in block)[:400],
            "reason": f"構成比の合計が 100% になりません（足すと {N.fmt(s)}%）。「その他」の行が省かれているだけかもしれません",
            "detail": {"formula": " + ".join(p["text"] for p in parts) + f" = {N.fmt(s)}%",
                       "stated": "100%", "computed": N.fmt(s) + "%"},
        })
    return out


_NUM = r"[▲△−\-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:\s?[兆億万千])?(?:\d[\d,]*(?:\.\d+)?(?:\s?[兆億万千])?)*"
_WHEN = r"(?:(?:\d{4}|[前今昨来同本当翌])\s?年度?(?:\s?\d{1,2}\s?月)?(?:末|時点|期)?(?:の|には|に|で|は)?\s?)?"
_GROW = re.compile(
    rf"(?P<a>{_NUM})\s?(?P<ua>[^\d\s、。，,(（]{{0,6}}?)\s?から\s?{_WHEN}(?P<b>{_NUM})\s?(?P<ub>[^\d\s、。，,(（]{{0,6}}?)\s?"
    rf"(?:に|へ|まで|と)?[^。\n\d]{{0,28}}?(?P<p>\d+(?:\.\d+)?)\s?(?P<k>%|倍)\s?(?:の|に)?\s?"
    rf"(?P<dir>増|減|上昇|低下|下落|成長|拡大|縮小|伸|アップ|ダウン|向上|悪化|改善)?")
_UP = ("増", "上昇", "成長", "拡大", "伸", "アップ", "向上")
_DOWN = ("減", "低下", "下落", "縮小", "ダウン")


def check_growth(text: str, page: int) -> list[dict]:
    """「A から B に N% 増（減）」「A から B へ N 倍」を検算する。A・B の丸めの幅も見込む。"""
    out = []
    src = N.nfkc(text)
    same_len = len(src) == len(text)          # NFKC で長さが変わると位置がずれる（そのときは文を探し直す）
    for m in _GROW.finditer(src):
        a = (N.find_numbers(m.group("a")) or [None])[0]
        b = (N.find_numbers(m.group("b")) or [None])[0]
        if not a or not b or a["value"] == 0:
            continue
        ua, ub = m.group("ua").strip(), m.group("ub").strip()
        if "年" in ua or "年" in ub or "月" in ua or "月" in ub or "%" in ua or "%" in ub:
            continue                            # 「2020 年から 2024 年に」「3% から 5% に」は対象外
        if not ua and not ub and all(1900 <= x["value"] <= 2100 and x["step"] == 1 for x in (a, b)):
            continue
        p = float(m.group("p"))
        pstep = 10 ** -len(m.group("p").split(".")[1]) if "." in m.group("p") else 1.0
        # ただの整数（1,200 人など）は丸めていない値として扱う。「120 億」「1.2 万」は表示の桁の半分まで見込む
        ha = 0.0 if a["step"] == 1 else a["step"] / 2
        hb = 0.0 if b["step"] == 1 else b["step"] / 2
        lo_a, hi_a = a["value"] - ha, a["value"] + ha
        lo_b, hi_b = b["value"] - hb, b["value"] + hb
        if lo_a <= 0:
            continue
        direction = m.group("dir") or ""
        if m.group("k") == "倍":
            got, lo, hi = b["value"] / a["value"], lo_b / hi_a, hi_b / lo_a
            unit, shown = "倍", f"{b['text']} ÷ {a['text']} = {got:.2f} 倍"
            stated = p
        else:
            got = (b["value"] - a["value"]) / a["value"] * 100
            lo, hi = (lo_b - hi_a) / hi_a * 100, (hi_b - lo_a) / lo_a * 100
            unit, shown = "%", f"({b['text']} − {a['text']}) ÷ {a['text']} × 100 = {got:+.1f}%"
            if direction in _DOWN or (not direction and got < 0):
                stated = -p
            else:
                stated = p
        ok = lo - pstep / 2 - 1e-9 <= stated <= hi + pstep / 2 + 1e-9
        wrong_dir = unit == "%" and ((direction in _UP and got < 0 and hi < 0) or
                                     (direction in _DOWN and got > 0 and lo > 0))
        if ok and not wrong_dir:
            continue
        if same_len:
            start, end, quote = m.start(), m.end(), text[m.start():m.end()]
        else:
            start, end, quote = _find_span(text, m.group(0))
        why = "増減の向きが逆です" if wrong_dir and abs(abs(got) - p) <= pstep else "検算と合いません"
        out.append({
            "check": "A", "kind": "growth", "verdict": "refute", "page": page,
            "start": start, "end": end, "quote": quote.strip(),
            "reason": f"{why}（本文は {m.group('p')}{unit}{direction}、検算は {shown.split('= ')[-1]}）",
            "detail": {"formula": shown, "stated": f"{m.group('p')}{unit}{direction}",
                       "computed": shown.split("= ")[-1]},
        })
    return out


def _find_span(text: str, needle: str) -> tuple[int, int, str]:
    """NFKC 後の文字列を、元の本文の位置に戻す（1 文字ずつの対応）。"""
    acc, pos = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch):
            acc.append(c)
            pos.append(i)
    j = "".join(acc).find(needle)
    if j < 0:
        return 0, 0, needle
    a, b = pos[j], pos[min(len(pos) - 1, j + len(needle) - 1)] + 1
    return a, b, text[a:b]


def _key(s) -> str:
    return re.sub(r"[\s・、。,.()（）「」『』の]", "", N.nfkc(str(s or ""))).lower()


def check_cross(claims: list[dict]) -> list[dict]:
    """{対象, 項目, 時点} が同じ主張どうしで値が違えば、食い違いとして後ろの主張に付ける。"""
    out, seen = [], {}
    for c in claims:
        if c.get("kind") not in ("number", "date") or not c.get("subject") or not c.get("item"):
            continue
        nums = N.find_numbers(N.nfkc(f"{c.get('value', '')}{c.get('unit', '') if c.get('unit', '') not in str(c.get('value', '')) else ''}"))
        if len(nums) != 1:
            continue
        key = (_key(c["subject"]), _key(c["item"]), _key(c.get("time")))
        first = seen.get(key)
        if first is None:
            seen[key] = (c, nums[0])
            continue
        other, onum = first
        if N.same(nums[0], onum) or (nums[0]["unit"] and onum["unit"] and nums[0]["unit"] != onum["unit"]):
            continue
        where = f"p.{other['page']}" if other["page"] != c["page"] else "同じページ"
        out.append({
            "check": "A", "kind": "cross", "verdict": "refute", "page": c["page"],
            "start": c["start"], "end": c["end"], "quote": c["quote"], "claim": c["id"],
            "reason": f"{where}の記述と値が食い違います（ここは {nums[0]['text']}、{where}は {onum['text']}）",
            "detail": {"stated": nums[0]["text"], "computed": onum["text"],
                       "subject": c["subject"], "item": c["item"], "time": c.get("time", "")},
            "evidence": [{"label": f"この資料 p.{other['page']}", "quote": other["quote"], "page": other["page"],
                          "start": other["start"], "end": other["end"]}],
        })
    return out


def run(pages: list[dict]) -> list[dict]:
    out = []
    for p in pages:
        out += check_tables(p["text"], p["page"])
        out += check_growth(p["text"], p["page"])
    return out

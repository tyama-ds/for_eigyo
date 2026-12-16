"""数値の読み取りと比較（LLM を使わない）。

find_numbers(text) … 文中の数値を、位取り（兆・億・百万・万・千、million など）と単位つきで読む
same(a, b)        … 2 つの数値が、表示の桁の丸めの範囲で同じか
compare(claim, evidence) … 主張の数値が根拠の文にあるか（same / different / unknown）
"""
from __future__ import annotations

import re
import unicodedata

_MUL = {"兆": 10 ** 12, "千億": 10 ** 11, "百億": 10 ** 10, "十億": 10 ** 9, "億": 10 ** 8, "千万": 10 ** 7,
        "百万": 10 ** 6, "十万": 10 ** 5, "万": 10 ** 4, "千": 10 ** 3}
_MULS = "千億|百億|十億|千万|百万|十万|兆|億|万|千"            # 長いものを先に（「3千万」を 3千 と 万 に分けない）
_EN_MUL = {"trillion": 10 ** 12, "billion": 10 ** 9, "million": 10 ** 6, "thousand": 10 ** 3}
_INT = r"\d{1,3}(?:,\d{3})+|\d+"
_PART = rf"(?:{_INT})(?:\.\d+)?(?:\s?(?:{_MULS}))?"
_UNIT = (r"%|パーセント|ポイント|円|ドル|ユーロ|元|人|名|件|社|台|個|本|枚|回|倍|割|年度|年|か月|ヶ月|カ月|ケ月|月|週間|日|時間|分|秒|歳|"
         r"トン|店舗|店|拠点|か国|カ国|ヶ国|か所|ヶ所|世帯|戸|棟|品目|種類|位|期|号|章|ページ|頁|"
         r"(?i:dollars?|usd|yen|jpy|euros?|percent|years?)(?![A-Za-z])|"
         r"(?:kWh|MWh|GWh|kW|MW|GW|kg|km|cm|mm|ha|pt|g|t|m|L)(?![A-Za-z])")
NUM_RE = re.compile(rf"(?P<cur>[$¥€])?(?P<sign>[▲△−\-－+＋])?(?P<body>(?:{_PART})+)"
                    rf"(?:\s?(?P<en>(?i:trillion|billion|million|thousand))(?![A-Za-z]))?\s?(?P<unit>{_UNIT})?")
_PIECE = re.compile(rf"({_INT})(?:\.(\d+))?(?:\s?({_MULS}))?")
_UNIT_FAMILY = {"パーセント": "%", "percent": "%", "名": "人", "ヶ国": "か国", "カ国": "か国", "ヶ所": "か所", "頁": "ページ",
                "トン": "t", "年度": "年", "year": "年", "years": "年", "店舗": "店", "ヶ月": "か月", "カ月": "か月", "ケ月": "か月",
                "dollar": "ドル", "dollars": "ドル", "usd": "ドル", "yen": "円", "jpy": "円", "euro": "ユーロ", "euros": "ユーロ"}
_CURRENCY = {"$": "ドル", "¥": "円", "€": "ユーロ"}


def nfkc(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "")


def find_numbers(text: str) -> list[dict]:
    """文中の数値。{value, step, unit, text, start, end}。step は表示の最後の桁の大きさ（丸めの幅の元）。

    text は NFKC 済みを渡す（位置を本文と合わせるため、ここでは正規化しない）。
    """
    out = []
    for m in NUM_RE.finditer(text or ""):
        value, step = 0.0, None
        for intpart, dec, mul in _PIECE.findall(m.group("body")):
            scale = _MUL.get(mul, 1)
            value += float(intpart.replace(",", "") + ("." + dec if dec else "")) * scale
            step = scale * (10 ** -len(dec) if dec else 1)
        if step is None:
            continue
        if m.group("en"):               # 「500 million」
            scale = _EN_MUL[m.group("en").lower()]
            value, step = value * scale, step * scale
        sign = m.group("sign") or ""
        at = m.start("sign") if sign else m.start()
        prev = text[at - 1] if at else ""
        if sign in "-−－" and (prev.isalnum() or prev in "〜~") or sign in "+＋":
            sign = ""                   # 「2020-2024」「A-1」の - は負の符号ではない
        if sign in ("▲", "△", "−", "-", "－") and sign:
            value = -value
        raw = m.group("unit") or ""
        unit = _UNIT_FAMILY.get(raw.lower(), raw) or _CURRENCY.get(m.group("cur") or "", "")
        if unit == "割":                # 「2割」= 20%（丸めの幅は 1 割 = 10 ポイント）
            value, step, unit = value * 10, step * 10, "%"
        out.append({"value": value, "step": float(step), "unit": unit,
                    "text": m.group(0).strip(), "start": m.start(), "end": m.end()})
    return out


def same(a: dict, b: dict, *, slack: float = 1e-9) -> bool:
    """丸めの範囲で同じ数値か（粗いほうの表示の桁の半分まで）。単位がどちらにもあって違えば別物。"""
    if a.get("unit") and b.get("unit") and a["unit"] != b["unit"]:
        return False
    tol = 0.5 * max(a["step"], b["step"])
    return abs(a["value"] - b["value"]) <= tol + slack * max(1.0, abs(a["value"]))


def compare(claim_text: str, evidence_text: str) -> str:
    """主張の数値が根拠の文にあるか。

    same      … 主張のどの数値も、根拠に同じ値がある
    different … 根拠に同じ単位の数値はあるが、主張の値と合わないものがある
    unknown   … 主張か根拠に数値が無い／単位が合う数値が根拠に無い
    """
    cs = find_numbers(nfkc(claim_text))
    es = find_numbers(nfkc(evidence_text))
    if not cs or not es:
        return "unknown"
    verdicts = []
    for c in cs:
        if any(same(c, e) for e in es):
            verdicts.append("same")
            continue
        peers = [e for e in es if (e["unit"] == c["unit"]) or not c["unit"] or not e["unit"]]
        verdicts.append("different" if peers else "unknown")
    if all(v == "same" for v in verdicts):
        return "same"
    if "different" in verdicts:
        return "different"
    return "unknown"


def fmt(value: float) -> str:
    """検算の式に出す数値（余分な小数を落とす）。"""
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}"
    return f"{value:,.4f}".rstrip("0").rstrip(".")

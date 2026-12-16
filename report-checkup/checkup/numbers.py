"""数値の読み取りと比較（LLM を使わない）。

find_numbers(text) … 文中の数値を、位取り（兆・億・万・千）と単位つきで読む
same(a, b)        … 2 つの数値が、表示の桁の丸めの範囲で同じか
compare(claim, evidence) … 主張の数値が根拠の文にあるか（same / different / unknown）
"""
from __future__ import annotations

import re
import unicodedata

_MUL = {"兆": 10 ** 12, "億": 10 ** 8, "万": 10 ** 4, "千": 10 ** 3}
_INT = r"\d{1,3}(?:,\d{3})+|\d+"
_PART = rf"(?:{_INT})(?:\.\d+)?(?:\s?[兆億万千])?"
_UNIT = (r"%|パーセント|ポイント|円|ドル|ユーロ|元|人|名|件|社|台|個|本|枚|回|倍|年度|年|月|日|時間|分|秒|歳|トン|"
         r"店舗|店|拠点|か国|カ国|ヶ国|か所|ヶ所|世帯|戸|棟|品目|種類|位|期|号|章|ページ|頁|"
         r"(?:kWh|MWh|GWh|kW|MW|GW|kg|km|cm|mm|ha|pt|g|t|m|L)(?![A-Za-z])")
NUM_RE = re.compile(rf"(?P<sign>[▲△−\-－+＋])?(?P<body>(?:{_PART})+)\s?(?P<unit>{_UNIT})?")
_PIECE = re.compile(rf"({_INT})(?:\.(\d+))?(?:\s?([兆億万千]))?")
_UNIT_FAMILY = {"パーセント": "%", "名": "人", "ヶ国": "か国", "カ国": "か国", "ヶ所": "か所", "頁": "ページ", "トン": "t",
                "年度": "年", "店舗": "店"}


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
        sign = m.group("sign") or ""
        prev = text[m.start() - 1] if m.start() else ""
        if sign in "-−－" and (prev.isalnum() or prev in "〜~") or sign in "+＋":
            sign = ""                   # 「2020-2024」「A-1」の - は負の符号ではない
        if sign in ("▲", "△", "−", "-", "－") and sign:
            value = -value
        unit = _UNIT_FAMILY.get(m.group("unit") or "", m.group("unit") or "")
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

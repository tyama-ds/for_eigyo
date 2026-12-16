"""引用の確認（Doc Vault の research.py から写したもの。LLM 0 回）。

quote_in   … 引用が本文にそのままあるか（空白・句読点・全角半角の違いは無視）
near_quote … そのまま無いとき、本文のいちばん近い区間と、数字・打ち消しが違うかどうか
check_quote… 使うか・載せる引用・近い引用の情報
"""
from __future__ import annotations

import re
import unicodedata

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


def locate(quote: str, text: str) -> tuple[int, int] | None:
    """引用が本文のどこにあるか（元の本文での開始・終了位置）。「…」で省いた引用は最初から最後までの範囲。"""
    parts = [_norm(p) for p in re.split(r"…+|\.\.\.+|（中略）", quote or "")]
    parts = [p for p in parts if p]
    if not parts:
        return None
    body, pos = _norm_map(text)
    at, first, last = 0, None, 0
    for p in parts:
        i = body.find(p, at)
        if i < 0:
            return None
        if first is None:
            first = i
        at = i + len(p)
        last = at - 1
    return pos[first], pos[last] + 1


def dice(a: str, b: str) -> float:
    """2 つの文字列の近さ（2 文字ずつの重なり。0〜1）。"""
    x, y = _bigrams(_norm(a)), _bigrams(_norm(b))
    return 2 * len(x & y) / (len(x) + len(y)) if x and y else 0.0

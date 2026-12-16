"""数値と、その意味（どの項目の・いつの・どの条件の値か）の結び付け（LLM を使わない）。

根拠の引用に数値がいくつもあるとき（「売上高は500億円、営業利益は100億円」「2024年度は3兆円、2025年度は4兆円」）、
主張の値と比べてよいのは、主張と同じ項目・同じ時点・同じ条件の値だけ。ここでは、文を読点で節に分け、

  facts(text)   … 文中の値ごとに、手前の言葉（項目）・時点（年・月・期）・条件（連結と単体 など）を結び付ける
  target(claim) … 主張の側の値・項目・時点・条件
  match(...)    … 引用の中から、主張に当たる値を 1 つ選ぶ。選べないとき・LLM の答えと合わないときは、その理由を返す
  compare(...)  … 選んだ値と主張の値を比べる（「以上」「未満」を含む）

を行う。決められないものを、決まったことにしない（status で理由を返し、呼ぶ側が「要確認」「根拠不足」にする）。
"""
from __future__ import annotations

import re

from . import numbers as N

_CITE = re.compile(r"[\[［]\s?\d{1,3}(?:\s?[,、，\-–〜~]\s?\d{1,3})*\s?[\]］]|※\s?\d{1,3}|[（(]注\s?\d{1,3}[)）]")
_SENT = re.compile(r"[。！？!?；;\n]|\.(?=\s|$)")
_CLAUSE = re.compile(r"[、，|｜]|,(?=\s)")
_UNIT_CH = re.compile(r"[a-z0-9]+|[一-龥々〆ヶァ-ヴー]")
_PARTICLE = re.compile(r"(?:について|における|では|には|とは|から|まで|より|は|が|も|の|を|に|で|と|へ|や)+$")
_ERA = {"令和": 2018, "平成": 1988, "昭和": 1925}
_ERA_RE = re.compile(r"(令和|平成|昭和)\s?(\d{1,2}|元)\s?年度?")
_FY_RE = re.compile(r"(?i:fy)\s?((?:19|20)\d{2})(?!\d)")
_TERMS = (("上期", r"上期|上半期"), ("下期", r"下期|下半期"), ("通期", r"通期|通年"),
          ("第1四半期", r"第\s?[1一]\s?四半期|(?<![A-Za-z0-9])(?:1Q|Q1)(?![A-Za-z0-9])"),
          ("第2四半期", r"第\s?[2二]\s?四半期|(?<![A-Za-z0-9])(?:2Q|Q2)(?![A-Za-z0-9])"),
          ("第3四半期", r"第\s?[3三]\s?四半期|(?<![A-Za-z0-9])(?:3Q|Q3)(?![A-Za-z0-9])"),
          ("第4四半期", r"第\s?[4四]\s?四半期|(?<![A-Za-z0-9])(?:4Q|Q4)(?![A-Za-z0-9])"))
_TERM_RE = [(name, re.compile(rx)) for name, rx in _TERMS]
_NOT_BASE = r"(?!度?比|同期比|から|より|に比|と比|を上回|を下回|並み)"       # 比べる相手として出てくる「前年」は条件にしない
# 明示された条件。同じ組の中で、主張と根拠が別のものを名指ししていたら、同じ値として比べない
COND = {
    "範囲": {"連結": r"連結", "単体": r"単体|単独決算|個別決算"},
    "地域": {"国内": r"国内", "海外": r"海外|国外", "世界": r"世界(?![初一最])|グローバル"},
    "確度": {"予測": r"予測|予想|見通し|見込み|計画値|目標", "実績": r"実績|確定値|確報"},
    "統計": {"平均": r"平均", "中央値": r"中央値", "最大": r"最大|最高", "最小": r"最小|最低"},
    "相対": {"前の期": rf"(?:前年同期|前年度|前年(?!度|同期)|前期|昨年度|昨年(?!度)){_NOT_BASE}", "今の期": r"当期|今期|当年度|今年度|本年度",
             "次の期": r"来期|翌年度|翌年|来年度|来年"},
    "税": {"税込": r"税込", "税抜": r"税抜|税別"},
    "名実": {"名目": r"名目", "実質": r"実質"},
}
_COND_RE = {g: {k: re.compile(rx) for k, rx in members.items()} for g, members in COND.items()}
_AFTER = (("<", r"未満"), ("<=", r"以下|弱|足らず"), (">", r"超|を超え|を上回"), (">=", r"以上|強|余り|あまり"))
_BEFORE = ((">=", r"(?:少なくとも|最低でも|at least|more than|over)\s?$"), ("<=", r"(?:最大でも|多くても|最大|up to|less than|under)\s?$"))
_AGO = re.compile(r"[前後](?![後半期年月日回])")    # 「5年前」「3か月後」（「5年前後」「前半」「前期」などは別）
_SKIP_UNITS = ("章", "ページ", "号")        # 値として比べない数（章・ページの番号）


_STOP = frozenset("a an the is are was were be of in on at to and or for by as it its this that".split())


def words(text: str) -> set[str]:
    """項目を比べるための語（漢字・カタカナの 2 文字ずつと、英数字の語。ひらがな・記号では切る）。"""
    t = N.nfkc(text or "").lower()
    out: set[str] = set()
    run: list[str] = []
    pos = -1

    def flush():
        if len(run) == 1:
            out.add(run[0])
        out.update(a + b for a, b in zip(run, run[1:]))
        out.update(u for u in run if len(u) >= 3 and u.isascii())
        out.difference_update(_STOP)
        run.clear()
    for m in _UNIT_CH.finditer(t):
        if m.start() != pos:
            flush()
        run.append(m.group(0))
        pos = m.end()
    flush()
    return out


def _split(text: str, rx: re.Pattern, a: int, b: int) -> list[tuple[int, int]]:
    out, start = [], a
    for m in rx.finditer(text, a, b):
        if m.start() > start:
            out.append((start, m.start()))
        start = m.end()
    if b > start:
        out.append((start, b))
    return out


def _empty_time() -> dict:
    return {"year": set(), "month": set(), "term": set()}


def time_of(text: str) -> dict:
    """文字列にある時点の印（年・月・期）。"""
    t = N.nfkc(text or "")
    out = _empty_time()
    for kind, _, _, value in _marks(t, N.find_numbers(t), "")[0]:
        out[kind].add(value)
    return out


def conds_of(text: str) -> dict:
    t = N.nfkc(text or "")
    out = {}
    for group, members in _COND_RE.items():
        hit = {k for k, rx in members.items() if rx.search(t)}
        if hit:
            out[group] = hit
    return out


def _marks(t: str, nums: list[dict], keep_unit: str) -> tuple[list[tuple], list[dict]]:
    """(時点の印 [(種類, 開始, 終了, 値)], 値として扱う数値)。年・月・元号は印にし、値にはしない。"""
    marks, values = [], []
    era = [(m.start(), m.end(), _ERA[m.group(1)] + (1 if m.group(2) == "元" else int(m.group(2)))) for m in _ERA_RE.finditer(t)]
    marks += [("year", a, b, y) for a, b, y in era]
    marks += [("year", m.start(), m.end(), int(m.group(1))) for m in _FY_RE.finditer(t)]
    for name, rx in _TERM_RE:
        marks += [("term", m.start(), m.end(), name) for m in rx.finditer(t)]
    spans = [(a, b) for _, a, b, _ in marks]
    last_month_end = -9
    for n in nums:
        if any(a <= n["start"] < b for a, b in spans):
            continue
        whole = float(n["value"]).is_integer()
        ago = _AGO.match(t, n["end"]) if n["unit"] in ("年", "か月", "週間", "日") else None
        if ago:                                                                  # 「5年前」「3か月後」は時点（今から数えた言い方）
            marks.append(("term", n["start"], ago.end(), n["text"] + ago.group(0)))
            continue
        digits = re.sub(r"\D", "", n["text"].split("年")[0])
        if n["unit"] in ("年", "") and whole and 1900 <= n["value"] <= 2100 and len(digits) == 4 and "," not in n["text"]:
            marks.append(("year", n["start"], n["end"], int(n["value"])))        # 「2024年度」「2024」
        elif n["unit"] == "月" and whole and 1 <= n["value"] <= 12 and keep_unit != "月":
            end = n["end"] + (1 if t[n["end"]:n["end"] + 1] == "期" else 0)       # 「3月期」
            marks.append(("month", n["start"], end, int(n["value"])))
            last_month_end = n["end"]
        elif n["unit"] == "日" and n["start"] - last_month_end <= 1 and keep_unit != "日":
            continue                                                             # 「3月31日」の日
        elif n["unit"] in _SKIP_UNITS:
            continue
        else:
            values.append(n)
    return marks, values


def _bound(t: str, n: dict) -> str:
    tail = t[n["end"]:n["end"] + 6].lstrip()
    for sign, rx in _AFTER:
        if re.match(rx, tail):
            return sign
    head = t[max(0, n["start"] - 12):n["start"]]
    for sign, rx in _BEFORE:
        if re.search(rx, head, re.I):
            return sign
    return ""


def facts(text: str, dates: bool = False, keep_unit: str = "") -> list[dict]:
    """文中の値と、その意味。dates=True のときは年（日付）を値として扱う。

    1 件: {text, num, start, end, bound, label, noun, own, ctx, time, time_src, conds, sent, masked, month}
      label    … 値の手前の言葉（空なら、文の頭の言葉）      noun … label から助詞を落としたもの（文に出す）
      own      … その値だけに付いた語（項目の取り違えを見る） ctx  … own ＋ 文の頭の語 ＋ 省かれた分（前の値から引き継ぐ）
      time_src … own（値のすぐそばに書かれた）/ topic（文の頭）/ carried（前の値から引き継いだ）/ ""（書かれていない）
      位置は NFKC にそろえた文字列でのもの。
    """
    t = _CITE.sub(lambda m: " " * len(m.group(0)), N.nfkc(text or ""))
    nums = N.find_numbers(t)
    marks, values = _marks(t, nums, keep_unit)
    if dates:
        months = {a: v for kind, a, _, v in marks if kind == "month"}
        values = [dict(n, month=next((v for a, v in months.items() if 0 <= a - n["end"] <= 1), None))
                  for n in nums if any(k == "year" and a == n["start"] for k, a, _, _ in marks)]
        marks = [m for m in marks if m[0] == "term"]
    blank = [(n["start"], n["end"]) for n in nums] + [(a, b) for k, a, b, v in marks if k != "term" or v[-1] in "前後"]

    def clean(a: int, b: int, sep: str = " ") -> str:
        """区間の文字列から、数値と年月の表記を抜いたもの。"""
        out, pos = [], a
        for s, e in sorted(x for x in blank if x[0] < b and x[1] > a):
            out.append(t[pos:max(pos, s)])
            pos = max(pos, e)
        out.append(t[pos:b])
        return sep.join(x for x in out if x).strip()

    def marks_in(spans) -> dict:
        got = _empty_time()
        for kind, a, _, v in marks:
            if any(s <= a < e for s, e in spans):
                got[kind].add(v)
        return got

    out = []
    last = None                                      # 前の文の最後の値（主語の省かれた文が、話題を引き継ぐ）
    for sa, sb in _split(t, _SENT, 0, len(t)):
        mine = [v for v in values if sa <= v["start"] < sb]
        if not mine:
            last = None if words(clean(sa, sb)) else last
            continue
        clauses = _split(t, _CLAUSE, sa, sb)
        topic = [(a, b) for a, b in clauses if not any(a <= v["start"] < b for v in mine)]
        topic_text = " ".join(clean(a, b) for a, b in topic)
        topic_time, topic_conds = marks_in(topic), conds_of(topic_text)
        prev = None
        for ca, cb in clauses:
            inside = [v for v in mine if ca <= v["start"] < cb]
            for i, v in enumerate(inside):
                before = (inside[i - 1]["end"] if i else ca, v["start"])
                after = (v["end"], cb) if i == len(inside) - 1 else (v["end"], v["end"])
                own_text = clean(*before) + " " + clean(*after)
                own = words(own_text)
                time, src = marks_in([before, after]), "own"
                if not any(time.values()):
                    time, src = topic_time, "topic"
                if not any(time.values()):
                    time, src = (prev["time"], "carried") if prev and any(prev["time"].values()) else (_empty_time(), "")
                conds = conds_of(own_text) or topic_conds
                label = clean(*before, sep="").strip(" 　:：") if words(clean(*before)) else \
                    " ".join(clean(a, b, sep="") for a, b in topic).strip(" 　:：") or (prev["label"] if prev else "")
                ctx = own | words(topic_text) | (prev["ctx"] if prev and len(own) <= 1 else set())
                masked = "".join("■" if x is v else "＿" if isinstance(x, dict) else x for x in _pieces(t, sa, sb, mine))
                lead = ""
                if not ctx and last:                 # この文に項目の言葉が無い（「5年前は3,100か所であった。」）: 前の文の話題を引き継ぐ
                    ctx, label = set(last["ctx"]), label or last["label"]
                    pa, pb = last["sent"]
                    lead = "".join("＿" if isinstance(x, dict) else x
                                   for x in _pieces(t, pa, pb, [u for u in values if pa <= u["start"] < pb])).strip()
                f = {"text": v["text"], "num": v, "start": v["start"], "end": v["end"], "bound": _bound(t, v),
                     "label": label, "noun": _PARTICLE.sub("", label).strip() or label, "own": own, "ctx": ctx,
                     "time": time, "time_src": src, "conds": conds, "sent": (sa, sb), "masked": (lead + "。" + masked if lead else masked).strip(),
                     "month": v.get("month"), "borrowed": bool(lead)}
                out.append(f)
                prev = f
        last = prev or last
    return out


def _pieces(t: str, a: int, b: int, values: list[dict]) -> list:
    """文を、値とそれ以外の文字列に分けたもの（値を伏せた文を作るのに使う）。"""
    out, pos = [], a
    for v in sorted(values, key=lambda x: x["start"]):
        out += [t[pos:v["start"]], v]
        pos = v["end"]
    return out + [t[pos:b]]


def _value_text(claim: dict) -> str:
    value, unit = str(claim.get("value") or ""), str(claim.get("unit") or "")
    return value + (unit if unit and unit not in value else "")


def target(claim: dict) -> dict:
    """主張の側の値と意味。{num, date, month, bound, time, conds, subject, item, tokens, phrase}。num が無ければ数値の主張ではない。"""
    raw = N.nfkc(_value_text(claim))
    nums = N.find_numbers(raw)
    out = {"num": None, "date": False, "month": None, "bound": "", "time": _empty_time(), "conds": {},
           "subject": words(claim.get("subject", "")), "item": words(claim.get("item", "")), "tokens": set(), "phrase": ""}
    if not nums:
        return out
    marks, values = _marks(raw, nums, "")
    years = [m for m in marks if m[0] == "year"]
    if not values and years:                         # 値が年（日付の主張）
        out.update(date=True, num=next(n for n in nums if n["start"] == years[0][1]),
                   month=next((v for k, _, _, v in marks if k == "month"), None))
    elif values:
        out.update(num=values[0], bound=_bound(raw, values[0]))
    else:
        return out
    num = out["num"]
    own = [f for f in facts(claim.get("quote", ""), dates=out["date"], keep_unit=num["unit"]) if N.same(f["num"], num)]
    if len(own) > 1 and (out["subject"] or out["item"]):
        own.sort(key=lambda f: -len((out["subject"] | out["item"]) & f["own"]))
    mine = own[0] if own else None
    stated = time_of(claim.get("time", ""))
    if not out["date"]:
        out["time"] = mine["time"] if mine and any(mine["time"].values()) and mine["time_src"] != "carried" else \
            stated if any(stated.values()) else (mine["time"] if mine else stated)
    out["conds"] = dict(mine["conds"]) if mine else conds_of(claim.get("quote", ""))
    for g, v in conds_of(str(claim.get("subject", "")) + " " + str(claim.get("item", ""))).items():
        out["conds"].setdefault(g, v)
    if not out["item"] and mine:
        out["item"] = set(mine["ctx"])               # LLM が項目を書かなかったときは、主張の文の言葉を使う
    out["tokens"] = out["subject"] | out["item"]
    subject, item = str(claim.get("subject") or "").strip(), str(claim.get("item") or "").strip()
    name = (subject + ("の" if subject and item and subject not in item else "") + (item if item != subject else "")) or \
        (mine["masked"] if mine else "")
    when = str(claim.get("time") or "").strip()
    out["phrase"] = name + (f"（{when}）" if when and when not in name else "")
    return out


def _clash(tgt: dict, f: dict) -> list[str]:
    """主張と別の時点・別の条件の値なら、その説明。

    時点が値のそばに書かれておらず、前の値から引き継いだだけのときは、別の時点とは決めない（f["soft"] に残す）。
    """
    out = []
    f["soft"] = ""
    if not tgt["date"]:
        for kind, word in (("year", "年"), ("month", "月"), ("term", "")):
            a, b = tgt["time"][kind], f["time"][kind]
            if a and b and not a & b:
                what = "別の時点（" + "・".join(f"{x}{word}" for x in sorted(b)) + "）"
                if f["time_src"] == "carried":
                    f["soft"] = what
                else:
                    out.append(what)
    for group, mine in tgt["conds"].items():
        theirs = f["conds"].get(group)
        if theirs and not mine & theirs:
            out.append("別の条件（" + "・".join(sorted(theirs)) + "）")
    f["vague"] = "" if out or tgt["date"] else _vague(tgt, f)
    return out


def _relative(time: dict, conds: dict) -> set[str]:
    """今から数えた時点の言い方（「前年度」「5年前」など）。"""
    return set(conds.get("相対") or ()) | {x for x in time["term"] if x[-1] in "前後"}


def _vague(tgt: dict, f: dict) -> str:
    """時点の言い方が、片方は「前年度」「5年前」、もう片方は「2024年度」のように違っていて、同じ時点か決められないときの説明。"""
    mine, theirs = _relative(tgt["time"], tgt["conds"]), _relative(f["time"], f["conds"])
    if mine == theirs or (mine and theirs) or (tgt["time"]["year"] & f["time"]["year"]):
        return ""                                    # 同じ言い方・食い違いは _clash で見ている・年が同じ
    said = lambda t, rel: "・".join(sorted(_NAMES.get(x, x) for x in rel) or [f"{y}年" for y in sorted(t["year"])])  # noqa: E731
    if mine and (f["time"]["year"] or f["time_src"] in ("own", "topic")):
        return f"主張は「{said(tgt['time'], mine)}」、根拠は「{said(f['time'], theirs)}」"
    if theirs and tgt["time"]["year"]:
        return f"主張は「{said(tgt['time'], mine)}」、根拠は「{said(f['time'], theirs)}」"
    return ""


_NAMES = {"前の期": "前年・前期", "今の期": "当期", "次の期": "翌年・来期"}


def _same_number(a: dict, b: dict) -> bool:
    return N.same(a, b)


def match(tgt: dict, text: str, llm_value: str = "") -> dict:
    """根拠の引用の中から、主張に当たる値を選ぶ。

    {status, fact, why, ask, facts}
      ok        … fact が主張に当たる値。ask が True なら、同じ対象・項目かを語の重なりでは確かめ切れていない
      none      … 引用に、比べられる数値が無い
      other     … 別の時点・別の条件・別の項目の値しか無い（根拠不足）
      conflict  … LLM の答えの値が、引用の中では主張の項目・時点の値ではない／引用に無い（要確認）
      ambiguous … 引用のどの値が主張に当たるか、決められない（要確認）
    """
    num = tgt["num"]
    all_facts = facts(text, dates=tgt["date"], keep_unit=num["unit"])
    comp = [f for f in all_facts if f["num"]["unit"] == num["unit"]] if num["unit"] else list(all_facts)
    if not comp and num["unit"]:
        comp = [f for f in all_facts if not f["num"]["unit"]]           # 単位の書かれていない数値（表のセルなど）
    out = {"status": "none", "fact": None, "why": "", "ask": False, "facts": all_facts}
    if not comp:
        return out
    for f in comp:
        f["clash"] = _clash(tgt, f)
    ok = [f for f in comp if not f["clash"]]
    own = lambda f: len(tgt["tokens"] & f["own"])  # noqa: E731
    said = [n for n in N.find_numbers(N.nfkc(llm_value or "")) if n["unit"] == num["unit"] or not n["unit"] or not num["unit"]]
    if tgt["date"]:
        said = [n for n in said if 1000 < n["value"] < 2200][:1]
    picked = [f for f in comp if said and any(_same_number(n, f["num"]) for n in said)]
    if said and not picked:
        return out | {"status": "conflict", "why": f"LLM の答えの値（{str(llm_value)[:30]}）が、LLM の示した引用にありません"}
    if not ok:
        return out | {"status": "other", "fact": (picked or comp)[0],
                      "why": "根拠の引用にあるのは、" + "・".join((picked or comp)[0]["clash"]) + "の値です"}
    if picked:
        good = sorted((f for f in picked if f in ok), key=lambda f: -own(f))
        if not good:
            f = picked[0]
            return out | {"status": "conflict", "fact": f,
                          "why": f"LLM の答え（{f['text']}）は、引用の中では" + "・".join(f["clash"]) + "の値です"}
        f = good[0]
    else:
        top = max(own(f) for f in ok)
        best = [f for f in ok if own(f) == top]
        if len(best) > 1 and any(not _same_number(best[0]["num"], g["num"]) for g in best[1:]):
            return out | {"status": "ambiguous", "why": "根拠の引用に値がいくつもあり、どれが主張の項目の値か決められません"}
        f = best[0]
    # 選んだ値が別の項目に付いていて（主張に無い言葉を持ち、主張の項目の言葉を持たない）、主張の項目の値が別にある
    mine = lambda g: len(tgt["item"] & g["own"])  # noqa: E731
    others = [g for g in comp if g is not f and not _same_number(g["num"], f["num"]) and mine(g) > 0]
    if tgt["item"] and mine(f) == 0 and f["own"] - tgt["tokens"] and others:
        if any(g in ok for g in others):
            right = next(g for g in others if g in ok)
            return out | {"status": "conflict", "fact": f,
                          "why": f"LLM の答え（{f['text']}）は、引用の中では「{f['noun'][:24]}」の値です"
                                 f"（「{right['noun'][:24]}」の値は {right['text']}）"}
        return out | {"status": "other", "fact": f, "why": f"根拠の引用にあるのは、別の項目（{f['noun'][:24]}）の値です"}
    if f.get("vague"):
        return out | {"status": "ambiguous", "fact": f,
                      "why": f"時点の言い方が違うので、同じ時点の値か決められません（{f['vague']}）"}
    if f["soft"]:
        return out | {"status": "ambiguous", "fact": f,
                      "why": f"根拠の引用の値（{f['text']}）がいつの時点のものか、引用からは決められません（前の値は{f['soft'][2:]}）"}
    cover = lambda want: (len(want & f["ctx"]) / len(want)) if want else 1.0  # noqa: E731
    sure = cover(tgt["item"]) >= 0.75 and cover(tgt["subject"]) >= 1.0 and not f.get("borrowed")      # 前の文から借りた話題は、LLM に確かめる
    return out | {"status": "ok", "fact": f, "ask": not sure}


def compare(tgt: dict, f: dict) -> str:
    """主張の値と、根拠の値。same / different / unclear。"""
    a, b = tgt["num"], f["num"]
    if a["unit"] and b["unit"] and a["unit"] != b["unit"]:
        return "unclear"
    if tgt["date"]:
        if int(a["value"]) != int(b["value"]):
            return "different"
        return "different" if tgt["month"] and f.get("month") and tgt["month"] != f["month"] else "same"
    tol = 0.5 * max(a["step"], b["step"])
    ta, tb = tgt["bound"], f["bound"]
    if not ta and not tb:
        return "same" if N.same(a, b) else "different"
    if ta and tb:
        return "same" if ta[0] == tb[0] and N.same(a, b) else "unclear"
    if ta:                                           # 主張が「100億円以上」: 根拠の値がその範囲にあるか
        inside = b["value"] >= a["value"] - tol if ta[0] == ">" else b["value"] <= a["value"] + tol
        return "same" if inside else "different"
    inside = a["value"] >= b["value"] - tol if tb[0] == ">" else a["value"] <= b["value"] + tol
    return "unclear" if inside else "different"      # 根拠が「以上」「未満」としか書いていない: 範囲の外なら食い違い


def locate(quote: str, f: dict) -> list[int] | None:
    """値が、載せる引用の何文字目から何文字目にあるか（表記の正規化で長さが変わる引用では None）。"""
    return [f["start"], f["end"]] if len(N.nfkc(quote)) == len(quote) and f["end"] <= len(quote) else None

"""調査の報告書の形（v0.15.0）: 比較表（対象 × 項目）と時系列（年表）。

調べる部分（検索・事実の抜き出し・引用の確認・追加の検索）は概要と同じで、形ごとに変えるのは
「計画」「抜き出す事実の形」「報告書の組み立て」の 3 か所だけ（research.py から呼ぶ）。

比較表: 対象（2〜5）× 項目（3〜8）。検索は「対象 + 項目」の組ごと（LLM なし）、抜き出しは
        「対象・項目・値・引用」。マスはプログラムで組む: 事実が 1 件ならその値と出典、同じ値が複数なら
        出典を並べ、違う値があれば両方を並べて〔食い違い〕の印。事実が無いマスは「資料に記載なし」
        （推測で埋めない）。値が同じかは文字の正規化（全角半角・空白・桁区切り）と数値の読み取りで比べ、
        LLM には判定させない。LLM が書くのは対象ごとの節と違いの要旨だけ。
時系列: 拾う出来事の種類ごとに調べ、抜き出しは「日付・出来事・引用」。日付はプログラムで読む
        （2026-07-15・2026 年 7 月 15 日・7/15・令和 8 年 など）。年の無い日付は文書の日付から補って
        「推定」の印。同じ日付で文の似た出来事は 1 つにまとめて出典を並べ、文が同じなのに日付が違えば
        〔食い違い〕の印。月ごと（1 年を超えれば四半期ごと）にまとめ、時期ごとの流れを LLM が 1〜3 文で書く。
"""
from __future__ import annotations

import re
import unicodedata

EMPTY_CELL = "資料に記載なし"
CONFLICT = "〔食い違い〕"
INFERRED = "（推定）"
TARGETS = (2, 5)        # 比べる対象の数（最小・最大）
ITEMS = (3, 8)          # 比べる項目の数（目安の最小・最大）
EVENTS = (1, 8)         # 拾う出来事の種類の数
PERIODS_MAX = 8         # 年表の時期の数の上限（これを超えれば四半期 → 半期 → 年 → 10 年でまとめる）
PERIOD_RESERVE = 5      # 時系列: 執筆に取り置く時期の数（＋要旨 1 回）
PER_CHUNK = {"overview": 3, "compare": 6, "timeline": 4}

# ---------------------------------------------------------------- プロンプト

PLAN_COMPARE = """[TASK:research_plan_compare]
社内文書を調べて比較表を作ります。次の依頼から、比べる対象と比べる項目を決めてください。

# 依頼
テーマ: {theme}
目的: {purpose}

# 調べる文書（{n_docs} 件。題名と要約の冒頭）
{docs}

# 出力
次の JSON だけを出力してください。
{{"title": "調査の題名（25 字以内）", "targets": [{{"name": "比べる対象（製品・会社・案など。表の列になる）"{web_schema}}}], "items": ["比べる項目（12 字以内。表の行になる）"]}}
- targets は {t_min}〜{t_max} 個。テーマに出てくるもの、文書に出てくるものから選びます
- items は {i_min}〜{i_max} 個。対象どうしで違いが出そうな点（仕様・価格・実績・体制・課題など）にします{web_rules}"""

PLAN_TIMELINE = """[TASK:research_plan_timeline]
社内文書を調べて年表（時系列の報告書）を作ります。次の依頼から、年表の対象・期間・拾う出来事の種類を決めてください。

# 依頼
テーマ: {theme}
目的: {purpose}

# 調べる文書（{n_docs} 件。題名と要約の冒頭）
{docs}

# 出力
次の JSON だけを出力してください。
{{"title": "調査の題名（25 字以内）", "subject": "年表の対象（30 字以内）", "from": "期間の始め（例: 2026 年 4 月。分からなければ空）", "to": "期間の終わり（空可）", "events": [{{"title": "拾う出来事の種類（12 字以内）", "question": "文書で調べる質問", "keywords": ["検索語"]{web_schema}}}]}}
- events は {n} 個まで。互いに重ならないように分けます（例: 不具合・対策・決定・予定）
- question は単独で意味の通る質問にします{web_rules}"""

WEB_SCHEMA = ', "web": true, "web_queries": ["Web で調べる検索語"]'

EXTRACT_COMPARE = """[TASK:research_extract_compare]
比較表のマスを埋める値を、次の段落から抜き出してください。

# 調査のテーマ
{theme}

# 比べる対象（表の列）
{targets}

# 比べる項目（表の行）
{items}
{known}
# 段落
{passages}

# 出力
次の JSON だけを出力してください。
{{"facts": [{{"i": 1, "target": "対象（上の一覧の表記）", "item": "項目（上の一覧の表記）", "value": "値（20 字以内。数値・単位・固有名詞は段落の表記どおり）", "quote": "根拠の文を段落からそのまま写す（言い換えない）"}}]}}
- i は段落の番号です。対象と項目は上の一覧から選び、一覧に無いものは書きません
- 段落に書かれていないマスは書きません（推測で埋めない）
- 1 段落から最大 {per_chunk} 件。quote は段落の文をそのまま写します"""

EXTRACT_TIMELINE = """[TASK:research_extract_timeline]
年表に載せる出来事を、次の段落から抜き出してください。

# 調査のテーマ
{theme}

# 年表の対象
{subject}

# 拾う出来事
{question}
{period}{known}
# 段落
{passages}

# 出力
次の JSON だけを出力してください。
{{"facts": [{{"i": 1, "date": "日付（段落の書き方どおり。例: 2026 年 9 月 10 日・9/10・8 月）", "event": "出来事を 1 文で（数値・固有名詞は段落の表記どおり）", "quote": "日付と出来事が書かれた文を段落からそのまま写す（言い換えない）"}}], "missing": "まだ分からないこと（無ければ空）", "query": "それを探すための検索文（無ければ空）"}}
- i は段落の番号です。日付の書かれていない出来事は書きません
- 1 段落から最大 {per_chunk} 件。quote は段落の文をそのまま写します"""

TARGET_PROMPT = """[TASK:research_target]
次の事実だけを使い、比較表の対象「{target}」の特徴を書いてください（報告書の節の本文）。

# 調査のテーマ
{theme}

# 比べる項目
{items}

# 事実（先頭の F1 などが事実の番号、[S1] などが出典の番号。S は社内資料、W は外部）
{facts}

# 書き方
- 2〜5 文。項目ごとの値と、ほかの対象と比べたときに目立つ点を書く。見出しは付けない
- 各文の末尾に、根拠にした事実の出典番号を [S1] や [W1] のように付ける（複数可）
- 出典番号に続けて、その文で使った事実の番号を {{F3}} のように付ける（複数可。例: 〜でした。[S1]{{F3}}{{F5}}）
- 事実に無いことは書かない。同じ項目で値が食い違う事実があれば両方を書き、その文の頭に〔食い違い〕を付ける"""

PERIOD_PROMPT = """[TASK:research_period]
次の出来事だけを使い、年表の時期「{label}」の流れを書いてください（報告書の節の本文）。

# 調査のテーマ
{theme}

# この時期の出来事（日付順。先頭の F1 などが出来事の番号、末尾の [S1] などが出典の番号）
{events}

# 書き方
- 1〜3 文。出来事のつながり（原因・対応・結果）が分かるように書く。見出しは付けない
- 各文の末尾に、根拠にした出来事の出典番号を [S1] や [W1] のように付ける（複数可）
- 出典番号に続けて、その文で使った出来事の番号を {{F3}} のように付ける（複数可。例: 〜でした。[S1]{{F3}}）
- 出来事に無いことは書かない。（推定）の付いた日付は推定と分かるように書く"""

SUMMARY_COMPARE = """[TASK:research_compare_summary]
次の比較表と対象ごとの節を読み、報告書の冒頭に置く「違いの要旨」を書いてください。

# テーマ
{theme}

# 比較表（〔食い違い〕は資料によって値が違うマス、「資料に記載なし」は資料に無いマス）
{table}

# 対象ごとの節
{sections}

# 書き方
- 3〜5 文。対象どうしの主な違いと共通点を先に書く。見出しは付けない
- 各文の末尾に、表や節に付いている出典番号を [S1] や [W1] のように残す
- 節の文の末尾の事実の番号 {{F3}} も、その文を使った文に残す
- 表と節に無いことは書かない。資料に記載の無いマスは推測しない"""

SUMMARY_TIMELINE = """[TASK:research_timeline_summary]
次の年表の時期ごとの流れを読み、報告書の冒頭に置く要旨を書いてください。

# テーマ
{theme}

# 時期ごとの流れ
{sections}

# 書き方
- 3〜5 文。全体の流れ（始まり・転機・いまの状況）が分かるように書く。見出しは付けない
- 各文の末尾に、節に付いている出典番号を [S1] や [W1] のように残す
- 節の文の末尾の事実の番号 {{F3}} も、その文を使った文に残す
- 節に書かれていないことは書かない"""

GENERIC_ITEMS = ["概要", "特徴", "数値・実績", "体制・関係者", "課題"]
GENERIC_EVENTS = [("出来事", "{t}で起きた主な出来事はいつ何か？"), ("決定・合意", "{t}について、いつ何が決まったか？"),
                  ("対応・対策", "{t}への対応・対策はいつ行われたか？"), ("予定", "{t}の今後の予定はいつか？")]
EVENT_SUGGEST = ["不具合・事故", "対策", "決定事項", "契約・提携", "発売・出荷", "会議・審査", "予定"]


# ---------------------------------------------------------------- 文字の正規化

def nfkc(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    return s.replace("〜", "~").replace("−", "-").replace("–", "-").replace("—", "-").replace("‐", "-")


def _loose(s: str) -> str:
    return re.sub(r"[\s・、。,.()（）「」『』\"'_\-/]", "", nfkc(s)).lower()


def match_name(name: str, names: list[str]) -> str | None:
    """LLM が返した対象・項目の名前を、計画の一覧の名前に合わせる（表記の揺れ・片方を含む場合も）。"""
    n = _loose(name)
    if not n:
        return None
    for x in names:
        if _loose(x) == n:
            return x
    hits = [x for x in names if _loose(x) and (_loose(x) in n or n in _loose(x))]
    return max(hits, key=lambda x: len(_loose(x))) if len(hits) >= 1 else None


def _num(x: str) -> str:
    try:
        f = float(x)
    except ValueError:
        return x
    return (f"{f:.6f}".rstrip("0").rstrip(".")) or "0"


def value_key(value: str) -> str:
    """値が同じかを比べる鍵: 全角半角・空白・桁区切り（1,200 → 1200）・数値の書き方（80.0 → 80）の違いを無視する。
    単位や「最大」「約」などの言葉は残す（違う値として扱う）。"""
    s = nfkc(value).lower()
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", s)
    s = re.sub(r"\s+", "", s).strip("。.、,")
    s = s.replace("℃", "°c")
    return re.sub(r"\d+(?:\.\d+)?", lambda m: _num(m.group(0)), s)


def _cell_text(s: str) -> str:
    return re.sub(r"\s+", " ", (s or "").replace("|", "｜")).strip()


# ---------------------------------------------------------------- 比較表

def build_cells(targets: list[str], items: list[str], facts: list[dict], key_of) -> dict:
    """マス（項目 → 対象 → {values: [{value, keys}], conflict}）を事実から組む。key_of(f) は出典の単位。"""
    cells = {it: {t: {"values": [], "conflict": False} for t in targets} for it in items}
    groups: dict[tuple, dict] = {}
    for f in facts:
        d = f.get("data") or {}
        t, it, v = d.get("target"), d.get("item"), str(d.get("value") or "").strip()
        if t not in targets or it not in items or not v:
            continue
        g = groups.get((it, t, value_key(v)))
        if g is None:
            g = groups[(it, t, value_key(v))] = {"value": v, "keys": []}
            cells[it][t]["values"].append(g)
        k = key_of(f)
        if k not in g["keys"]:
            g["keys"].append(k)
    for it in items:
        for t in targets:
            cells[it][t]["conflict"] = len(cells[it][t]["values"]) > 1
    return cells


def cell_markdown(cell: dict, ref_of) -> str:
    vals = cell["values"]
    if not vals:
        return EMPTY_CELL
    parts = [_cell_text(v["value"]) + "".join(f" [{ref_of(k)}]" for k in v["keys"] if ref_of(k)) for v in vals]
    return (CONFLICT if cell["conflict"] else "") + " ／ ".join(parts)


def table_markdown(targets: list[str], items: list[str], cells: dict, ref_of) -> str:
    head = "| 項目 | " + " | ".join(_cell_text(t) for t in targets) + " |"
    rule = "|" + "---|" * (len(targets) + 1)
    rows = [f"| {_cell_text(it)} | " + " | ".join(cell_markdown(cells[it][t], ref_of) for t in targets) + " |"
            for it in items]
    return "\n".join([head, rule] + rows)


def parse_table(text: str) -> list[list[str]]:
    """節の本文の Markdown の表を行の並びにする（区切り行は除く）。人が手直しした表も読む。"""
    rows = []
    for line in (text or "").split("\n"):
        s = line.strip()
        if not s.startswith("|"):
            if rows:
                break
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c) and any(cells):
            continue
        rows.append(cells)
    return rows


def empty_notes(targets: list[str], items: list[str], cells: dict) -> list[str]:
    """資料で分からなかったこと: 空のマスと、空の多い項目（計画で外すことを勧める）。"""
    out = []
    for it in items:
        empty = [t for t in targets if not cells[it][t]["values"]]
        if not empty:
            continue
        if len(empty) == len(targets):
            out.append(f"「{it}」: どの対象も資料に記載がありませんでした")
        else:
            out.append(f"「{it}」: {'・'.join(empty)} は資料に記載がありませんでした")
    many = [it for it in items if sum(1 for t in targets if not cells[it][t]["values"]) * 2 > len(targets)]
    if many:
        out.append("空のマスの多い項目: " + "・".join(f"「{x}」" for x in many)
                   + "。追調査で資料を足すか、計画で外すことも検討してください")
    return out


# ---------------------------------------------------------------- 日付の読み取り

ERAS = {"令和": 2018, "平成": 1988, "昭和": 1925}
_DAY = r"(?:\s*(\d{1,2})\s*(?:[~\-]\s*\d{1,2}\s*)?日)?"
_PATTERNS = [
    ("era", re.compile(r"(令和|平成|昭和)\s*(元|\d{1,2})\s*年(?:度)?(?:\s*(\d{1,2})\s*月" + _DAY + ")?")),
    ("ymd", re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年(?:度)?(?:\s*(\d{1,2})\s*月" + _DAY + ")?")),
    ("iso", re.compile(r"(?<![\d.])((?:19|20)\d{2})[-/.](\d{1,2})(?:[-/.](\d{1,2}))?(?![\d])")),
    ("md", re.compile(r"(?<![\d])(\d{1,2})\s*月" + _DAY)),
    ("slash", re.compile(r"(?<![\d/.])(\d{1,2})/(\d{1,2})(?![\d/])")),
]


def _mk(y, m, d, text: str, pos: int) -> dict | None:
    y = int(y) if y else None
    m = int(m) if m else None
    d = int(d) if d else None
    if y is not None and not 1900 <= y <= 2100:
        return None
    if m is not None and not 1 <= m <= 12:
        return None
    if d is not None and not 1 <= d <= 31:
        return None
    if y is None and m is None:
        return None
    return {"y": y, "m": m, "d": d if m else None, "prec": "day" if (m and d) else "month" if m else "year",
            "text": text.strip(), "pos": pos}


def find_dates(text: str) -> list[dict]:
    """文の中の日付をすべて読む（書かれた順）。年の無い日付は y=None（後で文書の日付から補う）。"""
    s = nfkc(text)
    taken: list[tuple[int, int]] = []
    out = []
    for kind, pat in _PATTERNS:
        for m in pat.finditer(s):
            a, b = m.span()
            if any(a < y and x < b for x, y in taken):
                continue
            g = m.groups()
            if kind == "era":
                n = 1 if g[1] == "元" else int(g[1])
                dt = _mk(ERAS[g[0]] + n, g[2], g[3], m.group(0), a)
            elif kind in ("ymd", "iso"):
                dt = _mk(g[0], g[1], g[2], m.group(0), a)
            elif kind == "md":
                dt = _mk(None, g[0], g[1], m.group(0), a)
            else:
                dt = _mk(None, g[0], g[1], m.group(0), a)
            if dt:
                taken.append((a, b))
                out.append(dt)
    return sorted(out, key=lambda d: d["pos"])


def parse_date(text: str) -> dict | None:
    xs = find_dates(text)
    return xs[0] if xs else None


def ref_date(*texts: str) -> tuple[int, int | None] | None:
    """文書の日付（年を補うため）: 渡した文（題名・冒頭など）の中の、年の書かれた最初の日付。"""
    for t in texts:
        for d in find_dates(t or ""):
            if d["y"]:
                return d["y"], d["m"]
    return None


def date_label(d: dict) -> str:
    if not d or not d.get("y"):
        return "（日付不明）"
    if d["prec"] == "day":
        return f"{d['y']} 年 {d['m']} 月 {d['d']} 日"
    if d["prec"] == "month":
        return f"{d['y']} 年 {d['m']} 月"
    return f"{d['y']} 年"


def date_sort(d: dict) -> tuple:
    return (d.get("y") or 0, d.get("m") or 0, d.get("d") or 0)


def same_date(a: dict, b: dict) -> bool:
    """同じ日付か（細かい方が粗い方に含まれれば同じとみなす: 2026 年 8 月 と 2026 年 8 月 3 日）。"""
    if a["y"] != b["y"]:
        return False
    if a.get("m") and b.get("m") and a["m"] != b["m"]:
        return False
    return not (a.get("d") and b.get("d") and a["d"] != b["d"])


def pick_date(quote: str, llm_date: str, chunk_text: str, ref: tuple | None) -> dict | None:
    """出来事の日付をプログラムで読む: 引用（本文にあると確かめた文）の中の日付を先に、無ければ LLM の示した
    日付が段落の本文にあるときだけ使う。年が無ければ文書の日付で補い、推定（inferred）の印を付ける。"""
    in_quote = find_dates(quote)
    said = parse_date(llm_date or "")
    pick = None
    if in_quote:
        pick = next((d for d in in_quote if said and d.get("m") == said.get("m")
                     and (d.get("d") == said.get("d") or not said.get("d"))), in_quote[0])
    elif said:
        pick = next((d for d in find_dates(chunk_text) if d.get("m") == said.get("m") and d.get("d") == said.get("d")
                     and (d.get("y") == said.get("y") or not d.get("y"))), None)
    if not pick:
        return None
    pick = dict(pick, inferred=False)
    pick.pop("pos", None)
    if not pick["y"]:
        if not ref:
            return None
        pick.update(y=ref[0], inferred=True)
    return pick


# ---------------------------------------------------------------- 年表

def _grams(text: str) -> set[str]:
    s = re.sub(r"[\s、。,.・「」『』()（）:：]", "", nfkc(text)).lower()
    return {s[i:i + 2] for i in range(len(s) - 1)} or ({s} if s else set())


def _strip_dates(text: str) -> str:
    s = nfkc(text)
    for d in sorted(find_dates(s), key=lambda d: -d["pos"]):
        s = s[:d["pos"]] + s[d["pos"] + len(d["text"]):]
    return s


def similarity(a: str, b: str) -> float:
    ga, gb = _grams(_strip_dates(a)), _grams(_strip_dates(b))
    return len(ga & gb) / max(1, len(ga | gb))


def _numbers(text: str) -> set[str]:
    return {_num(x) for x in re.findall(r"\d+(?:\.\d+)?", _strip_dates(text).replace(",", ""))}


def build_events(facts: list[dict], key_of) -> tuple[list[dict], list[dict]]:
    """出来事の並び（日付順）と、日付を読めなかった事実。同じ日付で文の似た出来事は 1 つにまとめ（出典を並べる）、
    文がほぼ同じで日付の違う出来事（別の資料・数値も同じ）は両方に〔食い違い〕の印を付ける。"""
    events: list[dict] = []
    undated: list[dict] = []
    dated = []
    for f in facts:
        d = (f.get("data") or {}).get("date")
        if not d or not d.get("y"):
            undated.append(f)
        else:
            dated.append((d, f))
    dated.sort(key=lambda x: (date_sort(x[0]), x[1].get("round", 0)))
    for d, f in dated:
        text = f["claim"]
        hit = next((e for e in events if same_date(e["date"], d) and similarity(e["text"], text) >= 0.5), None)
        k = key_of(f)
        orig = (f.get("data") or {}).get("date_text") or d.get("text") or ""
        if hit:
            if k not in hit["keys"]:
                hit["keys"].append(k)
            hit["fact_ids"].append(f["id"])
            hit["docs"].add(f["doc_id"])
            if orig and orig not in hit["orig"]:
                hit["orig"].append(orig)
            finer = {"year": 0, "month": 1, "day": 2}
            if finer[d["prec"]] > finer[hit["date"]["prec"]] or (hit["inferred"] and not d.get("inferred")):
                hit["date"] = d
            hit["inferred"] = hit["inferred"] and bool(d.get("inferred"))
            continue
        events.append({"date": d, "text": text, "keys": [k], "docs": {f["doc_id"]}, "orig": [orig] if orig else [],
                       "inferred": bool(d.get("inferred")), "conflict": False, "conflict_with": [],
                       "fact_ids": [f["id"]]})
    for i, a in enumerate(events):
        for b in events[i + 1:]:
            if same_date(a["date"], b["date"]) or not (a["docs"] - b["docs"] or b["docs"] - a["docs"]):
                continue
            if similarity(a["text"], b["text"]) >= 0.75 and _numbers(a["text"]) == _numbers(b["text"]):
                a["conflict"] = b["conflict"] = True
                a["conflict_with"].append(date_label(b["date"]))
                b["conflict_with"].append(date_label(a["date"]))
    events.sort(key=lambda e: date_sort(e["date"]))
    return events, undated


_GRAN = ["month", "quarter", "half", "year", "decade"]


def _bucket(d: dict, gran: str) -> tuple:
    y, m = d["y"], d.get("m")
    if gran == "decade":
        return ("decade", y // 10 * 10)
    if gran == "year" or not m:
        return ("year", y)
    if gran == "half":
        return ("half", y, (m - 1) // 6)
    if gran == "quarter":
        return ("quarter", y, (m - 1) // 3)
    return ("month", y, m)


def bucket_label(b: tuple) -> str:
    if b[0] == "decade":
        return f"{b[1]} 年代"
    if b[0] == "year":
        return f"{b[1]} 年"
    if b[0] == "half":
        return f"{b[1]} 年 {b[2] * 6 + 1}〜{b[2] * 6 + 6} 月"
    if b[0] == "quarter":
        return f"{b[1]} 年 {b[2] * 3 + 1}〜{b[2] * 3 + 3} 月"
    return f"{b[1]} 年 {b[2]} 月"


def bucket_key(b: tuple) -> str:
    return "p-" + "-".join(str(x) for x in b)


def _bucket_sort(b: tuple) -> tuple:
    if b[0] == "decade":
        return (b[1], 0)
    if b[0] == "year":
        return (b[1], 0)
    if b[0] == "half":
        return (b[1], 1 + b[2] * 6)
    if b[0] == "quarter":
        return (b[1], 1 + b[2] * 3)
    return (b[1], b[2])


def group_periods(events: list[dict], max_periods: int = PERIODS_MAX) -> list[dict]:
    """出来事を時期にまとめる: 1 年以内なら月ごと、超えれば四半期ごと。時期が max_periods を超えれば
    半期 → 年 → 10 年と粗くする（年だけの日付は年の時期に入れる）。"""
    if not events:
        return []
    months = [e["date"]["y"] * 12 + (e["date"].get("m") or 1) for e in events]
    start = 0 if max(months) - min(months) < 12 else 1
    max_periods = max(1, max_periods)
    for gran in _GRAN[start:]:
        buckets: dict[tuple, list[dict]] = {}
        for e in events:
            buckets.setdefault(_bucket(e["date"], gran), []).append(e)
        if len(buckets) <= max_periods or gran == "decade":
            break
    out = []
    for b in sorted(buckets, key=_bucket_sort):
        out.append({"key": bucket_key(b), "label": bucket_label(b), "events": buckets[b]})
    return out


def in_period(d: dict, start: dict | None, end: dict | None) -> bool:
    k = date_sort(d)
    if start and k < (start["y"], start.get("m") or 0, start.get("d") or 0):
        return False
    if end and k > (end["y"], end.get("m") or 12, end.get("d") or 31):
        return False
    return True


def period_bounds(period: dict) -> tuple[dict | None, dict | None]:
    """計画の期間（「2026 年 7 月」〜「12 月」）を読む。終わりに年が無ければ始めの年で補う。"""
    p = period or {}
    a = parse_date(str(p.get("from") or ""))
    b = parse_date(str(p.get("to") or ""))
    if a and not a["y"]:
        a = None
    if b and not b["y"]:
        b = dict(b, y=a["y"]) if a else None
    return a, b


def event_line(e: dict, ref_of) -> str:
    refs = "".join(f"[{ref_of(k)}]" for k in e["keys"] if ref_of(k))
    return f"{date_label(e['date'])}{INFERRED if e['inferred'] else ''}: {e['text'].rstrip('。')}。{refs}"


def timeline_markdown(events: list[dict], ref_of) -> str:
    rows = ["| 日付 | 出来事 | 資料での書き方 |", "|---|---|---|"]
    for e in events:
        refs = "".join(f" [{ref_of(k)}]" for k in e["keys"] if ref_of(k))
        text = (CONFLICT if e["conflict"] else "") + _cell_text(e["text"].rstrip("。") + "。") + refs
        rows.append(f"| {date_label(e['date'])}{INFERRED if e['inferred'] else ''} | {text} | "
                    f"{_cell_text('・'.join(e['orig']))} |")
    return "\n".join(rows)

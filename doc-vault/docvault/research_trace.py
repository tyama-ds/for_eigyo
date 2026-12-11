"""調査の報告書の根拠マップと人の確かめ（v0.18.0）。LLM は使わない（保存したデータから組む）。

- 文 → 使った事実: 節を書くとき、LLM に文の終わりへ使った事実の番号 {F3} を付けさせ、コードで読み取って本文から消し、
  節の links（文の印 → 事実の id）に残す（版の本文と一緒に残るので、版ごとにたどれる）。番号の無い文（人の手直し・
  v0.17 までの報告書・LLM が付けなかった文）は、文の出典番号と同じ出典の事実のうち、文と字の重なる事実を出す（how="ref"）。
- 節ごとの確かさ: 出典の数（社内・外部）・食い違い・推定・人が確かめた事実・誤りの事実。
- 人の確かめ: 確かめで落ちた事実を [使う]（checked_by・checked_at）、事実に [誤り]（wrong・wrong_by・wrong_at）。
  どちらも取り消せる。誤りの事実は、執筆・書き直しの材料から外す。
- 書き出し: 人が確かめた事実・誤りの事実を使った文に脚注（Word）・注（Excel・Markdown）を付ける。
"""
from __future__ import annotations

import getpass
import hashlib
import re
import time

from . import db

# 執筆・書き直しのプロンプトに足す決まり（事実の番号）
FACT_RULE = ("- 出典番号に続けて、その文で使った事実の番号を {F3} のように付ける（複数可。例: 〜でした。[S1]{F3}{F5}）。"
             "番号は事実の一覧の先頭の F の番号")
EVENT_RULE = ("- 出典番号に続けて、その文で使った出来事の番号を {F3} のように付ける（複数可。例: 〜でした。[S1]{F3}）。"
              "番号は出来事の一覧の先頭の F の番号")
KEEP_RULE = "- 文の末尾の事実の番号 {F3} も、使った文に残す"

_FTOKEN = r"[\[{｛（(]\s*F\s*\d+(?:\s*[,、，]\s*F?\s*\d+)*\s*[\]}｝）)]"
_FNUM = re.compile(r"\s?" + _FTOKEN)
_TAIL = rf"(?:\s*(?:\[[SW]\d+\]|\[\[k:[^\]]+\]\]|{_FTOKEN}|〔出典なし〕))*"
_SENT = re.compile(rf"[^。！？!?\n]*[。！？!?]+{_TAIL}|[^。！？!?\n]+")
_LEAD = re.compile(r"^\s*(?:(?:[-*・●]|\d+[.)．])\s+)?")
_REF = re.compile(r"\[([SW]\d+)\]")
_MARKS = re.compile(rf"\[[SW]\d+\]|\[\[k:[^\]]+\]\]|{_FTOKEN}|〔[^〕]{{1,8}}〕")
_NORM = re.compile(r"[\s「」『』\"'“”‘’（）()、。，．,.・:：;；!！?？\-*●]")
TEXT_KINDS = ("summary", "aspect", "period")
START, MID, END = "", "", ""       # 画面で文を囲む印（本文には入れない）


# ---------------------------------------------------------------- 事実の番号

class FactNums:
    """プロンプトで事実に振る番号（F1, F2…）。1 つの番号が複数の事実（まとめた出来事）を指すこともある。"""

    def __init__(self) -> None:
        self.ids: list[list[str]] = []
        self.of: dict[tuple, int] = {}

    def num(self, ids) -> int:
        key = (ids,) if isinstance(ids, str) else tuple(dict.fromkeys(ids))
        if key not in self.of:
            self.ids.append(list(key))
            self.of[key] = len(self.ids)
        return self.of[key]

    def get(self, n: int) -> list[str]:
        return self.ids[n - 1] if 1 <= n <= len(self.ids) else []

    def tag(self, ids) -> str:
        return f"F{self.num(ids)}"


def norm(s: str) -> str:
    import unicodedata
    return _NORM.sub("", unicodedata.normalize("NFKC", s or "")).lower()


def sig(sentence: str) -> str:
    """文の印: 出典番号・事実の番号・〔…〕の印・空白・句読点を除いた文の要約（手直しで変わらない文は同じ印）。"""
    t = norm(_MARKS.sub("", sentence or ""))
    return hashlib.sha1(t.encode("utf-8")).hexdigest()[:12] if len(t) >= 2 else ""


def _skip_line(line: str) -> bool:
    s = line.strip()
    return not s or s.startswith(("#", "|", ">"))


def take_links(text: str, fn: FactNums | None) -> tuple[str, dict[str, list[str]]]:
    """LLM の本文から事実の番号 {F3} を読み取って消す。戻り値: (番号を消した本文, 文の印 → 事実の id)。"""
    links: dict[str, list[str]] = {}
    out = []
    for line in (text or "").split("\n"):
        if not _FNUM.search(line):
            out.append(line)
            continue
        if _skip_line(line):
            out.append(_FNUM.sub("", line).rstrip())
            continue
        lead = _LEAD.match(line).group(0)
        parts = []
        for m in _SENT.finditer(line[len(lead):]):
            seg = m.group(0)
            nums = [int(n) for t in _FNUM.findall(seg) for n in re.findall(r"\d+", t)]
            clean = _FNUM.sub("", seg)
            ids = list(dict.fromkeys(i for n in nums for i in (fn.get(n) if fn else [])))
            k = sig(clean)
            if ids and k:
                links[k] = list(dict.fromkeys(links.get(k, []) + ids))
            parts.append(clean)
        out.append((lead + "".join(parts)).rstrip())
    return "\n".join(out), links


def with_nums(text: str, links: dict, fn: FactNums, keep=lambda ids: True) -> str:
    """節の本文に、残した links から事実の番号 {F3} を付け直す（要旨・書き直しのプロンプトに渡す）。
    keep(ids) が偽の文（誤りの事実を使った文）は除く。"""
    out = []
    for line in (text or "").split("\n"):
        if _skip_line(line):
            out.append(line)
            continue
        lead = _LEAD.match(line).group(0)
        parts = []
        for m in _SENT.finditer(line[len(lead):]):
            seg = m.group(0)
            ids = (links or {}).get(sig(seg)) or []
            if not keep(ids):
                continue
            parts.append(seg.rstrip() + "".join(f"{{{fn.tag(i)}}}" for i in ids) if ids else seg)
        if parts:
            out.append(lead + "".join(parts))
    return "\n".join(out)


def prune(x: dict) -> None:
    """節の links を、いまの本文と戻す前の文にある文だけにする。"""
    links = x.get("links") or {}
    if not links:
        return
    keep = {sig(s) for t in (x.get("text"), x.get("original")) for s in _sentences(t or "")}
    x["links"] = {k: v for k, v in links.items() if k in keep}


def merge(x: dict, links: dict) -> None:
    x["links"] = {**(x.get("links") or {}), **(links or {})}
    prune(x)


def _sentences(text: str) -> list[str]:
    out = []
    for line in (text or "").split("\n"):
        if _skip_line(line):
            continue
        lead = _LEAD.match(line).group(0)
        out += [m.group(0) for m in _SENT.finditer(line[len(lead):]) if sig(m.group(0))]
    return out


def split(text: str) -> tuple[list[str], str]:
    """節の本文を文に分ける。戻り値: (文の並び, 文を印で囲んだ本文（画面用）)。"""
    sents: list[str] = []
    out = []
    for line in (text or "").split("\n"):
        if _skip_line(line):
            out.append(line)
            continue
        lead = _LEAD.match(line).group(0)
        parts = [lead]
        for m in _SENT.finditer(line[len(lead):]):
            seg = m.group(0)
            if not sig(seg):
                parts.append(seg)
                continue
            core = seg.strip()
            a = seg.index(core[0]) if core else 0
            parts.append(f"{seg[:a]}{START}{len(sents)}{MID}{core}{END}{seg[a + len(core):]}")
            sents.append(seg.strip())
        out.append("".join(parts))
    return sents, "\n".join(out)


# ---------------------------------------------------------------- 文 → 事実（番号の無い文は出典から）

def _grams(s: str) -> set[str]:
    t = norm(_MARKS.sub("", s or ""))
    return {t[i:i + 2] for i in range(len(t) - 1)}


def _overlap(sent: set[str], f: dict) -> float:
    g = _grams(f.get("claim") or "") | _grams(((f.get("data") or {}).get("value")) or "")
    return len(sent & g) / max(1, len(g))


def guess(sentence: str, key_of_ref: dict[str, str], pool: list[dict], key_of, prefer: set[str]) -> list[str]:
    """番号の無い文: 文の出典番号と同じ出典の事実のうち、文と字がよく重なる事実（無ければ出典ごとに最もよく重なる 1 件）。"""
    keys = [key_of_ref[r] for r in dict.fromkeys(_REF.findall(sentence)) if r in key_of_ref]
    if not keys:
        return []
    g = _grams(sentence)
    out = []
    for k in keys:
        cand = [f for f in pool if key_of(f) == k]
        if not cand:
            continue
        scored = sorted(((_overlap(g, f) + (0.05 if f["id"] in prefer else 0), f) for f in cand),
                        key=lambda x: -x[0])
        hit = [f["id"] for s, f in scored if s >= 0.35]
        out += hit or [scored[0][1]["id"]]
    return list(dict.fromkeys(out))


def now() -> float:
    return time.time()


def who(by: str = "") -> str:
    """確かめた人の名前（画面で入れた名前。無ければこの PC のログイン名）。"""
    by = re.sub(r"\s+", " ", str(by or "")).strip()[:40]
    if by:
        return by
    try:
        name = getpass.getuser()
    except Exception:  # noqa: BLE001 - 名前が取れない環境もある
        name = ""
    return f"{name}（この PC）" if name else "この PC の利用者"


def fmt_day(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(t))) if t else ""


def excerpt(quote: str, text: str, width: int = 0) -> dict:
    """引用に最もよく重なる、段落の本文の一部（落ちた事実を人が見比べる）。戻り値: {text, start, end, cut_head, cut_tail}。"""
    text = text or ""
    q = norm(quote)
    width = width or max(80, min(400, len(quote) + 80))
    if len(text) <= width:
        return {"text": text, "head": False, "tail": False}
    qg = {q[i:i + 2] for i in range(len(q) - 1)}
    best, at = -1.0, 0
    for i in range(0, max(1, len(text) - width + 1), 8):
        t = norm(text[i:i + width])
        s = len(qg & {t[j:j + 2] for j in range(len(t) - 1)})
        if s > best:
            best, at = s, i
    return {"text": text[at:at + width], "head": at > 0, "tail": at + width < len(text)}


def fact_marks(f: dict) -> dict:
    return {"adopted": bool(f.get("checked_at")), "checked_by": f.get("checked_by") or "",
            "checked_at": float(f.get("checked_at") or 0), "wrong": bool(f.get("wrong")),
            "wrong_by": f.get("wrong_by") or "", "wrong_at": float(f.get("wrong_at") or 0)}


def set_marks(fid: str, **cols) -> None:
    sets = ", ".join(f"{k}=?" for k in cols)
    db.write(f"UPDATE research_facts SET {sets} WHERE id=?", (*cols.values(), fid))


# ---------------------------------------------------------------- 節ごと: 文の事実・確かさ

def _pool(r: dict, x: dict, usable: list[dict]) -> list[dict]:
    """節の事実（番号の無い文で、同じ出典の事実が複数あるときに、この節の事実を先に選ぶ）。"""
    if x["kind"] == "aspect":
        if r.get("form") == "compare":
            name = x.get("target") or x["heading"]
            return [f for f in usable if (f.get("data") or {}).get("target") == name]
        return [f for f in usable if f["aspect"] == x.get("aspect")]
    if x["kind"] == "period":
        ids = {i for row in x.get("rows") or [] for i in row.get("ids") or []}
        return [f for f in usable if f["id"] in ids]
    return []


def _table_cells(text: str) -> tuple[list[str], list[list[str]]]:
    from . import research_forms as forms
    rows = forms.parse_table(text)
    return (rows[0], rows[1:]) if rows else ([], [])


def _cell_ids(r: dict, x: dict, head: list[str], row: list[str], j: int, usable: list[dict],
              key_of_ref: dict[str, str]) -> list[str]:
    """表のマス・年表の行の事実: 比較表は対象と項目と出典が合う事実、年表は行の出典の事実のうち文の重なる事実。"""
    from .research import fact_key
    cell = row[j] if j < len(row) else ""
    keys = {key_of_ref[x_] for x_ in _REF.findall(cell) if x_ in key_of_ref}
    if not keys:
        return []
    if x["kind"] == "table":
        target, item = (head[j] if j < len(head) else ""), row[0]
        return [f["id"] for f in usable if fact_key(f) in keys and (f.get("data") or {}).get("target") == target
                and (f.get("data") or {}).get("item") == item]
    return guess(cell, key_of_ref, [f for f in usable if (f.get("data") or {}).get("date")], fact_key, set())


def _trust(x: dict, used: list[str], by_id: dict, hows: list[str]) -> dict:
    from .research import CONFLICT, _cited
    from .research_forms import INFERRED
    refs = _cited(x.get("text") or "")
    text = x.get("text") or ""
    est = text.count(INFERRED)
    if x["kind"] == "period":
        est = max(est, sum(1 for row in x.get("rows") or [] if row.get("inferred")))
    fs = [by_id[i] for i in used if i in by_id]
    return {"facts": used, "sources": len(refs), "internal": sum(1 for x_ in refs if x_[0] == "S"),
            "external": sum(1 for x_ in refs if x_[0] == "W"), "conflicts": text.count(CONFLICT), "estimates": est,
            "checked": sum(1 for f in fs if f.get("checked_at")), "wrong": sum(1 for f in fs if f.get("wrong")),
            "wrong_ids": [f["id"] for f in fs if f.get("wrong")],
            "how": ("llm" if hows and all(h == "llm" for h in hows) else
                    "ref" if hows and not any(h == "llm" for h in hows) else "mixed" if hows else "")}


def annotate(r: dict, facts: list[dict]) -> dict[str, dict]:
    """節ごとに: 文の並び（使った事実・たどり方・誤りの事実を使ったか）・文を印で囲んだ本文・確かさ。
    r の節は書き換えない（戻り値は 節の key → {sents, marked, trust}）。"""
    from .research import fact_key
    by_id = {f["id"]: f for f in facts}
    usable = [f for f in facts if f["verified"] and not f.get("excluded")]
    key_of_ref = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in r.get("sources") or []}
    out: dict[str, dict] = {}
    for x in (r.get("body") or {}).get("sections") or []:
        text = x.get("text") or ""
        if x["kind"] in TEXT_KINDS:
            prefer = {f["id"] for f in _pool(r, x, usable)}
            sents, marked = split(text)
            links = x.get("links") or {}
            info = []
            for s in sents:
                ids = [i for i in links.get(sig(s)) or [] if i in by_id]
                how = "llm"
                if not ids:
                    ids = guess(s, key_of_ref, usable, fact_key, prefer)
                    how = "ref" if ids else "none"
                info.append({"facts": ids, "how": how, "wrong": any(by_id[i].get("wrong") for i in ids),
                             "checked": any(by_id[i].get("checked_at") for i in ids)})
            used = list(dict.fromkeys(i for s in info for i in s["facts"]))
            hows = [s["how"] for s in info if s["how"] != "none"]
        elif x["kind"] in ("table", "timeline"):
            head, rows = _table_cells(text)
            info, marked, hows = [], "", []
            cols = range(1, len(head)) if x["kind"] == "table" else [1]
            used = list(dict.fromkeys(i for row in rows for j in cols
                                      for i in _cell_ids(r, x, head, row, j, usable, key_of_ref)))
        else:
            continue
        out[x["key"]] = {"sents": info, "marked": marked, "trust": _trust(x, used, by_id, hows)}
    return out


def attach(r: dict, facts: list[dict]) -> dict:
    """画面に返す報告書の節に、文の並び・印で囲んだ本文・確かさを付ける（保存はしない）。"""
    ann = annotate(r, facts)
    for x in (r.get("body") or {}).get("sections") or []:
        a = ann.get(x["key"])
        if a:
            x.update(sents=a["sents"], marked=a["marked"], trust=a["trust"])
        x.pop("links", None)            # 画面には要らない（文ごとのつながりは sents で返す）
    return r


def without_wrong(x: dict, a: dict) -> str:
    """誤りの事実を使った文を除いた節の本文（書き直しのプロンプトに渡す）。"""
    if not a or not a.get("sents"):
        return x.get("text") or ""
    def repl(m):
        return "" if a["sents"][int(m.group(1))]["wrong"] else m.group(2)
    text = re.sub(START + r"(\d+)" + MID + "(.*?)" + END, repl, a["marked"])
    lines = [ln.rstrip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln.strip(" \t-・*●0123456789.)．")).strip()


# ---------------------------------------------------------------- 文から根拠へ（画面の右の欄）

def _place(f: dict, src: dict, ch: dict, ext: dict) -> dict:
    """事実の出どころ: 文書・箇所・ページと、引用が段落のどこにあるか（前・引用・後）。"""
    web = f.get("origin") == "web"
    e = ext.get(f["doc_id"]) or {}
    body = (ch or {}).get("text") or ""
    q = f.get("quote") or ""
    i = body.find(q) if q else -1
    if i >= 0:
        a, b = max(0, i - 90), min(len(body), i + len(q) + 90)
        around = {"before": ("…" if a else "") + body[a:i], "hit": q, "after": body[i + len(q):b] + ("…" if b < len(body) else ""),
                  "found": True}
    else:
        ex = excerpt(q, body)
        around = {"before": ("…" if ex["head"] else "") + ex["text"] + ("…" if ex["tail"] else ""), "hit": "", "after": "",
                  "found": False}
    return {"kind": "web" if web else "chunk", "doc_id": f["doc_id"], "chunk_id": f["chunk_id"],
            "doc_title": (ch or {}).get("doc_title") or src.get("doc_title") or e.get("title") or "（削除された文書）",
            "locator": (ch or {}).get("locator") or "", "page": (ch or {}).get("page"),
            "folder": src.get("folder") or "", "url": src.get("url") or e.get("final_url") or e.get("url") or "",
            "site": src.get("site") or e.get("site") or "", "site_type": src.get("site_type") or "",
            "site_type_label": src.get("site_type_label") or "", "fetched": src.get("fetched") or "",
            "file": bool(src.get("file")), "around": around, "deleted": not ch}


def fact_views(r: dict, facts: list[dict]) -> list[dict]:
    from . import websearch
    from .research import fact_key
    from .retrieval import load_chunks
    src = {(s.get("key") or s.get("chunk_id")): s for s in r.get("sources") or []}
    chunks = load_chunks(list({f["chunk_id"] for f in facts}))
    ext = websearch.external_docs({f["doc_id"] for f in facts if f.get("origin") == "web"})
    from . import research_ledger as ledger
    lx = ledger.for_research(r["id"], facts) if r.get("id") else {}
    out = []
    for f in facts:
        s = src.get(fact_key(f)) or {}
        out.append({"id": f["id"], "claim": f["claim"], "quote": f["quote"], "aspect": f["aspect"],
                    "origin": f.get("origin") or "vault", "verified": bool(f["verified"]),
                    "excluded": bool(f.get("excluded")), "data": f.get("data") or {}, "ref": s.get("ref", ""),
                    **fact_marks(f), "ledger": lx.get(f["id"]) or {},
                    "place": _place(f, s, chunks.get(f["chunk_id"]), ext)})
    return out


def trace_of(rid: str, key: str, n: int | None = None, cell: tuple[int, int] | None = None,
             version: int | None = None) -> dict:
    """文（n）・表のマス（cell = 行, 列）・節（どちらも無し）から、使った事実・引用・文書の場所をたどる（LLM 0 回）。"""
    from . import research as R
    r = R.get(rid)
    if not r:
        raise LookupError("調査が見つかりません")
    r = R.ensure_body(r)
    if version and int(r.get("version") or 0) >= 2:
        r = R.version_view(r, int(version))
    facts = R.facts_of(rid, verified=None, excluded=None)
    by_id = {f["id"]: f for f in facts}
    x = next((y for y in (r["body"].get("sections") or []) if y["key"] == key), None)
    if not x:
        raise LookupError("節が見つかりません")
    a = annotate(r, facts).get(key)
    if not a:
        raise LookupError("この節には根拠の事実がありません")
    sentence = {}
    if n is not None:
        sents = split(x.get("text") or "")[0]
        if not (0 <= n < len(sents)) or n >= len(a["sents"]):
            raise LookupError("文が見つかりません")
        ids, how = a["sents"][n]["facts"], a["sents"][n]["how"]
        sentence = {"n": n, "text": sents[n], "how": how}
    elif cell is not None and x["kind"] in ("table", "timeline"):
        head, rows = _table_cells(x["text"])
        ri, j = cell
        if not (0 <= ri < len(rows)) or not (0 < j < len(head)):
            raise LookupError("マスが見つかりません")
        usable = [f for f in facts if f["verified"] and not f.get("excluded")]
        key_of_ref = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in r.get("sources") or []}
        ids = _cell_ids(r, x, head, rows[ri], j, usable, key_of_ref)
        label = f"{rows[ri][0]} × {head[j]}" if x["kind"] == "table" else rows[ri][0]
        sentence = {"cell": [ri, j], "label": label, "text": rows[ri][j] if j < len(rows[ri]) else "",
                    "how": "cell"}
    else:
        ids = a["trust"]["facts"]
        sentence = {"how": "section"}
    fs = unique_facts(ids, by_id)
    views = fact_views(r, fs)
    for v in views:
        v["same"] = len(twins(by_id[v["id"]], facts)) - 1
    return {"section": {"key": x["key"], "heading": x["heading"], "kind": x["kind"], "trust": a["trust"]},
            "sentence": sentence, "facts": views}


def unique_facts(ids: list[str], by_id: dict) -> list[dict]:
    """文の事実（観点の間で重なった同じ事実は 1 つにまとめる）。根拠をたどる欄と共有用の HTML で同じものを見せる。"""
    from .research import _dedupe_keys
    fs, seen = [], {}
    for f in (by_id[i] for i in ids if i in by_id):
        keys = _dedupe_keys(f)
        first = next((seen[k] for k in keys if k in seen), None)
        if first is None:
            fs.append(f)
            first = f["id"]
        for k in keys:
            seen.setdefault(k, first)
    return fs


def twins(f: dict, facts: list[dict]) -> list[dict]:
    """同じ事実（同じ段落の同じ引用、または同じ主張）。観点の間で重なって複数見つかったもの。f 自身を含む。"""
    from .research import _dedupe_keys
    keys = set(_dedupe_keys(f))
    return [g for g in facts if g["id"] == f["id"] or (g.get("verified") and keys & set(_dedupe_keys(g)))]


# ---------------------------------------------------------------- 人の確かめ

def check(rid: str, fid: str, action: str, by: str = "") -> dict:
    """adopt: 確かめで落ちた事実を人が確かめて使う（次に節を書き直すときから材料に入る）・unadopt: 取り消す・
    wrong: 誤りの印を付ける（文に黄色の印。材料から外す）・unwrong: 取り消す・
    keep: ほかの調査で付いた誤りの印を、この調査だけ切り離す（この調査では誤りではない）・unkeep: 取り消す。
    誰が・いつを残す。印は事実の台帳（v0.20.0）に付けるので、誤りはほかの調査の同じ事実にも伝わる。"""
    from . import research as R
    from . import research_ledger as ledger
    if action not in ("adopt", "unadopt", "wrong", "unwrong", "keep", "unkeep"):
        raise ValueError("操作が正しくありません")
    ledger.ready()
    with db._write_lock:
        r = R.get(rid)
        if not r:
            raise LookupError("調査が見つかりません")
        if r["status"] in R.ACTIVE:
            raise ValueError("調査の途中は確かめられません。終わってからお試しください")
        facts = R.facts_of(rid, verified=None, excluded=None)
        f = next((f for f in facts if f["id"] == fid), None)
        if not f:
            raise LookupError("事実が見つかりません")
        name, t = who(by), now()
        key = f.get("ledger") or ""
        m = ledger.mark(key)
        if action == "adopt":
            if f["verified"] and not f.get("checked_at"):
                raise ValueError("この事実は引用を確かめられた事実です（もう使っています）")
            if f.get("excluded"):
                raise ValueError("元の文書が範囲から無くなった事実は使えません")
            if f.get("checked_at"):
                return {"fact": f["id"], "changed": False}
            near = (f.get("data") or {}).get("near")
            if near and near.get("span"):      # 近い引用: 載せる引用は本文の言葉にする（LLM の言葉は near.llm に残る）
                set_marks(fid, quote=near["span"])
            set_marks(fid, verified=1, checked_by=name, checked_at=t)
            ledger.refresh_checked([key])
            ref = R.ensure_source(rid, f)          # 次の書き直しで引用できるように、出典の一覧に入れる
            text = f"{name} が、確かめで落ちた事実「{f['claim'][:40]}」を資料と見比べて使うことにしました（{ref}）"
            if m.get("checked_at") and m.get("checked_from") != rid:
                text += f"（ほかの調査で {m['checked_by']} が確かめた事実）"
        elif action == "unadopt":
            if not f.get("checked_at"):
                raise ValueError("人が確かめて使った事実ではありません")
            near = (f.get("data") or {}).get("near")
            if near and near.get("llm") and not near.get("used"):
                set_marks(fid, quote=near["llm"])
            set_marks(fid, verified=0, checked_by="", checked_at=0)
            ledger.refresh_checked([key])
            text = f"{name} が、事実「{f['claim'][:40]}」を使うのを取り消しました"
        elif action == "wrong":            # 観点の間で重なった同じ事実にも付ける（どれかが残ると材料に戻るため）
            if f.get("wrong"):
                return {"fact": f["id"], "changed": False}
            gs = twins(f, facts)
            for g in gs:
                set_marks(g["id"], wrong=1, wrong_by=name, wrong_at=t)
            ledger.set_wrong(rid, gs, name, t, f["claim"])
            n = _others(rid, gs)
            text = f"{name} が、事実「{f['claim'][:40]}」に誤りの印を付けました" + \
                (f"（同じ事実を使うほかの調査 {n} 件にも伝わります）" if n else "")
        elif action == "unwrong":          # どの調査から外しても、すべての調査で外れる
            if not f.get("wrong") and not m.get("wrong"):
                return {"fact": f["id"], "changed": False}
            gs = twins(f, facts)
            for g in gs:
                if g.get("wrong"):
                    set_marks(g["id"], wrong=0, wrong_by="", wrong_at=0)
            keys = {g.get("ledger") for g in gs} | {key}
            n = _others(rid, gs)
            ledger.clear_wrong(keys)
            text = f"{name} が、事実「{f['claim'][:40]}」の誤りの印を外しました" + \
                (f"（同じ事実を使うほかの調査 {n} 件でも外れます）" if n else "")
        elif action == "keep":             # この調査では誤りではない（ほかの調査で付いた印だけ切り離せる）
            if not m.get("wrong") or m.get("wrong_from") == rid:
                raise ValueError("ほかの調査で誤りと印を付けた事実ではありません（この調査の印は「誤りを外す」で外します）")
            gs = twins(f, facts)
            ledger.skip(rid, {g.get("ledger") for g in gs if ledger.is_wrong(g.get("ledger") or "")} | {key}, name, t)
            text = f"{name} が、ほかの調査で誤りと印の付いた事実「{f['claim'][:40]}」を、この調査では誤りではないとしました"
        else:
            if key not in ledger.skipped(rid):
                return {"fact": f["id"], "changed": False}
            gs = twins(f, facts)
            ledger.unskip(rid, {g.get("ledger") for g in gs} | {key})
            text = f"{name} が、事実「{f['claim'][:40]}」を「この調査では誤りではない」とするのを取り消しました"
    R.log(rid, "人の確かめ", text)
    return {"fact": fid, "changed": True, "by": name, "at": t}


def _others(rid: str, facts: list[dict]) -> int:
    """同じ事実（台帳の鍵）を持つ、ほかの調査の数。"""
    keys = sorted({f.get("ledger") for f in facts if f.get("ledger")})
    if not keys:
        return 0
    row = db.one(f"SELECT COUNT(DISTINCT research_id) AS n FROM research_facts WHERE research_id!=? AND ledger IN "
                 f"({','.join('?' * len(keys))})", (rid, *keys))
    return int(row["n"]) if row else 0


# ---------------------------------------------------------------- 書き出しの脚注・注

def note_of(fs: list[dict]) -> str:
    parts = []
    for f in fs:
        if f.get("wrong"):
            parts.append(f"誤りの印: 事実「{f['claim'][:60]}」は {f.get('wrong_by') or '人'} が {fmt_day(f.get('wrong_at'))} に"
                         "誤りと印を付けました（この文は書き直しが必要です）")
        elif f.get("checked_at"):
            parts.append(f"人が確かめた事実: 「{f['claim'][:60]}」は、引用を本文で機械的に確かめられなかったため、"
                         f"{f.get('checked_by') or '人'} が {fmt_day(f.get('checked_at'))} に資料と見比べて確かめて使いました")
    return "。".join(dict.fromkeys(parts))


def footnoted(r: dict, facts: list[dict], mark) -> list[dict]:
    """書き出し用の節の写し: 人が確かめた事実・誤りの事実を使った文（表のマス）の後ろに mark(注の文) の印を入れる。"""
    ann = annotate(r, facts)
    by_id = {f["id"]: f for f in facts}
    usable = [f for f in facts if f["verified"] and not f.get("excluded")]
    key_of_ref = {s["ref"]: (s.get("key") or s.get("chunk_id")) for s in r.get("sources") or []}
    out = []
    for x in (r.get("body") or {}).get("sections") or []:
        y = dict(x)
        a = ann.get(x["key"]) or {}
        if x["kind"] in TEXT_KINDS and a.get("sents"):
            def repl(m, a=a):
                note = note_of([by_id[i] for i in a["sents"][int(m.group(1))]["facts"] if i in by_id])
                return m.group(2) + (mark(note) if note else "")
            y["text"] = re.sub(START + r"(\d+)" + MID + "(.*?)" + END, repl, a["marked"])
        elif x["kind"] in ("table", "timeline") and a.get("trust", {}).get("facts"):
            head, rows = _table_cells(x["text"])
            lines, i = [], 0
            for line in (x["text"] or "").split("\n"):
                s = line.strip()
                cells = [c.strip() for c in s.strip("|").split("|")] if s.startswith("|") else None
                if cells is None or cells == head or all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c):
                    lines.append(line)
                    continue
                row = rows[i] if i < len(rows) else cells
                i += 1
                cols = range(1, len(head)) if x["kind"] == "table" else [1]
                for j in cols:
                    note = note_of([by_id[k] for k in _cell_ids(r, x, head, row, j, usable, key_of_ref) if k in by_id])
                    if note and j < len(cells):
                        cells[j] = cells[j] + mark(note)
                lines.append("| " + " | ".join(cells) + " |")
            y["text"] = "\n".join(lines)
        out.append(y)
    return out

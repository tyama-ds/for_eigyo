"""出典の読み取り（プログラムだけ。LLM 0 回）。

- 文献一覧（「参考文献」「出典」などの見出しの後ろ、または番号つきで URL・DOI を持つ行）
- 本文の引用の印（[3]・[1, 2]・[4-6]・※2・注3）と、本文に直接書かれた URL
- 文献ごとの URL・DOI・arXiv の番号・題名（「」や "" で囲まれた部分）

番号の対応（本文の [7] が文献一覧に無い）は、ここで外へ通信せずに分かる。
"""
from __future__ import annotations

import re
import unicodedata

HEAD_RE = re.compile(r"^\s*(?:\d+[\.．]?\s*)?(参考文献|引用文献|参考資料|参照文献|出典一覧|出典|脚注|注釈|references?|"
                     r"bibliography|sources?|works cited)\s*[:：]?\s*$", re.I)
ENTRY_RE = re.compile(r"^\s*(?:\[(\d{1,3})\]|［(\d{1,3})］|\((\d{1,3})\)|（(\d{1,3})）|(\d{1,3})[\.\)．）]\s|"
                      r"※\s?(\d{1,3})|注\s?(\d{1,3})[\.:：)）\s])\s*")
CITE_RE = re.compile(r"[\[［]\s?(\d{1,3}(?:\s?[,、，\-–〜~]\s?\d{1,3})*)\s?[\]］]|※\s?(\d{1,3})|[（(]注\s?(\d{1,3})[)）]")
URL_RE = re.compile(r"https?://[^\s<>\"'「」『』（）　、。]+")
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s<>\"'「」、。]+)", re.I)
ARXIV_RE = re.compile(r"arxiv\s?[:：]\s?(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
TITLE_RE = re.compile(r"[「『“\"]([^」』”\"]{6,200})[」』”\"]")


def clean_url(url: str) -> str:
    while url:
        last = url[-1]
        if last in ".,;:!?]}>'\"、。）］」』" or (last == ")" and url.count("(") < url.count(")")):
            url = url[:-1]
        else:
            break
    return url


def find_urls(text: str) -> list[dict]:
    out = []
    for m in URL_RE.finditer(text or ""):
        url = clean_url(m.group(0))
        if len(url) > 12:
            out.append({"url": url, "start": m.start(), "end": m.start() + len(url)})
    return out


def _nums(spec: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,、，]", unicodedata.normalize("NFKC", spec)):
        m = re.match(r"\s*(\d{1,3})\s*[\-–〜~]\s*(\d{1,3})\s*$", part)
        if m and 0 < int(m.group(2)) - int(m.group(1)) <= 20:
            out += range(int(m.group(1)), int(m.group(2)) + 1)
        elif part.strip().isdigit():
            out.append(int(part))
    return out


def find_cites(text: str) -> list[dict]:
    """本文の引用の印。{nums, start, end}。"""
    out = []
    for m in CITE_RE.finditer(text or ""):
        nums = _nums(m.group(1)) if m.group(1) else [int(m.group(2) or m.group(3))]
        if nums:
            out.append({"nums": nums, "start": m.start(), "end": m.end()})
    return out


def _entry(num: int | None, text: str, page: int, start: int) -> dict:
    text = re.sub(r"\s+", " ", text).strip()
    joined = re.sub(r"(https?://\S+?)\s(?=[\w\-./%?=&#]+(?:\s|$))", r"\1", text) if "http" in text else text
    urls = [u["url"] for u in find_urls(joined)]
    doi = DOI_RE.search(text)
    arxiv = ARXIV_RE.search(text)
    title = TITLE_RE.search(text)
    return {"num": num, "text": text[:600], "page": page, "start": start, "urls": urls[:3],
            "doi": clean_url(doi.group(1)) if doi else "", "arxiv": arxiv.group(1) if arxiv else "",
            "title": title.group(1).strip() if title else ""}


def parse(pages: list[dict]) -> dict:
    """{refs, cites, urls, has_list}。

    refs  … 文献一覧の 1 件ずつ（id・num・text・urls・doi・arxiv・title・page・start・end）
    cites … 本文の引用の印（page・nums・start・end）。文献一覧の中の印は含めない
    urls  … 文献一覧の外に直接書かれた URL（page・url・start・end）
    """
    refs, cites, urls = [], [], []
    in_list = False
    for p in pages:
        text, pos = p["text"], 0
        spans: list[tuple[int, int]] = []          # このページで文献一覧に当たる範囲
        cur = None
        for line in text.split("\n"):
            start, end = pos, pos + len(line)
            pos = end + 1
            if HEAD_RE.match(unicodedata.normalize("NFKC", line)):
                in_list, cur = True, None
                spans.append((start, end))
                continue
            m = ENTRY_RE.match(line)
            has_link = bool(URL_RE.search(line) or DOI_RE.search(line) or ARXIV_RE.search(line))
            if m and (in_list or has_link):
                num = int(next(g for g in m.groups() if g))
                cur = {"num": num, "text": line[m.end():], "page": p["page"], "start": start, "end": end}
                refs.append(cur)
                spans.append((start, end))
            elif in_list and line.strip() and cur is not None and cur["page"] == p["page"] \
                    and len(cur["text"]) < 500:
                cur["text"] += " " + line.strip()      # 折り返した続きの行
                cur["end"] = end
                spans.append((start, end))
            elif in_list and line.strip() and has_link:
                cur = {"num": None, "text": line, "page": p["page"], "start": start, "end": end}   # 番号の無い一覧
                refs.append(cur)
                spans.append((start, end))
            elif not line.strip():
                cur = None
            elif in_list and cur is None and len(line.strip()) > 80 and not has_link:
                in_list = False                        # 一覧の後ろに本文が続いた
        inside = lambda a: any(s <= a < e for s, e in spans)  # noqa: E731
        for c in find_cites(text):
            if not inside(c["start"]):
                cites.append({"page": p["page"], **c})
        for u in find_urls(text):
            if not inside(u["start"]):
                urls.append({"page": p["page"], **u})
    out = []
    for i, r in enumerate(refs, 1):
        e = _entry(r["num"], r["text"], r["page"], r["start"])
        e.update(id=f"R{i}", end=r["end"])
        out.append(e)
    return {"refs": out, "cites": cites, "urls": urls, "has_list": bool(out)}


def missing_numbers(parsed: dict) -> list[dict]:
    """本文で引用しているのに文献一覧に無い番号（一覧があるときだけ）。指摘の形で返す。"""
    if not parsed["has_list"]:
        return []
    have = {r["num"] for r in parsed["refs"] if r["num"] is not None}
    if not have:
        return []
    out = []
    for c in parsed["cites"]:
        lost = [n for n in c["nums"] if n not in have]
        if lost:
            label = "・".join(f"[{n}]" for n in lost)
            out.append({"check": "B", "kind": "cite_missing", "verdict": "nosource", "page": c["page"],
                        "start": c["start"], "end": c["end"], "quote": label,
                        "reason": f"本文で引用している {label} が、文献一覧にありません（一覧は {min(have)}〜{max(have)} の {len(have)} 件）",
                        "detail": {"nums": lost}})
    return out


def uncited(parsed: dict) -> list[dict]:
    """文献一覧にあるのに本文で一度も引用されていない文献。"""
    used = {n for c in parsed["cites"] for n in c["nums"]}
    return [r for r in parsed["refs"] if r["num"] is not None and r["num"] not in used] if used else []

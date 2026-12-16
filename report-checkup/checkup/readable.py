"""HTML から読める本文を取り出す（Doc Vault の websearch.py から写したもの。標準ライブラリだけ）。

readable(data, charset) -> {title, text, lang, published, links, refresh}
  links   … ページ内のリンク（href と文字）。ダウンロードの入口を探すのに使う
  refresh … <meta http-equiv="refresh"> の行き先（あれば）
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

from .extract import decode_text

MAX_TEXT = 400_000

_SKIP_TAGS = {"script", "style", "noscript", "template", "svg", "nav", "footer", "aside", "form", "button",
              "iframe", "select", "canvas", "object", "dialog"}
_VOID = {"br", "img", "meta", "link", "input", "hr", "area", "base", "col", "embed", "source", "track", "wbr",
         "param"}
_BLOCK = {"p", "div", "section", "article", "main", "table", "tr", "ul", "ol", "dl", "dt", "dd", "blockquote",
          "pre", "figure", "figcaption", "address", "header", "caption"}
_NOISE = re.compile(r"(^|[\s_-])(nav|navi|navbar|menu|breadcrumbs?|footer|sidebar|side-bar|cookie|banner|share|"
                    r"sns|social|related|recommend|ranking|advert|ads?|pankuzu|gnav|global-nav|header-nav)($|[\s_-])",
                    re.I)


class _Readable(HTMLParser):
    """ページの本文（見出し・段落・箇条書き・表）を Markdown にする。ナビ・広告・フッターは捨てる。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta: dict[str, str] = {}
        self.title = ""
        self.lang = ""
        self.parts: list[str] = []          # 全体
        self.main_parts: list[str] = []     # <main> / <article> の中
        self._skip: list[str] = []
        self._main = 0
        self._in_title = False
        self._time = ""

    def _emit(self, s: str) -> None:
        self.parts.append(s)
        if self._main:
            self.main_parts.append(s)

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "html" and a.get("lang"):
            self.lang = a["lang"][:10]
        if tag == "meta":
            key = (a.get("property") or a.get("name") or a.get("itemprop") or "").lower()
            if key and a.get("content") and key not in self.meta:
                self.meta[key] = a["content"][:300]
            return
        if tag == "time" and a.get("datetime") and not self._time:
            self._time = a["datetime"][:40]
        if tag in _VOID:
            if tag == "br":
                self._emit("\n")
            return
        noisy = tag in _SKIP_TAGS or (tag == "header" and not self._main) or a.get("role") in (
            "navigation", "banner", "contentinfo", "complementary") or a.get("aria-hidden") == "true" or \
            _NOISE.search(f"{a.get('class', '')} {a.get('id', '')}") is not None
        if self._skip or noisy:
            self._skip.append(tag)
            return
        if tag == "title":
            self._in_title = True
        elif tag in ("main", "article"):
            self._main += 1
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            self._emit("\n\n" + "#" * min(3, int(tag[1])) + " ")
        elif tag == "li":
            self._emit("\n- ")
        elif tag in ("td", "th"):
            self._emit(" | ")
        elif tag in _BLOCK:
            self._emit("\n\n")

    def handle_endtag(self, tag):
        if self._skip:
            if tag in self._skip:
                while self._skip and self._skip.pop() != tag:
                    pass
            return
        if tag == "title":
            self._in_title = False
        elif tag in ("main", "article"):
            self._main = max(0, self._main - 1)
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6") or tag in _BLOCK:
            self._emit("\n\n")

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip:
            return
        self._emit(data)


def _tidy(parts: list[str]) -> str:
    text = "".join(parts)
    lines = []
    for line in text.split("\n"):
        line = re.sub(r"[ \t　]+", " ", line).strip()
        line = re.sub(r"^(\|\s*)+|(\s*\|)+$", "", line).strip()
        if line in ("-", "#", "##", "###"):
            continue
        lines.append(line)
    text = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _clean(s) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(s or ""))).strip()


def decode(data: bytes, charset: str = "") -> str:
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", data[:4096], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else ""
    if charset:
        try:
            return data.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    return decode_text(data)


class _Links(HTMLParser):
    """リンク（href・文字）と meta refresh を集める。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[dict] = []
        self.refresh = ""
        self.scripts = 0
        self._href = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "a" and a.get("href"):
            self._href, self._text = a["href"].strip(), []
        elif tag == "script":
            self.scripts += 1
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh" and not self.refresh:
            m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", a.get("content", ""), re.I)
            if m:
                self.refresh = m.group(1).strip()

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.links.append({"href": self._href, "text": _clean(" ".join(self._text))[:200]})
            self._href = None


def links(text: str) -> dict:
    """{links: [{href, text}], refresh, scripts}。壊れた HTML は読めたところまで。"""
    p = _Links()
    try:
        p.feed(text)
        p.close()
    except Exception:  # noqa: BLE001
        pass
    return {"links": p.links, "refresh": p.refresh, "scripts": p.scripts}


def readable(data: bytes, charset: str = "") -> dict:
    """HTML → {title, text, lang, published, links, refresh, scripts}。"""
    src = decode(data, charset)
    p = _Readable()
    try:
        p.feed(src)
        p.close()
    except Exception:  # noqa: BLE001 - 壊れた HTML は読めたところまで
        pass
    main = _tidy(p.main_parts)
    text = main if len(main) >= 300 else _tidy(p.parts)
    meta = p.meta
    extra = links(src)
    return {"title": _clean(meta.get("og:title") or p.title)[:200], "lang": p.lang,
            "published": str(meta.get("article:published_time") or meta.get("date") or p._time or "")[:40],
            "text": text[:MAX_TEXT], **extra}

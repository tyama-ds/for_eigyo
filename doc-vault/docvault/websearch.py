"""外部の事実（調査の第 2 段 2-2）: Web の検索・ページの取得・外部資料フォルダへの保存・検索語の見張り。

外へ出るのは検索語と、ページを取るための URL だけ。社内文書の本文・引用・事実は外へ出さない。

  検索語 ─▶ 見張り（社外秘の文書にしか出ない語を含む検索語は送らない）─▶ 検索（DuckDuckGo / SearXNG）
        ─▶ ページの取得（URL）─▶ 読める本文にする ─▶ 「外部資料」フォルダに公開の文書として保存
        ─▶ （調査が）段落を選んで事実と引用を抜き出し、引用をページの本文で確かめる

- 検索とページの取得に LLM は使わない。設定（調査 › 外部の事実）で入れたときだけ動く（最初は切ってある）
- 通信は設定のプロキシに従う（空なら環境変数、無ければ Windows のシステムのプロキシ）
- 社内のアドレス（127.0.0.1・10.x・192.168.x・ドットの無いホスト名など）のページは取らない
  （検索結果やリダイレクトから Doc Vault 自身や社内のサーバーを読み、公開の文書として保存しないため）
- 同じ URL は取り直さない（保存した文書を使う）。保存したページは相談でも使える
- 保存したページは取り込みの LLM（要約・グラフ抽出）を使わず、埋め込みと語の共起グラフだけを作る
"""
from __future__ import annotations

import hashlib
import html
import ipaddress
import json
import re
import socket
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from html.parser import HTMLParser

from . import db

FOLDER = "外部資料"
ENGINES = ("duckduckgo", "searxng")
SITE_TYPES = {"gov": "官公庁", "standards": "規格団体", "company": "企業の公式", "news": "報道",
              "other": "その他（個人など）"}
USER_AGENT = "Mozilla/5.0 (compatible; DocVault-research/0.14)"
DDG_HTML_URL = "https://html.duckduckgo.com/html/"
USE_DDGS = True               # ddgs（Deep Research Tool と同じ検索ライブラリ）が入っていれば使う
ALLOW_PRIVATE = False         # テスト用: 社内のアドレスのページも取る
SEARCH_TIMEOUT = 20.0
FETCH_TIMEOUT = 20.0
MAX_BYTES = 5 * 1024 * 1024
MAX_TEXT = 200_000
MAX_URLS = 10                 # 依頼で渡せる URL の数
# 検索語の見張りで「社外秘の語」としない種別（一般の語が多く、止めると検索できなくなる）
GENERIC_TYPES = {"技術", "工程", "材料", "規格・法令", "指標", "概念", "語", "日付・イベント", "場所"}


class WebError(Exception):
    """検索・取得できない（画面と報告書に出す日本語の理由）。"""


class WebDisabled(WebError):
    """設定で Web を切ってある。"""


# ---------------------------------------------------------------- 設定

def settings(cfg: dict) -> dict:
    """設定（調査 › 外部の事実）。古い設定ファイルでも既定値で埋める。"""
    from .config import DEFAULT_CONFIG
    base = dict(DEFAULT_CONFIG["research"]["web"])
    base.update((cfg.get("research") or {}).get("web") or {})
    return base


def enabled(cfg: dict) -> bool:
    return bool(settings(cfg).get("enabled"))


def _require(cfg: dict) -> dict:
    wc = settings(cfg)
    if not wc.get("enabled"):
        raise WebDisabled("Web 検索は設定で切ってあります（設定 › 調査 › 外部の事実）")
    return wc


# ---------------------------------------------------------------- 通信

def _blocked_host(host: str) -> str:
    """社内のアドレスなら理由（取らない）。名前を引けなければ社外とみなす（プロキシが引く）。"""
    host = (host or "").strip("[]").lower().rstrip(".")
    if not host:
        return "ホスト名がありません"
    if ALLOW_PRIVATE:
        return ""
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".intra", ".corp",
                                             ".home", ".intranet")):
        return "社内のアドレスです"
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        if "." not in host:
            return "社内のアドレスです（ドットの無いホスト名）"
        try:
            ips = [ipaddress.ip_address(x[4][0].split("%")[0]) for x in socket.getaddrinfo(host, None)[:8]]
        except (socket.gaierror, UnicodeError, OSError):
            return ""
    for ip in ips:
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast \
                or ip.is_unspecified:
            return "社内のアドレスです"
    return ""


def check_url(url: str) -> str:
    """取ってよい URL なら正規化して返す。だめなら WebError。"""
    url = str(url or "").strip()
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise WebError(f"http:// か https:// の URL ではありません: {url[:80]}")
    why = _blocked_host(p.hostname)
    if why:
        raise WebError(f"{why}。社内のページは取りません（社内の資料は取り込みから入れてください）: {p.hostname}")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    """リダイレクト先も社内のアドレスなら止める。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _opener(wc: dict, *, direct: bool = False) -> urllib.request.OpenerDirector:
    from .llm import trust_context
    if direct or not wc.get("use_proxy", True):
        proxy = urllib.request.ProxyHandler({})
    elif wc.get("proxy_url"):
        proxy = urllib.request.ProxyHandler({"http": wc["proxy_url"], "https": wc["proxy_url"]})
    else:
        proxy = urllib.request.ProxyHandler()       # 環境変数、無ければ Windows のシステムのプロキシ
    return urllib.request.build_opener(proxy, urllib.request.HTTPSHandler(context=trust_context()),
                                       _SafeRedirect())


def _proxy_url(wc: dict) -> str | None:
    from .llm import system_proxy
    if not wc.get("use_proxy", True):
        return None
    return wc.get("proxy_url") or system_proxy() or None


def _net_error(e: Exception, what: str) -> WebError:
    if isinstance(e, WebError):
        return e
    if isinstance(e, urllib.error.HTTPError):
        e.close()
        hint = ""
        if e.code in (403, 407):
            hint = "（プロキシか検索サイトに断られました。設定のプロキシを確かめてください）"
        elif e.code in (202, 429):
            hint = "（検索サイトが一時的に断っています。しばらくしてからお試しください）"
        return WebError(f"{what}: HTTP {e.code}{hint}")
    if isinstance(e, urllib.error.URLError):
        return WebError(f"{what}: 接続できません（{e.reason}）。プロキシの設定を確かめてください")
    if isinstance(e, (socket.timeout, TimeoutError)):
        return WebError(f"{what}: 時間切れ")
    return WebError(f"{what}: {e}")


# ---------------------------------------------------------------- 検索

def search(cfg: dict, query: str, n: int = 8) -> list[dict]:
    """検索語 1 つで検索する。[{url, title, snippet}]。設定で切ってあれば WebDisabled。"""
    wc = _require(cfg)
    query = re.sub(r"\s+", " ", str(query or "")).strip()[:200]
    if not query:
        return []
    engine = wc.get("engine") if wc.get("engine") in ENGINES else "duckduckgo"
    rows = _searxng(wc, query, n) if engine == "searxng" else _duckduckgo(wc, query, n)
    out, seen = [], set()
    for r in rows:
        url = str(r.get("url") or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        if host.endswith("duckduckgo.com"):              # 広告などの中継
            continue
        seen.add(url)
        out.append({"url": url, "title": _clean(r.get("title"))[:200], "snippet": _clean(r.get("snippet"))[:300]})
        if len(out) >= n:
            break
    return out


def _clean(s) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", str(s or "")))).strip()


def _searxng(wc: dict, query: str, n: int) -> list[dict]:
    base = str(wc.get("searxng_url") or "").strip().rstrip("/")
    if not base:
        raise WebError("SearXNG の URL が未設定です（設定 › 調査 › 外部の事実）")
    url = base + "/search?" + urllib.parse.urlencode({"q": query, "format": "json", "language": "ja",
                                                      "safesearch": 0})
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with _opener(wc, direct=bool(wc.get("searxng_direct", True))).open(req, timeout=SEARCH_TIMEOUT) as res:
            data = json.loads(res.read(MAX_BYTES).decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as e:
        if e.code == 403:
            e.close()
            raise WebError("SearXNG に断られました（SearXNG の設定 search.formats に json を入れてください）") from e
        raise _net_error(e, "SearXNG で検索できません") from e
    except ValueError as e:
        raise WebError("SearXNG の答えを読めません（JSON ではありません）") from e
    except Exception as e:  # noqa: BLE001 - 通信の失敗は理由にして返す
        raise _net_error(e, "SearXNG で検索できません") from e
    return [{"url": r.get("url"), "title": r.get("title"), "snippet": r.get("content")}
            for r in (data.get("results") or [])[:n * 2] if isinstance(r, dict)]


def _ddgs_class():
    if not USE_DDGS:
        return None
    try:
        from ddgs import DDGS
        return DDGS
    except ImportError:
        try:
            from duckduckgo_search import DDGS
            return DDGS
        except ImportError:
            return None


def _duckduckgo(wc: dict, query: str, n: int) -> list[dict]:
    """ddgs が入っていればそれ（Deep Research Tool と同じ）、無ければ DuckDuckGo の HTML 版を読む。"""
    ddgs = _ddgs_class()
    first: Exception | None = None
    if ddgs is not None:
        try:
            rows = ddgs(proxy=_proxy_url(wc), timeout=int(SEARCH_TIMEOUT)).text(
                query, region="jp-jp", safesearch="moderate", max_results=n)
            return [{"url": r.get("href") or r.get("url"), "title": r.get("title"), "snippet": r.get("body")}
                    for r in rows or []]
        except Exception as e:  # noqa: BLE001 - HTML 版で試す
            first = e
    data = urllib.parse.urlencode({"q": query, "kl": "jp-jp"}).encode()
    req = urllib.request.Request(DDG_HTML_URL, data=data, method="POST",
                                 headers={"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.5",
                                          "Content-Type": "application/x-www-form-urlencoded"})
    try:
        with _opener(wc).open(req, timeout=SEARCH_TIMEOUT) as res:
            if res.status == 202:
                raise WebError("DuckDuckGo で検索できません: 一時的に断られました（しばらくしてからお試しください）")
            body = res.read(MAX_BYTES).decode("utf-8", errors="replace")
    except Exception as e:  # noqa: BLE001
        err = _net_error(e, "DuckDuckGo で検索できません")
        if first is not None:
            err = WebError(f"{err}（ddgs: {first}）")
        raise err from e
    return parse_ddg_html(body)[:n * 2]


class _DDGParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows: list[dict] = []
        self._cur: dict | None = None
        self._field = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "a" and "result__a" in cls.split():
            self._cur = {"url": _ddg_target(a.get("href") or ""), "title": "", "snippet": ""}
            self.rows.append(self._cur)
            self._field = "title"
        elif tag in ("a", "div", "td") and "result__snippet" in cls.split() and self.rows:
            self._cur = self.rows[-1]
            self._field = "snippet"

    def handle_endtag(self, tag):
        if tag in ("a", "div", "td"):
            self._field = ""

    def handle_data(self, data):
        if self._cur is not None and self._field:
            self._cur[self._field] += data


def _ddg_target(href: str) -> str:
    """DuckDuckGo の中継リンク（//duckduckgo.com/l/?uddg=…）から行き先の URL を取り出す。"""
    if href.startswith("//"):
        href = "https:" + href
    p = urllib.parse.urlsplit(href)
    if p.hostname and p.hostname.endswith("duckduckgo.com"):
        target = urllib.parse.parse_qs(p.query).get("uddg")
        return target[0] if target else ""
    return href


def parse_ddg_html(body: str) -> list[dict]:
    parser = _DDGParser()
    parser.feed(body)
    return [r for r in parser.rows if r["url"]]


# ---------------------------------------------------------------- ページの取得と本文

def fetch(cfg: dict, url: str) -> dict:
    """ページを取る。{url, final_url, ctype, data, charset}。設定で切ってあれば WebDisabled。"""
    wc = _require(cfg)
    url = check_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.5",
                                               "Accept": "text/html,application/xhtml+xml,application/pdf,"
                                                         "text/plain;q=0.8,*/*;q=0.5"})
    try:
        with _opener(wc).open(req, timeout=FETCH_TIMEOUT) as res:
            ctype = (res.headers.get("Content-Type") or "").lower()
            data = res.read(MAX_BYTES + 1)
            final = res.geturl() or url
    except Exception as e:  # noqa: BLE001
        raise _net_error(e, "ページを取れません") from e
    if len(data) > MAX_BYTES:
        raise WebError(f"ページが大きすぎます（{MAX_BYTES // 1024 // 1024}MB まで）")
    kind = "pdf" if "pdf" in ctype or data[:5] == b"%PDF-" else \
        "html" if ("html" in ctype or re.search(rb"<html|<!doctype html", data[:2048], re.I)) else \
        "text" if ctype.startswith("text/") else ""
    if not kind:
        raise WebError(f"読めない形式です（{ctype.split(';')[0] or '不明'}）")
    m = re.search(r"charset=([\w\-]+)", ctype)
    return {"url": url, "final_url": final, "ctype": ctype, "kind": kind, "data": data,
            "charset": m.group(1) if m else ""}


def _decode(data: bytes, charset: str) -> str:
    from .extract import decode_text
    if not charset:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", data[:4096], re.I)
        charset = m.group(1).decode("ascii", "ignore") if m else ""
    if charset:
        try:
            return data.decode(charset)
        except (LookupError, UnicodeDecodeError):
            pass
    return decode_text(data)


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


def readable(data: bytes, charset: str = "") -> dict:
    """HTML → {title, site_name, description, published, lang, text}。"""
    p = _Readable()
    try:
        p.feed(_decode(data, charset))
        p.close()
    except Exception:  # noqa: BLE001 - 壊れた HTML は読めたところまで
        pass
    main = _tidy(p.main_parts)
    text = main if len(main) >= 300 else _tidy(p.parts)
    meta = p.meta
    title = _clean(meta.get("og:title") or p.title)[:200]
    published = meta.get("article:published_time") or meta.get("date") or meta.get("pubdate") \
        or meta.get("publishdate") or meta.get("dc.date.issued") or meta.get("datepublished") or p._time
    return {"title": title, "site_name": _clean(meta.get("og:site_name"))[:80],
            "description": _clean(meta.get("description") or meta.get("og:description"))[:300],
            "published": _date(published), "lang": p.lang, "og_type": meta.get("og:type", ""),
            "text": text[:MAX_TEXT]}


def _date(s: str) -> str:
    m = re.search(r"(\d{4})[-/年.](\d{1,2})[-/月.](\d{1,2})", s or "")
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


# ---------------------------------------------------------------- サイトの種類

_STANDARDS = ("iso.org", "iec.ch", "itu.int", "ieee.org", "astm.org", "ansi.org", "din.de", "bsigroup.com",
              "cen.eu", "cenelec.eu", "etsi.org", "jisc.go.jp", "jsa.or.jp", "w3.org", "ietf.org",
              "rfc-editor.org", "sae.org", "asme.org", "nist.gov", "ul.com", "ulse.org", "oiml.org", "ipc.org")
_GOV = (".go.jp", ".lg.jp", ".gov", ".mil", ".gov.uk", ".gouv.fr", ".gc.ca", ".gov.au", ".gov.cn", ".go.kr",
        ".gov.tw", ".gov.sg", ".gov.in", ".europa.eu", ".bund.de", ".admin.ch", "e-gov.go.jp")
_NEWS = ("nikkei.com", "asahi.com", "yomiuri.co.jp", "mainichi.jp", "sankei.com", "nhk.or.jp", "jiji.com",
         "kyodonews.jp", "tokyo-np.co.jp", "nikkan.co.jp", "newswitch.jp", "itmedia.co.jp", "impress.co.jp",
         "nikkeibp.co.jp", "toyokeizai.net", "diamond.jp", "president.jp", "bloomberg.co.jp", "bloomberg.com",
         "reuters.com", "apnews.com", "afpbb.com", "bbc.com", "bbc.co.uk", "cnn.com", "nytimes.com", "wsj.com",
         "ft.com", "theguardian.com", "washingtonpost.com", "economist.com", "cnbc.com", "forbes.com",
         "forbesjapan.com", "businessinsider.jp", "techcrunch.com", "theverge.com", "wired.com", "wired.jp",
         "news.yahoo.co.jp", "news.livedoor.com", "jp.reuters.com", "chunichi.co.jp", "nishinippon.co.jp",
         "hokkaido-np.co.jp", "kahoku.news", "47news.jp")
_PERSONAL = ("note.com", "ameblo.jp", "hatenablog.com", "hatenablog.jp", "hatena.ne.jp", "qiita.com", "zenn.dev",
             "medium.com", "blogspot.com", "wordpress.com", "livedoor.jp", "livedoor.blog", "fc2.com",
             "wikipedia.org", "youtube.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
             "linkedin.com", "reddit.com", "chiebukuro.yahoo.co.jp", "github.io", "seesaa.net", "goo.ne.jp",
             "nicovideo.jp", "tiktok.com", "quora.com", "stackexchange.com", "stackoverflow.com")


def _under(host: str, names) -> bool:
    return any(host == n.lstrip(".") or host.endswith("." + n.lstrip(".")) or
               (n.startswith(".") and host.endswith(n)) for n in names)


def site_type(url: str, page: dict | None = None) -> str:
    """URL の名前（ドメイン）と道筋から、官公庁・規格団体・企業の公式・報道・その他（個人など）に分ける。
    知らないドメインは、.co.jp か会社案内・製品・IR の道筋のときだけ企業の公式とし、ほかはその他にする。"""
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    path = urllib.parse.urlsplit(url).path.lower()
    if _under(host, _STANDARDS):
        return "standards"
    if _under(host, _GOV):
        return "gov"
    if _under(host, _NEWS):
        return "news"
    if _under(host, _PERSONAL):
        return "other"
    if host.endswith(".co.jp") or host == "prtimes.jp" or host.endswith(".prtimes.jp"):
        return "company"
    if host.endswith((".or.jp", ".ac.jp", ".ed.jp", ".edu", ".org", ".ne.jp")):
        return "other"
    if re.search(r"/(company|corporate|ir|investors?|news/?release|newsroom|products?)(/|$)", path):
        return "company"
    return "other"


def site_name(url: str, page: dict | None = None) -> str:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    name = (page or {}).get("site_name") or ""
    return name or re.sub(r"^www\.", "", host)


# ---------------------------------------------------------------- 外部資料フォルダへの保存

def ext_row(r) -> dict:
    d = dict(r)
    d["site_type_label"] = SITE_TYPES.get(d.get("site_type") or "other", SITE_TYPES["other"])
    d["fetched"] = time.strftime("%Y-%m-%d", time.localtime(float(d.get("fetched_at") or 0)))
    return d


def external_docs(doc_ids=None) -> dict[str, dict]:
    """外部資料（Web のページ・依頼で渡したファイル）として記録した文書 {doc_id: 記録}。"""
    if doc_ids is None:
        rows = db.query("SELECT * FROM external_docs")
    else:
        ids = list(dict.fromkeys(doc_ids))
        rows = []
        for i in range(0, len(ids), 400):
            part = ids[i:i + 400]
            rows += db.query(f"SELECT * FROM external_docs WHERE doc_id IN ({','.join('?' * len(part))})",
                             tuple(part))
    return {r["doc_id"]: ext_row(r) for r in rows}


def find_saved(url: str) -> dict | None:
    """同じ URL を保存済みなら、その記録（文書が消されていれば None）。"""
    for r in db.query("SELECT * FROM external_docs WHERE url=? OR final_url=? ORDER BY fetched_at DESC", (url, url)):
        doc = db.get_doc(r["doc_id"])
        if doc and doc["status"] == "ready" and doc["chars"]:
            return ext_row(r)
    return None


def _safe_name(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", s or "").strip("_.")[:60] or "page"


def save_page(got: dict) -> dict:
    """取ったページを「外部資料」フォルダに公開の文書として保存し、その場でテキスト抽出まで済ませる。
    戻り値は外部資料の記録（doc_id・URL・サイト・種類・取得日）。読めなければ WebError。"""
    from .indexer import INDEXER, ensure_folder
    url, final = got["url"], got.get("final_url") or got["url"]
    t = db.now()
    day = time.strftime("%Y-%m-%d", time.localtime(t))
    if got["kind"] == "pdf":
        page = {"title": "", "site_name": "", "published": "", "og_type": ""}
        ext, data = ".pdf", got["data"]
        title = urllib.parse.unquote(urllib.parse.urlsplit(final).path.rsplit("/", 1)[-1]) or "PDF"
    else:
        page = readable(got["data"], got.get("charset") or "") if got["kind"] == "html" else \
            {"title": "", "site_name": "", "published": "", "og_type": "", "description": "",
             "text": _decode(got["data"], got.get("charset") or "")[:MAX_TEXT]}
        if len(page["text"]) < 80:
            raise WebError("ページに本文がありません（画面を動かして表示するページは読めません）")
        title = page["title"] or site_name(final, page)
        typ = SITE_TYPES[site_type(final, page)]
        head = [f"# {title}", "", f"URL: {final}", f"サイト: {site_name(final, page)}（{typ}）",
                f"取得日: {day}" + (f"・公開日: {page['published']}" if page.get("published") else "")]
        ext, data = ".md", ("\n".join(head) + "\n\n" + page["text"] + "\n").encode("utf-8")
    stype = site_type(final, page)
    doc_id = db.new_id("d")
    name = _safe_name(title) + ext
    (db.files_dir() / f"{doc_id}{ext}").write_bytes(data)
    db.write("INSERT INTO documents(id,title,filename,ext,size,sha256,folder,tags,sensitivity,status,"
             "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
             (doc_id, title[:200], name, ext, len(data), hashlib.sha256(data).hexdigest(), FOLDER,
              json.dumps(["Web"], ensure_ascii=False), "public", "queued", t, t))
    ensure_folder(FOLDER)
    ok = INDEXER.extract_doc(doc_id)               # 調査がすぐ段落を読めるように、抽出はその場で
    doc = db.get_doc(doc_id)
    if not ok or not doc or doc["status"] != "ready":
        err = (doc or {}).get("error") or "テキストを取り出せませんでした"
        db.delete_doc_data(doc_id)
        (db.files_dir() / f"{doc_id}{ext}").unlink(missing_ok=True)
        raise WebError(f"ページを読めません: {err}")
    # 取り込みの LLM（要約・グラフ抽出）は使わない。埋め込みと語の共起グラフだけ作る
    INDEXER.enqueue(doc_id, ("embed", "graph"), {"graph_mode": "terms"})
    db.write("INSERT OR REPLACE INTO external_docs(doc_id,kind,url,final_url,title,site,site_type,published,"
             "fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
             (doc_id, "web", url, final, doc["title"][:200], site_name(final, page), stype,
              page.get("published") or "", t))
    return external_docs([doc_id])[doc_id]


def register_file(doc_id: str) -> dict | None:
    """依頼で渡したファイル（ほかのツールの調査結果など）を外部資料として記録する。"""
    doc = db.get_doc(doc_id)
    if not doc:
        return None
    have = external_docs([doc_id])
    if doc_id in have:
        return have[doc_id]
    db.write("INSERT OR REPLACE INTO external_docs(doc_id,kind,url,final_url,title,site,site_type,published,"
             "fetched_at) VALUES(?,?,?,?,?,?,?,?,?)",
             (doc_id, "file", "", "", doc["title"][:200], doc["filename"][:80], "other", "", doc["created_at"]))
    return external_docs([doc_id])[doc_id]


# ---------------------------------------------------------------- 検索語の見張り

def _n(s: str) -> str:
    return unicodedata.normalize("NFKC", s or "").lower().strip()


_terms_cache: dict = {"key": None, "value": None}
_terms_lock = threading.Lock()


def term_sets() -> tuple[dict[str, str], set[str]]:
    """(社外秘の文書にしか出ない語 {正規化した語: 表記}, 公開の文書に出る語の集まり)。
    グラフのエンティティ（取り込みで抜き出した固有名詞・型番など）と辞書の別名から求める。
    一般の語が多い種別（技術・工程・材料・規格・指標・概念など）は対象にしない。"""
    key = (db.revision(), int(time.time() // 60))
    with _terms_lock:
        if _terms_cache["key"] == key:
            return _terms_cache["value"]
    from . import entitydict
    rules = entitydict.load_rules()
    sens = {d["id"]: d["sensitivity"] for d in db.list_docs()}
    ents: dict[str, dict] = {}
    for r in db.query("SELECT entity_key,name,type,doc_id FROM entity_mentions WHERE reading_id IN "
                      "(SELECT id FROM readings WHERE active=1 AND stage='graph')"):
        if r["doc_id"] not in sens:
            continue
        k = rules.canon(r["entity_key"])
        if rules.excluded(r["entity_key"], k):
            continue
        e = ents.setdefault(k, {"names": set(), "types": Counter(), "public": False})
        e["names"].add(r["name"])
        e["types"][rules.map_type(r["type"])] += 1
        if sens[r["doc_id"]] == "public":
            e["public"] = True
    internal: dict[str, str] = {}
    public: set[str] = set()
    for k, e in ents.items():
        entry = rules.entries.get(k)
        names = set(e["names"])
        typ = rules.map_type(entry["type"]) if entry and entry.get("type") else \
            (e["types"].most_common(1)[0][0] if e["types"] else "")
        if entry:
            names.add(entry["name"])
            names.update(entry.get("aliases") or [])
        for nm in names:
            nn = _n(nm)
            if len(nn) < 2 or nn.isdigit():
                continue
            if e["public"]:
                public.add(nn)
            elif typ not in GENERIC_TYPES:
                internal.setdefault(nn, nm)
    for nn in list(internal):
        if nn in public:
            del internal[nn]
    value = (internal, public)
    with _terms_lock:
        _terms_cache.update(key=key, value=value)
    return value


def blocked_in(query: str, cfg: dict, sets=None) -> list[str]:
    """検索語に含まれる、社外秘の文書にしか出ない語（設定の「外へ出してよい語」は除く）。"""
    internal, public = sets or term_sets()
    q = _n(query)
    allow = {_n(x) for x in settings(cfg).get("allow_terms") or []}
    out = []
    for nn, shown in internal.items():
        if nn in q and nn not in allow and not any(nn in p and p in q for p in public if p != nn):
            out.append(shown)
    return sorted(set(out), key=lambda s: -len(s))[:5]


def guard(queries: list[str], cfg: dict) -> dict[str, list[str]]:
    """{検索語: 止める語の一覧}（止める語の無い検索語は空の一覧）。"""
    sets = term_sets()
    return {q: blocked_in(q, cfg, sets) for q in queries}


def fallback_query(theme: str, aspect: dict) -> str:
    """LLM が検索語を出さなかった観点: 観点の質問から作る（社内文書の中身は使わない）。"""
    q = re.sub(r"[？?。、「」『』（）()]", " ", aspect.get("question") or aspect.get("title") or theme)
    q = re.sub(r"(は|とは|について|を教えて|ですか|でしょうか|何か|どう|なに)(\s|$)", " ", q)
    return re.sub(r"\s+", " ", q).strip()[:80]


# ---------------------------------------------------------------- 接続の確かめ（設定画面）

def try_search(cfg: dict, query: str) -> dict:
    """設定画面の「試す」: 検索語 1 つで検索し、件数と上位の題名を返す（保存はしない）。"""
    t0 = time.time()
    try:
        rows = search(dict(cfg, research=dict(cfg.get("research") or {},
                                              web=dict(settings(cfg), enabled=True))), query, 5)
    except WebError as e:
        return {"ok": False, "error": str(e), "seconds": round(time.time() - t0, 1)}
    return {"ok": True, "count": len(rows), "results": rows[:5], "seconds": round(time.time() - t0, 1)}

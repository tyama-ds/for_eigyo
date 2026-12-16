"""外部の確認（出典のページを取る・検索する）。外へ出るのは出典の URL・DOI・文献の題名だけ。

通信の順:
  1. HTTP の要求（標準ライブラリ）。検索は設定の順（DuckDuckGo → Google → Yahoo! JAPAN）に試す
  2. HTTP で届かない（断られた・時間切れ・本文が空）ときは Selenium に切り替える。
     ブラウザは先に検索サイト（Google → Yahoo! JAPAN）を開いて検索し、結果に目的のページがあればそれを押して進む。
     結果に無ければ、検索サイトを開いた後に目的の URL へ移る
  3. 行き先がダウンロードのファイル（PDF・Word・PowerPoint・Excel・テキスト・ZIP）なら、落として中身を読む

しないこと: 利用者の端末を偽る（User-Agent の偽装・自動操作の印を消す等）、Cloudflare などの確認画面の自動の突破。
確認画面が出たページは「断られた」として人に回す。
社内のアドレス（127.0.0.1・10.x・192.168.x・ドットの無いホスト名など）は取らない（資料に書かれた URL から
社内のサーバーを読まないため）。通信は設定のプロキシに従う（空なら環境変数、無ければ Windows のシステムのプロキシ）。
"""
from __future__ import annotations

import io
import ipaddress
import json
import os
import re
import shutil
import socket
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from email.message import Message

from . import extract, readable

USER_AGENT = "Mozilla/5.0 (compatible; ReportCheckup/0.1)"
ENGINES: dict[str, dict] = {
    "duckduckgo": {"label": "DuckDuckGo", "search": "https://html.duckduckgo.com/html/?q={q}",
                   "home": "https://duckduckgo.com/", "box": "q", "family": ("duckduckgo.com",)},
    "google": {"label": "Google", "search": "https://www.google.com/search?q={q}&hl=ja&num=10",
               "home": "https://www.google.com/?hl=ja", "box": "q",
               "family": ("google.com", "google.co.jp", "gstatic.com", "googleusercontent.com")},
    "yahoo": {"label": "Yahoo! JAPAN", "search": "https://search.yahoo.co.jp/search?p={q}",
              "home": "https://www.yahoo.co.jp/", "box": "p",
              "family": ("yahoo.co.jp", "yahoo.com", "yimg.jp", "yahoo-net.jp", "lycorp.co.jp")},
    "crossref": {"label": "Crossref", "search": "https://api.crossref.org/works/{q}"},
    "doi": {"label": "doi.org", "search": "https://doi.org/{q}"},
    "arxiv": {"label": "arXiv", "search": "https://arxiv.org/abs/{q}"},
}
# 自動のアクセスを断る画面の言葉（本文が短いとき・題名に出たときだけ見る）
CHALLENGE_RE = re.compile(
    r"just a moment|attention required|checking your browser|verify (?:that )?you are (?:a )?human|are you a robot|"
    r"unusual traffic|captcha|bots use duckduckgo|made by a human|cf-chl|cf_chl|access denied|request blocked|enable javascript and cookies|"
    r"ロボットではありません|私はロボットではありません|アクセスが拒否|不正なアクセス|通常と異なるトラフィック|"
    r"アクセスが集中|自動化されたアクセス", re.I)
NO_RESULT_RE = re.compile(r"no results|did not match any|一致する情報は見つかりません|一致するウェブページは見つかりません|"
                          r"見つかりませんでした|検索結果はありません", re.I)
DOC_EXT = (".pdf", ".docx", ".pptx", ".xlsx", ".xlsm", ".csv", ".tsv", ".txt", ".md", ".json")


class WebError(Exception):
    """取れない・検索できない（画面に出す日本語の理由）。"""


def trust_context() -> ssl.SSLContext:
    """OS の証明書ストア＋certifi を信頼する（社内プロキシが社内 CA で再署名する環境のため）。"""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


def blocked_host(host: str, allow_private: bool = False) -> str:
    """社内のアドレスなら理由。名前を引けなければ社外とみなす（プロキシが引く）。"""
    host = (host or "").strip("[]").lower().rstrip(".")
    if not host:
        return "ホスト名がありません"
    if allow_private:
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


def norm_url(url: str) -> str:
    """同じページかを比べるための形（http/https・www・末尾の / ・# 以降の違いを無視）。"""
    p = urllib.parse.urlsplit(url.strip())
    host = (p.hostname or "").lower()
    host = host[4:] if host.startswith("www.") else host
    path = urllib.parse.unquote(p.path).rstrip("/")
    return host + path + ("?" + p.query if p.query else "")


def unwrap(href: str, base: str = "") -> str:
    """検索サイトの中継リンクから行き先の URL を取り出す。"""
    if href.startswith("//"):
        href = "https:" + href
    if base:
        href = urllib.parse.urljoin(base, href)
    p = urllib.parse.urlsplit(href)
    host = (p.hostname or "").lower()
    q = urllib.parse.parse_qs(p.query)
    if host.endswith("duckduckgo.com") and "uddg" in q:
        return q["uddg"][0]
    if p.path == "/url" and (q.get("q") or q.get("url")):
        target = (q.get("q") or q.get("url"))[0]
        return target if target.startswith("http") else ""
    m = re.search(r"/RU=([^/]+)/", p.path)
    if m and "yahoo" in host:
        return urllib.parse.unquote(m.group(1))
    return href


def parse_results(body: str, base: str, family: tuple = ()) -> list[dict]:
    """検索結果のページから、検索サイトの外へのリンクを順に取り出す。{title, url}。"""
    own = (urllib.parse.urlsplit(base).hostname or "").lower()
    out, seen = [], set()
    for a in readable.links(body)["links"]:
        url = unwrap(a["href"], base)
        p = urllib.parse.urlsplit(url)
        host = (p.hostname or "").lower()
        if p.scheme not in ("http", "https") or not host or len(a["text"]) < 2:
            continue
        if host == own or any(host == f or host.endswith("." + f) for f in family):
            continue
        key = norm_url(url)
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": a["text"][:200], "url": url})
    return out


def sniff(data: bytes, ctype: str = "", name: str = "") -> str:
    """中身の種類: html / text / pdf / docx / pptx / xlsx / zip / old-office / ""（読めない）。"""
    head = data[:8]
    ext = os.path.splitext(name.lower())[1]
    if head.startswith(b"%PDF-"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        try:
            names = set(zipfile.ZipFile(io.BytesIO(data)).namelist())
        except zipfile.BadZipFile:
            return ""
        for marker, kind in (("word/document.xml", "docx"), ("ppt/presentation.xml", "pptx"),
                             ("xl/workbook.xml", "xlsx")):
            if marker in names:
                return kind
        return "zip"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "old-office"
    if "html" in ctype or re.search(rb"<html|<!doctype html", data[:2048], re.I):
        return "html"
    if ctype.startswith("text/") or "json" in ctype or "csv" in ctype or ext in (".txt", ".csv", ".tsv", ".md", ".json"):
        return "text"
    return ""


def _filename(headers, url: str) -> tuple[str, bool]:
    """(ファイル名, 添付として送られたか)。Content-Disposition（filename*= も）→ URL の末尾。"""
    cd = headers.get("Content-Disposition") or ""
    name = ""
    if cd:
        msg = Message()
        msg["Content-Disposition"] = cd
        try:
            name = msg.get_filename() or ""
        except Exception:  # noqa: BLE001
            name = ""
    if not name:
        name = urllib.parse.unquote(os.path.basename(urllib.parse.urlsplit(url).path))
    name = re.sub(r"[\\/:*?\"<>|\x00-\x1f]", "_", name)[:120]
    return name, "attachment" in cd.lower()


def read_document(data: bytes, kind: str, name: str, max_bytes: int) -> dict:
    """落としたファイルの中身を読む。{title, units: [{loc, text}], note}。読めなければ WebError。"""
    if kind == "old-office":
        raise WebError("古い形式の Office ファイル（.doc / .xls / .ppt）は読めません")
    if kind == "zip":
        return _read_zip(data, max_bytes)
    ext = {"pdf": ".pdf", "docx": ".docx", "pptx": ".pptx", "xlsx": ".xlsx", "text": ".txt"}.get(kind, "")
    stem = os.path.splitext(name)[0] or "download"
    use = name if os.path.splitext(name.lower())[1] in extract.SUPPORTED and kind != "pdf" else stem + ext
    try:
        got = extract.extract(data, use)
    except extract.ExtractError as e:
        raise WebError(str(e)) from e
    except Exception as e:  # noqa: BLE001 - 壊れたファイル
        raise WebError(f"ファイルを読めませんでした: {e}") from e
    units = [{"loc": s.get("locator") or "", "text": s["text"]} for s in got["sections"] if s.get("text", "").strip()]
    if not units:
        raise WebError("ファイルから文字を取れませんでした（スキャンした画像の可能性）")
    return {"title": got.get("title") or stem, "units": units, "note": "；".join(got.get("warnings") or [])}


def _read_zip(data: bytes, max_bytes: int) -> dict:
    """ZIP の中の読めるファイルを 5 つまで読む（解凍後の大きさに上限。入れ子の ZIP は開かない）。"""
    zf = zipfile.ZipFile(io.BytesIO(data))
    infos = [i for i in zf.infolist() if not i.is_dir()][:200]
    if sum(i.file_size for i in infos) > max_bytes * 5:
        raise WebError("ZIP の中身が大きすぎます")
    units, names = [], []
    for info in infos:
        ext = os.path.splitext(info.filename.lower())[1]
        if ext not in DOC_EXT or info.file_size > max_bytes or len(names) >= 5:
            continue
        inner = zf.read(info)
        kind = sniff(inner, "", info.filename)
        if kind in ("", "zip", "old-office", "html"):
            continue
        try:
            got = read_document(inner, kind, os.path.basename(info.filename), max_bytes)
        except WebError:
            continue
        base = os.path.basename(info.filename)
        names.append(base)
        units += [{"loc": f"{base} {u['loc']}".strip(), "text": u["text"]} for u in got["units"]]
    if not units:
        raise WebError("ZIP の中に読めるファイルがありません")
    return {"title": "、".join(names), "units": units, "note": f"ZIP の中の {len(names)} ファイルを読みました"}


def _page(status: str, url: str, **kw) -> dict:
    base = {"status": status, "url": url, "final_url": url, "kind": "", "title": "", "units": [], "route": "",
            "note": "", "filename": "", "downloaded": False, "tried": []}
    base.update(kw)
    return base


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, web: "Web"):
        self.web = web

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.web.check_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Web:
    """1 回の点検で使う通信の窓口。ブラウザは最初に要るときに起動し、close() で閉じる。"""

    def __init__(self, cfg: dict, log=None):
        self.wc = cfg["web"]
        self.log = log or (lambda msg: None)
        self._last: dict[str, float] = {}
        self._driver = None
        self._driver_error = ""
        self._dl_dir = ""
        self.stats = {"http": 0, "browser": 0, "search": 0, "download": 0}

    # ------------------------------------------------------------ 共通

    @property
    def max_bytes(self) -> int:
        return int(self.wc.get("max_mb", 20)) * 1024 * 1024

    def engine(self, name: str) -> dict:
        spec = dict(ENGINES.get(name) or {})
        spec.update((self.wc.get("engine_urls") or {}).get(name) or {})
        return spec

    def check_url(self, url: str) -> str:
        url = str(url or "").strip()
        p = urllib.parse.urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname:
            raise WebError(f"http:// か https:// の URL ではありません: {url[:80]}")
        why = blocked_host(p.hostname, bool(self.wc.get("allow_private")))
        if why:
            raise WebError(f"{why}。社内のページは外部の確認では取りません: {p.hostname}")
        return urllib.parse.urlunsplit((p.scheme, p.netloc, p.path or "/", p.query, ""))

    def _opener(self) -> urllib.request.OpenerDirector:
        if not self.wc.get("use_proxy", True):
            proxy = urllib.request.ProxyHandler({})
        elif self.wc.get("proxy_url"):
            proxy = urllib.request.ProxyHandler({"http": self.wc["proxy_url"], "https": self.wc["proxy_url"]})
        else:
            proxy = urllib.request.ProxyHandler()       # 環境変数、無ければ Windows のシステムのプロキシ
        return urllib.request.build_opener(proxy, urllib.request.HTTPSHandler(context=trust_context()),
                                           _SafeRedirect(self))

    def _pace(self, url: str) -> None:
        """同じサイトへ続けて通信しない（設定の秒数を空ける）。"""
        host = urllib.parse.urlsplit(url).hostname or ""
        wait = self._last.get(host, 0) + float(self.wc.get("delay", 2.0)) - time.time()
        if wait > 0:
            time.sleep(min(wait, 30))
        self._last[host] = time.time()

    def _get(self, url: str, accept: str = "") -> tuple[bytes, object, str]:
        """(本文, ヘッダー, 最後の URL)。HTTPError・URLError はそのまま上げる。"""
        self._pace(url)
        req = urllib.request.Request(url, headers={
            "User-Agent": USER_AGENT, "Accept-Language": "ja,en;q=0.5",
            "Accept": accept or "text/html,application/xhtml+xml,application/pdf,*/*;q=0.5"})
        with self._opener().open(req, timeout=float(self.wc.get("timeout", 20))) as res:
            data = res.read(self.max_bytes + 1)
            return data, res.headers, res.geturl() or url

    # ------------------------------------------------------------ 検索

    def search(self, query: str, n: int = 8) -> dict:
        """{results: [{title, url}], engine, route, tried}。どの道でも検索できなければ results は空で error に理由。"""
        query = re.sub(r"\s+", " ", query).strip()[:300]
        tried = []
        for name in self.wc.get("engines") or []:
            spec = self.engine(name)
            url = spec["search"].format(q=urllib.parse.quote_plus(query))
            try:
                data, headers, final = self._get(url)
                self.stats["search"] += 1
                body = readable.decode(data, _charset(headers))
                rows = parse_results(body, final, tuple(spec.get("family") or ()))
                if rows:
                    tried.append({"route": "http", "engine": name, "result": f"{len(rows)} 件"})
                    return {"results": rows[:n], "engine": name, "route": "http", "tried": tried, "error": ""}
                if NO_RESULT_RE.search(body) and not CHALLENGE_RE.search(body):
                    tried.append({"route": "http", "engine": name, "result": "0 件"})
                    return {"results": [], "engine": name, "route": "http", "tried": tried, "error": ""}
                tried.append({"route": "http", "engine": name,
                              "result": "断られた（確認画面）" if CHALLENGE_RE.search(body) else
                              "JavaScript が要る（HTTP では読めない）" if "enablejs" in body or "<noscript" in body.lower()
                              else "結果を読めない"})
            except WebError as e:
                tried.append({"route": "http", "engine": name, "result": str(e)[:80]})
            except Exception as e:  # noqa: BLE001
                tried.append({"route": "http", "engine": name, "result": _why(e)})
        if self.wc["browser"].get("enabled"):
            for name in self.wc["browser"].get("engines") or []:
                try:
                    rows = self._browser_search(name, query)
                except WebError as e:
                    tried.append({"route": "browser", "engine": name, "result": str(e)[:80]})
                    if self._driver is None:
                        break
                    continue
                tried.append({"route": "browser", "engine": name, "result": f"{len(rows)} 件"})
                if rows:
                    return {"results": rows[:n], "engine": name, "route": "browser", "tried": tried, "error": ""}
        return {"results": [], "engine": "", "route": "", "tried": tried,
                "error": "検索できませんでした（" + "／".join(f"{t['engine']}: {t['result']}" for t in tried) + "）"}

    # ------------------------------------------------------------ ページを取る

    def fetch(self, url: str, hint: str = "") -> dict:
        """出典のページ（またはファイル）を取って読む。

        status: ok（読めた）/ missing（存在しない: HTTP 404・410）/ blocked（断られた）/ error（届かない・読めない）
        hint はブラウザで検索サイトに入れる言葉（文献の題名）。空なら URL を入れる。
        """
        try:
            url = self.check_url(url)
        except WebError as e:
            return _page("error", url, note=str(e))
        page = self._http_fetch(url)
        if page["status"] in ("ok", "missing") or not self.wc["browser"].get("enabled"):
            return page
        self.log(f"HTTP で届かないのでブラウザに切り替えます（{page['note'] or page['status']}）: {url[:80]}")
        try:
            second = self._browser_fetch(url, hint)
        except WebError as e:
            page["tried"].append({"route": "browser", "result": str(e)[:120]})
            page["note"] = (page["note"] + "。ブラウザ: " + str(e))[:300]
            return page
        second["tried"] = page["tried"] + second["tried"]
        return second

    def _http_fetch(self, url: str, hops: int = 0) -> dict:
        try:
            data, headers, final = self._get(url)
            self.stats["http"] += 1
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code in (404, 410):
                return _page("missing", url, route="http", note=f"HTTP {code}（ページがありません）",
                             tried=[{"route": "http", "result": f"HTTP {code}"}])
            status = "blocked" if code in (401, 403, 406, 429, 451, 503) else "error"
            return _page(status, url, route="http", note=f"HTTP {code}", tried=[{"route": "http", "result": f"HTTP {code}"}])
        except WebError as e:
            return _page("error", url, route="http", note=str(e), tried=[{"route": "http", "result": str(e)[:80]}])
        except Exception as e:  # noqa: BLE001
            return _page("error", url, route="http", note=_why(e), tried=[{"route": "http", "result": _why(e)}])
        if len(data) > self.max_bytes:
            return _page("error", url, route="http", note=f"大きすぎます（{self.wc.get('max_mb')} MB まで）",
                         tried=[{"route": "http", "result": "大きすぎる"}])
        ctype = (headers.get("Content-Type") or "").lower()
        name, attached = _filename(headers, final)
        return self._digest(data, ctype, name, attached, url, final, "http", headers=headers, hops=hops)

    def _digest(self, data: bytes, ctype: str, name: str, attached: bool, url: str, final: str, route: str,
                headers=None, hops: int = 0) -> dict:
        """取った中身を読める形にする（HTML は本文、ファイルは中身）。"""
        kind = sniff(data, ctype, name)
        tried = [{"route": route, "result": "取得"}]
        if kind == "html":
            r = readable.readable(data, _charset(headers) if headers is not None else "")
            text = r["text"]
            if r["refresh"] and hops < 2 and route == "http":          # <meta refresh> の行き先へ進む
                try:
                    nxt = self.check_url(urllib.parse.urljoin(final, r["refresh"]))
                except WebError:
                    nxt = ""
                if nxt and norm_url(nxt) != norm_url(final):
                    return self._http_fetch(nxt, hops + 1) | {"url": url}
            if (len(text) < 1500 or CHALLENGE_RE.search(r["title"])) and CHALLENGE_RE.search(r["title"] + "\n" + text[:1500]):
                return _page("blocked", url, final_url=final, route=route, title=r["title"],
                             note="自動のアクセスを断る確認画面が出ました（突破はしません）",
                             tried=[{"route": route, "result": "確認画面"}])
            if len(text) < 200 and r["scripts"] >= 3:
                return _page("error", url, final_url=final, route=route, title=r["title"],
                             note="本文がほとんどありません（スクリプトで表示するページ）",
                             tried=[{"route": route, "result": "本文なし"}])
            if len(text) < 40:
                return _page("error", url, final_url=final, route=route, title=r["title"], note="本文がありません",
                             tried=[{"route": route, "result": "本文なし"}])
            units = [{"loc": "", "text": t} for t in _paragraphs(text)]
            return _page("ok", url, final_url=final, kind="html", title=r["title"], units=units, route=route, tried=tried)
        if not kind:
            return _page("error", url, final_url=final, route=route,
                         note=f"読めない形式です（{ctype.split(';')[0] or '不明'}）", tried=[{"route": route, "result": "読めない形式"}])
        try:
            got = read_document(data, kind, name, self.max_bytes)
        except WebError as e:
            return _page("error", url, final_url=final, route=route, kind=kind, filename=name, downloaded=True,
                         note=str(e), tried=[{"route": route, "result": str(e)[:60]}])
        self.stats["download"] += 1
        note = f"ダウンロードして中身を読みました（{name or kind}）" + ("。" + got["note"] if got["note"] else "")
        return _page("ok", url, final_url=final, kind=kind, title=got["title"], units=got["units"], route=route,
                     filename=name, downloaded=True, note=note, tried=tried)

    # ------------------------------------------------------------ Crossref

    def doi(self, doi: str) -> dict:
        """DOI を Crossref で引く。{status: ok / missing / error, title, year, authors, url, note}。"""
        url = self.engine("crossref")["search"].format(q=urllib.parse.quote(doi, safe="/"))
        try:
            data, _, _ = self._get(url, accept="application/json")
            msg = (json.loads(data.decode("utf-8", "replace")).get("message") or {})
            year = ""
            for key in ("issued", "published", "created"):
                parts = ((msg.get(key) or {}).get("date-parts") or [[None]])[0]
                if parts and parts[0]:
                    year = str(parts[0])
                    break
            return {"status": "ok", "title": " ".join(msg.get("title") or [])[:300], "year": year,
                    "authors": [a.get("family") or a.get("name") or "" for a in (msg.get("author") or [])][:8],
                    "url": msg.get("URL") or f"https://doi.org/{doi}", "note": "Crossref に登録があります"}
        except urllib.error.HTTPError as e:
            code = e.code
            e.close()
            if code == 404:
                return {"status": "missing", "title": "", "year": "", "authors": [], "url": "",
                        "note": "Crossref にこの DOI の登録がありません"}
            return {"status": "error", "title": "", "year": "", "authors": [], "url": "", "note": f"Crossref: HTTP {code}"}
        except Exception as e:  # noqa: BLE001
            return {"status": "error", "title": "", "year": "", "authors": [], "url": "", "note": "Crossref: " + _why(e)}

    # ------------------------------------------------------------ Selenium

    def driver(self):
        """Selenium のブラウザ（最初に要るときに起動）。起動できなければ WebError。"""
        if self._driver is not None:
            return self._driver
        if self._driver_error:
            raise WebError(self._driver_error)
        try:
            from selenium import webdriver
        except ImportError:
            self._driver_error = "Selenium が入っていません（pip install selenium）"
            raise WebError(self._driver_error) from None
        bc = self.wc["browser"]
        kinds = [bc["kind"]] if bc.get("kind") in ("edge", "chrome") else \
            (["edge", "chrome"] if os.name == "nt" else ["chrome", "edge"])
        self._dl_dir = tempfile.mkdtemp(prefix="rc-dl-")
        errors = []
        for kind in kinds:
            try:
                if kind == "edge":
                    from selenium.webdriver.edge.options import Options
                    from selenium.webdriver.edge.service import Service
                    make = webdriver.Edge
                else:
                    from selenium.webdriver.chrome.options import Options
                    from selenium.webdriver.chrome.service import Service
                    make = webdriver.Chrome
                opts = Options()
                if bc.get("headless"):
                    opts.add_argument("--headless=new")
                if bc.get("binary_path"):
                    opts.binary_location = bc["binary_path"]
                if not self.wc.get("use_proxy", True):
                    opts.add_argument("--no-proxy-server")
                elif self.wc.get("proxy_url"):
                    opts.add_argument(f"--proxy-server={self.wc['proxy_url']}")
                if os.name != "nt":
                    opts.add_argument("--disable-dev-shm-usage")
                    if hasattr(os, "geteuid") and os.geteuid() == 0:
                        opts.add_argument("--no-sandbox")          # root では Chromium が起動しないため
                opts.add_argument("--window-size=1280,900")
                opts.add_experimental_option("prefs", {
                    "download.default_directory": self._dl_dir, "download.prompt_for_download": False,
                    "plugins.always_open_pdf_externally": True, "safebrowsing.enabled": True})
                service = Service(executable_path=bc["driver_path"]) if bc.get("driver_path") else Service()
                d = make(options=opts, service=service)
                d.set_page_load_timeout(float(bc.get("page_timeout", 30)))
                try:                                               # 窓を出さないときもファイルを落とせるようにする
                    d.execute_cdp_cmd("Browser.setDownloadBehavior",
                                      {"behavior": "allow", "downloadPath": self._dl_dir})
                except Exception:  # noqa: BLE001
                    pass
                self._driver = d
                self.log(f"ブラウザ（{kind}）を起動しました")
                return d
            except Exception as e:  # noqa: BLE001
                errors.append(f"{kind}: {str(e).splitlines()[0][:160]}")
        self._driver_error = "ブラウザを起動できません（" + "／".join(errors) + "）。設定でドライバーの場所を指定できます"
        raise WebError(self._driver_error)

    def close(self) -> None:
        if self._driver is not None:
            try:
                self._driver.quit()
            except Exception:  # noqa: BLE001
                pass
            self._driver = None
        if self._dl_dir:
            shutil.rmtree(self._dl_dir, ignore_errors=True)
            self._dl_dir = ""

    def _challenge(self, d) -> bool:
        try:
            title = d.title or ""
            body = d.find_element("tag name", "body").text[:1500]
        except Exception:  # noqa: BLE001
            return False
        url = d.current_url or ""
        return "/sorry/" in url or "consent." in url or bool(CHALLENGE_RE.search(title)) or \
            (len(body) < 1500 and bool(CHALLENGE_RE.search(body)))

    def _wait_ready(self, d, seconds: float = 10.0) -> None:
        end = time.time() + seconds
        while time.time() < end:
            try:
                if d.execute_script("return document.readyState") == "complete":
                    break
            except Exception:  # noqa: BLE001
                break
            time.sleep(0.2)
        time.sleep(0.6)

    def _engine_search(self, d, name: str, query: str) -> None:
        """検索サイトの入口を開き、検索の欄に言葉を入れて検索する。入れなければ WebError。"""
        from selenium.webdriver.common.keys import Keys
        spec = self.engine(name)
        self._pace(spec["home"])
        try:
            d.get(spec["home"])
        except Exception as e:  # noqa: BLE001
            raise WebError(f"{spec.get('label', name)} を開けません（{str(e).splitlines()[0][:80]}）") from e
        self.stats["browser"] += 1
        self._wait_ready(d, 8)
        if self._challenge(d):
            raise WebError(f"{spec.get('label', name)} で確認画面が出ました")
        boxes = d.find_elements("name", spec.get("box") or "q")
        box = next((b for b in boxes if b.is_displayed()), None)
        if box is None:
            raise WebError(f"{spec.get('label', name)} の検索の欄が見つかりません")
        before = d.current_url
        box.clear()
        box.send_keys(query[:200])
        box.send_keys(Keys.ENTER)
        end = time.time() + 12
        while time.time() < end and d.current_url == before:
            time.sleep(0.2)
        self._wait_ready(d, 8)
        if self._challenge(d):
            raise WebError(f"{spec.get('label', name)} の検索で確認画面が出ました")

    def _browser_search(self, name: str, query: str) -> list[dict]:
        d = self.driver()
        self._engine_search(d, name, query)
        spec = self.engine(name)
        return parse_results(d.page_source or "", d.current_url, tuple(spec.get("family") or ()))

    def _browser_fetch(self, url: str, hint: str = "") -> dict:
        """検索サイトを通ってから目的のページへ行き、本文（またはダウンロードしたファイル）を読む。"""
        d = self.driver()
        before = set(os.listdir(self._dl_dir)) if self._dl_dir else set()
        target = norm_url(url)
        via, tried = "", []
        for name in self.wc["browser"].get("engines") or []:
            spec = self.engine(name)
            label = spec.get("label", name)
            try:
                self._engine_search(d, name, hint.strip() or url)
            except WebError as e:
                tried.append({"route": "browser", "engine": name, "result": str(e)[:80]})
                continue
            hit = None
            for a in d.find_elements("css selector", "a[href]"):
                try:
                    href = a.get_attribute("href") or ""
                    if href and norm_url(unwrap(href, d.current_url)) == target and a.is_displayed():
                        hit = a
                        break
                except Exception:  # noqa: BLE001 - 途中で消えた要素
                    continue
            handles = set(d.window_handles)
            try:
                if hit is not None:
                    self._pace(url)
                    d.execute_script("arguments[0].scrollIntoView({block: 'center'})", hit)
                    hit.click()
                    via = f"{label} の検索結果から"
                else:
                    self._pace(url)
                    d.get(url)
                    via = f"{label} で検索した後に（結果に無かったので URL へ）"
            except Exception as e:  # noqa: BLE001 - ダウンロードのリンクは読み込みが終わらないことがある
                via = via or f"{label} で検索した後に"
                tried.append({"route": "browser", "engine": name, "result": str(e).splitlines()[0][:60]})
            new = set(d.window_handles) - handles
            if new:
                d.switch_to.window(new.pop())
            break
        if not via:                       # どの検索サイトにも入れなかった
            try:
                self._pace(url)
                d.get(url)
            except Exception as e:  # noqa: BLE001
                tried.append({"route": "browser", "result": str(e).splitlines()[0][:60]})
            via = "検索サイトに入れなかったので直接"
        self.stats["browser"] += 1
        self._wait_ready(d, float(self.wc["browser"].get("page_timeout", 30)) / 2)
        got = self._downloaded(before)
        if got:
            name, data = got
            page = self._digest(data, "", name, True, url, url, "browser")
            page["note"] = (via + "。" + page["note"]).strip("。")
            page["tried"] = tried + page["tried"]
            return page
        final = d.current_url or url
        try:
            if not final.startswith("chrome-error:"):
                self.check_url(final)
        except WebError as e:
            return _page("error", url, final_url=final, route="browser", note=str(e),
                         tried=tried + [{"route": "browser", "result": "社内のアドレスへ移った"}])
        if self._challenge(d):
            return _page("blocked", url, final_url=final, route="browser", title=d.title or "",
                         note=f"{via}開きましたが、自動のアクセスを断る確認画面が出ました（突破はしません）",
                         tried=tried + [{"route": "browser", "result": "確認画面"}])
        src = d.page_source or ""
        if final.startswith("chrome-error:") or 'id="main-frame-error"' in src or 'class="neterror"' in src:
            return _page("error", url, final_url=url, route="browser",
                         note=f"{via}開こうとしましたが、ブラウザでも届きませんでした",
                         tried=tried + [{"route": "browser", "result": "届かない"}])
        r = readable.readable(src.encode("utf-8"), "utf-8")
        text = r["text"]
        if len(text) < 200:
            try:
                text = d.find_element("tag name", "body").text
            except Exception:  # noqa: BLE001
                text = ""
        if len(text.strip()) < 40:
            return _page("error", url, final_url=final, route="browser", title=d.title or "",
                         note=f"{via}開きましたが、本文がありません", tried=tried + [{"route": "browser", "result": "本文なし"}])
        if re.search(r"\b404\b|not found|ページが見つかりません|お探しのページ", (d.title or "")[:80], re.I):
            return _page("error", url, final_url=final, route="browser", title=d.title or "",
                         note=f"{via}開きましたが、「見つかりません」のページのようです（人が確かめてください）",
                         tried=tried + [{"route": "browser", "result": "見つからないページ？"}])
        units = [{"loc": "", "text": t} for t in _paragraphs(text)]
        return _page("ok", url, final_url=final, kind="html", title=(d.title or r["title"])[:200], units=units,
                     route="browser", note=f"{via}開きました", tried=tried + [{"route": "browser", "result": "取得"}])

    def _downloaded(self, before: set) -> tuple[str, bytes] | None:
        """ブラウザが落としたファイル（終わるまで少し待つ）。無ければ None。"""
        if not self._dl_dir:
            return None
        end = time.time() + 20
        seen_partial = False
        while time.time() < end:
            names = set(os.listdir(self._dl_dir)) - before
            partial = [n for n in names if n.endswith((".crdownload", ".tmp", ".partial"))]
            done = [n for n in names if n not in partial]
            if done and not partial:
                path = os.path.join(self._dl_dir, sorted(done)[0])
                size = os.path.getsize(path)
                time.sleep(0.3)
                if size == os.path.getsize(path):
                    if size > self.max_bytes:
                        return None
                    with open(path, "rb") as f:
                        return os.path.basename(path), f.read()
            seen_partial = seen_partial or bool(partial)
            if not names and time.time() > end - 18:      # 2 秒待って何も始まらなければダウンロードではない
                return None
            time.sleep(0.3)
        return None


def _charset(headers) -> str:
    m = re.search(r"charset=([\w\-]+)", (headers.get("Content-Type") or "") if headers is not None else "")
    return m.group(1) if m else ""


def _why(e: Exception) -> str:
    if isinstance(e, urllib.error.URLError):
        return f"接続できません（{e.reason}）"
    if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e):
        return "時間切れ"
    return str(e).splitlines()[0][:100] if str(e) else type(e).__name__


def _paragraphs(text: str, size: int = 500) -> list[str]:
    """本文を段落（空行区切り。短いものは 500 字までつなぐ）に分ける。"""
    out, cur = [], ""
    for para in re.split(r"\n\s*\n", text):
        para = para.strip()
        if not para:
            continue
        if cur and len(cur) + len(para) > size:
            out.append(cur)
            cur = ""
        cur = (cur + "\n" + para).strip()
        while len(cur) > size * 2:
            cut = max(cur.rfind("。", 0, size * 2), cur.rfind("\n", 0, size * 2), size)
            out.append(cur[:cut + 1])
            cur = cur[cut + 1:].strip()
    if cur:
        out.append(cur)
    return out

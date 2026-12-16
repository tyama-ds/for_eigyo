"""テスト・デモ用の手元の Web（検索サイトと出典のページの代わり）。

  /ddg?q=            DuckDuckGo の代わり。確認画面を返す（HTTP では検索できない）
  /google/search?q=  Google の代わり（HTTP）。JavaScript が要るページを返す
  /yahoo/search?p=   Yahoo! JAPAN の代わり（HTTP）。結果を返す（YAHOO_HTTP[0] が False なら 429）
  /google/ ・/yahoo/ 検索サイトの入口（ブラウザ用。検索の欄があり、結果のページへ進む）
  /crossref/works/…  Crossref の代わり（KNOWN_DOI にあれば登録あり、無ければ 404）
  /doi/…             doi.org の代わり（OPEN_DOI にあれば論文のページ、無ければ 404）
  出典のページ: samples.SAMPLE_PAGES のほか、
    /labor-outlook.html  このアプリの HTTP の要求には 403（ブラウザなら読める）
    /files/roi-report.docx ・/files/roi-report.pdf  添付の Word・PDF（ダウンロード）
    /pack.zip  ZIP（中にテキスト）   /redir  <meta refresh> で /stats-2024.html へ
    /challenge  確認画面   /js-only  スクリプトで本文を出すページ   それ以外は 404

  python tests/fake_web.py --port 8772
"""
from __future__ import annotations

import html
import io
import json
import socket
import sys
import threading
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from checkup import samples  # noqa: E402

HITS: list[dict] = []                 # 来た要求（path・User-Agent・Referer）
YAHOO_HTTP = [True]                   # False: Yahoo の HTTP の検索も断る（ブラウザの検索へ進む）
KNOWN_DOI = {"10.1234/rc.known": {"title": ["Safety requirements for collaborative robots"],
                                  "author": [{"family": "Hayase"}], "issued": {"date-parts": [[2016]]},
                                  "URL": "https://doi.org/10.1234/rc.known"}}
# Crossref に登録は無いが、doi.org からは開ける DOI（Crossref 以外の機関が登録した DOI の形）
OPEN_DOI = {"10.5555/rc.open": ("Safety requirements for collaborative robots",
                                ["The technical specification for collaborative robot safety was published in 2016."])}
INDEX = [("協働ロボット出荷統計 2024 | 協働ロボット協会", "/stats-2024.html"),
         ("製造業の人手不足の見通し | 北浜経済研究所", "/labor-outlook.html"),
         ("協働ロボット導入効果調査 | 青嶺総合研究所", "/files/roi-report.docx"),
         ("協働ロボットの安全ガイド", "/safety-guide.html")]


def _page(title: str, paras: list[str]) -> str:
    body = "".join(f"<p>{html.escape(p)}</p>" for p in paras)
    return (f"<!doctype html><html lang='ja'><head><meta charset='utf-8'><title>{html.escape(title)}</title></head>"
            f"<body><main><h1>{html.escape(title.split(' | ')[0])}</h1>{body}</main></body></html>")


def _results(base: str, query: str, engine: str) -> str:
    q = query.lower()
    rows = [(t, p) for t, p in INDEX if any(w and w in (t + p).lower() for w in q.replace("　", " ").split())
            or p.lower() in q or base.lower() + p.lower() in q]
    items = "".join(f"<div class='r'><a href='{base}{p}'><h3>{html.escape(t)}</h3></a></div>" for t, p in rows)
    none = "" if rows else f"<p>{html.escape(query)} に一致する情報は見つかりませんでした。</p>"
    return (f"<!doctype html><html><head><meta charset='utf-8'><title>{html.escape(query)} - {engine}</title></head>"
            f"<body><a href='/{engine}/'>{engine}</a>{items}{none}<a href='/{engine}/help'>ヘルプ</a></body></html>")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, body, ctype="text/html; charset=utf-8", status=200, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        ua = self.headers.get("User-Agent") or ""
        bot = "ReportCheckup" in ua
        # 結果のリンクは localhost で出す（検索サイト自身 = 127.0.0.1 へのリンクは結果として数えないため）
        base = f"http://localhost:{self.server.server_address[1]}"
        HITS.append({"path": u.path, "query": u.query, "ua": ua, "referer": self.headers.get("Referer") or ""})
        path = u.path
        if path == "/ddg":
            return self._send("<html><head><title>DuckDuckGo</title></head><body>Unfortunately, bots use DuckDuckGo too. "
                              "Please complete the following challenge to confirm this search was made by a human."
                              "</body></html>")
        if path == "/google/search":
            return self._send("<html><head><title>Google Search</title></head><body><noscript>"
                              "<a href='/httpservice/retry/enablejs'>ここをクリック</a></noscript>"
                              "<script>1</script></body></html>")
        if path == "/yahoo/search":
            if not YAHOO_HTTP[0] and bot:
                return self._send("Too Many Requests", status=429)
            return self._send(_results(base, (q.get("p") or [""])[0], "yahoo"))
        if path in ("/google/", "/yahoo/"):
            eng = path.strip("/")
            box = "q" if eng == "google" else "p"
            return self._send(f"<!doctype html><html><head><meta charset='utf-8'><title>{eng}</title></head><body>"
                              f"<form action='/{eng}/results'><input name='{box}' type='text'>"
                              f"<button>検索</button></form></body></html>")
        if path in ("/google/results", "/yahoo/results"):
            eng = path.split("/")[1]
            return self._send(_results(base, (q.get("q") or q.get("p") or [""])[0], eng))
        if path.startswith("/crossref/works/"):
            doi = urllib.parse.unquote(path[len("/crossref/works/"):])
            if doi in KNOWN_DOI:
                return self._send(json.dumps({"status": "ok", "message": KNOWN_DOI[doi]}), "application/json")
            return self._send("Resource not found.", "text/plain", 404)
        if path.startswith("/doi/"):
            doi = urllib.parse.unquote(path[len("/doi/"):])
            if doi in OPEN_DOI:
                return self._send(_page(*OPEN_DOI[doi]))
            return self._send(_page("DOI Not Found", ["DOI が見つかりません"]), status=404)
        if path == "/gone.html":
            return self._send("Gone", "text/plain", 410)
        if path == "/labor-outlook.html" and bot:
            return self._send("Forbidden", "text/plain", 403)
        if path in samples.SAMPLE_PAGES:
            title, paras = samples.SAMPLE_PAGES[path]
            return self._send(_page(title, paras))
        if path == "/safety-guide.html":
            return self._send(_page("協働ロボットの安全ガイド", ["協働ロボットの安全の技術仕様は2016年に発行された。"]))
        if path == "/files/roi-report.pdf":
            return self._send(samples.make_pdf(samples.SAMPLE_PDF_PAGES), "application/octet-stream",
                              headers={"Content-Disposition": "attachment; filename=\"roi-report.pdf\""})
        if path == "/files/roi-report.docx":
            title, paras = samples.SAMPLE_DOCX
            return self._send(samples.make_docx(title, [("p", t) for t in paras]),
                              "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                              headers={"Content-Disposition": "attachment; filename*=UTF-8''"
                                       + urllib.parse.quote("協働ロボット導入効果調査.docx")})
        if path == "/pack.zip":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("data/統計.txt", "2024年度の国内出荷台数は12,400台であった。")
                zf.writestr("readme.exe", "x")
            return self._send(buf.getvalue(), "application/zip")
        if path == "/redir":
            return self._send("<html><head><meta http-equiv='refresh' content='0; url=/stats-2024.html'></head>"
                              "<body>移動します</body></html>")
        if path == "/challenge":
            return self._send("<html><head><title>Just a moment...</title></head><body>Checking your browser "
                              "before accessing. Verify you are human.</body></html>", status=200)
        if path == "/js-only":
            return self._send("<html><head><title>動的なページ</title><script>1</script><script>2</script></head><body>"
                              "<div id='app'></div><script>document.getElementById('app').textContent="
                              "'2024年度の国内出荷台数は12,400台であった。このページはスクリプトで本文を表示します。';</script>"
                              "</body></html>")
        return self._send(_page("404 Not Found", ["ページが見つかりません"]), status=404)


class _V6(ThreadingHTTPServer):
    address_family = socket.AF_INET6
    daemon_threads = True


class _Pair(ThreadingHTTPServer):
    """127.0.0.1 で待ち受け、同じ番号の ::1 でも待ち受ける（Windows は localhost を先に ::1 へつなぎに行き、
    待ち受けが無いと 1 回の接続ごとに約 2 秒待つため）。"""
    daemon_threads = True
    twin = None

    def shutdown(self):
        if self.twin:
            self.twin.shutdown()
        super().shutdown()

    def server_close(self):
        if self.twin:
            self.twin.server_close()
        super().server_close()


def start(port: int = 0) -> ThreadingHTTPServer:
    srv = _Pair(("127.0.0.1", port), Handler)
    try:
        srv.twin = _V6(("::1", srv.server_address[1]), Handler)
        threading.Thread(target=srv.twin.serve_forever, daemon=True).start()
    except OSError:
        srv.twin = None                     # IPv6 が無い・その番号が使われている
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def engine_urls(base: str) -> dict:
    """設定の web.engine_urls に入れる形（検索サイト・Crossref をこのサーバーに向ける）。"""
    return {"duckduckgo": {"search": base + "/ddg?q={q}", "home": base + "/ddg", "family": []},
            "google": {"search": base + "/google/search?q={q}", "home": base + "/google/", "box": "q", "family": []},
            "yahoo": {"search": base + "/yahoo/search?p={q}", "home": base + "/yahoo/", "box": "p", "family": []},
            "crossref": {"search": base + "/crossref/works/{q}"}, "doi": {"search": base + "/doi/{q}"},
            "arxiv": {"search": base + "/arxiv/{q}"}}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8772)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"fake web: http://127.0.0.1:{args.port}")
    server.serve_forever()

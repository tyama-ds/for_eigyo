"""外部の事実（調査の第 2 段 2-2・v0.14.0）のテスト。偽の検索サーバー（SearXNG 互換）と偽の Web ページで確かめる。

  - 部品: DuckDuckGo の結果の読み取り・ページの本文（ナビ・フッターを捨てる）・サイトの種類・社内のアドレスを取らない・
          出典の印（S と W）・検索語の見張り（外へ出してよい語）
  - 通し（モック LLM + 実 HTTP サーバー + 偽の検索サーバー）:
      * Web 検索を切ってあれば、外へ何も送らない（URL の指定も受け付けない）
      * 「社内＋Web」の観点は Web を検索してページを取り、外部資料フォルダに公開の文書として保存する。
        ページに無い引用の事実は捨てる。外部の出典は W の印で載り、URL・サイトの種類・取得日が入る
      * 送った検索語と URL を記録する。同じ URL は取り直さない
      * 社外秘の文書にしか出ない語を含む検索語は送らない（外へ出してよい語に足せば送る）
      * 社外秘を含む調査では、ページの読み取りもローカル LLM で行う
      * 検索できなくても、社内の資料だけで報告書まで作る
      * 依頼で渡した URL・ファイルを材料にする。Markdown・Word の出典は社内資料と外部に分ける
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research, websearch  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX, load_chunks  # noqa: E402
from test_research import INTERNAL_MARKERS, docx_parts  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

NAV = "ナビのメニュー項目（本文ではない）"
FOOT = "フッターの著作権表示（本文ではない）"


def page(title: str, body: str, site: str = "") -> bytes:
    meta = f'<meta property="og:site_name" content="{site}">' if site else ""
    return (f"<!doctype html><html lang='ja'><head><meta charset='utf-8'><title>{title}</title>{meta}"
            '<meta property="article:published_time" content="2026-11-02T09:00:00+09:00">'
            f"<script>var x = '{NAV}';</script></head><body><nav><ul><li>{NAV}</li></ul></nav>"
            f"<main><article><h1>{title}</h1>{body}</article></main><footer>{FOOT}</footer></body></html>"
            ).encode("utf-8")


PAGES = {
    "/page/market": page("センサー市場の動向", "<p>SkyEdge S-2 の概要: 無線給電の産業用センサーとして、2026 年の出荷台数は"
                         "12 万台に達した。</p><p>競合の 2 社も同じ年に新製品を出した。</p>", "業界ニュース"),
    "/page/quality": page("第三者試験の結果", "<p>SkyEdge S-2 の品質について、第三者機関の試験で IP67 の防水性能を確認した。"
                          "</p><p>試験は 2026 年 10 月に行われた。食い違いとして、ネジ緩みは 8 月に 5 件とする報道もある。</p>"),
    "/page/given": page("渡された資料", "<p>SkyEdge S-2 の経緯: 2025 年に試作機を北米の展示会で公開した。</p>"
                        "<p>SkyEdge S-2 の関係者として、海外の販売代理店が 3 社ある。</p>"),
    "/page/empty": b"<html><body><nav>menu</nav></body></html>",
}
DDG_HTML = """<html><body>
<div class="result results_links result--ad"><a class="result__a" href="https://duckduckgo.com/y.js?ad_domain=x">広告</a></div>
<div class="result results_links"><h2><a rel="nofollow" class="result__a"
 href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.meti.go.jp%2Fpress%2F2026.html&amp;rut=abc">経済産業省 &amp; 発表</a></h2>
<a class="result__snippet" href="#">2026 年の <b>センサー</b> 市場</a></div>
<div class="result results_links"><a class="result__a" href="https://example.co.jp/products/s2">製品ページ</a>
<a class="result__snippet">製品の説明</a></div>
</body></html>"""


class FakeWeb(BaseHTTPRequestHandler):
    """SearXNG 互換の /search（JSON）・Web のページ・DuckDuckGo の HTML 版（/ddg）。受けたものを記録する。"""
    queries: list[str] = []
    hits: Counter = Counter()
    raw: list[str] = []

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        FakeWeb.raw.append(urllib.parse.unquote(self.path))
        u = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(u.query)
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        if u.path == "/search":
            q = qs.get("q", [""])[0]
            FakeWeb.queries.append(q)
            if qs.get("format") != ["json"]:
                self._send(403, b"forbidden", "text/plain")
                return
            rows = [{"url": base + "/page/market", "title": "センサー市場の動向", "content": "市場"},
                    {"url": base + "/page/quality", "title": "第三者試験の結果", "content": "試験"},
                    {"url": base + "/page/empty", "title": "空のページ", "content": ""},
                    {"url": base + "/page/missing", "title": "無いページ", "content": ""}]
            self._send(200, json.dumps({"query": q, "results": rows}).encode(), "application/json")
            return
        if u.path in PAGES:
            FakeWeb.hits[u.path] += 1
            self._send(200, PAGES[u.path], "text/html; charset=utf-8")
            return
        FakeWeb.hits[u.path] += 1
        self._send(404, b"not found", "text/plain")

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        data = self.rfile.read(n).decode()
        FakeWeb.raw.append(self.path + "?" + urllib.parse.unquote_plus(data))
        if self.path == "/ddg":
            FakeWeb.queries.append(urllib.parse.parse_qs(data).get("q", [""])[0])
            self._send(200, DDG_HTML.encode(), "text/html; charset=utf-8")
            return
        self._send(404, b"", "text/plain")


class TestWebParts(unittest.TestCase):
    def test_parse_ddg_html(self):
        rows = websearch.parse_ddg_html(DDG_HTML)
        urls = [r["url"] for r in rows]
        self.assertIn("https://www.meti.go.jp/press/2026.html", urls)          # 中継リンクから行き先を取り出す
        self.assertIn("https://example.co.jp/products/s2", urls)
        self.assertEqual(rows[0]["title"].strip(), "経済産業省 & 発表")
        self.assertEqual(len(rows), 2)                                         # 広告は除く

    def test_readable_drops_navigation(self):
        got = websearch.readable(PAGES["/page/market"])
        self.assertEqual(got["title"], "センサー市場の動向")
        self.assertEqual(got["site_name"], "業界ニュース")
        self.assertEqual(got["published"], "2026-11-02")
        self.assertIn("12 万台に達した", got["text"])
        self.assertNotIn(NAV, got["text"])
        self.assertNotIn(FOOT, got["text"])
        self.assertNotIn("var x", got["text"])

    def test_site_type(self):
        cases = {"https://www.meti.go.jp/x": "gov", "https://www.city.sendai.lg.jp/a": "gov",
                 "https://www.iso.org/standard/1.html": "standards", "https://www.jisc.go.jp/a": "standards",
                 "https://www.nikkei.com/article/1": "news", "https://www.reuters.com/x": "news",
                 "https://www.example.co.jp/news/": "company", "https://note.com/user/n/1": "other",
                 "https://ja.wikipedia.org/wiki/A": "other", "https://www.u-tokyo.ac.jp/": "other"}
        for url, want in cases.items():
            self.assertEqual(websearch.site_type(url), want, url)
        self.assertEqual(websearch.SITE_TYPES["other"], "その他（個人など）")

    def test_internal_addresses_are_not_fetched(self):
        old = websearch.ALLOW_PRIVATE
        websearch.ALLOW_PRIVATE = False
        try:
            for url in ("http://127.0.0.1:8765/api/docs", "http://localhost/", "http://10.1.2.3/x",
                        "http://192.168.0.5/", "http://intranet/portal", "http://wiki.corp/x", "ftp://example.com/",
                        "http://[::1]/", "http://169.254.169.254/latest/meta-data"):
                with self.assertRaises(websearch.WebError, msg=url):
                    websearch.check_url(url)
            self.assertEqual(websearch.check_url("https://www.example.com"), "https://www.example.com/")
        finally:
            websearch.ALLOW_PRIVATE = old

    def test_refs_with_external_sources(self):
        text = research.clean_refs("市場は伸びた [W1, 2]。社内では [S1、W3] と見る [W9]。", {"S1", "W1", "W2", "W3"})
        self.assertEqual(text, "市場は伸びた [W1][W2]。社内では [S1][W3] と見る。")
        marked = research.mark_unsourced("外部のページによると市場は伸びた [W1]。出典の無い長い文がここにある。")
        self.assertEqual(marked, "外部のページによると市場は伸びた [W1]。出典の無い長い文がここにある。" + research.NO_SOURCE)

    def test_calls_needed_with_external(self):
        self.assertEqual(research.web_calls("standard"), 1)
        self.assertEqual(research.web_calls("deep"), 2)
        self.assertEqual(research.calls_needed("standard", 6, 6), 26 + 6)
        cat = {d["id"]: d for d in research.depth_catalog(config.DEFAULT_CONFIG)}
        self.assertEqual(cat["standard"]["web_calls"], 6)                     # 標準: 6〜8 回増える
        self.assertEqual(cat["standard"]["web_minutes"]["local"], 3)          # ローカルで 2〜3 分


class TestResearchWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        config.CONFIG_FILE = tmp / "config.json"
        db.set_data_dir(tmp / "data")
        INDEX.loaded_for = None
        websearch.ALLOW_PRIVATE = True              # 偽の検索サーバーは 127.0.0.1
        cls.mock_server, cls.mock_base = mock_llm.start_mock_llm()
        cls.web = ThreadingHTTPServer(("127.0.0.1", 0), FakeWeb)
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()
        cls.web_base = f"http://127.0.0.1:{cls.web.server_address[1]}"
        import server as appserver
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), appserver.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.api("/api/config", {
            "profiles": {
                "local": {"provider": "openai", "base_url": cls.mock_base, "model": "local-chat",
                          "embed_model": "local-embed"},
                "cloud": {"provider": "openai", "base_url": cls.mock_base, "model": "cloud-chat",
                          "embed_model": "cloud-embed"},
            },
            "policy": {"public_ingest_profile": "cloud", "chat_mode": "auto"},
        })
        cls.api("/api/samples", {})
        # 社外秘の文書にしか出ない型番 SX-77 を含む文書
        body = "# 開発メモ\n\n次期型 SX-77 の試作は 12 月に始める。SkyEdge S-2 の後継にあたる。\n".encode()
        req = urllib.request.Request(cls.base + "/api/docs/upload?" + urllib.parse.urlencode(
            {"name": "05_開発メモ.md", "sensitivity": "internal", "folder": "社内/開発"}), data=body, method="POST")
        with _opener.open(req, timeout=30) as res:
            json.loads(res.read())
        cls.wait_indexer()

    @classmethod
    def wait_indexer(cls):
        deadline = time.time() + 90
        while time.time() < deadline:
            st = cls.api("/api/status")["indexer"]
            if not st["current"] and not st["pending"]:
                return
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        websearch.ALLOW_PRIVATE = False
        cls.server.shutdown()
        cls.web.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    @classmethod
    def api(cls, path, body=None, *, method=None):
        req = urllib.request.Request(cls.base + path, method=method or ("POST" if body is not None else "GET"),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            out = json.loads(e.read().decode("utf-8"))
            out["_status"] = e.code
            return out

    def set_web(self, **web):
        self.api("/api/config", {"research": {"web": web}})

    def wait_status(self, rid, statuses, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses:
                return d
            time.sleep(0.2)
        self.fail(f"調査が {statuses} になりません: {d['research']['status']}")

    def plan(self, **body) -> dict:
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質問題", "depth": "shallow", **body})
        self.assertNotIn("error", r, r)
        return self.wait_status(r["research"]["id"], ("plan",))

    def run_plan(self, rid) -> dict:
        self.assertEqual(self.api(f"/api/research/{rid}/start", {})["research"]["status"], "queued")
        d = self.wait_status(rid, ("done", "failed", "stopped"))
        self.assertEqual(d["research"]["status"], "done", d["research"]["error"])
        return d

    # ------------------------------------------------------------ tests
    def test_01_web_off_sends_nothing(self):
        FakeWeb.raw.clear()
        self.set_web(enabled=False, engine="searxng", searxng_url=self.web_base)
        d = self.plan()
        aspects = d["research"]["plan"]["aspects"]
        self.assertFalse(any(a["web"] for a in aspects))
        self.assertNotIn("guard", d["research"])
        # 観点を「社内＋Web」にしても、Web を切ってあれば社内だけになる
        aspects[0]["web"] = True
        r = self.api(f"/api/research/{d['research']['id']}/plan", {"aspects": aspects}, method="PUT")["research"]
        self.assertFalse(r["plan"]["aspects"][0]["web"])
        d = self.run_plan(r["id"])
        self.assertEqual(FakeWeb.raw, [])
        self.assertEqual(d["sent"], [])
        self.assertFalse(any(s["kind"] == "web" for s in d["research"]["sources"]))
        # URL の指定も受け付けない
        bad = self.api("/api/research", {"theme": "SkyEdge S-2", "external": {"urls": [self.web_base + "/page/given"]}})
        self.assertEqual(bad["_status"], 400)
        self.assertIn("Web 検索を入れて", bad["error"])

    def test_02_web_search_adds_external_facts(self):
        FakeWeb.queries.clear()
        FakeWeb.hits.clear()
        self.set_web(enabled=True, engine="searxng", searxng_url=self.web_base)
        d = self.plan()
        r = d["research"]
        web_aspects = [a for a in r["plan"]["aspects"] if a["web"]]
        self.assertEqual([a["title"] for a in web_aspects], ["概要", "品質"])
        self.assertEqual(web_aspects[0]["web_queries"], ["SkyEdge S-2 概要"])
        self.assertEqual(r["guard"], {"SkyEdge S-2 概要": [], "SkyEdge S-2 品質": []})
        self.assertEqual(r["budget"], 10 + 2 * research.web_calls("shallow"))        # 外部の分を足した上限
        before = len(mock_llm.REQUESTS)
        d = self.run_plan(r["id"])
        r = d["research"]
        self.assertLessEqual(r["calls"], r["budget"])
        # 送った検索語だけが偽の検索サーバーに届いた。社内文書の本文は届かない
        self.assertEqual(sorted(FakeWeb.queries), ["SkyEdge S-2 品質", "SkyEdge S-2 概要"])
        for raw in FakeWeb.raw:
            for marker in INTERNAL_MARKERS:
                self.assertNotIn(marker, raw)
        sent = d["sent"]
        self.assertEqual(sorted(x["value"] for x in sent if x["kind"] == "search"), sorted(FakeWeb.queries))
        fetched = [x for x in sent if x["kind"] == "fetch"]
        self.assertTrue(any(x["ok"] and x["value"].endswith("/page/market") for x in fetched))
        self.assertTrue(any(not x["ok"] and x["value"].endswith("/page/missing") for x in fetched))
        # 同じ URL は取り直さない（2 つ目の観点では保存済みのページを使う）
        self.assertEqual(FakeWeb.hits["/page/market"], 1)
        self.assertEqual(FakeWeb.hits["/page/quality"], 1)
        # 外部資料フォルダに公開の文書として保存（ナビ・フッターは捨てる）
        ext = websearch.external_docs()
        self.assertTrue(ext)
        for doc_id, e in ext.items():
            doc = db.get_doc(doc_id)
            self.assertEqual((doc["folder"], doc["sensitivity"]), (websearch.FOLDER, "public"))
            text = "".join(c["text"] for c in db.doc_chunks(doc_id))
            self.assertNotIn(NAV, text)
            self.assertNotIn(FOOT, text)
        # 外部の事实: 引用はページの本文にある。作り話の引用は捨てる
        web_facts = [f for f in d["facts"] if f["origin"] == "web"]
        self.assertTrue([f for f in web_facts if f["verified"]])
        self.assertTrue([f for f in web_facts if not f["verified"]])
        chunks = load_chunks([f["chunk_id"] for f in web_facts if f["verified"]])
        for f in web_facts:
            if f["verified"]:
                self.assertTrue(research.quote_in(f["quote"], chunks[f["chunk_id"]]["text"]), f)
                self.assertTrue(f["url"].startswith(self.web_base), f)
        # 出典: W の印・URL・サイトの種類・取得日。報告書は社内資料と外部に分ける
        web_src = [s for s in r["sources"] if s["kind"] == "web"]
        self.assertTrue(web_src)
        for s in web_src:
            self.assertRegex(s["ref"], r"^W\d+$")
            self.assertTrue(s["url"].startswith(self.web_base))
            self.assertEqual(s["site_type_label"], "その他（個人など）")
            self.assertRegex(s["fetched"], r"^\d{4}-\d\d-\d\d$")
        self.assertIn("[W1]", r["report"])
        self.assertIn("### 社内資料", r["report"])
        self.assertIn("### 外部", r["report"])
        self.assertRegex(r["report"], r"- \[W1\] .*（.*取得日 \d{4}-\d\d-\d\d） http://127\.0\.0\.1")
        self.assertIn("検索語 2 件", r["report"])
        self.assertGreaterEqual(r["stats"]["conflicts"], 1)                      # 食い違いの印
        self.assertIn(research.CONFLICT, r["report"])
        # 社外秘を含む調査: ページの読み取り（外部の資料の段落からの抜き出し）もローカル LLM
        web_reqs = [q for q in mock_llm.REQUESTS[before:] if "Web・" in json.dumps(q["body"], ensure_ascii=False)]
        self.assertTrue(web_reqs)
        self.assertEqual({q["body"]["model"] for q in web_reqs}, {"local-chat"})
        # 書き出し: Markdown は URL つきの引用、Word は外部の表
        with _opener.open(self.base + f"/api/research/{r['id']}/export?format=md", timeout=10) as res:
            md = res.read().decode("utf-8")
        self.assertRegex(md, r"- \[W1\] .* http://127\.0\.0\.1:\d+/page/")
        with _opener.open(self.base + f"/api/research/{r['id']}/export?format=docx", timeout=10) as res:
            xml = docx_parts(res.read())["word/document.xml"]
        self.assertIn("URL・取得日", xml)
        self.assertIn("社内資料", xml)
        # 2 回目: 保存済みのページを使い、取り直さない
        d2 = self.run_plan(self.plan()["research"]["id"])
        self.assertEqual(FakeWeb.hits["/page/market"], 1)
        again = [x["value"] for x in d2["sent"] if x["kind"] == "fetch"]
        self.assertFalse([u for u in again if u.endswith(("/page/market", "/page/quality"))], again)
        self.assertTrue(any(s["kind"] == "web" for s in d2["research"]["sources"]))

    def test_03_internal_only_terms_are_not_sent(self):
        FakeWeb.queries.clear()
        self.set_web(enabled=True, engine="searxng", searxng_url=self.web_base, allow_terms=[])
        internal, public = websearch.term_sets()
        self.assertIn("sx-77", internal)                      # 社外秘の文書にしか出ない
        self.assertNotIn("skyedge s-2", internal)             # 公開の文書にも出る
        d = self.plan()
        aspects = d["research"]["plan"]["aspects"]
        aspects[0]["web_queries"] = ["SX-77 試作 時期", "SkyEdge S-2 後継"]
        r = self.api(f"/api/research/{d['research']['id']}/plan", {"aspects": aspects}, method="PUT")["research"]
        self.assertEqual(r["guard"]["SX-77 試作 時期"], ["SX-77"])
        self.assertEqual(r["guard"]["SkyEdge S-2 後継"], [])
        d = self.run_plan(r["id"])
        self.assertNotIn("SX-77 試作 時期", FakeWeb.queries)
        self.assertTrue(all("SX-77" not in raw for raw in FakeWeb.raw))
        blocked = [x for x in d["sent"] if x["kind"] == "blocked"]
        self.assertEqual([x["value"] for x in blocked], ["SX-77 試作 時期"])
        self.assertIn("送りませんでした", d["research"]["report"])
        # 計画の画面から「外へ出してよい語」に足すと、止めない
        self.api("/api/config", {"research": {"web": {"allow_term": "SX-77"}}})
        self.assertEqual(websearch.guard(["SX-77 試作 時期"], config.load_config()), {"SX-77 試作 時期": []})
        self.set_web(allow_terms=[])

    def test_04_search_failure_falls_back_to_internal(self):
        self.set_web(enabled=True, engine="searxng", searxng_url="http://127.0.0.1:9")      # つながらない
        d = self.plan()
        self.assertTrue(any(a["web"] for a in d["research"]["plan"]["aspects"]))
        d = self.run_plan(d["research"]["id"])
        r = d["research"]
        self.assertIn("[S1]", r["report"])
        missing = r["report"].split("## 資料で分からなかったこと", 1)[1]
        self.assertIn("Web を検索できませんでした", missing)
        self.assertIn("社内の資料だけで書きました", missing)
        self.assertTrue(all(not x["ok"] for x in d["sent"] if x["kind"] == "search"))

    def test_05_given_urls_and_files(self):
        self.set_web(enabled=True, engine="searxng", searxng_url=self.web_base)
        FakeWeb.hits.clear()
        body = "# 他社の調査結果\n\nSkyEdge S-2 の決定事項として、北米での販売開始が 2027 年に決まったと報じられた。\n".encode()
        req = urllib.request.Request(self.base + "/api/docs/upload?" + urllib.parse.urlencode(
            {"name": "deep_research_report.md", "sensitivity": "public", "folder": websearch.FOLDER}),
            data=body, method="POST")
        with _opener.open(req, timeout=30) as res:
            doc = json.loads(res.read())["doc"]
        d = self.plan(external={"urls": [self.web_base + "/page/given"], "doc_ids": [doc["id"]]})
        r = d["research"]
        self.assertEqual(r["external"]["urls"], [self.web_base + "/page/given"])
        for a in r["plan"]["aspects"]:            # 渡した資料はすべての観点の材料（Web 検索はしない）
            a["web"] = False
        r = self.api(f"/api/research/{r['id']}/plan", {"aspects": r["plan"]["aspects"]}, method="PUT")["research"]
        self.assertEqual(r["budget"], 10 + 4 * research.web_calls("shallow"))
        d = self.run_plan(r["id"])
        r = d["research"]
        self.assertEqual(FakeWeb.hits["/page/given"], 1)
        mats = {s["doc_id"] for s in r["sources"] if s["kind"] == "web" and s["material"]}
        self.assertIn(doc["id"], mats)
        self.assertTrue(any(s.get("file") for s in r["sources"] if s["kind"] == "web"))
        self.assertIn("依頼で渡した資料: URL 1 件・ファイル 1 件", r["report"])
        self.assertEqual([x["kind"] for x in d["sent"]], ["fetch"])            # 検索はしていない
        # 社外秘の文書は外部の資料に渡せない（クラウドの調査で社外秘が外へ出ないように）
        secret = next(x for x in self.api("/api/docs")["docs"] if x["sensitivity"] == "internal")
        r = self.api("/api/research", {"theme": "SkyEdge S-2", "external": {"doc_ids": [secret["id"]]}})
        self.assertIn("社外秘の文書のため", r.get("error", ""))
        self.assertNotIn(secret["id"], websearch.external_docs())

    def test_06_duckduckgo_html(self):
        old = (websearch.DDG_HTML_URL, websearch.USE_DDGS)
        websearch.DDG_HTML_URL, websearch.USE_DDGS = self.web_base + "/ddg", False
        try:
            cfg = config.load_config()
            cfg["research"]["web"] = dict(cfg["research"]["web"], enabled=True, engine="duckduckgo", use_proxy=False)
            rows = websearch.search(cfg, "センサー 市場", 5)
            self.assertEqual([r["url"] for r in rows],
                             ["https://www.meti.go.jp/press/2026.html", "https://example.co.jp/products/s2"])
            self.assertEqual(FakeWeb.queries[-1], "センサー 市場")
            # 設定画面の「試しに検索する」
            got = self.api("/api/research/web/test", {"query": "センサー 市場",
                                                      "web": {"engine": "duckduckgo", "use_proxy": False}})
            self.assertTrue(got["ok"], got)
            self.assertEqual(got["count"], 2)
            cfg["research"]["web"]["enabled"] = False
            with self.assertRaises(websearch.WebDisabled):
                websearch.search(cfg, "センサー", 5)
        finally:
            websearch.DDG_HTML_URL, websearch.USE_DDGS = old


if __name__ == "__main__":
    unittest.main()

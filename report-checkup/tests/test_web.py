"""外部の確認: HTTP の検索 → だめならブラウザ、ダウンロードして中身を読む、断られたら人へ回す。"""
from __future__ import annotations

import unittest

from helpers import BROWSER, BROWSER_WHY, fake_web, make_cfg, site
from checkup import refs, sources, web as W
from checkup.web import Web


class Pure(unittest.TestCase):
    def test_private_hosts_are_refused(self):
        for host in ("localhost", "127.0.0.1", "10.1.2.3", "192.168.0.5", "169.254.169.254", "intra", "files.corp", "[::1]"):
            self.assertTrue(W.blocked_host(host), host)
        self.assertEqual(W.blocked_host("203.0.113.9".replace("203.0.113", "93.184.216")), "")
        self.assertEqual(W.blocked_host("127.0.0.1", allow_private=True), "")

    def test_fetch_refuses_private_and_odd_urls(self):
        web = Web(make_cfg())
        for url in ("http://127.0.0.1:1/x", "http://intranet.local/a", "file:///etc/passwd", "ftp://example.org/a"):
            page = web.fetch(url)
            self.assertEqual((page["status"], page["units"]), ("error", []), url)
        self.assertEqual(web.stats["http"], 0)

    def test_unwrap(self):
        self.assertEqual(W.unwrap("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fa&rut=1"), "https://example.org/a")
        self.assertEqual(W.unwrap("/url?q=https://example.org/b&sa=U", "https://www.google.com/search"), "https://example.org/b")
        self.assertEqual(W.unwrap("https://search.yahoo.co.jp/r/FOR=x/RU=https%3A%2F%2Fexample.org%2Fc/RK=0"), "https://example.org/c")

    def test_norm_url(self):
        self.assertEqual(W.norm_url("https://www.example.org/a/#top"), W.norm_url("http://example.org/a"))

    def test_sniff(self):
        self.assertEqual(W.sniff(b"%PDF-1.7 ...", "application/octet-stream", "x"), "pdf")
        self.assertEqual(W.sniff(b"<!doctype html><html>", "", ""), "html")
        self.assertEqual(W.sniff(b"\x00\x01\x02\x03binary", "application/octet-stream", "a.bin"), "")

    def test_honest_user_agent(self):
        self.assertIn("ReportCheckup", W.USER_AGENT)
        from pathlib import Path
        src = Path(W.__file__).read_text(encoding="utf-8")
        for flag in ("AutomationControlled", "excludeSwitches", "useAutomationExtension", "undetected", "stealth"):
            self.assertNotIn(flag, src)      # 自動化の印を消す指定は入れない


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = fake_web.start()
        cls.port = cls.srv.server_address[1]
        cls.site = site(cls.port)

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        fake_web.HITS.clear()
        fake_web.YAHOO_HTTP[0] = True
        self.web = Web(make_cfg(web_port=self.port))

    def tearDown(self):
        self.web.close()

    def test_search_falls_through_engines(self):
        got = self.web.search("協働ロボット 出荷統計")
        self.assertEqual((got["engine"], got["route"], got["error"]), ("yahoo", "http", ""))
        self.assertEqual([t["engine"] for t in got["tried"]], ["duckduckgo", "google", "yahoo"])
        self.assertIn("確認画面", got["tried"][0]["result"])
        self.assertIn("JavaScript", got["tried"][1]["result"])
        self.assertTrue(any(r["url"].endswith("/stats-2024.html") for r in got["results"]))
        self.assertTrue(all("ReportCheckup" in h["ua"] for h in fake_web.HITS))

    def test_search_all_refused_without_browser(self):
        fake_web.YAHOO_HTTP[0] = False
        got = self.web.search("協働ロボット")
        self.assertEqual(got["results"], [])
        self.assertTrue(got["error"])
        self.assertEqual([t["route"] for t in got["tried"]], ["http"] * 3)

    def test_html_page(self):
        page = self.web.fetch(self.site + "/stats-2024.html")
        self.assertEqual((page["status"], page["route"], page["kind"], page["downloaded"]), ("ok", "http", "html", False))
        self.assertIn("12,400台", " ".join(u["text"] for u in page["units"]))

    def test_missing_page(self):
        page = self.web.fetch(self.site + "/nothing.html")
        self.assertEqual(page["status"], "missing")

    def test_forbidden_is_blocked_not_missing(self):
        page = self.web.fetch(self.site + "/labor-outlook.html")
        self.assertEqual((page["status"], page["units"]), ("blocked", []))
        self.assertEqual(page["tried"], [{"route": "http", "result": "HTTP 403"}])

    def test_download_docx(self):
        page = self.web.fetch(self.site + "/files/roi-report.docx")
        self.assertEqual((page["status"], page["kind"], page["downloaded"]), ("ok", "docx", True))
        self.assertEqual(page["filename"], "協働ロボット導入効果調査.docx")
        self.assertIn("3.4年", " ".join(u["text"] for u in page["units"]))
        self.assertEqual(self.web.stats["download"], 1)

    def test_download_pdf(self):
        try:
            import pypdf  # noqa: F401
        except ImportError:
            try:
                import fitz  # noqa: F401
            except ImportError:
                self.skipTest("pypdf が要ります")
        page = self.web.fetch(self.site + "/files/roi-report.pdf")
        self.assertEqual((page["status"], page["kind"], page["downloaded"]), ("ok", "pdf", True))
        self.assertIn("payback", " ".join(u["text"] for u in page["units"]).lower())

    def test_zip_reads_documents_only(self):
        page = self.web.fetch(self.site + "/pack.zip")
        self.assertEqual((page["status"], page["kind"]), ("ok", "zip"))
        text = " ".join(u["text"] for u in page["units"])
        self.assertIn("12,400台", text)
        self.assertNotIn("readme.exe", page["title"])

    def test_meta_refresh(self):
        page = self.web.fetch(self.site + "/redir")
        self.assertEqual(page["status"], "ok")
        self.assertTrue(page["final_url"].endswith("/stats-2024.html"))
        self.assertTrue(page["url"].endswith("/redir"))

    def test_challenge_page_is_blocked(self):
        page = self.web.fetch(self.site + "/challenge")
        self.assertEqual((page["status"], page["units"]), ("blocked", []))
        self.assertIn("突破はしません", page["note"])

    def test_script_only_page(self):
        page = self.web.fetch(self.site + "/js-only")
        self.assertEqual(page["status"], "error")

    def test_too_large(self):
        cfg = make_cfg(web_port=self.port)
        cfg["web"]["max_mb"] = 0
        page = Web(cfg).fetch(self.site + "/stats-2024.html")
        self.assertEqual(page["status"], "error")

    def test_doi(self):
        self.assertEqual(self.web.doi("10.1234/rc.known")["status"], "ok")
        self.assertEqual(self.web.doi("10.99999/rc.sample.0001")["status"], "missing")


class Sources(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = fake_web.start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def run_refs(self, lines: list[str]):
        base = site(self.port)
        text = "本文[1][2][3][4]。\n参考文献\n" + "\n".join(x.replace("{base}", base) for x in lines)
        parsed = refs.parse([{"page": 1, "locator": "p.1", "heading": "", "text": text}])
        web = Web(make_cfg(web_port=self.port))
        try:
            return sources.verify(web, parsed)
        finally:
            web.close()

    def test_statuses(self):
        findings, results = self.run_refs([
            "[1] 協働ロボット協会「協働ロボット出荷統計 2024」 {base}/stats-2024.html",
            "[2] Hayase, R. \"Safety requirements for collaborative robots\", 2016. doi:10.99999/rc.sample.0001",
            "[3] 北浜経済研究所「製造業の人手不足の見通し」 {base}/labor-outlook.html",
            "[4] だれか「まったく別の題名の報告書について」 {base}/stats-2024.html",
        ])
        by = {f["quote"][:3]: f for f in findings}
        verdicts = [f["verdict"] for f in sorted(findings, key=lambda f: f["start"])]
        self.assertEqual(verdicts, ["support", "nosource", "unknown", "review"], [f["reason"] for f in findings])
        self.assertTrue(all(f["check"] == "B" for f in findings))
        self.assertEqual(len(results), 4)
        self.assertTrue(by)

    def test_known_doi_title(self):
        findings, _ = self.run_refs(["[1] Hayase, R. \"Safety requirements for collaborative robots\", 2016. doi:10.1234/rc.known"])
        self.assertEqual([f["verdict"] for f in findings], ["support"])

    def test_title_search_when_no_link(self):
        findings, results = self.run_refs(["[1] 協働ロボット協会「協働ロボット出荷統計 2024」"])
        self.assertEqual([f["verdict"] for f in findings], ["support"], [f["reason"] for f in findings])
        self.assertTrue(next(iter(results.values()))["url"].endswith("/stats-2024.html"))


@unittest.skipUnless(BROWSER, BROWSER_WHY)
class Browser(unittest.TestCase):
    """HTTP で届かないときの切り替え。検索サイトを通ってから目的のページへ行く。"""

    @classmethod
    def setUpClass(cls):
        cls.srv = fake_web.start()
        cls.port = cls.srv.server_address[1]
        cls.site = site(cls.port)
        cls.web = Web(make_cfg(web_port=cls.port, browser=True))

    @classmethod
    def tearDownClass(cls):
        cls.web.close()
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        fake_web.HITS.clear()
        fake_web.YAHOO_HTTP[0] = True

    def hits(self, path: str) -> list[dict]:
        return [h for h in fake_web.HITS if h["path"] == path]

    def test_forbidden_page_opens_through_search(self):
        page = self.web.fetch(self.site + "/labor-outlook.html", hint="製造業の人手不足の見通し")
        self.assertEqual((page["status"], page["route"]), ("ok", "browser"), page["note"])
        self.assertEqual([t["route"] for t in page["tried"]][:2], ["http", "browser"])
        self.assertIn("検索結果から", page["note"])
        visit = [h for h in self.hits("/labor-outlook.html") if "ReportCheckup" not in h["ua"]]
        self.assertTrue(visit)
        # 先に検索サイトの入口を開き、検索し、その結果のページから進んでいる（別のサイトへは Referer に検索サイトだけが載る）
        order = [h["path"] for h in fake_web.HITS if "ReportCheckup" not in h["ua"]]
        self.assertLess(order.index("/google/"), order.index("/google/results"))
        self.assertLess(order.index("/google/results"), order.index("/labor-outlook.html"))
        self.assertTrue(visit[-1]["referer"].startswith(f"http://127.0.0.1:{self.port}/"), visit[-1]["referer"])
        self.assertNotIn("HeadlessChrome/0", visit[-1]["ua"])

    def test_browser_search_when_http_search_is_refused(self):
        fake_web.YAHOO_HTTP[0] = False
        got = self.web.search("協働ロボット 出荷統計")
        self.assertEqual(got["route"], "browser", got["tried"])
        self.assertTrue(any(r["url"].endswith("/stats-2024.html") for r in got["results"]))

    def test_challenge_stays_blocked(self):
        page = self.web.fetch(self.site + "/challenge")
        self.assertEqual((page["status"], page["units"]), ("blocked", []))

    def test_script_page_is_read_in_browser(self):
        page = self.web.fetch(self.site + "/js-only")
        self.assertEqual((page["status"], page["route"]), ("ok", "browser"), page["note"])
        self.assertIn("12,400台", " ".join(u["text"] for u in page["units"]))


if __name__ == "__main__":
    unittest.main()

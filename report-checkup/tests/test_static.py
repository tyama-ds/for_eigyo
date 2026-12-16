"""画面のファイルと配布物（index.html と app.js の対応、start.bat の形、二重起動）。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
BAT = APP_DIR / "start.bat"


class Static(unittest.TestCase):
    def setUp(self):
        self.html = (APP_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.js = (APP_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.css = (APP_DIR / "static" / "style.css").read_text(encoding="utf-8")

    def test_ids_used_by_script_exist(self):
        ids = set(re.findall(r'id="([\w-]+)"', self.html))
        made = set(re.findall(r'id: "(\w+)"', self.js))                       # app.js が自分で作る要素
        used = set(re.findall(r'\$\("(\w+)"\)', self.js))
        self.assertEqual(sorted(used - ids - made), [])
        self.assertEqual(len(ids), len(re.findall(r'id="([\w-]+)"', self.html)), "id が重複している")

    def test_no_outside_resources(self):
        for text in (self.html, self.css):
            self.assertEqual(re.findall(r'(?:src|href)="https?://', text), [])
            self.assertNotIn("@import", text)
        self.assertNotIn("innerHTML", self.js)                                 # 資料の文字は textContent で入れる

    def test_every_verdict_has_icon_and_colour(self):
        sys.path.insert(0, str(APP_DIR))
        from checkup import pipeline
        for v in pipeline.VERDICTS:
            self.assertRegex(self.js, rf'\b{v}: "[^"]+"')                      # 記号（色だけで区別しない）
            self.assertIn(f"--{v}:", self.css)
            self.assertIn(f".ico.{v}", self.css)
            self.assertTrue(pipeline.VERDICT_LABEL[v])

    def test_icons_exist(self):
        """アイコンは index.html の <symbol> だけを使う（名前の打ち間違いは、何も出ないだけで気付きにくい）。"""
        have = set(re.findall(r'<symbol id="i-([\w-]+)"', self.html))
        want = set(re.findall(r'href="#i-([a-z-]+)"', self.html))
        for args in re.findall(r'\bicon\(([^()]*)\)', self.js):              # icon("名前") と icon(条件 ? "a" : "b")
            want.update(re.findall(r'"([a-z-]+)"', args.split(",")[0]))
        want.update(re.findall(r'\bicon: "([\w-]+)"', self.js))               # 設定の節
        for table in re.findall(r'(?:CHECK_ICON|SET_TABS|fileIcon) = (.+)', self.js):
            want.update(x for x in re.findall(r'"([a-z-]+)"', table) if x in have or "-" in x)
        self.assertGreater(len(want), 20)
        self.assertEqual(sorted(want - have), [])

    def test_tabs_point_at_panels(self):
        ids = set(re.findall(r'id="([\w-]+)"', self.html))
        tabs = re.findall(r'<button[^>]*role="tab"[^>]*>', self.html)
        self.assertGreaterEqual(len(tabs), 6)                                  # 点検/設定・手順 2 つ・結果の中 2 つ
        for tab in tabs:
            self.assertIn(re.search(r'aria-controls="([\w-]+)"', tab).group(1), ids, tab)
            self.assertRegex(tab, r'aria-selected="(true|false)"')
        for name in ("showTab", "showStep", "showSub", "showSet"):
            self.assertIn(f"function {name}(", self.js)

    def test_repeats_control(self):
        self.assertRegex(self.html, r'<input type="number" id="repeats" min="1" max="15"')
        self.assertIn("repeats: Number($(\"repeats\").value)", self.js)


class StartBat(unittest.TestCase):
    def setUp(self):
        self.data = BAT.read_bytes()
        self.text = self.data.decode("utf-8")

    def test_crlf_and_no_bom(self):
        # LF だと日本語版 Windows の cmd.exe が「chcp 65001」の行を読み違えて即終了する
        self.assertGreater(self.data.count(b"\r\n"), 0)
        self.assertEqual(self.data.count(b"\n"), self.data.count(b"\r\n"))
        self.assertTrue(self.data.endswith(b"\r\n"))
        self.assertFalse(self.data.startswith(b"\xef\xbb\xbf"))
        rules = (APP_DIR / ".gitattributes").read_text(encoding="utf-8").splitlines()
        self.assertIn("*.bat -text", [line.strip() for line in rules])

    def test_runs_server_next_to_the_bat(self):
        self.assertIn('set "APP=%~dp0server.py"', self.text)
        self.assertIn('"%APP%" --open %*', self.text)
        self.assertIn("title Report Checkup", self.text)
        for line in self.text.splitlines():                                    # ( ) のブロックは使わない（パスの ) で壊れる）
            if not line.lower().startswith("rem"):
                self.assertFalse(line.rstrip().endswith("("), line)
                self.assertFalse(line.lstrip().startswith(")"), line)

    def test_offers_requirements_install(self):
        self.assertIn('-m pip install -r "%~dp0requirements.txt"', self.text)
        self.assertIn("/t 60 /d N", self.text)
        req = (APP_DIR / "requirements.txt").read_text(encoding="utf-8")
        self.assertIn("pypdf", req)
        self.assertIn("selenium", req)


class _Busy(ThreadingHTTPServer):
    allow_reuse_address = False
    daemon_threads = True


class SecondStart(unittest.TestCase):
    """ポートが使用中のとき: 自分がもう動いていれば開くだけで終わり、別物ならやめて理由を出す。"""

    def occupied(self, app):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if app and self.path == "/api/health":
                    body = json.dumps({"app": app}).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                else:
                    self.send_error(404)

            def log_message(self, *args):
                pass

        srv = _Busy(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return srv.server_address[1]

    def run_server(self, port):
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            r = subprocess.run([sys.executable, str(APP_DIR / "server.py"), "--port", str(port), "--data-dir", str(Path(tmp, "data")),
                                "--config", str(Path(tmp, "c.json"))], capture_output=True, timeout=60, env=env, cwd=tmp)
        return r.returncode, (r.stdout + r.stderr).decode("utf-8", "replace")

    def test_already_running(self):
        port = self.occupied("report-checkup")
        code, out = self.run_server(port)
        self.assertEqual(code, 0, out)
        self.assertIn(f"Report Checkup はすでに起動しています: http://127.0.0.1:{port}", out)

    def test_port_used_by_another_app(self):
        port = self.occupied("doc-vault")
        code, out = self.run_server(port)
        self.assertEqual(code, 1, out)
        self.assertIn(f"--port {port + 1}", out)

    def test_reuse_address_is_off_on_windows(self):
        sys.path.insert(0, str(APP_DIR))
        import server
        self.assertEqual(server.Server.allow_reuse_address, os.name != "nt")


if __name__ == "__main__":
    unittest.main()

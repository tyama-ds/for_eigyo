"""模擬の Edge から HTTP 側まで、AWB 独自書式のバックスラッシュと改行を追跡する。"""

import hashlib
import json
import threading
import unittest
import urllib.request
from unittest.mock import Mock, patch

from bridge import edge
from bridge.config import Config
from bridge.pool import BridgeError
from server import Bridge, ThreadingHTTPServer, make_handler


PATH = r"C:\Project-agent\日本語"
COPIED = " \r\n" + json.dumps({
    "awb_protocol": "copilot-json-v1", "kind": "actions",
    "actions": [{"name": "list_directory", "args": {"path": PATH}},
                {"name": "web_search", "args": {"query": '改行\n"引用"'}}],
}, ensure_ascii=False, indent=2) + "\r\n "
RENDERED = COPIED.replace("\\\\", "\\")  # Markdown 表示でパスの \\ が \ になった場合


def expected(text):
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "chars": len(text), "backslashes": text.count("\\")}


class ReplyDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge(Config(backend="edge", windows=1, selector_learning=False, log_dir=""))
        self.bridge._log = Mock()
        self.addCleanup(self.bridge.close)
        w, = self.bridge.pool.workers
        self.w = w
        url = "https://copilot.cloud.microsoft/chat/conversation/example"
        w.driver = Mock(current_url=url, current_window_handle="tab", window_handles=["tab"])
        w._conversation_target = (url, "tab")
        w.new_chat = Mock()
        w._wait_done = Mock()
        w.send = Mock(side_effect=lambda text: w._collect_reply(0, 0))
        row = Mock()
        row.get_attribute.return_value = RENDERED
        self.button = Mock()
        w._controls = lambda role: {"response": [row], "copy_button": [self.button]}.get(role, [])

        self.clip = "別のアプリの内容"

        def write_clip(text):
            self.assertTrue(w.clipboard_lock.locked())
            self.clip = text
            return True

        self.button.click.side_effect = lambda: write_clip(COPIED)
        for name, value in (("_clipboard_write", Mock(side_effect=write_clip)),
                            ("_clipboard_read", Mock(side_effect=lambda driver: self.clip)),
                            ("time", Mock(monotonic=Mock(return_value=0.0)))):
            change = patch.object(edge, name, value)
            change.start()
            self.addCleanup(change.stop)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.bridge))
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def ask(self, *, stream=False, diagnose=True, key="task/A", own=True):
        body = {"messages": [{"role": "system", "content": "copilot-json-v1"},
                             {"role": "user", "content": "確認"}], "stream": stream}
        headers = {"Content-Type": "application/json", "X-Conversation-Id": key}
        if own:
            headers["X-Bridge-Format"] = "own"
        if diagnose:
            headers["X-Bridge-Diagnostics"] = "1"
        req = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions",
                                     data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=5) as response:
            data = response.read().decode()
        if stream:
            events = [json.loads(line[6:]) for line in data.splitlines() if line.startswith("data: {")]
            self.assertFalse(any("bridge_diagnostics" in event for event in events[:-1]))
            text = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
            return text, events[-1].get("bridge_diagnostics")
        result = json.loads(data)
        return result["choices"][0]["message"]["content"], result.get("bridge_diagnostics")

    def test_raw_copy_survives_http_and_sse_even_when_dom_loses_escapes(self):
        with self.assertRaises(json.JSONDecodeError):
            json.loads(RENDERED)
        for stream in (False, True):
            text, trace = self.ask(stream=stream, key=f"task/{int(stream)}")
            self.assertEqual(text, COPIED)
            self.assertEqual(json.loads(text)["actions"][0]["args"]["path"], PATH)
            self.assertEqual(trace, {"source": "clipboard", "clipboard": expected(COPIED),
                                     "read": expected(COPIED), "response": expected(COPIED),
                                     "dom": expected(RENDERED)})
            self.assertEqual(self.bridge._log.call_args.args[0]["bridge_diagnostics"], trace)
            self.assertEqual(self.clip, "別のアプリの内容")
            self.assertIsNone(self.w.reply_diagnostics)

    def test_dom_and_auto_keep_original_source_without_guessing_or_copying(self):
        for mode in ("dom", "auto"):
            self.w.cfg.read_mode = mode
            text, trace = self.ask(key=f"task/{mode}")
            self.assertEqual(text, RENDERED)
            self.assertEqual(trace, {"source": "dom", "read": expected(text),
                                     "dom": expected(text), "response": expected(text)})
        edge._clipboard_read.assert_not_called()
        edge._clipboard_write.assert_not_called()
        self.button.click.assert_not_called()

    def test_copy_failure_reports_dom_fallback_and_never_includes_previous_clip(self):
        edge._clipboard_write.side_effect = lambda _: False
        text, trace = self.ask()
        self.assertEqual(text, RENDERED)
        self.assertEqual(trace["source"], "dom")
        self.assertNotIn("clipboard", trace)
        self.assertEqual(trace["read"], expected(RENDERED))
        self.button.click.assert_not_called()

    def test_malformed_copy_is_not_silently_repaired_or_retried(self):
        self.button.click.side_effect = lambda: edge._clipboard_write(RENDERED)
        text, trace = self.ask()
        self.assertEqual(text, RENDERED)
        self.assertEqual(trace["source"], "clipboard")
        self.assertEqual(trace["read"], trace["response"])
        self.assertEqual(self.w.send.call_count, 1)

    def test_unspecified_source_is_worker_and_diagnostics_require_own_format(self):
        self.w.send.side_effect = lambda text: COPIED
        self.assertEqual(self.ask(), (COPIED, {"source": "worker", "read": expected(COPIED),
                                               "response": expected(COPIED)}))
        self.w.send.side_effect = lambda text: "【最終回答】完了"
        self.assertIsNone(self.ask(key="task/B", own=False)[1])
        self.assertNotIn("bridge_diagnostics", self.bridge._log.call_args.args[0])

    def test_diagnostics_opt_in_never_changes_deduplication(self):
        self.assertIsNotNone(self.ask()[1])
        self.assertEqual(self.ask(diagnose=False), (COPIED, None))
        self.assertEqual(self.ask(diagnose=False, key="task/B"), (COPIED, None))
        self.assertNotIn("bridge_diagnostics", self.bridge._log.call_args.args[0])
        self.assertEqual(self.ask(key="task/B"), (COPIED, None))
        self.assertEqual(self.w.send.call_count, 2)
        self.assertEqual(self.button.click.call_count, 2)

    def test_copy_after_navigation_does_not_return_a_different_conversation(self):
        self.w.reply_diagnostics = {}

        def other_tab():
            self.w.driver.current_url = "https://copilot.cloud.microsoft/chat/conversation/other"
            self.clip = "別の回答"

        self.button.click.side_effect = other_tab
        with self.assertRaises(BridgeError):
            self.w._read_last_reply(0, 0)
        self.assertEqual(self.w.reply_diagnostics, {})
        self.assertEqual(self.clip, "別のアプリの内容")

"""成功したセレクタの保存と、壊れたデータや同時更新からの保護を確認する。"""

import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.selector_cache import SelectorCache  # noqa: E402

HOME = "https://copilot.cloud.microsoft/home"
EDITOR = 'span[data-lexical-editor="true"]'
COPY = 'button[data-testid="CopyResult_2"]'


class SelectorCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "profiles" / "selectors.json"
        self.cache = SelectorCache(self.path)

    def test_persistent_origin_excludes_url_details(self):
        url = "https://COPILOT.cloud.microsoft:443/chat/private-id?user=alice@example.com#fragment"
        self.assertTrue(self.cache.remember(url, {"editor": EDITOR}))
        restarted = SelectorCache(self.path)
        self.assertEqual(restarted.get(HOME, "editor"), EDITOR)
        for other in ("https://m365.cloud.microsoft/chat", "http://copilot.cloud.microsoft/home",
                      "https://copilot.cloud.microsoft:444/home"):
            self.assertEqual(restarted.get(other, "editor"), "")
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")),
                         {"https://copilot.cloud.microsoft": {"editor": EDITOR}})
        with patch("bridge.selector_cache.os.replace") as replace:
            self.assertTrue(restarted.remember(HOME, {"editor": EDITOR}))
            replace.assert_not_called()

    def test_mock_file_isolated_by_hashed_path(self):
        local = "file:///C:/private-folder/a.html"
        self.assertTrue(self.cache.remember(local + "?name=private#fragment", {"editor": EDITOR}))
        self.assertEqual(SelectorCache(self.path).get(local, "editor"), EDITOR)
        self.assertEqual(self.cache.get("file:///C:/private-folder/b.html", "editor"), "")
        self.assertNotIn("private", self.path.read_text(encoding="utf-8"))

    def test_ignore_invalid_roles_urls_and_selectors(self):
        for url in ("", "https://[bad", "https://user:pass@example.org", "https://example.org:bad",
                    "about:blank", "javascript:void(0)", "file://host/share", None):
            self.assertFalse(self.cache.remember(url, {"editor": EDITOR}))
            self.assertEqual(self.cache.get(url, "editor"), "")
        for bad in ("#editor", "input[type=password]", 'div[id="a"] > button', 'input[id="a@example.org"]',
                    'span[data-lexical-editor="false"]', 'span[id="a"], input', 'div[id="' + "a" * 81 + '"]',
                    'script[id="x"]', 'button[aria-label="secret"]', 7, None, []):
            self.assertFalse(self.cache.remember(HOME, {"editor": bad}))
        self.assertFalse(self.cache.remember(HOME, {"delete": COPY}))
        self.assertFalse(self.path.exists())
        self.assertTrue(self.cache.remember(HOME, {"editor": EDITOR, "copy_button": "bad", "delete": COPY}))
        self.assertEqual(self.cache.get(HOME, "editor"), EDITOR)
        self.assertEqual(self.cache.get(HOME, "copy_button"), "")
        self.assertEqual(self.cache.get(HOME, "delete"), "")

    def test_corrupt_or_tampered_file_is_not_trusted(self):
        self.path.parent.mkdir()
        for contents in (b"\xff", b"{", b"[]", b"null", b'{"https://copilot.cloud.microsoft":null}'):
            self.path.write_bytes(contents)
            self.assertEqual(self.cache.get(HOME, "editor"), "")
            self.assertTrue(self.cache.remember(HOME, {"editor": EDITOR}))
            self.assertEqual(self.cache.get(HOME, "editor"), EDITOR)
        tampered = {"https://copilot.cloud.microsoft": {"editor": "input, textarea", "copy_button": COPY},
                    "https://example.org/?secret": {"response": 'div[id="secret"]'}}
        self.path.write_text(json.dumps(tampered), encoding="utf-8")
        self.assertEqual(self.cache.get(HOME, "editor"), "")
        self.assertEqual(self.cache.get(HOME, "copy_button"), COPY)
        self.assertTrue(self.cache.remember(HOME, {"editor": EDITOR}))
        self.assertNotIn("secret", self.path.read_text(encoding="utf-8"))

    def test_concurrent_workers_preserve_other_roles(self):
        roles = {"editor": EDITOR, "copy_button": COPY, "stop_button": 'button[data-tid="Stop-v2"]',
                 "response": 'article[data-automation-id="Answer"]', "model_button": 'div[id="model"]'}
        with ThreadPoolExecutor(max_workers=5) as pool:
            writes = [pool.submit(SelectorCache(self.path).remember, HOME, {role: value})
                      for role, value in roles.items()]
            self.assertTrue(all(f.result() for f in writes))
        self.assertEqual({role: self.cache.get(HOME, role) for role in roles}, roles)

    def test_disabled_or_unwritable_cache_does_not_interrupt_chat(self):
        disabled = SelectorCache(None)
        self.assertTrue(disabled.remember(HOME, {"editor": EDITOR}))
        self.assertEqual(disabled.get(HOME, "editor"), "")
        self.assertTrue(self.cache.remember(HOME, {"editor": EDITOR}))
        with patch("bridge.selector_cache.os.replace", side_effect=PermissionError()):
            self.assertFalse(self.cache.remember(HOME, {"editor": 'div[id="other"]'}))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertEqual(self.cache.get(HOME, "editor"), EDITOR)
        unavailable = SelectorCache(self.path.parent)
        self.assertEqual(unavailable.get(HOME, "editor"), "")
        self.assertFalse(unavailable.remember(HOME, {"editor": EDITOR}))


if __name__ == "__main__":
    unittest.main()

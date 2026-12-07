"""バージョンの検査（App Portal と同じ付け方。README の「バージョン」）。

`docvault/__init__.py` の `__version__`・README の変更履歴の先頭・進捗ファイルの `version` が揃っていること、
App Portal が同じ値を読み取れることを確かめる。
"""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import unittest
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
REPO = APP.parent
sys.path.insert(0, str(APP))

from docvault import __version__  # noqa: E402

SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


def history() -> list[tuple[str, str, str]]:
    """README の変更履歴の (版, 日付, PR) を上から順に返す。"""
    text = (APP / "README.md").read_text(encoding="utf-8")
    part = text.split("### 変更履歴", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\|\s*(\d+\.\d+\.\d+)\s*\|\s*(\d{4}-\d{2}-\d{2})\s*\|\s*([^|]*)\|", part, re.M)
    return [(v, d, pr.strip()) for v, d, pr in rows]


def key(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in SEMVER.match(version).groups())


class TestVersion(unittest.TestCase):
    def test_semver(self):
        self.assertRegex(__version__, SEMVER)

    def test_history_starts_with_current_version(self):
        rows = history()
        self.assertTrue(rows, "README に変更履歴の表が無い")
        self.assertEqual(rows[0][0], __version__, "変更履歴の先頭を __version__ に合わせる")

    def test_history_is_in_order(self):
        rows = history()
        versions = [key(v) for v, _, _ in rows]
        self.assertEqual(versions, sorted(versions, reverse=True), "変更履歴は新しい版から順に並べる")
        self.assertEqual(len(set(versions)), len(versions), "同じ版が2回ある")
        dates = [d for _, d, _ in rows]
        self.assertEqual(dates, sorted(dates, reverse=True), "日付が版の順と食い違っている")
        for v, _, pr in rows:
            self.assertRegex(pr, r"^#\d+(, #\d+)*$", f"v{v} の PR 番号")

    def test_progress_file_has_same_version(self):
        path = REPO / "progress" / "projects" / "doc-vault.json"
        if not path.exists():
            self.skipTest("進捗ファイルが無い")
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")).get("version"), __version__)

    def test_app_portal_reads_same_version(self):
        launcher = REPO / "launcher" / "launcher.py"
        apps_file = REPO / "launcher" / "apps.json"
        if not launcher.exists() or not apps_file.exists():
            self.skipTest("App Portal が無い")
        spec = importlib.util.spec_from_file_location("app_portal_for_test", launcher)
        portal = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(portal)
        apps = json.loads(apps_file.read_text(encoding="utf-8"))
        apps = apps["apps"] if isinstance(apps, dict) else apps
        app = next(a for a in apps if a.get("id") == "doc-vault" or a.get("name") == "Doc Vault")
        found = portal.detect_version(app)
        self.assertEqual(found["version"], __version__)
        self.assertTrue(found["source"].endswith("doc-vault/docvault/__init__.py"), found["source"])


if __name__ == "__main__":
    unittest.main()

"""プログラムが配布版のままかを確かめる仕組み（bridge/integrity.py・tools/verify.py）。

実機での様子: 別の AI がこのフォルダのプログラムを書き換えた後、中継ごと動かなくなった。どこが変わったかを
挙げられるようにする。指紋の一覧（bridge/manifest.json）は、プログラムを変えたら作り直す:

    python tools/verify.py --write
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
# 別プロセスの出力を、どの OS でも UTF-8 で受け取る（Windows の既定は cp932 / cp1252）
UTF8 = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}

from bridge import __version__, integrity  # noqa: E402


class IntegrityTests(unittest.TestCase):
    def copy(self) -> Path:
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        target = base / "copilot-bridge"
        shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns(
            "__pycache__", ".venv", "logs", "config.json", "tests", "tests_browser", "*.pyc"))
        return target

    def test_the_list_of_fingerprints_is_current(self):
        result = integrity.check()
        self.assertTrue(integrity.same(result),
                        "プログラムを変えたら  python tools/verify.py --write  で指紋の一覧を作り直す: "
                        + integrity.summary(result))
        self.assertEqual(result["version"], __version__)
        self.assertEqual(integrity.summary(result), f"配布版（{__version__}）のままです")

    def test_the_program_files_are_all_listed(self):
        names = integrity.listed()
        for name in ("server.py", "start.bat", "bridge/edge.py", "bridge/integrity.py", "tools/verify.py",
                     "config.example.json"):
            self.assertIn(name, names)
        self.assertNotIn("config.json", names)             # 人が変えるものは比べない
        self.assertNotIn("bridge/manifest.json", names)

    def test_a_rewritten_file_is_named(self):
        root = self.copy()
        self.assertTrue(integrity.same(integrity.check(root)))
        path = root / "bridge" / "edge.py"
        path.write_text(path.read_text(encoding="utf-8") + "\n# 別の人が足した行\n", encoding="utf-8")
        result = integrity.check(root)
        self.assertEqual(result["changed"], ["bridge/edge.py"])
        self.assertFalse(integrity.same(result))
        self.assertIn("配布版から書き換えられたファイル: bridge/edge.py", integrity.summary(result))

    def test_line_endings_alone_are_not_a_change(self):
        root = self.copy()
        path = root / "bridge" / "pool.py"
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
        self.assertTrue(integrity.same(integrity.check(root)))

    def test_missing_added_and_broken_files_are_named(self):
        root = self.copy()
        (root / "bridge" / "fake.py").unlink()
        (root / "bridge" / "patched.py").write_text("x = 1\n", encoding="utf-8")
        (root / "bridge" / "session.py").write_text("def broken(:\n", encoding="utf-8")
        result = integrity.check(root)
        self.assertEqual(result["missing"], ["bridge/fake.py"])
        self.assertEqual(result["added"], ["bridge/patched.py"])
        self.assertEqual(result["changed"], ["bridge/session.py"])
        self.assertEqual(len(result["broken"]), 1)
        self.assertIn("bridge/session.py（1 行目", result["broken"][0])
        text = integrity.summary(result)
        for label in ("文法が壊れていて読み込めないファイル", "配布版にあるのに無いファイル", "配布版に無いファイル"):
            self.assertIn(label, text)

    def test_without_the_list_nothing_is_claimed(self):
        root = self.copy()
        (root / "bridge" / "manifest.json").unlink()
        result = integrity.check(root)
        self.assertFalse(result["known"])
        self.assertFalse(integrity.same(result))
        self.assertIn("比べられません", integrity.summary(result))

    def run_tool(self, root, *args):
        return subprocess.run([sys.executable, str(root / "tools" / "verify.py"), *args], capture_output=True,
                              text=True, encoding="utf-8", errors="replace", timeout=60, env=UTF8)

    def test_the_command_reports_and_changes_nothing(self):
        root = self.copy()
        done = self.run_tool(root)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("配布版", done.stdout)
        path = root / "server.py"
        changed = path.read_text(encoding="utf-8") + "\n# changed\n"
        path.write_text(changed, encoding="utf-8")
        done = self.run_tool(root)
        self.assertEqual(done.returncode, 1)
        self.assertIn("server.py", done.stdout)
        self.assertIn("動かなくなったとき", done.stdout)
        self.assertEqual(path.read_text(encoding="utf-8"), changed)   # 見るだけで、元に戻しはしない

    def test_a_program_that_cannot_be_loaded_names_the_changed_files(self):
        """書き換えで文法が壊れたとき、長いエラー表示だけにせず、どのファイルが配布版と違うかを挙げて終わる。"""
        root = self.copy()
        (root / "bridge" / "protocol.py").write_text("def broken(:\n", encoding="utf-8")
        done = subprocess.run([sys.executable, str(root / "server.py"), "--backend", "fake", "--port", "0"],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, env=UTF8)
        self.assertEqual(done.returncode, 1)
        self.assertIn("Copilot Bridge を読み込めません", done.stderr)
        self.assertIn("bridge/protocol.py", done.stderr)
        self.assertIn("動かなくなったとき", done.stderr)


if __name__ == "__main__":
    unittest.main()

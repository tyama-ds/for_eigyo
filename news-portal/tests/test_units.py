"""サーバーを立てずに確かめる単体テスト（Phase 10 の整形・照合の関数）と、ファイルの決まりごと
（標準ライブラリだけで動く・index.html のスクリプトが構文として正しい）。"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402

ENV: support.Env | None = None


def setUpModule():
    global ENV
    ENV = support.Env(llm=False)


def tearDownModule():
    if ENV:
        ENV.close()


class Sections(unittest.TestCase):
    def setUp(self):
        self.S = ENV.server

    def test_clean_sections(self):
        ok = self.S._clean_sections
        self.assertEqual(ok("1. 市場の動き (3〜5項目)\n## 競合（各社2文）\n- 示唆\n\n・注目点 [12]"),
                         (["市場の動き（3〜5項目）", "競合（各社2文）", "示唆", "注目点"], ""))
        self.assertEqual(ok(["A面", 5, None, "B面（補足（入れ子））"])[0], ["A面", "B面（補足（入れ子））"])
        self.assertEqual(ok("CO2 (二酸化炭素) の動向")[0], ["CO2 (二酸化炭素) の動向"])   # 行末が ) でなければ括弧は見出しの一部
        for bad in ("", "\n\n", "（書き方だけ）", "動向\n動向", "動向\n動向のまとめ", "あ" * 41, "見出し（" + "あ" * 160 + "）", 5, None,
                    "\n".join(f"見出し{i}番" for i in range(13))):
            secs, err = ok(bad)
            self.assertTrue(err and not secs, repr(bad)[:40])
        self.assertEqual(ok("a\x00b\tc\r\nd")[0], ["a b c", "d"])   # 制御文字は空白に

    def test_split_join(self):
        S = self.S
        md = "前置きの表\n\n## A ##\n本文a [1]\n\n### 小見出し\nx\n  ## B（補足）\nb\n##\n#### c\n##C"
        pre, secs = S._split_sections(md)
        self.assertEqual(pre, "前置きの表")
        self.assertEqual([s["head"] for s in secs], ["A", "B（補足）"])
        self.assertEqual(secs[0]["body"], "本文a [1]\n\n### 小見出し\nx")
        self.assertEqual(secs[1]["body"], "b\n##\n#### c\n##C")
        joined = S._join_sections(pre, secs)
        self.assertIn("\n## A ##\n", joined)          # 見出しの行は元の書き方のまま戻す
        self.assertIn("\n  ## B（補足）\n", joined)
        self.assertEqual(S._split_sections(joined), (pre, secs))
        self.assertEqual(S._split_sections("## 開発言語は C#\nx")[1][0]["head"], "開発言語は C#")
        self.assertEqual(S._split_sections("見出しの無い本文"), ("見出しの無い本文", []))
        self.assertEqual(S._split_sections(""), ("", []))

    def test_heading_rule(self):
        """「## 見出し」の判定。同じ表（tests/h2_cases.json）を画面のテストでも index.html の mdH2Head に当てる
        （サーバーと画面で見出しの番号がずれると、別の見出しを書き直してしまう）。"""
        cases = json.loads((Path(__file__).resolve().parent / "h2_cases.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases), 15)
        for line, want in cases:
            self.assertEqual(self.S._h2_head(line), want, repr(line[:30]))
        t0 = time.time()   # 空白が長く続く行でも遅くならない（以前の正規表現は 2000 字の空白で数秒かかった）
        self.assertEqual(self.S._h2_head("## 要点" + " " * 200000 + "（補足）")[:2], "要点")
        self.S._split_sections("\n".join("## 見出し" + " " * 20000 + "x" for _ in range(20)))
        self.assertLess(time.time() - t0, 1.0)

    def test_style_note_and_cites(self):
        S = self.S
        self.assertEqual(S._style_note(None), "")
        self.assertEqual(S._style_note({"audience": "x", "length": 3, "instructions": ["a"]}), "")
        note = S._style_note({"audience": "customer", "length": "long", "instructions": " 表は\n使わない ", "request": "競合の比較"})
        self.assertIn("社外の顧客", note)
        self.assertIn("詳しめ", note)
        self.assertIn("利用者の依頼（こういうレポートにしたい）: 競合の比較", note)
        self.assertIn("追加の指示: 表は 使わない", note)
        self.assertTrue(note.endswith("\n"))
        self.assertEqual(S._keep_cites("a [1] b [2][3] c [10]", {1, 3}), ("a [1] b [3] c ", 2))
        self.assertEqual(len(S._clean_style({"instructions": "あ" * 999, "request": "い" * 999})["instructions"]), S.STYLE_INST_MAX)


class EvidenceUnits(unittest.TestCase):
    def setUp(self):
        self.S = ENV.server

    def has(self, num, scale, text):
        S = self.S
        return any(re.search(p, S._ev_norm(text)) for _, p in S._num_patterns(num, scale))

    def test_number_variants(self):
        for num, scale, text, want in [
            ("1.2", "兆", "投資額は1兆2000億円", True), ("1.2", "兆", "１兆２，０００億円", True), ("1.2", "兆", "12000億円", True),
            ("1.2", "兆", "11.2兆円", False), ("1.2", "兆", "1.25兆円", False), ("12000", "億", "1.2兆円", True),
            ("12000", "億", "1兆2000億円", True), ("3.5", "億", "3億5000万円", True), ("300", "億", "300 億円", True),
            ("300", "億", "1300億円", False), ("300", "億", "300万円", False), ("5", "万", "50000台", True), ("5", "万", "50,000台", True),
            ("5", "万", "15万台", False), ("30", "%", "3割増", True), ("30", "%", "30パーセント", True), ("30", "%", "130%", False),
            ("3", "割", "30%", True), ("5", "%", "5％引き上げ", True), ("8", "%", "5%引き上げ", False), ("50000", "", "5万トン", True),
            ("2000", "", "2千人", True), ("45", "", "145人", False), ("45", "", "45人", True), ("4.5", "", "14.5", False),
            # 上の桁の続きには当てない／万の小数と、万をまたぐ数
            ("2000", "億", "1兆2000億円", False), ("5000", "万", "3億5000万円", False), ("12.3", "万", "12万3000人", True),
            ("12.3", "万", "123,000人", True), ("12000", "", "1万2000円", True), ("12000", "", "1.2万円", True), ("123000", "", "12万3000人", True),
        ]:
            self.assertEqual(self.has(num, scale, text), want, (num, scale, text))

    def test_tokens(self):
        S = self.S
        dates, nums, names = S._ev_tokens("2026-10-05と11月3日に約1.2兆円、シェア３０％、CO2を5G並みに3社で2030年までに10月から"
                                          "カーボンニュートラル達成（Nippon Steel・ＪＦＥ）。コストは2倍、45人")
        self.assertEqual([(d["y"], d["m"], d["d"]) for d in dates], [(2026, 10, 5), (0, 11, 3)])
        self.assertEqual([n["token"] for n in nums], ["1.2兆", "30%", "2030年", "45"])
        self.assertEqual(names, ["カーボンニュートラル", "CO2", "Nippon", "Steel", "JFE"])
        self.assertEqual(S._ev_tokens("特になし。3社が2つの案を出した"), ([], [], []))
        self.assertEqual(S._ev_tokens("13月40日")[0], [])   # あり得ない日付は日付として扱わない
        # 複合の数は1つの数に（「2000億」だけを別に探さない）。年月・スラッシュの日付
        tok = lambda t: [n["token"] for n in S._ev_tokens(t)[1]]
        self.assertEqual(tok("1兆2000億円と3億5000万円、12万3000人、1万2000円"), ["1.2兆", "3.5億", "12.3万", "1.2万"])
        self.assertEqual(tok("2030-12 までに、2026/10 から"), ["2030年", "2026年"])
        self.assertEqual([(d["y"], d["m"], d["d"]) for d in S._ev_tokens("2025/10/15 に発表")[0]], [(2025, 10, 15)])
        self.assertEqual(tok("2025/10/15 に発表"), [])

    def test_dates(self):
        S = self.S
        d = {"y": 2026, "m": 10, "d": 5, "token": "2026-10-05"}
        self.assertTrue(S._ev_has_date("", d, "2026-10-05"))
        self.assertFalse(S._ev_has_date("", d, "2025-10-05"))
        self.assertTrue(S._ev_has_date(S._ev_norm("発表は１０月５日だった"), d, "2026-10-01"))
        self.assertTrue(S._ev_has_date("10/05 に発表", d, ""))
        self.assertFalse(S._ev_has_date("10月15日に発表", d, "2026-10-01"))
        self.assertTrue(S._ev_has_num("計画は30年度まで", {"num": "2030", "scale": "", "year": True}))
        self.assertFalse(S._ev_has_num("計画は来年まで", {"num": "2030", "scale": "", "year": True}, "2026-01-01"))


class Files(unittest.TestCase):
    """ファイルの決まりごと。"""

    def test_stdlib_only(self):
        std = set(sys.stdlib_module_names)
        for name in ("server.py", "docgen.py"):
            tree = ast.parse((support.APP_DIR / name).read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module or ""] if isinstance(node, ast.ImportFrom) and not node.level else []
                for m in mods:
                    top = m.split(".")[0]
                    # docgen は同じフォルダ。selenium・pypdf は「入っていれば使う」任意の部品（無くても動く）
                    self.assertTrue(top in std or top in ("docgen", "selenium", "pypdf"), f"{name}: {m} は標準ライブラリではありません")

    def test_page_scripts_parse(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node が無いので構文の確認を省きます")
        html = (support.APP_DIR / "index.html").read_text(encoding="utf-8")
        scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S)
        self.assertGreaterEqual(len(scripts), 2)
        for i, sc in enumerate(scripts):
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / f"s{i}.js"
                f.write_text(sc, encoding="utf-8")
                r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr[:800])

    def test_page_has_no_external_resources(self):
        html = (support.APP_DIR / "index.html").read_text(encoding="utf-8")
        for m in re.finditer(r"<(?:script|link|img|iframe)\b[^>]*\b(?:src|href)=[\"'](https?:)?//", html):
            self.fail("index.html が外部のファイルを読み込んでいます: " + m.group(0)[:120])


if __name__ == "__main__":
    unittest.main()

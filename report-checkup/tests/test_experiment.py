"""誤りを埋め込むデータ作りと、4 条件の集計（tools/experiment.py）。"""
from __future__ import annotations

import random
import sys
import unittest

from helpers import ROOT, make_cfg, mock_llm

sys.path.insert(0, str(ROOT / "tools"))
import experiment as E  # noqa: E402
from checkup.llm import LLM  # noqa: E402


class Build(unittest.TestCase):
    def test_alter_keeps_the_format(self):
        rng = random.Random(1)
        for text in ("出荷台数は12,400台であった。", "回収期間は3.4年であった。", "2024年度の市場規模は820億円となった。", "拠点は3か所である。"):
            got = E.alter(text, rng)
            self.assertNotEqual(got, text)
            self.assertEqual(len(E.N.find_numbers(got)), len(E.N.find_numbers(text)))
        self.assertIn("2024年度", E.alter("2024年度の市場規模は820億円となった。", rng))     # 年は書き換えない
        self.assertRegex(E.alter("出荷台数は12,400台であった。", rng), r"\d{1,3},\d{3}台")
        self.assertRegex(E.alter("回収期間は3.4年であった。", rng), r"\d\.\d年")
        self.assertIsNone(E.alter("数値の無い文である。", rng))

    def test_three_kinds_per_paragraph(self):
        items = E.build(E.SAMPLE, seed=0)
        self.assertEqual(len(items), 3 * len(E.SAMPLE))
        for a, b, c in zip(items[0::3], items[1::3], items[2::3]):
            self.assertEqual((a["kind"], b["kind"], c["kind"]), ("faithful", "altered", "absent"))
            self.assertIn(a["claim"], a["evidence"])
            self.assertNotIn(b["claim"], b["evidence"])
            self.assertNotIn(c["claim"], c["evidence"])
        self.assertEqual(E.build(E.SAMPLE, seed=0), items)                        # 同じ種なら同じデータ

    def test_score(self):
        items = [{"kind": "faithful"}, {"kind": "altered"}, {"kind": "absent"}, {"kind": "altered"}]
        row = lambda *o: {c: {"outcome": x, "quote_bad": False, "flip": 0.5} for c, x in zip(E.CONDITIONS, o)}  # noqa: E731
        results = [row("refute", "refute", "support", "support"), row("support", "invalid", "refute", "refute"),
                   row("support", "nei", "nei", "review"), row("refute", "refute", "refute", "refute")]
        t = E.score(items, results)
        self.assertEqual(t[E.CONDITIONS[0]]["偽の支持率"], 0.667)
        self.assertEqual(t[E.CONDITIONS[0]]["偽の反証率"], 1.0)
        self.assertEqual(t[E.CONDITIONS[1]]["偽の支持率"], 0.0)
        self.assertEqual(t[E.CONDITIONS[2]]["正解率"], 1.0)
        self.assertEqual(t[E.CONDITIONS[3]]["要確認へ回した割合"], 0.25)
        self.assertEqual(t[E.CONDITIONS[3]]["フリップ率"], 0.5)
        self.assertIsNone(t[E.CONDITIONS[2]]["フリップ率"])


class Run(unittest.TestCase):
    def test_four_conditions_with_mock(self):
        srv = mock_llm.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        mock_llm.reset()
        self.addCleanup(mock_llm.reset)
        llm = LLM(make_cfg(srv.server_address[1]))
        items = E.build(E.SAMPLE[:2], seed=0)
        params = {"repeats": 3, "repeat_scope": "all", "use_alt": False, "flip_limit": 0.2}
        results = [E.run_item(llm, it, params, "internal") for it in items]
        self.assertTrue(all(set(r) == set(E.CONDITIONS) for r in results))
        table = E.score(items, results)
        self.assertEqual(table[E.CONDITIONS[3]]["偽の支持率"], 0.0)
        self.assertIn("偽の支持率", E.show(table, len(items)))
        # 引用を作る LLM: 素の判定はそのまま通り、引用の照合を足すと採用されない
        mock_llm.FAKE_QUOTE[0] = True
        mock_llm.NAIVE_FAKE_QUOTE[0] = True
        results = [E.run_item(llm, it, params, "internal") for it in items]
        table = E.score(items, results)
        self.assertEqual(table[E.CONDITIONS[0]]["引用不一致率"], 1.0)
        self.assertTrue(any(r[E.CONDITIONS[0]]["outcome"] in ("support", "refute") for r in results))
        self.assertTrue(all(r[c]["outcome"] not in ("support", "refute") for r in results for c in E.CONDITIONS[1:]))


if __name__ == "__main__":
    unittest.main()

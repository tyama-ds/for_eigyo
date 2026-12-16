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
        """0.4.0 で形を変えた: 1 件の結果は {final 最終判定, votes 各票, flip}、表の 1 マスは {value, num, den}。
        （0.3 までは outcome と quote_bad（先頭の票だけ）で、分子・分母を持っていなかった）"""
        items = [{"kind": "faithful"}, {"kind": "altered"}, {"kind": "absent"}, {"kind": "altered"}]
        row = lambda *o: {c: {"final": x, "votes": [], "flip": 0.5} for c, x in zip(E.CONDITIONS, o)}  # noqa: E731
        results = [row("refute", "refute", "support", "support"), row("support", "invalid", "refute", "refute"),
                   row("support", "nei", "nei", "review"), row("refute", "refute", "refute", "refute")]
        t = E.score(items, results)
        self.assertEqual(t[E.CONDITIONS[0]]["偽の支持率"], {"value": 0.667, "num": 2, "den": 3})
        self.assertEqual(t[E.CONDITIONS[0]]["偽の反証率"], {"value": 1.0, "num": 1, "den": 1})
        self.assertEqual(t[E.CONDITIONS[1]]["偽の支持率"]["value"], 0.0)
        self.assertEqual(t[E.CONDITIONS[2]]["正解率"]["value"], 1.0)
        self.assertEqual(t[E.CONDITIONS[2]]["支持の適合率"], {"value": 1.0, "num": 1, "den": 1})
        self.assertEqual(t[E.CONDITIONS[2]]["反証の再現率"], {"value": 1.0, "num": 2, "den": 2})
        self.assertEqual(t[E.CONDITIONS[0]]["支持の適合率"], {"value": 0.0, "num": 0, "den": 2})
        self.assertEqual(t[E.CONDITIONS[0]]["反証の再現率"], {"value": 0.5, "num": 1, "den": 2})
        self.assertEqual(t[E.CONDITIONS[3]]["保留の割合"], {"value": 0.25, "num": 1, "den": 4})
        self.assertEqual(t[E.CONDITIONS[1]]["保留の割合"], {"value": 0.25, "num": 1, "den": 4})     # 引用不一致で採用しなかった 1 件
        self.assertEqual(t[E.CONDITIONS[3]]["フリップ率"]["value"], 0.5)
        self.assertIsNone(t[E.CONDITIONS[2]]["フリップ率"]["value"])
        self.assertEqual(set(E.DEFINITIONS), set(t[E.CONDITIONS[0]]) - {"票"})        # どの指標にも定義と分母の説明がある


def vote(check: str, raw: str = "found", outcome: str = "support") -> dict:
    return {"conn": "main", "raw": raw, "quote_check": check, "outcome": outcome}


class QuoteRate(unittest.TestCase):
    """生の引用不一致率 = 引用が根拠と一致しなかった票 ÷ 引用の確かめを行った票（念入りでは全部の票）。"""

    def table(self, *vote_lists):
        items = [{"kind": "faithful"} for _ in vote_lists]
        results = [{c: {"final": "support", "votes": list(v), "flip": None} for c in E.CONDITIONS} for v in vote_lists]
        return E.score(items, results)[E.CONDITIONS[3]]

    def test_one_bad_vote_in_four_is_25_percent(self):
        t = self.table([vote("ok"), vote("ok"), vote("bad", outcome="invalid"), vote("ok")])   # 不一致は 3 票目（先頭ではない）
        self.assertEqual(t["生の引用不一致率"], {"value": 0.25, "num": 1, "den": 4})

    def test_bad_votes_after_the_first_are_counted_across_items(self):
        t = self.table([vote("ok"), vote("bad", outcome="invalid")], [vote("ok"), vote("ok"), vote("ok"), vote("bad", outcome="invalid")],
                       [vote("ok"), vote("ok")])
        self.assertEqual(t["生の引用不一致率"], {"value": 0.25, "num": 2, "den": 8})

    def test_nothing_checked_cannot_be_computed(self):
        t = self.table([vote("skip", raw="notfound", outcome="nei"), vote("none", outcome="invalid")],
                       [vote("skip", raw="refused", outcome="refused"), vote("skip", raw="unreadable", outcome="unclear")])
        self.assertEqual(t["生の引用不一致率"], {"value": None, "num": 0, "den": 0})
        self.assertIn("算出不能", E.show({E.CONDITIONS[3]: t}, 2))
        self.assertNotIn("0.0%", E.show({E.CONDITIONS[3]: {"生の引用不一致率": t["生の引用不一致率"]}}, 2))

    def test_unchecked_kinds_are_counted_separately(self):
        votes = [vote("ok"), vote("bad", outcome="invalid"), vote("none", outcome="invalid"),
                 vote("skip", raw="notfound", outcome="nei"), vote("skip", raw="refused", outcome="refused"),
                 vote("skip", raw="unreadable", outcome="unclear")]
        got = E.count_votes(votes)
        self.assertEqual(got, {"votes": 6, "checked": 2, "bad": 1, "missing_quote": 1, "notfound": 1, "refused": 1, "unchecked": 1})
        self.assertEqual(self.table(votes)["生の引用不一致率"], {"value": 0.5, "num": 1, "den": 2})


class Run(unittest.TestCase):
    def test_four_conditions_with_mock(self):
        srv = mock_llm.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        mock_llm.reset()
        self.addCleanup(mock_llm.reset)
        llm = LLM(make_cfg(srv.server_address[1]))
        items = E.build(E.SAMPLE[:2], seed=0)
        params = {"repeats": 3, "repeat_scope": "all", "judges": [], "flip_limit": 0.2}
        results = [E.run_item(llm, it, params, "internal") for it in items]
        self.assertTrue(all(set(r) == set(E.CONDITIONS) for r in results))
        table = E.score(items, results)
        self.assertEqual(table[E.CONDITIONS[3]]["偽の支持率"]["value"], 0.0)
        text = E.show(table, len(items))
        self.assertIn("偽の支持率", text)
        self.assertIn("分母", text)                                                # 指標の定義と分母を一緒に出す
        # 変換前の各票（raw・quote_check）と最終判定（final）を分けて持つ。念入り（条件 4）は全部の票
        deep = [r[E.CONDITIONS[3]] for r in results]
        self.assertTrue(all("final" in d and isinstance(d["votes"], list) for d in deep))
        self.assertTrue(any(len(d["votes"]) == 3 for d in deep))
        self.assertTrue(all({"conn", "raw", "quote_check", "outcome"} <= set(v) for d in deep for v in d["votes"]))
        q = table[E.CONDITIONS[3]]["生の引用不一致率"]
        self.assertEqual((q["value"], q["num"]), (0.0, 0))
        self.assertEqual(q["den"], sum(v["quote_check"] in ("ok", "bad") for d in deep for v in d["votes"]))
        self.assertGreater(q["den"], len(items))                                     # 先頭の票だけを数えていない
        # 引用を作る LLM: 素の判定はそのまま通り、引用の照合を足すと採用されない
        mock_llm.FAKE_QUOTE[0] = True
        mock_llm.NAIVE_FAKE_QUOTE[0] = True
        results = [E.run_item(llm, it, params, "internal") for it in items]
        table = E.score(items, results)
        self.assertEqual(table[E.CONDITIONS[0]]["生の引用不一致率"]["value"], 1.0)
        self.assertEqual(table[E.CONDITIONS[3]]["生の引用不一致率"]["value"], 1.0)
        self.assertTrue(any(r[E.CONDITIONS[0]]["final"] in ("support", "refute") for r in results))
        self.assertTrue(all(r[c]["final"] not in ("support", "refute") for r in results for c in E.CONDITIONS[1:]))

    def test_sample_run_says_it_is_a_mock(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(E.main(["--sample", "--limit", "2", "--repeats", "2"]), 0)
        self.assertIn("実際のモデルの精度ではありません", buf.getvalue())

if __name__ == "__main__":
    unittest.main()

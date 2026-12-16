"""第 4 段階: 根拠の探し方と、複数の接続の判定のまとめ方。

- 主張の値と同じ数字を持つ無関係な段落があっても、正しい値の段落が LLM に届く
- 長い根拠の後ろのほうにある答えも LLM に見せる。引用の確かめは、実際に見せた範囲に対して行う
- 同じモデルの中での揺れ（フリップ率）と、接続の間の食い違いを別々に記録する
- 引用の確かめを通った「支持」と「反証」が両方あれば、回数やフリップ率の設定によらず「要確認」
"""
from __future__ import annotations

import itertools
import unittest

from helpers import make_cfg, mock_llm, prof
from checkup import verifier as V
from checkup.llm import LLM
from test_verifier import OK, STD, claim

TWO = [{"label": "出典 A", "loc": "p.1", "origin": "external", "text": "2024年度の国内出荷台数は12,400台であった。"},
       {"label": "出典 B", "loc": "p.2", "origin": "external", "text": "2024年度の国内出荷台数は11,000台であった（速報値）。"}]
OTHER = {"found": True, "answer": "11,000台", "value": "11,000台", "quote": "2024年度の国内出荷台数は11,000台であった（速報値）。"}
FIRST = {"found": True, "answer": "12,400台", "value": "12,400台", "quote": "2024年度の国内出荷台数は12,400台であった。"}
NOTHING = {"found": False, "answer": "", "value": "", "quote": ""}
FILLER = "この節は調査の方法を説明するための文章であり、対象の企業の選び方と質問票の配り方を順に述べる。"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = mock_llm.start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        mock_llm.reset()
        self.cfg = make_cfg(self.port, alt=True)
        self.llm = LLM(self.cfg)

    def blind(self):
        return [r for r in mock_llm.REQUESTS if "[TASK:rc_blind]" in r["prompt"]]

    def deep(self, c=OK, units=TWO, **params):
        p = {**STD, "depth": "deep", "repeats": 5, "judges": ["alt"], **params}
        p.pop("use_alt", None)
        return V.verify(self.llm, c, units, p, sensitivity="internal")


class Retrieval(Base):
    def test_right_passage_reaches_the_llm_despite_same_number_elsewhere(self):
        c = dict(claim("A社の2024年度の売上高は100億円である。", "A社の売上高（2024年度）はいくつですか", "100億円"),
                 subject="A社", item="売上高", time="2024年度")
        decoys = [f"A社の2024年度の売上高は前年度を上回り、{x}は100億円である。"
                  for x in ("設備投資", "研究開発費", "広告宣伝費", "借入金", "配当の総額", "海外の投資")]
        units = [{"label": "出典", "loc": "", "text": t} for t in decoys + ["A社の2024年度の売上高は500億円であった。"]]
        r = V.verify(self.llm, c, units, STD, sensitivity="internal")
        self.assertIn("売上高は500億円であった", self.blind()[0]["prompt"])
        self.assertEqual(r["verdict"], "refute", r["reason"])
        self.assertIn("500億円", r["reason"])

    def test_query_without_the_value_keeps_years_and_names(self):
        c = dict(claim("A社の2024年度の売上高は100億円である。", "A社の売上高（2024年度）はいくつですか", "100億円"),
                 subject="A社", item="売上高", time="2024年度")
        q = V.tokens(V.blind_query(c))
        self.assertNotIn("100", q)
        self.assertTrue({"2024", "a", "売上", "上高"} <= q, q)

    def test_answer_far_into_a_long_passage_is_shown(self):
        text = FILLER * 30 + "2024年度の国内出荷台数は12,400台であった。" + FILLER * 20
        self.assertGreater(text.index("12,400台"), 1400)
        r = V.verify(self.llm, OK, [{"label": "出典", "loc": "", "text": text}], STD, sensitivity="internal")
        self.assertIn("国内出荷台数は12,400台であった", self.blind()[0]["prompt"])
        self.assertEqual(r["verdict"], "support", r["reason"])

    def test_quote_must_be_in_what_was_shown(self):
        far = "付録の表によると、製品の重量は42kgである。"
        text = far + FILLER * 40 + "2024年度の国内出荷台数は12,400台であった。" + FILLER * 40
        mock_llm.OVERRIDE["rc_blind"] = lambda prompt, model: {"found": True, "answer": "12,400台", "value": "12,400台", "quote": far}
        r = V.verify(self.llm, OK, [{"label": "出典", "loc": "", "text": text}], STD, sensitivity="internal")
        self.assertNotIn(far, self.blind()[0]["prompt"])                 # LLM に見せていない範囲
        self.assertEqual((r["votes"][0]["outcome"], r["votes"][0]["quote_check"]), ("invalid", "bad"))
        self.assertEqual(r["verdict"], "weak")

    def test_long_passages_are_cut_with_overlap(self):
        text = "".join(f"第{i}文は説明である。" for i in range(400))
        parts = V.chunks({"label": "出典", "loc": "p.3", "text": text, "origin": "external"})
        self.assertGreater(len(parts), 3)
        self.assertTrue(all(len(p["text"]) <= V.CHUNK + 40 and p["origin"] == "external" and p["loc"] == "p.3" for p in parts))
        for a, b in zip(parts, parts[1:]):
            self.assertTrue(a["text"][-40:] in b["text"] or b["text"][:40] in a["text"])        # 切れ目の文は、両方にある
        self.assertIn(text[-30:], parts[-1]["text"])


class Agreement(Base):
    def test_support_and_refute_together_are_review_whatever_the_counts(self):
        mock_llm.OVERRIDE["rc_blind"] = lambda prompt, model: OTHER if model == "alt-model" else FIRST
        for limit in (0.2, 0.9):
            r = self.deep(flip_limit=limit)
            self.assertEqual([v["outcome"] for v in r["votes"]], ["support"] * 5 + ["refute"])
            self.assertEqual((r["verdict"], r["code"]), ("review", "conflict"), r["reason"])
            self.assertEqual(r["flip"], 0.0)                              # 主のモデルの中では揺れていない
            self.assertEqual([(s["conn"], s["outcome"]) for s in r["split"]], [("alt", "refute")])
            sides = {e["side"]: e for e in r["evidence"]}
            self.assertEqual(set(sides), {"support", "refute"})
            self.assertIn("12,400台", sides["support"]["quote"])
            self.assertIn("11,000台", sides["refute"]["quote"])
            self.assertEqual((sides["support"]["conns"], sides["refute"]["conns"]), (["main"], ["alt"]))
            self.assertIn("main", r["reason"])
            self.assertIn("alt", r["reason"])

    def test_refute_inside_one_model_is_review_too(self):
        n = itertools.count(1)
        mock_llm.OVERRIDE["rc_blind"] = lambda prompt, model: OTHER if next(n) == 3 else FIRST
        r = self.deep(judges=[], flip_limit=0.5)
        self.assertEqual(sorted(v["outcome"] for v in r["votes"]), ["refute"] + ["support"] * 4)
        self.assertEqual((r["verdict"], r["code"], r["flip"]), ("review", "conflict", 0.2), r["reason"])

    def test_unanimous(self):
        r = self.deep(units=TWO[:1])
        self.assertEqual((r["verdict"], r["code"], r["flip"], r["split"]), ("support", "match", 0.0, []))
        self.assertEqual([(b["conn"], b["role"], b["votes"]) for b in r["by_conn"]],
                         [("main", "main", {"support": 5}), ("alt", "other", {"support": 1})])
        self.assertEqual(r["evidence"][0]["side"], "support")

    def test_flips_and_splits_are_recorded_separately(self):
        def flaky():
            n = itertools.count(1)

            def answer(prompt, model):
                if model == "alt-model":
                    return NOTHING
                return NOTHING if next(n) == 4 else None
            return answer
        mock_llm.OVERRIDE["rc_blind"] = flaky()
        r = self.deep(units=TWO[:1])
        self.assertEqual((r["verdict"], r["flip"]), ("support", 0.2), r["reason"])      # 主のモデル 5 回のうち 1 回（上限 20% 以内）
        self.assertEqual([(s["conn"], s["outcome"]) for s in r["split"]], [("alt", "nei")])
        self.assertIn("alt", r["reason"])
        mock_llm.OVERRIDE["rc_blind"] = flaky()
        r = self.deep(units=TWO[:1], flip_limit=0.1)                    # 上限は、同じモデルの揺れに効く
        self.assertEqual((r["verdict"], r["code"]), ("review", "split"))

    def test_another_connection_saying_not_found_does_not_overturn(self):
        """別の接続が「根拠に無い」と答えただけでは、主のモデルの判定を変えない（食い違いとして記録する）。"""
        mock_llm.ALT_SAYS_NEI[0] = True
        r = self.deep(units=TWO[:1], repeats=2)
        self.assertEqual((r["verdict"], r["flip"]), ("support", 0.0))
        self.assertEqual([(s["conn"], s["outcome"]) for s in r["split"]], [("alt", "nei")])

    def test_vote_with_a_made_up_quote_is_not_a_counter_vote(self):
        fake = {"found": True, "answer": "9,999台", "value": "9,999台", "quote": "2024年度の国内出荷台数は9,999台であった。"}
        mock_llm.OVERRIDE["rc_blind"] = lambda prompt, model: fake if model == "alt-model" else None
        r = self.deep(units=TWO[:1])
        self.assertEqual(r["votes"][-1]["outcome"], "invalid")
        self.assertEqual((r["verdict"], r["code"]), ("support", "match"), r["reason"])   # 引用の無い「反証」は、反証に数えない
        self.assertEqual([(s["conn"], s["outcome"]) for s in r["split"]], [("alt", "invalid")])

    def test_failure_of_another_connection_keeps_the_main_verdict(self):
        prof(self.cfg, "alt").update(base_url="http://127.0.0.1:9/v1", timeout=2)
        r = V.verify(LLM(self.cfg), OK, TWO[:1], {**STD, "depth": "deep", "repeats": 2, "judges": ["alt"]}, sensitivity="internal")
        self.assertEqual((r["verdict"], len(r["votes"]), r["flip"]), ("support", 2, 0.0))
        self.assertIn("別の接続（alt）の判定は取れませんでした", r["reason"])
        failed = [b for b in r["by_conn"] if b["conn"] == "alt"][0]
        self.assertTrue(failed["failed"])
        self.assertEqual(r["split"], [])

    def test_same_model_name_is_not_called_independent(self):
        r = self.deep(units=TWO[:1])
        self.assertFalse([b for b in r["by_conn"] if b["conn"] == "alt"][0]["same_model"])
        self.assertNotIn("同じモデル名", r["note"])
        prof(self.cfg, "alt")["model"] = "mock"                          # 接続は別だが、モデル名は主と同じ
        r = V.verify(LLM(self.cfg), OK, TWO[:1], {**STD, "depth": "deep", "repeats": 2, "judges": ["alt"]}, sensitivity="internal")
        alt = [b for b in r["by_conn"] if b["conn"] == "alt"][0]
        self.assertTrue(alt["same_model"])
        self.assertIn("同じモデル名", r["note"])

if __name__ == "__main__":
    unittest.main()

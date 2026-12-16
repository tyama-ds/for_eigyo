"""検証役の 4 層: 引用の照合・反証にも引用・目隠し・繰り返しと別モデル。主張の抜き出し。"""
from __future__ import annotations

import unittest

from helpers import make_cfg, mock_llm, prof
from checkup import claims as C, verifier as V
from checkup.llm import LLM, PolicyError

UNITS = [{"label": "根拠", "loc": "本文", "text": "2024年度の国内出荷台数は12,400台であった。"},
         {"label": "根拠", "loc": "本文", "text": "導入企業の平均の投資回収期間は3.4年であった。"},
         {"label": "根拠", "loc": "本文", "text": "協働ロボットの安全の技術仕様は2016年に発行された。"}]


def claim(quote: str, question: str, value: str, cid: str = "C1", kind: str = "number") -> dict:
    return {"id": cid, "page": 1, "start": 0, "end": len(quote), "quote": quote, "kind": kind, "subject": "", "item": "",
            "value": value, "unit": "", "time": "", "question": question, "cites": [], "urls": []}


OK = claim("2024年度の国内出荷台数は12,400台である。", "国内出荷台数（2024年度）はいくつですか", "12,400台")
BAD = claim("導入企業の平均の投資回収期間は2.8年である。", "導入企業の平均の投資回収期間はいくつですか", "2.8年", "C2")
NONE = claim("中小企業の導入率は2024年に18%に達した。", "中小企業の導入率（2024年）はいくつですか", "18%", "C3")
STD = {"depth": "standard", "repeats": 5, "repeat_scope": "support", "use_alt": True, "flip_limit": 0.2}
# テストでは use_alt=True を「別モデルは alt」、False を「別モデルなし」と読み替える（verify が見るのは judges）


class Layers(unittest.TestCase):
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
        self.llm = LLM(make_cfg(self.port, alt=True))

    def verify(self, c, **params):
        p = {**STD, **params}
        p.setdefault("judges", ["alt"] if p.pop("use_alt") else [])
        return V.verify(self.llm, c, UNITS, p, sensitivity="internal")

    def blind_calls(self):
        return [r for r in mock_llm.REQUESTS if "[TASK:rc_blind]" in r["prompt"]]

    # --- 層 3: 目隠し。主張の値は LLM に見せず、数値はプログラムで比べる

    def test_support_and_refute(self):
        r = self.verify(OK)
        self.assertEqual((r["verdict"], r["flip"], len(r["votes"])), ("support", None, 1))
        self.assertIn("12,400台", r["evidence"][0]["quote"])
        r = self.verify(BAD)
        self.assertEqual(r["verdict"], "refute")
        self.assertIn("3.4年", r["reason"])
        self.assertIn("2.8年", r["reason"])
        self.assertIn("3.4年", r["evidence"][0]["quote"])          # 層 2: 反証にも根拠の引用がある

    def test_blind_prompt_hides_the_claim(self):
        self.verify(BAD)
        prompt = self.blind_calls()[0]["prompt"]
        self.assertIn("導入企業の平均の投資回収期間はいくつですか", prompt)
        self.assertNotIn("2.8年", prompt)
        self.assertEqual(len([r for r in mock_llm.REQUESTS if "[TASK:rc_compare]" in r["prompt"]]), 0)   # 数値は LLM に比べさせない

    def test_other_period_is_not_a_refutation(self):
        c = dict(claim("市場規模は2022年度に640億円であった。", "市場規模（2022年度）はいくつですか", "640億円"), time="2022年度")
        units = [{"label": "根拠", "loc": "", "text": "国内の協働ロボットの市場規模は2024年度に820億円となった。"}]
        r = V.verify(self.llm, c, units, STD, sensitivity="internal")
        self.assertEqual(r["verdict"], "weak")
        self.assertIn("別の時点", r["reason"])
        # 同じ時点の、違う値は反証（0.4.0: 時点は主張の文そのものから読むので、文も 2024年度 にする）
        same = dict(claim("市場規模は2024年度に640億円であった。", "市場規模（2024年度）はいくつですか", "640億円"), time="2024年度")
        r = V.verify(self.llm, same, units, STD, sensitivity="internal")
        self.assertEqual(r["verdict"], "refute")

    def test_not_in_evidence_is_weak(self):
        r = self.verify(NONE)
        self.assertEqual((r["verdict"], r["votes"][0]["outcome"]), ("weak", "nei"))

    def test_no_related_passage(self):
        r = V.verify(self.llm, OK, [{"label": "根拠", "loc": "", "text": "weather forecast for tomorrow is sunny"}], STD,
                     sensitivity="internal")
        self.assertEqual((r["verdict"], r["votes"]), ("weak", []))
        self.assertEqual(self.blind_calls(), [])

    # --- 層 1・2: 引用が根拠に無い判定は採用しない

    def test_made_up_quote_is_not_used(self):
        mock_llm.FAKE_QUOTE[0] = True
        for c in (OK, BAD):
            r = self.verify(c)
            self.assertEqual((r["verdict"], r["votes"][0]["outcome"], r["evidence"]), ("weak", "invalid", []))
            self.assertIn("引用が根拠にありません", r["reason"])

    # --- 層 4: 繰り返しと別モデル

    def test_repeats_follow_the_parameter(self):
        for n in (1, 3, 7):
            mock_llm.reset()
            r = self.verify(OK, depth="deep", repeats=n, use_alt=False)
            self.assertEqual(len(r["votes"]), n)
            self.assertEqual(len(self.blind_calls()), n)
            self.assertEqual((r["verdict"], r["flip"]), ("support", None if n == 1 else 0.0))

    def test_alt_model_adds_one_vote(self):
        r = self.verify(OK, depth="deep", repeats=3, use_alt=True)
        self.assertEqual(len(r["votes"]), 4)
        self.assertEqual(sorted(c["model"] for c in self.blind_calls()), ["alt-model", "mock", "mock", "mock"])
        self.assertEqual(r["votes"][-1]["model"], self.llm.label("alt"))

    def test_every_other_connection_votes_once(self):
        """別モデルは何個でも: それぞれ 1 回ずつ、主のモデルの繰り返しと同時に判定する。"""
        cfg = make_cfg(self.port, alt=True)
        for pid in ("third", "off"):
            cfg["llm"]["profiles"].append(dict(prof(cfg, "alt"), id=pid, name=pid, model=pid + "-model"))
        prof(cfg, "off")["enabled"] = False
        mock_llm.NEI_MODELS.add("third-model")
        r = V.verify(LLM(cfg), OK, UNITS, {**STD, "depth": "deep", "repeats": 3, "judges": ["alt", "third", "off", "gone"]},
                     sensitivity="internal")
        self.assertEqual(sorted(c["model"] for c in self.blind_calls()), ["alt-model", "mock", "mock", "mock", "third-model"])
        self.assertEqual([v["model"] for v in r["votes"]], ["main", "main", "main", "alt", "third"])
        self.assertEqual([v["outcome"] for v in r["votes"]], ["support"] * 4 + ["nei"])
        # 0.4.0: フリップ率は主のモデルの繰り返しの中だけで数える。別の接続の違う結果は split に記録する
        self.assertEqual((r["verdict"], r["flip"]), ("support", 0.0))
        self.assertEqual([(x["conn"], x["outcome"]) for x in r["split"]], [("third", "nei")])

    def test_only_supports_are_repeated_by_default(self):
        r = self.verify(BAD, depth="deep", repeats=5)
        self.assertEqual(len(r["votes"]), 1)
        r = self.verify(BAD, depth="deep", repeats=5, repeat_scope="all", use_alt=False)
        self.assertEqual((len(r["votes"]), r["verdict"], r["flip"]), (5, "refute", 0.0))

    def test_standard_never_repeats(self):
        r = self.verify(OK, depth="standard", repeats=9)
        self.assertEqual(len(r["votes"]), 1)

    def test_repeat_uses_temperature(self):
        self.verify(OK, depth="deep", repeats=3, use_alt=False, repeat_temperature=0.6)
        self.assertEqual([c["temperature"] for c in self.blind_calls()], [0.0, 0.6, 0.6])

    def test_split_votes_go_to_review(self):
        mock_llm.NEI_EVERY[0] = 2                       # 2 回に 1 回「根拠に無い」
        r = self.verify(OK, depth="deep", repeats=5, use_alt=False)
        self.assertEqual(r["verdict"], "review")          # 割れても「根拠不足」には倒さない
        self.assertEqual(r["flip"], 0.4)
        self.assertIn("フリップ率 40%", r["reason"])

    def test_one_dissent_within_limit(self):
        """0.4.0 で期待を変えた: 上限（flip_limit）は同じモデルの揺れに効く。別の接続が「根拠に無い」と答えただけでは、
        主のモデルの判定を変えず、食い違いとして記録する（0.3 までは、別モデルの 1 票もフリップ率に入れていた）。"""
        mock_llm.ALT_SAYS_NEI[0] = True
        r = self.verify(OK, depth="deep", repeats=5, use_alt=True)
        self.assertEqual((r["verdict"], r["flip"]), ("support", 0.0))
        self.assertEqual([(x["conn"], x["outcome"]) for x in r["split"]], [("alt", "nei")])
        self.assertIn("別の接続（alt: 根拠不足）", r["reason"])
        r = self.verify(OK, depth="deep", repeats=5, use_alt=True, flip_limit=0.1)
        self.assertEqual(r["verdict"], "support")
        mock_llm.reset()
        mock_llm.NEI_EVERY[0] = 5                       # 主のモデルの 5 回に 1 回が違う（20%）
        r = self.verify(OK, depth="deep", repeats=5, use_alt=False)
        self.assertEqual((r["verdict"], r["flip"]), ("support", 0.2))
        self.assertIn("5 回のうち", r["reason"])
        mock_llm.reset()
        mock_llm.NEI_EVERY[0] = 5
        self.assertEqual(self.verify(OK, depth="deep", repeats=5, use_alt=False, flip_limit=0.1)["verdict"], "review")

    def test_alt_failure_keeps_main_votes(self):
        cfg = make_cfg(self.port, alt=True)
        prof(cfg, "alt").update(base_url="http://127.0.0.1:9/v1", timeout=2)
        r = V.verify(LLM(cfg), OK, UNITS, {**STD, "depth": "deep", "repeats": 2, "judges": ["alt"]}, sensitivity="internal")
        self.assertEqual((r["verdict"], len(r["votes"])), ("support", 2))
        self.assertIn("別の接続（alt）の判定は取れませんでした", r["reason"])     # 0.4.0: 「別モデル」と断定しない言い方にした

    def test_tally(self):
        votes = [{"outcome": o} for o in ("support", "support", "support", "nei", "refute")]
        top, flip, detail = V.tally(votes)
        self.assertEqual((top, flip), ("support", 0.4))
        self.assertIn("支持 3", detail)

    # --- 比較用の素の判定（実験の条件 1・2）

    def test_naive(self):
        v = V.judge_naive(self.llm, BAD["quote"], UNITS, sensitivity="internal", check_quote=False)
        self.assertEqual((v["outcome"], v["quote_ok"]), ("refute", True))

    # --- 資料を外へ出さない

    def test_internal_text_never_goes_to_cloud(self):
        cfg = make_cfg(self.port)
        prof(cfg)["location"] = "cloud"
        with self.assertRaises(PolicyError):
            LLM(cfg).chat("社外秘の本文", sensitivity="internal")
        self.assertEqual(mock_llm.REQUESTS, [])
        self.assertTrue(LLM(cfg).chat("公開の本文", sensitivity="public"))


class Extract(unittest.TestCase):
    PAGES = [{"page": 1, "locator": "p.1", "heading": "", "text":
              "導入の効果\n導入企業の平均の投資回収期間は2.8年である[2]。\n人手不足を背景に、導入は今後も進むと考えられる。\n"
              "国内の導入事業所は2024年度末に9,300か所である。"}]

    @classmethod
    def setUpClass(cls):
        cls.srv = mock_llm.start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        mock_llm.reset()
        self.llm = LLM(make_cfg(self.srv.server_address[1]))

    def test_claims_point_into_the_text(self):
        got, stats = C.extract(self.llm, self.PAGES, sensitivity="internal")
        text = self.PAGES[0]["text"]
        self.assertEqual([c["id"] for c in got], ["C1", "C2", "C3"])
        for c in got:
            self.assertEqual(text[c["start"]:c["end"]], c["quote"])
        self.assertEqual([c["kind"] for c in got], ["number", "opinion", "number"])
        self.assertEqual(got[0]["cites"], [2])
        self.assertEqual(stats["dropped"], 0)

    def test_sentence_not_in_text_is_dropped(self):
        mock_llm.BAD_EXTRACT[0] = True
        got, stats = C.extract(self.llm, self.PAGES, sensitivity="internal")
        self.assertEqual(stats["dropped"], 1)
        self.assertTrue(all(c["quote"] in self.PAGES[0]["text"] for c in got))

    def test_question_must_not_leak_the_value(self):
        c = {"quote": "売上は120億円である。", "kind": "number", "subject": "当社", "item": "売上", "value": "120億円",
             "time": "2024年度", "question": "売上は120億円ですか"}
        self.assertTrue(C._leaks(c["question"], c["value"]))
        q = C.fallback_question(c)
        self.assertNotIn("120", q)
        self.assertIn("売上", q)


if __name__ == "__main__":
    unittest.main()

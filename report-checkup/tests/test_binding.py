"""数値と、その意味（項目・対象・時点・条件）の取り違え（第 2 段階）。

モック LLM の目隠しの答えをテストが決め（mock_llm.OVERRIDE）、プログラムが「引用のどの数値が、
どの項目・時点の値か」を確かめてから比べることを見る。正しく支持・反証できる例を、取り違えの例と対にする。
"""
from __future__ import annotations

import unittest

from helpers import make_cfg, mock_llm
from checkup import bind as B, claims as C, numbers as N, verifier as V
from checkup.llm import LLM

STD = {"depth": "standard", "repeats": 1, "repeat_scope": "support", "judges": [], "flip_limit": 0.2}


def claim(quote, value, *, subject="", item="", time="", question="", kind="number", cid="C1"):
    question = question or f"{subject}{'の' if subject and item else ''}{item}{'（' + time + '）' if time else ''}はいくつですか"
    return {"id": cid, "page": 1, "start": 0, "end": len(quote), "quote": quote, "kind": kind, "subject": subject,
            "item": item, "value": value, "unit": "", "time": time, "question": question, "cites": [], "urls": []}


def units(*texts):
    return [{"label": "根拠", "loc": "", "text": t} for t in texts]


def says(value, quote, answer=""):
    """目隠しの判定で、LLM がこう答える。"""
    return lambda prompt, model: {"found": True, "answer": answer or quote, "value": value, "quote": quote}


class Base(unittest.TestCase):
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

    def verify(self, c, evidence, blind=None):
        if blind:
            mock_llm.OVERRIDE["rc_blind"] = blind
        return V.verify(self.llm, c, units(*evidence) if isinstance(evidence, (list, tuple)) else units(evidence), STD,
                        sensitivity="internal")


SALES = "A社の2024年度売上高は500億円、営業利益は100億円であった。"
MARKET = "市場規模は、2024年度は3兆円、2025年度は4兆円である。"


class Required(Base):
    """修正仕様書の必須の回帰テスト 1〜7。"""

    def test_1_other_items_number_is_not_support(self):
        c = claim("A社の2024年度売上高は100億円である。", "100億円", subject="A社", item="売上高", time="2024年度")
        r = self.verify(c, SALES, says("500億円", SALES, "A社の2024年度の売上高は500億円"))
        self.assertEqual(r["verdict"], "refute", r["reason"])
        self.assertIn("500億円", r["reason"])
        self.assertEqual(r["evidence"][0]["value"], "500億円")

    def test_2_llm_returning_the_other_items_number_is_not_support(self):
        c = claim("A社の2024年度売上高は100億円である。", "100億円", subject="A社", item="売上高", time="2024年度")
        r = self.verify(c, SALES, says("100億円", SALES, "A社の2024年度の売上高は100億円"))
        self.assertEqual((r["verdict"], r["votes"][0]["outcome"]), ("review", "unclear"), r["reason"])
        self.assertIn("営業利益", r["reason"])

    def test_3_right_number_is_support(self):
        c = claim("A社の2024年度売上高は500億円である。", "500億円", subject="A社", item="売上高", time="2024年度")
        r = self.verify(c, SALES, says("500億円", SALES))
        self.assertEqual(r["verdict"], "support", r["reason"])
        self.assertEqual(r["evidence"][0]["value"], "500億円")

    def test_4_other_years_number_is_not_support(self):
        c = claim("2025年度の市場規模は3兆円である。", "3兆円", item="市場規模", time="2025年度")
        r = self.verify(c, MARKET, says("4兆円", MARKET, "2025年度の市場規模は4兆円"))
        self.assertEqual(r["verdict"], "refute", r["reason"])
        self.assertIn("4兆円", r["reason"])

    def test_5_only_another_year_is_neither(self):
        only = "市場規模は、2024年度は3兆円である。"
        c = claim("2025年度の市場規模は3兆円である。", "3兆円", item="市場規模", time="2025年度")
        r = self.verify(c, only, says("3兆円", only))
        self.assertEqual(r["verdict"], "weak", r["reason"])
        self.assertIn("別の時点", r["reason"])

    def test_6_wrongly_extracted_value_is_noticed(self):
        text = "A社の2024年度売上高は1,200億円である。"
        mock_llm.OVERRIDE["rc_extract"] = lambda prompt, model: {"claims": [
            {"quote": text, "kind": "number", "subject": "A社", "item": "売上高", "value": "120億円", "unit": "億円",
             "time": "2024年度", "question": "A社の売上高（2024年度）はいくつですか"}]}
        got, stats = C.extract(self.llm, [{"page": 1, "locator": "p.1", "heading": "", "text": text}], sensitivity="internal",
                               min_chars=1)
        self.assertEqual(len(got), 1)
        self.assertEqual((got[0]["value"], stats["fixed"]), ("1,200億円", 1))            # 本文の値に直し、直したことを残す
        self.assertIn("120億円", got[0]["fixed"])
        wrong = "A社の2024年度売上高は120億円であった。"
        r = self.verify(got[0], wrong, says("120億円", wrong))
        self.assertEqual(r["verdict"], "refute", r["reason"])                         # 120億円の主張として支持しない
        # 文の中に候補が 2 つあって決められないときは、照合せずに「要確認」へ回す
        text2 = "売上高は1,200億円、営業利益は300億円である。"
        mock_llm.OVERRIDE["rc_extract"] = lambda prompt, model: {"claims": [
            {"quote": text2, "kind": "number", "subject": "", "item": "売上高", "value": "120億円", "question": "売上高はいくつですか"}]}
        got, stats = C.extract(self.llm, [{"page": 1, "locator": "p.1", "heading": "", "text": text2}], sensitivity="internal",
                               min_chars=1)
        self.assertEqual((len(got), stats["unsure"]), (1, 1))
        self.assertIn("120億円", got[0]["unsure"])
        mock_llm.REQUESTS.clear()
        r = self.verify(got[0], "売上高は120億円であった。")
        self.assertEqual(r["verdict"], "review", r["reason"])
        self.assertEqual(mock_llm.REQUESTS, [])                                        # 誤った値で根拠に当てない

    def test_7_several_claims_in_one_sentence_are_kept(self):
        text = "A社の2024年度の売上高は500億円、営業利益は100億円、従業員数は1,200人である。"
        row = lambda item, value: {"quote": text, "kind": "number", "subject": "A社", "item": item, "value": value,  # noqa: E731
                                   "time": "2024年度", "question": f"A社の{item}（2024年度）はいくつですか"}
        mock_llm.OVERRIDE["rc_extract"] = lambda prompt, model: {"claims": [
            row("売上高", "500億円"), row("営業利益", "100億円"), row("従業員数", "1,200人"), row("売上高", "500億円")]}
        got, stats = C.extract(self.llm, [{"page": 1, "locator": "p.1", "heading": "", "text": text}], sensitivity="internal",
                               min_chars=1)
        self.assertEqual([(c["item"], c["value"]) for c in got], [("売上高", "500億円"), ("営業利益", "100億円"), ("従業員数", "1,200人")])
        self.assertEqual(len({(c["start"], c["end"]) for c in got}), 1)                 # 同じ引用位置
        self.assertEqual(stats["merged"], 1)                                           # 重複の 1 件だけを除いた
        self.assertEqual([V.verify(self.llm, c, units(text), STD, sensitivity="internal")["verdict"] for c in got],
                         ["support"] * 3)                                              # それぞれ、自分の項目の値で照合する


class Conditions(Base):
    """対象・条件（連結と単体、国内と海外、予測と実績、期）の違いを無視しない。"""

    def test_consolidated_and_parent_only(self):
        both = "A社の売上高は、連結が500億円、単体が300億円であった。"
        c = claim("A社の単体の売上高は500億円である。", "500億円", subject="A社", item="単体の売上高")
        r = self.verify(c, both, says("300億円", both))
        self.assertEqual(r["verdict"], "refute", r["reason"])
        self.assertIn("300億円", r["reason"])
        r = self.verify(c, both, says("500億円", both))                                # LLM が連結の値を返した
        self.assertEqual(r["verdict"], "review", r["reason"])
        only = "A社の連結の売上高は500億円であった。"
        r = self.verify(c, only, says("500億円", only))                                # 連結の値しかない
        self.assertEqual(r["verdict"], "weak", r["reason"])
        self.assertIn("連結", r["reason"])
        ok = claim("A社の連結の売上高は500億円である。", "500億円", subject="A社", item="連結の売上高")
        self.assertEqual(self.verify(ok, both, says("500億円", both))["verdict"], "support")

    def test_forecast_and_result(self):
        plan = "2025年度の売上高の予測は600億円である。"
        c = claim("2025年度の売上高の実績は600億円である。", "600億円", item="売上高の実績", time="2025年度")
        self.assertEqual(self.verify(c, plan, says("600億円", plan))["verdict"], "weak")
        same = claim("2025年度の売上高の予測は600億円である。", "600億円", item="売上高の予測", time="2025年度")
        self.assertEqual(self.verify(same, plan, says("600億円", plan))["verdict"], "support")

    def test_half_year_terms(self):
        halves = "売上高は上期が500億円、下期が700億円であった。"
        c = claim("下期の売上高は500億円である。", "500億円", item="下期の売上高")
        self.assertEqual(self.verify(c, halves, says("700億円", halves))["verdict"], "refute")
        self.assertEqual(self.verify(c, halves, says("500億円", halves))["verdict"], "review")
        ok = claim("下期の売上高は700億円である。", "700億円", item="下期の売上高")
        self.assertEqual(self.verify(ok, halves, says("700億円", halves))["verdict"], "support")

    def test_another_subject_only(self):
        other = "B社の2024年度売上高は100億円であった。"
        c = claim("A社の2024年度売上高は100億円である。", "100億円", subject="A社", item="売上高", time="2024年度")
        r = self.verify(c, other, says("100億円", other))
        self.assertEqual(r["verdict"], "weak", r["reason"])                          # 別の対象しかない = 根拠不足
        self.assertTrue(any("[TASK:rc_same]" in q["prompt"] for q in mock_llm.REQUESTS))
        asked = next(q["prompt"] for q in mock_llm.REQUESTS if "[TASK:rc_same]" in q["prompt"])
        self.assertNotIn("100億円", asked)                                           # 同じ項目かを聞くときも、値は見せない

    def test_quote_and_answer_disagree(self):
        c = claim("A社の2024年度売上高は500億円である。", "500億円", subject="A社", item="売上高", time="2024年度")
        r = self.verify(c, SALES, says("700億円", SALES))                            # LLM の値が、自分で示した引用に無い
        self.assertEqual(r["verdict"], "review", r["reason"])

    def test_no_comparable_number_is_not_decided_by_free_text(self):
        """引用に比べられる数値が無いとき、LLM の自由文の比較で支持・反証に戻さない。"""
        text = "A社の売上高は前年度から大きく伸びた。"
        c = claim("A社の2024年度売上高は500億円である。", "500億円", subject="A社", item="売上高", time="2024年度")
        mock_llm.OVERRIDE["rc_compare"] = lambda prompt, model: {"relation": "same"}
        r = self.verify(c, text, says("500億円", text))
        self.assertEqual(r["verdict"], "review", r["reason"])
        self.assertFalse(any("[TASK:rc_compare]" in q["prompt"] for q in mock_llm.REQUESTS))


class RelativeTime(Base):
    """「前年度」「5 年前」のような、今から数えた時点の言い方。"""
    SITES = "国内の導入事業所は2024年度末に8,700か所となった。5年前は3,100か所であった。"

    def test_previous_year_is_not_refuted_by_a_dated_value(self):
        """主張は「前年度」、根拠は「2024年度」: 同じ時点か決められないので、反証にも支持にもしない。"""
        ev = "2024年度の国内出荷台数は12,400台であった。出荷先は自動車と電機が中心である。"
        r = self.verify(claim("前年度は10,000台であった。", "10,000台", question="前年度の国内出荷台数はいくつですか"), ev,
                        says("12,400台", "2024年度の国内出荷台数は12,400台であった。"))
        self.assertEqual((r["verdict"], r["code"]), ("review", "ambiguous"), r["reason"])
        self.assertIn("時点の言い方", r["reason"])

    def test_years_ago_is_a_time_and_still_compares(self):
        ok = self.verify(claim("5年前は3,100か所であった。", "3,100か所", item="導入事業所", question="5年前の導入事業所はいくつですか"),
                         self.SITES, says("3,100か所", self.SITES))
        self.assertEqual(ok["verdict"], "support", ok["reason"])
        ng = self.verify(claim("5年前は4,185か所であった。", "4,185か所", item="導入事業所", question="5年前の導入事業所はいくつですか"),
                         self.SITES, says("3,100か所", self.SITES))
        self.assertEqual(ng["verdict"], "refute", ng["reason"])
        self.assertIn("3,100か所", ng["reason"])

    def test_years_ago_does_not_take_the_current_value(self):
        r = self.verify(claim("5年前は3,100か所であった。", "3,100か所", item="導入事業所", question="5年前の導入事業所はいくつですか"),
                        "国内の導入事業所は2024年度末に8,700か所となった。", says("8,700か所", "国内の導入事業所は2024年度末に8,700か所となった。"))
        self.assertNotIn(r["verdict"], ("support", "refute"), r["reason"])

    def test_compared_with_last_year_is_not_a_condition(self):
        f = B.facts("出荷台数は前年度から24%増えた。")[0]
        self.assertEqual((f["text"], f["conds"]), ("24%", {}))
        f = B.facts("前年度の出荷台数は10,000台であった。")[0]
        self.assertEqual(f["conds"], {"相対": {"前の期"}})
        self.assertEqual(B.time_of("5年前")["term"], {"5年前"})
        self.assertEqual([x["text"] for x in B.facts("回収には5年前後かかる。")], ["5年"])       # 「5年前後」は期間

    def test_sentence_without_a_subject_borrows_the_topic(self):
        """項目の言葉が無い文は、前の文の話題を引き継ぐ。ただし語の重なりだけでは決めず、LLM に確かめる。"""
        f = B.facts(self.SITES)[-1]
        self.assertEqual((f["text"], f["borrowed"]), ("3,100か所", True))
        self.assertIn("導入", f["ctx"])
        self.assertEqual(f["masked"], "国内の導入事業所は2024年度末に＿となった。5年前は■であった")
        m = B.match(B.target(claim("5年前は3,100か所であった。", "3,100か所", item="導入事業所")), self.SITES, "3,100か所")
        self.assertEqual((m["status"], m["ask"]), ("ok", True))


class Facts(unittest.TestCase):
    """bind.facts: 文の中の数値を、項目・時点・条件に結び付ける（LLM 0 回）。"""

    def rows(self, text):
        return [(f["text"], sorted(f["time"]["year"]), f["label"]) for f in B.facts(text)]

    def test_items_and_years(self):
        self.assertEqual(self.rows(SALES), [("500億円", [2024], "A社の売上高は"), ("100億円", [2024], "営業利益は")])
        self.assertEqual([(t, y) for t, y, _ in self.rows(MARKET)], [("3兆円", [2024]), ("4兆円", [2025])])
        got = self.rows("市場規模は2022年度の640億円から2024年度の820億円に35%増加した。")
        self.assertEqual([(t, y) for t, y, _ in got], [("640億円", [2022]), ("820億円", [2024]), ("35%", [2024])])

    def test_years_are_marks_not_values(self):
        self.assertEqual([f["text"] for f in B.facts("2024年3月期の売上高は500億円[2]。")], ["500億円"])
        self.assertEqual([f["text"] for f in B.facts("協働ロボットの安全の技術仕様は2016年に発行された。", dates=True)], ["2016年"])

    def test_bounds(self):
        f = B.facts("売上高は100億円以上である。")[0]
        self.assertEqual(f["bound"], ">=")
        t = lambda v: B.target(claim(f"売上高は{v}である。", v, item="売上高"))  # noqa: E731
        self.assertEqual(B.compare(t("100億円以上"), B.facts("売上高は120億円であった。")[0]), "same")
        self.assertEqual(B.compare(t("100億円以上"), B.facts("売上高は80億円であった。")[0]), "different")
        self.assertEqual(B.compare(t("120億円"), f), "unclear")                      # 「以上」としか書かれていない

    def test_scales(self):
        same = lambda a, b: N.same(N.find_numbers(a)[0], N.find_numbers(b)[0])  # noqa: E731
        self.assertTrue(same("500億円", "50,000百万円"))
        self.assertTrue(same("3千万円", "3,000万円"))
        self.assertTrue(same("2割", "20%"))
        self.assertFalse(same("1,200億円", "120億円"))


if __name__ == "__main__":
    unittest.main()

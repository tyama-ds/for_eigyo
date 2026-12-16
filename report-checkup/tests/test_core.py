"""数値・検算・文献一覧・引用の照合・設定（LLM も通信も使わない部分）。"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from checkup import config, internal, numbers as N, quotes, refs, textutil  # noqa: E402


def page(text: str, n: int = 1) -> dict:
    return {"page": n, "locator": f"p.{n}", "heading": "", "text": text}


class Numbers(unittest.TestCase):
    def values(self, text):
        return [(n["value"], n["unit"]) for n in N.find_numbers(text)]

    def test_japanese_units(self):
        self.assertEqual(self.values("売上は1兆2,000億円"), [(1.2e12, "円")])
        self.assertEqual(self.values("約1.2億円"), [(1.2e8, "円")])
        self.assertEqual(self.values("1,200千円"), [(1.2e6, "円")])
        self.assertEqual(self.values("▲3.5%"), [(-3.5, "%")])

    def test_neighbours_stay_apart(self):
        self.assertEqual([v for v, _ in self.values("1,200 120")], [1200, 120])

    def test_ascii_units(self):
        self.assertEqual(self.values("出力は5 kWh"), [(5, "kWh")])
        self.assertEqual(self.values("5 members")[0][1], "")

    def test_compare(self):
        self.assertEqual(N.compare("約1.2億円", "売上は1億2,345万円"), "same")
        self.assertEqual(N.compare("120億円", "売上は130億円"), "different")
        self.assertEqual(N.compare("1987年", "完成は1992年"), "different")
        self.assertEqual(N.compare("120億円", "従業員は300人"), "unknown")
        self.assertEqual(N.compare("好調", "売上は130億円"), "unknown")


class Internal(unittest.TestCase):
    def test_total_mismatch(self):
        got = internal.check_tables("区分 | 台数\nA社 | 5,200\nB社 | 3,900\nC社 | 2,100\nその他 | 1,200\n合計 | 12,900", 3)
        self.assertEqual(len(got), 1)
        f = got[0]
        self.assertEqual((f["check"], f["verdict"], f["page"]), ("A", "refute", 3))
        self.assertIn("12,400", f["reason"])
        self.assertIn("5,200 + 3,900", f["detail"]["formula"])

    def test_total_ok(self):
        self.assertEqual(internal.check_tables("A | 10\nB | 20\n合計 | 30", 1), [])

    def test_subtotals(self):
        text = "国内A | 10\n国内B | 20\n小計 | 30\n海外A | 5\n海外B | 6\n小計 | 11\n合計 | 41"
        self.assertEqual(internal.check_tables(text, 1), [])
        self.assertEqual(len(internal.check_tables(text.replace("合計 | 41", "合計 | 45"), 1)), 1)

    def test_ratio_sum(self):
        got = internal.check_tables("メーカー | 構成比\nA | 45.0%\nB | 30.0%\nC | 22.8%", 1)
        self.assertEqual([f["verdict"] for f in got], ["review"])
        self.assertEqual(internal.check_tables("メーカー | 構成比\nA | 45.0%\nB | 30.0%\nC | 25.0%", 1), [])

    def test_growth(self):
        bad = internal.check_growth("売上は100億円から125億円に30%増加した。", 1)
        self.assertEqual([f["verdict"] for f in bad], ["refute"])
        self.assertIn("25.0%", bad[0]["reason"])
        self.assertEqual(internal.check_growth("売上は100億円から125億円に25%増加した。", 1), [])
        self.assertEqual(internal.check_growth("売上は100億円から130億円に約30%増加した。", 1), [])

    def test_growth_with_time_between(self):
        got = internal.check_growth("市場規模は2022年度の640億円から2024年度の820億円に35%増加した。", 2)
        self.assertEqual(len(got), 1)
        self.assertIn("28.1%", got[0]["reason"])
        self.assertEqual(internal.check_growth("拠点数は2020年から2024年に増えた。", 1), [])

    def test_growth_direction_and_times(self):
        self.assertEqual(len(internal.check_growth("費用は200万円から150万円に25%増加した。", 1)), 1)
        self.assertEqual(len(internal.check_growth("拠点は3か所から9か所へ2倍になった。", 1)), 1)
        self.assertEqual(internal.check_growth("拠点は3か所から9か所へ3倍になった。", 1), [])

    def test_quote_is_in_text(self):
        text = "前置き。売上は100億円から125億円に30%増加した。"
        f = internal.check_growth(text, 1)[0]
        self.assertEqual(text[f["start"]:f["end"]], f["quote"])

    def test_cross(self):
        claims = [{"id": "C1", "page": 1, "start": 0, "end": 5, "quote": "市場規模は860億円", "subject": "協働ロボット", "item": "市場規模",
                   "value": "860億円", "unit": "円", "time": "2024年度", "kind": "number"},
                  {"id": "C2", "page": 2, "start": 0, "end": 5, "quote": "市場規模は820億円", "subject": "協働ロボット", "item": "市場規模",
                   "value": "820億円", "unit": "円", "time": "2024年度", "kind": "number"},
                  {"id": "C3", "page": 3, "start": 0, "end": 5, "quote": "市場規模は640億円", "subject": "協働ロボット", "item": "市場規模",
                   "value": "640億円", "unit": "円", "time": "2022年度", "kind": "number"}]
        got = internal.check_cross(claims)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["verdict"], "refute")
        self.assertEqual(got[0]["claim"], "C2")
        self.assertIn("860", got[0]["reason"])


class Refs(unittest.TestCase):
    PAGES = [page("出荷は増えた[1]。回収期間は短い[2, 3]。導入率は18%（注4）。別の値[7]。", 1),
             page("参考文献\n[1] 協会「出荷統計 2024」 https://example.org/stats\n-2024.html\n"
                  "[2] Hayase, R. \"Safety requirements for robots\", 2016. doi:10.1234/rc.known\n"
                  "[3] Sato. Attention survey. arXiv:1706.03762\n[4] 経済研究所『人手不足の見通し』2023年", 2)]

    def test_parse(self):
        got = refs.parse(self.PAGES)
        by = {r["num"]: r for r in got["refs"]}
        self.assertEqual(sorted(by), [1, 2, 3, 4])
        self.assertEqual(by[1]["urls"], ["https://example.org/stats-2024.html"])
        self.assertEqual(by[2]["doi"], "10.1234/rc.known")
        self.assertEqual(by[3]["arxiv"], "1706.03762")
        self.assertIn("人手不足", by[4]["title"])
        self.assertTrue(got["has_list"])

    def test_missing_and_uncited(self):
        got = refs.parse(self.PAGES)
        miss = refs.missing_numbers(got)
        self.assertEqual([(m["detail"]["nums"], m["verdict"], m["page"]) for m in miss], [([7], "nosource", 1)])
        self.assertEqual(refs.uncited(got), [])
        only = refs.parse([page("本文[1]。", 1), page("参考文献\n[1] A「あいうえおかき」\n[2] B「さしすせそたち」", 2)])
        self.assertEqual([r["num"] for r in refs.uncited(only)], [2])

    def test_clean_url(self):
        self.assertEqual(refs.clean_url("https://ja.wikipedia.org/wiki/A_(B)"), "https://ja.wikipedia.org/wiki/A_(B)")
        self.assertEqual(refs.clean_url("https://example.org/a)。"), "https://example.org/a")


class Quotes(unittest.TestCase):
    TEXT = "2024年度の国内出荷台数は12,400台であった。導入企業の平均の投資回収期間は3.4年であった。"

    def test_exact_and_spacing(self):
        self.assertTrue(quotes.quote_in("国内出荷台数は 12,400台", self.TEXT))
        self.assertFalse(quotes.quote_in("国内出荷台数は12,900台", self.TEXT))

    def test_number_difference_is_rejected(self):
        ok, _, near = quotes.check_quote("投資回収期間は2.8年であった", self.TEXT)
        self.assertFalse(ok)
        self.assertEqual((near or {}).get("why"), "num")

    def test_locate(self):
        span = quotes.locate("投資回収期間は3.4年", self.TEXT)
        self.assertEqual(self.TEXT[span[0]:span[1]], "投資回収期間は3.4年")
        self.assertIsNone(quotes.locate("書いていない文", self.TEXT))

    def test_extract_json(self):
        self.assertEqual(textutil.extract_json('前置き ```json\n{"a": 1}\n``` 後書き'), {"a": 1})
        self.assertIsNone(textutil.extract_json("JSON ではない"))


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["REPORT_CHECKUP_CONFIG"] = str(Path(self.tmp.name) / "c.json")

    def tearDown(self):
        os.environ.pop("REPORT_CHECKUP_CONFIG", None)
        self.tmp.cleanup()

    def test_defaults(self):
        cfg = config.load()
        self.assertEqual(cfg["check"]["repeats"], 5)
        self.assertEqual(cfg["web"]["engines"], ["duckduckgo", "google", "yahoo"])
        self.assertEqual(cfg["web"]["browser"]["engines"], ["google", "yahoo"])
        self.assertFalse(config.llm_ready(cfg))

    def test_repeats_are_clamped(self):
        for given, want in ((0, 1), (3, 3), (99, 15), ("x", 5)):
            self.assertEqual(config.clean({"check": {"repeats": given}})["check"]["repeats"], want)
        self.assertLessEqual(config.clean({"check": {"flip_limit": 0.9}})["check"]["flip_limit"], 0.49)

    def test_update_keeps_secret_and_locked_keys(self):
        cfg = config.update(config.load(), {"llm": {"main": {"api_key": "sk-test", "model": "m", "base_url": "http://x/v1"}}})
        self.assertTrue(config.llm_ready(cfg))
        pub = config.public(cfg)
        self.assertEqual(pub["llm"]["main"]["api_key"], "")
        self.assertTrue(pub["llm"]["main"]["api_key_set"])
        cfg = config.update(cfg, {"llm": {"main": {"api_key": ""}}, "web": {"allow_private": True,
                                                                             "engine_urls": {"google": {"search": "http://evil/"}}}})
        self.assertEqual(cfg["llm"]["main"]["api_key"], "sk-test")
        self.assertFalse(cfg["web"]["allow_private"])
        self.assertEqual(cfg["web"]["engine_urls"], {})
        self.assertEqual(config.load()["llm"]["main"]["api_key"], "sk-test")


if __name__ == "__main__":
    unittest.main()

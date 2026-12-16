"""第 3 段階: 根拠の由来・出典の状態・照合できた割合。

- この資料の本文と合っているだけの主張は「資料内で整合」とし、外部の根拠で支持した件数に入れない
- 外部の根拠が反証しているとき、本文の繰り返しで打ち消さない
- Crossref に登録が無いだけで「実在しない」と言わない。リンク切れ・断られた・文献一覧に無い番号を分ける
- 出典の一部が使えなくても、残りの出典で照合する。出典の問題と主張の判定を 1 つの指摘に併記し、二重に数えない
- 照合できた割合は、分母（抜き出せた主張のうち照合の対象）と内訳（外部・根拠の資料・資料内だけ・未照合）を持つ
"""
from __future__ import annotations

import unittest

from helpers import fake_web, make_cfg, mock_llm, site
from checkup import pipeline, samples, sources
from checkup.web import Web
from test_pipeline import Base, wait


def refs_page(base: str) -> tuple:
    return ("参考文献", [
        f"[1] 協働ロボット協会「協働ロボット出荷統計 2024」 {base}/stats-2024.html",
        f"[2] 青嶺総合研究所「協働ロボット導入効果調査」 {base}/files/roi-report.docx",
        "[3] Hayase, R. \"Safety requirements for collaborative robots\", 2016. doi:10.99999/rc.sample.0001",
        f"[4] 北浜経済研究所「製造業の人手不足の見通し」 {base}/labor-outlook.html",
        f"[6] 協働ロボット協会「協働ロボット出荷統計 2019」 {base}/gone.html",
    ], "")


class Flow(Base):
    def run_doc(self, slides, *, source=False, **params):
        base = site(self.wport)
        meta = self.store.create("報告.pptx", samples.make_pptx(slides + [refs_page(base)]), "internal")
        if source:
            self.store.add_source(meta["id"], *samples.sample_source())
        self.store.start(meta["id"], self.cfg, params)
        run = wait(self.store, meta["id"])
        self.assertEqual(run.state, "done", run.error)
        return self.store.get(meta["id"])["result"]

    @staticmethod
    def at(result, text, page=None, check=None):
        return next((f for f in result["findings"] if text in f["quote"] and (page is None or f["page"] == page)
                     and (check is None or f["check"] == check)), None)

    # ---- 由来

    def test_repeat_in_the_body_is_only_internal(self):
        res, _ = self.check()
        f = self.at(res, "投資回収期間は2.8年である", page=1)          # 要旨の文。本文（p.4）に同じ文がある
        self.assertEqual((f["verdict"], f["sub"], f["basis"]), ("support", "self", "self"), f["reason"])
        self.assertIn("資料", f["reason"])
        by = res["summary"]["claims"]["by_basis"]
        self.assertGreaterEqual(by["self"], 1)
        decided = [x for x in res["findings"] if x["check"] == "C" and x["verdict"] in ("support", "refute")]
        outside = [x for x in decided if x["basis"] in ("external", "companion")]
        self.assertEqual(res["summary"]["claims"]["verified"], len(outside))      # 資料内だけの一致は数えない
        self.assertLess(len(outside), len(decided))

    def test_external_and_companion_are_told_apart(self):
        res, _ = self.check(source=True)
        f = self.at(res, "24%増えた[1]", check="C")
        self.assertEqual((f["verdict"], f["sub"], f["basis"]), ("support", "ext", "external"))
        f = self.at(res, "9,300か所")
        self.assertEqual((f["verdict"], f["sub"], f["basis"]), ("refute", "comp", "companion"))
        self.assertEqual(f["evidence"][0]["origin"], "companion")
        f = self.at(res, "860億円")                                  # 要旨と、根拠の資料の 820億円
        self.assertEqual((f["verdict"], f["basis"]), ("refute", "companion"))

    def test_body_does_not_cancel_an_external_refutation(self):
        res = self.run_doc([
            ("要旨", ["導入企業の平均の投資回収期間は2.8年である[2]。", "この資料は架空の内容です。"], ""),
            ("導入の効果", ["導入企業の平均の投資回収期間は2.8年である。", "導入企業の平均の投資回収期間は2.8年であった。"], ""),
        ])
        f = self.at(res, "2.8年である[2]", page=1)
        self.assertEqual((f["verdict"], f["sub"], f["basis"]), ("refute", "ext", "external"), f["reason"])
        self.assertIn("3.4年", f["evidence"][0]["quote"])

    def test_cited_claim_is_not_supported_by_the_body_alone(self):
        """出典を引いた要旨の主張: 出典に書かれていなければ、本文に同じ文があっても「支持」にしない。"""
        res = self.run_doc([
            ("要旨", ["国内の導入事業所は2024年度末に9,300か所である[1]。", "この資料は架空の内容です。"], ""),
            ("導入の状況", ["国内の導入事業所は2024年度末に9,300か所である。"], ""),
        ])
        f = self.at(res, "9,300か所である[1]", page=1)
        self.assertEqual(f["verdict"], "weak", f["reason"])
        self.assertIn("本文", f["reason"])
        self.assertEqual(f["basis"], "")

    # ---- 出典の状態

    def test_missing_from_crossref_is_not_called_nonexistent(self):
        res, _ = self.check()
        f = self.at(res, "10.99999/rc.sample.0001", check="B")
        self.assertEqual((f["verdict"], f["sub"]), ("nosource", "unconfirmed"), f["reason"])
        self.assertIn("Crossref", f["reason"])
        self.assertNotIn("実在しません", f["reason"])
        self.assertEqual(pipeline.VERDICT_LABEL["nosource"], "出典に問題")
        self.assertEqual(res["sources"][f["source"]]["status"], "unconfirmed")

    def test_doi_outside_crossref_that_opens_is_fine(self):
        cfg = make_cfg(0, self.wport)
        web = Web(cfg)
        self.addCleanup(web.close)
        got = sources.check(web, {"num": 1, "text": 'Hayase, R. "Safety requirements for collaborative robots", 2016. doi:10.5555/rc.open',
                                  "title": "Safety requirements for collaborative robots", "urls": [], "doi": "10.5555/rc.open", "arxiv": ""})
        self.assertEqual(got["status"], "ok", got["note"])
        self.assertIn("Crossref", got["note"])
        self.assertTrue(got["units"])

    def test_dead_link_blocked_and_uncited(self):
        res = self.run_doc([("本文", ["国内出荷台数は2019年度に7,000台であった[6]。",
                                    "製造業の人手不足は2030年にかけて続く見通しである[4]。",
                                    "中小企業の導入率は2024年に18%に達した[5]。"], "")])
        f = self.at(res, "出荷統計 2019", check="B")
        self.assertEqual((f["verdict"], f["sub"]), ("nosource", "dead"), f["reason"])
        self.assertIn("リンク切れ", f["reason"])
        f = self.at(res, "人手不足の見通し", check="B")
        self.assertEqual((f["verdict"], f["sub"]), ("unknown", "blocked"), f["reason"])
        f = self.at(res, "[5]")
        self.assertEqual((f["check"], f["verdict"], f["sub"]), ("D", "nosource", "uncited"), f["reason"])
        self.assertEqual(len([x for x in res["findings"] if "[5]" in x["quote"]]), 1)
        # 出典が使えなかった主張は「確かめられなかった」。出典の問題は B の指摘が持つ（二重に「出典に問題」にしない）
        f = self.at(res, "7,000台であった[6]")
        self.assertEqual((f["check"], f["verdict"], f["sub"]), ("D", "unknown", "source_issue"), f["reason"])
        self.assertEqual([(i["num"], i["status"]) for i in f["detail"]["source_issues"]], [(6, "dead")])
        self.assertEqual(res["summary"]["verdicts"]["nosource"], 3)     # [3]・[6] の出典と、[5] の番号

    def test_the_other_sources_are_still_used(self):
        res = self.run_doc([("本文", ["国内出荷台数は2023年度の10,000台から2024年度の12,400台へ24%増えた[1, 3]。",
                                    "2024年度の国内出荷台数は12,900台である[1, 6]。",
                                    "2023年度の国内出荷台数は10,000台である[1, 5]。"], "")])
        f = self.at(res, "24%増えた[1, 3]", check="C")
        self.assertEqual((f["verdict"], f["sub"], f["basis"]), ("support", "ext", "external"), f["reason"])
        self.assertEqual([(i["num"], i["status"]) for i in f["detail"]["source_issues"]], [(3, "unconfirmed")])
        self.assertIn("[3]", f["reason"])
        f = self.at(res, "12,900台である[1, 6]", check="C")
        self.assertEqual((f["verdict"], f["basis"]), ("refute", "external"), f["reason"])
        self.assertEqual([(i["num"], i["status"]) for i in f["detail"]["source_issues"]], [(6, "dead")])
        f = self.at(res, "10,000台である[1, 5]", check="C")
        self.assertEqual((f["verdict"], f["basis"]), ("support", "external"), f["reason"])
        self.assertEqual([(i["num"], i["status"]) for i in f["detail"]["source_issues"]], [(5, "uncited")])
        # 文献一覧に無い番号の指摘（B）は 1 つだけ残り、主張の判定（C）と別に数える
        self.assertEqual(len([x for x in res["findings"] if x.get("kind") == "cite_missing"]), 1)
        self.assertEqual(res["summary"]["verdicts"]["nosource"], 3)     # [3]・[6] の出典と、[5] の番号（主張の側では数えない）

    # ---- 照合できた割合

    def test_coverage_has_a_denominator_and_a_breakdown(self):
        res, _ = self.check(source=True)
        c = res["summary"]["claims"]
        by = c["by_basis"]
        self.assertEqual(set(by), {"external", "companion", "self", "none"})
        self.assertEqual(sum(by.values()), c["checkable"])
        self.assertEqual(c["verified"], by["external"] + by["companion"])
        self.assertEqual(c["coverage"], round(c["verified"] / c["checkable"], 3))
        self.assertGreater(by["external"], 0)
        self.assertGreater(by["companion"], 0)
        self.assertGreater(by["none"], 0)
        lim = c["limits"]
        self.assertEqual((lim["truncated"], lim["unread_pages"], lim["failed_calls"]), (False, 0, 0))
        for f in res["findings"]:
            self.assertIn(f["sub"], pipeline.SUBS[f["verdict"]], f)

    def test_limits_are_reported(self):
        mock_llm.BAD_EXTRACT[0] = True
        res, _ = self.check(max_claims=3, web=False)
        lim = res["summary"]["claims"]["limits"]
        self.assertTrue(lim["truncated"])
        self.assertEqual(lim["max_claims"], 3)
        self.assertGreaterEqual(lim["dropped"], 1)

    def test_unsure_and_fixed_claims_are_shown(self):
        def answer(prompt, model):
            if "売上高" not in prompt:
                return None
            row = {"kind": "number", "subject": "A社", "item": "売上高", "unit": "億円", "time": "2024年度",
                   "question": "A社の売上高（2024年度）はいくつですか"}
            return {"claims": [row | {"quote": "A社の2024年度の売上高は1,200億円である。", "value": "120"},
                               row | {"quote": "B社の売上高は300億円、C社の売上高は500億円である。", "value": "900", "subject": "B社"}]}
        mock_llm.OVERRIDE["rc_extract"] = answer
        res = self.run_doc([("本文", ["A社の2024年度の売上高は1,200億円である。", "B社の売上高は300億円、C社の売上高は500億円である。",
                                    "この資料は架空の内容です。"], "")], source=True, web=False)
        f = self.at(res, "1,200億円")
        self.assertIn("120", f["detail"]["fixed"])
        f = self.at(res, "B社の売上高は300億円")
        self.assertEqual((f["check"], f["verdict"], f["sub"]), ("C", "review", "unsure"), f["reason"])
        self.assertEqual(f.get("votes") or [], [])
        lim = res["summary"]["claims"]["limits"]
        self.assertEqual((lim["fixed"], lim["unsure"]), (1, 1))
        self.assertTrue(any("あいまい" in n for n in res["summary"]["notes"]))

    # ---- 古い結果

    def test_old_results_are_not_assumed_external(self):
        res, got = self.check(web=False)
        doc = got["meta"]["id"]
        old = self.store._read(self.store.docs / doc / "result.json")
        for f in old["findings"]:
            f.pop("sub", None)
            f.pop("basis", None)
        old["summary"]["claims"] = {k: old["summary"]["claims"][k] for k in ("total", "checkable", "verified", "coverage")}
        self.store._write(self.store.docs / doc / "result.json", old)
        back = self.store.get(doc)["result"]
        self.assertTrue(all(f["sub"] == "" and f["basis"] == "" for f in back["findings"]))
        self.assertIsNone(back["summary"]["claims"]["by_basis"])


class Subs(unittest.TestCase):
    def test_every_verdict_has_its_kinds(self):
        self.assertEqual(set(pipeline.SUBS), set(pipeline.VERDICTS))
        for v, kinds in pipeline.SUBS.items():
            for code, (label, hint) in kinds.items():
                self.assertTrue(label and hint, (v, code))
        self.assertIn("self", pipeline.SUBS["support"])
        self.assertIn("資料内", pipeline.SUBS["support"]["self"][0])
        self.assertEqual(sources.STATUS_VERDICT["unconfirmed"], "nosource")
        self.assertEqual(sources.STATUS_VERDICT["dead"], "nosource")


if __name__ == "__main__":
    unittest.main()

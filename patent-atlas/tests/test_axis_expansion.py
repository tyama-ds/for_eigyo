import unittest

from term_graph import graph_suggestions


class AxisTests(unittest.TestCase):
    def test_normalized_exclusion_protection(self):
        rows = [dict(title=title, label=label) for title, label in [
            ("ＰＥＴフィルム", "keep"), ("透明樹脂", "keep"), ("pet film", "exclude"), ("pet box", "exclude")]]
        self.assertNotIn("pet", [item["term"] for item in graph_suggestions(rows)["exclude"]])

    def test_downrank_common_and_concentrated_before_limit(self):
        rows = [dict(title="common " + text, applicant=owner, label="keep") for text, owner in [
            ("brand signal", "A"), ("brand", "A"), ("brand", "A"), ("signal", "B")]]
        result = graph_suggestions(rows, limit=1)
        self.assertEqual(result["include"][0]["term"], "signal")
        items = {i["term"]: i for i in graph_suggestions(rows)["include"]}
        self.assertIn("common", items["common"]["penalties"])
        self.assertIn("applicant", items["brand"]["penalties"])

    query = dict(id="q1", keywords=["battery", "sensor"], exclude_terms=["camera"])
    rows = [dict(title=text, label="keep", ipc="H01M10/0562") for text in [
        "battery cell sensor", "battery cell sensor", "cell sensor", "battery sensor", "cell sensor camera"]]

    def test_axis_candidates_and_modes(self):
        graph = graph_suggestions(self.rows, self.query)
        self.assertEqual([a["terms"] for a in graph["axes"]], [["battery"], ["sensor"]])
        axis = graph["axes"][0]
        self.assertEqual(axis["alternatives"][0]["term"], "cell")
        from axis_expansion import preview_expansion
        body: dict = dict(query_id="q1", expansions=[dict(axis=axis["id"], terms=["cell"], mode="optional")],
                    ipc="H01M10/0562")
        results = preview_expansion(self.query, self.rows, body)
        by_kind = {r["kind"]:r for r in results["proposals"]}
        self.assertEqual(by_kind["broad"]["score"]["keep_hit"], 4)
        self.assertEqual(by_kind["narrow"]["score"]["keep_hit"], 2)
        self.assertEqual(by_kind["classification"]["score"]["keep_hit"], 4)
        self.assertFalse(by_kind["classification"]["export"]["can_copy"])
        self.assertTrue(by_kind["broad"]["export"]["expression"])
        for mode, expected in [("optional", 4), ("required", 2), ("separate", 3)]:
            body["expansions"][0]["mode"] = mode
            result = preview_expansion(self.query, self.rows, body)
            self.assertEqual(result["selected"]["score"]["keep_hit"], expected)
            self.assertIn("camera", result["selected"]["expression"])

    def test_each_axis_has_its_own_budget_and_negative_branch_is_not_an_axis(self):
        rows = [dict(title=text, label="keep") for text in [
            "battery lithium", "battery lithium", "sensor optical", "sensor optical"]]
        graph = graph_suggestions(rows, self.query, limit=1)
        self.assertEqual([[i["term"] for i in axis["alternatives"]] for axis in graph["axes"]],
                         [["lithium"], ["optical"]])

    def test_rejects_stale_or_negative_path(self):
        from axis_expansion import preview_expansion
        for qid, axis in [("old", "root.0.0"), ("q1", "root.1")]:
            with self.assertRaises(ValueError):
                preview_expansion(self.query, self.rows, dict(query_id=qid, expansions=[
                    dict(axis=axis, terms=["cell"], mode="optional")]))

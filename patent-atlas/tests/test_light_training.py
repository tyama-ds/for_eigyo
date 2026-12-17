import unittest

from analysis_engine import train


def fit(rows, **kwargs):
    return train(rows, "lightweight", "", False, "", lambda *_: None, lambda: False, **kwargs)


def examples():
    return [dict(id=str(i), title="電池" if i < 2 else "機械", ipc="H01M10/12" if i < 2 else "B60L3/00",
                 label="keep" if i < 2 else "exclude", label_source="human") for i in range(4)]


class LightTraining(unittest.TestCase):
    def test_held_metrics_use_selected_purpose(self):
        rows = [dict(row, id=str(i), title="identical", ipc="") for i, row in enumerate(examples() * 5)]
        result = fit(rows, light_options={"purpose": "precision"})
        self.assertEqual(result["metrics"]["recall"], 0)

    def test_weighted_fields_ignore_metadata_and_unapproved_labels(self):
        rows = examples() + [dict(id="x", title="電池", ipc="B60L3/00", label_reason="exclude", score=0),
                             dict(id="y", title="電池", ipc="B60L3/00", label="keep", label_source="agent")]
        self.assertGreater(fit(rows)["scores"]["x"], 0.5)
        result = fit(rows, light_options={"weights": {"title": 0}})
        self.assertEqual(result["train_count"], 4)
        self.assertLess(result["scores"]["x"], 0.5)
        self.assertEqual(result["scores"]["x"], result["scores"]["y"])
        for bad in [{"label": 1}, {"ipc": -1}, {"title": True}, {"fi": float("nan")}]:
            with self.assertRaises(ValueError):
                fit(rows, light_options={"weights": bad})

    def test_duplicate_content_across_families_cannot_leak_into_holdout(self):
        rows = [dict(row, id=f"{j}-{i}", family=f"family-{i}", content_key="shared")
                for j in range(2) for i, row in enumerate(examples())]
        self.assertIsNone(fit(rows)["metrics"])

    def test_review_policy(self):
        rows = examples() + [dict(id="sure", title="電池", ipc="H01M10/12", family="a"),
                             dict(id="split", title="機械", ipc="H01M10/12", family="a"),
                             dict(id="novel", title="未知", family="b")]
        result = fit(rows)
        queue = result["review_queue"]
        self.assertEqual([item["id"] for item in queue], ["novel", "split", "sure"])
        self.assertEqual(queue[0]["decision"], "hold")
        self.assertGreater(queue[1]["disagreement"], 0)
        for purpose, threshold in [("precision", .6), ("recall", .4), ("balanced", .5)]:
            result = fit(rows, light_options=dict(purpose=purpose, hold_band=.08, review_order="disagreement"))
            self.assertEqual(result["light_options"]["threshold"], threshold)
            self.assertEqual(result["review_queue"][0]["id"], "split")
            self.assertEqual(result["review_queue"][-1]["decision"] if result["review_queue"][-1]["id"] == "novel"
                             else result["review_queue"][1]["decision"], "hold")
        queue = fit(rows, light_options=dict(review_order="diversity", purpose="precision"))["review_queue"]
        self.assertNotEqual(queue[1]["id"], "split" if queue[0]["id"] == "sure" else "sure")

    def test_linked_groups(self):
        rows = [dict(row, id=str(i), family=str(i // 2), content_key=str((i + 1) // 2))
                for i, row in enumerate(examples() * 3)]
        self.assertIsNone(fit(rows)["metrics"])

    def test_sibling_codes_rank_above_unrelated(self):
        for field, positive, sibling, negative in [
            ("ipc", "Ｈ０１Ｍ 10/12", "H01M10/14", "B60L3/00"),
            ("fi", "H01M10/12,101@A", "H01M10/12,101@B", "H01M10/12,102@B"),
            ("cpc", "Y02E60/10", "Y02E60/20", "B60L3/00"),
            ("fterm", "5H050AA01", "5H050AA03", "5H050BB02"),
        ]:
            with self.subTest(field=field):
                rows = examples() + [dict(id="near"), dict(id="far")]
                for row, code in zip(rows, [positive, positive, negative, negative, sibling, negative]):
                    row.update(title="同一", ipc="")
                    row[field] = code
                scores = fit(rows)["scores"]
                self.assertGreater(scores["near"], scores["far"])

import unittest

from query_gold import freeze_gold, score_gold


ROWS = [dict(id="a", family="F", gold="keep", title="old"),
        dict(id="b", family_id="F", gold="keep", abstract="battery"),
        dict(id="c", gold="keep", title="old"),
        dict(id="F", gold="hard_negative", title="battery")]
QUERY = dict(id="q", keywords=["battery"], classifications=[])


class GoldTests(unittest.TestCase):
    def test_bad_codes_identify_record_and_field(self):
        for field in ("ipc", "fi", "cpc", "fterm"):
            for value in ("INVALID!", "X" * 12001):
                with self.subTest(field=field, length=len(value)):
                    with self.assertRaisesRegex(ValueError, f"2.*{field}"):
                        freeze_gold([ROWS[0], dict(ROWS[1], **{field: value})])

    def test_negative_evidence_matches(self):
        gold = freeze_gold([dict(r, gold="hard_negative") for r in ROWS[:2]])
        self.assertEqual(score_gold(QUERY, gold, [])["hard_negative_hit_ids"], ["b"])

    def test_publication_identity(self):
        row = dict(id="JP-2024-123456", title="battery", gold="keep")
        gold = freeze_gold([row])
        self.assertEqual(gold[0]["id"], row["id"])
        for alias in ("JP2024123456", "ｊｐ２０２４１２３４５６"):
            current = dict(row, id=alias, label="keep")
            score = score_gold(QUERY, gold, [current])
            self.assertEqual(score["training_overlap_count"], 1)
            self.assertEqual(score["missing_ids"], [])
            self.assertEqual(score["new_family_count"], 0)
            with self.assertRaises(ValueError):
                freeze_gold([row, dict(current, gold="hard_negative")])
        with self.assertRaises(ValueError):
            freeze_gold([dict(row, id="---")])

    def test_fixed_family_capture_and_current_coverage(self):
        rows = [dict(row, label="exclude", prediction=1) for row in ROWS]
        gold = freeze_gold(rows)
        rows[1]["abstract"] = "changed"
        self.assertNotIn("label", gold[0])
        self.assertNotIn("prediction", gold[0])
        current = [dict(id="sibling", family="F", label="keep"),
                   dict(id="x", family="N", title="battery"),
                   dict(id="y", family="N", title="battery")]
        result = score_gold(QUERY, gold, current)
        self.assertEqual(result["keep_capture"], 0.5)
        self.assertEqual(result["missed_keep_ids"], ["c"])
        self.assertEqual(result["hard_negative_hit_ids"], ["F"])
        self.assertEqual(result["missing_ids"], ["c", "F"])
        self.assertEqual(result["new_family_count"], 1)
        self.assertEqual(result["training_overlap_count"], 1)

    def test_no_implicit_training_labels_or_ambiguous_families(self):
        for bad in ([], [dict(id="x", title="a", label="keep")], [ROWS[0], ROWS[0]],
                    [ROWS[0], dict(ROWS[1], gold="hard_negative")], [dict(id="x", gold="keep")]):
            with self.assertRaises(ValueError):
                freeze_gold(bad)
        self.assertIsNone(score_gold(QUERY, freeze_gold(ROWS[:1]), [])["hard_negative_rate"])

import unittest
from types import SimpleNamespace

from query_service import _assemble_expression, _history_item


class MatchingConsistency(unittest.TestCase):
    def setUp(self):
        self.ws = SimpleNamespace(state=dict(queries=[], patents=[
            dict(title="ＰＥＴフィルム", abstract="薄膜", label="keep"),
            dict(title="ガラス", abstract="樹脂", label="keep"),
        ]))

    def test_retention_uses_normalized_text(self):
        item = _history_item(self.ws, True, [], [], (["pet"], [], {}, [], []), "", {}, None)
        self.assertEqual(item["known_keep_coverage"], {"retained": 1, "total": 2})

    def test_exclusion_matches_score(self):
        with self.assertRaisesRegex(ValueError, "必要特許"):
            _assemble_expression(self.ws, True, ["薄膜"], [], [], ["pet"], {})
        _assemble_expression(self.ws, True, ["薄膜"], [], [], ["ガラス樹脂"], {})

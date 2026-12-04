"""指示が少しだけ変わったときに、変わった部分だけを伝える文（bridge/instdiff.py）。"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import instdiff  # noqa: E402

RULES = "\n".join(f"規則 {i}: この行は変わらない長い指示の一部です。" for i in range(100))


def compact(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


class InstructionDiffTests(unittest.TestCase):
    def test_nothing_to_say(self):
        self.assertIsNone(instdiff.changes(RULES, RULES))
        self.assertIsNone(instdiff.changes("", RULES))
        self.assertIsNone(instdiff.changes("短い指示 A", "短い指示 B"))        # 短いものは全文の方が分かりやすい
        self.assertIsNone(instdiff.changes(RULES + "\n", RULES + "\n\n"))      # 空行だけの違い

    def test_a_changed_text_line(self):
        old = RULES + "\n残りの回数: 10"
        new = RULES + "\n残りの回数: 9"
        note = instdiff.changes(old, new)
        self.assertTrue(note.startswith(instdiff.HEADER))
        self.assertTrue(note.endswith(instdiff.FOOTER))
        self.assertIn("変わる前の行: 残りの回数: 10", note)
        self.assertIn("変わった後の行: 残りの回数: 9", note)
        self.assertNotIn("規則 5", note)

    def test_added_and_removed_lines(self):
        note = instdiff.changes(RULES + "\n古い決まり", "新しい決まり\n" + RULES)
        self.assertIn("加わった行: 新しい決まり", note)
        self.assertIn("なくなった行: 古い決まり", note)

    def test_a_json_object_line_lists_only_its_changed_items(self):
        state = {"id": "a-1", "role": "pm", "children": [], "budget": {"limits": {"calls": 200}, "used": 1},
                 "roots": ["C:/work"], "old": True}
        now = {"id": "a-1", "role": "pm", "children": ["a-2"], "budget": {"limits": {"calls": 200}, "used": 2},
               "roots": ["C:/work"], "new": 1}
        note = instdiff.changes(RULES + "\n" + compact(state), RULES + "\n" + compact(now))
        self.assertIn('次の書き出しの行「{"id":"a-1","role":"pm"', note)
        self.assertIn('  - children: 今 ["a-2"]（前: []）', note)
        self.assertIn("  - budget.used: 今 2（前: 1）", note)       # 入れ子は、変わった項目まで下りる
        self.assertIn("  - new: 今 1", note)
        self.assertIn("  - old: なくなりました（前: true）", note)
        self.assertNotIn("roots", note)                             # 変わっていない項目は出さない
        self.assertNotIn("  - budget.limits", note)
        self.assertEqual(note.count("\n  - "), 4)

    def test_a_list_of_named_items_says_which_left_came_and_changed(self):
        def tool(name, text):
            return {"name": name, "description": text, "parameters": {"type": "object", "properties": {}}}

        old = [tool("read_file", "読む"), tool("spawn_worker", "担当を作る"), tool("write_file", "書く")]
        new = [tool("read_file", "読む"), tool("write_file", "書く（上書きは確認）"), tool("finish_work", "終える")]
        note = instdiff.changes(RULES + "\n" + compact(old), RULES + "\n" + compact(new))
        self.assertIn("の一覧が変わりました", note)
        self.assertIn("  - 一覧から外れたもの: spawn_worker", note)
        self.assertIn("  - 一覧に加わったもの: " + compact(new[2]), note)   # 加わった操作は、全部の定義を伝える
        self.assertIn("  - 内容が変わったもの: " + compact(new[1]), note)
        self.assertNotIn(compact(new[0]), note)                             # 変わっていない操作は出さない

    def test_a_long_old_value_is_shortened_but_the_new_one_never(self):
        long_old, long_new = "あ" * 500, "い" * 500
        note = instdiff.changes(RULES * 3 + "\n" + compact({"text": long_old}), RULES * 3 + "\n" + compact({"text": long_new}))
        self.assertIn(long_new, note)
        self.assertNotIn(long_old, note)
        self.assertIn("あ" * instdiff.OLD_CHARS + "…", note)

    def test_when_most_of_it_changed_the_whole_text_is_better(self):
        other = "\n".join(f"別の規則 {i}: まったく違う内容です。" for i in range(100))
        self.assertIsNone(instdiff.changes(RULES, other))

    def test_english(self):
        note = instdiff.changes(RULES + "\n" + compact({"n": 1}), RULES + "\n" + compact({"n": 2}), lang="en")
        self.assertTrue(note.startswith(instdiff.HEADER_EN))
        self.assertIn("  - n: now 2（was: 1）", note)
        self.assertTrue(note.endswith(instdiff.FOOTER_EN))


if __name__ == "__main__":
    unittest.main()

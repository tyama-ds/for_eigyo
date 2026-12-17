import unittest

from llm_judgment import human_examples


def patent(title, **changes):
    row = dict(id=title, title=title, label="keep", label_source="human", family="A",
               cluster=0, ipc=["H01M 10/00"], label_reason="common")
    row.update(changes)
    return row


class HumanExamplesTests(unittest.TestCase):
    def test_hard_example_and_balanced_budget(self):
        import json
        rows = [patent(str(i), abstract="電池" * 500) for i in range(20)]
        rows.extend([patent("agent", label_source="agent"), patent("hard", llm_decision="exclude"),
                     patent("negative", label="exclude")])
        examples = human_examples(rows)
        self.assertEqual(examples[0]["title"], "hard")
        self.assertEqual(examples[1]["title"], "negative")
        self.assertNotIn("agent", [item["title"] for item in examples])
        self.assertLessEqual(len(json.dumps(examples, ensure_ascii=False).encode()), 8192)

    def test_new_evidence_precedes_repeated_examples(self):
        for change in (dict(family="B"), dict(cluster=1), dict(ipc="G06F"), dict(label_reason="specific")):
            with self.subTest(change=change):
                rows = [patent(str(i)) for i in range(9)] + [patent("different", **change)]
                examples = human_examples(rows)
                self.assertIn("different", [item["title"] for item in examples[:2]])
                self.assertEqual(examples, human_examples(rows))

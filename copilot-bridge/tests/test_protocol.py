import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.protocol import (  # noqa: E402
    normalize_message, parse_reply, render_delta, render_opening, render_tools, same_message,
)

TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "ファイルを読む",
    "parameters": {"type": "object", "properties": {
        "path": {"type": "string", "description": "パス"},
        "lines": {"type": "integer"}}, "required": ["path"]}}}]


class RenderTests(unittest.TestCase):
    def test_tools_listed_with_args(self):
        text = render_tools(TOOLS)
        self.assertIn("- read_file: ファイルを読む", text)
        self.assertIn("path (string, 必須): パス", text)
        self.assertIn("lines (integer, 任意)", text)

    def test_opening_has_rules_system_and_conversation(self):
        msgs = [normalize_message({"role": "system", "content": "あなたは丁寧です"}),
                normalize_message({"role": "user", "content": "README を読んで"})]
        text = render_opening(msgs, TOOLS)
        self.assertIn("<tool_call>", text)
        self.assertIn("あなたは丁寧です", text)
        self.assertIn("README を読んで", text)
        self.assertLess(text.index("あなたは丁寧です"), text.index("README を読んで"))

    def test_delta_renders_tool_result_and_hint(self):
        msgs = [normalize_message({"role": "tool", "tool_call_id": "c1", "name": "read_file",
                                   "content": "x" * 50})]
        text = render_delta(msgs, max_tool_result_chars=30)
        self.assertIn('<tool_result name="read_file">', text)
        self.assertIn("中略", text)
        self.assertIn("<tool_call>", text)  # 続きの促し

    def test_parts_content(self):
        m = normalize_message({"role": "user", "content": [{"type": "text", "text": "a"},
                                                           {"type": "image_url", "image_url": {}},
                                                           {"type": "text", "text": "b"}]})
        self.assertEqual(m["text"], "a\nb")

    def test_same_message_ignores_ids(self):
        a = normalize_message({"role": "assistant", "content": None, "tool_calls": [
            {"id": "x", "type": "function", "function": {"name": "f", "arguments": "{}"}}]})
        b = normalize_message({"role": "assistant", "content": "", "tool_calls": [
            {"id": "y", "type": "function", "function": {"name": "f", "arguments": "{}"}}]})
        self.assertTrue(same_message(a, b))


class ParseTests(unittest.TestCase):
    def test_single_call(self):
        content, calls = parse_reply(
            'まず読みます。\n<tool_call>\n{"name": "read_file", "arguments": {"path": "a.py"}}\n</tool_call>')
        self.assertEqual(content, "まず読みます。")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"path": "a.py"})
        self.assertEqual(calls[0]["type"], "function")

    def test_multiple_and_fenced(self):
        text = ('<tool_call>```json\n{"name": "a", "arguments": {}}\n```</tool_call>\n'
                '<tool_call>{"name": "b", "arguments": {"n": 1}}</tool_call>')
        content, calls = parse_reply(text)
        self.assertEqual([c["function"]["name"] for c in calls], ["a", "b"])
        self.assertEqual(content, "")
        self.assertEqual(calls[0]["id"], "call_1")
        self.assertEqual(calls[1]["id"], "call_2")

    def test_no_call(self):
        content, calls = parse_reply("完了しました。")
        self.assertEqual(content, "完了しました。")
        self.assertEqual(calls, [])

    def test_broken_json_kept_in_content(self):
        text = '<tool_call>{"name": "a", "arguments": {</tool_call>'
        content, calls = parse_reply(text)
        self.assertEqual(calls, [])
        self.assertIn("<tool_call>", content)

    def test_unclosed_block(self):
        content, calls = parse_reply('<tool_call>\n{"name": "a", "arguments": {"p": "q"}}')
        self.assertEqual(len(calls), 1)
        self.assertEqual(content, "")

    def test_string_arguments(self):
        _, calls = parse_reply('<tool_call>{"name": "a", "arguments": "{\\"p\\": 1}"}</tool_call>')
        self.assertEqual(json.loads(calls[0]["function"]["arguments"]), {"p": 1})

    def test_fenced_json_without_tags(self):
        content, calls = parse_reply('次の操作をお願いします。\n```json\n{"name": "read_file", "arguments": {"path": "a.py"}}\n```')
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        self.assertEqual(content, "次の操作をお願いします。")

    def test_refusal_needs_nudge(self):
        from bridge.protocol import needs_nudge, render_opening
        self.assertTrue(needs_nudge("この環境では read_file という中継ツールは利用できないため、架空の <tool_call> は出力できません。", [], TOOLS))
        self.assertFalse(needs_nudge("【最終回答】完了しました。", [], TOOLS))
        self.assertTrue(needs_nudge("完了しました。", [], TOOLS))   # 印も操作も無い普通の受け答え
        self.assertFalse(needs_nudge("ファイルは存在しません", [], None))
        en = render_opening([normalize_message({"role": "user", "content": "hi"})], TOOLS, lang="en")
        self.assertIn("[Actions the operator can perform]", en)
        self.assertIn("read_file", en)

    def test_warmup_splits_the_opening_into_rules_and_conversation(self):
        from bridge.protocol import WARMUP_HINT, WARMUP_HINT_EN, has_rules_to_explain, render_opening, render_warmup
        msgs = [normalize_message(m) for m in (
            {"role": "system", "content": "作業方針 S"}, {"role": "user", "content": "一覧を見て"})]
        for lang, hint in (("ja", WARMUP_HINT), ("en", WARMUP_HINT_EN)):
            rules, conversation = render_warmup(msgs, TOOLS, lang=lang)
            # 1 通目は決まりだけ（会話は入らない）で、「了解」とだけ答えるよう頼む
            self.assertTrue(rules.endswith("\n" + hint))
            self.assertIn("read_file", rules)
            self.assertIn("作業方針 S", rules)
            self.assertNotIn("一覧を見て", rules)
            # 2 通目は会話（決まりは入らない）。2 通を続けると、まとめて送る 1 通と同じ内容
            self.assertIn("一覧を見て", conversation)
            self.assertNotIn("作業方針 S", conversation)
            self.assertEqual(rules[:-len(hint)] + conversation, render_opening(msgs, TOOLS, lang=lang))
        # 先に伝える決まりが無い（操作も指示も無い）なら、暖機は要らない
        self.assertTrue(has_rules_to_explain(msgs, None))
        self.assertTrue(has_rules_to_explain(msgs[1:], TOOLS))
        self.assertFalse(has_rules_to_explain(msgs[1:], None))
        self.assertFalse(has_rules_to_explain([normalize_message({"role": "system", "content": ""})] + msgs[1:], []))

    def test_own_format_sends_only_the_callers_instructions_and_the_conversation(self):
        from bridge.protocol import WARMUP_HINT, render_delta, render_opening, render_warmup
        msgs = [normalize_message(m) for m in (
            {"role": "system", "content": "呼び出し元の決まり J"}, {"role": "user", "content": "u1"},
            {"role": "assistant", "content": "a1"}, {"role": "user", "content": "u2"})]
        text = render_opening(msgs, None, own_format=True)
        self.assertEqual(text, "呼び出し元の決まり J\n\nu1\n\n<assistant>\na1\n</assistant>\n\nu2")
        for mark in ("【書式】", "<tool_call>", "【最終回答】", "【会話】", "オペレーター", "操作なし"):
            self.assertNotIn(mark, text)
        rules, conversation = render_warmup(msgs, None, own_format=True)
        self.assertEqual(rules, "呼び出し元の決まり J\n\n" + WARMUP_HINT)
        self.assertEqual(conversation, "u1\n\n<assistant>\na1\n</assistant>\n\nu2")
        # 続きにも、この中継の念押しは付けない
        self.assertEqual(render_delta(msgs[3:], hints=False), "u2")
        self.assertIn("【最終回答】", render_delta(msgs[3:]))
        # 長すぎる会話は、これまでどおり中央を省く
        long = [msgs[0], normalize_message({"role": "user", "content": "x" * 5000})]
        self.assertLess(len(render_opening(long, None, own_format=True, max_chars=2000)), 2200)

    def test_a_rebuilt_conversation_keeps_room_for_the_history_whatever_the_length_of_the_instructions(self):
        """実機での様子: 上限 4 万字から指示の長さを引いた残りだけが会話に使われ、指示が長い呼び出し元
        （操作一覧を指示に書く agent-workbench）では、会話が千字に切られていた。"""
        from bridge.protocol import OMITTED, fit_turns, render_opening, render_warmup
        system = {"role": "system", "text": "S" * 39500}
        turns = [{"role": "user", "text": "最初の依頼: 報告書を読んで要約を作る"}]
        for index in range(30):
            turns.append({"role": "assistant", "text": f"request {index} " + "a" * 300})
            turns.append({"role": "user", "text": '{"awb_history":"copilot-json-v1","role":"tool","call_id":"c%d","result_text":"%s"}' % (index, "r" * 900)})
        turns.append({"role": "user", "text": "最後の指示: 表を直す"})
        text = render_opening([system] + turns, None, max_chars=40000, own_format=True, min_history_chars=20000)
        body = text[39502:]
        self.assertGreater(len(body), 15000)                       # 千字ではなく、確保した分量が会話に使われる
        self.assertLessEqual(len(body), 20000)
        self.assertTrue(body.startswith("最初の依頼: 報告書を読んで要約を作る"))     # 最初の依頼は残る
        self.assertTrue(body.endswith("最後の指示: 表を直す"))                         # 新しいほうが残る
        self.assertIn("request 29 ", body)
        self.assertNotIn("request 0 ", body)                       # 古いほうから、発言の単位で省く
        self.assertIn(OMITTED.split("{n}")[0], body)
        # 省いた後の先頭が「結果だけ」にならない（依頼とその結果が泣き別れにならない）
        after = body.split(OMITTED.split("{n}")[1])[1].lstrip()
        self.assertTrue(after.startswith("<assistant>"), after[:60])
        # 確保分を指定しなければ、これまでどおり上限から指示を引いた残り（最低千字）
        self.assertLess(len(render_opening([system] + turns, None, max_chars=40000, own_format=True)[39502:]), 1400)
        # 2 通に分けて送るとき（暖機）は、会話は指示の長さに関係なく上限いっぱいまで
        rules, conversation = render_warmup([system] + turns, None, max_chars=40000, own_format=True, min_history_chars=20000)
        self.assertGreater(len(conversation), 30000)
        self.assertIn("request 0 ", conversation)                  # この例では全部入る
        # 収まるときは何も省かない。いちばん新しい発言は、それだけで上限を超えても（真ん中を省いて）残す
        self.assertEqual(fit_turns(turns[:3], 100000), "\n\n".join([turns[0]["text"], "<assistant>\n" + turns[1]["text"] + "\n</assistant>", turns[2]["text"]]))
        long = fit_turns([turns[0], {"role": "user", "text": "x" * 5000 + "END"}], 2000)
        self.assertTrue(long.endswith("END") and len(long) < 2300)

    def test_a_text_too_long_for_one_post_is_sent_in_parts_and_nothing_is_cut(self):
        """実機での様子: 長い送信は真ん中を省いて 1 通にしていたので、大事な指示や文脈が抜け落ちた。"""
        from bridge.protocol import SPLIT_LAST, SPLIT_PART, split_post
        self.assertEqual(split_post("short", 1000), ["short"])
        self.assertEqual(split_post("x" * 5000, 0), ["x" * 5000])           # 0 = 分けない
        paragraphs = [f"段落 {index}: " + "あ" * 700 for index in range(12)]
        text = "\n\n".join(paragraphs)
        parts = split_post(text, 3000)
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(part) <= 3000 for part in parts))
        n = len(parts)
        self.assertTrue(parts[0].startswith(SPLIT_PART.replace("{i}", "1").replace("{n}", str(n))))
        self.assertTrue(parts[-1].startswith(SPLIT_LAST.replace("{n}", str(n))))
        self.assertIn("「了解」とだけ返してください", parts[0])
        # 前置きを除いてつなげると、元の文と同じ段落がすべて残る（切れ目は段落の境目）
        bodies = [part.split("\n\n", 1)[1] for part in parts]
        self.assertEqual("\n\n".join(bodies), text)
        self.assertTrue(all(body.startswith("段落 ") for body in bodies))
        # 段落も行も無い長い 1 文は、文字数で分ける（何も省かない）
        solid = split_post("y" * 7000, 3000)
        self.assertEqual("".join(part.split("\n\n", 1)[1] for part in solid), "y" * 7000)
        self.assertTrue(split_post(text, 3000, "en")[0].startswith("[Part 1 of "))

    def test_instructions_that_arrive_in_a_continuation_are_marked_as_an_update(self):
        from bridge.protocol import UPDATED, UPDATED_END, UPDATED_EN, render_delta
        delta = [{"role": "system", "text": "新しい指示"}, {"role": "user", "text": "続き"}]
        self.assertEqual(render_delta(delta, hints=False), UPDATED + "\n新しい指示\n" + UPDATED_END + "\n\n続き")
        self.assertTrue(render_delta(delta, hints=False, lang="en").startswith(UPDATED_EN + "\n新しい指示\n"))

    def test_bare_json_without_tags(self):
        # 画面から読むと <tool_call> タグが消え、JSON だけが残ることがある
        text = 'ファイルを読みます。\n{"name": "read_file", "arguments": {"path": "a.py"}}\n{"name": "read_file", "arguments": {"path": "b.py"}}'
        content, calls = parse_reply(text)
        self.assertEqual([json.loads(c["function"]["arguments"])["path"] for c in calls], ["a.py", "b.py"])
        self.assertEqual(content, "ファイルを読みます。")

    def test_plain_json_answer_without_arguments_is_not_a_call(self):
        content, calls = parse_reply('設定は {"name": "x", "value": 1} です。')
        self.assertEqual(calls, [])

    def test_trailing_text_after_json(self):
        _, calls = parse_reply('<tool_call>{"name": "a", "arguments": {}} ← これを実行</tool_call>')
        self.assertEqual(calls[0]["function"]["name"], "a")


if __name__ == "__main__":
    unittest.main()

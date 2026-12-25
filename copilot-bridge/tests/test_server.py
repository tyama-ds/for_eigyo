"""fake 裏方でサーバを立て、OpenAI 形式の往復を確かめる。"""

import json
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server as srv  # noqa: E402
from bridge.config import Config  # noqa: E402
from bridge.fake import FakeWorker, default_responder  # noqa: E402

TOOLS = [{"type": "function", "function": {
    "name": "read_file", "description": "read",
    "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}}]


from bridge.protocol import NO_COPILOT_FILES  # noqa: E402

class ServerTestCase(unittest.TestCase):
    windows = 2
    max_windows = 0   # 0 = 増やさない（ウインドウの取り上げを確かめるテストのため）。増やすテストだけ指定する
    instruction_updates = "changes"

    log_dir = ""

    @classmethod
    def setUpClass(cls):
        cls.cfg = Config(backend="fake", windows=cls.windows, max_windows=cls.max_windows, port=0,
                         log_dir=cls.log_dir, instruction_updates=cls.instruction_updates)
        cls.bridge = srv.Bridge(cls.cfg)
        cls.bridge.start()
        cls.httpd = srv.ThreadingHTTPServer(("127.0.0.1", 0), srv.make_handler(cls.bridge))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        FakeWorker.responder = staticmethod(default_responder)

    def post(self, body, raw=False):
        req = urllib.request.Request(self.base + "/v1/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = r.read().decode()
        return data if raw else json.loads(data)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read().decode())


class ChatTests(ServerTestCase):
    def test_models_and_health(self):
        self.assertTrue(self.get("/health")["ok"])
        self.assertEqual(self.get("/v1/models")["data"][0]["id"], "copilot")

    def test_tool_call_round_trip(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if "<tool_result name=" in text:
                return "【最終回答】読みました。中身は hello です。"
            return 'ファイルを読みます。\n<tool_call>\n{"name": "read_file", "arguments": {"path": "a.txt"}}\n</tool_call>'

        FakeWorker.responder = staticmethod(responder)
        msgs = [{"role": "system", "content": "you are an agent (tc)"},
                {"role": "user", "content": "a.txt を読んで"}]
        r1 = self.post({"model": "copilot", "messages": msgs, "tools": TOOLS})
        m1 = r1["choices"][0]["message"]
        self.assertEqual(r1["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(m1["tool_calls"][0]["function"]["name"], "read_file")
        self.assertEqual(json.loads(m1["tool_calls"][0]["function"]["arguments"]), {"path": "a.txt"})
        self.assertIn("【オペレーターが実行できる操作】", seen[0])
        self.assertIn("read_file", seen[0])

        msgs2 = msgs + [m1, {"role": "tool", "tool_call_id": m1["tool_calls"][0]["id"],
                             "name": "read_file", "content": "hello"}]
        r2 = self.post({"model": "copilot", "messages": msgs2, "tools": TOOLS})
        self.assertEqual(r2["choices"][0]["finish_reason"], "stop")
        self.assertIn("hello", r2["choices"][0]["message"]["content"])
        # 2 回目は差分（ツール結果）だけが送られ、規則は再送されない
        self.assertIn('<tool_result name="read_file">', seen[1])
        self.assertNotIn("【オペレーターが実行できる操作】", seen[1])

        st = self.get("/status")
        sess = [s for s in st["sessions"] if s["turns"] == 2]
        self.assertEqual(len(sess), 1)
        wid = sess[0]["worker"]
        w = next(w for w in st["windows"] if w["id"] == wid)
        self.assertEqual(w["chats"], w["chats"])  # 存在確認

    def test_stream(self):
        FakeWorker.responder = staticmethod(lambda text, w: "流れる回答")
        raw = self.post({"model": "copilot", "stream": True,
                         "messages": [{"role": "user", "content": "stream test"}]}, raw=True)
        events = [json.loads(line[6:]) for line in raw.splitlines()
                  if line.startswith("data: ") and line != "data: [DONE]"]
        self.assertTrue(raw.strip().endswith("data: [DONE]"))
        content = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
        self.assertEqual(content, "流れる回答")
        self.assertEqual(events[-1]["choices"][0]["finish_reason"], "stop")

    def test_bad_request(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.post({"model": "copilot", "messages": []})
        self.assertEqual(cm.exception.code, 400)

    def test_parallel_sessions_use_different_windows(self):
        FakeWorker.responder = staticmethod(lambda text, w: f"from {w.id}")
        FakeWorker.delay_sec = 0.3
        results = {}

        def run(name):
            r = self.post({"model": "copilot", "messages": [
                {"role": "system", "content": f"agent {name}"}, {"role": "user", "content": "go"}]})
            results[name] = r["choices"][0]["message"]["content"]

        ts = [threading.Thread(target=run, args=(n,)) for n in ("p1", "p2")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        FakeWorker.delay_sec = 0.0
        self.assertEqual(sorted(results.values()), ["from w0", "from w1"])


class RestartTests(ServerTestCase):
    windows = 1

    def test_worker_restart_retries_once_with_fresh_chat(self):
        from bridge.pool import WorkerRestarted

        seen = []
        state = {"raised": False}

        def responder(text, worker):
            seen.append(text)
            if not state["raised"]:
                state["raised"] = True
                raise WorkerRestarted("w0: ブラウザを再起動しました（not connected to DevTools）")
            return "復帰後の回答"

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"messages": [{"role": "system", "content": "R"}, {"role": "user", "content": "r1"}]})
        self.assertEqual(r["choices"][0]["message"]["content"], "復帰後の回答")
        self.assertEqual(len(seen), 2)
        self.assertIn("優先です。\nR\n", seen[1])   # 会話を作り直して送り直している
        w = self.get("/status")["windows"][0]
        self.assertEqual(w["chats"], 2)


LONG_RULES = "\n".join(f"規則 {i}: この行は変わらない長い指示の一部です。" for i in range(120))


def instructions(children, tools=("read_file", "spawn_worker")):
    """agent-workbench の指示をまねたもの: 長い決まり + 状態の 1 行（JSON）+ 操作の一覧の 1 行（JSON）。"""
    state = json.dumps({"id": "a-1", "role": "pm", "direct_children": children, "budget": {"limit": 200}},
                       ensure_ascii=False, separators=(",", ":"))
    listed = json.dumps([{"name": name, "description": f"{name} の説明", "parameters": {"type": "object"}}
                         for name in tools], ensure_ascii=False, separators=(",", ":"))
    return LONG_RULES + "\n" + state + "\n" + listed


class InstructionChangeTests(ServerTestCase):
    """実機での様子: 約 2 万 5 千字の指示が 1 行変わるたびに、全文を送り直していた。"""

    windows = 1

    def talk(self, key, systems):
        seen = []

        def responder(text, worker):
            seen.append(text)
            return f"回答 {len(seen)}"

        FakeWorker.responder = staticmethod(responder)
        messages = [{"role": "user", "content": "始めて"}]
        for index, system in enumerate(systems, 1):
            req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(
                {"messages": [{"role": "system", "content": system}] + messages}).encode(),
                headers={"Content-Type": "application/json", "X-Conversation-Id": key})
            with urllib.request.urlopen(req, timeout=10) as r:
                answer = json.loads(r.read().decode())["choices"][0]["message"]["content"]
            messages += [{"role": "assistant", "content": answer}, {"role": "user", "content": f"次 {index}"}]
        return seen

    def test_only_the_changed_item_is_sent(self):
        before = self.get("/status")["windows"][0]["chats"]
        seen = self.talk("run-1/pm", [instructions([]), instructions(["a-2"]), instructions(["a-2"]),
                                      instructions(["a-2", "a-3"], tools=("read_file",))])
        self.assertEqual(len(seen), 4)
        self.assertIn("規則 5", seen[0])                       # 最初は全文
        second = seen[1]
        self.assertIn("【指示の一部が変わりました】", second)
        self.assertIn('direct_children: 今 ["a-2"]（前: []）', second)
        self.assertNotIn("規則 5", second)                     # 変わっていない決まりは送り直さない
        self.assertNotIn("spawn_worker の説明", second)         # 変わっていない操作の説明も送り直さない
        self.assertLess(len(second), 800)
        self.assertGreater(len(instructions(["a-2"])), 3000)
        self.assertIn("次 1", second)                          # 増えた会話は、これまでどおり送る
        self.assertNotIn("指示", seen[2])                       # 指示が同じなら、指示のことは何も送らない
        fourth = seen[3]
        self.assertIn('direct_children: 今 ["a-2","a-3"]', fourth)
        self.assertIn("一覧から外れたもの: spawn_worker", fourth)
        self.assertNotIn('"parameters":{"type":"object"}}', fourth)   # 残った操作の定義は送り直さない（行の書き出しだけ）
        self.assertLess(len(fourth), 900)
        self.assertEqual(self.get("/status")["windows"][0]["chats"], before + 1)   # ずっと同じ Copilot 会話

    def test_a_large_change_sends_the_whole_instructions(self):
        other = "\n".join(f"別の規則 {i}: まったく違う内容です。" for i in range(120))
        seen = self.talk("run-2/pm", [instructions([]), other])
        self.assertIn("【指示の更新】", seen[1])
        self.assertIn("別の規則 5", seen[1])
        self.assertNotIn("【指示の一部が変わりました】", seen[1])


class FullInstructionUpdateTests(InstructionChangeTests):
    instruction_updates = "full"

    def test_only_the_changed_item_is_sent(self):
        seen = self.talk("run-3/pm", [instructions([]), instructions(["a-2"])])
        self.assertIn("【指示の更新】", seen[1])
        self.assertIn("規則 5", seen[1])                        # 設定で、いつも全文にできる


class GrowingWindowTests(ServerTestCase):
    """実機での様子: ウインドウ（2 つ）より担当が多く、会話のたびにウインドウを取り上げ合って作り直していた。"""

    windows = 1
    max_windows = 3

    def ask(self, key, messages):
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps({"messages": messages}).encode(),
                                     headers={"Content-Type": "application/json", "X-Conversation-Id": key})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())["choices"][0]["message"]["content"]

    def test_each_conversation_gets_its_own_window_up_to_the_limit(self):
        histories = {key: [{"role": "system", "content": "S"}, {"role": "user", "content": f"{key} 1"}]
                     for key in ("run-9/pm", "run-9/w1", "run-9/w2")}
        for round_number in range(1, 4):
            for key, messages in histories.items():
                answer = self.ask(key, messages)
                messages += [{"role": "assistant", "content": answer},
                             {"role": "user", "content": f"{key} {round_number + 1}"}]
        status = self.get("/status")
        self.assertEqual(len(status["windows"]), 3)                        # 1 つで始まり、3 つまで増えた
        self.assertEqual([w["chats"] for w in status["windows"]], [1, 1, 1])   # どの会話も、作り直していない
        self.assertEqual(sorted(s["turns"] for s in status["sessions"] if (s["key"] or "").startswith("run-9/")),
                         [3, 3, 3])
        # 上限を超えた 4 つ目の会話は、これまでどおり、使っていない会話からウインドウを取り上げる
        self.ask("run-9/w3", [{"role": "user", "content": "4 人目"}])
        status = self.get("/status")
        self.assertEqual(len(status["windows"]), 3)
        self.assertEqual(sum(w["chats"] for w in status["windows"]), 4)


class FailureReasonTests(ServerTestCase):
    windows = 1

    def failure(self, error):
        def responder(text, worker):
            raise error

        FakeWorker.responder = staticmethod(responder)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post({"messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(caught.exception.code, 503)
        return json.loads(caught.exception.read().decode())["error"]

    def test_the_reason_word_reaches_the_caller(self):
        """呼び出し元（agent-workbench）は失敗の文を画面に出さない。理由は、短い語（code）で伝える。"""
        from bridge.pool import BridgeError

        error = self.failure(BridgeError("w0: 入力欄が見つかりません。いまの画面はサインイン画面です",
                                         code="sign_in_required"))
        self.assertEqual(error["code"], "sign_in_required")
        self.assertEqual(error["type"], "server_error")
        self.assertIn("サインイン画面", error["message"])

    def test_unsafe_editor_stops_without_retrying(self):
        from bridge.pool import BridgeError

        sent = []

        def refuse(text, worker):
            sent.append(worker.id)
            raise BridgeError("送信を中止しました", code="unsafe_editor")

        FakeWorker.responder = staticmethod(refuse)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post({"messages": [{"role": "user", "content": "送信テスト"}]})
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(json.loads(caught.exception.read())["error"]["code"], "unsafe_editor")
        self.assertEqual(len(sent), 1)

    def test_a_failure_without_a_reason_word_keeps_the_status(self):
        from bridge.pool import BridgeError

        self.assertEqual(self.failure(BridgeError("w0: 操作に失敗"))["code"], 503)

    def test_a_lost_editor_is_retried_once_in_a_fresh_chat(self):
        from bridge.pool import ChatLost

        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                raise ChatLost("w0: 送ろうとしたら入力欄がありませんでした", code="editor_missing")
            return "開き直した後の回答"

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"messages": [{"role": "user", "content": "q"}]})
        self.assertEqual(r["choices"][0]["message"]["content"], "開き直した後の回答")
        self.assertEqual(len(seen), 2)

    def test_status_says_whether_the_program_is_as_distributed(self):
        program = self.get("/status")["program"]
        self.assertTrue(program["as_distributed"], program)
        self.assertEqual(program["changed"], [])


class NudgeTests(ServerTestCase):
    windows = 1

    def test_refusal_is_nudged_into_tool_call(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                return "作業対象を確認しましたが、現在アクセス可能な作業領域 /mnt/data に src は存在しませんでした。"
            return '<tool_call>\n{"name": "read_file", "arguments": {"path": "src/util.py"}}\n</tool_call>'

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"messages": [{"role": "system", "content": "N"}, {"role": "user", "content": "src を読んで"}],
                       "tools": TOOLS})
        self.assertEqual(r["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(len(seen), 2)
        self.assertIn("オペレーターへの指示の書式", seen[1])   # 言い直しが送られた
        self.assertIn("【回答の例】", seen[0])
        self.assertIn('"name": "read_file"', seen[0])     # 例は実際のツール名

    def test_no_nudge_without_tools(self):
        seen = []
        FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "ファイルは存在しません")[1])
        r = self.post({"messages": [{"role": "user", "content": "nudge なし"}]})
        self.assertEqual(r["choices"][0]["finish_reason"], "stop")
        self.assertEqual(len(seen), 1)


class TranscriptTests(ServerTestCase):
    windows = 1
    import tempfile as _tf
    log_dir = _tf.mkdtemp(prefix="copilot-bridge-logs-")

    def test_session_transcript_written(self):
        from pathlib import Path

        FakeWorker.responder = staticmethod(lambda text, w: "記録される回答")
        self.post({"messages": [{"role": "user", "content": "記録試験"}]})
        files = list((Path(self.log_dir) / "sessions").glob("*.md"))
        self.assertEqual(len(files), 1)
        body = files[0].read_text(encoding="utf-8")
        self.assertIn("### 送信", body)
        self.assertIn("記録試験", body)
        self.assertIn("記録される回答", body)
        self.assertTrue(list(Path(self.log_dir).glob("*.jsonl")))


class ValidationTests(ServerTestCase):
    windows = 1

    def test_unknown_tool_name_is_nudged(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                return '<tool_call>\n{"name": "open_file", "arguments": {"path": "a"}}\n</tool_call>'
            return '<tool_call>\n{"name": "read_file", "arguments": {"path": "a"}}\n</tool_call>'

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"messages": [{"role": "user", "content": "v1"}], "tools": TOOLS})
        self.assertEqual(r["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "read_file")
        self.assertIn("open_file", seen[1])   # 言い直しに不正な名前を含める

    def test_only_invalid_calls_is_retryable_error(self):
        FakeWorker.responder = staticmethod(
            lambda text, w: '<tool_call>\n{"name": "nope", "arguments": {}}\n</tool_call>')
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.post({"messages": [{"role": "user", "content": "v2"}], "tools": TOOLS})
        self.assertEqual(cm.exception.code, 503)

    def test_conversation_id_header_links_sessions(self):
        seen = []
        FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "ok")[1])

        def post(msgs, key):
            req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps({"messages": msgs}).encode(),
                                         headers={"Content-Type": "application/json", "X-Conversation-Id": key})
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode())

        a = [{"role": "user", "content": "h1"}]
        r1 = post(a, "run-1/pm")
        post(a + [r1["choices"][0]["message"], {"role": "user", "content": "h2"}], "run-1/pm")
        self.assertNotIn("【書式】", seen[1])       # ID で続きと分かり、差分だけ送る
        # 同じ ID なら履歴が省略されても元の会話に最新の質問だけを追記する
        post([{"role": "user", "content": "rewritten"}], "run-1/pm")
        self.assertNotIn("【書式】", seen[2])
        self.assertTrue(seen[2].startswith("rewritten"))
        self.assertNotIn("h1", seen[2])
        st = self.get("/status")
        self.assertTrue(any(s["key"] == "run-1/pm" for s in st["sessions"]))


class WarmupTests(ServerTestCase):
    """新しい会話で、決まりだけを先に送ってから会話を送る（暖機）。"""
    windows = 1

    def setUp(self):
        super().setUp()
        self.cfg.warmup = "client"
        self.seen = []

    def ask(self, msgs, key, *, warm=True, tools=None, model=None):
        headers = {"Content-Type": "application/json", "X-Conversation-Id": key}
        if warm:
            headers["X-Bridge-Warmup"] = "1"
        body = {"messages": msgs, **({"tools": tools} if tools else {}), **({"model": model} if model else {})}
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())

    def record(self, *answers):
        answers = list(answers)

        def responder(text, worker):
            self.seen.append(text)
            return answers.pop(0) if answers else "【最終回答】ok"   # 印の無い返事は言い直しになる
        FakeWorker.responder = staticmethod(responder)

    def test_rules_first_then_the_conversation(self):
        from bridge.protocol import WARMUP_HINT
        self.record("了解", "【最終回答】一覧です")
        msgs = [{"role": "system", "content": "方針 P"}, {"role": "user", "content": "w1 を見て"}]
        chats = self.get("/status")["windows"][0]["chats"]
        r1 = self.ask(msgs, "warm/1", tools=TOOLS)
        self.assertEqual(len(self.seen), 2)
        self.assertIn("【書式】", self.seen[0])
        self.assertIn("方針 P", self.seen[0])
        self.assertIn("read_file", self.seen[0])
        self.assertTrue(self.seen[0].endswith(WARMUP_HINT))
        self.assertNotIn("w1 を見て", self.seen[0])                 # 1 通目に指示は入れない
        self.assertTrue(self.seen[1].startswith("【会話】"))
        self.assertIn("w1 を見て", self.seen[1])
        self.assertNotIn("【書式】", self.seen[1])
        self.assertEqual(r1["choices"][0]["message"]["content"], "一覧です")   # 返すのは 2 通目への返事
        self.assertEqual(self.get("/status")["windows"][0]["chats"], chats + 1)  # 会話は 1 つ
        # 続きは差分だけ。暖機はしない
        self.ask(msgs + [r1["choices"][0]["message"], {"role": "user", "content": "w2"}], "warm/1", tools=TOOLS)
        self.assertEqual(len(self.seen), 3)
        self.assertNotIn("【書式】", self.seen[2])
        # 履歴が書き換わっても同じ ID の会話は暖機を繰り返さない
        self.ask([{"role": "system", "content": "方針 P"}, {"role": "user", "content": "書き換え後"}], "warm/1", tools=TOOLS)
        self.assertEqual(len(self.seen), 4)
        self.assertNotIn(WARMUP_HINT, self.seen[3])
        self.assertTrue(self.seen[3].startswith("書き換え後"))
        self.assertEqual(self.get("/status")["windows"][0]["chats"], chats + 1)

    def test_the_answer_to_the_rules_is_thrown_away(self):
        # 決まりへの返事が操作の形でも、それは読まない（実行させない・呼び出し元に返さない）
        self.record('<tool_call>{"name": "read_file", "arguments": {"path": "x"}}</tool_call>', "【最終回答】終わり")
        r = self.ask([{"role": "user", "content": "w3"}], "warm/2", tools=TOOLS)
        self.assertEqual(r["choices"][0]["message"]["content"], "終わり")
        self.assertNotIn("tool_calls", r["choices"][0]["message"])
        self.assertEqual(r["choices"][0]["finish_reason"], "stop")

    def test_only_when_asked_or_set_and_only_with_rules(self):
        msgs = [{"role": "system", "content": "方針"}, {"role": "user", "content": "w4"}]
        cases = (("client", False, msgs, 1), ("client", True, msgs, 2), ("always", False, msgs, 2),
                 ("off", True, msgs, 1), ("OFF", True, msgs, 1), ("", True, msgs, 2),
                 ("always", True, msgs[1:], 1))                     # 決まりが無ければ（操作も指示も無い）しない
        for index, (mode, asked, sent, count) in enumerate(cases):
            self.cfg.warmup = mode
            self.seen.clear()
            self.record()
            self.ask(sent, f"warm/3-{index}", warm=asked)
            self.assertEqual(len(self.seen), count, (mode, asked))
            if count == 1:
                self.assertIn("【会話】", self.seen[0])               # まとめて 1 通（これまでどおり）
        # 指示だけ（操作一覧なし）でも、頼まれればする: 呼び出し元が自分の書式を指示に書いている場合
        self.cfg.warmup = "client"
        self.seen.clear()
        self.record()
        self.ask(msgs, "warm/3-own", warm=True)
        self.assertEqual(len(self.seen), 2)
        self.assertIn("方針", self.seen[0])
        self.assertNotIn("w4", self.seen[0])

    def test_restart_during_warmup_starts_the_chat_again_once(self):
        from bridge.pool import WorkerRestarted
        state = {"raised": 0}

        def responder(text, worker):
            self.seen.append(text)
            if state["raised"] < 1:
                state["raised"] += 1
                raise WorkerRestarted("w0: ブラウザを再起動しました")
            return "【最終回答】復帰"
        FakeWorker.responder = staticmethod(responder)
        chats = self.get("/status")["windows"][0]["chats"]
        r = self.ask([{"role": "system", "content": "方針"}, {"role": "user", "content": "w5"}], "warm/4")
        self.assertEqual(r["choices"][0]["message"]["content"], "復帰")
        # 決まり（再起動で失敗）→ 会話を作り直して 決まり → 会話
        self.assertEqual(["【会話】" in text for text in self.seen], [False, False, True])
        self.assertEqual(self.get("/status")["windows"][0]["chats"], chats + 2)

    def test_second_restart_is_an_error(self):
        from bridge.pool import WorkerRestarted

        def responder(text, worker):
            self.seen.append(text)
            raise WorkerRestarted("w0: ブラウザを再起動しました")
        FakeWorker.responder = staticmethod(responder)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.ask([{"role": "system", "content": "方針"}, {"role": "user", "content": "w6"}], "warm/5")
        self.assertEqual(caught.exception.code, 503)
        self.assertEqual(len(self.seen), 2)                         # やり直しは 1 回だけ


class WarmupFallbackTests(ServerTestCase):
    windows = 1

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cfg.models = {"gpt": "GPT-5", "opus": "Claude Opus"}
        cls.cfg.model_fallbacks = ["opus", "gpt"]
        cls.cfg.warmup = "always"

    def test_model_stalled_on_the_rules_falls_back_and_warms_the_next_model(self):
        from bridge.pool import ModelStalled
        seen = []

        def responder(text, worker):
            seen.append((worker.models_selected[-1], "【会話】" in text))
            if worker.models_selected[-1] == "Claude Opus":
                raise ModelStalled("w0: 90 秒たっても生成が始まりません")
            return "【最終回答】gpt で回答"
        FakeWorker.responder = staticmethod(responder)
        r = self.post({"model": "opus", "messages": [{"role": "system", "content": "方針"}, {"role": "user", "content": "wf1"}]})
        self.assertEqual(r["choices"][0]["message"]["content"], "gpt で回答")
        # opus は決まりの時点で詰まる → gpt で会話を作り直し、決まり → 会話
        self.assertEqual(seen, [("Claude Opus", False), ("GPT-5", False), ("GPT-5", True)])


class OwnFormatTests(ServerTestCase):
    """呼び出し元が自分の書式を持つとき、この中継の規則・書式・念押し・言い直しを付けない。"""
    windows = 1
    SYSTEM = {"role": "system", "content": "呼び出し元の決まり J: JSON を 1 つだけ返す"}

    def setUp(self):
        super().setUp()
        self.cfg.own_format, self.cfg.warmup = "client", "client"
        self.seen = []

    def ask(self, msgs, key, *, own=True, warm=False, tools=None):
        headers = {"Content-Type": "application/json", "X-Conversation-Id": key}
        if own:
            headers["X-Bridge-Format"] = "own"
        if warm:
            headers["X-Bridge-Warmup"] = "1"
        body = {"messages": msgs, **({"tools": tools} if tools else {})}
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(body).encode(), headers=headers)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())

    def record(self, *answers):
        answers = list(answers)

        def responder(text, worker):
            self.seen.append(text)
            return answers.pop(0) if answers else "【最終回答】ok"
        FakeWorker.responder = staticmethod(responder)

    def test_only_the_callers_instructions_are_sent_and_the_answer_comes_back_as_written(self):
        answers = ('{"awb_protocol":"copilot-json-v1","kind":"final","text":"done"}',
                   '<tool_call>\n{"name": "read_file", "arguments": {"path": "x"}}\n</tool_call>',
                   '【最終回答】{"name": "read_file", "arguments": {"path": "x"}}',
                   "この環境ではツールは利用できません。ファイルは存在しません。")
        for index, answer in enumerate(answers):
            self.seen.clear()
            self.record(answer)
            r = self.ask([self.SYSTEM, {"role": "user", "content": f"o{index}"}], f"own/1-{index}")
            # 送るのは呼び出し元の指示と会話だけ
            self.assertEqual(self.seen, [NO_COPILOT_FILES + "\n\n" + self.SYSTEM["content"] + f"\n\no{index}"])
            # 回答はそのまま: 操作として読まない・印を取らない・言い直させない
            message = r["choices"][0]["message"]
            self.assertEqual(message["content"], answer)
            self.assertNotIn("tool_calls", message)
            self.assertEqual(r["choices"][0]["finish_reason"], "stop")

    def test_the_callers_own_record_of_the_answer_continues_the_same_chat(self):
        self.record("回答 1（Copilot が書いたまま）", "回答 2")
        msgs = [self.SYSTEM, {"role": "user", "content": "o-first"}]
        chats = self.get("/status")["windows"][0]["chats"]
        self.ask(msgs, "own/2")
        # 呼び出し元は、回答を自分の記録（呼び出し ID つき）に直して送り返す
        record = {"role": "assistant", "content": '{"history":"assistant","requests":[{"call_id":"c1","tool":"read_file"}]}'}
        result = {"role": "user", "content": '{"history":"tool","call_id":"c1","result_text":"中身"}'}
        r2 = self.ask(msgs + [record, result], "own/2")
        self.assertEqual(r2["choices"][0]["message"]["content"], "回答 2")
        self.assertEqual(self.get("/status")["windows"][0]["chats"], chats + 1)      # 同じ会話の続き
        self.assertEqual(self.seen[1], "<assistant>\n" + record["content"] + "\n</assistant>\n\n" + result["content"])
        # この中継の書式で回答の原文が変わっても、同じ ID なら最新の発言だけを追記
        self.seen.clear()
        self.record()
        self.ask(msgs, "own/3", own=False)
        self.ask(msgs + [record, result], "own/3", own=False)
        self.assertNotIn("【書式】", self.seen[1])
        self.assertNotIn("o-first", self.seen[1])
        self.assertTrue(self.seen[1].startswith(result["content"]))

    def test_instructions_that_change_during_the_work_do_not_start_a_new_chat(self):
        """実機での様子: agent-workbench の指示は作業の途中で変わる。そのたびに新しい会話になり、
        Copilot は自分が何をしたかを覚えていなかった（同じ操作を繰り返した）。"""
        from bridge.protocol import UPDATED, UPDATED_END
        self.record("回答 1", "回答 2", "回答 3")
        first = [self.SYSTEM, {"role": "user", "content": "u-first"}]
        chats = sum(w["chats"] for w in self.get("/status")["windows"])
        self.ask(first, "own/upd")
        record = {"role": "assistant", "content": '{"history":"assistant","requests":[{"call_id":"c1","tool":"plan_work"}]}'}
        result = {"role": "user", "content": '{"history":"tool","call_id":"c1","result_text":"計画を受理"}'}
        changed = {"role": "system", "content": "呼び出し元の決まり J: JSON を 1 つだけ返す\n計画は受理済み。使える操作: a, b, c"}
        r2 = self.ask([changed, first[1], record, result], "own/upd")
        self.assertEqual(r2["choices"][0]["message"]["content"], "回答 2")
        self.assertEqual(sum(w["chats"] for w in self.get("/status")["windows"]), chats + 1)     # 新しい会話は作らない
        self.assertEqual(self.seen[1], UPDATED + "\n" + changed["content"] + "\n" + UPDATED_END
                         + "\n\n<assistant>\n" + record["content"] + "\n</assistant>\n\n" + result["content"])
        # 次に指示が同じなら、増えた分だけ
        record2 = {"role": "assistant", "content": '{"history":"assistant","text":"回答 2 の記録"}'}
        self.ask([changed, first[1], record, result, record2, {"role": "user", "content": "u-next"}], "own/upd")
        self.assertEqual(self.seen[2], "<assistant>\n" + record2["content"] + "\n</assistant>\n\nu-next")
        self.assertEqual(sum(w["chats"] for w in self.get("/status")["windows"]), chats + 1)

    def test_long_instructions_and_history_go_in_several_posts_instead_of_being_cut(self):
        """実機での様子: 作り直した会話では、長い指示の後に履歴が千字しか残らず、同じ操作を繰り返した。"""
        from bridge.protocol import SPLIT_LAST, SPLIT_PART
        self.cfg.max_message_chars, self.cfg.max_resend_chars, self.cfg.min_history_chars = 3000, 100000, 30000
        try:
            system = {"role": "system", "content": "\n\n".join(f"決まり {i}: " + "き" * 500 for i in range(10))}
            msgs = [system, {"role": "user", "content": "最初の依頼"}]
            for index in range(8):
                msgs.append({"role": "assistant", "content": '{"history":"assistant","n":%d}' % index})
                msgs.append({"role": "user", "content": '{"history":"tool","n":%d,"result_text":"%s"}' % (index, "け" * 600)})
            msgs.append({"role": "user", "content": "最後の指示"})
            # 途中の投稿には「了解」、最後の投稿にだけ回答を返す
            def responder(text, worker):
                self.seen.append(text)
                return "了解" if "まだ作業も回答もせず" in text else '{"kind":"final","text":"done"}'
            FakeWorker.responder = staticmethod(responder)
            r = self.ask(msgs, "own/long")
            self.assertEqual(r["choices"][0]["message"]["content"], '{"kind":"final","text":"done"}')
            self.assertGreater(len(self.seen), 3)
            self.assertTrue(all(len(text) <= 3000 for text in self.seen))
            n = len(self.seen)
            self.assertTrue(self.seen[0].startswith(SPLIT_PART.replace("{i}", "1").replace("{n}", str(n))))
            self.assertTrue(self.seen[-1].startswith(SPLIT_LAST.replace("{n}", str(n))))
            whole = "\n\n".join(text.split("\n\n", 1)[1] for text in self.seen)
            for needle in ("決まり 0: ", "決まり 9: ", "最初の依頼", '"n":0', '"n":7', "最後の指示"):
                self.assertIn(needle, whole)                       # 指示も履歴も、何も省かれていない
            self.assertNotIn("中略", whole)
            self.assertNotIn("省略しました", whole)
        finally:
            self.cfg.max_message_chars, self.cfg.max_resend_chars, self.cfg.min_history_chars = 20000, 160000, 30000

    def test_with_warmup_the_instructions_go_first(self):
        from bridge.protocol import WARMUP_HINT
        self.record("了解", '{"kind":"final","text":"x"}')
        r = self.ask([self.SYSTEM, {"role": "user", "content": "o-warm"}], "own/4", warm=True)
        self.assertEqual(self.seen, [NO_COPILOT_FILES + "\n\n" + self.SYSTEM["content"] + "\n\n" + WARMUP_HINT, "o-warm"])
        self.assertEqual(r["choices"][0]["message"]["content"], '{"kind":"final","text":"x"}')

    def test_only_when_asked_without_tools_with_instructions_and_not_turned_off(self):
        user = {"role": "user", "content": "o-cases"}
        cases = (("client", True, [self.SYSTEM, user], None, True),
                 ("client", False, [self.SYSTEM, user], None, False),     # 頼まれていない
                 ("off", True, [self.SYSTEM, user], None, False),         # 設定で止めてある
                 ("client", True, [self.SYSTEM, user], TOOLS, False),     # tools がある: 読むのはこの中継
                 ("client", True, [user], None, False))                   # 指示が無い: 伝える書式が無い
        for index, (mode, asked, msgs, tools, own) in enumerate(cases):
            self.cfg.own_format = mode
            self.seen.clear()
            self.record()
            self.ask(msgs, f"own/5-{index}", own=asked, tools=tools)
            self.assertEqual("【書式】" not in self.seen[0], own, (mode, asked, bool(tools)))


class FinalMarkTests(ServerTestCase):
    windows = 1

    def test_plain_chat_without_mark_is_nudged_then_accepted(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                return "はい、承知しました。ファイルを確認して進めますね。"   # 普通の受け答え（書式違反）
            return "【最終回答】作業は不要です。"

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"messages": [{"role": "user", "content": "fm1"}], "tools": TOOLS})
        self.assertEqual(len(seen), 2)
        self.assertIn("書式が守られていません", seen[1])
        self.assertEqual(r["choices"][0]["finish_reason"], "stop")
        self.assertEqual(r["choices"][0]["message"]["content"], "作業は不要です。")   # 印は除く
        self.assertIn("【念押し】", seen[0])
        self.assertIn("【元の指示（参考情報）】", seen[0])

    def test_no_tools_plain_chat_is_not_nudged(self):
        seen = []
        FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "普通の答え")[1])
        r = self.post({"messages": [{"role": "user", "content": "fm2"}]})
        self.assertEqual(len(seen), 1)
        self.assertEqual(r["choices"][0]["message"]["content"], "普通の答え")


class ModelSelectTests(ServerTestCase):
    windows = 1

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cfg.models = {"gpt": "GPT-5", "opus": "Claude Opus"}

    def test_models_listed_and_label_passed_to_new_chat(self):
        ids = [m["id"] for m in self.get("/v1/models")["data"]]
        self.assertEqual(ids, ["copilot", "gpt", "opus"])
        FakeWorker.responder = staticmethod(lambda text, w: "【最終回答】ok")
        self.post({"model": "opus", "messages": [{"role": "user", "content": "ms1"}]})
        self.post({"model": "Claude Opus", "messages": [{"role": "user", "content": "ms2"}]})
        self.post({"model": "copilot", "messages": [{"role": "user", "content": "ms3"}]})
        w = self.bridge.pool.workers[0]
        self.assertEqual(w.models_selected[-3:], ["Claude Opus", "Claude Opus", None])


class FallbackTests(ServerTestCase):
    windows = 1

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.cfg.models = {"gpt": "GPT-5", "opus": "Claude Opus"}
        cls.cfg.model_fallbacks = ["opus", "gpt"]
        cls.cfg.model_cooldown_sec = 600

    def test_usage_limit_without_another_model_is_429_without_retrying(self):
        from bridge.pool import BridgeError

        seen = []

        def limited(text, worker):
            seen.append(worker.models_selected[-1])
            raise BridgeError("1 日の上限に達しました。午前9:00 にもう一度ご確認ください。", code="usage_limit")

        FakeWorker.responder = staticmethod(limited)
        fallbacks, self.cfg.model_fallbacks = self.cfg.model_fallbacks, []
        try:
            with self.assertRaises(urllib.error.HTTPError) as caught:
                self.post({"model": "opus", "messages": [{"role": "user", "content": "quota check"}]})
        finally:
            self.cfg.model_fallbacks = fallbacks
        self.assertEqual(caught.exception.code, 429)
        error = json.loads(caught.exception.read())["error"]
        self.assertEqual(error["type"], "rate_limit_error")
        self.assertEqual(error["code"], "usage_limit")
        self.assertIn("午前9:00", error["message"])
        self.assertEqual(seen, ["Claude Opus"])
        self.assertNotIn("Claude Opus", self.get("/status")["cooldown"])

    def test_usage_limit_switches_to_the_next_model_for_the_rest_of_the_day(self):
        from bridge.pool import BridgeError

        seen = []

        def limited_on_opus(text, worker):
            seen.append(worker.models_selected[-1])
            if worker.models_selected[-1] == "Claude Opus":
                raise BridgeError("1 日の上限に達しました。", code="usage_limit")
            return "【最終回答】gpt です"

        FakeWorker.responder = staticmethod(limited_on_opus)
        try:
            r = self.post({"model": "opus", "messages": [{"role": "user", "content": "quota switch 1"}]})
            self.assertEqual(r["choices"][0]["message"]["content"], "gpt です")
            self.assertEqual(seen, ["Claude Opus", "GPT-5"])
            self.assertGreater(self.get("/status")["cooldown"]["Claude Opus"], 600)   # 冷却 600 秒ではなく、日付が変わるまで
            # 次の要求は、最初から切り替え先で送る（上限のモデルを試し直さない）
            self.post({"model": "opus", "messages": [{"role": "user", "content": "quota switch 2"}]})
            self.assertEqual(seen, ["Claude Opus", "GPT-5", "GPT-5"])
        finally:
            self.bridge._cooldown.clear()
            self.bridge._stalls.clear()

    def test_no_reply_after_sending_is_retried_once_in_a_new_chat_with_the_next_model(self):
        from bridge.pool import BridgeError

        seen = []

        def stalled_on_opus(text, worker):
            seen.append((worker.models_selected[-1], worker.chats))
            if worker.models_selected[-1] == "Claude Opus":
                e = BridgeError("90 秒たっても生成が始まりません", code="submission_uncertain")
                e.submitted = True
                raise e
            return "【最終回答】続けます"

        FakeWorker.responder = staticmethod(stalled_on_opus)
        try:
            r = self.post({"model": "opus", "messages": [{"role": "user", "content": "stall switch"}]})
            self.assertEqual(r["choices"][0]["message"]["content"], "続けます")
            self.assertEqual([m for m, _ in seen], ["Claude Opus", "GPT-5"])
            self.assertEqual(seen[1][1], seen[0][1] + 1)   # 同じ会話には送り直さない（新しい会話）
            self.assertFalse(any(w["reserved"] for w in self.get("/status")["windows"]))
        finally:
            self.bridge._cooldown.clear()
            self.bridge._stalls.clear()

    def test_security_check_is_403_without_changing_models_or_retrying(self):
        from bridge.pool import BridgeError

        seen = []

        def challenge(text, worker):
            seen.append(worker.models_selected[-1])
            raise BridgeError("本人確認が必要です", code="security_check_required")

        FakeWorker.responder = staticmethod(challenge)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self.post({"model": "opus", "messages": [{"role": "user", "content": "security check"}]})
        self.assertEqual(caught.exception.code, 403)
        error = json.loads(caught.exception.read())["error"]
        self.assertEqual(error["code"], "security_check_required")
        self.assertEqual(seen, ["Claude Opus"])
        self.assertNotIn("Claude Opus", self.get("/status")["cooldown"])

    def test_stalled_model_falls_back_and_cools_down(self):
        from bridge.pool import ModelStalled

        seen = []

        def responder(text, worker):
            seen.append(worker.models_selected[-1])
            if worker.models_selected[-1] == "Claude Opus":
                raise ModelStalled("w0: 90 秒たっても生成が始まりません")
            return "【最終回答】gpt で回答"

        FakeWorker.responder = staticmethod(responder)
        r = self.post({"model": "opus", "messages": [{"role": "user", "content": "fb1"}]})
        self.assertEqual(r["choices"][0]["message"]["content"], "gpt で回答")
        self.assertEqual(seen, ["Claude Opus", "GPT-5"])      # opus で詰まり → gpt で作り直し
        self.assertIn("Claude Opus", self.get("/status")["cooldown"])
        # 冷却中は最初から gpt へ
        seen.clear()
        self.post({"model": "opus", "messages": [{"role": "user", "content": "fb2"}]})
        self.assertEqual(seen, ["GPT-5"])

    def test_repeated_stall_switches_until_midnight(self):
        from bridge.pool import ModelStalled

        self.bridge._cooldown.clear(); self.bridge._stalls.clear()
        self.cfg.model_exhaust_after = 2

        def responder(text, worker):
            if worker.models_selected[-1] == "Claude Opus":
                raise ModelStalled("枠切れ")
            return "【最終回答】gpt"

        FakeWorker.responder = staticmethod(responder)
        self.post({"model": "opus", "messages": [{"role": "user", "content": "ex1"}]})
        self.assertLess(self.get("/status")["cooldown"]["Claude Opus"], 700)       # 1 回目は短い冷却
        self.bridge._cooldown["Claude Opus"] = 0                                   # 冷却明けを再現
        self.post({"model": "opus", "messages": [{"role": "user", "content": "ex2"}]})
        st = self.get("/status")
        self.assertGreater(st["cooldown"]["Claude Opus"], 700)                     # 2 回目で日付が変わるまで
        self.assertEqual(st["stalls"]["Claude Opus"], 2)
        self.bridge._cooldown.clear(); self.bridge._stalls.clear()

    def test_success_resets_stall_count(self):
        self.bridge._cooldown.clear(); self.bridge._stalls["GPT-5"] = 1
        FakeWorker.responder = staticmethod(lambda text, w: "【最終回答】ok")
        self.post({"model": "gpt", "messages": [{"role": "user", "content": "rs1"}]})
        self.assertNotIn("GPT-5", self.get("/status")["stalls"])

    def test_all_models_stalled_is_503(self):
        from bridge.pool import ModelStalled

        def responder(text, worker):
            raise ModelStalled("詰まり")

        FakeWorker.responder = staticmethod(responder)
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.post({"model": "gpt", "messages": [{"role": "user", "content": "fb3"}]})
        self.assertEqual(cm.exception.code, 503)
        self.bridge._cooldown.clear(); self.bridge._stalls.clear()


class CopilotFileTests(ServerTestCase):
    """Copilot 側で作られたファイルは依頼者の PC に届かない: 作らせない注意を付け、作っていたらやり直させる。"""
    windows = 1

    def test_reply_with_copilot_side_file_is_redone_in_the_same_chat(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                return "レポートを作成しました。[report.docx](sandbox:/mnt/data/report.docx)"
            return "【最終回答】本文: 見出し 1 …"

        FakeWorker.responder = staticmethod(responder)
        chats = self.bridge.pool.workers[0].chats
        r = self.post({"messages": [{"role": "user", "content": "cf1 レポートを作って"}]})
        self.assertEqual(len(seen), 2)
        self.assertIn("実行環境についての注意", seen[0])
        self.assertIn("Copilot 側でファイルを作成している", seen[1])
        self.assertEqual(r["choices"][0]["message"]["content"], "本文: 見出し 1 …")
        self.assertEqual(self.bridge.pool.workers[0].chats, chats + 1)   # やり直しのために会話を作り直さない

    def test_own_format_caller_also_gets_the_note_and_the_redo(self):
        seen = []

        def responder(text, worker):
            seen.append(text)
            if len(seen) == 1:
                return '{"kind":"final","text":"[a.xlsx](sandbox:/mnt/data/a.xlsx)"}'
            return '{"kind":"requests","requests":[{"tool":"delegate","args":{}}]}'

        FakeWorker.responder = staticmethod(responder)
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps({"messages": [
            {"role": "system", "content": "呼び出し元の決まり: JSON を 1 つだけ返す"}, {"role": "user", "content": "cf2"}]}).encode(),
            headers={"Content-Type": "application/json", "X-Bridge-Format": "own", "X-Conversation-Id": "cf/pm"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            r = json.loads(resp.read().decode())
        self.assertTrue(seen[0].startswith("【実行環境についての注意】"))
        self.assertNotIn("【書式】", seen[0])                     # この中継の書式は付けない
        self.assertEqual(r["choices"][0]["message"]["content"], seen and '{"kind":"requests","requests":[{"tool":"delegate","args":{}}]}')

    def test_setting_off_changes_nothing(self):
        seen = []
        self.cfg.forbid_copilot_files = False
        try:
            FakeWorker.responder = staticmethod(lambda t, w: (seen.append(t), "【最終回答】[x](sandbox:/mnt/data/x.txt)")[1])
            self.post({"messages": [{"role": "user", "content": "cf3"}]})
        finally:
            self.cfg.forbid_copilot_files = True
        self.assertEqual(len(seen), 1)
        self.assertNotIn("実行環境についての注意", seen[0])

    def test_mentioning_the_folder_is_not_a_file(self):
        seen = []
        FakeWorker.responder = staticmethod(lambda t, w: (seen.append(t), "【最終回答】/mnt/data は使いません。worker が summary.docx を作成しました")[1])
        self.post({"messages": [{"role": "user", "content": "cf4"}]})
        self.assertEqual(len(seen), 1)


class EvictionTests(ServerTestCase):
    windows = 1

    def test_evicted_session_resends_full_history(self):
        seen = []
        FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "ok")[1])
        a = [{"role": "system", "content": "A"}, {"role": "user", "content": "a1"}]
        b = [{"role": "system", "content": "B"}, {"role": "user", "content": "b1"}]
        ra = self.post({"messages": a})
        self.post({"messages": b})          # 唯一のウインドウを B が取る
        a2 = a + [ra["choices"][0]["message"], {"role": "user", "content": "a2"}]
        self.post({"messages": a2})         # A は会話を作り直して全履歴を送る
        self.assertIn("優先です。\nA\n", seen[2])
        self.assertIn("a1", seen[2])
        self.assertIn("<assistant>", seen[2])
        self.assertIn("a2", seen[2])

    def test_a_conversation_that_lost_its_window_reopens_its_own_chat(self):
        """実機での様子: ウインドウ 2 つに対して担当（PM・作業者・レビュー担当）が多く、ウインドウを取り上げられた
        会話は、戻るたびに新しい会話として作り直していた。Copilot 側に残っている元の会話を開き直して続ける。"""
        seen = []
        FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "ok")[1])
        FakeWorker.addresses = True
        try:
            a = [{"role": "system", "content": "A2"}, {"role": "user", "content": "a1"}]
            b = [{"role": "system", "content": "B2"}, {"role": "user", "content": "b1"}]
            ra = self.post({"messages": a})
            rb = self.post({"messages": b})         # 唯一のウインドウを B が取る
            chats = self.get("/status")["windows"][0]["chats"]
            a2 = a + [ra["choices"][0]["message"], {"role": "user", "content": "a2"}]
            self.post({"messages": a2})             # A は元の会話を開き直し、増えた分だけを送る
            self.assertEqual(self.get("/status")["windows"][0]["chats"], chats)        # 新しい会話は作らない
            self.assertTrue(seen[2].startswith("a2"), seen[2][:80])
            self.assertNotIn("a1", seen[2])
            b2 = b + [rb["choices"][0]["message"], {"role": "user", "content": "b2"}]
            self.post({"messages": b2})             # B も同じ
            self.assertEqual(self.get("/status")["windows"][0]["chats"], chats)
            self.assertTrue(seen[3].startswith("b2"))
            # 開き直せないとき（会話が残っていない）は、これまでどおり作り直して履歴を送る
            FakeWorker.known_chats.clear()
            a3 = a2 + [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "a3"}]
            self.post({"messages": a3})
            self.assertEqual(self.get("/status")["windows"][0]["chats"], chats + 1)
            self.assertIn("a1", seen[4])
            self.assertIn("a3", seen[4])
            # 設定で止められる
            self.cfg.restore_chats = False
            b3 = b2 + [{"role": "assistant", "content": "ok"}, {"role": "user", "content": "b3"}]
            self.post({"messages": b3})
            self.assertIn("b1", seen[5])
        finally:
            FakeWorker.addresses = False
            self.cfg.restore_chats = True


class CloseTests(ServerTestCase):
    """作業が終わった・止めたときに、呼び出し元の頼みで Copilot 側の会話を片づける。"""
    windows = 2

    def ask(self, msgs, key):
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps({"messages": msgs}).encode(),
                                     headers={"Content-Type": "application/json", "X-Conversation-Id": key})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read().decode())

    def close(self, body):
        req = urllib.request.Request(self.base + "/v1/conversations/close", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def test_the_chats_of_a_finished_work_are_deleted_and_those_to_keep_are_left(self):
        FakeWorker.addresses, FakeWorker.deleted = True, []
        try:
            for key in ("r-1/pm", "r-1/w1", "r-1/w2", "r-2/pm"):     # 2 ウインドウに会話 4 つ
                self.ask([{"role": "system", "content": key}, {"role": "user", "content": "go"}], key)
            keys = lambda: sorted(s["key"] for s in self.get("/status")["sessions"] if s["key"])   # noqa: E731
            self.assertEqual([k for k in keys() if k.startswith("r-")], ["r-1/pm", "r-1/w1", "r-1/w2", "r-2/pm"])
            # 作業 r-1 が終わった: その会話だけを閉じる。エラーで止まった担当（w2）の会話は残す
            status, result = self.close({"prefix": "r-1/", "keep": ["r-1/w2"]})
            self.assertEqual((status, result["sessions"], result["deleted"], result["kept"], result["not_deleted"]), (200, 3, 2, 1, []))
            self.assertEqual(len(FakeWorker.deleted), 2)              # ウインドウに無かった会話も、開き直して削除する
            self.assertEqual([k for k in keys() if k.startswith("r-")], ["r-1/w2", "r-2/pm"])
            # 同じ頼みをもう一度: 残っているのは残す 1 件だけ
            self.assertEqual(self.close({"prefix": "r-1/", "keep": ["r-1/w2"]})[1]["deleted"], 0)
            # 閉じた会話に続きが来たら、新しい会話として作り直す（履歴を送り直す）
            seen = []
            FakeWorker.responder = staticmethod(lambda text, w: (seen.append(text), "ok")[1])
            self.ask([{"role": "system", "content": "r-1/pm"}, {"role": "user", "content": "go"},
                      {"role": "assistant", "content": "（fake）"}, {"role": "user", "content": "more"}], "r-1/pm")
            self.assertIn("go", seen[0])
            self.assertIn("more", seen[0])
            # 設定で止めてあれば、Copilot 側は削除せず、この中継の記録だけを片づける
            self.cfg.delete_chats_on_request = False
            before = len(FakeWorker.deleted)
            status, result = self.close({"prefix": "r-2/"})
            self.assertEqual((result["deleted"], len(result["not_deleted"]), len(FakeWorker.deleted)), (0, 1, before))
            self.assertNotIn("r-2/pm", keys())
            # prefix の無い頼みは受けない（全部の会話を消してしまわないように）
            for bad in ({}, {"prefix": ""}, {"prefix": "r-"}, {"prefix": 3}):
                self.assertEqual(self.close(bad)[0], 400)
        finally:
            FakeWorker.addresses = False
            self.cfg.delete_chats_on_request = True


if __name__ == "__main__":
    unittest.main()

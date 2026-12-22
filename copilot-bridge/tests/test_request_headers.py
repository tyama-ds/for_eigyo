"""ローカルの模擬サーバーで、クライアントの再試行が二重送信にならないか確かめる。"""

import json
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

if __package__:
    from .test_server import ServerTestCase
else:
    from test_server import ServerTestCase

from bridge.fake import FakeWorker
from bridge.pool import BridgeError


class RequestHeaderTests(ServerTestCase):
    def setUp(self):
        super().setUp()
        self.send = Mock(return_value="【最終回答】応答")
        change = patch.object(FakeWorker, "responder", staticmethod(self.send))
        change.start()
        self.addCleanup(change.stop)
        self.before = self.chats()

    def chats(self):
        return sum(w["chats"] for w in self.get("/status")["windows"])

    def request(self, text="確認", *, conversation=None, request_id=None, stream=False):
        headers = {"Content-Type": "application/json"}
        if conversation:
            headers["X-Conversation-Id"] = conversation
        if request_id:
            headers["Idempotency-Key"] = request_id
        body = {"messages": [{"role": "user", "content": text}], "stream": stream}
        request = urllib.request.Request(self.base + "/v1/chat/completions",
                                         data=json.dumps(body).encode(), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=10) as response:
                if stream:
                    self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                    return response.status, response.read().decode()
                return response.status, json.load(response)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def test_conversation_id_replays_identical_request_only(self):
        status, result = self.request(conversation="conv-A")
        self.assertEqual(status, 200)
        self.assertEqual(self.request(conversation="conv-A"), (200, result))
        self.assertEqual(self.chats(), self.before + 1)
        for text, conversation in (("確認", "conv-B"), ("別の内容", "conv-A")):
            status, other = self.request(text, conversation=conversation)
            self.assertEqual(status, 200)
            self.assertNotEqual(other["id"], result["id"])
        self.assertEqual(self.send.call_count, 3)

    def test_idempotency_key_replays_and_keeps_distinct_keys_separate(self):
        status, result = self.request(request_id="one")
        self.assertEqual(status, 200)
        self.assertEqual(self.request(request_id="one"), (200, result))
        status, second = self.request(request_id="two")
        self.assertEqual(status, 200)
        self.assertNotEqual(second["id"], result["id"])
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.chats(), self.before + 2)

    def test_conflict_on_changed_body_or_stream_but_never_across_conversation_ids(self):
        headers = {"conversation": "scope-A", "request_id": "reused"}
        status, result = self.request(**headers)
        self.assertEqual(status, 200)
        for options in ({"text": "異なる内容"}, {"stream": True}):
            status, error = self.request(**headers, **options)
            self.assertEqual(status, 422)
            self.assertEqual(error["error"]["code"], "idempotency_conflict")
        self.assertEqual(self.request(**headers), (200, result))
        self.assertEqual(self.send.call_count, 1)
        status, other = self.request(conversation="scope-B", request_id="reused")
        self.assertEqual(status, 200)
        self.assertNotEqual(other["id"], result["id"])
        self.assertEqual(self.send.call_count, 2)

    def test_stream_replay_is_still_a_complete_sse_response(self):
        options = {"request_id": "stream-once", "stream": True}
        status, stream = self.request(**options)
        self.assertEqual(status, 200)
        self.assertIn("応答", stream)
        self.assertTrue(stream.endswith("data: [DONE]\n\n"))
        self.assertEqual(self.request(**options), (200, stream))
        self.assertEqual(self.send.call_count, 1)

    def test_close_invalidates_the_closed_conversation_only(self):
        a = {"conversation": "task/close", "request_id": "request"}
        b = {"conversation": "task/keep", "request_id": "request"}
        first = self.request(**a)
        kept = self.request(**b)
        data = json.dumps({"prefix": "task/", "keep": ["task/keep"]}).encode()
        req = urllib.request.Request(self.base + "/v1/conversations/close", data=data,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as response:
            self.assertEqual(json.load(response)["kept"], 1)
        self.assertEqual(self.request(**b), kept)
        self.assertNotEqual(self.request(**a)[1]["id"], first[1]["id"])
        self.assertEqual(self.send.call_count, 3)

    def test_submission_uncertain_is_422_without_opening_or_sending_again(self):
        self.send.side_effect = BridgeError("送信結果が不明です", code="submission_uncertain")
        for options in ({"conversation": "uncertain", "request_id": "try-once"}, {}):
            for _ in range(2):
                status, error = self.request("送信後の切断", **options)
                self.assertEqual(status, 422)
                self.assertEqual(error["error"]["code"], "submission_uncertain")
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual(self.chats(), self.before + 2)

    def test_anonymous_duplicate_during_send_cannot_obtain_the_other_answer(self):
        entered, release = threading.Event(), threading.Event()

        def waiting(text, worker):
            entered.set()
            self.assertTrue(release.wait(5))
            return "【最終回答】非公開の応答"

        self.send.side_effect = waiting
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.request, "同じ無記名の質問")
            try:
                self.assertTrue(entered.wait(5))
                status, error = self.request("同じ無記名の質問")
                self.assertEqual(status, 422)
                self.assertEqual(error["error"]["code"], "duplicate_in_progress")
                self.assertNotIn("非公開", str(error))
            finally:
                release.set()
            self.assertEqual(first.result(5)[0], 200)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(self.chats(), self.before + 1)

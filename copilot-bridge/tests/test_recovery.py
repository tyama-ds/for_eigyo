"""送信済みの可能性がある要求を、別の会話や再試行から保護する。"""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from bridge.config import Config
from bridge.fake import FakeWorker
from bridge.pool import BridgeError, WorkerRestarted
from bridge.protocol import normalize_message, render_delta
from server import Bridge


def user(text):
    return {"role": "user", "content": text}


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        settings = patch.multiple(FakeWorker, addresses=True, known_chats=set(),
                                  responder=staticmethod(lambda text, w: f"【最終回答】返信-{w.id}"))
        settings.start()
        self.addCleanup(settings.stop)
        self.bridge = Bridge(Config(backend="fake", windows=2, max_windows=2,
                                    acquire_timeout_sec=1, log_dir=""))
        self.addCleanup(self.bridge.close)
        self.bridge.start()
        self.workers = self.bridge.pool.workers

    def ask(self, text, key="task/A", stream=False):
        body = {"messages": [user(text)], "stream": stream}
        return self.bridge.complete(body, conversation_key=key)["choices"][0]["message"]

    def challenge(self):
        def challenge_after_send(text, worker):
            err = BridgeError("本人確認", code="security_check_required")
            err.submitted = True
            raise err

        with patch.object(FakeWorker, "responder", staticmethod(challenge_after_send)):
            with self.assertRaises(BridgeError) as caught:
                self.ask("質問A")
        self.assertEqual(caught.exception.code, "security_check_required")
        worker, = [w for w in self.workers if w.sent_texts]
        return worker

    def test_other_chat_and_stream_retry_preserve_pending_tab_and_history(self):
        a = self.challenge()
        address = a.chat_address()
        b, = [w for w in self.workers if w is not a]
        self.assertEqual(self.ask("質問B", "task/B")["content"], f"返信-{b.id}")
        self.assertEqual(a.chat_address(), address)

        with patch.object(a, "recover_reply", return_value="【最終回答】遅れて届いた回答") as recover:
            reply = self.ask("質問A", stream=True)
            self.assertEqual(reply["content"], "遅れて届いた回答")
            self.assertEqual(self.ask("質問A", stream=True), reply)
            recover.assert_called_once_with()

        self.assertEqual(self.ask("続き")["content"], f"返信-{a.id}")
        self.assertEqual(a.sent_texts[-1], render_delta([normalize_message(user("続き"))]))
        self.assertEqual(a.chat_address(), address)
        self.assertEqual((a.chats, len(a.sent_texts), getattr(a, "reopened", 0)), (1, 2, 0))
        self.assertEqual((b.chats, len(b.sent_texts)), (1, 1))
        session, = self.bridge.store.with_prefix("task/A")
        self.assertEqual(session.turns, 2)
        self.assertEqual([m["text"] for m in session.sent],
                         ["質問A", "遅れて届いた回答", "続き", f"返信-{a.id}"])

    def test_same_body_after_cache_expiry_can_collect_one_late_reply(self):
        # 重複防止の期限が切れても、回答待ちの投稿自体は再送してはいけない。
        with patch("bridge.dedupe.time") as clock:
            clock.monotonic.return_value = 1000
            a = self.challenge()
            with patch.object(a, "recover_reply", side_effect=[None, "【最終回答】回答A"]) as recover:
                clock.monotonic.return_value += 121
                with self.assertRaises(BridgeError) as caught:
                    self.ask("質問A")
                self.assertEqual(caught.exception.code, "submission_uncertain")
                clock.monotonic.return_value += 121
                self.assertEqual(self.ask("質問A")["content"], "回答A")
                self.assertEqual(self.ask("質問A")["content"], "回答A")
                self.assertEqual(recover.call_count, 2)
        self.assertEqual(sum(len(w.sent_texts) for w in self.workers), 1)
        self.assertEqual((a.chats, getattr(a, "reopened", 0)), (1, 0))

    def test_different_question_blocked_while_previous_reply_is_missing(self):
        a = self.challenge()
        with patch.object(a, "recover_reply", return_value=None):
            with self.assertRaises(BridgeError) as caught:
                self.ask("別の質問")
        self.assertEqual(caught.exception.code, "submission_uncertain")
        self.assertEqual(sum(len(w.sent_texts) for w in self.workers), 1)
        self.assertEqual(sum(w.chats for w in self.workers), 1)
        with patch.object(a, "recover_reply", return_value="【最終回答】回答A"):
            self.ask("質問A")
        self.assertEqual(self.ask("別の質問")["content"], f"返信-{a.id}")
        self.assertEqual((a.chats, len(a.sent_texts)), (1, 2))

    def test_explicit_close_frees_reserved_worker_without_deleting_pending_chat(self):
        a = self.challenge()
        address = a.chat_address()
        self.assertTrue(a.reserved)
        self.assertTrue(self.bridge.status()["sessions"][0]["pending"])
        with patch.object(a, "discard_pending_reply") as discard:
            closed = self.bridge.close_conversations("task/A")
            discard.assert_called_once_with()
        self.assertEqual((closed["deleted"], closed["kept"]), (0, 0))
        self.assertIn(address, FakeWorker.known_chats)
        self.assertFalse(a.reserved)
        self.assertIsNone(a.session_id)
        self.assertEqual(self.bridge.store.all(), [])
        self.ask("新規", "task/C")
        self.assertEqual(a.chats, 2)

    def test_pending_tab_not_evicted_even_if_unrelated_turns_fill_the_pool(self):
        a = self.challenge()
        self.ask("B", "task/B")
        self.ask("C", "task/C")
        self.assertEqual((a.chats, len(a.sent_texts)), (1, 1))
        with patch.object(a, "recover_reply", return_value="【最終回答】回答A"):
            self.assertEqual(self.ask("質問A")["content"], "回答A")
        self.assertFalse(a.reserved)
        self.assertEqual(a.chats, 1)

    def assert_restart_stops_after_first_post(self, messages, *, warmup=False):
        # 1 通目には回答済み。2 通目の送信前に担当が再起動した。
        responses = ["了解", WorkerRestarted("接続切れ"), AssertionError("再起動後に再送しました")]
        with patch.object(FakeWorker, "send", autospec=True, side_effect=responses) as send:
            with self.assertRaises(BridgeError) as caught:
                self.bridge.complete({"messages": messages}, conversation_key="task/A", warmup=warmup)
            self.assertEqual(caught.exception.code, "submission_uncertain")
            self.assertEqual(send.call_count, 2)
        self.assertEqual(sum(w.chats for w in self.workers), 1)

    def test_restart_after_first_chunk_never_replays_chunks(self):
        self.bridge.cfg.max_message_chars = 1500
        self.assert_restart_stops_after_first_post([user("長い質問" * 1000)])

    def test_restart_after_warmup_never_resends_rules(self):
        self.assert_restart_stops_after_first_post(
            [{"role": "system", "content": "日本語で答えてください"}, user("質問A")], warmup=True)

    def test_close_during_first_turn_keeps_busy_session(self):
        entered, release = Event(), Event()

        def wait_for_close(text, worker):
            entered.set()
            self.assertTrue(release.wait(5))
            return "【最終回答】回答A"

        with patch.object(FakeWorker, "responder", staticmethod(wait_for_close)), ThreadPoolExecutor(1) as pool:
            first = pool.submit(self.ask, "質問A")
            try:
                self.assertTrue(entered.wait(5))
                session, = self.bridge.store.with_prefix("task/")
                result = self.bridge.close_conversations("task/")
                self.assertEqual((result["sessions"], result["kept"], result["deleted"]), (1, 1, 0))
                self.assertEqual(self.bridge.store.with_prefix("task/"), [session])
            finally:
                release.set()
            self.assertEqual(first.result(timeout=5)["content"], "回答A")
        self.ask("続き")
        self.assertEqual(session.turns, 2)
        self.assertEqual(sum(w.chats for w in self.workers), 1)

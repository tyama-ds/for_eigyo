"""会話 ID があるときの履歴の保持・再試行・復元を、外部接続なしで確認する。"""

import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from bridge.config import Config
from bridge.fake import FakeWorker
from bridge.pool import BridgeError
from bridge.protocol import normalize_message, render_delta
from server import Bridge


def user(text):
    return {"role": "user", "content": text}


from bridge.protocol import NO_COPILOT_FILES  # noqa: E402

class ConversationContinuityTests(unittest.TestCase):
    def setUp(self):
        # 担当と送信回数を回答に含め、同じ入力を二重送信しても区別できるようにする。
        def respond(text, worker):
            return f"【最終回答】返信-{worker.id}-{worker.turns}"

        settings = patch.multiple(FakeWorker, addresses=True, known_chats=set(),
                                  responder=staticmethod(respond))
        settings.start()
        self.addCleanup(settings.stop)

    def start_bridge(self, windows=2):
        self.bridge = Bridge(Config(backend="fake", windows=windows, max_windows=windows, log_dir=""))
        self.addCleanup(self.bridge.close)
        self.bridge.start()
        self.workers = self.bridge.pool.workers

    def ask(self, key, messages):
        # X-Conversation-Id は HTTP ハンドラーから conversation_key に渡る。
        result = self.bridge.complete({"messages": messages}, conversation_key=key)
        return result["choices"][0]["message"]

    def assert_only_delta(self, sent, message):
        self.assertEqual(sent, render_delta([normalize_message(message)]))

    def test_two_chats_keep_history_across_short_and_full_requests(self):
        self.start_bridge()
        histories = {"thread/A": [], "thread/B": []}
        for turn in range(1, 6):
            for key, history in histories.items():
                latest = user(f"{key} の質問 {turn}")
                # 最新の発言のみ → 直前の一往復と新しい発言 → 全履歴と新しい発言。
                prior = history if turn == 5 else history[-2:] if turn == 4 else []
                answer = self.ask(key, prior + [latest])
                history.extend([latest, answer])
                session, = self.bridge.store.with_prefix(key)
                worker = next(w for w in self.workers if w.id == session.worker_id)
                self.assertEqual(worker.chats, 1)
                self.assertEqual(getattr(worker, "reopened", 0), 0)
                self.assertEqual(len(worker.sent_texts), turn)
                self.assertEqual(session.sent, [normalize_message(m) for m in history])
                if turn > 1:
                    self.assert_only_delta(worker.sent_texts[-1], latest)
        self.assertEqual(len({s.worker_id for s in self.bridge.store.all()}), 2)

    def test_own_format_rejected_answer_does_not_hide_later_results(self):
        self.start_bridge(windows=1)
        history = [{"role": "system", "content": "Use JSON"}, user("question-91")]

        def send():
            self.bridge.complete({"messages": list(history)}, conversation_key="thread/A", own_format=True)

        send()
        for attempt in (1, 2):
            history.append(user(f"correct-{attempt}"))
            send()
        history.extend([{"role": "assistant", "content": "accepted-calls"},
                        user("result-1"), user("result-2")])
        send()
        worker, = self.workers
        self.assertEqual(worker.chats, 1)
        self.assertEqual(len(worker.sent_texts), 4)
        self.assertEqual(sum(text.count("question-91") for text in worker.sent_texts), 1)
        for idx in (1, 2):
            self.assertIn(f"correct-{idx}", worker.sent_texts[idx])
            self.assertNotIn("correct-", worker.sent_texts[-1])
        for value in ("accepted-calls", "result-1", "result-2"):
            self.assertEqual(worker.sent_texts[-1].count(value), 1)

    def test_duplicate_latest_request_returns_the_previous_answer(self):
        self.start_bridge()
        for text in ("開始", "次へ"):
            req = [user(text)]
            first = self.ask("thread/A", req)
            self.ask("thread/B", req)
            self.assertEqual(self.ask("thread/A", [user(text)]), first)
        self.assertEqual([w.turns for w in self.workers], [2, 2])
        self.assertEqual([w.chats for w in self.workers], [1, 1])

    def test_simultaneous_duplicate_opens_and_sends_once(self):
        self.start_bridge()
        ready = Barrier(2)

        def request():
            ready.wait(timeout=5)
            return self.ask("thread/A", [user("開始")])

        with patch.object(FakeWorker, "delay_sec", 0.05), ThreadPoolExecutor(2) as pool:
            one, two = pool.submit(request), pool.submit(request)
            self.assertEqual(one.result(timeout=5), two.result(timeout=5))
        self.assertEqual(sum(w.chats for w in self.workers), 1)
        self.assertEqual(sum(w.turns for w in self.workers), 1)

    def test_same_words_after_an_answer_are_a_new_turn(self):
        self.start_bridge(1)
        first = self.ask("thread/A", [user("続けて")])
        second = self.ask("thread/A", [user("続けて"), first, user("続けて")])
        self.assertNotEqual(second, first)
        worker, = self.workers
        self.assertEqual((worker.chats, worker.turns), (1, 2))

    def test_parallel_short_turns_with_retries_keep_distinct_workers_and_answers(self):
        self.start_bridge()
        keys = ("thread/A", "thread/B")
        seen = {}
        with ThreadPoolExecutor(6) as pool:
            for turn in range(12):
                # 両方に同じ文面を送り、配信方法を変えた再試行も混ぜる。
                text = f"続き-{turn}"
                msgs = [user(text)]
                if not turn:
                    msgs.insert(0, {"role": "system", "content": "動作確認"})
                jobs = {key: [pool.submit(self.bridge.complete, {"messages": msgs, "stream": stream},
                                          key, own_format=True) for stream in (False, True, False)]
                        for key in keys}
                for key in keys:
                    first, retry, duplicate = [job.result(timeout=5) for job in jobs[key]]
                    self.assertEqual(first, retry)
                    self.assertEqual(first, duplicate)
                    session, = self.bridge.store.with_prefix(key)
                    self.assertEqual(session.worker_id, seen.setdefault(key, session.worker_id))
                    self.assertIn(f"返信-{session.worker_id}-{turn + 1}", first["choices"][0]["message"]["content"])
                self.assertEqual(len(set(seen.values())), 2)
        for worker in self.workers:
            self.assertEqual(worker.chats, 1)
            self.assertEqual(worker.sent_texts, [NO_COPILOT_FILES + "\n\n動作確認\n\n続き-0"] + [f"続き-{i}" for i in range(1, 12)])

    def test_new_id_and_anonymous_calls_do_not_reuse_answer(self):
        self.start_bridge()
        answers = [self.ask(key, [user("同じ文")])["content"] for key in ("thread/A", "thread/B", None, None)]
        self.assertEqual(len(set(answers)), 4)
        self.assertEqual(sum(w.chats for w in self.workers), 4)

    def test_eviction_restores_each_saved_address_and_sends_only_the_new_turn(self):
        self.start_bridge(1)
        worker, = self.workers
        addresses = {}
        for key in ("thread/A", "thread/B"):
            self.ask(key, [user(f"{key} 開始")])
            addresses[key] = worker.chat_address()
        self.assertNotEqual(addresses["thread/A"], addresses["thread/B"])
        for key, expected in addresses.items():
            latest = user(f"{key} 続き")
            self.ask(key, [latest])
            self.assertEqual(worker.chat_address(), expected)
            self.assert_only_delta(worker.sent_texts[-1], latest)
        self.assertEqual((worker.chats, worker.turns, worker.reopened), (2, 4, 2))

    def test_unavailable_chat_never_replays_history_or_sends_into_other_chat(self):
        self.start_bridge(1)
        worker, = self.workers
        first = self.ask("thread/A", [user("A の開始")])
        address = worker.chat_address()
        self.ask("thread/B", [user("B の開始")])
        FakeWorker.known_chats.remove(address)
        sent = list(worker.sent_texts)
        # 直前のエラーの再利用を避け、次の別の発言でも A の続きと誤認しないか調べる。
        for text in ("A の続き", "A の別の質問"):
            with self.assertRaises(BridgeError):
                self.ask("thread/A", [user("A の開始"), first, user(text)])
            self.assertEqual(worker.sent_texts, sent)
            self.assertEqual(worker.chats, 2)
            self.assertFalse(worker.busy)
        session, = self.bridge.store.with_prefix("thread/A")
        self.assertEqual((session.chat_address, session.turns), (address, 1))

    def test_lost_window_without_a_saved_address_does_not_replay(self):
        self.start_bridge(1)
        worker, = self.workers
        with patch.object(FakeWorker, "addresses", False):
            self.ask("thread/A", [user("A の開始")])
            self.ask("thread/B", [user("B の開始")])
            with self.assertRaises(BridgeError):
                self.ask("thread/A", [user("A の続き")])
        self.assertEqual((worker.chats, worker.turns), (2, 2))

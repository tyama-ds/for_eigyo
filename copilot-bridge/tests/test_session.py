import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.config import Config  # noqa: E402
from bridge.fake import FakeWorker  # noqa: E402
from bridge.pool import BridgeError, WorkerPool  # noqa: E402
from bridge.session import SessionStore  # noqa: E402

SYS = {"role": "system", "content": "sys"}
U1 = {"role": "user", "content": "hello"}
A1 = {"role": "assistant", "content": "hi"}
U2 = {"role": "user", "content": "more"}


class StoreTests(unittest.TestCase):
    def test_new_then_continue(self):
        store = SessionStore()
        s, norm, delta = store.resolve([SYS, U1])
        self.assertEqual(delta, [])
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        s2, norm2, delta2 = store.resolve([SYS, U1, A1, U2])
        self.assertIs(s2, s)
        self.assertEqual([m["text"] for m in delta2], ["more"])

    def test_fork_makes_new_session(self):
        store = SessionStore()
        s, norm, _ = store.resolve([SYS, U1])
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        s2, _, delta = store.resolve([SYS, U1, {"role": "assistant", "content": "other"}, U2])
        self.assertIsNot(s2, s)
        self.assertEqual(delta, [])
        self.assertEqual(len(store.all()), 2)

    def test_identical_resend_is_fresh(self):
        store = SessionStore()
        s, norm, _ = store.resolve([SYS, U1])
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        s2, _, delta = store.resolve([SYS, U1])
        self.assertIsNot(s2, s)
        self.assertEqual(delta, [])

    def test_caller_that_keeps_its_own_record_of_the_answer_continues(self):
        """呼び出し元が直前の回答を自分の記録の形で送り返す（agent-workbench の Copilot Agent）。"""
        record = {"role": "assistant", "content": '{"record":"of the answer","call_id":"c1"}'}
        store = SessionStore()
        s, norm, delta = store.resolve([SYS, U1], key="run/pm", own_records=True)
        self.assertEqual(delta, [])
        s.sent = norm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
        # ID が同じで、直前の回答より前が一致 → 続き。差分は、呼び出し元の記録と、その後に増えた分
        s2, norm2, delta2 = store.resolve([SYS, U1, record, U2], key="run/pm", own_records=True)
        self.assertIs(s2, s)
        self.assertEqual([(m["role"], m["text"]) for m in delta2], [("assistant", record["content"]), ("user", "more")])
        # 頼まれていなければ、これまでどおり作り直す（回答の原文と一致しない）
        s.sent = norm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
        self.assertEqual(store.resolve([SYS, U1, record, U2], key="run/pm")[2], [])
        # 直前の回答より前が違う（要約で書き換わった等）・回答の位置が回答でない → 作り直す
        for changed in ([SYS, {"role": "user", "content": "rewritten"}, record, U2], [SYS, U1, U2, U2]):
            s.sent = norm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
            self.assertEqual(store.resolve(changed, key="run/pm", own_records=True)[2], [])
        # 同じ要求の送り直し（回答が受け取られなかった）→ 作り直す
        s.sent = norm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
        self.assertEqual(store.resolve([SYS, U1], key="run/pm", own_records=True)[2], [])
        # 会話 ID が無ければ、この見方はしない
        plain = SessionStore()
        p, pnorm, _ = plain.resolve([SYS, U1], own_records=True)
        p.sent = pnorm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
        self.assertEqual(plain.resolve([SYS, U1, record, U2], own_records=True)[2], [])

    def test_changed_instructions_continue_the_same_conversation(self):
        """実機での様子: 呼び出し元の指示は作業の途中で変わる（計画の前後、使える操作の一覧）。指示が変わるたびに
        新しい Copilot 会話を作り、履歴を切り詰めて送り直していた。"""
        new_sys = {"role": "system", "content": "sys, after the plan"}
        store = SessionStore()
        s, norm, _ = store.resolve([SYS, U1], key="run/pm")
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        # 会話 ID が同じで、指示より後が続き → 同じ会話。差分は「今の指示」と増えた分
        s2, _, delta = store.resolve([new_sys, U1, A1, U2], key="run/pm")
        self.assertIs(s2, s)
        self.assertEqual([(m["role"], m["text"]) for m in delta], [("system", "sys, after the plan"), ("user", "more")])
        # 呼び出し元が回答を自分の記録で送り返す場合も同じ（差分は 今の指示・その記録・増えた分）
        record = {"role": "assistant", "content": '{"record":"of the answer"}'}
        s.sent = norm + [{"role": "assistant", "text": "the answer as Copilot wrote it"}]
        delta = store.resolve([new_sys, U1, record, U2], key="run/pm", own_records=True)[2]
        self.assertEqual([m["role"] for m in delta], ["system", "assistant", "user"])
        # 指示が同じなら、指示は送り直さない
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        self.assertEqual([m["role"] for m in store.resolve([SYS, U1, A1, U2], key="run/pm")[2]], ["user"])
        # 会話のほうが違えば（要約で書き換わった等）、指示が変わっていても作り直す
        s.sent = norm + [{"role": "assistant", "text": "hi"}]
        self.assertEqual(store.resolve([new_sys, {"role": "user", "content": "rewritten"}, A1, U2], key="run/pm")[2], [])
        # 会話 ID が無いときは、これまでどおり別の会話（指示が違えば指紋が違う）
        plain = SessionStore()
        p, pnorm, _ = plain.resolve([SYS, U1])
        p.sent = pnorm + [{"role": "assistant", "text": "hi"}]
        other, _, delta = plain.resolve([new_sys, U1, A1, U2])
        self.assertIsNot(other, p)
        self.assertEqual(delta, [])

    def test_prune(self):
        store = SessionStore(max_sessions=2)
        for i in range(4):
            store.resolve([{"role": "user", "content": str(i)}])
        self.assertEqual(len(store.all()), 2)


class PoolTests(unittest.TestCase):
    def _pool(self, n):
        cfg = Config(backend="fake", windows=n)
        return WorkerPool([FakeWorker(i, cfg) for i in range(n)])

    def test_sticky(self):
        pool = self._pool(2)
        w = pool.acquire("s1", 1)
        pool.release(w)
        w2 = pool.acquire("s2", 1)
        pool.release(w2)
        self.assertIsNot(w, w2)
        self.assertIs(pool.acquire("s1", 1), w)
        self.assertTrue(w.resumed)

    def test_evict_lru(self):
        pool = self._pool(1)
        w = pool.acquire("s1", 1)
        pool.release(w)
        w2 = pool.acquire("s2", 1)
        self.assertIs(w2, w)
        self.assertEqual(w.session_id, "s2")
        self.assertFalse(w.resumed)
        pool.release(w2)
        self.assertFalse(pool.acquire("s1", 1).resumed)  # 取り上げられた会話は続きを送れない

    def test_timeout_when_busy(self):
        pool = self._pool(1)
        pool.acquire("s1", 1)
        with self.assertRaises(BridgeError):
            pool.acquire("s2", 0.2)


if __name__ == "__main__":
    unittest.main()

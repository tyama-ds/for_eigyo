import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from bridge.dedupe import RequestGuard
from bridge.pool import BridgeError


class DedupeTests(unittest.TestCase):
    def setUp(self):
        self.guard = RequestGuard()
        self.body = {"model": "copilot", "messages": [{"role": "user", "content": "動作確認"}]}

    def request(self, operation, key=None, rid=None, body=None, warm=False, own=False):
        return self.guard.run(body or self.body, key, rid, warm, own, operation)

    def error(self, code, operation, **kwargs):
        with self.assertRaises(BridgeError) as caught:
            self.request(operation, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return str(caught.exception)

    def test_keyed_inflight_and_recent_retries_use_one_result(self):
        for key, rid in (("conversation", None), (None, "id"), ("conversation", "id")):
            with self.subTest(key=key, rid=rid), ThreadPoolExecutor(max_workers=3) as pool:
                entered, release = threading.Event(), threading.Event()

                def send():
                    entered.set()
                    self.assertTrue(release.wait(5))
                    return {"choices": [{"content": "回答"}]}

                op = Mock(side_effect=send)
                first = pool.submit(self.request, op, key, rid)
                try:
                    self.assertTrue(entered.wait(5))
                    retry = pool.submit(self.request, op, key, rid)
                    other = pool.submit(self.request, lambda: {"ok": True}, "other", rid)
                    self.assertEqual(other.result(3), {"ok": True})
                    self.assertFalse(retry.done())
                finally:
                    release.set()
                a = first.result(5)
                a["choices"][0].clear()
                b = retry.result(5)
                self.assertEqual(b["choices"][0]["content"], "回答")
                b.clear()
                self.assertEqual(self.request(op, key, rid)["choices"][0]["content"], "回答")
                op.assert_called_once_with()

    def test_anonymous_inflight_rejected_and_success_never_reused(self):
        entered, release = threading.Event(), threading.Event()

        def send():
            entered.set()
            self.assertTrue(release.wait(5))
            return {"content": "first"}

        op = Mock(return_value={"content": "second"})
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(self.request, send)
            try:
                self.assertTrue(entered.wait(5))
                self.error("duplicate_in_progress", op, key=" ", rid=" ")
                op.assert_not_called()
            finally:
                release.set()
            self.assertEqual(first.result(5)["content"], "first")
        self.assertEqual(self.request(op)["content"], "second")
        op.assert_called_once_with()

    def test_anonymous_repeated_failure_suppresses_only_protected_codes(self):
        for code in ("reply_unconfirmed", "submission_uncertain", "security_check_required",
                     "usage_limit", "unsafe_editor", "edge_start_failed", "ambiguous_control"):
            with self.subTest(code=code):
                body = dict(self.body, model=code)
                op = Mock(side_effect=BridgeError("private information", code=code))
                self.assertIn("private", self.error(code, op, body=body))
                self.assertNotIn("private", self.error(code, op, body=body))
                op.assert_called_once_with()
        self.error("sign_in_required", Mock(side_effect=BridgeError("retry", code="sign_in_required")))
        self.assertEqual(self.request(lambda: {"done": True}), {"done": True})

    def test_cached_error_does_not_cross_conversations(self):
        op = Mock(side_effect=BridgeError("確認してください", code="submission_uncertain"))
        for _ in range(2):
            self.assertEqual(self.error("submission_uncertain", op, key="A", rid="same"), "確認してください")
        op.assert_called_once_with()
        self.assertEqual(self.request(lambda: {"ok": True}, "B", "same"), {"ok": True})

    def test_scope_includes_full_body_request_id_and_flags(self):
        op = Mock(side_effect=lambda: {"id": op.call_count})
        self.assertEqual(self.request(op, "A")["id"], 1)
        reverse = dict(reversed(list(self.body.items())))
        self.assertEqual(self.request(op, "A", body=reverse)["id"], 1)
        self.assertEqual(self.request(op, "A", body=dict(self.body, stream=True))["id"], 1)
        variants = [dict(body=dict(self.body, model="other")),
                    dict(body=dict(self.body, tools=[{"name": "x"}])), dict(body=dict(self.body, temperature=0.2)),
                    dict(warm=True), dict(own=True)]
        for i, variant in enumerate(variants, 2):
            self.assertEqual(self.request(op, "A", **variant)["id"], i)
        self.request(op, "A", "request-1")
        for variant in variants:
            self.error("idempotency_conflict", op, key="A", rid="request-1", **variant)
        self.request(op, "A", "request-2")
        self.assertEqual(op.call_count, len(variants) + 3)

    def test_ttl_from_completion_and_forget_closed_conversation(self):
        op = Mock(return_value={"ok": 1})
        with patch("bridge.dedupe.time.monotonic", return_value=1000) as clock:
            def slow():
                clock.return_value = 2000
                return op()
            self.request(slow, "A", "id")
            clock.return_value = 2119
            self.request(op, "A", "id")
            op.assert_called_once_with()
            clock.return_value = 2120
            self.request(op, "A", "id", body=dict(self.body, stream=True))
            self.guard.forget("A")
            self.request(op, "A", "id")
            self.assertEqual(op.call_count, 3)

    def test_bounded_capacity_keeps_inflight_and_conflicts(self):
        self.guard = RequestGuard(max_entries=1)
        op = Mock(return_value={"result": 1})

        def active():
            self.error("idempotency_conflict", op, key="A", rid="id", own=True)
            self.error("dedupe_busy", op, key="B")
            op.assert_not_called()
            return op()

        self.request(active, "A", "id")
        self.request(op, "B")
        self.request(op, "A", "id")
        self.assertEqual(op.call_count, 3)

    def test_unexpected_exception_does_not_leave_request_pending(self):
        with self.assertRaises(RuntimeError):
            self.request(Mock(side_effect=RuntimeError("broken")), "A")
        self.assertEqual(self.request(lambda: {"ok": 1}, "A"), {"ok": 1})

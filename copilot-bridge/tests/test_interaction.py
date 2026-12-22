import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from bridge.interaction import InteractionQueue, interactions, serialized


class InteractionTests(unittest.TestCase):
    def wait_for_queue(self, queue, count):
        # 先に開始したスレッドが先に待機するとは限らない。実際に並ぶまで待つ。
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with queue._condition:
                if len(queue._waiters) == count:
                    return
            time.sleep(0.001)
        self.fail(f"{count} 件の待機を確認できませんでした")

    def test_fifo_and_nested_entry_keep_waiters_in_order(self):
        queue = InteractionQueue()
        order = []

        def run(i):
            with queue:
                order.append(i)

        with ThreadPoolExecutor(max_workers=6) as pool:
            with queue:
                futures = []
                for i in range(6):
                    futures.append(pool.submit(run, i))
                    self.wait_for_queue(queue, i + 1)
                with queue as nested:
                    self.assertIs(nested, queue)
                self.assertEqual(order, [])
                self.wait_for_queue(queue, 6)
            for future in futures:
                future.result(timeout=5)
        self.assertEqual(order, list(range(6)))

    def test_error_releases_shared_queue_for_other_thread(self):
        @serialized
        def fail():
            raise ValueError("送信失敗")

        @serialized
        def next_turn(*, text):
            return text

        with ThreadPoolExecutor(max_workers=1) as pool:
            with self.assertRaisesRegex(ValueError, "送信失敗"):
                with interactions:
                    waiting = pool.submit(next_turn, text="次の会話")
                    self.wait_for_queue(interactions, 1)
                    fail()
            self.assertEqual(waiting.result(timeout=5), "次の会話")
        self.assertEqual(next_turn.__name__, "next_turn")

    def test_interrupted_waiter_does_not_block_the_queue(self):
        queue = InteractionQueue()
        with patch.object(queue._condition, "wait_for", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                with queue:
                    self.fail("中断した担当が操作を開始しました")
        self.wait_for_queue(queue, 0)
        with queue:
            pass

    def test_concurrent_cycles_never_interleave(self):
        events = []
        start = threading.Barrier(4, timeout=5)

        class Sender:
            @serialized
            def send(self, token):
                for phase in ("input", "send", "read"):
                    events.append((token, phase))
                    time.sleep(0)  # 操作の途中で他スレッドが走る機会を作る。
                return token

        def run(worker):
            sender = Sender()
            for turn in range(10):
                start.wait()
                self.assertEqual(sender.send((worker, turn)), (worker, turn))

        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(run, range(4)))
        tokens = [token for token, _ in events[::3]]
        self.assertCountEqual(tokens, [(i, j) for i in range(4) for j in range(10)])
        self.assertEqual(events, [(t, p) for t in tokens for p in ("input", "send", "read")])


if __name__ == "__main__":
    unittest.main()

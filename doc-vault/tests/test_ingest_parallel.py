"""複数の文書を入れたとき、長い文書が取り込みのボトルネックにならないこと。

以前は LLM を使う後段（埋め込み・要約・グラフ抽出）を1本のワーカーが1文書ずつ進めていたため、先に始めた
長い文書のグラフ抽出が全チャンク終わるまで、後から入れた文書の埋め込み・要約・グラフ抽出は始まらなかった。

今は:
  - 埋め込みは専用のワーカーで進める（グラフ抽出の後ろで待たない）
  - 要約・グラフ抽出は複数の文書を同時に進め、LLM に同時に送る数（プロファイルの「取り込みで同時に送る数」）は
    FairSlots で限る。空きを待つ呼び出しは来た順（要約はグラフ抽出より先）に渡すので、1 でも文書が交互に進む

ここでは、グラフ抽出に時間のかかる模擬 LLM で、短い文書が長い文書の途中で終わること、LLM へ同時に送る数が
設定を超えないことを確かめる。
"""
from __future__ import annotations

import io
import os
import re
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, readings  # noqa: E402
from docvault.indexer import INDEXER, FairSlots, Indexer, Stopped, register_upload  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402


class SlowLLM(mock_llm.MockLLMHandler):
    """グラフ抽出に DELAY 秒かける模擬 LLM。同時に処理している呼び出しの数の最大（peak）を数える。"""
    delay = 0.1
    gate = threading.Event()              # セットするまでグラフ抽出の応答を返さない
    lock = threading.Lock()
    active = 0
    peak = 0
    tasks: list[str] = []

    def do_POST(self):  # noqa: N802
        if not self.path.endswith("/chat/completions"):
            super().do_POST()
            return
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        m = re.search(r"\[TASK:([a-z_]+)\]", raw.decode("utf-8", "replace"))
        task = m.group(1) if m else ""
        with SlowLLM.lock:
            SlowLLM.tasks.append(task)
            SlowLLM.active += 1
            SlowLLM.peak = max(SlowLLM.peak, SlowLLM.active)
        try:
            if task == "graph_extract":
                SlowLLM.gate.wait(30)
                time.sleep(SlowLLM.delay)
        finally:
            with SlowLLM.lock:            # 応答を書く前に数を戻す（次の呼び出しと重なって数えない）
                SlowLLM.active -= 1
        self.rfile = io.BytesIO(raw)
        super().do_POST()

    @classmethod
    def reset(cls):
        cls.gate.set()
        cls.active = cls.peak = 0
        cls.tasks = []


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):   # 取り込み側が JSON の閉じた所で受信を打ち切る
        pass


def doc_text(topic: str, sections: int) -> str:
    return "\n\n".join(f"## {topic} {i}\n{topic}の第{i}節。青嶺製作所の仙台工場。" + "記録と対策を記す。" * 80
                       for i in range(sections))


class TestFairSlots(unittest.TestCase):
    def take(self, slots, name, order, priority=0, hold=0.0, check=None):
        def run():
            try:
                slots.acquire(check, priority=priority)
            except Stopped:
                order.append(f"{name}:stopped")
                return
            order.append(name)
            time.sleep(hold)
            slots.release()
        t = threading.Thread(target=run, daemon=True)
        t.start()
        return t

    def wait_waiters(self, slots, n):
        deadline = time.time() + 5
        while time.time() < deadline and len(slots.waiters) < n:
            time.sleep(0.005)
        self.assertEqual(len(slots.waiters), n)

    def test_released_slot_goes_to_the_first_waiter(self):
        slots = FairSlots(1)
        slots.acquire()
        order: list[str] = []
        b = self.take(slots, "B", order)
        self.wait_waiters(slots, 1)
        c = self.take(slots, "C", order)
        self.wait_waiters(slots, 2)
        slots.release()
        slots.acquire()                       # 返した側がすぐ取り直しても、待っている B・C の後ろに並ぶ
        order.append("A")
        slots.release()
        b.join(5)
        c.join(5)
        self.assertEqual(order, ["B", "C", "A"])
        self.assertEqual(slots.status(), {"limit": 1, "busy": 0, "waiting": 0})

    def test_summary_goes_before_waiting_graph_chunks(self):
        slots = FairSlots(1)
        slots.acquire()
        order: list[str] = []
        threads = [self.take(slots, "graph1", order, priority=1)]
        self.wait_waiters(slots, 1)
        threads.append(self.take(slots, "graph2", order, priority=1))
        self.wait_waiters(slots, 2)
        threads.append(self.take(slots, "summary", order, priority=0))
        self.wait_waiters(slots, 3)
        slots.release()
        for t in threads:
            t.join(5)
        self.assertEqual(order, ["summary", "graph1", "graph2"])

    def test_stopping_while_waiting_does_not_leak_a_slot(self):
        slots = FairSlots(1)
        slots.acquire()
        stop = threading.Event()

        def check():
            if stop.is_set():
                raise Stopped()
        order: list[str] = []
        t = self.take(slots, "B", order, check=check)
        self.wait_waiters(slots, 1)
        stop.set()                            # 文書が削除された・抽出し直しになった
        t.join(5)
        self.assertEqual(order, ["B:stopped"])
        self.assertEqual(slots.status()["waiting"], 0)
        slots.release()
        self.assertEqual(slots.status()["busy"], 0)

    def test_resize_lets_waiters_in(self):
        slots = FairSlots(1)
        slots.acquire()
        order: list[str] = []
        t = self.take(slots, "B", order, hold=0.05)
        self.wait_waiters(slots, 1)
        slots.resize(2)                       # 設定で同時に送る数を増やした
        t.join(5)
        self.assertEqual(order, ["B"])
        slots.release()
        self.assertEqual(slots.status()["busy"], 0)


class TestPick(unittest.TestCase):
    """次に進める仕事の選び方（スレッドは動かさない）。"""

    def make(self, jobs):
        ix = Indexer()
        for doc_id, stage, size in jobs:
            ix.todo.setdefault(doc_id, set()).add(stage)
            ix._push_slow(doc_id, [stage], {}, size)
        return ix

    def test_order_is_stage_then_shorter_document(self):
        ix = self.make([("long", "graph", 90000), ("short", "graph", 2000), ("mid", "summary", 40000),
                        ("x", "embed", 5000)])
        picked = [ix._pick("llm") for _ in range(3)]
        self.assertEqual([(j.doc_id, j.stage) for j in picked],
                         [("mid", "summary"), ("short", "graph"), ("long", "graph")])
        self.assertEqual(ix._pick("embed").doc_id, "x")          # 埋め込みは専用のワーカー
        self.assertIsNone(ix._pick("llm"))

    def test_document_in_progress_is_skipped(self):
        ix = self.make([("a", "summary", 1000), ("a", "graph", 1000), ("b", "graph", 5000)])
        ix.busy_docs.add("a")                 # a は埋め込みの処理中
        self.assertEqual(ix._pick("llm").doc_id, "b")
        self.assertIsNone(ix._pick("llm"))

    def test_embedding_comes_first_for_each_document(self):
        ix = self.make([("long", "embed", 90000), ("long", "summary", 90000), ("long", "graph", 90000),
                        ("other", "graph", 5000)])
        # long の埋め込みが済むまで、LLM ワーカーは long の要約・グラフ抽出を始めない
        self.assertEqual(ix._pick("llm").doc_id, "other")
        self.assertIsNone(ix._pick("llm"))
        self.assertEqual(ix._pick("embed").stage, "embed")
        self.assertEqual(ix._pick("llm").stage, "summary")

    def test_pool_limit_and_stale_jobs(self):
        ix = self.make([("a", "graph", 1000), ("b", "graph", 1000)])
        ix.llm_active = ix.pool_size
        self.assertIsNone(ix._pick("llm"))
        ix.llm_active = 0
        ix.gen["a"] = 1                       # a は抽出し直した（古い仕事は捨てる）
        self.assertEqual(ix._pick("llm").doc_id, "b")
        self.assertEqual(ix.slow, [])


class TestParallelIngest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = QuietServer(("127.0.0.1", 0), SlowLLM)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(self.tmp.name)
        self.saved_cfg = config.CONFIG_FILE
        config.CONFIG_FILE = tmp / "c.json"
        db.set_data_dir(tmp / "data")
        INDEX.loaded_for = None
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        env["ANTHROPIC_CONFIG_DIR"] = str(tmp / "no-anthropic")
        self.env = mock.patch.dict(os.environ, env, clear=True)
        self.env.start()
        SlowLLM.reset()
        SlowLLM.delay = 0.1

    def tearDown(self):
        SlowLLM.gate.set()
        INDEXER.wait_idle(60)
        self.env.stop()
        config.CONFIG_FILE = self.saved_cfg
        db.close()
        self.tmp.cleanup()

    def configure(self, **local):
        config.save_config({"profiles": {"local": {"provider": "openai", "base_url": self.base,
                                                   "model": "qwen3:14b", **local}},
                            "rag": {"chunk_size": 900}})

    def add(self, name, sections):
        return register_upload(doc_text(name, sections).encode("utf-8"), f"{name}.md",
                               sensitivity="internal")[0]["id"]

    def graph(self, doc_id):
        rs = [r for r in readings.list_for(doc_id) if r["stage"] == "graph"]
        return rs[0] if rs else None

    def chunks(self, doc_id):
        return db.one("SELECT COUNT(*) n FROM chunks WHERE doc_id=?", (doc_id,))["n"]

    def wait_for(self, cond, timeout=30.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_short_document_does_not_wait_for_long_one(self):
        self.configure()                                    # ローカルは同時に 1 つ（既定）
        long_id = self.add("長い報告書", 40)
        self.assertTrue(self.wait_for(lambda: SlowLLM.tasks.count("graph_extract") >= 2))
        short_id = self.add("短いメモ", 1)
        self.assertTrue(self.wait_for(lambda: (self.graph(short_id) or {}).get("status") == "done"))
        # 短い文書は要約・グラフまで済んだが、長い文書のグラフ抽出はまだ途中
        n_long = self.chunks(long_id)
        self.assertGreater(n_long, 15)
        done_long = (self.graph(long_id) or {}).get("chunks", {}).get("done", 0)
        self.assertLess(done_long, n_long - 5, (done_long, n_long))
        self.assertTrue(db.get_doc(short_id)["summary"])
        self.assertTrue(INDEXER.wait_idle(60))
        self.assertEqual(self.graph(long_id)["chunks"].get("done"), n_long)
        self.assertEqual(SlowLLM.peak, 1)                   # 同時に送るのは設定どおり 1 つまで
        # 所要時間には、ほかの文書の呼び出しを待った時間を入れない（チャンクごとの秒数は LLM の時間だけ）
        log = readings.chunk_log(self.graph(short_id)["id"])
        self.assertTrue(all(x["seconds"] < 1.0 for x in log), log)

    def test_embedding_does_not_wait_for_graph_extraction(self):
        self.configure(embed_model="bge-m3")
        SlowLLM.gate.clear()                                # グラフ抽出の応答を止める
        first = self.add("熱処理炉", 6)
        self.assertTrue(self.wait_for(lambda: "graph_extract" in SlowLLM.tasks))
        second = self.add("給電方式", 3)
        # 1件目のグラフ抽出が止まっている間に、2件目の埋め込みが済む
        self.assertTrue(self.wait_for(lambda: db.one("SELECT COUNT(*) n FROM vectors WHERE doc_id=?",
                                                     (second,))["n"] == self.chunks(second), 10))
        SlowLLM.gate.set()
        self.assertTrue(INDEXER.wait_idle(60))
        for d in (first, second):
            self.assertEqual(self.graph(d)["status"], "done")

    def test_parallel_setting_limits_requests_in_flight(self):
        self.configure(ingest_parallel=2)
        SlowLLM.delay = 0.15
        ids = [self.add(name, 8) for name in ("設備投資", "品質報告", "営業日報")]
        self.assertTrue(INDEXER.wait_idle(60))
        self.assertEqual(SlowLLM.peak, 2)                   # 3 文書でも同時に 2 つまで、2 つは同時に送る
        for d in ids:
            self.assertEqual(self.graph(d)["chunks"].get("done"), self.chunks(d))

    def test_setting_is_clamped(self):
        self.configure(ingest_parallel=20)
        self.assertEqual(config.load_config()["profiles"]["local"]["ingest_parallel"], 8)
        self.configure(ingest_parallel=0)
        self.assertEqual(config.load_config()["profiles"]["local"]["ingest_parallel"], 1)
        self.assertEqual(config.load_config()["profiles"]["cloud"]["ingest_parallel"], 4)


if __name__ == "__main__":
    unittest.main()

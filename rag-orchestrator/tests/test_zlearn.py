"""GraphRAG-Zlearning（試作）のテスト: 強い LLM の採点から段落の関連の重みを学ぶ。

  - 部品: ロジスティック回帰（ソフトラベル・重み・正則化）、しきい値、採点の読み取り、教師に回す段落の選び方、
    重みの JSON の確かめ
  - エンジン: 学習前は Zero と同じ判定、重みを適用すると判定が変わる
  - 学習の実行: 質問づくり → 教師の採点（2 回 + 割れたら 3 回目）→ 別の LLM との突き合わせ → 学習。
    採点済みの質問は飛ばす（LLM を呼び直さない）
  - API: 開始・状態・人の確認・適用・書き出し・読み込み・元に戻す
"""
from __future__ import annotations

import json
import random
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import ragcore.config as config  # noqa: E402
import ragcore.store as store  # noqa: E402
from mock_llm import start_mock_llm  # noqa: E402
from ragcore import zlearn  # noqa: E402
from ragcore.engines import get_engine  # noqa: E402
from ragcore.engines.base import EngineContext  # noqa: E402
from test_graphrag_modes import BASE_CFG, RecordingLLM, sample_corpus  # noqa: E402

ZL = "graphrag-zlearning"
QUESTIONS = ["SkyEdge の無線給電について教えてください", "柏木周平はどの会社の人ですか",
             "北浜電機と青嶺製作所の関係は", "AirFeed とは何ですか", "LinkMist の特徴は"]


class TempData:
    """store.DATA_DIR を一時ディレクトリに差し替える（終わったら戻す）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._saved = (store.DATA_DIR, store.CORPUS_FILE)
        store.DATA_DIR = Path(self._tmp.name) / "data"
        store.CORPUS_FILE = store.DATA_DIR / "corpus.json"

    def tearDown(self):
        store.DATA_DIR, store.CORPUS_FILE = self._saved
        self._tmp.cleanup()


class PartsTest(unittest.TestCase):
    def test_fit_moves_weights_toward_the_teacher(self):
        rng = random.Random(1)
        X, y = [], []
        for _ in range(400):        # 教師は graph だけを見る（coverage は関係ない）
            x = [rng.random(), rng.random(), rng.random()]
            X.append(x)
            y.append(1.0 if x[1] > 0.5 else 0.0)
        m = zlearn.fit(X, y, [1.0] * len(X), l2=0.001, epochs=600)
        self.assertGreater(m["weights"]["graph"], zlearn.PRIOR["weights"]["graph"])
        self.assertLess(m["weights"]["coverage"], zlearn.PRIOR["weights"]["coverage"])
        self.assertGreater(zlearn.predict(m, {"coverage": 0.0, "graph": 0.9, "lexical": 0.0}),
                           zlearn.predict(m, {"coverage": 1.0, "graph": 0.1, "lexical": 0.0}))

    def test_prior_reproduces_zero_rule(self):
        # 学習前の重みは Zero の判定（0.45・0.35・0.20 の和が 0.30 以上）と同じ
        rng = random.Random(2)
        for _ in range(200):
            f = {"coverage": rng.random(), "graph": rng.random(), "lexical": rng.random()}
            linear = 0.45 * f["coverage"] + 0.35 * f["graph"] + 0.20 * f["lexical"]
            if abs(linear - 0.30) < 1e-6:
                continue
            self.assertEqual(zlearn.predict(zlearn.PRIOR, f) >= 0.5, linear >= 0.30)

    def test_parse_grades(self):
        text = '```json\n{"results": [{"i": 2, "score": 3}, {"i": 1, "score": "1"}, {"i": 9, "score": 2},' \
               ' {"i": 3, "score": 7}]}\n```'
        self.assertEqual(zlearn.parse_grades(text, 3), {1: 3, 0: 1, 2: 3})
        self.assertEqual(zlearn.parse_grades("JSON ではない", 3), {})

    def test_split_weight_and_dispute(self):
        self.assertTrue(zlearn.is_split([3, 1]))
        self.assertFalse(zlearn.is_split([3, 2]))
        self.assertEqual(zlearn.pair_weight({"teacher": [3, 1, 2]}), 0.5)
        self.assertTrue(zlearn.disputed({"teacher": [3, 3], "checker": 0}))
        self.assertFalse(zlearn.disputed({"teacher": [3, 2], "checker": 2}))

    def test_select_candidates_keeps_source_top_band_and_low(self):
        cands = [{"pos": i, "base": round(1 - i / 30, 3)} for i in range(30)]
        picked = zlearn.select_candidates(cands, source="c29", chunk_id_of=lambda c: f"c{c['pos']}",
                                          rng=random.Random(0), limit=12)
        pos = [c["pos"] for c in picked]
        self.assertEqual(len(pos), 12)
        self.assertIn(29, pos)                       # 作った元の段落（最下位でも入れる）
        self.assertTrue({0, 1, 2} <= set(pos))       # 上位
        self.assertTrue(any(c["base"] < zlearn.BAND[0] for c in picked if c["pos"] != 29))   # 下位からの抽選

    def test_best_threshold_and_metrics(self):
        scored = [(0.9, True, 1), (0.7, True, 1), (0.4, True, 1), (0.35, False, 1), (0.1, False, 1)]
        t = zlearn.best_threshold(scored)
        self.assertLessEqual(t, 0.4)                 # F2 は取りこぼしを重く見るので、役立つ 0.4 を残す
        m = zlearn.decision_metrics([(True, True), (False, True), (True, False), (False, False)])
        self.assertEqual((m["recall"], m["wrongly_removed"], m["precision"]), (0.5, 0.5, 0.5))

    def test_validate_weights(self):
        doc = zlearn.weights_document(dict(zlearn.PRIOR), {"questions": 3, "pairs": 20}, {"model": "big"})
        self.assertEqual(zlearn.validate_weights(json.loads(json.dumps(doc)))["teacher"]["model"], "big")
        self.assertNotIn("questions_text", json.dumps(doc, ensure_ascii=False))
        for bad, msg in (({"format": "x"}, "重みファイルではありません"),
                         (dict(doc, feature_version="old"), "手がかりの版"),
                         (dict(doc, weights={"coverage": 1}), "重みの項目"),
                         (dict(doc, threshold=1.5), "threshold"),
                         (dict(doc, bias="abc"), "数値")):
            with self.assertRaises(ValueError) as cm:
                zlearn.validate_weights(bad)
            self.assertIn(msg, str(cm.exception))


def build_index(corpus=None):
    engine = get_engine(ZL)
    index = engine.ingest(corpus or sample_corpus(), EngineContext(llm=RecordingLLM(), cfg=BASE_CFG))
    return engine, json.loads(json.dumps(index, ensure_ascii=False))


class EngineTest(TempData, unittest.TestCase):
    def test_before_learning_same_as_zero(self):
        engine, index = build_index()
        zero = get_engine("graphrag-zero")
        for q in QUESTIONS:
            ctx = EngineContext(llm=RecordingLLM(), cfg=BASE_CFG)
            a = [c["pos"] for c in engine._plan(index, q, ctx)["kept"]]
            b = [c["pos"] for c in zero._plan(index, q, ctx)["kept"]]
            self.assertEqual(a, b, q)

    def test_applied_weights_change_the_decision(self):
        engine, index = build_index()
        q = QUESTIONS[0]
        ctx = EngineContext(llm=RecordingLLM(), cfg=BASE_CFG)
        before = engine._plan(index, q, ctx)
        # 字句の近さだけを強く見る重み
        doc = zlearn.weights_document({"weights": {"coverage": 0.0, "graph": 0.0, "lexical": 12.0},
                                       "bias": -6.0, "threshold": 0.5}, None, {"model": "teacher-x"})
        zlearn.set_active(doc)
        after = engine._plan(index, q, ctx)
        self.assertIn("学習した重み（teacher-x", after["scorer"])
        self.assertNotEqual([c["score"] for c in before["kept"]], [c["score"] for c in after["kept"]])
        for c in after["kept"]:
            if c["score"] >= 0.5:
                self.assertGreaterEqual(c["feats"]["lexical"], 0.5)
        res = engine.query(index, q, "auto", EngineContext(llm=RecordingLLM(), cfg=BASE_CFG))
        self.assertIn("学習した重み", res["stats"]["scorer"])
        self.assertEqual(res["stats"]["relevance_min"], 0.5)
        zlearn.reset_active()
        self.assertIsNone(zlearn.active_weights())
        self.assertIn("学習前", engine._plan(index, q, ctx)["scorer"])


def flip_some(prompt, text):
    """突き合わせ役: 教師と逆の点を付ける（割れた組を作る）。"""
    if "[TASK:zlearn_grade]" not in prompt:
        return text
    data = json.loads(text)
    for r in data["results"]:
        r["score"] = 3 - r["score"]
    return json.dumps(data)


class RunTest(TempData, unittest.TestCase):
    def test_run_learning_end_to_end_and_resume(self):
        engine, index = build_index()
        teacher, checker = RecordingLLM(), RecordingLLM(transform=flip_some)
        run = zlearn.LearnRun()
        kw = dict(engine=engine, index=index, ctx=EngineContext(llm=RecordingLLM(), cfg=BASE_CFG),
                  teacher=teacher, checker=checker, questions=QUESTIONS, synthetic=3, parallel=2,
                  teacher_model="teacher-x", checker_model="checker-y", seed=7)
        run.start(**kw)
        run.join(30)
        st = run.snapshot()
        self.assertEqual(st["status"], "done", st["error"])
        self.assertEqual(teacher.tasks["zlearn_question"], 3)
        self.assertGreater(teacher.tasks["zlearn_grade"], 0)
        self.assertGreater(checker.tasks["zlearn_grade"], 0)
        labels = zlearn.load_labels()
        self.assertEqual(sum(q["kind"] == "synthetic" for q in labels["questions"]),
                         len([q for q in labels["questions"] if q["source"]]))
        for p in labels["pairs"].values():
            self.assertGreaterEqual(len(p["teacher"]), 2)        # 並び順を変えて 2 回
            self.assertLessEqual(len(p["teacher"]), 3)
            self.assertEqual(p["teacher_model"], "teacher-x")
        # 文書の本文は保存しない（段落は id で持つ）
        body = zlearn._labels_file().read_text(encoding="utf-8")
        self.assertNotIn(index["chunks"][0]["text"][:40], body)
        result = st["result"]
        self.assertIsNotNone(result["model"])
        self.assertIsNotNone(result["checker"])
        self.assertGreater(zlearn.summary()["disputed"], 0)

        # 人の確認（割れた組だけ）
        items = zlearn.review_items(index)
        self.assertTrue(items)
        self.assertTrue(all(abs(sum(i["teacher"]) / len(i["teacher"]) - i["checker"]) >= 2 for i in items))
        zlearn.set_review(items[0]["key"], 3)
        with self.assertRaises(ValueError):
            zlearn.set_review(items[0]["key"], 5)
        again = zlearn.retrain()
        self.assertEqual(again["human"]["pairs"], 1)

        # もう一度始めても、採点済みの質問は採点し直さない
        calls = teacher.tasks["zlearn_grade"]
        run2 = zlearn.LearnRun()
        run2.start(**dict(kw, synthetic=0))
        run2.join(30)
        self.assertEqual(run2.snapshot()["status"], "done")
        self.assertEqual(teacher.tasks["zlearn_grade"], calls)

    def test_too_few_labels(self):
        result = zlearn.train(zlearn.empty_labels())
        self.assertFalse(result["passed"])
        self.assertIsNone(result["model"])
        self.assertIn("少なすぎ", result["reasons"][0])


_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class ApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        tmp = Path(cls.tmp.name)
        cls.saved = (config.CONFIG_FILE, store.DATA_DIR, store.CORPUS_FILE)
        config.CONFIG_FILE = tmp / "config.json"
        store.DATA_DIR = tmp / "data"
        store.CORPUS_FILE = store.DATA_DIR / "corpus.json"
        cls.mock_server, cls.mock_base = start_mock_llm()
        import server as appserver
        cls.app = ThreadingHTTPServer(("127.0.0.1", 0), appserver.Handler)
        threading.Thread(target=cls.app.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.app.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.app.shutdown()
        cls.mock_server.shutdown()
        config.CONFIG_FILE, store.DATA_DIR, store.CORPUS_FILE = cls.saved
        cls.tmp.cleanup()

    def api(self, path, body=None, expect=200):
        req = (urllib.request.Request(self.base + path) if body is None else
               urllib.request.Request(self.base + path, data=json.dumps(body).encode("utf-8"), method="POST",
                                      headers={"Content-Type": "application/json"}))
        try:
            with _opener.open(req, timeout=30) as res:
                status, data = res.status, json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            status, data = e.code, json.loads(e.read().decode("utf-8"))
        self.assertEqual(status, expect, data)
        return data

    def wait(self, path, key, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            data = self.api(path)
            if key(data):
                return data
            time.sleep(0.2)
        self.fail("時間切れ")

    def test_flow(self):
        self.api("/api/config", {"base_url": self.mock_base, "model": "mock",
                                 "zlearn_checker": {"base_url": self.mock_base, "model": "mock-checker",
                                                    "api_key": "secret"}})
        cfg = self.api("/api/config")
        self.assertTrue(cfg["zlearn_checker"]["has_api_key"])
        self.assertNotIn("api_key", cfg["zlearn_checker"])

        # インデックスが無いと始められない
        err = self.api("/api/zlearn/start", {"questions": QUESTIONS}, expect=400)
        self.assertIn("インデックス", err["error"])

        self.api("/api/corpus/sample", {})
        job = self.api("/api/ingest", {"engines": [ZL, "graphrag-zero"]})["job_id"]
        self.wait(f"/api/jobs/{job}", lambda j: j["status"] != "running")

        state = self.api("/api/zlearn")
        self.assertTrue(state["teacher"]["uses_main"])
        self.assertEqual(state["checker"]["model"], "mock-checker")
        self.api("/api/zlearn/start", {"questions": "\n".join(QUESTIONS), "synthetic": 2})
        state = self.wait("/api/zlearn", lambda s: s["run"]["status"] != "running")
        self.assertEqual(state["run"]["status"], "done", state["run"]["error"])
        self.assertGreaterEqual(state["summary"]["questions"], len(QUESTIONS))
        self.assertIsNotNone(state["summary"]["last_train"]["model"])

        self.api("/api/zlearn/review")
        self.api("/api/zlearn/train", {})
        self.api("/api/zlearn/export", expect=404)
        self.api("/api/zlearn/apply", {"force": True})
        doc = self.api("/api/zlearn/export")
        self.assertEqual(doc["format"], zlearn.FORMAT)
        self.assertEqual(self.api("/api/engines")["engines"][[e["id"] for e in self.api("/api/engines")["engines"]]
                                                            .index(ZL)]["zlearning"]["active"], True)

        # 書き出した重みを読み込み直せる（別の PC へ持っていく想定）
        self.api("/api/zlearn/reset", {})
        self.assertIsNone(self.api("/api/zlearn")["active"])
        self.api("/api/zlearn/import", {"weights": doc})
        self.assertEqual(self.api("/api/zlearn")["active"]["weights"], doc["weights"])
        bad = self.api("/api/zlearn/import", {"weights": {"format": "nope"}}, expect=400)
        self.assertIn("重みファイル", bad["error"])

        job = self.api("/api/query", {"engines": [ZL, "graphrag-zero"], "question": QUESTIONS[0]})["job_id"]
        j = self.wait(f"/api/jobs/{job}", lambda j: j["status"] != "running")
        stats = j["engines"][ZL]["result"]["stats"]
        self.assertIn("学習した重み", stats["scorer"])
        self.assertEqual(j["engines"]["graphrag-zero"]["result"]["stats"]["scorer"], "固定の重み")

        self.api("/api/zlearn/clear", {})
        self.assertEqual(self.api("/api/zlearn")["summary"]["pairs"], 0)


if __name__ == "__main__":
    unittest.main()

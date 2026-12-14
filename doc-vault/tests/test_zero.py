"""GraphRAG Zero（試作）のテスト。

  - 部品の同一性: docvault/zero.py・zerocore.py が rag-orchestrator の ragcore と同じ内容（学習した重みを
    持ち運べるのは、手がかりの計算がまったく同じだから）
  - 学習した重み: RAG Orchestrator で書き出した JSON を読み込める・手がかりの版が違えば読み込まない・
    読み込むと判定が変わる・固定の重みに戻せる
  - 取り込みと相談（モック LLM + 実 HTTP サーバー）: 索引は LLM を呼ばずに作る・選んで使うで GraphRAG Zero を
    選ぶと点数で関連を確かめ（LLM は回答の 1 回だけ）、基準未満の段落を資料から外す・自動では使わない・
    文書を足すと索引を作り直す・相談先の文書だけを候補にする
  - 効き目の評価（zeroeval.py）: 相談の履歴の質問と段落から作った質問で、教師の採点（RAG Orchestrator の学習と
    同じ指示文）と固定の重み・学習した重みの判定を比べる。学習はしない・社外秘の段落はローカル LLM だけで採点する
"""
from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
ORCH = APP_DIR.parent / "rag-orchestrator"
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, ragopts, zerocore, zeroeval, zeroindex  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def weights_doc(**over) -> dict:
    """RAG Orchestrator の「重みを書き出す」と同じ形の JSON。"""
    doc = {"format": zerocore.FORMAT, "version": zerocore.FORMAT_VERSION,
           "feature_version": zerocore.FEATURE_VERSION, "features": list(zerocore.FEATURES),
           "weights": {"coverage": 4.0, "graph": 2.5, "lexical": 2.0}, "bias": -2.9, "threshold": 0.12,
           "teacher": {"model": "teacher-xl", "prompt": "zlearn-grade-v1"},
           "trained": {"date": "2026-12-11 07:31", "questions": 7, "pairs": 28},
           "metrics": {"baseline": {"f2": 0.753, "wrongly_removed": 0.267},
                       "learned": {"f2": 0.783, "wrongly_removed": 0.133}}}
    doc.update(over)
    return doc


class TestSharedWithOrchestrator(unittest.TestCase):
    def test_same_files_as_rag_orchestrator(self):
        """手がかりの計算を RAG Orchestrator と同じにする（片方だけ直すと、学習した重みが合わなくなる）。"""
        if not (ORCH / "ragcore" / "zerocore.py").exists():
            self.skipTest("rag-orchestrator が無い")
        for name in ("zero.py", "zerocore.py", "terms.py"):
            ours = (APP_DIR / "docvault" / name).read_bytes().replace(b"\r\n", b"\n")
            theirs = (ORCH / "ragcore" / name).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual(ours, theirs, f"docvault/{name} が rag-orchestrator/ragcore/{name} と違う")

    def test_orchestrator_export_is_accepted(self):
        """RAG Orchestrator の書き出し（zlearn.weights_document）を、そのまま読み込める。"""
        if not (ORCH / "ragcore" / "zlearn.py").exists():
            self.skipTest("rag-orchestrator が無い")
        import importlib.util
        spec = importlib.util.spec_from_file_location("ragcore", ORCH / "ragcore" / "__init__.py",
                                                      submodule_search_locations=[str(ORCH / "ragcore")])
        saved = {k: v for k, v in sys.modules.items() if k == "ragcore" or k.startswith("ragcore.")}
        try:
            pkg = importlib.util.module_from_spec(spec)
            sys.modules["ragcore"] = pkg
            spec.loader.exec_module(pkg)
            import ragcore.zlearn as zl  # noqa: PLC0415
            model = {"weights": {"coverage": 3.7, "graph": 2.6, "lexical": 2.2}, "bias": -2.9, "threshold": 0.2}
            doc = json.loads(json.dumps(zl.weights_document(model, {"questions": 5, "pairs": 20}, {"model": "t"})))
        finally:
            for k in [k for k in sys.modules if k == "ragcore" or k.startswith("ragcore.")]:
                del sys.modules[k]
            sys.modules.update(saved)
        self.assertEqual(zerocore.validate_weights(doc)["weights"], model["weights"])


class TestWeights(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.saved = db.DATA_DIR
        db.DATA_DIR = Path(self.tmp.name)

    def tearDown(self):
        db.DATA_DIR = self.saved
        self.tmp.cleanup()

    def test_import_reset_and_scorer(self):
        self.assertIsNone(zeroindex.active_weights())
        self.assertEqual(zeroindex.scorer()["label"], "固定の重み")
        self.assertFalse(zeroindex.weights_info()["active"])
        zeroindex.set_weights(weights_doc())
        sc = zeroindex.scorer()
        self.assertIn("teacher-xl", sc["label"])
        self.assertEqual(sc["threshold"], 0.12)
        info = zeroindex.weights_info()
        self.assertTrue(info["active"])
        self.assertEqual(info["metrics"]["learned"]["f2"], 0.783)
        zeroindex.reset_weights()
        self.assertIsNone(zeroindex.active_weights())

    def test_rejects_other_feature_version_and_bad_files(self):
        for bad, why in ((weights_doc(feature_version="zero-v2"), "手がかりの版"),
                         ({"format": "x"}, "重みファイルではありません"),
                         (weights_doc(threshold=1.5), "threshold"),
                         (weights_doc(weights={"coverage": 1}), "重みの項目")):
            with self.assertRaises(ValueError) as cm:
                zeroindex.set_weights(bad)
            self.assertIn(why, str(cm.exception))
        self.assertIsNone(zeroindex.active_weights())

    def test_method_is_listed_but_not_automatic(self):
        cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        self.assertIn("zero", ragopts.catalog(cfg)["retrievers"])
        self.assertEqual(ragopts.METHODS["zero"]["llm"], 0)
        self.assertNotIn("zero", ragopts.auto_methods(cfg))
        self.assertEqual(ragopts.llm_estimate({"zero"}, cfg)["llm_max"], 1)     # 回答の 1 回だけ


class TestZeroInDocVault(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        config.CONFIG_FILE = tmp / "config.json"
        db.set_data_dir(tmp / "data")
        INDEX.loaded_for = None
        zeroindex.ZERO.loaded_for = None
        cls.mock_server, cls.mock_base = mock_llm.start_mock_llm()
        import server as appserver
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), appserver.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.api("/api/config", {"profiles": {
            "local": {"provider": "openai", "base_url": cls.mock_base, "model": "local-chat"},
            "cloud": {"provider": "openai", "base_url": cls.mock_base, "model": "cloud-chat"}},
            "rag": {"graph_method": "lazy"}})
        cls.api("/api/samples", {})
        cls.upload("雑記.md", "# 雑記\n\n今日は天気がよかった。昼に蕎麦を食べた。SkyEdge の話は出なかった。")
        assert INDEXER.wait_idle(60)

    @classmethod
    def tearDownClass(cls):
        INDEXER.wait_idle(30)
        if zeroindex.ZERO.thread:
            zeroindex.ZERO.thread.join(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    @classmethod
    def api(cls, path, body=None):
        req = urllib.request.Request(cls.base + path) if body is None else urllib.request.Request(
            cls.base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return json.loads(e.read().decode("utf-8"))

    @classmethod
    def upload(cls, name, text, sensitivity="internal"):
        q = urllib.parse.urlencode({"name": name, "sensitivity": sensitivity})
        req = urllib.request.Request(cls.base + f"/api/docs/upload?{q}", data=text.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        with _opener.open(req, timeout=60) as res:
            return json.loads(res.read().decode("utf-8"))

    def ask(self, body, question):
        chat = self.api("/api/chats", body)["chat"]
        start = len(mock_llm.REQUESTS)
        req = urllib.request.Request(self.base + f"/api/chats/{chat['id']}/ask",
                                     data=json.dumps({"question": question}).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        with _opener.open(req, timeout=60) as res:
            for line in res:
                if line.startswith(b"data: "):
                    ev = json.loads(line[6:])
                    if ev["type"] == "done":
                        return ev["message"]["meta"], mock_llm.REQUESTS[start:]
        self.fail("回答が返りませんでした")

    @staticmethod
    def chat_calls(requests):
        return [r for r in requests if r["path"].endswith("/chat/completions")]

    def test_01_question_checks_relevance_without_llm(self):
        meta, sent = self.ask({"strategy": "custom", "methods": ["zero"]}, "SkyEdge S-2 と北浜電機の関係は？")
        self.assertEqual([m["id"] for m in meta["methods"]], ["zero"])
        z = meta["zero"]
        self.assertGreater(z["checked"], 0)
        self.assertGreater(z["kept"], 0)
        self.assertEqual(z["scorer"], "固定の重み")
        self.assertTrue(meta["sources"])
        self.assertEqual(len(self.chat_calls(sent)), 1, [r["body"]["messages"][-1]["content"][:40]
                                                         for r in self.chat_calls(sent)])   # 回答の 1 回だけ
        s1 = meta["sources"][0]
        names = [x["name"] for x in s1["why"]["signals"]]
        self.assertTrue(any(n.startswith("GraphRAG Zero") for n in names), names)
        self.assertFalse(any("雑記" in s["doc_title"] for s in meta["sources"]))
        st = self.api("/api/zero")["index"]
        self.assertTrue(st["built"])
        self.assertGreater(st["stats"]["documents"], 1)

    def test_02_auto_does_not_use_zero(self):
        meta, _ = self.ask({"strategy": "auto"}, "SkyEdge S-2 と北浜電機の関係は？")
        self.assertNotIn("zero", [m["id"] for m in meta["methods"]])
        self.assertIsNone(meta.get("zero"))

    def test_03_learned_weights_change_the_decision(self):
        r = self.api("/api/zero/weights", {"weights": weights_doc(threshold=0.97)})
        self.assertTrue(r["weights"]["active"], r)
        try:
            meta, _ = self.ask({"strategy": "custom", "methods": ["zero"]}, "SkyEdge S-2 と北浜電機の関係は？")
            self.assertIn("teacher-xl", meta["zero"]["scorer"])
            self.assertEqual(meta["zero"]["relevance_min"], 0.97)
            self.assertLessEqual(meta["zero"]["kept"], zerocore.KEEP_MIN)     # 厳しい基準ではほとんど残らない
        finally:
            r = self.api("/api/zero/reset", {})
        self.assertFalse(r["weights"]["active"])
        bad = self.api("/api/zero/weights", {"weights": weights_doc(feature_version="zero-v9")})
        self.assertIn("手がかりの版", bad["error"])

    def test_04_adding_a_document_rebuilds_the_index(self):
        before = self.api("/api/zero")["index"]["stats"]["chunks"]
        self.upload("新製品.md", "# 新製品\n\nAquaLine W-7 は青嶺製作所の水質センサー。浄水場の濁度を監視する。")
        assert INDEXER.wait_idle(60)
        index, stale = zeroindex.ZERO.get()        # 段落の集合が変わったので、作り直しを始める
        self.assertTrue(stale)
        zeroindex.ZERO.thread.join(30)
        index, stale = zeroindex.ZERO.get()
        self.assertFalse(stale)
        self.assertGreater(index["stats"]["chunks"], before)
        meta, _ = self.ask({"strategy": "custom", "methods": ["zero"]}, "AquaLine W-7 は何を監視する？")
        self.assertTrue(any("新製品" in s["doc_title"] for s in meta["sources"]))

    def test_05_only_documents_in_scope_are_candidates(self):
        docs = self.api("/api/docs")["docs"]
        target = next(d for d in docs if "雑記" in d["title"])
        res = zeroindex.search("SkyEdge S-2 の用途", {target["id"]})
        cids = [cid for cid, _ in res["ranked"]] + res["removed"]
        self.assertTrue(cids)
        self.assertTrue(all(cid.startswith(target["id"]) or db.one(
            "SELECT doc_id FROM chunks WHERE id=?", (cid,))["doc_id"] == target["id"] for cid in cids))

    def test_06_rebuild_api(self):
        r = self.api("/api/zero/rebuild", {})
        self.assertIn("index", r)
        if zeroindex.ZERO.thread:
            zeroindex.ZERO.thread.join(30)
        self.assertFalse(self.api("/api/zero")["index"]["building"])

    # ---- 効き目の評価
    def run_eval(self, **body):
        before_calls = len(mock_llm.ZLEARN_CALLS)
        start = len(mock_llm.REQUESTS)
        r = self.api("/api/zero/eval", dict({"questions": 6, "history": True}, **body))
        self.assertNotIn("error", r)
        zeroeval.RUN.thread.join(60)
        st = self.api("/api/zero")["eval"]
        self.assertFalse(st["running"])
        self.assertEqual(st["error"], "", st["log"])
        sent = self.chat_calls(mock_llm.REQUESTS[start:])
        return st["result"], sent, mock_llm.ZLEARN_CALLS[before_calls:]

    def test_07_eval_with_fixed_weights_only(self):
        self.api("/api/zero/reset", {})
        r, sent, tasks = self.run_eval()
        self.assertEqual(set(r["metrics"]), {"fixed"})               # 学習した重みが無ければ固定の重みだけ
        self.assertEqual(r["verdict"]["level"], "info")
        self.assertGreaterEqual(r["questions"]["history"], 1)        # 相談の履歴の質問を使う
        self.assertGreaterEqual(r["questions"]["synthetic"], 1)      # 段落から作った質問も使う
        self.assertEqual(r["prompt"], zerocore.PROMPT_VERSION)       # 学習と同じ採点の基準
        self.assertEqual(len(sent), len(tasks))                       # 呼んだ LLM は質問作りと採点だけ
        self.assertEqual(r["calls"], len(tasks))
        self.assertIn("grade", tasks)
        m = r["metrics"]["fixed"]
        self.assertIsNotNone(m["f2"])
        self.assertIsNotNone(m["source"])                             # 作った質問の元の段落を残せたか
        self.assertNotIn("pairs_detail", r)
        self.assertFalse((db.DATA_DIR / "zero" / "weights.json").exists())   # 評価で重みは変えない（学習しない）

    def test_08_eval_compares_learned_weights(self):
        self.api("/api/zero/weights", {"weights": weights_doc(threshold=0.97)})   # 厳しすぎる重み
        try:
            r, _, _ = self.run_eval()
        finally:
            self.api("/api/zero/reset", {})
        self.assertEqual(set(r["metrics"]), {"fixed", "learned"})
        f, l = r["metrics"]["fixed"], r["metrics"]["learned"]
        self.assertGreaterEqual(l["wrongly_removed"], f["wrongly_removed"])
        self.assertLessEqual(l["kept_per_question"], f["kept_per_question"])
        self.assertEqual(r["verdict"]["level"], "bad")
        self.assertIn("固定の重みに戻す", r["verdict"]["text"])
        self.assertEqual(r["weights"]["orchestrator"], 0.783)          # RAG Orchestrator での評価も並べる
        self.assertTrue(r["examples"])                                 # 判定が分かれた段落の例
        self.assertTrue(all(e["fixed"] != e["learned"] for e in r["examples"]))
        self.assertIsNotNone(r["compare"])

    def test_09_internal_paragraphs_are_graded_by_local_llm_only(self):
        cfg = self.api("/api/config")
        mode = cfg["policy"]["chat_mode"]
        self.api("/api/config", {"policy": {"chat_mode": "cloud"}})    # 公開の段落はクラウドへ回る設定
        try:
            _, sent, _ = self.run_eval(history=False)
        finally:
            self.api("/api/config", {"policy": {"chat_mode": mode}})
        internal = [r["text"][:30] for r in db.query(
            "SELECT c.text FROM chunks c JOIN documents d ON d.id=c.doc_id WHERE d.sensitivity!='public'")
            if len(r["text"]) >= 30]
        models = set()
        for req in sent:
            body = json.dumps(req["body"], ensure_ascii=False)
            models.add(req["body"].get("model"))
            if any(t in body for t in internal):
                self.assertEqual(req["body"].get("model"), "local-chat", "社外秘の段落がクラウドへ送られた")
        self.assertIn("cloud-chat", models)                            # 公開だけの採点はクラウドで

    def test_10_only_one_eval_at_a_time_and_stop(self):
        mock_llm.DELAY[0] = 0.0
        r = self.api("/api/zero/eval", {"questions": 20, "history": False})
        self.assertNotIn("error", r)
        again = self.api("/api/zero/eval", {"questions": 4})
        self.assertIn("すでに実行中", again["error"])
        self.api("/api/zero/eval-stop", {})
        zeroeval.RUN.thread.join(60)
        self.assertFalse(self.api("/api/zero")["eval"]["running"])
        bad = self.api("/api/zero/eval", {"questions": "たくさん"})
        self.assertIn("数字", bad["error"])


if __name__ == "__main__":
    unittest.main()

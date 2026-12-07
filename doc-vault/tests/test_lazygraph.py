"""LazyGraphRAG のテスト。

  - 探索（lazygraph.search）: テーマの順に段落を確かめる・上限を守る・役立つテーマを深く調べる・
    役立たない段落を外す・LLM が無いときはテーマの順に選ぶ（偽のグラフと偽の LLM）
  - 設定: GraphRAG の方式・確かめる段落の上限の範囲・自動の方式と LLM 呼び出しの目安
  - 取り込みと相談（モック LLM + 実 HTTP サーバー）: LazyGraphRAG では取り込みで LLM を呼ばない・
    関係の質問で段落の関連を確かめて使う・上限を守る・役立たない段落を資料から外す・社外秘はローカルだけ
"""
from __future__ import annotations

import copy
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, lazygraph, ragopts  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.llm import LLMError  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


# ---------------------------------------------------------------- 偽のグラフ・LLM

class FakeGraph:
    """lazygraph が使う属性だけを持つグラフ。communities は与えたまとまり。"""

    def __init__(self, groups: dict[str, list[str]], edges: list[tuple[str, str, float]],
                 chunk_entities: dict[str, set[str]]):
        self.entities = {k: {"name": k, "chunks": set()} for ms in groups.values() for k in ms}
        self.adj: dict[str, dict[str, float]] = {k: {} for k in self.entities}
        for a, b, w in edges:
            self.adj[a][b] = w
            self.adj[b][a] = w
        self.chunk_entities = chunk_entities
        self._groups = groups

    def communities(self):
        return [{"id": cid, "members": sorted(ms), "size": len(ms), "sensitivity": "internal"}
                for cid, ms in self._groups.items()]


class FakeLLM:
    """段落の本文に書いた「点数=N」をそのまま返す。呼び出しごとの段落数を記録する。"""

    def __init__(self, fail: bool = False):
        self.calls: list[list[str]] = []
        self.fail = fail

    def chat_json(self, profile, prompt, **kw):
        if self.fail:
            raise LLMError("接続できません", kind="transient")
        body = prompt.split("# 段落", 1)[1].split("# 出力", 1)[0]
        parts = re.findall(r"^\[(\d+)\] （[^）]*）(.*)$", body, re.M)
        self.calls.append([t for _, t in parts])
        out = []
        for num, text in parts:
            m = re.search(r"点数=(\d)", text)
            out.append({"i": int(num), "score": int(m.group(1)) if m else 0,
                        "sentences": [text.split("。")[0] + "。"] if m and int(m.group(1)) else []})
        return {"results": out}, {}


class FakeCtx:
    def __init__(self, llm, profile="local"):
        self.llm = llm
        self.touched = False
        self._profile = profile

    def profile(self, kind, sens):
        return self._profile


def chunk(cid: str, text: str) -> dict:
    return {"id": cid, "doc_id": "d1", "doc_title": "文書", "locator": "", "text": text, "sensitivity": "internal"}


def corpus():
    """テーマ A（a1〜a4・2 つの小さなまとまり）・B・C・D。段落の点数は本文に書く。"""
    groups = {"A": ["a1", "a2", "a3", "a4"], "B": ["b1"], "C": ["c1"], "D": ["d1"]}
    # A は a1-a2 と a3-a4 が強く、間が弱い → 深く調べると 2 つに分かれる
    edges = [("a1", "a2", 5), ("a3", "a4", 5), ("a2", "a3", 1)]
    chunks, ce = [], {}

    def add(cid, ents, score):
        chunks.append(chunk(cid, f"{cid} の段落。点数={score}"))
        ce[cid] = set(ents)
    add("A1", ["a1"], 3)        # 1 位: テーマ A
    add("B1", ["b1"], 0)
    add("C1", ["c1"], 0)
    add("D1", ["d1"], 0)
    add("A2", ["a2"], 0)
    add("A3", ["a3"], 2)
    add("A4", ["a4"], 0)
    add("A5", ["a1"], 2)
    add("A6", ["a3"], 0)
    add("A7", ["a4"], 1)
    return FakeGraph(groups, edges, ce), chunks


class TestSearch(unittest.TestCase):
    def test_checks_themes_in_order_and_respects_budget(self):
        g, chunks = corpus()
        llm = FakeLLM()
        res = lazygraph.search(FakeCtx(llm), "質問", chunks, g, budget=6, k=8)
        self.assertLessEqual(sum(len(c) for c in llm.calls), 6)                  # 上限を守る
        self.assertTrue(all(len(c) <= lazygraph.BATCH for c in llm.calls))
        self.assertEqual(res["tested"], 6)
        self.assertEqual(res["themes"][0]["title"].split("・")[0][:1], "a")     # テーマ A から調べる
        self.assertEqual(res["ranked"][0][0], "A1")                               # 直接答えている段落が先頭
        self.assertIn("B1", res["irrelevant"])
        self.assertNotIn("B1", [c for c, _ in res["ranked"]])                     # 役立たない段落は外す

    def test_deepens_into_relevant_theme(self):
        g, chunks = corpus()
        llm = FakeLLM()
        res = lazygraph.search(FakeCtx(llm), "質問", chunks, g, budget=30, k=10)
        self.assertGreaterEqual(res["depth"], 1)                                  # 役立つテーマ A を深く調べた
        levels = {t["level"] for t in res["themes"]}
        self.assertIn(1, levels)
        got = [c for c, _ in res["ranked"]]
        for cid in ("A1", "A3", "A5"):                                            # 深く調べて見つけた段落
            self.assertIn(cid, got)
        self.assertEqual(got[:1], ["A1"])
        self.assertEqual(res["relevant"], 3)
        self.assertLessEqual(res["tested"], 30)
        self.assertEqual(res["calls"], len(llm.calls))

    def test_without_llm_picks_by_theme_order(self):
        g, chunks = corpus()
        res = lazygraph.search(FakeCtx(FakeLLM(), profile=None), "質問", chunks, g, budget=24, k=8)
        self.assertFalse(res["llm"])
        self.assertEqual(res["calls"], 0)
        got = [c for c, _ in res["ranked"]]
        self.assertEqual(got[0], "A1")
        self.assertIn("B1", got)                                                  # 確かめていないので外さない
        self.assertEqual(res["irrelevant"], set())

    def test_llm_error_falls_back(self):
        g, chunks = corpus()
        res = lazygraph.search(FakeCtx(FakeLLM(fail=True)), "質問", chunks, g, budget=24, k=8)
        self.assertIn("関連の確認に失敗", res["error"])
        self.assertTrue(res["ranked"])

    def test_documents_are_themes_without_graph(self):
        g = FakeGraph({}, [], {})
        chunks = [dict(chunk("x1", "点数=3。"), doc_id="d1", doc_title="甲"),
                  dict(chunk("y1", "点数=0。"), doc_id="d2", doc_title="乙"),
                  dict(chunk("x2", "点数=2。"), doc_id="d1", doc_title="甲")]
        res = lazygraph.search(FakeCtx(FakeLLM()), "質問", chunks, g, budget=6, k=5)
        self.assertFalse(res["graph"])
        self.assertEqual(res["theme_count"], 2)
        self.assertEqual([c for c, _ in res["ranked"]], ["x1", "x2"])
        self.assertIn("文書「甲」", res["themes"][0]["title"])


class TestSettings(unittest.TestCase):
    def test_estimate_and_auto_methods(self):
        cfg = copy.deepcopy(config.DEFAULT_CONFIG)
        self.assertEqual(cfg["rag"]["graph_method"], "graphrag")
        self.assertNotIn("lazy", ragopts.auto_methods(cfg))
        cfg["rag"]["graph_method"] = "lazy"
        auto = ragopts.auto_methods(cfg)
        self.assertIn("lazy", auto)
        self.assertNotIn("community", auto)              # 全体の質問も LazyGraphRAG で答える
        self.assertEqual(ragopts.lazy_calls(cfg), 4)     # 24 段落 ÷ 6
        est = ragopts.llm_estimate({"lazy", "bm25"}, cfg)
        self.assertEqual(est["llm_max"], 5)
        self.assertIn("LazyGraphRAG 最大 4", est["parts"])
        cat = ragopts.catalog(cfg)
        self.assertEqual(cat["lazy_calls"], 4)
        self.assertIn("lazy", cat["retrievers"])


# ---------------------------------------------------------------- 取り込みと相談

class TestLazyGraphRAG(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        config.CONFIG_FILE = tmp / "config.json"
        db.set_data_dir(tmp / "data")
        INDEX.loaded_for = None
        cls.mock_server, cls.mock_base = mock_llm.start_mock_llm()
        import server as appserver
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), appserver.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cfg = cls.api("/api/config", {"profiles": {
            "local": {"provider": "openai", "base_url": cls.mock_base, "model": "local-chat",
                      "embed_model": "local-embed"},
            "cloud": {"provider": "openai", "base_url": cls.mock_base, "model": "cloud-chat"}},
            "rag": {"graph_method": "lazy", "lazy_budget": 12}})
        assert cfg["rag"]["graph_method"] == "lazy", cfg["rag"]
        mock_llm.REQUESTS.clear()
        cls.api("/api/samples", {})
        cls.upload("雑記.md", "# 雑記\n\nSkyEdge S-2 と北浜電機の関係について、無関係な雑談をした。"
                              "SkyEdge S-2 と北浜電機の名前だけが出てくる。")
        assert INDEXER.wait_idle(60)
        cls.ingest_requests = list(mock_llm.REQUESTS)

    @classmethod
    def tearDownClass(cls):
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    @classmethod
    def api(cls, path, body=None):
        req = urllib.request.Request(cls.base + path) if body is None else urllib.request.Request(
            cls.base + path, data=json.dumps(body).encode(), method="POST",
            headers={"Content-Type": "application/json"})
        with _opener.open(req, timeout=60) as res:
            return json.loads(res.read().decode("utf-8"))

    @classmethod
    def upload(cls, name, text):
        q = urllib.parse.urlencode({"name": name, "sensitivity": "internal"})
        req = urllib.request.Request(cls.base + f"/api/docs/upload?{q}", data=text.encode("utf-8"), method="POST",
                                     headers={"Content-Type": "application/octet-stream"})
        with _opener.open(req, timeout=60) as res:
            return json.loads(res.read().decode("utf-8"))

    def ask(self, body, question):
        chat = self.api("/api/chats", body)["chat"]
        start = len(mock_llm.REQUESTS)
        mock_llm.LAZY_CALLS.clear()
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
    def prompts(requests, task):
        return [r for r in requests if r["path"].endswith("/chat/completions")
                and any(f"[TASK:{task}]" in (m.get("content") or "") for m in r["body"].get("messages", []))]

    def test_01_ingest_does_not_call_llm_for_graph(self):
        self.assertEqual(self.prompts(self.ingest_requests, "graph_extract"), [])
        self.assertEqual(self.prompts(self.ingest_requests, "graph_extract_fast"), [])
        modes = {r["mode"] for r in db.query("SELECT mode FROM readings WHERE stage='graph' AND active=1")}
        self.assertEqual(modes, {"terms"})                      # 語の共起グラフ（LLM なし）

    def test_02_relation_question_checks_relevance(self):
        meta, sent = self.ask({"strategy": "custom", "methods": ["lazy"]}, "SkyEdge S-2 と北浜電機の関係は？")
        ids = [m["id"] for m in meta["methods"]]
        self.assertEqual(ids, ["lazy"])
        lazy = meta["lazy"]
        self.assertTrue(lazy["llm"])
        self.assertLessEqual(lazy["tested"], 12)                 # 確かめる段落の上限
        self.assertLessEqual(lazy["calls"], lazygraph.calls_for(12))
        self.assertEqual(len(self.prompts(sent, "lazy_relevance")), lazy["calls"])
        self.assertTrue(all(n <= lazygraph.BATCH for n in mock_llm.LAZY_CALLS))
        self.assertGreater(lazy["relevant"], 0)
        self.assertTrue(lazy["themes"])
        self.assertTrue(meta["sources"])
        # 役立たないと判定した段落（雑記）は資料に入れない
        self.assertFalse(any("雑記" in s["doc_title"] for s in meta["sources"]), [s["doc_title"] for s in meta["sources"]])
        s1 = meta["sources"][0]
        names = [x["name"] for x in s1["why"]["signals"]]
        self.assertTrue(any(n.startswith("LazyGraphRAG") for n in names), names)
        self.assertIn("lazy", s1["trace"])
        self.assertTrue(s1["trace"]["lazy"]["theme"])
        # 社外秘の段落を確かめる呼び出しはローカル LLM だけ
        models = {r["body"].get("model") for r in self.prompts(sent, "lazy_relevance")}
        self.assertEqual(models, {"local-chat"})

    def test_03_auto_uses_lazy_for_relation_questions(self):
        meta, sent = self.ask({"strategy": "auto"}, "SkyEdge S-2 と北浜電機の関係は？")
        ids = [m["id"] for m in meta["methods"]]
        self.assertIn("lazy", ids)
        self.assertNotIn("graph", ids)                           # PPR は LazyGraphRAG の順位の中で使う
        self.assertTrue(self.prompts(sent, "lazy_relevance"))
        cat = self.api("/api/config")["rag_methods"]
        self.assertIn("lazy", cat["strategies"]["auto"]["methods"])
        self.assertNotIn("community", cat["strategies"]["auto"]["methods"])

    def test_04_fact_questions_do_not_use_lazy_in_auto(self):
        meta, sent = self.ask({"strategy": "auto"}, "SkyEdge S-2 の筐体固定ネジの不具合の件数は？")
        self.assertNotIn("lazy", [m["id"] for m in meta["methods"]])
        self.assertEqual(self.prompts(sent, "lazy_relevance"), [])

    def test_05_budget_setting_is_clamped(self):
        cfg = self.api("/api/config", {"rag": {"lazy_budget": 500}})
        self.assertEqual(cfg["rag"]["lazy_budget"], 120)
        cfg = self.api("/api/config", {"rag": {"lazy_budget": 1, "graph_method": "magic"}})
        self.assertEqual(cfg["rag"]["lazy_budget"], 6)
        self.assertEqual(cfg["rag"]["graph_method"], "lazy")
        self.api("/api/config", {"rag": {"lazy_budget": 12}})


if __name__ == "__main__":
    unittest.main()

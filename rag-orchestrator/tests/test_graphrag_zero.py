"""GraphRAG Zero（試作）のテスト: 取り込み・検索で LLM を呼ばず、回答だけ LLM を 1 回使う。

  - 部品（ragcore/zero.py）: 文の分割・関係の種類の推定・NPMI・抜き出し要約・Personalized PageRank
  - 取り込みは LLM 0 回で、重み付きの共起グラフ・関係の種類・抜き出し型のコミュニティ要約を作る
  - 質問は LLM 1 回（回答だけ）。LLM が未設定なら 0 回で抜き出し型の回答を返す
  - 質問に関係しない段落は、ほかの検索で候補に入っても点数で外す
  - グラフタブのペイロード（server.builtin_graph_payload）にそのまま載る
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_graphrag_modes import BASE_CFG, SMALL_CORPUS, RecordingLLM, sample_corpus  # noqa: E402
from ragcore.engines import get_engine  # noqa: E402
from ragcore.engines.base import EngineContext  # noqa: E402
from ragcore.engines.graphrag_zero import RELEVANCE_MIN, GraphRAGZeroEngine  # noqa: E402
from ragcore.zero import (cooccurrence_graph, extractive_summary, npmi,  # noqa: E402
                          personalized_pagerank, relation_label, sentences)

NO_LLM = dict(BASE_CFG, base_url="", model="")


def build(corpus, cfg=BASE_CFG):
    llm = RecordingLLM()
    ctx = EngineContext(llm=llm, cfg=cfg)
    return GraphRAGZeroEngine().ingest(corpus, ctx), llm, ctx


def ask(index, question, cfg=BASE_CFG, mode="auto"):
    llm = RecordingLLM()
    ctx = EngineContext(llm=llm, cfg=cfg)
    return GraphRAGZeroEngine().query(index, question, mode, ctx), llm, ctx


class ZeroPartsTest(unittest.TestCase):
    def test_sentences_join_wrapped_lines_and_drop_markers(self):
        text = "# 見出し\n\n中核技術は無線給電で、センサー本体を完全\n電池レスにできる。\n- SkyEdge S-1: 入門機。\n"
        self.assertEqual(sentences(text),
                         ["中核技術は無線給電で、センサー本体を完全電池レスにできる。", "SkyEdge S-1: 入門機。"])

    def test_relation_label_from_particles(self):
        self.assertEqual(relation_label("アルファ社はベータ製品を開発している。", "アルファ社", "ベータ製品"),
                         ("アルファ社", "ベータ製品", "開発する"))
        # 文中の順に起点・終点を決める（引数の順ではない）
        self.assertEqual(relation_label("アルファ社はガンマ研究所と共同研究を行う。", "ガンマ研究所", "アルファ社"),
                         ("アルファ社", "ガンマ研究所", "共同研究を行う"))
        # 「〜である」の言い切りは関係名にしない
        self.assertIsNone(relation_label("ベータ製品はアルファ社の主力製品である。", "ベータ製品", "アルファ社"))
        self.assertIsNone(relation_label("青嶺製作所は松本市で創業したメーカーである。", "青嶺製作所", "メーカー"))
        # 主語の助詞が無ければ推定しない
        self.assertIsNone(relation_label("アルファ社とベータ製品。", "アルファ社", "ベータ製品"))

    def test_npmi_and_cooccurrence_weights(self):
        self.assertEqual(npmi(3, 3, 3, 10), 1.0)                 # いつも一緒に出る
        self.assertLess(npmi(1, 5, 5, 10), 0)                    # 偶然より少ない
        sets = [{"a", "b"}, {"a", "b"}, {"a", "c"}, {"c"}, {"d"}, {"b", "d"}]
        edges = cooccurrence_graph(sets)
        self.assertIn(("a", "b"), edges)
        self.assertGreater(edges[("a", "b")]["npmi"], 0)
        # 偶然と変わらない（NPMI 0 以下）うえに 1 回しか一緒に出ない組は線にしない
        self.assertNotIn(("a", "c"), edges)
        self.assertTrue(all(1 <= e["strength"] <= 10 for e in edges.values()))

    def test_extractive_summary_avoids_overlap(self):
        cands = ["アルファ社はベータ製品を作る。", "アルファ社はベータ製品を売る。", "ガンマ研究所が評価した。"]
        members = {"a": 2.0, "b": 1.0, "g": 1.0}
        names = {"a": "アルファ社", "b": "ベータ製品", "g": "ガンマ研究所"}
        picked = extractive_summary(cands, members, names, max_sentences=2)
        self.assertEqual(len(picked), 2)
        self.assertIn("ガンマ研究所が評価した。", picked)        # 同じ語の組の 2 文目は飛ばす

    def test_personalized_pagerank_favors_neighbors(self):
        adj = {"a": {"b": 1.0}, "b": {"a": 1.0, "c": 1.0}, "c": {"b": 1.0}, "x": {"y": 1.0}, "y": {"x": 1.0}}
        rank = personalized_pagerank(adj, {"a": 1.0})
        self.assertAlmostEqual(sum(rank.values()), 1.0, places=6)
        self.assertGreater(rank["b"], rank.get("c", 0))
        self.assertEqual(rank.get("x", 0.0), 0.0)                # つながっていない語には届かない


class ZeroIngestTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, cls.llm, cls.ctx = build(sample_corpus())

    def test_ingest_calls_no_llm(self):
        self.assertEqual(self.llm.stats["chat_calls"], 0)
        self.assertEqual(self.llm.prompts, [])
        st = self.index["stats"]
        self.assertEqual(st["llm_calls"], 0)
        self.assertEqual(st["extract_mode"], "zero")
        self.assertGreater(st["relations"], 0)

    def test_relations_have_weights_and_rule_labels(self):
        rels = self.index["relations"]
        self.assertTrue(all(r["weight"] > 0 and -1 <= r["npmi"] <= 1 for r in rels))
        labeled = [r for r in rels if r["label"]]
        self.assertTrue(labeled)
        self.assertEqual(self.index["stats"]["labeled_relations"], len(labeled))
        self.assertTrue(all("（規則で推定）" in r["description"] for r in labeled))

    def test_communities_get_extractive_summaries_from_the_text(self):
        coms = [c for c in self.index["communities"] if c["summary_source"] == "extractive"]
        self.assertTrue(coms)
        body = " ".join(" ".join(s for s in sentences(d["text"])) for d in sample_corpus())
        for com in coms:
            self.assertTrue(com["title"])
            for sent in com["summary"].split(" "):           # 要約の文は本文そのまま
                self.assertIn(sent, body)
        self.assertNotIn("製品資料", " ".join(c["summary"] for c in coms))    # 見出しは混ざらない

    def test_graph_payload_for_graph_tab(self):
        import server
        payload = server.builtin_graph_payload(self.index)
        self.assertTrue(payload["nodes"] and payload["edges"])
        self.assertIn("extractive", {c["summary_source"] for c in payload["communities"]})


class ZeroQueryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index, _, _ = build(sample_corpus())

    def test_local_question_uses_one_llm_call(self):
        result, llm, ctx = ask(self.index, "AirFeed を開発したのは誰？")
        self.assertEqual(llm.tasks, {"zero_answer": 1})
        self.assertEqual(result["mode"], "local")
        self.assertEqual(result["stats"]["llm_calls"], 1)
        self.assertEqual(result["stats"]["seeds"], ["AirFeed"])
        self.assertTrue(result["citations"])
        text = {c["id"]: c["text"] for c in self.index["chunks"]}
        self.assertIn("柏木周平", text[result["citations"][0]["ref"]])
        self.assertTrue(any("LLM 0 回" in line for line in ctx.logs))

    def test_global_question_adds_extractive_community_summaries(self):
        result, llm, _ = ask(self.index, "全体として、どんな事業上の課題があるか？")
        self.assertEqual(llm.tasks, {"zero_answer": 1})
        self.assertEqual(result["mode"], "global")
        self.assertIn("community", {c["type"] for c in result["citations"]})
        prompt = llm.prompts[0]
        self.assertIn("# テーマの要約（本文からの抜き出し）\n[C", prompt)

    def test_without_chat_llm_answers_extractively_with_zero_calls(self):
        result, llm, _ = ask(self.index, "SkyEdge S-2 は何に使われる？", cfg=NO_LLM)
        self.assertEqual(llm.stats["chat_calls"], 0)
        self.assertEqual(result["mode"], "local(LLM なし)")
        self.assertIn("LLM なし", result["answer"])
        self.assertIn("劣化予兆検知", result["answer"])
        self.assertIn("[S", result["answer"])

    def test_engine_is_available_without_chat_llm(self):
        eng = get_engine("graphrag-zero")
        self.assertIsNotNone(eng)
        self.assertEqual(eng.availability(NO_LLM), (True, ""))


class ZeroRelevanceTest(unittest.TestCase):
    def test_unrelated_paragraph_is_removed_even_if_retrieved(self):
        corpus = SMALL_CORPUS + [
            {"id": "d3", "title": "社員食堂", "text": "社員食堂は12時に開く。社員食堂のカレーは人気がある。"},
            {"id": "d4", "title": "ベータ製品の評価", "text": "ガンマ研究所はベータ製品の耐久試験を行った。"},
        ]
        index, _, _ = build(corpus)
        eng = GraphRAGZeroEngine()
        detail: dict = {}
        ctx = EngineContext(llm=RecordingLLM(), cfg=BASE_CFG)
        hits = eng.retrieve(index, "ガンマ研究所はベータ製品で何をした？", ctx, k=8, detail=detail)
        refs = [cid for cid, _ in hits]
        self.assertTrue(refs)
        self.assertNotIn("d3#0", refs)
        self.assertTrue(all(s >= RELEVANCE_MIN for _, s in hits[:2]))
        self.assertEqual(detail["kept"], len(refs))
        self.assertEqual(ctx.llm.stats["chat_calls"], 0)


if __name__ == "__main__":
    unittest.main()

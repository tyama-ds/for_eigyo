"""静的ファイルの検査（JS の構文・共有グラフビューアの同一性）。"""
from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
SHARED = Path(__file__).resolve().parents[2] / "rag-orchestrator" / "graphview.js"


class TestStatic(unittest.TestCase):
    def test_graphview_is_shared_copy(self):
        # rag-orchestrator と同じグラフビューアを使う（片方だけ直して食い違わないように）
        if not SHARED.exists():
            self.skipTest("rag-orchestrator が無い")
        self.assertEqual((STATIC / "graphview.js").read_bytes().replace(b"\r\n", b"\n"),
                         SHARED.read_bytes().replace(b"\r\n", b"\n"))

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_js_syntax(self):
        for name in ("app.js", "graphview.js", "evidencemap.js"):
            r = subprocess.run(["node", "--check", str(STATIC / name)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_element_ids_used_by_app_exist(self):
        # app.js が $("#id") で触る要素は、index.html にあるか app.js が作る（片方だけ直して壊さないように）
        import re
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        refs = set(re.findall(r'\$\("#([A-Za-z0-9_-]+)', js))
        known = set(re.findall(r'id="([A-Za-z0-9_-]+)"', html)) | set(re.findall(r'id="([A-Za-z0-9_-]+)"', js)) \
            | set(re.findall(r'\.id = "([A-Za-z0-9_-]+)"', js)) \
            | {f"info-{k}" for k in re.findall(r'infoBody\(\s*"([A-Za-z0-9_-]+)"', js)}   # 説明の i の本文（v0.27.1）
        self.assertEqual(sorted(refs - known), [])

    def test_info_buttons_have_bodies(self):
        # 説明の i（v0.27.1）: index.html の i には、押すと出す本文（id="info-キー"・最初は hidden）がある
        import re
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        keys = re.findall(r'class="info-btn" data-info="([A-Za-z0-9_-]+)"', html)
        self.assertGreater(len(keys), 20)
        self.assertEqual(len(keys), len(set(keys)), "同じキーの i が 2 つある")
        for k in keys:
            m = re.search(rf'<(\w+) class="hint info-body" id="info-{re.escape(k)}" hidden>', html)
            self.assertIsNotNone(m, k)
        # ラベルの中にボタンを置かない（チェックボックスの横は .check-line でまとめる）
        for label in re.findall(r"<label\b[^>]*>.*?</label>", html, flags=re.S):
            self.assertNotIn("info-btn", label)

    def test_index_references_exist(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        for ref in ("/static/app.js", "/static/graphview.js", "/static/evidencemap.js", "/static/style.css"):
            self.assertIn(ref, html)
            self.assertTrue((STATIC / ref.rsplit("/", 1)[-1]).exists())

    @unittest.skipUnless(shutil.which("node"), "node が無い")
    def test_evidence_map_model(self):
        # 根拠マップ: 回答の記録 → 図のデータ（文の切り分け・出典の印・探し方の経路・引用されなかった候補）
        import json
        script = (STATIC / "evidencemap.js").read_text(encoding="utf-8") + """
const msg = {content: "## まとめ\\n- 北浜電機と追加発注を協議した [S1]。仙台工場で生産する。[S1][S3]\\n品質会議で対策を決めた [S2]。",
  meta: {route: {standalone: "質問"}, sources: [
    {ref: "S1", doc_title: "商談記録", folder: "社内/営業", locator: "p.1", used: true,
     why: {fused_rank: 1, fused: 0.05, signals: [
       {name: "ハイブリッド（BM25＋埋め込み）", rank: 2, score: 0.03},
       {name: "BM25（全文の語の一致）", rank: 1, score: 8.4, sub: true},
       {name: "埋め込み（bge-m3・ローカル）", rank: 3, score: 0.8, sub: true},
       {name: "GraphRAG（グラフ PPR）", rank: 1, score: 0.2},
       {name: "DecisionRAG", rank: 2, score: 0.9}]},
     trace: {terms: ["北浜電機", "追加発注"], graph: {entities: ["SkyEdge S-2"], path: ["北浜電機", "A", "B", "SkyEdge S-2"]},
             decision: [{kind: "folder", title: "社内", p: 0.96}, {kind: "doc", title: "商談記録", p: 0.9}, {kind: "chunk", title: "x", p: 0.8}]}},
    {ref: "S2", doc_title: "議事録", used: true, why: {fused_rank: 3, signals: [{name: "DecisionRAG", rank: 1}]}},
    {ref: "S3", doc_title: "仕様書", used: true, why: {}},
    {ref: "S4", doc_title: "不具合集計", used: false, why: {fused_rank: 2, signals: [{name: "埋め込み（x）", rank: 1}]}}]}};
const m = EvidenceMap.model(msg, "");
console.log(JSON.stringify({
  sents: m.sentences.map((t) => [t.text, t.refs]),
  used: m.used.map((s) => s.ref), unused: m.unused.map((s) => s.ref), routes: m.routes.map((r) => r.key),
  s1: m.sources[0].signals.map((g) => [g.route, g.rank, g.via]), q: m.question, folder: m.sources[1].folder}));
"""
        # 台本も出力も UTF-8 でやり取りする（Windows の既定の cp1252 で読むと日本語で失敗する）
        r = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["sents"], [["まとめ", []], ["北浜電機と追加発注を協議した。", ["S1"]],
                                        ["仙台工場で生産する。", ["S1", "S3"]], ["品質会議で対策を決めた。", ["S2"]]])
        self.assertEqual(out["used"], ["S1", "S2", "S3"])                  # 総合の順位順・記録が無いものは後ろ
        self.assertEqual(out["unused"], ["S4"])                          # 回答に渡したが引用されなかった
        self.assertEqual(out["routes"], ["dec", "bm25", "vec", "graph"])  # ハイブリッドは内訳（全文・埋め込み）で描く
        self.assertEqual(out["s1"], [["dec", 2, ["社内 0.96", "文書 0.90", "段落 0.80"]], ["bm25", 1, ["北浜電機・追加発注"]],
                                     ["vec", 3, ["質問の意味"]], ["graph", 1, ["北浜電機", "…", "SkyEdge S-2"]]])
        self.assertEqual((out["q"], out["folder"]), ("質問", "（フォルダなし）"))


if __name__ == "__main__":
    unittest.main()

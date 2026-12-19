"""調査（research.py）のテスト。

  - 部品: 引用の確認（本文にそのままあるか）・出典の印の整理・印の無い文の印・呼び出し回数の目安
  - 通し（モック LLM + 実 HTTP サーバー）: 依頼 → 計画 → 計画を直す → 調査 → 報告書 → Markdown の書き出し
      * 上限を守る（呼び出し回数が上限を超えない。上限が小さくても報告書はできる）
      * 社外秘がクラウドへ出ない（自動で範囲に社外秘があればローカルだけ・クラウドモードは公開文書だけ）
      * 引用が資料に無い事実を捨てる（報告書に入らない）
      * 観点を飛ばす・中止しても集めた事実で報告書を作る・再起動の後は済んだ観点をやり直さない
  - 報告書（v0.13.0）: 同じ事実を 2 つの節で使わない・節の手直しと戻す・書き直し（LLM 1 回、回数に数えない）・
    Word の書き出し・相談との行き来（相談から調査・報告書について相談）・古い報告書の移し替え
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX, load_chunks  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
INTERNAL_MARKERS = ("温度センサーを 9 月 10 日に交換", "ファーム更新で解決", "是正処置記録")
RESEARCH_TASKS = ("[TASK:research_plan]", "[TASK:research_extract]", "[TASK:research_section]",
                  "[TASK:research_summary]", "[TASK:research_rewrite]")
WNS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def docx_parts(data: bytes) -> dict[str, str]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n).decode("utf-8") for n in z.namelist()}


def docx_paragraphs(xml: str) -> list[tuple[str, str]]:
    """(段落の書式, 文字) の並び（表の中の段落も含む）。"""
    out = []
    for p in ET.fromstring(xml).iter(WNS + "p"):
        st = p.find(f"{WNS}pPr/{WNS}pStyle")
        out.append((st.get(WNS + "val") if st is not None else "", "".join(t.text or "" for t in p.iter(WNS + "t"))))
    return out


class TestParts(unittest.TestCase):
    def test_quote_in(self):
        text = "2026 年 9 月 10 日、仙台工場の熱処理炉で温度センサーを交換した。原因は経年劣化である。"
        self.assertTrue(research.quote_in("仙台工場の熱処理炉で温度センサーを交換した", text))
        self.assertTrue(research.quote_in("「2026年9月10日、仙台工場の熱処理炉で温度センサーを交換した。」", text))
        self.assertTrue(research.quote_in("2026 年 9 月 10 日…原因は経年劣化である", text))     # 省いた引用は順に探す
        self.assertFalse(research.quote_in("原因は経年劣化である…2026 年 9 月 10 日", text))   # 順が逆
        self.assertFalse(research.quote_in("仙台工場で温度センサーを新品に交換した", text))   # 言い換え
        self.assertFalse(research.quote_in("交換", text))                                     # 短すぎる
        self.assertFalse(research.quote_in("", text))

    def test_clean_refs_and_mark_unsourced(self):
        text = research.clean_refs("A 社と取引を始めた [S1, S2]。B は [S9] 不明 [S2]。", {"S1", "S2"})
        self.assertEqual(text, "A 社と取引を始めた [S1][S2]。B は 不明 [S2]。")
        marked = research.mark_unsourced(
            "## 見出しは対象外\n仙台工場で熱処理炉を更新した [S1]。更新の費用は資料に書かれていない。短い。\n"
            "- 品質会議で対策を決めた。[S2]\n- 出典の無い箇条書きの文である")
        lines = marked.split("\n")
        self.assertEqual(lines[0], "## 見出しは対象外")
        self.assertEqual(lines[1], "仙台工場で熱処理炉を更新した [S1]。更新の費用は資料に書かれていない。"
                         + research.NO_SOURCE + "短い。")
        self.assertEqual(lines[2], "- 品質会議で対策を決めた。[S2]")
        self.assertEqual(lines[3], "- 出典の無い箇条書きの文である" + research.NO_SOURCE)

    def test_calls_needed_matches_default_budgets(self):
        cfg = config.DEFAULT_CONFIG
        for depth in research.DEPTHS:
            n = research.DEPTHS[depth]["aspects"]
            self.assertEqual(research.calls_needed(depth, n), research.budget_for(cfg, depth), depth)
        self.assertEqual([d["calls"] for d in research.depth_catalog(cfg)], [10, 26, 42])

    def test_guess_form(self):
        self.assertEqual(research.guess_form("S-2 と S-3 の違い"), "compare")
        self.assertEqual(research.guess_form("北浜電機 vs 青嶺製作所"), "compare")
        self.assertEqual(research.guess_form("VSCodeの使い方"), "overview")
        self.assertEqual(research.guess_form("熱処理炉の不具合の経緯"), "timeline")
        self.assertEqual(research.guess_form("新製品はいつ出荷されたか"), "timeline")
        self.assertEqual(research.guess_form("いつもの点検の手順"), "overview")
        self.assertEqual(research.usable_form("compare"), "compare")       # 比較表・時系列は v0.15.0 から
        self.assertEqual(research.usable_form("timeline"), "timeline")
        self.assertEqual(research.usable_form("overview"), "overview")
        self.assertEqual(research.usable_form("mindmap"), "overview")

    def test_assign_facts_uses_each_fact_once(self):
        def fact(fid, aspect, chunk, claim, quote, score):
            return {"id": fid, "aspect": aspect, "chunk_id": chunk, "claim": claim, "quote": quote,
                    "score": score, "round": 0}
        aspects = [{"id": "a1"}, {"id": "a2"}, {"id": "a3"}]
        facts = [fact("f1", "a1", "c1", "炉を更新した", "炉を更新した。", 0.2),
                 fact("f2", "a2", "c1", "熱処理炉を更新した", "「炉を更新した」", 0.5),   # 同じ段落の同じ引用
                 fact("f3", "a1", "c2", "会議で決めた", "会議で決めた。", 0.3),
                 fact("f4", "a3", "c9", "会議で決めた。", "別の段落の文。", 0.1),           # 同じ主張
                 fact("f5", "a3", "c3", "費用は 3 億円", "費用は 3 億円。", 0.1)]
        by, moved = research.assign_facts(facts, aspects)
        self.assertEqual([f["id"] for f in by["a1"]], ["f3"])
        self.assertEqual([f["id"] for f in by["a2"]], ["f2"])                 # 点数の高い観点で使う
        self.assertEqual([f["id"] for f in by["a3"]], ["f5"])
        self.assertEqual(moved, {"a1": ["a2"], "a3": ["a1"]})

    def test_docx_writer(self):
        from docvault.docx_writer import Docx
        doc = Docx(title="題名", header="【社外秘】社外へ出さないでください")
        doc.title("題名 & <記号>")
        doc.heading("要旨", 1)
        doc.markdown("本文の文 [S1]。**大事**なこと〔出典なし〕\n- 箇条 1\n  - 下の箇条\n1. 番号 1\n2. 番号 2\n"
                     "> 引用の文\n| 列A | 列B |\n|---|---|\n| a | b |\n### 小見出し\n1. 別の一覧")
        doc.table(["番号", "資料"], [["S1", "文書\n2 行目"]], widths=[1, 3])
        parts = docx_parts(doc.save())
        for name in ("[Content_Types].xml", "_rels/.rels", "word/document.xml", "word/styles.xml",
                     "word/numbering.xml", "word/header1.xml", "word/footer1.xml", "word/_rels/document.xml.rels"):
            self.assertIn(name, parts)
            ET.fromstring(parts[name])                                       # 正しい XML
        paras = docx_paragraphs(parts["word/document.xml"])
        self.assertIn(("Title", "題名 & <記号>"), paras)
        self.assertIn(("Heading1", "要旨"), paras)
        self.assertIn(("Heading2", "小見出し"), paras)
        self.assertIn(("Quote", "引用の文"), paras)
        self.assertIn(("TableText", "2 行目"), paras)
        self.assertEqual(sum(1 for st, _ in paras if st == "ListParagraph"), 5)
        styles = set(re.findall(r'w:styleId="([^"]+)"', parts["word/styles.xml"]))
        used = set(re.findall(r'w:(?:pStyle|rStyle|tblStyle) w:val="([^"]+)"', parts["word/document.xml"]))
        self.assertLessEqual(used, styles)                                    # 使う書式はすべて定義してある
        nums = set(re.findall(r'<w:num w:numId="(\d+)"', parts["word/numbering.xml"]))
        self.assertLessEqual(set(re.findall(r'w:numId w:val="(\d+)"', parts["word/document.xml"])), nums)
        self.assertEqual(len(nums), 3)                                        # 箇条書き 1 + 番号付きの一覧 2（数え直す）
        self.assertEqual(parts["word/document.xml"].count("<w:tbl>"), 2)
        self.assertIn("【社外秘】", parts["word/header1.xml"])
        self.assertIn('w:val="Ref"', parts["word/document.xml"])
        self.assertIn("<w:b/>", parts["word/document.xml"])
        self.assertNotIn("word/header1.xml", docx_parts(Docx().save()))


class TestResearchFlow(unittest.TestCase):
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
        cls.api("/api/config", {
            "profiles": {
                "local": {"provider": "openai", "base_url": cls.mock_base, "model": "local-chat",
                          "embed_model": "local-embed"},
                "cloud": {"provider": "openai", "base_url": cls.mock_base, "model": "cloud-chat",
                          "embed_model": "cloud-embed"},
            },
            "policy": {"public_ingest_profile": "cloud", "chat_mode": "auto"},
        })
        cls.api("/api/samples", {})
        deadline = time.time() + 90
        while time.time() < deadline:
            st = cls.api("/api/status")["indexer"]
            if not st["current"] and not st["pending"]:
                break
            time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    # ------------------------------------------------------------ helpers
    @classmethod
    def api(cls, path, body=None, *, method=None):
        req = urllib.request.Request(cls.base + path, method=method or ("POST" if body is not None else "GET"),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            out = json.loads(e.read().decode("utf-8"))
            out["_status"] = e.code
            return out

    def wait_status(self, rid, statuses, timeout=90):
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses:
                return d
            time.sleep(0.2)
        self.fail(f"調査が {statuses} になりません: {d['research']['status']}")

    def research_requests(self, start: int) -> list[dict]:
        out = []
        for req in mock_llm.REQUESTS[start:]:
            text = json.dumps(req["body"], ensure_ascii=False)
            if any(t in text for t in RESEARCH_TASKS):
                out.append(req)
        return out

    def new_plan(self, **body) -> dict:
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質問題", **body})
        self.assertNotIn("error", r, r)
        self.assertEqual(r["research"]["status"], "planning")
        return self.wait_status(r["research"]["id"], ("plan", "queued", "running", "done", "failed"))

    def check_report(self, d: dict) -> None:
        r = d["research"]
        self.assertIn("## 要旨", r["report"])
        self.assertIn("## 資料で分からなかったこと", r["report"])
        self.assertIn("[S1]", r["report"])
        refs = {s["ref"] for s in r["sources"]}
        self.assertTrue(refs)
        self.assertTrue(any(s["used"] for s in r["sources"]))
        # 報告書に残った事実の引用は、すべて段落の本文にある。作り話の引用の事実は捨てられて報告書に入らない
        kept = [f for f in d["facts"] if f["verified"]]
        dropped = [f for f in d["facts"] if not f["verified"]]
        self.assertTrue(kept)
        self.assertTrue(dropped)
        chunks = load_chunks([f["chunk_id"] for f in kept])
        for f in kept:
            self.assertTrue(research.quote_in(f["quote"], chunks[f["chunk_id"]]["text"]), f)
        self.assertTrue(all(f["quote"] == mock_llm.FAKE_QUOTE for f in dropped))
        self.assertNotIn("作り話", r["report"])
        self.assertEqual(r["stats"]["dropped"], len(dropped))

    # ------------------------------------------------------------ tests
    def test_01_plan_edit_start_report(self):
        d = self.new_plan(depth="shallow")
        r = d["research"]
        self.assertEqual(r["status"], "plan")
        self.assertEqual(r["title"], "SkyEdge S-2の調査")
        self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["概要", "経緯", "関係者", "品質"])
        self.assertEqual(r["sensitivity"], "internal")              # 範囲に社外秘がある
        self.assertEqual(r["calls"], 1)
        # 計画を直す: 1 つ消し、1 つ言い換える
        aspects = r["plan"]["aspects"]
        aspects[1]["question"] = "SkyEdge S-2 の不具合はいつ見つかり、どう対応したか？"
        r2 = self.api(f"/api/research/{r['id']}/plan", {"aspects": aspects[:2] + aspects[3:]}, method="PUT")
        self.assertEqual([a["title"] for a in r2["research"]["plan"]["aspects"]], ["概要", "経緯", "品質"])
        self.assertEqual(r2["research"]["plan"]["aspects"][1]["question"],
                         "SkyEdge S-2 の不具合はいつ見つかり、どう対応したか？")
        before = len(mock_llm.REQUESTS)
        self.assertEqual(self.api(f"/api/research/{r['id']}/start", {})["research"]["status"], "queued")
        d = self.wait_status(r["id"], ("done", "failed", "stopped"))
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.check_report(d)
        self.assertTrue(all(a["status"] == "done" for a in r["plan"]["aspects"]))
        self.assertLessEqual(r["calls"], r["budget"])
        # 社外秘を含むので、調査の呼び出しはすべてローカル
        reqs = self.research_requests(before)
        self.assertEqual({q["body"]["model"] for q in reqs}, {"local-chat"})
        self.assertEqual(len(reqs) + 1, r["calls"])                 # 計画の 1 回は始める前
        self.assertTrue(r["finished_at"] and r["started_at"])
        self.assertTrue(any(x["stage"] == "抜き出し" for x in d["log"]))
        # Markdown の書き出し: 先頭に社外秘の印
        with _opener.open(self.base + f"/api/research/{r['id']}/export?format=md", timeout=10) as res:
            self.assertIn("attachment", res.headers["Content-Disposition"])
            text = res.read().decode("utf-8")
        self.assertTrue(text.startswith("**【社外秘】"))
        self.assertIn("## 出典", text)
        self.assertIn("## 引用（出典ごと）", text)
        self.assertIn("  > ", text)
        # 出典の一覧には本文で引用したものだけを載せる
        cited = {s["ref"] for s in r["sources"] if s["used"]}
        listed = re.findall(r"^- \[(S\d+)\]", r["report"].split("## 出典", 1)[1].split("###", 1)[0], re.M)
        self.assertEqual(set(listed), cited)
        # 出典の番号は報告書で引用した順: 引用した出典が S1 から続き番号で、引用していない出典はその後ろ
        self.assertEqual(sorted(cited, key=lambda x: int(x[1:])), [f"S{i}" for i in range(1, len(cited) + 1)])
        first = list(dict.fromkeys(re.findall(r"\[(S\d+)\]", r["report"].split("## 出典", 1)[0])))
        self.assertEqual(first, [f"S{i}" for i in range(1, len(first) + 1)])
        self.assertTrue(all(len(s["quotes"]) == len(set(s["quotes"])) for s in r["sources"]))
        listed = self.api("/api/research")
        self.assertEqual(listed["research"][0]["id"], r["id"])
        self.assertEqual([x["id"] for x in listed["depths"]], ["shallow", "standard", "deep"])

    def test_02_budget_is_respected(self):
        """上限が小さくても超えない。執筆の分が足りなければ、事実の一覧で報告書を作る。"""
        self.api("/api/config", {"research": {"calls_standard": 8}})
        try:
            before = len(mock_llm.REQUESTS)
            d = self.new_plan(depth="standard", auto_start=True)     # 確認せず始める
            d = self.wait_status(d["research"]["id"], ("done", "failed", "stopped"))
            r = d["research"]
            self.assertEqual(r["status"], "done", r["error"])
            self.assertEqual(r["budget"], 8)
            self.assertLessEqual(r["calls"], 8)
            self.assertLessEqual(len(self.research_requests(before)), 8)
            self.assertIn("## 要旨", r["report"])
            self.assertEqual(len(r["plan"]["aspects"]), 6)
            self.assertTrue(any(a.get("cut") for a in r["plan"]["aspects"]) or r["stats"]["facts"])
        finally:
            self.api("/api/config", {"research": {"calls_standard": 26}})

    def test_03_follow_up_search_with_standard_depth(self):
        # サンプルは段落が少なく、最初の検索で全部に届いてしまうので、最初に確かめる段落を 6 件に絞る
        saved = dict(research.DEPTHS["standard"])
        research.DEPTHS["standard"]["chunks"] = 6
        try:
            d = self.new_plan(depth="standard", auto_start=True)
            d = self.wait_status(d["research"]["id"], ("done", "failed", "stopped"))
        finally:
            research.DEPTHS["standard"].update(saved)
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.check_report(d)
        self.assertLessEqual(r["calls"], 26)
        self.assertTrue(any(x["stage"] == "追加の検索" for x in d["log"]))
        self.assertTrue(any(f["round"] == 1 for f in d["facts"]))

    def test_04_cloud_mode_uses_public_documents_only(self):
        before = len(mock_llm.REQUESTS)
        d = self.new_plan(depth="shallow", mode="cloud", auto_start=True)
        d = self.wait_status(d["research"]["id"], ("done", "failed", "stopped"))
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.assertEqual(r["profile"], "cloud")
        self.assertTrue(all(s["sensitivity"] == "public" for s in r["sources"]))
        reqs = self.research_requests(before)
        self.assertEqual({q["body"]["model"] for q in reqs}, {"cloud-chat"})
        for q in reqs:
            text = json.dumps(q["body"], ensure_ascii=False)
            for marker in INTERNAL_MARKERS:
                self.assertNotIn(marker, text)
        with _opener.open(self.base + f"/api/research/{r['id']}/export?format=md", timeout=10) as res:
            self.assertFalse(res.read().decode("utf-8").startswith("**【社外秘】"))

    def test_05_skip_aspect(self):
        d = self.new_plan(depth="shallow")
        rid = d["research"]["id"]
        r = self.api(f"/api/research/{rid}/plan", {"skip": "a2"}, method="PUT")["research"]
        self.assertTrue(next(a for a in r["plan"]["aspects"] if a["id"] == "a2")["skip"])
        self.api(f"/api/research/{rid}/start", {})
        d = self.wait_status(rid, ("done", "failed", "stopped"))
        a2 = next(a for a in d["research"]["plan"]["aspects"] if a["id"] == "a2")
        self.assertEqual(a2["status"], "skipped")
        self.assertFalse([f for f in d["facts"] if f["aspect"] == "a2"])
        self.assertIn("飛ばしました", d["research"]["report"])

    def test_06_stop_keeps_collected_facts(self):
        """中止したら、それまでに集めた事実で（LLM を使わずに）報告書を作る。"""
        d = self.new_plan(depth="standard", reread=True)    # 前の調査と同じ問い: 使い回さずに LLM で読む（v0.26.0）
        rid = d["research"]["id"]
        research.update(rid, status="queued", budget=26)
        start = len(mock_llm.RESEARCH_CALLS)

        class StopAfterTwo:
            def stop_requested(self, _rid):
                return len(mock_llm.RESEARCH_CALLS) - start >= 2
        research.run(rid, StopAfterTwo())
        d = self.api(f"/api/research/{rid}")
        r = d["research"]
        self.assertEqual(r["status"], "stopped")
        self.assertEqual(len(mock_llm.RESEARCH_CALLS) - start, 2)     # 執筆に LLM を使わない
        self.assertIn("中止", r["report"])
        self.assertIn("[S1]", r["report"])
        self.assertIn("stopped", [a["status"] for a in r["plan"]["aspects"]])

    def test_07_resume_does_not_redo_finished_aspects(self):
        d = self.new_plan(depth="shallow")
        rid = d["research"]["id"]
        research.update(rid, status="queued", budget=10)
        start = len(mock_llm.RESEARCH_CALLS)

        class StopAfterFirstAspect:
            def stop_requested(self, _rid):
                return len(mock_llm.RESEARCH_CALLS) - start >= 1
        # 1 つ目の観点を調べたところで「再起動」したことにする（2 つ目の観点は調査中のまま止まった）
        research.run(rid, StopAfterFirstAspect())
        research.update(rid, status="running", report="")
        r = research.get(rid)
        plan = r["plan"]
        plan["aspects"][0]["status"] = "done"
        plan["aspects"][1]["status"] = "running"
        research.update(rid, plan=plan)
        first_ids = {f["id"] for f in research.facts_of(rid, verified=None) if f["aspect"] == "a1"}
        self.assertTrue(first_ids)
        self.assertGreaterEqual(research.resume(), 1)
        d = self.wait_status(rid, ("done", "failed"))
        self.assertEqual(d["research"]["status"], "done", d["research"]["error"])
        again = {f["id"] for f in d["facts"] if f["aspect"] == "a1"}
        self.assertEqual(again, first_ids)                       # 済んだ観点はやり直さない
        self.assertTrue(any(x["stage"] == "再開" for x in d["log"]))
        self.assertLessEqual(d["research"]["calls"], 10)

    def test_08_errors(self):
        self.assertEqual(self.api("/api/research", {"theme": "  "})["_status"], 400)
        self.assertEqual(self.api("/api/research/rnone")["_status"], 404)
        self.assertEqual(self.api("/api/research/rnone/start", {})["_status"], 404)
        rid = self.api("/api/research")["research"][0]["id"]
        self.assertEqual(self.api(f"/api/research/{rid}/start", {})["_status"], 400)   # 終わった調査
        out = self.api(f"/api/research/{rid}/plan", {"aspects": []}, method="PUT")
        self.assertEqual(out["_status"], 400)
        self.assertEqual(self.api("/api/research", {"theme": "x", "scope": {"doc_ids": ["dnone"]}})["_status"], 400)
        d = self.new_plan(depth="shallow")
        self.assertEqual(self.api(f"/api/research/{d['research']['id']}/stop", {})["research"]["status"], "stopped")
        self.assertTrue(self.api(f"/api/research/{d['research']['id']}/delete", {})["ok"])
        self.assertEqual(self.api(f"/api/research/{d['research']['id']}")["_status"], 404)

    def wait_section(self, rid, key, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            r = self.api(f"/api/research/{rid}")["research"]
            x = next(x for x in r["body"]["sections"] if x["key"] == key)
            if not x["busy"]:
                return r, x
            time.sleep(0.1)
        self.fail("書き直しが終わりません")

    def test_10_report_body_edit_rewrite_word(self):
        d = self.new_plan(depth="shallow", auto_start=True)
        d = self.wait_status(d["research"]["id"], ("done", "failed", "stopped"))
        r = d["research"]
        rid = r["id"]
        self.assertEqual(r["status"], "done", r["error"])
        self.assertEqual(r["form"], "overview")
        secs = r["body"]["sections"]
        self.assertNotIn("draft", r["body"])
        self.assertEqual([x["key"] for x in secs], ["summary", "a1", "a2", "a3", "a4", "missing"])
        self.assertEqual([x["kind"] for x in secs], ["summary"] + ["aspect"] * 4 + ["missing"])
        # 同じ事実を 2 つの観点の節で使わない（要旨は除く）。重なりは実際にあった
        self.assertGreater(r["stats"]["merged"], 0)
        aspect_texts = [x["text"] for x in secs if x["kind"] == "aspect"]
        for f in d["facts"]:
            if f["verified"]:
                claim = f["claim"].rstrip("。")
                self.assertLessEqual(sum(1 for t in aspect_texts if claim in t), 1, claim)
        for x in secs:
            self.assertIn(f"## {x['heading']}\n{x['text']}", r["report"])         # Markdown は節から作る
        # 手直し: 知らない出典番号は消す。〔出典なし〕は付けない。手直しした節を報告書の終わりに載せる
        before_a1 = next(x for x in secs if x["key"] == "a1")["text"]
        text = "手で直した文です [S1]。知らない番号 [S99] は消える。出典の無い長い文をここに書いておきます。"
        r = self.api(f"/api/research/{rid}/sections/a1", {"text": text}, method="PUT")["research"]
        a1 = next(x for x in r["body"]["sections"] if x["key"] == "a1")
        self.assertTrue(a1["edited"])
        self.assertEqual(a1["original"], before_a1)
        self.assertNotIn("[S99]", a1["text"])
        self.assertNotIn(research.NO_SOURCE, a1["text"])
        self.assertIn("手で直した文です [S1]。", r["report"])
        self.assertIn("## 手直しした節", r["report"])
        self.assertEqual(r["stats"]["edited"], 1)
        # 戻す
        r = self.api(f"/api/research/{rid}/sections/a1/revert", {})["research"]
        a1 = next(x for x in r["body"]["sections"] if x["key"] == "a1")
        self.assertEqual((a1["text"], a1["edited"], a1["original"]), (before_a1, False, ""))
        self.assertNotIn("## 手直しした節", r["report"])
        # 書き直し: LLM 1 回（社外秘を含むのでローカル）。調査の回数には数えない
        calls, start, reqs = r["calls"], len(mock_llm.RESEARCH_CALLS), len(mock_llm.REQUESTS)
        key = next(x["key"] for x in r["body"]["sections"] if x["kind"] == "aspect" and x["facts"])
        r = self.api(f"/api/research/{rid}/sections/{key}/rewrite", {"instruction": "短く"})["research"]
        self.assertTrue(next(x for x in r["body"]["sections"] if x["key"] == key)["busy"])
        r, a2 = self.wait_section(rid, key)
        self.assertEqual(mock_llm.RESEARCH_CALLS[start:], ["rewrite"])
        self.assertEqual({q["body"]["model"] for q in self.research_requests(reqs)}, {"local-chat"})
        self.assertTrue(a2["rewritten"], a2)
        self.assertEqual(a2["instruction"], "短く")
        self.assertTrue(a2["text"].startswith("書き直し:"), a2["text"])
        self.assertEqual(len(a2["text"].split("\n")), 1)
        self.assertRegex(a2["text"], r"\[S\d+\]")
        self.assertEqual(r["calls"], calls)
        self.assertEqual(r["stats"]["rewrites"], 1)
        self.assertIn("LLM で書き直し（指示「短く」", r["report"])
        # 書き直せない節・空の手直し・知らない節
        self.assertEqual(self.api(f"/api/research/{rid}/sections/missing/rewrite", {})["_status"], 400)
        self.assertEqual(self.api(f"/api/research/{rid}/sections/a1", {"text": " "}, method="PUT")["_status"], 400)
        self.assertEqual(self.api(f"/api/research/{rid}/sections/zz", {"text": "x"}, method="PUT")["_status"], 404)
        # 名前を変える
        r = self.api(f"/api/research/{rid}/rename", {"title": "S-2 品質の報告"})["research"]
        self.assertTrue(r["report"].startswith("# S-2 品質の報告\n"))
        # Word: 見出し・目次・出典の表・社外秘の注意書き（各ページの上とファイル名）
        with _opener.open(self.base + f"/api/research/{rid}/export?format=docx", timeout=10) as res:
            self.assertEqual(res.headers["Content-Type"],
                             "application/vnd.openxmlformats-officedocument.wordprocessingml.document")
            disp = urllib.parse.unquote(res.headers["Content-Disposition"])
            data = res.read()
        self.assertIn("【社外秘】S-2_品質の報告.docx", disp)
        parts = docx_parts(data)
        paras = docx_paragraphs(parts["word/document.xml"])
        heads = [t for st, t in paras if st == "Heading1"]
        self.assertEqual(heads, [x["heading"] for x in r["body"]["sections"]] + ["手直しした節", "出典"])
        self.assertIn(("Title", "S-2 品質の報告"), paras)
        self.assertIn(("TocTitle", "目次"), paras)
        self.assertIn("【社外秘】", parts["word/header1.xml"])
        self.assertIn(("TableText", "引用"), paras)
        used = [s for s in r["sources"] if s["used"]]
        cells = [t for st, t in paras if st == "TableText"]
        for s in used:
            self.assertIn(s["ref"], cells)
        self.assertTrue(any(t.startswith("書き直し:") for _, t in paras))
        with _opener.open(self.base + f"/api/research/{rid}/export?format=md", timeout=10) as res:
            self.assertIn("【社外秘】S-2_品質の報告.md", urllib.parse.unquote(res.headers["Content-Disposition"]))
        self.assertEqual(self.api(f"/api/research/{rid}/export?format=pdf")["_status"], 400)

    def test_11_chat_links(self):
        """相談 → 調査（質問をテーマに、範囲・モードを引き継ぐ。クラウドの相談でも社外秘があればローカル）、
        調査 → 相談（引用した資料を範囲に）。"""
        chat = self.api("/api/chats", {"mode": "cloud", "title": "S-2 について"})["chat"]
        db.add_message(chat["id"], "user", "SkyEdge S-2 の品質問題はどう対応した？")
        ans = db.add_message(chat["id"], "assistant", "資料によると…[S1]")
        pre = self.api(f"/api/research/prefill?chat={chat['id']}&message={ans['id']}")["prefill"]
        self.assertEqual(pre["theme"], "SkyEdge S-2 の品質問題はどう対応した？")
        self.assertEqual(pre["mode"], "local")
        self.assertTrue(pre["note"])
        self.assertEqual(pre["from_chat"]["chat_id"], chat["id"])
        public = [d["id"] for d in db.list_docs() if d["sensitivity"] == "public"][:3]
        chat2 = self.api("/api/chats", {"mode": "cloud", "scope": {"doc_ids": public}})["chat"]
        db.add_message(chat2["id"], "user", "青嶺製作所とは")
        pre2 = self.api(f"/api/research/prefill?chat={chat2['id']}")["prefill"]
        self.assertEqual((pre2["mode"], pre2["note"], pre2["scope"]["doc_ids"]), ("cloud", "", public))
        self.assertEqual(self.api("/api/research/prefill?chat=cnone")["_status"], 404)
        r = self.api("/api/research", {**{k: pre[k] for k in ("theme", "purpose", "scope", "mode", "from_chat")},
                                       "depth": "shallow", "auto_start": True})["research"]
        self.assertEqual(r["origin"]["chat_id"], chat["id"])
        d = self.wait_status(r["id"], ("done", "failed", "stopped"))
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.assertIn("相談「S-2 について」から始めた調査です", r["report"])
        self.assertEqual(self.api("/api/research")["research"][0]["origin"], "chat")
        c = self.api(f"/api/research/{r['id']}/chat", {})["chat"]
        self.assertEqual(c["mode"], "local")
        self.assertTrue(c["title"].endswith("について"))
        cited = {s["doc_id"] for s in r["sources"] if s["used"]}
        self.assertEqual(set(c["scope"]["doc_ids"]), cited)
        self.assertEqual(self.api(f"/api/chats/{c['id']}")["chat"]["id"], c["id"])

    def test_12_old_reports_are_migrated(self):
        rid = next(x["id"] for x in self.api("/api/research")["research"] if x["status"] == "done")
        r = research.get(rid)
        keys = [x["key"] for x in r["body"]["sections"]]
        db.write("UPDATE research SET body='{}' WHERE id=?", (rid,))         # v0.12 までの報告書（Markdown だけ）
        r2 = self.api(f"/api/research/{rid}")["research"]
        self.assertEqual([x["key"] for x in r2["body"]["sections"]], keys)
        self.assertTrue(r2["body"]["meta"]["migrated"])
        self.assertEqual(r2["body"]["meta"]["calls"], r["body"]["meta"]["calls"])
        out = self.api(f"/api/research/{rid}/sections/summary", {"text": "直した要旨 [S1]。"}, method="PUT")
        self.assertIn("直した要旨 [S1]。", out["research"]["report"])
        # 節に分けられない報告書は、元の表示のまま（Word は Markdown をそのまま並べる）
        db.write("UPDATE research SET body='{}', report=? WHERE id=?", ("# 古い報告\n\n本文だけ\n", rid))
        r3 = self.api(f"/api/research/{rid}")["research"]
        self.assertTrue(r3["body"]["legacy"])
        self.assertEqual(self.api(f"/api/research/{rid}/sections/summary", {"text": "x"}, method="PUT")["_status"],
                         400)
        with _opener.open(self.base + f"/api/research/{rid}/export?format=docx", timeout=10) as res:
            paras = docx_paragraphs(docx_parts(res.read())["word/document.xml"])
        self.assertIn(("", "本文だけ"), paras)

    def test_13_reasoning_model_gets_a_wider_limit(self):
        """推論モデルが思考で出力の上限を使い切っても、上限を広げてやり直し、調査が進む（v0.21.1 の不具合）。

        以前は調査の JSON の呼び出しが 2048 トークンに固定で、設定の Max Tokens も効かず、計画も事実の抜き出しも
        「思考だけで出力の上限に達し…」で全部読み取れずに何も見つからなかった。
        """
        from docvault import llm as llm_mod
        with llm_mod._GROWN_LOCK:
            llm_mod._GROWN.clear()
        mock_llm.THINK_TOKENS[0] = 6000            # 設定の Max Tokens（4096）では足りず、2 倍（8192）なら足りる
        try:
            before = len(mock_llm.REQUESTS)
            d = self.new_plan(depth="shallow", reread=True)     # 抜き出しも LLM で読む（前の調査の読みを使い回さない）
            r = d["research"]
            self.assertEqual(r["status"], "plan")
            self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["概要", "経緯", "関係者", "品質"])
            self.assertFalse(any("決まった" in w for w in r["warnings"]), r["warnings"])   # 決まった観点に落ちない
            self.assertEqual(self.api(f"/api/research/{r['id']}/start", {})["research"]["status"], "queued")
            d = self.wait_status(r["id"], ("done", "failed", "stopped"))
            r = d["research"]
            self.assertEqual(r["status"], "done", r["error"])
            self.assertTrue([f for f in d["facts"] if f["verified"]])
            self.assertFalse(any("読み取れなかった" in x["text"] for x in d["log"]), d["log"])
            grown = [x["text"] for x in d["log"] if x["stage"] == "LLM"]
            self.assertEqual(len(grown), 1, grown)
            self.assertIn("4,096", grown[0])
            self.assertIn("8,192", grown[0])
            # 最初の 1 回だけ 4096 で切れ、8192 でやり直し、後はすべて 8192 で始める（2048 では送らない）
            limits = [q["body"]["max_tokens"] for q in self.research_requests(before) if q["body"].get("stream")]
            self.assertEqual(limits[:2], [4096, 8192])
            self.assertEqual(set(limits[2:]), {8192})
        finally:
            mock_llm.THINK_TOKENS[0] = 0
            with llm_mod._GROWN_LOCK:
                llm_mod._GROWN.clear()

    def test_99_no_internal_text_reached_cloud(self):
        leaked = []
        for req in mock_llm.REQUESTS:
            if req["body"].get("model") not in ("cloud-chat", "cloud-embed"):
                continue
            text = json.dumps(req["body"], ensure_ascii=False)
            leaked += [m for m in INTERNAL_MARKERS if m in text]
        self.assertEqual(leaked, [])


if __name__ == "__main__":
    unittest.main()

"""調査（research.py）のテスト。

  - 部品: 引用の確認（本文にそのままあるか）・出典の印の整理・印の無い文の印・呼び出し回数の目安
  - 通し（モック LLM + 実 HTTP サーバー）: 依頼 → 計画 → 計画を直す → 調査 → 報告書 → Markdown の書き出し
      * 上限を守る（呼び出し回数が上限を超えない。上限が小さくても報告書はできる）
      * 社外秘がクラウドへ出ない（自動で範囲に社外秘があればローカルだけ・クラウドモードは公開文書だけ）
      * 引用が資料に無い事実を捨てる（報告書に入らない）
      * 観点を飛ばす・中止しても集めた事実で報告書を作る・再起動の後は済んだ観点をやり直さない
"""
from __future__ import annotations

import json
import os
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
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX, load_chunks  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
INTERNAL_MARKERS = ("温度センサーを 9 月 10 日に交換", "ファーム更新で解決", "是正処置記録")
RESEARCH_TASKS = ("[TASK:research_plan]", "[TASK:research_extract]", "[TASK:research_section]",
                  "[TASK:research_summary]")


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
        d = self.new_plan(depth="standard")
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

    def test_09_no_internal_text_reached_cloud(self):
        leaked = []
        for req in mock_llm.REQUESTS:
            if req["body"].get("model") not in ("cloud-chat", "cloud-embed"):
                continue
            text = json.dumps(req["body"], ensure_ascii=False)
            leaked += [m for m in INTERNAL_MARKERS if m in text]
        self.assertEqual(leaked, [])


if __name__ == "__main__":
    unittest.main()

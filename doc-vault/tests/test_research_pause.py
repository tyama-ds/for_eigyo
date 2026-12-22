"""調査がつまずいたら止めて、直して続きから（v0.24.0・調査 第 5 段 5-1）のテスト。

  - 部品: LLM の失敗を「設定で直るもの」と「たまたまのもの」に分ける・続いたら止める数え方
  - 通し（モック LLM + 実 HTTP サーバー）:
      * 計画の呼び出しが思考で切れる → 決まった観点に逃げず、読む前に止まり、理由と直し方が出る → 直して続きから
      * 事実の抜き出しが 2 回続けて思考で切れる → 止まる。直して続きから → 読めなかった段落だけ読み、
        読めた段落の事実は消えない。止まる原因になった失敗の分は上限に足すので、観点を削らずに終わる
      * たまたまの崩れ（1 回おき）では止まらない
      * LLM が止まっている（HTTP 503）→ 2 回で止まり、事実 0 件なら報告書を書かない（執筆の回数も使わない）・
        ［ここまでで書く］は断る・［やめる］で終える
      * 調べ直しが止まる → ほかの調べ直しは断る → ［ここまでで書く］で前の報告書を残して終える
      * 相談の判定（JSON 以外の短い呼び出し）が思考で切れる → 上限を広げてやり直し、覚える
"""
from __future__ import annotations

import json
import os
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
from docvault import config, db, indexer, rag, research  # noqa: E402
from docvault import llm as llm_mod  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.llm import LLM, LLMError, classify_failure  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def reset_mock() -> None:
    mock_llm.THINK_TOKENS[0] = 0
    mock_llm.THINK_TASKS[0] = "research_"
    mock_llm.THINK_FROM[0] = 0
    mock_llm._THOUGHT[0] = 0
    mock_llm.THINK_CHAT[0] = 0
    mock_llm.BROKEN_EVERY[0] = 0
    mock_llm._EXTRACTS[0] = 0
    mock_llm.DOWN_TASKS[0] = ""
    with llm_mod._GROWN_LOCK:
        llm_mod._GROWN.clear()


class TestPauseParts(unittest.TestCase):
    def test_classify_failure(self):
        f = classify_failure(info={"finish": "length", "think_chars": 9000, "content_chars": 0, "max_tokens": 8192,
                                   "reason": "思考だけで出力の上限に達し…"})
        self.assertEqual((f["kind"], f["setting"]), ("config", "llm.max_tokens"))
        self.assertIn("Max Tokens", f["fix"])
        self.assertIn("8,192", f["fix"])
        f = classify_failure(info={"finish": "length", "think_chars": 9000, "content_chars": 0, "max_tokens": 4096,
                                   "reason": "思考だけで出力の上限（4,096 トークン）に達し、JSON が出る前に切れました"
                                             "（推論モデル。設定 › LLM の Max Tokens を増やすか、思考の短いモデルにしてください）"})
        self.assertEqual(f["reason"], "思考だけで出力の上限（4,096 トークン）に達し、JSON が出る前に切れました")  # 直し方は fix だけに
        f = classify_failure(info={"finish": "stop", "think_chars": 0, "content_chars": 40,
                                   "reason": "JSON ではない文章が返りました"})
        self.assertEqual(f["kind"], "chance")
        self.assertEqual(f["reason"], "JSON ではない文章が返りました")
        f = classify_failure(err=LLMError("LLM に接続できません: タイムアウト", kind="transient"))
        self.assertEqual((f["kind"], f["setting"]), ("config", "llm.timeout"))
        f = classify_failure(err=LLMError("LLM に接続できません: [Errno 111] Connection refused", kind="transient"))
        self.assertEqual((f["kind"], f["setting"]), ("config", "llm"))
        self.assertIn("動いているか", f["fix"])
        f = classify_failure(err=LLMError("LLM API エラー HTTP 400: maximum context length is 8192 tokens",
                                          kind="request"))
        self.assertEqual((f["kind"], f["setting"]), ("config", "research.batch"))
        f = classify_failure(err=LLMError("LLM API エラー HTTP 404: model not found", kind="config"))
        self.assertEqual((f["kind"], f["setting"]), ("config", "llm"))
        self.assertEqual(classify_failure(err=LLMError("HTTP 400: bad", kind="request"))["kind"], "chance")

    def test_caller_counts_failures_in_a_row(self):
        c = research.Caller.__new__(research.Caller)
        c._lock = threading.RLock()
        c.pause_on, c.pause_config, c.pause_any = True, 2, 3
        c.streak, c.failures, c.last_failure = [], 0, None
        c._fail({"kind": "config", "reason": "a"})
        with self.assertRaises(research.Paused) as cm:          # 設定で直る失敗が 2 回続いた
            c._fail({"kind": "config", "reason": "b"})
        self.assertEqual(cm.exception.info["count"], 2)
        self.assertEqual(cm.exception.info["reason"], "b")
        c.streak = []
        c._fail({"kind": "chance"})
        c._fail({"kind": "config"})                             # 設定で直る失敗は 1 回だけ続いた
        with self.assertRaises(research.Paused):                # どれでも 3 回続いた
            c._fail({"kind": "chance"})
        c.streak = []
        c._fail({"kind": "config"})
        c._ok()                                                 # 1 回読めたら数え直す
        c._fail({"kind": "config"})
        c.pause_on = False                                      # 執筆では止めない
        c._fail({"kind": "config"})
        self.assertEqual(c.failures, 8)


class TestPauseFlow(unittest.TestCase):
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
        cls.waits = indexer.RETRY_WAITS
        indexer.RETRY_WAITS = (0.01, 0.01, 0.01)       # 待てば通るエラーのやり直しを待たない

    @classmethod
    def tearDownClass(cls):
        reset_mock()
        indexer.RETRY_WAITS = cls.waits
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    def setUp(self):
        reset_mock()

    def tearDown(self):
        reset_mock()
        research.RUNNER.wait_idle(30)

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

    def tasks(self, start: int, task: str) -> list[dict]:
        return [q for q in mock_llm.REQUESTS[start:]
                if f"[TASK:{task}]" in json.dumps(q["body"], ensure_ascii=False)]

    def new_plan(self, **body) -> dict:
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質問題", **body})
        self.assertNotIn("error", r, r)
        return self.wait_status(r["research"]["id"], ("plan", "paused", "queued", "running", "done", "failed"))

    def run_to(self, rid, statuses) -> dict:
        self.assertEqual(self.api(f"/api/research/{rid}/start", {})["research"]["status"], "queued")
        return self.wait_status(rid, statuses)

    # ------------------------------------------------------------ tests
    def test_1_plan_think_cut_pauses_before_reading(self):
        mock_llm.THINK_TOKENS[0] = 30000            # 2 倍に広げても（8,192）思考で切れる
        before = len(mock_llm.REQUESTS)
        d = self.new_plan(depth="shallow")
        r = d["research"]
        self.assertEqual(r["status"], "paused")
        p = r["pause"]
        self.assertEqual((p["stage"], p["kind"], p["setting"]), ("plan", "config", "llm.max_tokens"))
        self.assertIn("思考だけで出力の上限", p["reason"])
        self.assertIn("Max Tokens", p["fix"])
        self.assertEqual(r["calls"], 1)
        self.assertFalse(r["plan"].get("aspects"))                      # 決まった観点に逃げない
        self.assertFalse(self.tasks(before, "research_extract"))        # 読み始めない
        self.assertTrue(any(x["stage"] == "止まりました" for x in d["log"]), d["log"])
        brief = self.api("/api/status")["research"]
        self.assertIn(r["id"], [f["id"] for f in brief["finished"]])    # 画面の上の段で知らせる
        # 直して（思考の短いモデルにして）続きから: 計画を作り直す
        mock_llm.THINK_TOKENS[0] = 0
        self.assertEqual(self.api(f"/api/research/{r['id']}/continue", {})["research"]["status"], "planning")
        d = self.wait_status(r["id"], ("plan", "paused", "failed"))
        r = d["research"]
        self.assertEqual(r["status"], "plan")
        self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["概要", "経緯", "関係者", "品質"])
        self.assertFalse(any("決まった" in w for w in r["warnings"]), r["warnings"])
        self.assertEqual(r["calls"], 2)
        self.assertEqual(r["pause"], {})
        d = self.run_to(r["id"], ("done", "failed", "stopped", "paused"))
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.assertLessEqual(r["calls"], r["budget"])
        self.assertFalse(any(a.get("cut") for a in r["plan"]["aspects"]))   # 失敗した計画の分も上限に足す

    def test_2_extract_cut_twice_pauses_and_continue_reads_only_unread(self):
        d = self.new_plan(depth="shallow", reread=True)    # 前の調査と同じ問い: 使い回さずに LLM で読む（v0.26.0）
        rid = d["research"]["id"]
        mock_llm.THINK_TASKS[0] = "research_extract"
        mock_llm.THINK_FROM[0] = 1                     # 最初の抜き出しは読め、2 回目から思考で切れる
        mock_llm.THINK_TOKENS[0] = 30000
        d = self.run_to(rid, ("paused", "done", "failed"))
        r = d["research"]
        self.assertEqual(r["status"], "paused", r["error"])
        p = r["pause"]
        self.assertEqual((p["stage"], p["kind"], p["count"]), ("read", "config", 2))
        self.assertEqual(r["report"], "")                                  # 止まったら報告書は書かない
        a1, a2, a3, a4 = r["plan"]["aspects"]
        self.assertEqual(a1["status"], "done")
        self.assertEqual((a2["status"], a3["status"]), ("paused", "paused"))   # 読めなかった段落がある観点
        self.assertEqual(a4.get("status") or "waiting", "waiting")
        self.assertEqual(r["calls"], 4)                                     # 計画 1・抜き出し 3
        kept = {f["id"] for f in d["facts"] if f["verified"]}
        self.assertTrue(kept)
        self.assertEqual(p["facts"], len(kept))
        self.assertTrue(all(f["aspect"] == a1["id"] for f in d["facts"]))
        self.assertTrue(any(x["stage"] == "止まりました" and "続きから" in x["text"] for x in d["log"]))
        # 直して続きから: 読めなかった観点（2・3）と、まだの観点（4）だけを読む
        mock_llm.THINK_TOKENS[0] = 0
        before = len(mock_llm.REQUESTS)
        out = self.api(f"/api/research/{rid}/continue", {})["research"]
        self.assertEqual(out["status"], "queued")
        self.assertEqual(out["budget"], r["budget"] + 2)                    # 止まる原因になった失敗の分を足す
        d = self.wait_status(rid, ("done", "failed", "stopped", "paused"))
        r = d["research"]
        self.assertEqual(r["status"], "done", r["error"])
        self.assertEqual(len(self.tasks(before, "research_extract")), 3)
        self.assertTrue(kept <= {f["id"] for f in d["facts"] if f["verified"]})   # 読めた段落の事実は消えない
        self.assertFalse(any(a.get("cut") for a in r["plan"]["aspects"]), r["plan"]["aspects"])
        self.assertLessEqual(r["calls"], r["budget"])
        self.assertTrue(any(x["stage"] == "続きから" for x in d["log"]), d["log"])
        self.assertIn("## 要旨", r["report"])

    def test_3_one_broken_answer_does_not_pause(self):
        mock_llm.BROKEN_EVERY[0] = 2                   # 抜き出しの 2 回に 1 回、JSON の無い答え（たまたま）
        d = self.new_plan(depth="shallow")
        d = self.run_to(d["research"]["id"], ("done", "paused", "failed"))
        self.assertEqual(d["research"]["status"], "done")

    def test_4_llm_down_pauses_without_writing(self):
        d = self.new_plan(depth="shallow", reread=True)
        rid = d["research"]["id"]
        mock_llm.DOWN_TASKS[0] = "research_extract"    # 抜き出しに HTTP 503（やり直しても通らない）
        before = len(mock_llm.REQUESTS)
        d = self.run_to(rid, ("paused", "done", "failed"))
        r = d["research"]
        self.assertEqual(r["status"], "paused")
        p = r["pause"]
        self.assertEqual((p["kind"], p["setting"], p["count"], p["facts"]), ("config", "llm", 2, 0))
        self.assertIn("503", p["reason"])
        self.assertIn("動いているか", p["fix"])
        self.assertEqual(r["report"], "")
        self.assertFalse(self.tasks(before, "research_section") + self.tasks(before, "research_summary"))
        out = self.api(f"/api/research/{rid}/finish", {})
        self.assertEqual(out["_status"], 400)                               # 事実が無いので書けない
        self.assertIn("まだ事実がありません", out["error"])
        out = self.api(f"/api/research/{rid}/stop", {})["research"]         # ［やめる］
        self.assertEqual(out["status"], "failed")
        self.assertIn("報告書を作らずに", out["error"])
        self.assertEqual(self.api(f"/api/research/{rid}/continue", {})["_status"], 400)

    def test_5_paused_rerun_keeps_report_and_finishes(self):
        d = self.new_plan(depth="standard")
        rid = d["research"]["id"]
        d = self.run_to(rid, ("done", "failed", "paused"))
        self.assertEqual(d["research"]["status"], "done")
        report = d["research"]["report"]
        a1, a2 = d["research"]["plan"]["aspects"][:2]
        mock_llm.DOWN_TASKS[0] = "research_extract"
        # 読み直す（v0.26.0）: 使い回すと LLM を呼ばずに終わるので、前に読んだ段落も LLM で読む
        self.assertNotIn("error", self.api(f"/api/research/{rid}/aspects/{a1['id']}/rerun", {"reread": True}))
        d = self.wait_status(rid, ("paused", "done", "failed"))
        r = d["research"]
        self.assertEqual(r["status"], "paused")
        self.assertTrue(r["job"].get("label"))
        self.assertEqual(r["report"], report)                               # 前の報告書はそのまま読める
        out = self.api(f"/api/research/{rid}/aspects/{a2['id']}/rerun", {})
        self.assertEqual(out["_status"], 400)
        self.assertIn("止まっている", out["error"])
        self.assertEqual(self.api(f"/api/research/{rid}/stop", {})["_status"], 400)   # 調べ直しは［やめる］が無い
        mock_llm.DOWN_TASKS[0] = ""
        self.assertEqual(self.api(f"/api/research/{rid}/finish", {})["research"]["status"], "queued")
        d = self.wait_status(rid, ("done", "failed", "paused"))
        r = d["research"]
        self.assertEqual(r["status"], "done")
        self.assertEqual(r["job"], {})
        self.assertEqual(r["pause"], {})
        self.assertTrue(r["report"])
        got = next(a for a in r["plan"]["aspects"] if a["id"] == a1["id"])
        self.assertTrue(got.get("halted"))

    def test_6_short_chat_call_widens_when_thinking_fills_it(self):
        mock_llm.THINK_CHAT[0] = 1500                  # 上限 1,024 では思考だけで切れ、2,048 なら答えが出る
        llm = LLM(config.load_config())
        prompt = rag.ROUTER_PROMPT.format(history="（なし）", question="S-2 の不具合の原因は？")
        before = len(mock_llm.REQUESTS)
        text = llm.chat("local", prompt, sensitivity="internal", system="指示された JSON だけを出力してください。",
                        max_tokens=1024, purpose="router")
        self.assertTrue(text.strip())
        self.assertEqual([q["body"]["max_tokens"] for q in mock_llm.REQUESTS[before:]], [1024, 2048])
        before = len(mock_llm.REQUESTS)
        llm.chat("local", prompt, sensitivity="internal", max_tokens=1024, purpose="router")
        self.assertEqual([q["body"]["max_tokens"] for q in mock_llm.REQUESTS[before:]], [2048])   # 覚えた上限から


if __name__ == "__main__":
    unittest.main()

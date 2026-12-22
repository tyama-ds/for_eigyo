"""調査の時間（v0.27.0・調査 第 5 段 5-3）: 見込み・時間の上限・調査での思考・観点を同時に読む。

- 見込み: LLM を呼んだ記録の、仕事の種類（計画・抜き出し・執筆）ごとの中央値の和。記録が少ない LLM は「目安」
- 時間の上限: 執筆の分を残した時刻で読むのをやめ、残りの観点は「時間の上限のため読みきれませんでした」
- 調査での思考を止める: 計画・抜き出しの呼び出しにだけ、LLM に合わせた止める指定が付く（執筆には付けない）
- 同時に送る数 2: 観点が 2 つずつ並んで進み、全体の時間がほぼ半分。回数の合計は 1 のときと同じ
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
from docvault import config, db, research  # noqa: E402
from docvault import llm as llm_mod  # noqa: E402
from docvault import research_time as rtime  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.llm import LLM  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
WRITE_DELAY = {"research_section": 0.1, "research_summary": 0.1, "research_target": 0.1, "research_period": 0.1}


def reset_mock() -> None:
    mock_llm.TASK_DELAY.clear()
    mock_llm.THINK_TOKENS[0] = 0
    mock_llm.THINK_TASKS[0] = "research_"
    mock_llm.THINK_FROM[0] = 0
    mock_llm._THOUGHT[0] = 0
    mock_llm.THINK_STOPPABLE[0] = True
    mock_llm.REJECT_THINK[0] = ""
    mock_llm.INFLIGHT[1] = 0
    with llm_mod._NO_THINK_LOCK:
        llm_mod._NO_THINK_PARAMS.clear()


class TestTimeParts(unittest.TestCase):
    def test_kinds_and_limits(self):
        self.assertEqual(rtime.kind_of("research_plan_compare"), "plan")
        self.assertEqual(rtime.kind_of("research_extract_timeline"), "extract")
        self.assertEqual(rtime.kind_of("research_period"), "write")
        self.assertEqual(rtime.kind_of("research_rewrite"), "")          # 調査の外の書き直しは見込みに使わない
        self.assertEqual(rtime.clean_limit("30"), 30.0)
        self.assertEqual(rtime.clean_limit(None), 0.0)
        self.assertEqual(rtime.clean_limit(-5), 0.0)
        self.assertEqual(rtime.clean_limit(99999), rtime.MAX_LIMIT)
        self.assertEqual(rtime.limit_label(60), "1 時間")
        self.assertEqual(rtime.limit_label(10), "10 分")
        self.assertEqual(rtime.limit_label(0), "なし")

    def test_breakdown_is_sum_of_medians(self):
        pc = {"rough": False, "parallel": 1, "records": 30,
              "kinds": {"plan": {"sec": 40}, "extract": {"sec": 50}, "write": {"sec": 35}}}
        est = rtime.breakdown(pc, {"plan": 1, "extract": 15, "write": 5, "sections": 4}, saved=3, aspects=4)
        self.assertEqual(est["seconds"], 40 + 12 * 50 + 5 * 35)
        self.assertEqual(est["minutes"], 14)
        self.assertEqual(est["text"], "約 14 分（計画 1 回 40 秒・抜き出し 12 回 各 50 秒・執筆 5 回 各 35 秒。"
                                      "読み済みで 3 回分を省く）")
        # 同時に送る数 2: 抜き出しと節（要旨を除く）が半分
        est2 = rtime.breakdown(dict(pc, parallel=2), {"plan": 1, "extract": 12, "write": 5, "sections": 4}, aspects=4)
        self.assertEqual(est2["seconds"], 40 + 12 * 50 / 2 + (4 / 2 + 1) * 35)
        self.assertIn("2 つずつ並べて読む", est2["text"])
        rough = rtime.breakdown(dict(pc, rough=True), {"plan": 1, "extract": 2, "write": 2, "sections": 1})
        self.assertTrue(rough["text"].startswith("目安 約"))
        self.assertEqual(rtime.writing_seconds(dict(pc, parallel=2), 5, 4), (4 / 2 + 1) * 35)

    def test_think_methods_per_llm(self):
        m = llm_mod.think_method
        self.assertEqual(m({"provider": "openai", "base_url": "http://x/v1"}, "qwen3:14b"), "no_think")
        self.assertEqual(m({"provider": "openai", "base_url": "http://127.0.0.1:11434/v1"}, "gpt-oss:20b"), "ollama")
        self.assertEqual(m({"provider": "openai", "base_url": "http://gpu:8000/v1"}, "Qwen/QwQ-32B"), "cannot")
        self.assertEqual(m({"provider": "openai", "base_url": "http://127.0.0.1:11434/v1"}, "deepseek-r1:14b"), "cannot")
        self.assertEqual(m({"provider": "openai", "base_url": "https://api.openai.com/v1"}, "o4-mini"), "effort")
        self.assertEqual(m({"provider": "azure", "base_url": "https://x.openai.azure.com"}, "gpt-5"), "effort")
        self.assertEqual(m({"provider": "openai", "base_url": "http://gpu:8000/v1"}, "glm-4.5"), "template")
        self.assertEqual(m({"provider": "anthropic"}, "claude-opus-5-5"), "none")
        p = {"provider": "openai", "base_url": "http://127.0.0.1:11434/v1"}
        self.assertEqual(llm_mod.think_off_params(p, "gpt-oss:20b"), {"think": False})
        self.assertEqual(llm_mod.think_off_params(p, "deepseek-r1:14b"), {})          # 止められない
        self.assertEqual(llm_mod.think_off_params({"provider": "openai", "base_url": "http://gpu:8000/v1"}, "m"),
                         {"chat_template_kwargs": {"enable_thinking": False}})
        self.assertEqual(llm_mod.think_off_params({"provider": "azure", "base_url": "https://x"}, "o3"),
                         {"reasoning_effort": "low"})


class TestTimeFlow(unittest.TestCase):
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
        reset_mock()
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
        research.RUNNER.wait_idle(60)
        self.api("/api/config", {"profiles": {"local": {"ingest_parallel": 1, "research_think": ""}}})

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

    def wait_status(self, rid, statuses, timeout=120):
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses:
                return d
            time.sleep(0.1)
        self.fail(f"調査が {statuses} になりません: {d['research']['status']}")

    def tasks(self, start: int, head: str) -> list[dict]:
        return [q for q in mock_llm.REQUESTS[start:]
                if f"[TASK:{head}" in json.dumps(q["body"], ensure_ascii=False)]

    def new_plan(self, **body) -> dict:
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質問題", "reread": True, **body})
        self.assertNotIn("error", r, r)
        return self.wait_status(r["research"]["id"], ("plan",))

    def run_to_end(self, rid) -> dict:
        self.assertEqual(self.api(f"/api/research/{rid}/start", {})["research"]["status"], "queued")
        d = self.wait_status(rid, ("done", "failed", "stopped", "paused"))
        self.assertEqual(d["research"]["status"], "done", d["research"].get("error"))
        return d

    # ------------------------------------------------------------ tests
    def test_1_estimate_is_sum_of_recorded_medians(self):
        # 1 件目の計画から遅れを入れる（入れないと 1 件目の計画が約 0 秒で記録され、計画の中央値が
        # 2 件の平均（約 0.15 秒）になって、マシンの速さで 0.1 にも 0.2 にも丸まる）
        mock_llm.TASK_DELAY.update({"research_plan": 0.3, "research_extract": 0.2, **WRITE_DELAY})
        # 記録が無い LLM: 目安（点検の中央値も無いので既定の 1 回 20 秒）
        d = self.new_plan(depth="shallow")
        r = d["research"]
        self.assertTrue(r["timing"]["rough"])
        self.assertTrue(r["estimate"]["text"].startswith("目安 約"))
        d = self.run_to_end(r["id"])
        rows = db.query("SELECT task, seconds, llm FROM research_calls WHERE research_id=?", (r["id"],))
        self.assertTrue(rows and all(x["llm"] == "local:local-chat" for x in rows))
        # 2 件目の計画: 記録（計画 1・抜き出し・執筆）の中央値から出す
        d2 = self.new_plan(depth="shallow")
        r2 = d2["research"]
        t = r2["timing"]
        self.assertFalse(t["rough"])
        self.assertEqual(t["llm"], "local:local-chat")
        self.assertAlmostEqual(t["kinds"]["plan"]["sec"], 0.3, delta=0.15)
        self.assertAlmostEqual(t["kinds"]["extract"]["sec"], 0.2, delta=0.1)
        self.assertAlmostEqual(t["kinds"]["write"]["sec"], 0.1, delta=0.08)
        est = r2["estimate"]
        each = {k: v["sec"] for k, v in t["kinds"].items()}
        self.assertEqual([p["kind"] for p in est["parts"]], ["extract", "write"])       # 計画は済んでいる
        self.assertAlmostEqual(est["seconds"], sum(p["calls"] * each[p["kind"]] for p in est["parts"]), delta=0.05)
        a = [x for x in r2["plan"]["aspects"] if not x.get("skip")]
        need = research.counts_for("shallow", len(a), 0, "overview", plan=False,
                                   limit=r2["budget"] - r2["calls"])
        self.assertEqual({p["kind"]: p["calls"] for p in est["parts"]}, {"extract": need["extract"], "write": need["write"]})
        # 深さの選択肢も同じ中央値で出す
        dep = {x["id"]: x for x in self.api("/api/research")["depths"]}
        e = dep["shallow"]["estimate"]["local"]
        self.assertFalse(e["rough"])
        self.assertEqual(dep["shallow"]["minutes"]["local"], e["minutes"])

    def test_2_time_limit_moves_to_writing(self):
        mock_llm.TASK_DELAY.update({"research_extract": 0.5, **WRITE_DELAY})
        d = self.new_plan(depth="standard", time_limit=0.05)        # 3 秒（テストのために小数の分を使う）
        r = d["research"]
        self.assertEqual(r["plan"]["time_limit"], 0.05)
        self.assertIn("time_limit", r["estimate"])
        self.assertTrue(r["estimate"]["over"])                         # 抜き出しだけで 3 秒を超える見込み
        t0 = time.time()
        d = self.run_to_end(r["id"])
        took = time.time() - t0
        r = d["research"]
        self.assertLess(took, 3 + 1.5)                                  # 上限の中で終わる（最後の 1 回の読みの分の余り）
        aspects = r["plan"]["aspects"]
        cut = [a for a in aspects if a.get("timeup")]
        self.assertTrue(cut)
        self.assertTrue(any(not a.get("timeup") and a.get("facts") for a in aspects))   # 先の観点は読めた
        self.assertIn("時間の上限のため読みきれませんでした", r["report"])
        self.assertEqual(r["body"]["meta"]["timeup"], [a["title"] for a in cut])
        self.assertTrue(any(x["stage"] == "時間" and "読みきれませんでした" in x["text"] for x in d["log"]))
        secs = {x.get("aspect"): x for x in r["body"]["sections"] if x["kind"] == "aspect"}
        self.assertTrue(all(secs[a["id"]].get("timeup") for a in cut))
        # 読みきれなかった観点を調べ直すと印が消える（調べ直しには時間の上限を付けない）
        mock_llm.TASK_DELAY.clear()
        out = self.api(f"/api/research/{r['id']}/aspects/{cut[0]['id']}/rerun", {})
        self.assertNotIn("error", out, out)
        d = self.wait_status(r["id"], ("done",))
        time.sleep(0.2)
        d = self.wait_status(r["id"], ("done",))
        a0 = next(a for a in d["research"]["plan"]["aspects"] if a["id"] == cut[0]["id"])
        self.assertFalse(a0.get("timeup"))

    def test_3_think_off_only_for_plan_and_extract(self):
        mock_llm.THINK_TOKENS[0] = 400
        before = len(mock_llm.REQUESTS)
        d = self.new_plan(depth="shallow")
        self.run_to_end(d["research"]["id"])
        rid1 = d["research"]["id"]
        thinks = [x["think"] for x in db.query("SELECT think FROM research_calls WHERE research_id=? "
                                                 "AND task LIKE 'research_extract%'", (rid1,))]
        self.assertTrue(thinks and all(t > 0 for t in thinks))               # そのまま: 考えている
        self.assertFalse(any("chat_template_kwargs" in q["body"] for q in mock_llm.REQUESTS[before:]))
        # 点検のおすすめと同じ設定: ローカルのプロファイルの「調査での思考」を止める
        self.api("/api/config", {"profiles": {"local": {"research_think": "off"}}})
        cfg = self.api("/api/config")
        self.assertEqual(cfg["profiles"]["local"]["research_think"], "off")
        self.assertEqual(cfg["think_methods"]["local"]["method"], "template")    # mock は vLLM などと同じ扱い
        before = len(mock_llm.REQUESTS)
        d = self.new_plan(depth="shallow")
        self.run_to_end(d["research"]["id"])
        plan = self.tasks(before, "research_plan")
        ext = self.tasks(before, "research_extract")
        write = self.tasks(before, "research_section") + self.tasks(before, "research_summary")
        self.assertTrue(plan and ext and write)
        off = {"enable_thinking": False}
        self.assertTrue(all(q["body"].get("chat_template_kwargs") == off for q in plan + ext))
        self.assertFalse(any("chat_template_kwargs" in q["body"] for q in write))   # 執筆では止めない
        thinks = [x["think"] for x in db.query("SELECT think FROM research_calls WHERE research_id=? "
                                                 "AND task LIKE 'research_extract%'", (d["research"]["id"],))]
        self.assertTrue(thinks and all(t == 0 for t in thinks))
        # 止める指定を受け付けない接続先: 外して送り直し、次からは付けない
        mock_llm.REJECT_THINK[0] = "chat_template_kwargs"
        cfg = config.load_config()
        data, info = LLM(cfg).chat_json("local", "[TASK:research_extract]\n# 段落\n[1] x", sensitivity="internal",
                                        purpose="grade", think=False)
        self.assertEqual(info.get("think_method"), "template")
        self.assertEqual(len(llm_mod._NO_THINK_PARAMS), 1)
        self.assertEqual(llm_mod.think_off_params(cfg["profiles"]["local"]), {})

    def test_4_two_lanes_halve_the_time_with_same_calls(self):
        mock_llm.TASK_DELAY.update({"research_extract": 0.3, **{k: 0.2 for k in WRITE_DELAY}})
        runs = []
        for par in (1, 2):
            self.api("/api/config", {"profiles": {"local": {"ingest_parallel": par}}})
            d = self.new_plan(depth="shallow")
            mock_llm.INFLIGHT[1] = 0
            t0 = time.time()
            d = self.run_to_end(d["research"]["id"])
            runs.append({"took": time.time() - t0, "calls": d["research"]["calls"], "inflight": mock_llm.INFLIGHT[1],
                         "facts": sorted(f["claim"] for f in d["facts"] if f["verified"]),
                         "log": d["log"], "aspects": d["research"]["plan"]["aspects"]})
        one, two = runs
        self.assertEqual(one["inflight"], 1)
        self.assertGreaterEqual(two["inflight"], 2)
        self.assertEqual(one["calls"], two["calls"])                    # 回数の合計は同じ
        self.assertEqual(one["facts"], two["facts"])                    # 同じ事実
        self.assertLess(two["took"], one["took"] * 0.7, (one["took"], two["took"]))
        self.assertTrue(any(x["stage"] == "同時に読む" for x in two["log"]))
        self.assertTrue(all(a["status"] == "done" for a in two["aspects"]))
        self.assertEqual([a["calls"] for a in one["aspects"]], [a["calls"] for a in two["aspects"]])


if __name__ == "__main__":
    unittest.main()

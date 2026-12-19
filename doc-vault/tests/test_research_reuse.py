"""読んだ段落を使い回す（v0.26.0・調査 第 5 段 5-2）のテスト。

  - 部品: 問いの鍵（空白・句読点・全角半角の違いは無視。比較表は対象と項目の組、時系列は対象と期間）・残す形
    （段落の本文は持たない）・途中で切れた読みは残さない
  - 通し（モック LLM + 実 HTTP サーバー）:
      * 同じひな形で 2 回 → 2 回目の抜き出しは 0 回（執筆の分だけ）。事実と引用は 1 回目と同じ。見込みと記録の 1 行
      * 1 段落だけ書き換えた文書を差し替える（新しい版を入れて古い版を消す）→ その段落だけ読み直す
      * LLM（モデルの名前）を替える → すべて読み直す
      * 誤りの印の事実 → 使い回しても使わない
      * 「前に読んだ段落も読み直す」→ すべて LLM で読む
      * 観点の調べ直し → 前に読んだ段落は読まない（読み直すを選べば読む）
      * 比較表のひな形で 2 回 → 2 回目の抜き出しは 0 回
      * 設定 › 調査: 件数・すべて消す（止まった調査の続きに使う読めた段落は消さない）・文書を消すと記録も消える
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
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
from docvault import config, db, research  # noqa: E402
from docvault import research_reuse as reuse  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

FOLDER = "使い回しテスト"
SECTIONS = {
    "概要": "SkyEdge S-2 の概要: SkyEdge S-2 は工場の設備をつなぐ無線のゲートウェイで、2026 年 4 月に出荷を始めました。"
           "通信距離は屋内で 120 メートル、電源は PoE と AC アダプタの二通りです。主な納入先は製造業の工場で、"
           "既存の有線の設備に後付けで取り付けられることが評価されています。保守の窓口は品質保証部です。",
    "経緯": "SkyEdge S-2 の経緯: 2026 年 6 月に通信が途切れる不具合が見つかり、品質保証部が原因を調べました。"
           "7 月にファームウェア 2.3 を配布し、8 月には不具合の件数が半分になりました。9 月には出荷前の検査の"
           "手順を見直し、通信の試験を 30 分から 2 時間に延ばしました。経緯は月例の品質会議で報告しています。",
    "関係者": "SkyEdge S-2 の関係者: 開発は第二開発部、品質の確認は品質保証部、顧客への説明は営業企画部が受け持ちます。"
            "不具合の対応では、製造を委託している協力会社の検査担当も加わりました。週に一度、四つの部署で"
            "対応の進み具合を確かめる打ち合わせを開いています。議事録は共有フォルダに置いています。",
    "品質": "SkyEdge S-2 の品質: 10 月の出荷分では通信断の不具合が 3 件ありました。いずれも電波の弱い場所での"
           "発生で、ファームウェア 2.4 で再接続の待ち時間を短くして対策しました。品質保証部は 11 月から"
           "出荷前の全数検査に電波の弱い環境での試験を加えています。品質の数字は月ごとにまとめています。",
}
NEW_QUALITY = ("SkyEdge S-2 の品質: 12 月の出荷分では通信断の不具合が 1 件に減りました。原因は設置場所の金属の棚で、"
               "設置の手引きに金属の棚から離して置く注意を足しました。品質保証部は 1 月から設置の点検表に"
               "この項目を入れています。品質の数字は月ごとにまとめ、品質会議で報告しています。")


def doc_text(sections: dict) -> str:
    return "# SkyEdge S-2 の品質記録\n\n" + "\n\n".join(f"## {h}\n\n{t}" for h, t in sections.items()) + "\n"


class TestReuseParts(unittest.TestCase):
    def test_read_key_ignores_spacing_and_width(self):
        r = {"form": "overview", "theme": "SkyEdge S-2 の品質", "plan": {}}
        k = research.read_key(r, {"question": "不具合の原因は？", "title": "原因"})
        self.assertEqual(k, research.read_key(r, {"question": "不具合 の 原因は?", "title": "原因"}))
        self.assertEqual(k, research.read_key(dict(r, theme="ＳｋｙＥｄｇｅ　Ｓ－２の品質"),
                                              {"question": "「不具合の原因は」？", "title": "x"}))
        self.assertNotEqual(k, research.read_key(r, {"question": "不具合の対策は？", "title": "原因"}))   # 似た問いは別
        self.assertNotEqual(k, research.read_key(dict(r, theme="SkyEdge S-1 の品質"),
                                                 {"question": "不具合の原因は？", "title": "原因"}))
        self.assertNotEqual(k, research.read_key(dict(r, form="timeline"), {"question": "不具合の原因は？", "title": "原因"}))
        # 比較表: 対象と項目の組（並びは問わない）。項目が変われば別
        c = {"form": "compare", "theme": "比較", "plan": {"aspects": [{"title": "A"}, {"title": "B"}], "items": ["価格", "保証"]}}
        k = research.read_key(c, {"title": "A", "question": "Aの価格・保証は？"})
        c2 = dict(c, plan={"aspects": [{"title": "B"}, {"title": "A"}], "items": ["保証", "価格"]})
        self.assertEqual(k, research.read_key(c2, {"title": "B", "question": "Bの保証・価格は？"}))
        self.assertNotEqual(k, research.read_key(c, {"title": "A"}, ["価格"]))
        # 時系列: 対象と期間
        t = {"form": "timeline", "theme": "経緯", "plan": {"subject": "S-2", "period": {"from": "2026-01", "to": ""}}}
        k = research.read_key(t, {"question": "S-2 について、不具合はいつ何があったか？"})
        t2 = dict(t, plan={"subject": "S-2", "period": {"from": "2026-06", "to": ""}})
        self.assertNotEqual(k, research.read_key(t2, {"question": "S-2 について、不具合はいつ何があったか？"}))

    def test_rows_keep_no_paragraph_text(self):
        rows = reuse.clean_rows([{"i": 2, "claim": "主張", "quote": "引用", "text": "段落の本文", "extra": 1},
                                 "壊れた行", {"i": 1, "date": "9/10", "event": "出来事", "quote": "9/10 に出来事"}])
        self.assertEqual(rows, [{"claim": "主張", "quote": "引用"},
                                {"quote": "9/10 に出来事", "date": "9/10", "event": "出来事"}])

    def test_cut_or_failed_reads_are_not_remembered(self):
        saved = []
        orig = reuse.save
        reuse.save = lambda *a, **k: saved.append(a)
        try:
            m = research.Reuse.__new__(research.Reuse)
            m.rid, m.llm, m.model, m.reread, m.chunks, m.calls = "r1", "local:x", "x", False, 0, 0
            r = {"form": "overview", "theme": "t", "plan": {}}
            a = {"question": "q", "title": "t"}
            batch = [{"id": "c1", "text": "一", "doc_id": "d"}, {"id": "c2", "text": "二", "doc_id": "d"}]
            m.remember(r, a, batch, {"error": "読み取れませんでした", "rows": []})
            m.remember(r, a, batch, {"error": "", "partial": True, "rows": [{"i": 1, "claim": "c", "quote": "q"}]})
            self.assertEqual(saved, [])
            m.remember(r, a, batch, {"error": "", "partial": False, "rows": [{"i": 2, "claim": "c", "quote": "q"}],
                                     "missing": "m", "query": "q2"})
            per_chunk = saved[0][4]
            self.assertEqual([(c["id"], rows) for c, rows in per_chunk],
                             [("c1", []), ("c2", [{"i": 2, "claim": "c", "quote": "q"}])])   # 事実の無い段落も残す
        finally:
            reuse.save = orig


class TestReuseFlow(unittest.TestCase):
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
        cls.set_models("local-chat", "cloud-chat")
        cls.api("/api/samples", {})
        cls.wait_indexer()
        cls.doc = cls.upload("使い回しの記録.md", doc_text(SECTIONS))

    @classmethod
    def tearDownClass(cls):
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    def tearDown(self):
        research.RUNNER.wait_idle(30)

    # ------------------------------------------------------------ helpers
    @classmethod
    def api(cls, path, body=None):
        req = urllib.request.Request(cls.base + path, method="POST" if body is not None else "GET",
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                return json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            out = json.loads(e.read().decode("utf-8"))
            out["_status"] = e.code
            return out

    @classmethod
    def set_models(cls, local: str, cloud: str) -> None:
        cls.api("/api/config", {
            "profiles": {
                "local": {"provider": "openai", "base_url": cls.mock_base, "model": local, "embed_model": "local-embed"},
                "cloud": {"provider": "openai", "base_url": cls.mock_base, "model": cloud, "embed_model": "cloud-embed"},
            },
            "policy": {"public_ingest_profile": "cloud", "chat_mode": "auto"},
        })

    @classmethod
    def wait_indexer(cls):
        deadline = time.time() + 90
        while time.time() < deadline:
            st = cls.api("/api/status")["indexer"]
            if not st["current"] and not st["pending"]:
                return
            time.sleep(0.2)

    @classmethod
    def upload(cls, name, text) -> str:
        q = {"name": name, "sensitivity": "public", "folder": FOLDER}
        req = urllib.request.Request(cls.base + "/api/docs/upload?" + urllib.parse.urlencode(q),
                                     data=text.encode("utf-8"), method="POST")
        with _opener.open(req, timeout=30) as res:
            out = json.loads(res.read())
        cls.wait_indexer()
        return out["doc"]["id"]

    def wait_status(self, rid, statuses, timeout=90):
        deadline = time.time() + timeout
        d = {}
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses and not d["research"].get("job"):
                return d
            time.sleep(0.2)
        self.fail(f"調査が {statuses} になりません: {d.get('research', {}).get('status')}")

    def extracts(self, start: int) -> list[str]:
        """抜き出しの呼び出し（比較表・時系列を含む）の指示文。"""
        out = []
        for q in mock_llm.REQUESTS[start:]:
            text = json.dumps(q["body"], ensure_ascii=False)
            if "[TASK:research_extract" in text:
                out.append(q["body"]["messages"][-1]["content"])
        return out

    def writes(self, start: int) -> int:
        return sum(1 for q in mock_llm.REQUESTS[start:]
                   if any(f"[TASK:{t}]" in json.dumps(q["body"], ensure_ascii=False)
                          for t in ("research_section", "research_summary", "research_target", "research_compare_summary")))

    def template(self, builtin: str) -> dict:
        return {t["builtin"]: t for t in self.api("/api/research/templates")["templates"]}[builtin]

    def from_template(self, builtin: str, values: dict, **body) -> dict:
        r = self.api(f"/api/research/templates/{self.template(builtin)['id']}/use",
                     {"values": values, "depth": "shallow", **body})
        self.assertNotIn("error", r, r)
        self.assertEqual(r["research"]["status"], "plan")
        return r["research"]

    def folder_plan(self, **body) -> dict:
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質", "depth": "shallow",
                                       "scope": {"folders": [FOLDER]}, **body})
        self.assertNotIn("error", r, r)
        return self.wait_status(r["research"]["id"], ("plan",))["research"]

    def run_done(self, rid) -> dict:
        self.assertEqual(self.api(f"/api/research/{rid}/start", {})["research"]["status"], "queued")
        d = self.wait_status(rid, ("done", "failed", "stopped", "paused"))
        self.assertEqual(d["research"]["status"], "done", d["research"].get("error"))
        return d

    @staticmethod
    def facts(d) -> set:
        return {(f["claim"], f["quote"], f["doc_title"]) for f in d["facts"] if f["verified"]}

    # ------------------------------------------------------------ tests
    def test_1_same_template_twice_reads_nothing_again(self):
        r1 = self.from_template("customer", {"顧客": "北浜電機"}, depth="standard")
        start = len(mock_llm.REQUESTS)
        d1 = self.run_done(r1["id"])
        e1 = len(self.extracts(start))
        self.assertGreater(e1, 0)
        self.assertFalse(any(a.get("cut") for a in d1["research"]["plan"]["aspects"]))
        facts1 = self.facts(d1)
        self.assertTrue(facts1)
        self.assertGreater(self.api("/api/research/reads")["reads"]["count"], 0)

        r2 = self.from_template("customer", {"顧客": "北浜電機"}, depth="standard")
        est = self.api(f"/api/research/{r2['id']}/reuse")["reuse"]           # 計画の見込み（LLM 0 回）
        self.assertGreater(est["chunks"], 0)
        self.assertEqual(est["chunks"], est["total"])
        self.assertTrue(0 < est["calls"] < e1)                              # 見込みは最初の検索の分（追加の検索は含めない）
        self.assertFalse(est["reread"])
        start = len(mock_llm.REQUESTS)
        d2 = self.run_done(r2["id"])
        self.assertEqual(self.extracts(start), [])                          # 抜き出しは 0 回
        self.assertGreater(self.writes(start), 0)                           # 執筆の分だけ
        self.assertEqual(self.facts(d2), facts1)                            # 事実と引用は 1 回目と同じ
        r = d2["research"]
        self.assertEqual(r["calls"], d1["research"]["calls"] - e1)
        self.assertGreater(r["stats"]["reused"], est["chunks"])               # 追加の検索の段落も使い回す
        self.assertEqual(r["stats"]["reused_calls"], e1)
        self.assertEqual(r["stats"]["reused_facts"], len([f for f in d2["facts"] if f["verified"]]))
        line = [x["text"] for x in d2["log"] if x["stage"] == "使い回し" and x["text"].startswith("前に読んだ段落")]
        self.assertEqual(line, [f"前に読んだ段落 {r['stats']['reused']} 件は読み直さずに使いました（LLM {e1} 回分）"])
        used = [f["data"]["reuse"] for f in d2["facts"] if f["verified"]]
        self.assertTrue(all(u["research_id"] == r1["id"] and u["model"] for u in used))
        self.assertTrue(all(u["title"] == d1["research"]["title"] for u in used))     # 根拠の欄: どの調査で読んだか

    def test_2_changed_paragraph_is_read_again(self):
        r1 = self.folder_plan()
        start = len(mock_llm.REQUESTS)
        self.run_done(r1["id"])
        first = self.extracts(start)
        self.assertTrue(first)
        old = SECTIONS["品質"].split("。")[1]
        self.assertTrue(any(old in p for p in first))
        doc = self.upload("使い回しの記録.md", doc_text(dict(SECTIONS, 品質=NEW_QUALITY)))   # 新しい版
        self.assertNotEqual(doc, self.doc)
        self.assertNotIn("error", self.api(f"/api/docs/{self.doc}/delete", {}))             # 古い版を消す
        old_doc, type(self).doc = self.doc, doc
        n = db.one("SELECT COUNT(*) AS n FROM research_memo WHERE doc_id=?", (doc,))["n"]
        self.assertGreater(n, 0)                    # 変わっていない段落の記録は新しい版に付け替えて残す
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM research_memo WHERE doc_id=?", (old_doc,))["n"], 0)
        r2 = self.folder_plan()
        start = len(mock_llm.REQUESTS)
        d2 = self.run_done(r2["id"])
        again = self.extracts(start)
        self.assertTrue(again)
        for p in again:                                                     # 書き換えた段落だけを読む
            self.assertIn("12 月の出荷分では通信断の不具合が 1 件", p)
            self.assertNotIn("[2] （文書「", p)
            self.assertNotIn(old, p)
        self.assertGreater(d2["research"]["stats"]["reused"], 0)
        self.assertTrue(any("12 月の出荷分" in f["quote"] for f in d2["facts"] if f["verified"]))
        self.assertTrue(any(f["data"].get("reuse") for f in d2["facts"]))

    def test_3_other_llm_reads_everything(self):
        r0 = self.folder_plan()
        start = len(mock_llm.REQUESTS)
        self.run_done(r0["id"])                                             # 同じ LLM: 読み直さない
        self.assertEqual(self.extracts(start), [])
        self.set_models("local-chat-b", "cloud-chat-b")
        try:
            r = self.folder_plan()
            self.assertEqual(self.api(f"/api/research/{r['id']}/reuse")["reuse"]["chunks"], 0)
            start = len(mock_llm.REQUESTS)
            d = self.run_done(r["id"])
            prompts = self.extracts(start)
            n = len(d["research"]["plan"]["aspects"])
            self.assertEqual(len(prompts), n)                               # 観点ごとに 1 回（段落 4 件）
            self.assertTrue(all("[4] （文書「" in p for p in prompts))       # すべての段落を読み直す
            self.assertEqual(d["research"]["stats"]["reused"], 0)
        finally:
            self.set_models("local-chat", "cloud-chat")

    def test_4_wrong_fact_is_not_used_again(self):
        r1 = self.folder_plan()
        d1 = self.run_done(r1["id"])
        f = next(x for x in d1["facts"] if x["verified"] and "12 月の出荷分" in x["quote"])
        out = self.api(f"/api/research/{r1['id']}/facts/{f['id']}/wrong", {"by": "テスト"})
        self.assertNotIn("error", out, out)
        r2 = self.folder_plan()
        start = len(mock_llm.REQUESTS)
        d2 = self.run_done(r2["id"])
        self.assertEqual(self.extracts(start), [])
        same = [x for x in research.facts_of(r2["id"]) if x["quote"] == f["quote"]]
        self.assertTrue(same)
        self.assertTrue(all(x["wrong"] for x in same))                      # 台帳の誤りの印が付き、
        self.assertFalse([x for x in research.facts_of(r2["id"], wrong=False) if x["quote"] == f["quote"]])   # 使わない
        self.assertNotIn(f["claim"], d2["research"]["report"])

    def test_5_reread_reads_everything(self):
        r = self.folder_plan(reread=True)
        self.assertTrue(r["plan"].get("reread"))
        est = self.api(f"/api/research/{r['id']}/reuse")["reuse"]
        self.assertTrue(est["reread"])
        start = len(mock_llm.REQUESTS)
        d = self.run_done(r["id"])
        prompts = self.extracts(start)
        self.assertEqual(len(prompts), len(d["research"]["plan"]["aspects"]))
        self.assertTrue(all("[4] （文書「" in p for p in prompts))
        self.assertEqual(d["research"]["stats"]["reused"], 0)
        self.assertTrue(any("読み直します" in x["text"] for x in d["log"] if x["stage"] == "使い回し"))
        # 計画の画面で外す・付ける
        r2 = self.folder_plan()
        self.assertFalse(r2["plan"].get("reread"))
        out = self.api(f"/api/research/{r2['id']}/plan", {"reread": True})["research"]
        self.assertTrue(out["plan"]["reread"])
        out = self.api(f"/api/research/{r2['id']}/plan", {"reread": False})["research"]
        self.assertNotIn("reread", out["plan"])
        self.api(f"/api/research/{r2['id']}/stop", {})

    def test_6_rerun_reads_only_new_paragraphs(self):
        r = self.folder_plan()
        d = self.run_done(r["id"])
        a = d["research"]["plan"]["aspects"][0]
        start = len(mock_llm.REQUESTS)
        self.assertNotIn("error", self.api(f"/api/research/{r['id']}/aspects/{a['id']}/rerun", {}))
        d = self.wait_status(r["id"], ("done",))
        self.assertEqual(self.extracts(start), [])                          # 前に読んだ段落は読まない
        self.assertGreater(self.writes(start), 0)
        self.assertTrue(any(x["stage"] == "使い回し" for x in d["log"]))
        start = len(mock_llm.REQUESTS)
        out = self.api(f"/api/research/{r['id']}/aspects/{a['id']}/rerun", {"reread": True})
        self.assertNotIn("error", out)
        self.assertTrue(out["research"]["job"].get("reread"))
        self.wait_status(r["id"], ("done",))
        self.assertEqual(len(self.extracts(start)), 1)                      # 読み直すを選べば LLM で読む

    def test_7_compare_template_twice(self):
        values = {"製品A": "SkyEdge S-2", "製品B": "SkyEdge S-1"}
        r1 = self.from_template("compare", values)
        start = len(mock_llm.REQUESTS)
        d1 = self.run_done(r1["id"])
        self.assertTrue(self.extracts(start))
        r2 = self.from_template("compare", values)
        self.assertGreater(self.api(f"/api/research/{r2['id']}/reuse")["reuse"]["chunks"], 0)
        start = len(mock_llm.REQUESTS)
        d2 = self.run_done(r2["id"])
        self.assertEqual(self.extracts(start), [])
        cells = lambda d: {(f["data"].get("target"), f["data"].get("item"), f["data"].get("value"))   # noqa: E731
                           for f in d["facts"] if f["verified"]}
        self.assertEqual(cells(d2), cells(d1))
        table = lambda d: next(x["text"] for x in d["research"]["body"]["sections"] if x["kind"] == "table")  # noqa: E731
        self.assertEqual(table(d2), table(d1))

    def test_8_settings_count_clear_and_doc_delete(self):
        st = self.api("/api/research/reads")["reads"]
        self.assertGreater(st["count"], 0)
        self.assertGreater(st["docs"], 1)
        mine = lambda: db.one("SELECT COUNT(*) AS n FROM research_memo WHERE doc_id=?", (self.doc,))["n"]   # noqa: E731
        self.assertGreater(mine(), 0)
        self.assertNotIn("error", self.api(f"/api/docs/{self.doc}/delete", {}))
        self.assertEqual(mine(), 0)                                         # 文書を消したら、その文書の記録も消す
        reads = db.one("SELECT COUNT(*) AS n FROM research_reads")["n"]
        out = self.api("/api/research/reads/clear", {})
        self.assertGreater(out["cleared"], 0)
        self.assertEqual(out["reads"]["count"], 0)
        self.assertEqual(db.one("SELECT COUNT(*) AS n FROM research_reads")["n"], reads)   # 続きからの記録は残す


if __name__ == "__main__":
    unittest.main()

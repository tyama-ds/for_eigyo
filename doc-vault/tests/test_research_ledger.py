"""事実の台帳（v0.20.0・第 4 段 4-2。research_ledger.py）のテスト。LLM は使わない（台帳の操作で LLM 0 回）。

  - 部品: 同じ事実の鍵（空白・句読点・全角半角の違いは無視。段落の切り方が変わっても同じ。近い引用は本文の言葉）
  - 移し替え: v0.19 までの事実の印（誤り・人が確かめた）を台帳へ移し、ほかの調査の同じ事実にも誤りを写す
  - 通し（モック LLM + 実 HTTP サーバー。同じテーマの調査 A と B）:
      * A で誤り → B の文に印と帯。B の書き直しでも使わない。B の画面に「ほかの調査で〇〇が誤りと印」と A の主張
      * B で「この調査では誤りではない」→ B だけ外れる。取り消すと戻る
      * A（か B）で外す → どの調査でも外れる
      * A で人が確かめた → B では落ちた事実に「ほかの調査で〇〇が確かめた」。自動では使わない
      * 文書が差し替わり引用が本文から消えた → 使っているすべての報告書に「元の文書が変わった」
      * 台帳を言葉・印・フォルダ・文書で探せる。事実から、使っている報告書の文へたどれる
      * 依頼の画面: 範囲の文書にある、ほかの調査で確かめた事実の数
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
from docvault import research_ledger as ledger  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
THEME = "SkyEdge S-2 の品質問題"


class TestKeys(unittest.TestCase):
    def test_same_fact_ignores_spaces_punct_width(self):
        a = {"doc_id": "d1", "quote": "仙台工場で、熱処理炉を 2025年に更新した。", "claim": "x"}
        b = {"doc_id": "d1", "quote": "仙台工場で熱処理炉を２０２５年に更新した", "claim": "別の言い方"}
        c = {"doc_id": "d1", "quote": "「仙台工場で 熱処理炉を2025年に更新した」", "claim": "y", "chunk_id": "other"}
        self.assertEqual(ledger.key_of(a), ledger.key_of(b))
        self.assertEqual(ledger.key_of(a), ledger.key_of(c))          # 段落（chunk）が違っても同じ文書なら同じ
        self.assertNotEqual(ledger.key_of(a), ledger.key_of(dict(a, doc_id="d2")))      # 文書が違えば別
        self.assertNotEqual(ledger.key_of(a), ledger.key_of(dict(a, quote="仙台工場で熱処理炉を2026年に更新した")))
        # 近い引用: 本文の言葉（span）で鍵を作る（LLM の言葉が少し違っても、本文の同じ所なら同じ事実）
        near = {"doc_id": "d1", "quote": "仙台の工場で熱処理炉を2025年に更新", "claim": "z",
                "data": json.dumps({"near": {"span": "仙台工場で、熱処理炉を2025年に更新した。", "llm": "…"}})}
        self.assertEqual(ledger.key_of(near), ledger.key_of(a))
        # 引用が無ければ主張で
        self.assertNotEqual(ledger.key_of({"doc_id": "d1", "quote": "", "claim": "甲"}),
                            ledger.key_of({"doc_id": "d1", "quote": "", "claim": "乙"}))


class TestLedgerFlow(unittest.TestCase):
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
        cls.wait_indexer()
        cls.a = cls.run_report(THEME)
        cls.b = cls.run_report(THEME)

    @classmethod
    def tearDownClass(cls):
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

    @classmethod
    def api(cls, path, body=None, *, method=None, raw=False):
        req = urllib.request.Request(cls.base + path, method=method or ("POST" if body is not None else "GET"),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                data = res.read()
                return data if raw else json.loads(data.decode("utf-8"))
        except urllib.error.HTTPError as e:
            out = json.loads(e.read().decode("utf-8"))
            out["_status"] = e.code
            return out

    @classmethod
    def wait_indexer(cls):
        deadline = time.time() + 90
        while time.time() < deadline:
            st = cls.api("/api/status")["indexer"]
            if not st["current"] and not st["pending"]:
                return
            time.sleep(0.2)

    @classmethod
    def run_report(cls, theme: str) -> dict:
        r = cls.api("/api/research", {"theme": theme, "depth": "shallow", "auto_start": True})
        rid = r["research"]["id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            d = cls.api(f"/api/research/{rid}")
            if d["research"]["status"] == "plan":
                cls.api(f"/api/research/{rid}/start", {})
            if d["research"]["status"] in ("done", "failed", "stopped") and not d["research"].get("job"):
                assert d["research"]["status"] == "done", d["research"].get("error")
                return d
            time.sleep(0.2)
        raise AssertionError("調査が終わりません")

    @classmethod
    def upload(cls, name, text, folder):
        req = urllib.request.Request(cls.base + "/api/docs/upload?" + urllib.parse.urlencode(
            {"name": name, "sensitivity": "public", "folder": folder}), data=text.encode("utf-8"), method="POST")
        with _opener.open(req, timeout=30) as res:
            out = json.loads(res.read())
        cls.wait_indexer()
        return out["doc"]["id"]

    def detail(self, rid):
        return self.api(f"/api/research/{rid}")

    def shared(self, *, verified: bool):
        """A と B の両方にある同じ事実（台帳の鍵）: (A の事実, B の事実)。"""
        da, db_ = self.detail(self.a["research"]["id"]), self.detail(self.b["research"]["id"])
        fb = {}
        for f in db_["facts"]:
            fb.setdefault(f["ledger"]["key"], f)
        for f in da["facts"]:
            g = fb.get(f["ledger"]["key"])
            if g and f["verified"] == verified and g["verified"] == verified and not f["excluded"] \
                    and not f["adopted"] and not f["wrong"]:
                if verified and not self.used_in_text(db_, g["id"]):
                    continue
                return f, g
        self.fail("A と B に同じ事実が見つかりません")

    @staticmethod
    def used_in_text(d, fid) -> bool:
        return any(fid in s["facts"] for x in d["research"]["body"]["sections"] for s in x.get("sents") or [])

    # ------------------------------------------------------------ tests
    def test_01_same_theme_shares_ledger_keys(self):
        da, db_ = self.detail(self.a["research"]["id"]), self.detail(self.b["research"]["id"])
        ka = {f["ledger"]["key"] for f in da["facts"]}
        kb = {f["ledger"]["key"] for f in db_["facts"]}
        self.assertTrue(all(ka) and all(kb))
        self.assertTrue(ka & kb)
        f = next(f for f in da["facts"] if f["ledger"]["key"] in kb)
        self.assertGreaterEqual(f["ledger"]["uses"], 2)
        self.assertEqual(da["research"]["ledger"]["wrong_elsewhere"], 0)
        self.assertEqual(da["research"]["ledger"]["changed"], [])

    def test_02_wrong_propagates_and_keep_and_clear_everywhere(self):
        ra, rb = self.a["research"]["id"], self.b["research"]["id"]
        fa, fb = self.shared(verified=True)
        n_req = len(mock_llm.REQUESTS)
        out = self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"by": "佐藤"})
        self.assertNotIn("error", out, out)
        self.assertEqual(len(mock_llm.REQUESTS), n_req)                  # LLM 0 回
        self.assertTrue(any("ほかの調査" in x["text"] and "伝わります" in x["text"] for x in out["log"]))
        # B: 文に印・節に帯。ほかの調査で佐藤が誤りと印（日時）と、元の調査の主張
        d = self.detail(rb)
        g = next(f for f in d["facts"] if f["id"] == fb["id"])
        self.assertTrue(g["wrong"])
        self.assertEqual(g["wrong_by"], "佐藤")
        w = g["ledger"]["wrong"]
        self.assertEqual((w["by"], w["from"], w["skipped"]), ("佐藤", ra, False))
        self.assertEqual(w["title"], self.a["research"]["title"])
        self.assertEqual(w["claim"], fa["claim"])
        self.assertGreater(w["at"], 0)
        self.assertTrue(any(s["wrong"] and fb["id"] in s["facts"]
                            for x in d["research"]["body"]["sections"] for s in x.get("sents") or []))
        self.assertTrue(any(fb["id"] in (x.get("trust") or {}).get("wrong_ids", [])
                            for x in d["research"]["body"]["sections"]))
        self.assertGreaterEqual(d["research"]["ledger"]["wrong_elsewhere"], 1)
        # B の書き直しの材料にも入らない
        self.assertNotIn(fb["id"], {f["id"] for f in research.facts_of(rb, wrong=False)})
        # A の画面では、自分で付けた印なので「ほかの調査で」は出さない
        da = self.detail(ra)
        self.assertNotIn("wrong", next(f for f in da["facts"] if f["id"] == fa["id"])["ledger"])
        # 根拠の欄（B）にも、ほかの調査の印
        sec = next(x for x in d["research"]["body"]["sections"]
                   if any(fb["id"] in s["facts"] for s in x.get("sents") or []))
        si = next(i for i, s in enumerate(sec["sents"]) if fb["id"] in s["facts"])
        tr = self.api(f"/api/research/{rb}/trace?" + urllib.parse.urlencode({"section": sec["key"], "sentence": si}))
        card = next(f for f in tr["facts"] if f["ledger"]["key"] == fb["ledger"]["key"])
        self.assertEqual(card["ledger"]["wrong"]["by"], "佐藤")

        # A の調査には「この調査では誤りではない」は使えない（自分の印は「誤りを外す」）
        self.assertEqual(self.api(f"/api/research/{ra}/facts/{fa['id']}/keep", {})["_status"], 400)
        # B で「この調査では誤りではない」→ B だけ外れる（A は誤りのまま）
        out = self.api(f"/api/research/{rb}/facts/{fb['id']}/keep", {"by": "鈴木"})
        self.assertNotIn("error", out, out)
        g = next(f for f in out["facts"] if f["id"] == fb["id"])
        self.assertFalse(g["wrong"])
        self.assertTrue(g["ledger"]["wrong"]["skipped"])
        self.assertEqual(g["ledger"]["wrong"]["skip_by"], "鈴木")
        self.assertIn(fb["id"], {f["id"] for f in research.facts_of(rb, wrong=False)})
        self.assertTrue(next(f for f in self.detail(ra)["facts"] if f["id"] == fa["id"])["wrong"])
        # 取り消すと、また伝わる
        out = self.api(f"/api/research/{rb}/facts/{fb['id']}/keep", {"undo": True})
        self.assertTrue(next(f for f in out["facts"] if f["id"] == fb["id"])["wrong"])

        # B から外す → A でも外れる（印は台帳の事実に付いている）
        out = self.api(f"/api/research/{rb}/facts/{fb['id']}/wrong", {"undo": True, "by": "鈴木"})
        self.assertFalse(next(f for f in out["facts"] if f["id"] == fb["id"])["wrong"])
        self.assertFalse(next(f for f in self.detail(ra)["facts"] if f["id"] == fa["id"])["wrong"])
        self.assertFalse(ledger.is_wrong(fa["ledger"]["key"]))
        # A で付け直して A で外しても、B から外れる
        self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"by": "佐藤"})
        self.assertTrue(next(f for f in self.detail(rb)["facts"] if f["id"] == fb["id"])["wrong"])
        self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"undo": True})
        self.assertFalse(next(f for f in self.detail(rb)["facts"] if f["id"] == fb["id"])["wrong"])

    def test_03_new_research_does_not_use_wrong_fact(self):
        """誤りの印の後に始めた調査は、同じ事実を見つけても誤りのまま（材料に入れない）。"""
        ra = self.a["research"]["id"]
        fa, _ = self.shared(verified=True)
        self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"by": "佐藤"})
        try:
            c = self.run_report(THEME)
            rc = c["research"]["id"]
            same = [f for f in research.facts_of(rc, verified=None, excluded=None)
                    if f["ledger"] == fa["ledger"]["key"]]
            self.assertTrue(same)
            self.assertTrue(all(f["wrong"] for f in same))
            self.assertFalse(any(f["ledger"] == fa["ledger"]["key"] for f in research.facts_of(rc, wrong=False)))
            used = {i for x in c["research"]["body"]["sections"] for s in x.get("sents") or [] for i in s["facts"]}
            self.assertFalse(used & {f["id"] for f in same})               # 書いた文は誤りの事実を使わない
        finally:
            self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"undo": True})

    def test_04_checked_is_a_candidate_elsewhere_not_auto(self):
        ra, rb = self.a["research"]["id"], self.b["research"]["id"]
        fa, fb = self.shared(verified=False)
        out = self.api(f"/api/research/{ra}/facts/{fa['id']}/adopt", {"by": "山田"})
        self.assertNotIn("error", out, out)
        d = self.detail(rb)
        g = next(f for f in d["facts"] if f["id"] == fb["id"])
        self.assertFalse(g["verified"])                                    # 自動では使わない
        self.assertFalse(g["adopted"])
        c = g["ledger"]["checked"]
        self.assertEqual((c["by"], c["from"], c["title"]), ("山田", ra, self.a["research"]["title"]))
        self.assertGreaterEqual(d["research"]["ledger"]["checked_elsewhere"], 1)
        self.assertNotIn(fb["id"], {f["id"] for f in research.facts_of(rb)})
        # A の画面には「ほかの調査で」を出さない
        self.assertNotIn("checked", next(f for f in self.detail(ra)["facts"] if f["id"] == fa["id"])["ledger"])
        # B で使うと、B の事実になる（ログに、ほかの調査で確かめた事実と残る）
        out = self.api(f"/api/research/{rb}/facts/{fb['id']}/adopt", {"by": "鈴木"})
        self.assertTrue(next(f for f in out["facts"] if f["id"] == fb["id"])["adopted"])
        self.assertTrue(any("ほかの調査で 山田 が確かめた" in x["text"] for x in out["log"]))
        # A で取り消しても、B が確かめているので台帳の印は B（鈴木）になる
        self.api(f"/api/research/{ra}/facts/{fa['id']}/adopt", {"undo": True})
        m = ledger.mark(fa["ledger"]["key"])
        self.assertEqual((m["checked_by"], m["checked_from"]), ("鈴木", rb))
        da = self.detail(ra)
        self.assertEqual(next(f for f in da["facts"] if f["id"] == fa["id"])["ledger"]["checked"]["by"], "鈴木")
        self.api(f"/api/research/{rb}/facts/{fb['id']}/adopt", {"undo": True})
        self.assertFalse(ledger.mark(fa["ledger"]["key"]).get("checked_at"))

    def test_05_search_and_detail(self):
        ra = self.a["research"]["id"]
        fa, fb = self.shared(verified=True)
        n_req = len(mock_llm.REQUESTS)
        allf = self.api("/api/facts")
        self.assertGreater(allf["total"], 3)
        self.assertEqual(allf["total"], allf["all"])
        row = next(x for x in allf["facts"] if x["key"] == fa["ledger"]["key"])
        self.assertEqual({u["research_id"] for u in row["uses"]} >= {ra, self.b["research"]["id"]}, True)
        self.assertTrue(row["doc"]["title"])
        self.assertTrue(row["quote"])
        # 言葉で（主張の一部・空白や全角半角の違いは無視）
        word = fa["claim"][2:8]
        hit = self.api("/api/facts?" + urllib.parse.urlencode({"q": word}))
        self.assertIn(fa["ledger"]["key"], {x["key"] for x in hit["facts"]})
        self.assertLess(self.api("/api/facts?q=" + urllib.parse.quote("存在しない言葉ぜったい"))["total"], 1)
        # 印で
        self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"by": "佐藤"})
        try:
            w = self.api("/api/facts?mark=wrong")
            self.assertEqual([x["key"] for x in w["facts"]], [fa["ledger"]["key"]])
            self.assertEqual(w["facts"][0]["marks"]["wrong"]["by"], "佐藤")
            self.assertEqual(w["counts"]["wrong"], 1)
            both = self.api("/api/facts?" + urllib.parse.urlencode({"mark": "wrong", "q": word}))
            self.assertEqual(both["total"], 1)
            self.assertEqual(self.api("/api/facts?" + urllib.parse.urlencode(
                {"mark": "wrong", "q": "存在しない言葉ぜったい"}))["total"], 0)
        finally:
            self.api(f"/api/research/{ra}/facts/{fa['id']}/wrong", {"undo": True})
        self.assertGreater(self.api("/api/facts?mark=dropped")["total"], 0)
        self.assertGreaterEqual(self.api("/api/facts?mark=checked")["total"], 0)
        # フォルダ・文書で
        folder = row["doc"]["folder"]
        if folder:
            self.assertIn(fa["ledger"]["key"],
                          {x["key"] for x in self.api("/api/facts?" + urllib.parse.urlencode(
                              {"folder": folder, "limit": 200}))["facts"]})
        by_doc = self.api("/api/facts?" + urllib.parse.urlencode({"doc": fa["doc_id"], "limit": 200}))
        self.assertTrue(by_doc["facts"])
        self.assertTrue(all(x["doc"]["id"] == fa["doc_id"] for x in by_doc["facts"]))
        self.assertIn(fa["doc_id"], {d["id"] for d in allf["docs"]})
        # 調査で
        only_a = self.api("/api/facts?" + urllib.parse.urlencode({"research": ra, "limit": 200}))
        self.assertTrue(all(any(u["research_id"] == ra for u in x["uses"]) for x in only_a["facts"]))
        # 1 つの事実: 使っている報告書と、その文（押すとその文へ）
        one = self.api(f"/api/facts/{fa['ledger']['key']}")["fact"]
        self.assertEqual(one["key"], fa["ledger"]["key"])
        self.assertTrue(one["place"]["around"]["found"])
        ua = next(u for u in one["uses"] if u["research_id"] == ra)
        self.assertTrue(ua["sentences"])
        s = ua["sentences"][0]
        self.assertIn("key", s)
        tr = self.api(f"/api/research/{ra}/trace?" + urllib.parse.urlencode({"section": s["key"], "sentence": s["si"]}))
        self.assertIn(fa["ledger"]["key"], {f["ledger"]["key"] for f in tr["facts"]})
        self.assertEqual(self.api("/api/facts/knope")["_status"], 404)
        self.assertEqual(len(mock_llm.REQUESTS), n_req)                  # 台帳は LLM を使わない
        # 依頼の画面: 範囲の文書にある、ほかの調査で確かめた事実の数
        cnt = self.api("/api/facts/scope", {"scope": {}})
        self.assertGreater(cnt["facts"], 0)
        self.assertGreaterEqual(cnt["researches"], 2)
        none = self.api("/api/facts/scope", {"scope": {"folders": ["存在しないフォルダ"]}})
        self.assertEqual(none["facts"], 0)
        sc = self.api("/api/facts?" + urllib.parse.urlencode({"scope": json.dumps({"doc_ids": [fa["doc_id"]]})}))
        self.assertTrue(sc["facts"])
        self.assertTrue(all(x["doc"]["id"] == fa["doc_id"] for x in sc["facts"]))

    def test_06_replaced_document_marks_all_reports(self):
        """文書が差し替わり（同じフォルダ・同じファイル名の新しい文書）、新しい本文に引用が無い → 両方の報告書に印。"""
        ra, rb = self.a["research"]["id"], self.b["research"]["id"]
        fa, fb = self.shared(verified=True)
        doc = db.get_doc(fa["doc_id"])
        text = "\n".join(c["text"] for c in db.doc_chunks(doc["id"]))
        self.assertTrue(research.quote_in(fa["quote"], text))
        # 引用の文を消した新しい版（ほかの文は残す）
        lines = [ln for ln in text.split("\n") if not research.quote_in(fa["quote"], ln)]
        new_text = "\n".join(lines) + "\n\n（改訂版。この版で一部の記述を見直しました）\n"
        self.assertFalse(research.quote_in(fa["quote"], new_text))
        new_id = self.upload(doc["filename"], new_text, doc["folder"])
        self.assertNotEqual(new_id, doc["id"])
        for rid, fid in ((ra, fa["id"]), (rb, fb["id"])):
            d = self.detail(rid)
            f = next(f for f in d["facts"] if f["id"] == fid)
            self.assertEqual(f["ledger"]["changed"]["doc"], new_id, rid)
            self.assertTrue(f["ledger"]["changed"]["title"])
            self.assertIn(fa["ledger"]["key"], {x["key"] for x in d["research"]["ledger"]["changed"]})
        ch = self.api("/api/facts?mark=changed&limit=200")
        self.assertIn(fa["ledger"]["key"], {x["key"] for x in ch["facts"]})
        # 引用が残っている事実には付けない（同じ文書のほかの事実）
        other = [f for f in self.detail(ra)["facts"] if f["doc_id"] == doc["id"] and f["verified"]
                 and research.quote_in(f["quote"], new_text)]
        for f in other:
            self.assertNotIn("changed", f["ledger"])
        # 新しい版にも同じ文が戻ったら、印は外れる
        self.upload(doc["filename"], text + "\n（第 3 版）\n", doc["folder"])
        f = next(f for f in self.detail(ra)["facts"] if f["id"] == fa["id"])
        self.assertNotIn("changed", f["ledger"])


class TestMigration(unittest.TestCase):
    """v0.19 までの DB: 事実に付いた印を台帳へ移し、誤りをほかの調査の同じ事実にも写す。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        db.set_data_dir(Path(self.tmp.name) / "data")

    def tearDown(self):
        db.close()
        self.tmp.cleanup()

    def test_migrate_moves_marks(self):
        t = time.time()
        for rid in ("ra", "rb"):
            db.write("INSERT INTO research(id,title,theme,created_at,updated_at) VALUES(?,?,?,?,?)",
                     (rid, f"調査 {rid}", "テーマ", t, t))
        rows = [("f1", "ra", "仙台工場で炉を更新した。", 1, 1, "佐藤", 0, ""),
                ("f2", "rb", "仙台工場で、炉を 更新した", 1, 0, "", 0, ""),          # 同じ事実（句読点・空白違い）
                ("f3", "ra", "費用は3億円だった。", 0, 0, "", t, "山田"),             # 人が確かめた
                ("f4", "rb", "費用は３億円だった", 0, 0, "", 0, "")]
        for fid, rid, quote, verified, wrong, wby, cat, cby in rows:
            db.write("INSERT INTO research_facts(id,research_id,aspect,claim,quote,chunk_id,doc_id,verified,wrong,"
                     "wrong_by,wrong_at,checked_at,checked_by,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (fid, rid, "a1", "主張" + fid, quote, "c-" + rid, "d1", verified or bool(cat), wrong, wby,
                      t if wrong else 0, cat, cby, t))
        self.assertTrue(ledger.migrate())
        self.assertFalse(ledger.migrate())                     # 一度だけ
        keys = {r["id"]: r["ledger"] for r in db.query("SELECT id, ledger FROM research_facts")}
        self.assertEqual(keys["f1"], keys["f2"])
        self.assertEqual(keys["f3"], keys["f4"])
        m = ledger.mark(keys["f1"])
        self.assertEqual((m["wrong"], m["wrong_by"], m["wrong_from"], m["wrong_claim"]), (1, "佐藤", "ra", "主張f1"))
        f2 = db.one("SELECT wrong, wrong_by FROM research_facts WHERE id='f2'")
        self.assertEqual((f2["wrong"], f2["wrong_by"]), (1, "佐藤"))         # ほかの調査の同じ事実にも
        m3 = ledger.mark(keys["f3"])
        self.assertEqual((m3["checked_by"], m3["checked_from"]), ("山田", "ra"))
        self.assertEqual(db.one("SELECT verified FROM research_facts WHERE id='f4'")["verified"], 0)   # 自動では使わない
        # 後から入った鍵の無い事実にも鍵を付け、誤りを写す
        db.write("INSERT INTO research_facts(id,research_id,aspect,claim,quote,chunk_id,doc_id,created_at) "
                 "VALUES('f5','rb','a1','x','仙台工場で炉を更新した','c9','d1',?)", (t,))
        ledger.ready()
        f5 = db.one("SELECT ledger, wrong FROM research_facts WHERE id='f5'")
        self.assertEqual((f5["ledger"], f5["wrong"]), (keys["f1"], 1))


if __name__ == "__main__":
    unittest.main()

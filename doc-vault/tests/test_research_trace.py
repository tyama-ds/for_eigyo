"""報告書の根拠マップと人の確かめ（v0.18.0。research_trace.py）のテスト。

  - 部品: 事実の番号 {F3} の読み取りと消去・文の印（出典番号や〔出典なし〕が変わっても同じ）・文を囲む印・
    事実の番号の付け直し・誤りの文を除く・Word の脚注
  - 通し（モック LLM + 実 HTTP サーバー）:
      * 終わった報告書のすべての文で、文の事実の番号が本当の事実を指す（その事実の出典は文の出典番号にある）
      * 文・表のマス・節から、事実・引用・文書の場所をたどれる（LLM 0 回）
      * [使う]・[誤り] が、誰が・いつを残す。取り消せる。使った事実は出典の一覧に入り、次の書き直しの材料になる
      * 誤りの事実を除いた書き直しの後は、誤りの事実を使わない（材料にも入れない）
      * Word・Excel・Markdown の書き出しで、人が確かめた事実・誤りの事実を脚注（注）にする
      * LLM が番号を付けないときは、出典番号から事実を選ぶ（how="ref"）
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
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research  # noqa: E402
from docvault import research_trace as trace  # noqa: E402
from docvault.docx_writer import Docx  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
REF = re.compile(r"\[([SW]\d+)\]")


class TestParts(unittest.TestCase):
    def test_take_links_strips_numbers(self):
        fn = trace.FactNums()
        a, b, c = fn.num("fa"), fn.num("fb"), fn.num(["fc", "fd"])
        self.assertEqual((a, b, c), (1, 2, 3))
        text = ("仙台工場で炉を更新した。[S1]{F1}{F2} 費用は 3 億円 [S2][F3]。\n"
                "- 会議で対策を決めた。[S3]（F2, F3）\n| 表 | の行 {F1} |\n出典の無い文です。")
        body, links = trace.take_links(text, fn)
        self.assertNotIn("F1", body)
        self.assertNotIn("F3", body)
        self.assertEqual(body.split("\n")[1], "- 会議で対策を決めた。[S3]")
        self.assertEqual(body.split("\n")[2], "| 表 | の行 |")
        self.assertEqual(links[trace.sig("仙台工場で炉を更新した。[S1]")], ["fa", "fb"])
        self.assertEqual(links[trace.sig("費用は 3 億円 [S2]。")], ["fc", "fd"])
        self.assertEqual(links[trace.sig("会議で対策を決めた。")], ["fb", "fc", "fd"])
        self.assertNotIn(trace.sig("出典の無い文です。"), links)
        # 文の印は、出典番号の振り直し・〔出典なし〕・〔食い違い〕・空白で変わらない
        self.assertEqual(trace.sig("炉を更新した。[S1]"), trace.sig("〔食い違い〕炉を 更新した。[S7][W2]〔出典なし〕"))
        self.assertNotEqual(trace.sig("炉を更新した。"), trace.sig("炉を新設した。"))

    def test_split_with_nums_and_without_wrong(self):
        text = "要点その一です。[S1] 要点その二です。[S2]\n## 見出し\n- 箇条の文 [S3]\n"
        sents, marked = trace.split(text)
        self.assertEqual(sents, ["要点その一です。[S1]", "要点その二です。[S2]", "箇条の文 [S3]"])
        self.assertEqual(re.sub("[-]|\\d(?=)", "", marked), text)
        self.assertIn("- 2箇条の文 [S3]", marked)
        links = {trace.sig(sents[0]): ["x1"], trace.sig(sents[2]): ["x2", "x3"]}
        fn = trace.FactNums()
        self.assertEqual(trace.with_nums(text, links, fn),
                         "要点その一です。[S1]{F1} 要点その二です。[S2]\n## 見出し\n- 箇条の文 [S3]{F2}{F3}\n")
        a = {"marked": marked, "sents": [{"wrong": False}, {"wrong": True}, {"wrong": True}]}
        self.assertEqual(trace.without_wrong({"text": text}, a), "要点その一です。[S1]\n## 見出し")

    def test_guess_by_ref_and_overlap(self):
        pool = [{"id": "f1", "chunk_id": "c1", "claim": "仙台工場の熱処理炉を更新した"},
                {"id": "f2", "chunk_id": "c1", "claim": "更新の費用は 3 億円だった"},
                {"id": "f3", "chunk_id": "c2", "claim": "別の段落の事実"}]
        key = lambda f: f["chunk_id"]       # noqa: E731
        self.assertEqual(trace.guess("仙台工場の熱処理炉を更新した。[S1]", {"S1": "c1"}, pool, key, set()), ["f1"])
        self.assertEqual(trace.guess("まったく違う文。[S2]", {"S2": "c2"}, pool, key, set()), ["f3"])   # 1 件は選ぶ
        self.assertEqual(trace.guess("出典の無い文。", {"S1": "c1"}, pool, key, set()), [])

    def test_docx_footnotes(self):
        doc = Docx(title="t")
        mark = doc.footnote("人が確かめた事実: 「炉を更新した」")
        doc.markdown(f"炉を更新した。[S1]{mark}\n| a | b |\n|---|---|\n| 値 {doc.footnote('誤りの印')} | x |")
        with zipfile.ZipFile(io.BytesIO(doc.save())) as z:
            names = z.namelist()
            body = z.read("word/document.xml").decode()
            notes = z.read("word/footnotes.xml").decode()
            ct = z.read("[Content_Types].xml").decode()
            rels = z.read("word/_rels/document.xml.rels").decode()
        self.assertIn("word/footnotes.xml", names)
        self.assertEqual(body.count("<w:footnoteReference "), 2)
        self.assertIn('w:id="1"', body)
        self.assertIn("人が確かめた事実", notes)
        self.assertIn("誤りの印", notes)
        self.assertIn("footnotes+xml", ct)
        self.assertIn("footnotes.xml", rels)
        self.assertNotIn("⟦fn", body)
        with zipfile.ZipFile(io.BytesIO(Docx().save())) as z:      # 脚注が無ければ部品も作らない
            self.assertNotIn("word/footnotes.xml", z.namelist())


class TestTraceFlow(unittest.TestCase):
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
        mock_llm.FACT_NUMS[0] = True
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

    def run_report(self, theme: str, form: str = "overview") -> dict:
        r = self.api("/api/research", {"theme": theme, "form": form, "depth": "shallow", "auto_start": True})
        self.assertNotIn("error", r, r)
        rid = r["research"]["id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in ("plan",):
                self.api(f"/api/research/{rid}/start", {})
            if d["research"]["status"] in ("done", "failed", "stopped") and not d["research"].get("job"):
                self.assertEqual(d["research"]["status"], "done", d["research"].get("error"))
                return d
            time.sleep(0.2)
        self.fail("調査が終わりません")

    def wait_section(self, rid, key, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            x = next(x for x in d["research"]["body"]["sections"] if x["key"] == key)
            if not x.get("busy"):
                return d, x
            time.sleep(0.1)
        self.fail("書き直しが終わりません")

    def trace(self, rid, key, **q) -> dict:
        qs = urllib.parse.urlencode({"section": key, **q})
        return self.api(f"/api/research/{rid}/trace?{qs}")

    def assert_sentences_point_to_facts(self, d: dict, *, how: str = "llm") -> int:
        """すべての文の事実が本当の事実で、その事実の出典番号が文の出典番号にある。数えた文の数を返す。"""
        r = d["research"]
        fact_ids = {f["id"] for f in d["facts"]}
        ref_of = {s.get("key") or s["chunk_id"]: s["ref"] for s in r["sources"]}
        key_of = lambda f: f"web:{f['doc_id']}" if f["origin"] == "web" else f["chunk_id"]   # noqa: E731
        by_id = {f["id"]: f for f in d["facts"]}
        n = 0
        for x in r["body"]["sections"]:
            self.assertNotIn("{F", x["text"], x["key"])                  # 事実の番号は本文に残さない
            self.assertNotIn("links", x)                                 # 画面には文ごとの sents で返す
            if x["kind"] not in trace.TEXT_KINDS:
                continue
            sents, _ = trace.split(x["text"])
            self.assertEqual(len(sents), len(x["sents"]), x["key"])
            self.assertIn("", x["marked"])
            for s, info in zip(sents, x["sents"]):
                refs = set(REF.findall(s))
                if not refs:
                    continue
                n += 1
                self.assertTrue(info["facts"], (x["key"], s))
                self.assertEqual(info["how"], how, (x["key"], s))
                for fid in info["facts"]:
                    self.assertIn(fid, fact_ids)
                    self.assertIn(ref_of.get(key_of(by_id[fid])), refs, (x["key"], s, by_id[fid]["claim"]))
        return n

    # ------------------------------------------------------------ tests
    def test_01_overview_sentences_trace_adopt_wrong_rewrite_export(self):
        before = len(mock_llm.REQUESTS)
        d = self.run_report("SkyEdge S-2 の品質問題")
        r = d["research"]
        rid = r["id"]
        self.assertGreater(self.assert_sentences_point_to_facts(d), 4)
        stored = research.get(rid)["body"]["sections"]
        self.assertTrue(all(x.get("links") for x in stored if x["kind"] in ("summary", "aspect")
                            and REF.search(x["text"])))
        # 要旨の文も、節の文から事実の番号を引き継ぐ（要旨の LLM に番号付きの節を渡した）
        summary_prompt = next(q for q in mock_llm.REQUESTS[before:]
                              if "[TASK:research_summary]" in json.dumps(q["body"], ensure_ascii=False))
        self.assertIn("{F", json.dumps(summary_prompt["body"], ensure_ascii=False))
        # 節ごとの確かさ
        a1 = next(x for x in r["body"]["sections"] if x["key"] == "a1")
        t = a1["trust"]
        self.assertEqual(t["sources"], t["internal"] + t["external"])
        self.assertGreater(t["sources"], 0)
        self.assertEqual((t["wrong"], t["checked"], t["how"]), (0, 0, "llm"))
        # 文から根拠へ: 事実・引用・文書の場所（引用は段落の本文で見つかる）。LLM は使わない
        calls = len(mock_llm.REQUESTS)
        tr = self.trace(rid, "a1", sentence=0)
        self.assertNotIn("error", tr, tr)
        self.assertEqual(len(mock_llm.REQUESTS), calls)
        self.assertEqual(tr["sentence"]["n"], 0)
        self.assertEqual(tr["section"]["key"], "a1")
        f0 = tr["facts"][0]
        self.assertTrue(f0["quote"])
        self.assertTrue(f0["place"]["doc_title"])
        self.assertTrue(f0["place"]["around"]["found"])
        self.assertEqual(f0["place"]["around"]["hit"], f0["quote"])
        self.assertIn(f0["ref"], tr["sentence"]["text"])
        whole = self.trace(rid, "a1")                                     # 節の事実（節ごとの確かさから）
        self.assertEqual(sorted(f["id"] for f in whole["facts"]), sorted(t["facts"]))
        self.assertEqual(self.trace(rid, "a1", sentence=99)["_status"], 404)
        self.assertEqual(self.trace(rid, "nope", sentence=0)["_status"], 404)

        # [使う]: 確かめで落ちた事実を人が確かめて使う（誰が・いつ）。出典の一覧に入る。取り消せる
        dropped = [f for f in d["facts"] if not f["verified"]]
        self.assertTrue(dropped)
        self.assertTrue(all(f.get("original", {}).get("text") for f in dropped))      # 見比べる本文
        fd = dropped[0]
        t0 = time.time()
        out = self.api(f"/api/research/{rid}/facts/{fd['id']}/adopt", {"by": "山田 太郎"})
        self.assertNotIn("error", out, out)
        got = next(f for f in out["facts"] if f["id"] == fd["id"])
        self.assertTrue(got["verified"])
        self.assertTrue(got["adopted"])
        self.assertEqual(got["checked_by"], "山田 太郎")
        self.assertGreaterEqual(got["checked_at"], t0 - 1)
        self.assertLessEqual(got["checked_at"], time.time() + 1)
        self.assertTrue(any("山田 太郎" in x["text"] and "使う" in x["text"] for x in out["log"]))
        key = fd["chunk_id"]
        self.assertTrue(any((s.get("key") or s["chunk_id"]) == key for s in out["research"]["sources"]))
        self.assertEqual(self.api(f"/api/research/{rid}/facts/{d['facts'][0]['id']}/adopt", {})["_status"]
                         if d["facts"][0]["verified"] else 400, 400)           # 確かめられた事実には使えない
        out = self.api(f"/api/research/{rid}/facts/{fd['id']}/adopt", {"undo": True, "by": "山田 太郎"})
        got = next(f for f in out["facts"] if f["id"] == fd["id"])
        self.assertEqual((got["verified"], got["adopted"], got["checked_by"], got["checked_at"]), (False, False, "", 0))
        self.assertTrue(any("取り消し" in x["text"] for x in out["log"]))
        out = self.api(f"/api/research/{rid}/facts/{fd['id']}/adopt", {})        # 名前が無ければ PC のログイン名
        got = next(f for f in out["facts"] if f["id"] == fd["id"])
        self.assertTrue(got["checked_by"])
        adopted = got

        # [誤り]: 節 a1 の最初の文の事実に印 → 文に印・節に帯。取り消せる
        wrong_id = tr["facts"][0]["id"]
        t0 = time.time()
        out = self.api(f"/api/research/{rid}/facts/{wrong_id}/wrong", {"by": "佐藤"})
        got = next(f for f in out["facts"] if f["id"] == wrong_id)
        self.assertEqual((got["wrong"], got["wrong_by"]), (True, "佐藤"))
        self.assertGreaterEqual(got["wrong_at"], t0 - 1)
        a1 = next(x for x in out["research"]["body"]["sections"] if x["key"] == "a1")
        self.assertTrue(a1["sents"][0]["wrong"])
        self.assertGreaterEqual(a1["trust"]["wrong"], 1)
        self.assertIn(wrong_id, a1["trust"]["wrong_ids"])
        tr = self.trace(rid, "a1", sentence=0)
        self.assertTrue(next(f for f in tr["facts"] if f["id"] == wrong_id)["wrong"])
        out = self.api(f"/api/research/{rid}/facts/{wrong_id}/wrong", {"undo": True})
        a1 = next(x for x in out["research"]["body"]["sections"] if x["key"] == "a1")
        self.assertFalse(a1["sents"][0]["wrong"])
        out = self.api(f"/api/research/{rid}/facts/{wrong_id}/wrong", {"by": "佐藤"})

        # 書き出し: 人が確かめた事実・誤りの事実の脚注（Word）・注（Markdown）
        data = self.api(f"/api/research/{rid}/export?format=docx", raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            notes = z.read("word/footnotes.xml").decode()
            body = z.read("word/document.xml").decode()
        self.assertIn("誤りの印", notes)
        self.assertIn("佐藤", notes)
        self.assertGreaterEqual(body.count("<w:footnoteReference "), 1)
        md = self.api(f"/api/research/{rid}/export?format=md", raw=True).decode()
        self.assertIn("## 注（人の確かめ）", md)
        self.assertRegex(md, r"\[\^1\]: 誤りの印")

        # 誤りの事実を除いて書き直す（LLM 1 回）→ 書き直した節は誤りの事実を使わない。材料にも入れない
        wrong_claim = next(f for f in out["facts"] if f["id"] == wrong_id)["claim"]
        n_req = len(mock_llm.REQUESTS)
        res = self.api(f"/api/research/{rid}/sections/a1/rewrite", {"wrong": True})
        self.assertNotIn("error", res, res)
        d2, a1 = self.wait_section(rid, "a1")
        self.assertTrue(a1["rewritten"])
        self.assertFalse(a1["error"], a1)
        self.assertIn("誤り", a1["instruction"])
        prompts = [json.dumps(q["body"], ensure_ascii=False) for q in mock_llm.REQUESTS[n_req:]
                   if "[TASK:research_rewrite]" in json.dumps(q["body"], ensure_ascii=False)]
        self.assertEqual(len(prompts), 1)
        material = prompts[0].split("# 使える材料", 1)[1]
        self.assertNotIn(wrong_claim[:20], material)
        self.assertTrue(a1["sents"])
        for s in a1["sents"]:
            self.assertNotIn(wrong_id, s["facts"])
            self.assertFalse(s["wrong"])
        self.assertEqual(a1["trust"]["wrong"], 0)
        self.assert_sentences_point_to_facts(d2)
        # 人が確かめて使った事実は、その観点の節の書き直しの材料に入る
        aspect = adopted["aspect"]
        n_req = len(mock_llm.REQUESTS)
        self.api(f"/api/research/{rid}/sections/{aspect}/rewrite", {"instruction": "短く"})
        self.wait_section(rid, aspect)
        prompts = [json.dumps(q["body"], ensure_ascii=False) for q in mock_llm.REQUESTS[n_req:]
                   if "[TASK:research_rewrite]" in json.dumps(q["body"], ensure_ascii=False)]
        self.assertIn(adopted["claim"], prompts[0].split("# 使える材料", 1)[1])

    def test_02_compare_table_cells_and_excel_notes(self):
        d = self.run_report("SkyEdge S-2 と SkyEdge S-1 の比較", "compare")
        rid = d["research"]["id"]
        self.assert_sentences_point_to_facts(d)
        table = next(x for x in d["research"]["body"]["sections"] if x["kind"] == "table")
        self.assertTrue(table["trust"]["facts"])
        # 表のマスから: 対象と項目が合い、マスの出典番号の事実
        rows = [ln for ln in table["text"].split("\n") if ln.startswith("|")][2:]
        hit = None
        for ri, line in enumerate(rows):
            cells = [c.strip() for c in line.strip("|").split("|")]
            for j in range(1, len(cells)):
                if REF.search(cells[j]):
                    hit = (ri, j, cells)
                    break
            if hit:
                break
        self.assertIsNotNone(hit)
        ri, j, cells = hit
        tr = self.trace(rid, "table", cell=f"{ri},{j}")
        self.assertNotIn("error", tr, tr)
        self.assertTrue(tr["facts"])
        head = [c.strip() for c in table["text"].split("\n")[0].strip("|").split("|")]
        for f in tr["facts"]:
            self.assertEqual((f["data"]["item"], f["data"]["target"]), (cells[0], head[j]))
            self.assertIn(f["ref"], cells[j])
        # マスの事実に誤りの印 → Excel にマスの ※ と注
        fid = tr["facts"][0]["id"]
        self.api(f"/api/research/{rid}/facts/{fid}/wrong", {"by": "鈴木"})
        data = self.api(f"/api/research/{rid}/export?format=xlsx", raw=True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            xml = "".join(z.read(n).decode() for n in z.namelist() if n.startswith("xl/"))
        self.assertIn("注（人の確かめ）", xml)
        self.assertIn("※1", xml)
        self.assertIn("鈴木", xml)
        # 表は「組み直す」（LLM 0 回）で誤りの事実を除く
        calls = len(mock_llm.REQUESTS)
        res = self.api(f"/api/research/{rid}/sections/table/rewrite", {"wrong": True})
        self.assertNotIn("error", res, res)
        self.assertEqual(len(mock_llm.REQUESTS), calls)
        table = next(x for x in res["research"]["body"]["sections"] if x["kind"] == "table")
        self.assertEqual(table["trust"]["wrong"], 0)
        self.assertNotIn(fid, table["trust"]["facts"])

    def test_03_timeline_periods_link_events(self):
        # 前のテストで付けた誤りの印を外してから（v0.20.0: 誤りは事実の台帳を通して、ほかの調査の同じ事実にも伝わる）
        from docvault import research_ledger
        research_ledger.clear_wrong([m["key"] for m in db.query("SELECT key FROM fact_marks WHERE wrong=1")])
        d = self.run_report("SkyEdge S-2 の不具合の経緯", "timeline")
        periods = [x for x in d["research"]["body"]["sections"] if x["kind"] == "period"]
        self.assertTrue(periods)
        self.assertGreater(self.assert_sentences_point_to_facts(d), 0)
        stored = {x["key"]: x for x in research.get(d["research"]["id"])["body"]["sections"]}
        for x in periods:
            row_ids = {i for row in stored[x["key"]]["rows"] for i in row["ids"]}
            for s in x["sents"]:
                if s["how"] == "llm":
                    self.assertTrue(set(s["facts"]) <= row_ids, x["key"])
        # 観点の間で重なった同じ事実: 根拠の欄では 1 つにまとめ、誤りの印はまとめて付く
        rid = d["research"]["id"]
        usable = [f for f in research.facts_of(rid) if not f["wrong"]]
        claims = {}
        for f in usable:
            claims.setdefault(research._norm(f["claim"]), []).append(f["id"])
        same = next((ids for ids in claims.values() if len(ids) > 1), None)
        self.assertTrue(same, "重なった事実がありません")
        x, n = next((x["key"], i) for x in d["research"]["body"]["sections"] for i, s in enumerate(x.get("sents") or [])
                    if set(same) <= set(s["facts"]))
        tr = self.trace(rid, x, sentence=n)
        shown = [f for f in tr["facts"] if f["id"] in same]
        self.assertEqual(len(shown), 1)
        self.assertEqual(shown[0]["same"], len(same) - 1)
        out = self.api(f"/api/research/{rid}/facts/{same[0]}/wrong", {"by": "佐藤"})
        self.assertTrue(all(f["wrong"] for f in out["facts"] if f["id"] in same))
        out = self.api(f"/api/research/{rid}/facts/{same[0]}/wrong", {"undo": True})
        self.assertFalse(any(f["wrong"] for f in out["facts"] if f["id"] in same))

    def test_04_without_numbers_falls_back_to_refs(self):
        mock_llm.FACT_NUMS[0] = False
        try:
            d = self.run_report("SkyEdge S-2 の品質問題")
        finally:
            mock_llm.FACT_NUMS[0] = True
        self.assertGreater(self.assert_sentences_point_to_facts(d, how="ref"), 4)
        a1 = next(x for x in d["research"]["body"]["sections"] if x["key"] == "a1")
        self.assertEqual(a1["trust"]["how"], "ref")


if __name__ == "__main__":
    unittest.main()

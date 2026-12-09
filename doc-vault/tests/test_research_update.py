"""報告書の更新と版（v0.16.0）のテスト。

  - 部品（LLM なし）: 外した事実だけの文を除く（_drop_lost）
  - 通し（モック LLM + 実 HTTP サーバー）:
      * 概要: 第 1 版 → 関係の無い文書が増えた（LLM を使わない）→ 関係する文書が増えた（新しい事実の入る節と
        要旨だけ書き直す・回数は割り当ての内）→ 人が直した節は書き直さず「足せる事実」（入れる・捨てる・書き直す）
        → 版の一覧・前の版の報告書・版の違い・版の書き出し → 文書が範囲から無くなった（印・節から外す）
      * 中止: 報告書は前の版のまま（新しい事実を消す）
      * 比較表: 増えた文書で埋まったマス（前 → 後）・表は組み直す
      * 時系列: 新しい出来事
      * 古い報告書（版の無い報告書）は第 1 版になり、報告書の後に増えた文書が「新しい文書」になる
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
import urllib.error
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
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

UNRELATED = "# 社員食堂のお知らせ\n\n来月から社員食堂の定食の価格を改定します。麺類は据え置きです。\n"
RELATED_A = ("# SkyEdge S-2 出荷後の品質報告（12 月）\n\n"
             "SkyEdge S-2 の品質: 12 月の出荷分で通信断の不具合が 2 件ありました。\n\n"
             "SkyEdge S-2 の経緯: 品質保証部はファームウェア 2.4 を全数に配布しました。\n")
RELATED_B = ("# SkyEdge S-2 の追加の対策\n\n"
             "SkyEdge S-2 の品質: 品質保証部は 1 月に通信モジュールの検査を全数に広げました。\n")


class TestDropLost(unittest.TestCase):
    def test_drop_sentences_with_only_lost_keys(self):
        text = ("- 事実A [[k:a]]\n- 事実B。[[k:b]] 事実C。[[k:c]]\n本文です[[k:a]][[k:b]]。続き。\n"
                "| 項目 | 値 [[k:a]] |\n出典の無い文。")
        out = research._drop_lost(text, {"b"})
        self.assertNotIn("事実A", out)
        self.assertIn("事実B。[[k:b]]", out)
        self.assertNotIn("事実C", out)
        self.assertIn("本文です[[k:b]]。続き。", out)         # 残る出典があれば文は残し、外した印だけ消す
        self.assertIn("| 項目 | 値  |", out)                  # 表の行は印だけ消す
        self.assertIn("出典の無い文。", out)


class TestUpdateFlow(unittest.TestCase):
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
    def api(cls, path, body=None, *, method=None, raw=False):
        req = urllib.request.Request(cls.base + path, method=method or ("POST" if body is not None else "GET"),
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
        try:
            with _opener.open(req, timeout=60) as res:
                data = res.read()
                return (data, res.headers) if raw else json.loads(data.decode("utf-8"))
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
    def upload(cls, name, text, folder="更新テスト", sensitivity="public") -> str:
        req = urllib.request.Request(cls.base + "/api/docs/upload?" + urllib.parse.urlencode(
            {"name": name, "sensitivity": sensitivity, "folder": folder}), data=text.encode("utf-8"), method="POST")
        with _opener.open(req, timeout=30) as res:
            out = json.loads(res.read())
        cls.wait_indexer()
        return out.get("doc", out).get("id") or out["docs"][0]["id"]

    def wait_status(self, rid, statuses, timeout=90):
        deadline = time.time() + timeout
        d = {}
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses and not d["research"].get("job"):
                return d
            time.sleep(0.2)
        self.fail(f"調査が {statuses} になりません: {d.get('research', {}).get('status')}")

    def finished(self, theme, form="overview", **body) -> dict:
        r = self.api("/api/research", {"theme": theme, "form": form, "depth": "shallow", **body})
        self.assertNotIn("error", r, r)
        rid = r["research"]["id"]
        self.wait_status(rid, ("plan",))
        self.api(f"/api/research/{rid}/start", {})
        return self.wait_status(rid, ("done",))

    def update(self, rid, **body) -> dict:
        r = self.api(f"/api/research/{rid}/update", body)
        self.assertNotIn("error", r, r)
        return self.wait_status(rid, ("done",))

    def secs(self, r, kind=None):
        return [x for x in r["body"]["sections"] if kind is None or x["kind"] == kind]

    @staticmethod
    def by_doc(text, r):                  # [S3] を出典の段落に置き換える（版をまたいで比べるため）
        keys = {s["ref"]: s.get("key") or s.get("chunk_id") for s in r["sources"]}
        return re.sub(r"\[([SW]\d+)\]", lambda m: f"[{keys.get(m.group(1), m.group(1))}]", text)

    # ------------------------------------------------------------ 概要
    def test_01_overview_versions(self):
        d = self.finished("SkyEdge S-2 の品質問題")
        r = d["research"]
        rid = r["id"]
        self.assertEqual(r["version"], 1)
        self.assertEqual([v["n"] for v in r["versions"]], [1])
        self.assertEqual(r["news"]["new"], [])
        self.assertNotIn("版:", r["report"])                         # 版が 1 つのうちは版の行を出さない
        res = self.api(f"/api/research/{rid}/update", {})
        self.assertEqual(res.get("_status"), 400)
        self.assertIn("増えていません", res["error"])

        # 関係の無い文書が増えた: 観点の言葉を含む段落が無いので LLM を使わない
        other = self.upload("食堂.md", UNRELATED)
        r = self.api(f"/api/research/{rid}")["research"]
        self.assertEqual([x["id"] for x in r["news"]["new"]], [other])
        n_aspects = len([a for a in r["plan"]["aspects"] if not a.get("skip")])
        self.assertEqual(r["news"]["estimate"]["calls"], n_aspects + n_aspects + 1)    # 抜き出し・節・要旨
        row = next(x for x in self.api("/api/research")["research"] if x["id"] == rid)
        self.assertEqual((row["version"], row["news"]), (1, 1))           # 一覧の「新しい文書」の印
        n0, calls0 = len(mock_llm.RESEARCH_CALLS), r["calls"]
        d = self.update(rid)
        r = d["research"]
        self.assertEqual(r["version"], 2)
        self.assertEqual(len(mock_llm.RESEARCH_CALLS), n0)
        self.assertEqual(r["calls"], calls0)
        self.assertTrue(any("LLM は使いません" in x["text"] for x in d["log"]))
        self.assertTrue(r["changes"]["nothing"])
        self.assertEqual(r["news"]["new"], [])
        self.assertIn("版: 第 2 版（全 2 版）", r["report"])

        # 関係する文書が増えた: 新しい事実の入る節と要旨だけを書き直す
        doc_a = self.upload("品質報告12月.md", RELATED_A)
        r = self.api(f"/api/research/{rid}")["research"]
        allot = r["news"]["estimate"]["calls"]
        before = {x["key"]: self.by_doc(x["text"], r) for x in self.secs(r)}
        n0, calls0 = len(mock_llm.RESEARCH_CALLS), r["calls"]
        d = self.update(rid)
        r = d["research"]
        used = mock_llm.RESEARCH_CALLS[n0:]
        self.assertEqual(r["version"], 3)
        self.assertLessEqual(r["calls"] - calls0, allot)
        self.assertEqual(len(used), r["calls"] - calls0)
        self.assertLessEqual(used.count("extract"), n_aspects)
        fresh = [f for f in d["facts"] if f["new"] and f["verified"] and not f["dup"]]
        self.assertTrue(fresh)
        self.assertTrue(all(f["doc_id"] == doc_a and f["version"] == 3 for f in fresh))
        ch = r["changes"]
        self.assertEqual((ch["from"], ch["to"]), (2, 3))
        self.assertEqual([x["id"] for x in ch["new_docs"]], [doc_a])
        self.assertEqual(ch["counts"]["facts"], len(fresh))
        renewed = set(r["body"]["meta"]["renewed"])
        self.assertIn("summary", renewed)
        for x in self.secs(r):
            if x["kind"] == "aspect" and x["key"] not in renewed:
                self.assertEqual(self.by_doc(x["text"], r), before[x["key"]])   # 新しい事実の入らない節はそのまま（番号の振り直しは除く）
        self.assertEqual(used.count("section"), len(renewed - {"summary"}))
        self.assertTrue(any(s["doc_id"] == doc_a and s["used"] for s in r["sources"]))
        self.assertTrue({x["key"] for x in ch["sections"]} >= renewed - {"summary"})
        # 版の違い: 書き直した節だけに足した文・消えた文がある（出典の番号の振り直しは違いに数えない）
        diff = self.api(f"/api/research/{rid}/diff?a=2&b=3")
        self.assertGreaterEqual(diff["changed"], 1)
        self.assertTrue(any(o["op"] == "add" for x in diff["sections"] for o in x["ops"]))
        for x in diff["sections"]:
            if x["kind"] == "aspect" and x["key"] not in renewed:
                self.assertTrue(all(o["op"] == "same" for o in x["ops"]), x)

        # 人が直した節は書き直さず、入れられる新しい事実を「足せる事実」として添える
        aspects = self.secs(r, "aspect")
        for x in aspects:
            self.api(f"/api/research/{rid}/sections/{x['key']}", {"text": f"手直し: {x['heading']}の本文。"},
                     method="PUT")
        self.upload("追加の対策.md", RELATED_B)
        n0 = len(mock_llm.RESEARCH_CALLS)
        d = self.update(rid)
        r = d["research"]
        self.assertEqual(r["version"], 4)
        self.assertNotIn("section", mock_llm.RESEARCH_CALLS[n0:])
        cands = {x["key"]: x.get("candidates") or [] for x in self.secs(r, "aspect")}
        for x in self.secs(r, "aspect"):
            self.assertEqual(x["text"], f"手直し: {x['heading']}の本文。")
        key = next(k for k, v in cands.items() if v)
        fid = cands[key][0]
        fact = next(f for f in d["facts"] if f["id"] == fid)
        self.assertEqual(fact["version"], 4)
        r = self.api(f"/api/research/{rid}/sections/{key}/candidates", {"action": "add", "fact": fid})["research"]
        x = next(x for x in self.secs(r) if x["key"] == key)
        self.assertIn(fact["claim"].rstrip("。"), x["text"])
        self.assertRegex(x["text"].splitlines()[-1], r"^- .*\[S\d+\]$")
        self.assertNotIn(fid, x["candidates"])
        if x["candidates"]:
            other = x["candidates"][0]
            r = self.api(f"/api/research/{rid}/sections/{key}/candidates", {"action": "drop", "fact": other})["research"]
            self.assertNotIn(other, next(x for x in self.secs(r) if x["key"] == key)["candidates"])
        key2 = next((k for k, v in cands.items() if v and k != key), None)
        if key2:
            n0 = len(mock_llm.RESEARCH_CALLS)
            self.api(f"/api/research/{rid}/sections/{key2}/candidates", {"action": "rewrite"})
            deadline = time.time() + 30
            while time.time() < deadline:
                y = next(x for x in self.secs(self.api(f"/api/research/{rid}")["research"]) if x["key"] == key2)
                if not y.get("busy"):
                    break
                time.sleep(0.2)
            self.assertEqual(mock_llm.RESEARCH_CALLS[n0:], ["rewrite"])
            self.assertTrue(y["rewritten"])
            self.assertEqual(y["candidates"], [])
            self.assertIn("新しい事実", y["instruction"])
        res = self.api(f"/api/research/{rid}/sections/{key}/candidates", {"action": "add", "fact": "fnone"})
        self.assertEqual(res.get("_status"), 404)

        # 版の一覧・前の版の報告書・版の違い・版の書き出し
        vs = self.api(f"/api/research/{rid}/versions")["versions"]
        self.assertEqual([v["n"] for v in vs], [1, 2, 3, 4])
        v1 = self.api(f"/api/research/{rid}/versions/1")["version"]
        self.assertEqual((v1["n"], v1["latest"]), (1, 4))
        self.assertIn("版: 第 1 版（全 4 版）", v1["report"])
        self.assertFalse(any(s["doc_id"] == doc_a for s in v1["sources"]))
        body, headers = self.api(f"/api/research/{rid}/export?format=md&version=1", raw=True)
        self.assertIn(urllib.parse.quote("_第1版.md"), headers["Content-Disposition"])
        self.assertIn("版: 第 1 版（全 4 版）", body.decode("utf-8"))
        body, headers = self.api(f"/api/research/{rid}/export?format=docx", raw=True)
        self.assertIn(urllib.parse.quote("_第4版.docx"), headers["Content-Disposition"])
        self.assertEqual(self.api(f"/api/research/{rid}/versions/9").get("_status"), 404)

        # 文書が範囲から無くなった: 印を付け、人が選んで節から外す（LLM なし）
        self.assertTrue(self.api(f"/api/docs/{doc_a}/delete", {})["ok"])
        r = self.api(f"/api/research/{rid}")["research"]
        self.assertEqual([g["id"] for g in r["news"]["gone"]], [doc_a])
        n0 = len(mock_llm.RESEARCH_CALLS)
        d = self.update(rid)
        r = d["research"]
        self.assertEqual(len(mock_llm.RESEARCH_CALLS), n0)
        self.assertEqual(r["version"], 5)
        self.assertEqual([g["id"] for g in r["changes"]["gone_docs"]], [doc_a])
        refs = {s["ref"] for s in r["sources"] if s["doc_id"] == doc_a}
        self.assertTrue(refs)
        cited = [x["heading"] for x in self.secs(r) if x["kind"] != "missing"
                 and set(re.findall(r"\[(S\d+)\]", x["text"])) & refs]
        self.assertEqual(r["changes"]["gone_docs"][0]["sections"], cited)
        self.assertTrue(all(f["gone"] for f in d["facts"] if f["doc_id"] == doc_a))
        r = self.api(f"/api/research/{rid}/gone", {"action": "exclude"})["research"]
        self.assertEqual(r["changes"]["gone_state"], "excluded")
        self.assertFalse(any(s["doc_id"] == doc_a for s in r["sources"]))
        d = self.api(f"/api/research/{rid}")
        self.assertTrue(all(f["excluded"] for f in d["facts"] if f["doc_id"] == doc_a))
        self.assertEqual(self.api(f"/api/research/{rid}/gone", {"action": "exclude"}).get("_status"), 400)

    # ------------------------------------------------------------ 中止
    def test_02_stop_keeps_previous_version(self):
        d = self.finished("SkyEdge S-2 の経緯")
        rid = d["research"]["id"]
        self.upload("品質報告12月-2.md", RELATED_A + "\n（第 2 報）\n", folder="更新テスト2")
        before = self.api(f"/api/research/{rid}")
        research.RUNNER.request_stop(rid)          # 始まったらすぐ止まる
        self.api(f"/api/research/{rid}/update", {})
        d = self.wait_status(rid, ("done",))
        r = d["research"]
        self.assertEqual(r["version"], 1)
        self.assertEqual(r["body"]["sections"], before["research"]["body"]["sections"])
        self.assertFalse(any(f["version"] == 2 for f in d["facts"]))
        self.assertEqual(len(d["facts"]), len(before["facts"]))
        self.assertTrue(any(x["stage"] == "中止" and "第 1 版のまま" in x["text"] for x in d["log"]))
        self.assertEqual(len(r["news"]["new"]), 1)                 # まだ更新していないので、新しい文書のまま

    # ------------------------------------------------------------ 比較表・時系列
    def test_03_compare_cells_change(self):
        d = self.finished("SkyEdge S-2 と SkyEdge S-1 の比較", "compare")
        r = d["research"]
        rid = r["id"]
        self.upload("S-1保証.md", "# SkyEdge S-1 の保証\n\nSkyEdge S-1 の保証期間は 3 年です。\n", folder="更新テスト3")
        d = self.update(rid)
        r = d["research"]
        cells = r["changes"]["cells"]
        hit = next(c for c in cells if (c["item"], c["target"]) == ("保証期間", "SkyEdge S-1"))
        self.assertEqual(hit["before"], [])
        self.assertIn("3 年", hit["after"][0]["value"])
        self.assertIn("table", r["body"]["meta"]["renewed"])
        table = self.secs(r, "table")[0]["text"]
        self.assertIn("3 年", table)

    def test_04_timeline_new_events(self):
        d = self.finished("SkyEdge S-2 の経緯", "timeline")
        rid = d["research"]["id"]
        self.upload("対策の配布.md", "# SkyEdge S-2 の対策\n\nSkyEdge S-2 の不具合の対策版ファームウェアを "
                    "2026 年 12 月 3 日に配布した。\n", folder="更新テスト4")
        d = self.update(rid)
        r = d["research"]
        self.assertTrue(any("2026 年 12 月 3 日" in e["date"] for e in r["changes"]["events"]), r["changes"]["events"])
        self.assertIn("2026 年 12 月 3 日", self.secs(r, "timeline")[0]["text"])

    # ------------------------------------------------------------ 古い報告書
    def test_05_old_report_becomes_first_version(self):
        d = self.finished("SkyEdge S-2 の関係者")
        rid = d["research"]["id"]
        db.write("DELETE FROM research_versions WHERE research_id=?", (rid,))
        db.write("UPDATE research SET version=0 WHERE id=?", (rid,))
        research._VDOCS.clear()
        time.sleep(1.2)
        doc = self.upload("関係者メモ.md", "# SkyEdge S-2 の関係者\n\n品質保証部の早瀬凛が窓口になった。\n",
                          folder="更新テスト5")
        r = self.api(f"/api/research/{rid}")["research"]
        self.assertEqual(r["version"], 1)
        self.assertEqual([x["id"] for x in r["news"]["new"]], [doc])


if __name__ == "__main__":
    unittest.main()

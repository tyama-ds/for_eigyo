"""調査の報告書の形（v0.15.0）のテスト: 比較表・時系列・食い違いの印・調べ直しと追調査。

  - 部品（LLM なし）: 値が同じかの判定（1,200 円 と 1200円 は同じ）・マスの組み立て（空のマスは「資料に記載なし」、
    違う値は〔食い違い〕）・日付の読み取り（2026-07-15・2026 年 7 月 15 日・7/15・令和 8 年・年の無い日付は推定）・
    出来事のまとめと食い違い・時期のまとめ方・対象の名前の揺れ
  - 通し（モック LLM + 実 HTTP サーバー）:
      * 比較表: 計画（対象と項目）→ 計画を直す → 調査 → 表・対象ごとの節・違いの要旨 → Excel（比較表と出典の 2 シート）
      * 時系列: 計画（年表の対象・期間・出来事の種類）→ 調査 → 年表（日付順・推定の印）・時期ごとの流れ
      * 調べ直し: 回数はその観点の分を超えない・ほかの観点の事実は変わらない・ほかの節はそのまま
      * 追調査: 項目を足す（すべての対象でその項目だけ）・出来事の種類を足す
"""
from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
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
from docvault import research_forms as forms  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _f(fid, target, item, value, chunk="c1", doc="d1"):
    return {"id": fid, "chunk_id": chunk, "doc_id": doc, "claim": f"{target}の{item}: {value}", "round": 0,
            "data": {"target": target, "item": item, "value": value}}


def _ev(fid, text, date, chunk="c1", doc="d1", inferred=False):
    d = dict(forms.parse_date(date), inferred=inferred)
    return {"id": fid, "chunk_id": chunk, "doc_id": doc, "claim": text, "round": 0,
            "data": {"date": d, "date_text": date, "inferred": inferred}}


class TestCompareParts(unittest.TestCase):
    def test_value_key(self):
        self.assertEqual(forms.value_key("1,200 円"), forms.value_key("1200円"))
        self.assertEqual(forms.value_key("１２００円"), forms.value_key("1200 円"))
        self.assertEqual(forms.value_key("最大 80.0 m"), forms.value_key("最大80 m"))
        self.assertNotEqual(forms.value_key("最大 80 m"), forms.value_key("80 m"))      # 「最大」は残す
        self.assertNotEqual(forms.value_key("1,200 円"), forms.value_key("1,300 円"))
        self.assertEqual(forms.value_key("-20〜70 ℃"), forms.value_key("-20~70℃"))

    def test_cells_empty_same_and_conflict(self):
        targets, items = ["S-2", "S-1"], ["価格", "通信距離", "保証期間"]
        facts = [_f("f1", "S-2", "価格", "1,200 円", "c1"), _f("f2", "S-2", "価格", "1200円", "c2"),
                 _f("f3", "S-2", "通信距離", "最大 80 m", "c1"), _f("f4", "S-2", "通信距離", "最大 100 m", "c3"),
                 _f("f5", "S-1", "価格", "900 円", "c4"), _f("f6", "S-9", "価格", "1 円", "c5")]
        cells = forms.build_cells(targets, items, facts, lambda f: f["chunk_id"])
        price = cells["価格"]["S-2"]
        self.assertEqual(len(price["values"]), 1)                       # 1,200 円 と 1200円 は同じ値
        self.assertEqual(price["values"][0]["keys"], ["c1", "c2"])      # 出典を並べる
        self.assertFalse(price["conflict"])
        self.assertTrue(cells["通信距離"]["S-2"]["conflict"])          # 違う値は食い違い
        self.assertEqual(cells["保証期間"]["S-1"]["values"], [])
        ref = {"c1": "S1", "c2": "S2", "c3": "S3", "c4": "S4"}.get
        self.assertEqual(forms.cell_markdown(cells["保証期間"]["S-1"], ref), forms.EMPTY_CELL)   # 推測で埋めない
        self.assertEqual(forms.cell_markdown(price, ref), "1,200 円 [S1] [S2]")
        conflict = forms.cell_markdown(cells["通信距離"]["S-2"], ref)
        self.assertTrue(conflict.startswith(forms.CONFLICT), conflict)
        self.assertIn("最大 80 m [S1]", conflict)
        self.assertIn("最大 100 m [S3]", conflict)
        table = forms.table_markdown(targets, items, cells, ref)
        rows = forms.parse_table(table)
        self.assertEqual(rows[0], ["項目", "S-2", "S-1"])
        self.assertEqual(rows[3], ["保証期間", forms.EMPTY_CELL, forms.EMPTY_CELL])
        notes = forms.empty_notes(targets, items, cells)
        self.assertTrue(any("保証期間" in n and "どの対象も" in n for n in notes), notes)

    def test_match_name_and_split_targets(self):
        self.assertEqual(forms.match_name("ＳｋｙＥｄｇｅ S-2", ["SkyEdge S-2", "SkyEdge S-1"]), "SkyEdge S-2")
        self.assertEqual(forms.match_name("S-1", ["SkyEdge S-2", "SkyEdge S-1"]), "SkyEdge S-1")
        self.assertIsNone(forms.match_name("北浜電機", ["SkyEdge S-2", "SkyEdge S-1"]))
        self.assertEqual([t["name"] for t in research.split_targets("S-2 と S-3 の違い")], ["S-2", "S-3"])
        self.assertEqual([t["name"] for t in research.split_targets("北浜電機 vs 青嶺製作所")], ["北浜電機", "青嶺製作所"])
        self.assertEqual(research.split_targets("熱処理炉の比較"), [])

    def test_value_needs_number_in_quote(self):
        self.assertTrue(research._value_ok("1,200 円", "価格は 1200 円です"))
        self.assertTrue(research._value_ok("AirFeed", "給電方式 | AirFeed"))
        self.assertFalse(research._value_ok("999 円", "価格は 1200 円です"))


class TestTimelineParts(unittest.TestCase):
    def test_find_dates_formats(self):
        def first(text):
            d = forms.parse_date(text)
            return (d["y"], d["m"], d["d"], d["prec"]) if d else None
        self.assertEqual(first("2026-07-15 に出荷"), (2026, 7, 15, "day"))
        self.assertEqual(first("2026 年 7 月 15 日に出荷"), (2026, 7, 15, "day"))
        self.assertEqual(first("２０２６年７月１５日"), (2026, 7, 15, "day"))
        self.assertEqual(first("7/15 に出荷"), (None, 7, 15, "day"))
        self.assertEqual(first("令和 8 年 3 月に改定"), (2026, 3, None, "month"))
        self.assertEqual(first("平成元年に創業"), (1989, None, None, "year"))
        self.assertEqual(first("月: 2026-07 / 製品"), (2026, 7, None, "month"))
        self.assertEqual(first("11 月 18〜19 日に実施"), (None, 11, 18, "day"))
        self.assertEqual(first("8 月に 3 件"), (None, 8, None, "month"))
        self.assertIsNone(first("ISO 9001 を取得"))
        self.assertIsNone(first("13 月 40 日"))

    def test_pick_date_infers_year(self):
        d = forms.pick_date("温度センサーを 9 月 10 日に交換", "9月10日", "", (2026, 9))
        self.assertEqual((d["y"], d["m"], d["d"], d["inferred"]), (2026, 9, 10, True))
        d = forms.pick_date("2026 年 9 月 10 日に交換", "", "", (2020, 1))
        self.assertFalse(d["inferred"])
        # 引用に日付が無いときは、LLM の示した日付が段落の本文にあるときだけ使う
        self.assertIsNone(forms.pick_date("交換した", "2030 年 1 月 1 日", "9 月 10 日に交換した", (2026, 9)))
        d = forms.pick_date("交換した", "9 月 10 日", "9 月 10 日に交換した", (2026, 9))
        self.assertEqual((d["y"], d["m"], d["d"]), (2026, 9, 10))
        self.assertIsNone(forms.pick_date("9 月 10 日に交換", "", "", None))      # 年を補えない
        self.assertEqual(forms.ref_date("第 42 回 品質会議 議事録（2026 年 9 月）"), (2026, 9))

    def test_events_sorted_merged_and_conflicts(self):
        key = lambda f: f["chunk_id"]       # noqa: E731
        facts = [_ev("f1", "温度センサーを交換した", "2026 年 9 月 10 日", "c1", "d1"),
                 _ev("f2", "熱処理炉の温度センサーを交換した", "2026 年 9 月 10 日", "c2", "d2"),
                 _ev("f3", "北浜電機から指摘を受けた", "2026 年 8 月", "c3", "d1"),
                 _ev("f4", "最終報告書を提出する", "2026 年 10 月 15 日", "c4", "d1", inferred=True),
                 _ev("f5", "北浜電機と資本業務提携を結んだ", "2021 年", "c5", "d3"),
                 _ev("f6", "北浜電機と資本業務提携を結んだ", "2020 年", "c6", "d4"),
                 {"id": "f7", "chunk_id": "c7", "doc_id": "d1", "claim": "日付の無い事実", "round": 0, "data": {}}]
        events, undated = forms.build_events(facts, key)
        self.assertEqual([f["id"] for f in undated], ["f7"])
        self.assertEqual([forms.date_label(e["date"]) for e in events],
                         ["2020 年", "2021 年", "2026 年 8 月", "2026 年 9 月 10 日", "2026 年 10 月 15 日"])  # 日付順
        merged = events[3]
        self.assertEqual(merged["keys"], ["c1", "c2"])        # 同じ日付で文の似た出来事は 1 つにまとめる
        self.assertTrue(events[4]["inferred"])
        self.assertTrue(events[0]["conflict"] and events[1]["conflict"])     # 同じ出来事で日付が違う
        self.assertEqual(events[0]["conflict_with"], ["2021 年"])
        self.assertFalse(events[2]["conflict"])
        table = forms.timeline_markdown(events, lambda k: k.upper())
        self.assertIn("2026 年 10 月 15 日（推定）", table)
        self.assertIn(forms.CONFLICT + "北浜電機と資本業務提携を結んだ。 [C6]", table)

    def test_group_periods(self):
        def evs(dates):
            return [{"date": forms.parse_date(x)} for x in dates]
        months = forms.group_periods(evs(["2026 年 7 月", "2026 年 8 月 3 日", "2026 年 8 月 20 日", "2026 年 11 月"]))
        self.assertEqual([p["label"] for p in months], ["2026 年 7 月", "2026 年 8 月", "2026 年 11 月"])
        quarters = forms.group_periods(evs(["2025 年 2 月", "2025 年 3 月", "2026 年 8 月", "2026 年 9 月"]))
        self.assertEqual([p["label"] for p in quarters], ["2025 年 1〜3 月", "2026 年 7〜9 月"])   # 1 年を超えれば四半期
        many = forms.group_periods(evs([f"{y} 年 {m} 月" for y in (2024, 2025, 2026) for m in (1, 4, 7, 10)]), 4)
        self.assertLessEqual(len(many), 4)
        self.assertEqual([p["label"] for p in many], ["2024 年", "2025 年", "2026 年"])
        a, b = forms.period_bounds({"from": "2026 年 8 月", "to": "10 月"})
        self.assertTrue(forms.in_period(forms.parse_date("2026 年 10 月 31 日"), a, b))
        self.assertFalse(forms.in_period(forms.parse_date("2026 年 7 月 31 日"), a, b))


class TestFormsFlow(unittest.TestCase):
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

    def wait_status(self, rid, statuses, timeout=90):
        deadline = time.time() + timeout
        d = {}
        while time.time() < deadline:
            d = self.api(f"/api/research/{rid}")
            if d["research"]["status"] in statuses and not d["research"].get("job"):
                return d
            time.sleep(0.2)
        self.fail(f"調査が {statuses} になりません: {d.get('research', {}).get('status')}")

    def run_research(self, theme, form, **body) -> dict:
        r = self.api("/api/research", {"theme": theme, "form": form, "depth": "shallow", **body})
        self.assertNotIn("error", r, r)
        d = self.wait_status(r["research"]["id"], ("plan",))
        return d

    def section(self, r, kind):
        return [x for x in r["body"]["sections"] if x["kind"] == kind]

    # ------------------------------------------------------------ 比較表
    def test_01_compare_plan_report_excel_rerun_and_item(self):
        d = self.run_research("SkyEdge S-2 と SkyEdge S-1 の比較", "compare")
        r = d["research"]
        self.assertEqual(r["form"], "compare")
        self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["SkyEdge S-2", "SkyEdge S-1"])
        self.assertEqual(r["plan"]["items"], mock_llm.COMPARE_ITEMS)
        self.assertEqual(r["plan"]["aspects"][0]["question"], "SkyEdge S-2の給電方式・通信距離・保証期間・不具合は？")
        self.assertEqual(r["unit"], "対象")
        rid = r["id"]
        # 計画を直す: 項目を減らすと、対象の質問も作り直す。対象が 1 つでは始められない
        items = mock_llm.COMPARE_ITEMS[:2] + ["不具合"]
        r2 = self.api(f"/api/research/{rid}/plan", {"items": items}, method="PUT")["research"]
        self.assertEqual(r2["plan"]["items"], items)
        self.assertEqual(r2["plan"]["aspects"][1]["question"], "SkyEdge S-1の給電方式・通信距離・不具合は？")
        one = self.api(f"/api/research/{rid}/plan", {"aspects": r2["plan"]["aspects"][:1]}, method="PUT")["research"]
        res = self.api(f"/api/research/{rid}/start", {})
        self.assertEqual(res.get("_status"), 400)
        self.assertIn("2 つ以上", res["error"])
        self.api(f"/api/research/{rid}/plan", {"aspects": one["plan"]["aspects"] + [{"title": "SkyEdge S-1"}]},
                 method="PUT")
        n0 = len(mock_llm.RESEARCH_CALLS)
        self.api(f"/api/research/{rid}/start", {})
        d = self.wait_status(rid, ("done",))
        r = d["research"]
        self.assertLessEqual(r["calls"], r["budget"])
        kinds = [x["kind"] for x in r["body"]["sections"]]
        self.assertEqual(kinds, ["summary", "table", "aspect", "aspect", "missing"])
        self.assertEqual(r["body"]["sections"][0]["heading"], "違いの要旨")
        rows = forms.parse_table(self.section(r, "table")[0]["text"])
        self.assertEqual(rows[0], ["項目", "SkyEdge S-2", "SkyEdge S-1"])
        cell = {(row[0], rows[0][i]): row[i] for row in rows[1:] for i in range(1, len(row))}
        self.assertIn("AirFeed", cell[("給電方式", "SkyEdge S-2")])
        self.assertRegex(cell[("給電方式", "SkyEdge S-2")], r"\[S\d+\]")          # マスに出典
        self.assertEqual(cell[("給電方式", "SkyEdge S-1")], forms.EMPTY_CELL)     # 資料に無いマスは推測で埋めない
        self.assertIn("通信断", cell[("不具合", "SkyEdge S-1")])
        self.assertIn("「給電方式」: SkyEdge S-1 は資料に記載がありませんでした", r["report"])
        # 引用に無い数値の値は捨てる（報告書に入らない）
        self.assertNotIn(mock_llm.FAKE_VALUE, r["report"])
        self.assertTrue(any(f["data"].get("value") == mock_llm.FAKE_VALUE and not f["verified"] for f in d["facts"]))
        self.assertTrue(all(f["data"].get("target") in ("SkyEdge S-2", "SkyEdge S-1") for f in d["facts"]))
        self.assertEqual(r["stats"]["cells"], 6)
        self.assertGreaterEqual(r["stats"]["empty_cells"], 1)
        # 同じ段落は調査の中で 1 回だけ LLM に渡す
        prompts = [json.dumps(q["body"], ensure_ascii=False) for q in mock_llm.REQUESTS
                   if "[TASK:research_extract_compare]" in json.dumps(q["body"], ensure_ascii=False)]
        self.assertTrue(prompts)
        self.assertGreater(len(mock_llm.RESEARCH_CALLS), n0)

        # Excel: 比較表と出典の 2 シート。マスの右に出典の列。社外秘の印
        data, headers = self.api(f"/api/research/{rid}/export?format=xlsx", raw=True)
        self.assertIn("spreadsheetml", headers["Content-Type"])
        self.assertIn("%E3%80%90%E7%A4%BE%E5%A4%96%E7%A7%98", headers["Content-Disposition"])   # 【社外秘
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            wbx = z.read("xl/workbook.xml").decode()
            s1 = z.read("xl/worksheets/sheet1.xml").decode()
            s2 = z.read("xl/worksheets/sheet2.xml").decode()
        self.assertIn('name="比較表"', wbx)
        self.assertIn('name="出典"', wbx)
        self.assertIn("SkyEdge S-2 の出典", s1)
        self.assertIn(forms.EMPTY_CELL, s1)
        self.assertIn("AirFeed", s1)
        self.assertIn("【社外秘】", s1)
        self.assertIn("ySplit", s1)                                  # 見出し行を固定
        self.assertIn("社内資料", s2)
        res = self.api(f"/api/research/{rid}/export?format=bogus")
        self.assertEqual(res.get("_status"), 400)

        # 調べ直し: 回数はその対象の分を超えない・ほかの対象の事実は変わらない
        before = {f["id"] for f in d["facts"] if f["aspect"] != r["plan"]["aspects"][0]["id"]}
        target_sec = [x for x in r["body"]["sections"] if x["kind"] == "aspect"][1]
        calls0, n0 = r["calls"], len(mock_llm.RESEARCH_CALLS)
        a0 = r["plan"]["aspects"][0]["id"]
        res = self.api(f"/api/research/{rid}/aspects/{a0}/rerun", {})
        self.assertNotIn("error", res, res)
        job = res["research"]["job"]
        self.assertEqual(job["kind"], "rerun")
        self.assertEqual(res["research"]["needed"], job["allot"])
        d2 = self.wait_status(rid, ("done",))
        r2 = d2["research"]
        self.assertEqual(r2["job"], {})
        self.assertLessEqual(r2["calls"] - calls0, job["allot"])
        self.assertLessEqual(len(mock_llm.RESEARCH_CALLS) - n0, job["allot"])
        after = {f["id"] for f in d2["facts"] if f["aspect"] != a0}
        self.assertEqual(before, after)
        sec2 = [x for x in r2["body"]["sections"] if x["kind"] == "aspect"][1]
        self.assertEqual(sec2["key"], target_sec["key"])
        self.assertEqual(self.section(r2, "table")[0]["heading"], "比較表")

        # 追調査（項目を足す）: すべての対象でその項目だけを調べ、表に行が増える
        calls1 = r2["calls"]
        res = self.api(f"/api/research/{rid}/aspects", {"item": "保証期間"})
        self.assertNotIn("error", res, res)
        job = res["research"]["job"]
        self.assertEqual(job["kind"], "item")
        d3 = self.wait_status(rid, ("done",))
        r3 = d3["research"]
        self.assertLessEqual(r3["calls"] - calls1, job["allot"])
        self.assertEqual(r3["plan"]["items"][-1], "保証期間")
        rows = forms.parse_table(self.section(r3, "table")[0]["text"])
        self.assertEqual(rows[-1][0], "保証期間")
        self.assertIn("2 年", rows[-1][1])
        self.assertEqual(rows[-1][2], forms.EMPTY_CELL)
        dup = self.api(f"/api/research/{rid}/aspects", {"item": "保証期間"})
        self.assertEqual(dup.get("_status"), 400)

    # ------------------------------------------------------------ 時系列
    def test_02_timeline_report_rerun_and_add(self):
        d = self.run_research("SkyEdge S-2 の不具合の経緯", "timeline")
        r = d["research"]
        self.assertEqual(r["form"], "timeline")
        self.assertEqual(r["plan"]["subject"], "SkyEdge S-2")
        self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["不具合", "対策"])
        rid = r["id"]
        # 計画を直す: 出来事の種類を足すと、質問は年表の対象から作る
        aspects = r["plan"]["aspects"] + [{"title": "予定"}]
        r2 = self.api(f"/api/research/{rid}/plan", {"aspects": aspects, "period": {"from": "2016 年", "to": ""}},
                      method="PUT")["research"]
        self.assertEqual(r2["plan"]["aspects"][2]["question"], "SkyEdge S-2について、予定はいつ何があったか？")
        self.assertEqual(r2["plan"]["period"], {"from": "2016 年", "to": ""})
        self.api(f"/api/research/{rid}/start", {})
        d = self.wait_status(rid, ("done",))
        r = d["research"]
        self.assertLessEqual(r["calls"], r["budget"])
        kinds = [x["kind"] for x in r["body"]["sections"]]
        self.assertEqual(kinds[:2], ["summary", "timeline"])
        self.assertEqual(kinds[-1], "missing")
        self.assertTrue(set(kinds[2:-1]) == {"period"}, kinds)
        rows = forms.parse_table(self.section(r, "timeline")[0]["text"])[1:]
        dates = [forms.parse_date(row[0]) for row in rows]
        self.assertTrue(all(dates), rows)
        keys = [forms.date_sort(x) for x in dates]
        self.assertEqual(keys, sorted(keys))                       # 日付順
        labels = [row[0] for row in rows]
        self.assertTrue(any(lab.endswith(forms.INFERRED) for lab in labels), labels)   # 年の無い日付は推定
        self.assertTrue(any(lab.startswith("2026 年 9 月 10 日") for lab in labels), labels)
        self.assertTrue(any("2026-07" in row[2] for row in rows), rows)                 # 資料での書き方
        self.assertFalse(any(lab.startswith("2015") for lab in labels), labels)          # 期間（2016 年〜）の外
        self.assertIn("期間（2016 年〜終わり）の外の出来事", r["report"])
        self.assertTrue(any(row[2] == "11 月 18〜19 日" for row in rows), rows)          # 資料の書き方のまま
        periods = self.section(r, "period")
        self.assertTrue(all(p["rows"] and all("refs" in x for x in p["rows"]) for p in periods))
        self.assertEqual(sum(len(p["rows"]) for p in periods), r["stats"]["events"])
        self.assertGreater(r["stats"]["inferred"], 0)
        # 調べ直し: ほかの種類の事実は変わらない
        a0 = r["plan"]["aspects"][0]["id"]
        before = {f["id"] for f in d["facts"] if f["aspect"] != a0}
        calls0 = r["calls"]
        res = self.api(f"/api/research/{rid}/aspects/{a0}/rerun", {})
        job = res["research"]["job"]
        d2 = self.wait_status(rid, ("done",))
        self.assertLessEqual(d2["research"]["calls"] - calls0, job["allot"])
        self.assertEqual(before, {f["id"] for f in d2["facts"] if f["aspect"] != a0})
        # 追調査（出来事の種類を足す）
        res = self.api(f"/api/research/{rid}/aspects", {"title": "決定事項"})
        self.assertNotIn("error", res, res)
        d3 = self.wait_status(rid, ("done",))
        self.assertEqual(d3["research"]["plan"]["aspects"][-1]["title"], "決定事項")
        self.assertEqual(d3["research"]["plan"]["aspects"][-1]["status"], "done")
        # 時期の節は書き直せる。年表（プログラムで組んだ表）は書き直せない
        res = self.api(f"/api/research/{rid}/sections/timeline/rewrite", {"instruction": "短く"})
        self.assertEqual(res.get("_status"), 400)

    # ------------------------------------------------------------ 概要の調べ直し・取りやめ
    def test_03_overview_rerun_keeps_other_sections(self):
        r = self.api("/api/research", {"theme": "SkyEdge S-2 の品質問題", "form": "overview", "depth": "shallow"})
        rid = r["research"]["id"]
        self.wait_status(rid, ("plan",))
        self.api(f"/api/research/{rid}/start", {})
        d = self.wait_status(rid, ("done",))
        r = d["research"]
        # 人が手直しした節は、ほかの観点を調べ直してもそのまま
        aspects = r["plan"]["aspects"]
        key_edit, a_redo = aspects[0]["id"], aspects[1]["id"]
        self.api(f"/api/research/{rid}/sections/{key_edit}", {"text": "人が直した文です。[S1]"}, method="PUT")
        before = {f["id"] for f in d["facts"] if f["aspect"] != a_redo}
        calls0 = self.api(f"/api/research/{rid}")["research"]["calls"]
        res = self.api(f"/api/research/{rid}/aspects/{a_redo}/rerun", {})
        job = res["research"]["job"]
        d2 = self.wait_status(rid, ("done",))
        r2 = d2["research"]
        self.assertLessEqual(r2["calls"] - calls0, job["allot"])
        self.assertEqual(before, {f["id"] for f in d2["facts"] if f["aspect"] != a_redo})
        kept = next(x for x in r2["body"]["sections"] if x["key"] == key_edit)
        self.assertTrue(kept["edited"])
        self.assertRegex(kept["text"], r"^人が直した文です。\[S\d+\]$")
        cited = set(__import__("re").findall(r"\[(S\d+)\]", kept["text"]))
        self.assertTrue(cited <= {s["ref"] for s in r2["sources"]})
        # 観点を足して追調査
        res = self.api(f"/api/research/{rid}/aspects", {"title": "保守サービス"})
        self.assertNotIn("error", res, res)
        d3 = self.wait_status(rid, ("done",))
        self.assertIn("## 保守サービス", d3["research"]["report"])
        res = self.api(f"/api/research/{rid}/aspects", {"title": "保守サービス"})
        self.assertEqual(res.get("_status"), 400)
        # 調査中でなければ取りやめられる（始まる前の job を止めると元に戻る）
        research.RUNNER.wait_idle(30)
        with db._write_lock:
            cur = research.get(rid)
            n_aspects = len(cur["plan"]["aspects"])
        research.RUNNER.request_stop("__none__")
        orig_enqueue = research.RUNNER.enqueue
        research.RUNNER.enqueue = lambda _rid: None          # 順番待ちのまま止める
        try:
            self.api(f"/api/research/{rid}/aspects", {"title": "価格"})
            self.assertEqual(self.api(f"/api/research/{rid}")["research"]["status"], "queued")
            self.api(f"/api/research/{rid}/stop", {})
        finally:
            research.RUNNER.enqueue = orig_enqueue
        cur = self.api(f"/api/research/{rid}")["research"]
        self.assertEqual(cur["status"], "done")
        self.assertEqual(cur["job"], {})
        self.assertEqual(len(cur["plan"]["aspects"]), n_aspects)


if __name__ == "__main__":
    unittest.main()

"""調査のひな形と、報告書の自動の更新（v0.17.0）のテスト。

  - 部品（LLM なし）: 次の予定の時刻（毎日・毎週・毎月の月末）・予定の言い方・自動の更新の回数の割り当て
    （深さの上限の半分・観点ごとに 1 回＋執筆は下回らない・その日の残りが足りなければ翌日・Web を省く）
  - 通し（モック LLM + 実 HTTP サーバー。時計は tick(now) に渡して進める）:
      * ひな形: 最初の 3 つ（概要・比較表・時系列）を使う（空欄だけ入れて計画待ちになり、LLM は使わない）・
        書き出しと読み込み（範囲はフォルダ名だけ）・名前を変える・消す・入れ直す・報告書から作る（空欄）
      * 自動の更新: 予定の時刻に新しい文書が無ければ「変化なし」（LLM 0 回）→ 関係する文書が増えたら次の版
        （回数は上限の内。1 日の使用量に数える。画面の知らせ）→ 関係の無い文書だけなら版を作らない →
        止まっていた間の予定は起動時に 1 回だけ（「前回の予定に間に合わず、起動時に更新」）→ その日の上限で翌日に
        回す → 相談の回答中は待つ → 置き場に Word を置く（社外秘は確かめる）→ 調査を消すと予定も消える
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research, research_auto  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

UNRELATED = "# 社員食堂のお知らせ\n\n来月から社員食堂の定食の価格を改定します。麺類は据え置きです。\n"
RELATED = ("# SkyEdge S-2 出荷後の品質報告（12 月）\n\n"
           "SkyEdge S-2 の品質: 12 月の出荷分で通信断の不具合が 2 件ありました。\n\n"
           "SkyEdge S-2 の経緯: 品質保証部はファームウェア 2.4 を全数に配布しました。\n")
RELATED2 = ("# SkyEdge S-2 の追加の対策\n\n"
            "SkyEdge S-2 の品質: 品質保証部は 1 月に通信モジュールの検査を全数に広げました。\n")
RELATED3 = ("# SkyEdge S-2 の顧客説明\n\n"
            "SkyEdge S-2 の経緯: 営業部は 2 月に北浜電機へ対策の結果を説明しました。\n")


def ts(y, mo, d, h=0, mi=0) -> float:
    return datetime(y, mo, d, h, mi).timestamp()


class TestSchedule(unittest.TestCase):
    def test_next_run(self):
        # 2026-12-14 は月曜
        weekly = {"every": "weekly", "weekday": 0, "time": "08:00"}
        self.assertEqual(research_auto.next_run(weekly, ts(2026, 12, 14, 7)), ts(2026, 12, 14, 8))
        self.assertEqual(research_auto.next_run(weekly, ts(2026, 12, 14, 8)), ts(2026, 12, 21, 8))   # ちょうどは次の週
        self.assertEqual(research_auto.next_run(weekly, ts(2026, 12, 16, 9)), ts(2026, 12, 21, 8))
        daily = {"every": "daily", "time": "18:30"}
        self.assertEqual(research_auto.next_run(daily, ts(2026, 12, 14, 18, 29)), ts(2026, 12, 14, 18, 30))
        self.assertEqual(research_auto.next_run(daily, ts(2026, 12, 31, 19)), ts(2027, 1, 1, 18, 30))
        monthly = {"every": "monthly", "day": 31, "time": "8:00"}
        self.assertEqual(research_auto.next_run(monthly, ts(2027, 1, 31, 9)), ts(2027, 2, 28, 8))    # 月末に寄せる
        self.assertEqual(research_auto.next_run(monthly, ts(2027, 2, 28, 9)), ts(2027, 3, 31, 8))
        self.assertEqual(research_auto.label_of(weekly), "毎週 月曜 8:00")
        self.assertEqual(research_auto.label_of(monthly), "毎月 31 日 8:00")
        with self.assertRaises(ValueError):
            research_auto.next_run({"every": "daily", "time": "25:00"}, ts(2026, 12, 14))

    def test_auto_allot(self):
        def r(depth, n, web=0):
            aspects = [{"id": f"a{i}", "title": f"観点{i}", "web": i < web} for i in range(n)]
            return {"depth": depth, "form": "overview", "plan": {"aspects": aspects}}
        # 標準・観点 6・新しい文書 20 件: 上限 13（深さの上限 26 の半分）に収める → 観点ごとに 1 回＋執筆 7
        got = research.auto_allot(r("standard", 6), 20, False, 13, 60)
        self.assertEqual((got["allot"], got["per"]), (13, 1))
        self.assertTrue(got["notes"])
        # 深い・観点 8: 上限 21 → 観点ごとに 1 回（2 回なら 25 回）
        got = research.auto_allot(r("deep", 8), 20, False, 21, 60)
        self.assertEqual((got["allot"], got["per"]), (17, 1))
        # 浅い・観点 4: 上限 5 では執筆もできないため、観点ごとに 1 回＋執筆（9 回）までは使う
        got = research.auto_allot(r("shallow", 4), 3, False, 5, 60)
        self.assertEqual(got["allot"], 9)
        # その日の残りが足りなければ翌日に回す
        with self.assertRaises(research.Deferred):
            research.auto_allot(r("standard", 6), 3, False, 13, 12)
        # Web の分が入らなければ、Web を省く
        got = research.auto_allot(r("standard", 6, web=2), 3, True, 13, 60)
        self.assertFalse(got["web"])
        got = research.auto_allot(r("standard", 6, web=2), 3, True, 40, 60)
        self.assertTrue(got["web"])


class TestAutoFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        tmp = Path(cls.tmp.name)
        config.CONFIG_FILE = tmp / "config.json"
        db.set_data_dir(tmp / "data")
        INDEX.loaded_for = None
        cls.outdir = tmp / "置き場"
        cls.outdir.mkdir()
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
        research_auto.STARTED_AT = ts(2026, 1, 1)      # 予定の時刻にアプリが動いていた（間に合った）ことにする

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
    def upload(cls, name, text, folder="自動テスト", sensitivity="public") -> str:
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

    def tick(self, now):
        out = research_auto.tick(now)
        research.RUNNER.wait_idle(60)
        return out

    def sched(self, rid):
        return self.api(f"/api/research/{rid}")["research"]["schedule"]

    # ------------------------------------------------------------ ひな形
    def test_01_builtin_templates(self):
        ts_ = self.api("/api/research")["templates"]
        names = [t["name"] for t in ts_]
        self.assertEqual(names, ["顧客の概要と取引の経緯", "製品の比較", "不具合・案件の経緯"])
        by = {t["builtin"]: t for t in ts_}
        self.assertEqual([b["label"] for b in by["compare"]["blanks"]], ["製品A", "製品B"])
        n_calls = len(mock_llm.RESEARCH_CALLS)

        # 概要: 空欄（顧客）だけを入れると、計画待ちの調査ができる（計画の LLM は使わない）
        res = self.api(f"/api/research/templates/{by['customer']['id']}/use", {"values": {}})
        self.assertEqual(res.get("_status"), 400)
        self.assertIn("顧客", res["error"])
        r = self.api(f"/api/research/templates/{by['customer']['id']}/use", {"values": {"顧客": "北浜電機"}})["research"]
        self.assertEqual(r["status"], "plan")
        self.assertEqual(r["theme"], "北浜電機の概要と取引の経緯")
        self.assertEqual(len(r["plan"]["aspects"]), 6)
        self.assertTrue(all("北浜電機" in a["question"] and "［" not in a["question"] for a in r["plan"]["aspects"]))
        self.assertEqual(r["calls"], 0)
        self.assertEqual(r["origin"]["kind"], "template")
        d = self.api(f"/api/research/{r['id']}")["research"]
        self.assertIn("ひな形「顧客の概要と取引の経緯」から", "\n".join(x["text"] for x in self.api(f"/api/research/{r['id']}")["log"]))
        self.assertEqual(d["needed"], research.calls_needed("standard", 6))

        # 比較表: 対象 2 つ・項目 6 つ。質問は対象と項目から作る
        r = self.api(f"/api/research/templates/{by['compare']['id']}/use",
                     {"values": {"製品A": "SkyEdge S-2", "製品B": "SkyEdge S-1"}})["research"]
        self.assertEqual([a["title"] for a in r["plan"]["aspects"]], ["SkyEdge S-2", "SkyEdge S-1"])
        self.assertEqual(len(r["plan"]["items"]), 6)
        self.assertIn("SkyEdge S-2の概要・仕様・性能", r["plan"]["aspects"][0]["question"])

        # 時系列: 年表の対象と出来事の種類（質問は対象から作る）。始めて報告書まで進む
        r = self.api(f"/api/research/templates/{by['timeline']['id']}/use",
                     {"values": {"対象": "SkyEdge S-2"}, "depth": "shallow"})["research"]
        self.assertEqual(r["plan"]["subject"], "SkyEdge S-2")
        self.assertEqual(r["plan"]["aspects"][0]["question"], research.event_question("SkyEdge S-2", "発生・発覚"))
        self.assertEqual(len(mock_llm.RESEARCH_CALLS), n_calls)            # ここまで LLM は 0 回
        self.api(f"/api/research/{r['id']}/start", {})
        d = self.wait_status(r["id"], ("done",))
        self.assertTrue(d["research"]["report"])
        self.assertNotIn("plan", mock_llm.RESEARCH_CALLS[n_calls:])        # 計画の呼び出しは無い
        self.assertLessEqual(d["research"]["calls"], d["research"]["budget"])

        # 使ったひな形が先頭に来る
        self.assertEqual(self.api("/api/research/templates")["templates"][0]["builtin"], "timeline")

    def test_02_export_import_rename_delete(self):
        by = {t["builtin"]: t for t in self.api("/api/research/templates")["templates"]}
        data, headers = self.api(f"/api/research/templates/{by['compare']['id']}/export", raw=True)
        self.assertIn("attachment", headers["Content-Disposition"])
        exp = json.loads(data.decode("utf-8"))
        self.assertEqual(exp["kind"], research_auto.EXPORT_KIND)
        self.assertEqual(set(exp["scope"]), {"folders", "tags"})          # 個別の文書は持たない
        self.assertNotIn("facts", exp)
        got = self.api("/api/research/templates", {"import": exp})
        t = got["template"]
        self.assertEqual(t["name"], "製品の比較（2）")                     # 同じ名前には番号を付ける
        self.assertEqual(t["plan"], by["compare"]["plan"])
        self.assertEqual(t["builtin"], "")
        bad = self.api("/api/research/templates", {"import": {"name": "x"}})
        self.assertEqual(bad.get("_status"), 400)
        t = self.api(f"/api/research/templates/{t['id']}", {"name": "製品の比較（営業向け）"}, method="PUT")["template"]
        self.assertEqual(t["name"], "製品の比較（営業向け）")
        self.api(f"/api/research/templates/{t['id']}", method="DELETE")
        self.api(f"/api/research/templates/{by['customer']['id']}", method="DELETE")
        names = [x["name"] for x in self.api("/api/research/templates")["templates"]]
        self.assertNotIn("製品の比較（営業向け）", names)
        self.assertNotIn("顧客の概要と取引の経緯", names)                   # 消した最初のひな形は戻らない
        got = self.api("/api/research/templates/restore", {})
        self.assertEqual(got["added"], 1)
        self.assertIn("顧客の概要と取引の経緯", [x["name"] for x in got["templates"]])

    def test_03_template_from_report(self):
        d = self.finished("SkyEdge S-2 の品質問題", scope={"folders": ["社内/品質"], "doc_ids": ["x"]})
        rid = d["research"]["id"]
        draft = self.api(f"/api/research/{rid}/template")["draft"]
        self.assertIn("SkyEdge S-2", [c["text"] for c in draft["candidates"]])
        self.assertEqual(draft["scope"], ["社内/品質"])
        bad = self.api("/api/research/templates", {"from": rid, "blanks": [{"text": "無い言葉", "label": "製品"}]})
        self.assertEqual(bad.get("_status"), 400)
        t = self.api("/api/research/templates", {"from": rid, "name": "製品の品質問題",
                                                 "blanks": [{"text": "SkyEdge S-2", "label": "製品"}]})["template"]
        self.assertEqual(t["theme"], "［製品］ の品質問題")
        self.assertEqual([b["label"] for b in t["blanks"]], ["製品"])
        self.assertEqual(t["scope"], {"folders": ["社内/品質"], "tags": []})
        self.assertTrue(all("SkyEdge S-2" not in a["question"] for a in t["plan"]["aspects"]))
        n = len(mock_llm.RESEARCH_CALLS)
        r = self.api(f"/api/research/templates/{t['id']}/use", {"values": {"製品": "SkyEdge S-1"}})["research"]
        self.assertEqual(r["theme"], "SkyEdge S-1 の品質問題")
        self.assertEqual(r["status"], "plan")
        self.assertEqual(len(r["plan"]["aspects"]), len([a for a in d["research"]["plan"]["aspects"] if not a.get("skip")]))
        self.assertEqual(len(mock_llm.RESEARCH_CALLS), n)

    # ------------------------------------------------------------ 自動の更新
    def test_04_schedule_flow(self):
        self.upload("始まり.md", RELATED.replace("12 月", "11 月").replace("2 件", "1 件"))
        d = self.finished("SkyEdge S-2 の品質問題", scope={"folders": ["自動テスト"]})
        r = d["research"]
        rid = r["id"]
        self.assertEqual(r["version"], 1)
        self.assertIsNone(r["schedule"])
        mon7 = ts(2026, 12, 14, 7)
        s = research_auto.set_schedule(rid, {"every": "weekly", "weekday": 0, "time": "8:00",
                                             "export": {"dir": str(self.outdir)}}, now=mon7)
        self.assertEqual(s["next_at"], ts(2026, 12, 14, 8))
        self.assertEqual(s["label"], "毎週 月曜 8:00")
        row = next(x for x in self.api("/api/research")["research"] if x["id"] == rid)
        self.assertEqual(row["schedule"]["label"], "毎週 月曜 8:00")

        # 予定の前は何もしない
        self.assertEqual(self.tick(ts(2026, 12, 14, 7, 59)), [])
        # 予定の時刻: 新しい文書が無い → 変化なし（LLM 0 回）。次の予定は翌週
        n = len(mock_llm.RESEARCH_CALLS)
        out = self.tick(ts(2026, 12, 14, 8, 0) + 20)
        self.assertEqual([o["status"] for o in out], ["nochange"])
        self.assertEqual(len(mock_llm.RESEARCH_CALLS), n)
        s = self.sched(rid)
        self.assertEqual(s["last"]["status"], "nochange")
        self.assertFalse(s["last"]["late"])
        self.assertEqual(s["next_at"], ts(2026, 12, 21, 8))
        self.assertEqual(self.api(f"/api/research/{rid}")["research"]["version"], 1)

        # 関係する文書が増えた → 次の版。回数は 1 回の上限の内・その日の使用量に数える・置き場に Word
        self.upload("12月.md", RELATED)
        self.upload("対策.md", RELATED2)
        now = ts(2026, 12, 21, 8, 1)
        out = self.tick(now)
        self.assertEqual([o["status"] for o in out], ["running"])
        d = self.wait_status(rid, ("done",))
        r = d["research"]
        self.assertEqual(r["version"], 2)
        s = r["schedule"]
        self.assertEqual(s["last"]["status"], "updated")
        self.assertEqual(s["last"]["version"], 2)
        self.assertGreater(s["last"]["facts"], 0)
        cap = max(research.budget_for(config.load_config(), "shallow") // 2,
                  sum(1 for a in r["plan"]["aspects"] if not a.get("skip")) + research.writing_calls(
                      "overview", sum(1 for a in r["plan"]["aspects"] if not a.get("skip"))))
        self.assertLessEqual(s["last"]["calls"], cap)
        self.assertEqual(research_auto.usage_today(now), s["last"]["calls"])
        self.assertEqual(s["next_at"], ts(2026, 12, 28, 8))
        files = sorted(p.name for p in self.outdir.iterdir())
        self.assertEqual(len(files), 1)
        self.assertRegex(files[0], r"_第2版_\d{4}-\d{2}-\d{2}\.docx$")        # 日付は置いた日
        self.assertEqual(s["last"]["files"], files)
        brief = self.api("/api/status")["research"]
        self.assertEqual(brief["auto"][rid]["status"], "updated")
        self.assertIn("自動の更新", "\n".join(x["stage"] for x in self.api(f"/api/research/{rid}")["log"]))

        # 関係の無い文書だけが増えた → LLM は使わず、版も作らない（次からはその文書を新しい文書に数えない）
        self.upload("食堂.md", UNRELATED)
        out = self.tick(ts(2026, 12, 28, 8, 1))
        self.assertEqual([o["status"] for o in out], ["running"])
        d = self.wait_status(rid, ("done",))
        self.assertEqual(d["research"]["version"], 2)
        self.assertEqual(d["research"]["schedule"]["last"]["status"], "nochange")
        self.assertEqual(d["research"]["news"]["new"], [])
        self.assertEqual(len(list(self.outdir.iterdir())), 1)               # 変化が無ければ置かない

        # 止まっていた間の予定（3 週分）は、起動時に 1 回だけ。「前回の予定に間に合わず、起動時に更新」
        self.upload("顧客説明.md", RELATED3)
        research_auto.STARTED_AT = ts(2027, 1, 20, 9)
        try:
            out = self.tick(ts(2027, 1, 20, 9, 0) + 5)
            self.assertEqual([o["status"] for o in out], ["running"])
            self.assertTrue(out[0]["late"])
            d = self.wait_status(rid, ("done",))
            s = d["research"]["schedule"]
            self.assertTrue(s["last"]["late"])
            self.assertEqual(s["last"]["status"], "updated")
            self.assertEqual(s["next_at"], ts(2027, 1, 25, 8))
            self.assertEqual(self.tick(ts(2027, 1, 20, 9, 5)), [])        # もう 1 回はしない
            self.assertIn(research_auto.LATE_NOTE, "\n".join(x["text"] for x in self.api(f"/api/research/{rid}")["log"]))
        finally:
            research_auto.STARTED_AT = ts(2026, 1, 1)

        # 記録（新しい順）
        hist = d["research"]["schedule"]["history"]
        self.assertEqual([h["status"] for h in hist[:4]], ["updated", "nochange", "updated", "nochange"])
        self.api(f"/api/research/{rid}/schedule", method="DELETE")

    def test_05_daily_limit_and_busy(self):
        self.upload("始まり2.md", RELATED.replace("12 月", "10 月"), folder="上限テスト")
        d = self.finished("SkyEdge S-2 の品質問題", scope={"folders": ["上限テスト"]})
        rid = d["research"]["id"]
        research_auto.set_schedule(rid, {"every": "daily", "time": "9:00"}, now=ts(2027, 3, 1, 8))
        self.upload("12月2.md", RELATED.replace("2 件", "4 件").replace("2.4", "2.5"), folder="上限テスト")
        self.api("/api/config", {"research": {"auto_daily_limit": 5}})
        try:
            n = len(mock_llm.RESEARCH_CALLS)
            out = self.tick(ts(2027, 3, 1, 9, 1))
            self.assertEqual([o["status"] for o in out], ["deferred"])
            self.assertEqual(len(mock_llm.RESEARCH_CALLS), n)
            s = self.sched(rid)
            self.assertIn("翌日", s["last"]["note"])
            self.assertEqual(s["next_at"], ts(2027, 3, 2, 9))
        finally:
            self.api("/api/config", {"research": {"auto_daily_limit": 60}})
        # 相談の回答中は待つ（待ちすぎたら始める）
        INDEXER.chat_active += 1
        try:
            self.assertEqual(self.tick(ts(2027, 3, 2, 9, 1)), [])
            self.assertEqual(self.sched(rid)["last"]["status"], "deferred")
            out = research_auto.tick(ts(2027, 3, 2, 9, 1) + research_auto.BUSY_WAIT_MAX + 60)
            self.assertEqual([o["status"] for o in out], ["running"])
        finally:
            INDEXER.chat_active -= 1
        d = self.wait_status(rid, ("done",))
        self.assertEqual(d["research"]["schedule"]["last"]["status"], "updated")

    def test_06_internal_export_confirm_and_delete(self):
        d = self.finished("SkyEdge S-2 の品質問題", scope={"folders": ["社内/品質"]})
        rid = d["research"]["id"]
        self.assertEqual(d["research"]["sensitivity"], "internal")
        body = {"every": "monthly", "day": 31, "time": "8:00", "export": {"dir": str(self.outdir)}}
        res = self.api(f"/api/research/{rid}/schedule", body, method="PUT")
        self.assertTrue(res["need_confirm"])                              # 確かめるまで予定は付けない
        self.assertIn("社外秘", res["message"])
        self.assertIsNone(research_auto.get_schedule(rid))
        res = self.api(f"/api/research/{rid}/schedule", {**body, "export": {"dir": "relative/path"}}, method="PUT")
        self.assertEqual(res.get("_status"), 400)
        res = self.api(f"/api/research/{rid}/schedule", {**body, "export": {"dir": str(self.outdir), "confirm": True}},
                       method="PUT")
        s = res["research"]["schedule"]
        self.assertTrue(s["export"]["confirmed"])
        self.assertEqual(s["label"], "毎月 31 日 8:00")
        # 同じフォルダのまま時刻だけ変えるときは、もう一度は聞かない
        res = self.api(f"/api/research/{rid}/schedule", {**body, "time": "9:30"}, method="PUT")
        self.assertNotIn("error", res, res)
        res = self.api(f"/api/research/{rid}/schedule", method="DELETE")
        self.assertIsNone(res["research"]["schedule"])
        research_auto.set_schedule(rid, {"every": "daily"}, now=ts(2027, 1, 1))
        self.api(f"/api/research/{rid}/delete", {})
        self.assertIsNone(research_auto.get_schedule(rid))


if __name__ == "__main__":
    unittest.main()

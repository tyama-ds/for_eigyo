"""実際の LLM の点検・LLM を呼んだ記録・近い引用（v0.19.0。research_check.py・research.check_quote）のテスト。

  - 部品: 近い引用（一字違いは本文の言葉に差し替えて使う・数字や打ち消しが違えば落とす・別の文は落とす・
    「…」で省いた引用は扱わない）・事実の番号の指示を外す・段落の数の設定
  - 通し（モック LLM + 実 HTTP サーバー）: 偽の LLM に遅れ・形の崩れ・番号を付けない癖を入れて点検を流し、
      * カードの数字（呼び出しの回数・秒数・形の崩れ・落ちた事実と近い引用・番号を付けた割合・見込み）が記録と合う
      * おすすめ 4 つが出て、押したときだけ設定が変わる（自動の更新の時刻も夜へ移る）
      * 調査ごとの「LLM を呼んだ記録」（仕事・秒数・形）が見られる
      * 近い引用で使った事実の引用は本文の言葉。数字の違う近い引用は落ち、［使う］で本文の言葉になり、取り消すと戻る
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
from docvault import research_check as check  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.retrieval import INDEX, load_chunks  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TEXT = ("2024年3月、仙台工場で熱処理炉の温度異常が発生し、出荷前検査で不良品が12件見つかった。"
        "品質保証部は原因を調査し、炉の熱電対の劣化と判断した。4月に熱電対を交換し、再発防止策として月次の点検を追加した。")


class TestNearQuote(unittest.TestCase):
    def test_exact_and_near(self):
        ok, quote, near = research.check_quote("出荷前検査で不良品が12件見つかった", TEXT)
        self.assertEqual((ok, near), (True, None))
        ok, quote, near = research.check_quote("出荷前の検査で不良品が12件見つかった", TEXT)   # 一字足した言い換え
        self.assertTrue(ok)
        self.assertEqual(quote, "出荷前検査で不良品が12件見つかった。")                       # 本文の言葉に差し替える
        self.assertTrue(near["used"])
        self.assertEqual(near["llm"], "出荷前の検査で不良品が12件見つかった")
        self.assertGreaterEqual(near["score"], research.NEAR_USE)
        self.assertTrue(research.quote_in(quote, TEXT))

    def test_number_and_negation_are_dropped(self):
        ok, quote, near = research.check_quote("仙台工場で熱処理炉の温度異常が発生し、出荷前検査で不良品が15件見つかった", TEXT)
        self.assertFalse(ok)
        self.assertEqual(near["why"], "num")
        self.assertFalse(near["used"])
        self.assertIn("12件", near["span"])                                # 人が見比べる本文の区間
        self.assertEqual(quote, "仙台工場で熱処理炉の温度異常が発生し、出荷前検査で不良品が15件見つかった")   # 落とす事実は LLM の言葉のまま
        ok, _, near = research.check_quote("品質保証部は原因を調査せず、炉の熱電対の劣化と判断した", TEXT)
        self.assertFalse(ok)
        self.assertEqual(near["why"], "neg")

    def test_middle_and_far(self):
        ok, _, near = research.check_quote("仙台工場の熱処理炉で温度異常が発生し、出荷前検査で不良品が12件見つかりました", TEXT)
        self.assertFalse(ok)                                               # 0.7〜0.9: 落として「近い」の印
        self.assertTrue(research.NEAR_SHOW <= near["score"] < research.NEAR_USE)
        self.assertEqual(near["why"], "")
        self.assertEqual(research.check_quote("品質保証部は原因を調べて、炉の熱電対が古くなったためと結論づけた", TEXT)[2], None)
        self.assertEqual(research.check_quote("この文は段落にありません（作り話の引用）。", TEXT), (False, "この文は段落にありません（作り話の引用）。", None))
        self.assertIsNone(research.near_quote("出荷前の検査で…12件見つかった", TEXT))      # 省いた引用は順に探す確認だけ

    def test_span_is_not_cut_inside_a_word(self):
        ok, quote, near = research.check_quote("熱電対を交換し、再発防止策として月次点検を追加", TEXT)
        self.assertTrue(ok)
        self.assertEqual(quote, "熱電対を交換し、再発防止策として月次の点検を追加した。")     # 句読点まで広げる（数字はまたがない）
        text = "概要\n技術と体制\nセンサー事業の立ち上げを主導したのは CTO の柏木周平。次の話。"
        ok, quote, _ = research.check_quote("センサー事業の立ち上げを主導したのは CTO の柏木周平とのこと。", text)
        self.assertEqual((ok, quote), (True, "センサー事業の立ち上げを主導したのは CTO の柏木周平。"))   # 前の行の見出しは入れない
        # 文の終わりをまたいだ切れ端（次の文の頭）は入れない（v0.20.0）
        text = "主要取引先 制御盤大手の北浜電機、食品機械のむつみ食品機械。北浜電機とは 2021 年に資本業務提携を結んだ。"
        near = research.near_quote("制御盤大手の北浜電機、食品機械のむつみ食品機械とのこと。", text)
        self.assertEqual(near["span"], "制御盤大手の北浜電機、食品機械のむつみ食品機械。")

    def test_drop_fact_rules(self):
        p = "[TASK:research_section]\n# 書き方\n- 出典番号に続けて、事実の番号を {F3} のように付ける\n- 簡潔に書く"
        self.assertEqual(research.drop_fact_rules(p), "[TASK:research_section]\n# 書き方\n- 簡潔に書く")


class TestSelftestFlow(unittest.TestCase):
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
        cls.slow = check.SLOW

    @classmethod
    def tearDownClass(cls):
        mock_llm.FACT_NUMS[0] = True
        mock_llm.NEAR[0] = False
        mock_llm.DELAY[0] = 0.0
        mock_llm.BROKEN_EVERY[0] = 0
        check.SLOW = cls.slow
        research.RUNNER.wait_idle(30)
        INDEXER.wait_idle(30)
        cls.server.shutdown()
        cls.mock_server.shutdown()
        db.close()
        cls.tmp.cleanup()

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

    def test_01_options(self):
        out = self.api("/api/research/selftest")
        self.assertEqual(out["selftests"], [])
        self.assertEqual([t["key"] for t in out["templates"]], ["customer", "compare", "timeline"])
        self.assertTrue(all(t["blanks"] for t in out["templates"]))
        self.assertIn("社内/品質", [f["path"] for f in out["folders"]])
        bad = self.api("/api/research/selftest", {"folder": "無いフォルダ", "templates": ["customer"]})
        self.assertEqual(bad["_status"], 400)
        bad = self.api("/api/research/selftest", {"folder": "", "templates": ["customer"], "values": {}})
        self.assertIn("顧客", bad["error"])                       # 空欄を入れていない
        self.assertFalse(db.query("SELECT 1 FROM research"))       # 失敗した点検は調査を残さない

    def test_02_selftest_card(self):
        mock_llm.FACT_NUMS[0] = False          # 番号を付けない LLM
        mock_llm.NEAR[0] = True                # 一字の言い換え・数字の違う引用を混ぜる
        mock_llm.DELAY[0] = 0.05               # 遅い LLM（しきい値はテストで下げる）
        mock_llm.BROKEN_EVERY[0] = 2           # 抜き出しの 2 回に 1 回、読めない答え
        check.SLOW = 0.01
        out = self.api("/api/research/selftest", {
            "folder": "", "templates": ["timeline", "customer"],
            "values": {"customer": {"顧客": "青嶺製作所"}, "timeline": {"対象": "熱処理炉"}}})
        self.assertNotIn("error", out, out)
        st = out["selftest"]
        self.assertEqual(st["status"], "running")
        self.assertEqual(st["templates"], ["customer", "timeline"])          # 並びは標準の順
        self.assertEqual(len(st["research_ids"]), 2)
        self.assertEqual(st["llm"]["model"], "local-chat")                  # 社外秘を含む範囲 → ローカル
        again = self.api("/api/research/selftest", {"folder": "", "templates": ["customer"],
                                                    "values": {"customer": {"顧客": "青嶺製作所"}}})
        self.assertEqual(again["_status"], 400)
        self.assertIn("点検の途中", again["error"])
        deadline = time.time() + 180
        while time.time() < deadline:
            st = self.api(f"/api/research/selftest/{st['id']}")["selftest"]
            if st["status"] == "done":
                break
            self.assertTrue(st["progress"])
            time.sleep(0.3)
        self.assertEqual(st["status"], "done")
        res = st["result"]
        type(self).st = st
        self.assertEqual(len(res["themes"]), 2)
        self.assertTrue(all(t["title"].startswith("点検:") and t["status"] == "done" for t in res["themes"]))
        # 呼び出しの記録と合う
        n = sum(len(db.query("SELECT 1 FROM research_calls WHERE research_id=?", (rid,))) for rid in st["research_ids"])
        self.assertEqual(res["calls"]["n"], n)
        self.assertEqual(n, sum(research.get(rid)["calls"] for rid in st["research_ids"]))
        self.assertGreaterEqual(res["calls"]["median"], 0.05)
        self.assertGreaterEqual(res["calls"]["max"], res["calls"]["median"])
        self.assertGreater(res["calls"]["broken"], 0)
        self.assertGreater(res["broken_ratio"], check.BROKEN_MAX)
        self.assertEqual([e["depth"] for e in res["estimates"]], ["shallow", "standard", "deep"])
        self.assertLessEqual(res["estimates"][0]["calls"], res["estimates"][1]["calls"])
        # 引用: 近い引用で使った事実と、数字の違う近い引用（落とした）
        self.assertGreater(res["near_used"], 0)
        self.assertGreater(res["near_shown"], 0)
        self.assertGreater(res["dropped"], 0)
        self.assertAlmostEqual(res["dropped_ratio"], round(res["dropped"] / res["facts"], 3))
        self.assertGreater(res["near_ratio"], 0)
        # 事実の番号: 付けない LLM → 0%。〔出典なし〕は数えられる
        self.assertGreater(res["sentences"], 0)
        self.assertEqual(res["nums_ratio"], 0)
        self.assertGreaterEqual(res["no_source"], 0)
        keys = [x["key"] for x in res["recommend"]]
        self.assertEqual(keys, ["fact_nums", "depth_shallow", "auto_night", "batch"])
        self.assertTrue(all(not x["applied"] for x in res["recommend"]))
        self.assertIn("6 → 3", next(x for x in res["recommend"] if x["key"] == "batch")["effect"])
        # 調査ごとの記録
        calls = self.api(f"/api/research/{st['research_ids'][0]}/calls")
        self.assertEqual(calls["summary"]["n"], len(calls["calls"]))
        labels = {c["label"] for c in calls["calls"]}
        self.assertIn("事実の抜き出し", labels)
        self.assertIn("要旨", labels)
        self.assertIn("unreadable", {c["shape"] for c in calls["calls"]})
        self.assertTrue(all(c["sent"] > 0 for c in calls["calls"]))
        # 一覧にも出る
        lst = self.api("/api/research/selftest")["selftests"]
        self.assertEqual(lst[0]["id"], st["id"])
        mock_llm.DELAY[0] = 0.0
        mock_llm.BROKEN_EVERY[0] = 0

    def test_03_apply_only_when_pressed(self):
        st = self.st
        cfg = config.load_config()["research"]
        self.assertEqual((cfg["fact_nums"], cfg["depth"], cfg["batch"], cfg["auto_time"]), (True, "standard", 6, ""))
        rid = st["research_ids"][0]
        out = self.api(f"/api/research/{rid}/schedule", {"every": "daily", "time": "8:00"}, method="PUT")
        self.assertNotIn("error", out, out)
        for key in ("fact_nums", "depth_shallow", "auto_night", "batch"):
            out = self.api(f"/api/research/selftest/{st['id']}/apply", {"key": key})
            self.assertNotIn("error", out, out)
            self.assertTrue(out["selftest"]["note"])
        cfg = config.load_config()["research"]
        self.assertEqual((cfg["fact_nums"], cfg["depth"], cfg["batch"], cfg["auto_time"]), (False, "shallow", 3, "21:00"))
        self.assertGreater(cfg["calls_shallow"], 10)                     # 段落を減らしたぶん回数の上限を増やした
        self.assertEqual(research.batch_size(), 3)
        sched = db.one("SELECT time FROM research_schedules WHERE research_id=?", (rid,))
        self.assertEqual(sched["time"], "21:00")                         # 昼の予定も夜へ
        recs = self.api(f"/api/research/selftest/{st['id']}")["selftest"]["result"]["recommend"]
        self.assertTrue(all(x["applied"] and x["done"] for x in recs))
        bad = self.api(f"/api/research/selftest/{st['id']}/apply", {"key": "nothing"})
        self.assertEqual(bad["_status"], 400)
        # 番号を頼まない設定では、節を書く指示から {F3} の行が外れる
        mock_llm.REQUESTS.clear()
        r = self.api(f"/api/research/{rid}/sections/{research.get(rid)['body']['sections'][1]['key']}/rewrite",
                     {"instruction": "短く"})
        self.assertNotIn("error", r, r)
        research.RUNNER.wait_idle(30)
        deadline = time.time() + 30
        while time.time() < deadline and not any("[TASK:research_rewrite]" in json.dumps(x["body"], ensure_ascii=False)
                                                 for x in mock_llm.REQUESTS):
            time.sleep(0.1)
        sent = [json.dumps(x["body"], ensure_ascii=False) for x in mock_llm.REQUESTS
                if "[TASK:research_rewrite]" in json.dumps(x["body"], ensure_ascii=False)]
        self.assertTrue(sent)
        self.assertNotIn("{F3}", sent[-1])
        save = config.save_config({"research": {"fact_nums": True, "batch": 6, "depth": "standard", "auto_time": ""}})
        self.assertEqual(save["research"]["batch"], 6)

    def test_04_near_quotes_in_report(self):
        rid = next(i for i in self.st["research_ids"] if research.get(i)["form"] == "overview")
        d = self.api(f"/api/research/{rid}")
        chunks = load_chunks(list({f["chunk_id"] for f in d["facts"]}))
        used = [f for f in d["facts"] if (f["data"].get("near") or {}).get("used")]
        self.assertTrue(used)
        for f in used:
            self.assertTrue(f["verified"])
            self.assertTrue(research.quote_in(f["quote"], chunks[f["chunk_id"]]["text"]))
            self.assertIn(f["quote"], chunks[f["chunk_id"]]["text"])          # 報告書に載せる引用は本文の言葉
            self.assertNotEqual(f["quote"], f["data"]["near"]["llm"])
            self.assertGreaterEqual(f["data"]["near"]["score"], research.NEAR_USE)
        st = d["research"]["stats"]
        self.assertEqual(st["near_used"], len({f["quote"] for f in used}))   # 観点の間で重なった事実は 1 つに数える
        nums = [f for f in d["facts"] if (f["data"].get("near") or {}).get("why") == "num"]
        self.assertTrue(nums)
        f = nums[0]
        self.assertFalse(f["verified"])
        self.assertFalse(research.quote_in(f["quote"], chunks[f["chunk_id"]]["text"]))
        out = self.api(f"/api/research/{rid}/facts/{f['id']}/adopt", {"by": "山田"})     # 人が見比べて使う
        self.assertNotIn("error", out, out)
        g = next(x for x in out["facts"] if x["id"] == f["id"])
        self.assertTrue(g["verified"] and g["adopted"])
        self.assertEqual(g["quote"], f["data"]["near"]["span"])           # 本文の言葉に差し替わる
        out = self.api(f"/api/research/{rid}/facts/{f['id']}/adopt", {"undo": True})
        g = next(x for x in out["facts"] if x["id"] == f["id"])
        self.assertFalse(g["verified"])
        self.assertEqual(g["quote"], f["data"]["near"]["llm"])            # 取り消すと LLM の言葉に戻る
        # 根拠の欄でも近い引用の印が分かる（事実の data に near）
        t = self.api(f"/api/research/{rid}/trace?section={d['research']['body']['sections'][1]['key']}")
        self.assertNotIn("error", t, t)


if __name__ == "__main__":
    unittest.main()

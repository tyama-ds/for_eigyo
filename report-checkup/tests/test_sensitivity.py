"""根拠の資料ごとの区分と、送り先の制御（第 1 段階）。

実際の点検の流れを通し、モック LLM に届いた要求（送り先のモデル名と本文）を調べる。
接続は main（モデル mock・社外秘も送ってよい）と alt（モデル alt-model・公開の資料だけ = クラウド）。
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from helpers import fake_web, make_cfg, mock_llm, prof
from checkup import config, pipeline, samples
import server

SECRET = "国内の導入事業所は2024年度末に8,700か所となった。"        # 根拠の資料にだけある文
DEEP = {"depth": "deep", "repeats": 2, "repeat_scope": "all", "web": False}


def wait(store, doc_id, seconds=120):
    end = time.time() + seconds
    while store.runs[doc_id].state == "running":
        if time.time() > end:
            raise AssertionError("点検が終わりません: " + "\n".join(store.runs[doc_id].log))
        time.sleep(0.05)
    return store.runs[doc_id]


class Sending(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.llm = mock_llm.start()

    @classmethod
    def tearDownClass(cls):
        cls.llm.shutdown()
        cls.llm.server_close()

    def setUp(self):
        mock_llm.reset()
        fake_web.HITS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = pipeline.Store(self.tmp.name)
        self.cfg = make_cfg(self.llm.server_address[1], alt=True)
        prof(self.cfg, "alt")["location"] = "cloud"

    def doc(self, sensitivity, source=None):
        """資料を入れる。source は根拠の資料の区分（None なら入れたときのまま = 何も指定しない）。"""
        meta = self.store.create(*samples.sample_report(), sensitivity)
        meta = self.store.add_source(meta["id"], *samples.sample_source())
        if source is not None:
            meta = self.store.set_source(meta["id"], meta["sources"][0]["id"], sensitivity=source)
        return meta

    def run_doc(self, meta, cfg=None, **params):
        self.store.start(meta["id"], cfg or self.cfg, {**DEEP, **params})
        run = wait(self.store, meta["id"])
        self.assertEqual(run.state, "done", run.error)
        return self.store.get(meta["id"])["result"]

    @staticmethod
    def sent_to(model):
        return [r for r in mock_llm.REQUESTS if r["model"] == model]

    def judged(self, res):
        return [f for f in res["findings"] if f["check"] == "C" and f["verdict"] in ("support", "refute")]

    # --- 送ってはいけない組み合わせ: クラウドの接続へは 1 回も送らない。ローカルの接続では照合が動く

    def test_public_document_with_internal_source(self):
        res = self.run_doc(self.doc("public"))                       # 根拠の資料は、入れたときのまま = 社外秘
        self.assertEqual(self.sent_to("alt-model"), [])
        self.assertTrue(any(SECRET in r["prompt"] for r in self.sent_to("mock")))      # ローカルへは根拠の本文が届いている
        self.assertTrue(self.judged(res))
        self.assertEqual(res["summary"]["sensitivity"]["effective"], "internal")
        self.assertTrue(any("根拠の資料" in n and "送っていません" in n for n in res["summary"]["notes"]), res["summary"]["notes"])
        self.assertEqual(res["summary"]["models"]["skipped"], ["alt / alt-model"])

    def test_internal_document_with_public_source(self):
        res = self.run_doc(self.doc("internal", "public"))
        self.assertEqual(self.sent_to("alt-model"), [])
        self.assertTrue(self.judged(res))
        self.assertEqual(res["summary"]["sensitivity"]["effective"], "internal")

    def test_old_data_without_a_class_is_internal(self):
        meta = self.doc("public")
        path = Path(self.tmp.name) / "docs" / meta["id"] / "meta.json"
        old = json.loads(path.read_text(encoding="utf-8"))
        for s in old["sources"]:                                     # 区分を持たない古い形・知らない値
            s.pop("sensitivity", None)
        path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.store.get(meta["id"])["meta"]["sources"][0]["sensitivity"], "internal")
        res = self.run_doc(meta)
        self.assertEqual(self.sent_to("alt-model"), [])
        self.assertTrue(self.judged(res))
        old["sources"][0]["sensitivity"] = "公開してよい"
        old["sensitivity"] = "open"
        path.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        mock_llm.reset()
        res = self.run_doc(meta)
        self.assertEqual(self.sent_to("alt-model"), [])
        self.assertEqual(res["summary"]["sensitivity"]["effective"], "internal")

    def test_main_model_falls_back_when_it_is_not_allowed(self):
        res = self.run_doc(self.doc("public"), main="alt")           # 主のモデルにクラウドを選んでも、使わない
        self.assertEqual(self.sent_to("alt-model"), [])
        self.assertEqual(res["summary"]["models"]["main"], "main / mock")
        self.assertTrue(self.judged(res))

    def test_no_allowed_connection_means_no_llm_at_all(self):
        cfg = make_cfg(self.llm.server_address[1])
        prof(cfg)["location"] = "cloud"                              # 接続はクラウドだけ
        res = self.run_doc(self.doc("public"), cfg=cfg)
        self.assertEqual(mock_llm.REQUESTS, [])
        self.assertEqual({f["check"] for f in res["findings"]}, {"A", "B"})       # 検算と出典の読み取りは動く
        notes = res["summary"]["notes"]
        self.assertTrue(any("使える LLM の接続が無い" in n and "検算と出典の確認だけ" in n for n in notes), notes)

    # --- 送ってよい組み合わせ: すべて公開なら、クラウドの接続も判定に加わる

    def test_everything_public_uses_the_cloud_connection(self):
        res = self.run_doc(self.doc("public", "public"))
        self.assertTrue(self.sent_to("alt-model"))
        self.assertTrue(any(SECRET in r["prompt"] for r in self.sent_to("alt-model")))
        self.assertEqual(res["summary"]["sensitivity"]["effective"], "public")
        self.assertEqual(res["summary"]["models"], {"main": "main / mock", "judges": ["alt / alt-model"], "skipped": []})
        f = next(f for f in self.judged(res) if "9,300か所" in f["quote"])
        self.assertEqual(f["verdict"], "refute")
        self.assertEqual(sorted({v["model"] for v in f["votes"]}), ["alt", "main"])

    # --- 同じ時点の資料で、区分と本文を決める

    def test_run_uses_one_snapshot(self):
        """点検は、始めたときの一覧にある根拠の資料だけを読む。一覧に無いファイルは読まない。"""
        meta = self.doc("public", "public")
        d = Path(self.tmp.name) / "docs" / meta["id"] / "sources"
        stray = {"id": "ffffffff", "name": "紛れ込んだ資料.txt", "units": [
            {"loc": "", "text": "市場規模は2024年度に999億円となった。国内の導入事業所は2024年度末に1か所である。", "label": "x"}]}
        (d / "ffffffff.json").write_text(json.dumps(stray, ensure_ascii=False), encoding="utf-8")
        self.run_doc(meta)
        self.assertFalse(any("999億円" in r["prompt"] for r in mock_llm.REQUESTS))

    def test_class_is_kept_and_can_be_changed(self):
        meta = self.doc("public")
        sid = meta["sources"][0]["id"]
        self.assertEqual(meta["sources"][0]["sensitivity"], "internal")           # 新しく足した資料は社外秘
        self.assertEqual(pipeline.effective(meta)["sensitivity"], "internal")
        meta = self.store.set_source(meta["id"], sid, sensitivity="public")
        self.assertEqual(pipeline.Store(self.tmp.name).get(meta["id"])["meta"]["sources"][0]["sensitivity"], "public")   # 読み直しても残る
        self.assertEqual(pipeline.effective(meta)["sensitivity"], "public")
        with self.assertRaises(pipeline.CheckupError):
            self.store.set_source(meta["id"], sid, sensitivity="everyone")
        with self.assertRaises(pipeline.CheckupError):
            self.store.set_source(meta["id"], "00000000", sensitivity="public")

    def test_marked_text_is_noticed(self):
        """本文に「社外秘」などの記載があれば控えておき、既定が公開でも社外秘として入れる。"""
        meta = self.store.create("memo.txt", "社外秘\n2024年度の売上高は120億円であった。".encode("utf-8"), "public")
        self.assertEqual((meta["sensitivity"], meta["marked"]), ("internal", ["社外秘"]))
        meta = self.store.add_source(meta["id"], "s.txt", "CONFIDENTIAL\n売上高は120億円である。".encode("utf-8"))
        self.assertEqual(meta["sources"][0]["marked"], ["CONFIDENTIAL"])
        plain = self.store.create("open.txt", "2024年度の売上高は120億円であった。公開の資料である。".encode("utf-8"), "public")
        self.assertEqual((plain["sensitivity"], plain["marked"]), ("public", []))


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.llm = mock_llm.start()
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = make_cfg(cls.llm.server_address[1], alt=True)
        prof(cfg, "alt")["location"] = "cloud"
        cfg["web"]["enabled"] = False
        os.environ["REPORT_CHECKUP_CONFIG"] = str(Path(cls.tmp.name) / "cfg.json")
        config.save(cfg)
        cls.srv = server.make_server("127.0.0.1", 0, str(Path(cls.tmp.name) / "data"))
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for s in (cls.srv, cls.llm):
            s.shutdown()
            s.server_close()
        os.environ.pop("REPORT_CHECKUP_CONFIG", None)
        cls.tmp.cleanup()

    def call(self, path, *, method=None, data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(self.base + path, data=body, method=method or ("POST" if body is not None else "GET"))
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8"))

    def test_plan_follows_the_strictest_class(self):
        """点検の前に、どの扱いになるか・どの接続を使うか・なぜ使わないかが分かる。"""
        doc = self.call("/api/sample", data={})[1]["meta"]["id"]
        self.addCleanup(lambda: self.call(f"/api/docs/{doc}", method="DELETE"))
        self.call(f"/api/docs/{doc}/meta", data={"sensitivity": "public"})
        got = self.call(f"/api/docs/{doc}")[1]
        sid = got["meta"]["sources"][0]["id"]
        self.assertEqual(got["effective"]["sensitivity"], "internal")              # 本体は公開でも、根拠の資料が社外秘
        self.assertEqual([w["kind"] for w in got["effective"]["why"]], ["source"])
        self.assertEqual((got["plan"]["usable"], got["plan"]["skipped"]), (["main"], ["alt"]))
        code, got = self.call(f"/api/docs/{doc}/sources/{sid}/meta", data={"sensitivity": "public"})
        self.assertEqual((code, got["meta"]["sources"][0]["sensitivity"]), (200, "public"))
        got = self.call(f"/api/docs/{doc}")[1]
        self.assertEqual((got["effective"]["sensitivity"], got["effective"]["why"]), ("public", []))
        self.assertEqual((got["plan"]["usable"], got["plan"]["skipped"]), (["main", "alt"], []))
        self.assertEqual(self.call(f"/api/docs/{doc}/sources/{sid}/meta", data={"sensitivity": "x"})[0], 400)


if __name__ == "__main__":
    unittest.main()

"""通しの点検（サンプルの報告書）と API。モック LLM と代役の Web を使う。"""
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
from unittest import mock

from helpers import BROWSER, BROWSER_WHY, HAS_CLAUDE_SDK, claude, fake_web, make_cfg, mock_llm, prof, site
from checkup import config, pipeline, samples
import server


def wait(store, doc_id, seconds=120):
    end = time.time() + seconds
    while store.runs[doc_id].state == "running":
        if time.time() > end:
            raise AssertionError("点検が終わりません: " + "\n".join(store.runs[doc_id].log))
        time.sleep(0.05)
    return store.runs[doc_id]


class Base(unittest.TestCase):
    browser = False

    @classmethod
    def setUpClass(cls):
        cls.llm = mock_llm.start()
        cls.web = fake_web.start()
        cls.wport = cls.web.server_address[1]

    @classmethod
    def tearDownClass(cls):
        for s in (cls.llm, cls.web):
            s.shutdown()
            s.server_close()

    def setUp(self):
        mock_llm.reset()
        fake_web.HITS.clear()
        fake_web.YAHOO_HTTP[0] = True
        self.tmp = tempfile.TemporaryDirectory()
        self.store = pipeline.Store(self.tmp.name)
        self.cfg = make_cfg(self.llm.server_address[1], self.wport, browser=self.browser, alt=True)

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, *, source=False, cfg=None, sensitivity="internal", **params):
        """source: True = 根拠の資料を足す（入れたときのまま = 社外秘）/ "public" = 足して公開に切り替える。"""
        meta = self.store.create(*samples.sample_report(site(self.wport)), sensitivity)
        if source:
            got = self.store.add_source(meta["id"], *samples.sample_source())
            if source == "public":
                self.store.set_source(meta["id"], got["sources"][0]["id"], sensitivity="public")
        self.store.start(meta["id"], cfg or self.cfg, params)
        run = wait(self.store, meta["id"])
        self.assertEqual(run.state, "done", run.error)
        got = self.store.get(meta["id"])
        return got["result"], got

    @staticmethod
    def find(result, text, check=None):
        hits = [f for f in result["findings"] if text in f["quote"] and (check is None or f["check"] == check)]
        return hits[0] if hits else None


class Sample(Base):
    def test_standard(self):
        res, got = self.check()
        f = self.find(res, "35%", "A")
        self.assertEqual(f["verdict"], "refute")
        self.assertIn("28.1%", f["reason"])
        self.assertEqual(self.find(res, "12,900", "A")["verdict"], "refute")
        # 要旨と本文の食い違い（資料自身の本文を根拠にする）
        f = self.find(res, "860億円")
        self.assertEqual((f["check"], f["verdict"]), ("C", "refute"))
        self.assertIn("820億円", f["evidence"][0]["quote"])
        # 出典の Word をダウンロードして読み、値の違いを見つける
        f = self.find(res, "2.8年である[2]")
        self.assertEqual((f["check"], f["verdict"]), ("C", "refute"))
        self.assertIn("3.4年", f["evidence"][0]["quote"])
        self.assertTrue(f["evidence"][0]["url"].endswith("/files/roi-report.docx"))
        # Crossref に登録の無い DOI・文献一覧に無い番号
        self.assertEqual(self.find(res, "10.99999/rc.sample.0001", "B")["verdict"], "nosource")
        # 0.4.0: 出典の問題は出典の指摘（B）が持つ。その出典を引いた主張は「確かめられなかった」にして、
        # 「出典に問題」を二重に数えない（0.3 までは、主張の側も nosource にしていた）
        f = self.find(res, "[3]", "D")
        self.assertEqual((f["verdict"], f["sub"]), ("unknown", "source_issue"))
        self.assertEqual(res["summary"]["verdicts"]["nosource"], 2)
        f = self.find(res, "[5]")
        self.assertEqual((f["check"], f["verdict"]), ("D", "nosource"))
        self.assertEqual(len([x for x in res["findings"] if "[5]" in x["quote"]]), 1)     # 同じ箇所を 2 回数えない
        # 出典の無い数値
        self.assertEqual(self.find(res, "9,300か所")["verdict"], "weak")
        # HTTP では断られた出典は「確かめられなかった」（ブラウザを使わない設定）
        f = self.find(res, "人手不足の見通し", "B")
        self.assertEqual(f["verdict"], "unknown")
        # 支持された主張も残る
        self.assertEqual(self.find(res, "24%増えた[1]", "C")["verdict"], "support")

        s = res["summary"]
        self.assertEqual(sum(s["verdicts"].values()), len(res["findings"]))
        self.assertEqual(s["params"]["depth"], "standard")
        self.assertGreater(s["web"]["download"], 0)
        self.assertEqual(s["web"]["browser"], 0)
        self.assertLess(s["claims"]["verified"], s["claims"]["checkable"])          # 全部は確かめられていない
        self.assertEqual(got["meta"]["last_run"]["verdicts"], s["verdicts"])
        for f in res["findings"]:                                                    # 指摘は必ず本文の場所を指す
            text = next(p["text"] for p in got["pages"] if p["page"] == f["page"])
            if f["check"] == "B" and f.get("kind") != "cite_missing":            # 文献の行（番号と折り返しを含む範囲）
                self.assertIn(f["quote"][:12], text[f["start"]:f["end"]], f["id"])
            else:
                self.assertEqual(text[f["start"]:f["end"]], f["quote"], f["id"])
            self.assertIn(f["verdict"], pipeline.VERDICTS)

    def test_only_reference_strings_leave_the_machine(self):
        self.check()
        asked = " ".join(h["path"] + "?" + h["query"] for h in fake_web.HITS)
        for secret in ("860", "2.8", "12%2C900", "9%2C300"):
            self.assertNotIn(secret, asked)

    def test_deep_with_source(self):
        res, _ = self.check(source=True, depth="deep", repeats=4)
        f = self.find(res, "9,300か所")
        self.assertEqual((f["check"], f["verdict"]), ("C", "refute"))
        self.assertIn("8,700か所", f["evidence"][0]["quote"])
        ok = [f for f in res["findings"] if f["check"] == "C" and f["verdict"] == "support"]
        self.assertTrue(ok)
        self.assertTrue(all(len(f["votes"]) == 5 and f["flip"] == 0.0 for f in ok))     # 4 回 + 別モデル 1 回
        self.assertTrue(all(len(f["votes"]) == 1 for f in res["findings"] if f["check"] == "C" and f["verdict"] == "refute"))
        self.assertEqual(res["summary"]["params"]["repeats"], 4)

    def test_other_connection_not_finding_is_recorded_not_review(self):
        """0.4.0 で期待を変えた（元は test_split_votes_become_review）: 別の接続が「根拠に無い」と答えただけでは
        「要確認」にしない。主のモデルの判定を保ち、接続の間の食い違いとして指摘に記録する。
        「要確認」になるのは、同じモデルの揺れが上限を超えたときと、支持と反証が併存したとき（test_agreement.py）。"""
        mock_llm.ALT_SAYS_NEI[0] = True
        res, _ = self.check(source=True, depth="deep", repeats=2)
        both = [f for f in res["findings"] if f["check"] == "C" and len(f.get("votes") or []) == 3]
        self.assertTrue(both)
        self.assertTrue(all(f["verdict"] == "support" and f["flip"] == 0.0 for f in both))
        self.assertTrue(all([x["conn"] for x in f["detail"]["split"]] == ["alt"] for f in both))
        self.assertTrue(all(len(f["detail"]["by_conn"]) == 2 for f in both))

    def test_same_model_flips_become_review(self):
        mock_llm.NEI_EVERY[0] = 2                       # 主のモデルが 2 回に 1 回「根拠に無い」
        res, _ = self.check(source=True, depth="deep", repeats=4, use_alt=False, repeat_scope="all")
        flipped = [f for f in res["findings"] if f["check"] == "C" and (f.get("flip") or 0) > 0.2]
        self.assertTrue(flipped)
        self.assertTrue(all((f["verdict"], f["sub"]) == ("review", "split") for f in flipped))

    def test_made_up_quotes_never_support(self):
        mock_llm.FAKE_QUOTE[0] = True
        res, _ = self.check(source=True)
        self.assertEqual([f for f in res["findings"] if f["check"] == "C" and f["verdict"] in ("support", "refute")], [])
        self.assertEqual(res["summary"]["claims"]["verified"], 0)
        self.assertEqual(self.find(res, "35%", "A")["verdict"], "refute")            # 検算は LLM に左右されない

    def test_web_off(self):
        res, _ = self.check(web=False)
        self.assertEqual(fake_web.HITS, [])
        self.assertTrue(any("外部の確認" in n for n in res["summary"]["notes"]))
        self.assertIsNone(self.find(res, "10.99999/rc.sample.0001", "B"))
        self.assertEqual(self.find(res, "12,900", "A")["verdict"], "refute")

    def test_without_llm(self):
        cfg = make_cfg(0, self.wport)
        res, _ = self.check(cfg=cfg)
        self.assertEqual(mock_llm.REQUESTS, [])
        self.assertEqual({f["check"] for f in res["findings"]}, {"A", "B"})
        self.assertTrue(any("LLM" in n for n in res["summary"]["notes"]))
        self.assertIsNone(res["summary"]["claims"]["coverage"])

    def test_cloud_llm_refuses_internal_document(self):
        cfg = make_cfg(self.llm.server_address[1], self.wport)
        prof(cfg)["location"] = "cloud"
        res, _ = self.check(cfg=cfg)
        self.assertEqual(mock_llm.REQUESTS, [])                                      # 本文は 1 文字も送っていない
        notes = res["summary"]["notes"]
        self.assertTrue(any("社外秘" in n and "送っていません" in n for n in notes), notes)
        self.assertTrue(any("使える LLM の接続が無い" in n for n in notes), notes)
        self.assertEqual({f["check"] for f in res["findings"]}, {"A", "B"})

    def test_connections_are_used_together(self):
        """公開の資料: 主のモデル（ローカル）が繰り返し、別モデル（alt と Claude の形の接続）も 1 回ずつ判定する。"""
        cfg = make_cfg(self.llm.server_address[1], self.wport, alt=True)
        prof(cfg, "alt")["location"] = "cloud"
        # 0.4.0 から、根拠の資料は入れたとき社外秘。クラウドの接続を使うには、根拠の資料も公開に切り替える
        res, _ = self.check(cfg=cfg, sensitivity="public", depth="deep", repeats=2, repeat_scope="all", web=False, source="public")
        judged = [f for f in res["findings"] if f["check"] == "C" and f.get("votes")]
        self.assertTrue(judged)
        self.assertTrue(all([v["model"] for v in f["votes"]] == ["main", "main", "alt"] for f in judged))
        self.assertEqual(res["summary"]["models"], {"main": "main / mock", "judges": ["alt / alt-model"], "skipped": []})

    def test_internal_document_skips_cloud_connections(self):
        """社外秘の資料: クラウドの接続は別モデルにも使わない。主のモデルに選ばれていても、使える接続に替える。"""
        cfg = make_cfg(self.llm.server_address[1], self.wport, alt=True)
        prof(cfg, "alt")["location"] = "cloud"
        res, _ = self.check(cfg=cfg, depth="deep", repeats=2, repeat_scope="all", web=False, source=True, main="alt")
        self.assertEqual({r["model"] for r in mock_llm.REQUESTS}, {"mock"})          # alt-model へは 1 回も送っていない
        notes = res["summary"]["notes"]
        self.assertTrue(any("社外秘" in n and "alt" in n and "送っていません" in n for n in notes), notes)
        self.assertTrue(any("主のモデルに選んだ接続（alt）" in n for n in notes), notes)
        self.assertEqual(res["summary"]["models"]["skipped"], ["alt / alt-model"])
        self.assertTrue(all(len(f["votes"]) == 2 for f in res["findings"] if f["check"] == "C" and f.get("votes")))

    def test_main_model_can_be_chosen_per_run(self):
        cfg = make_cfg(self.llm.server_address[1], self.wport, alt=True)
        res, _ = self.check(cfg=cfg, web=False, source=True, main="alt")
        self.assertEqual({r["model"] for r in mock_llm.REQUESTS}, {"alt-model"})
        self.assertEqual(res["summary"]["models"]["main"], "alt / alt-model")

    @unittest.skipUnless(HAS_CLAUDE_SDK, "anthropic（公式 SDK）が要ります")
    def test_claude_as_main_and_as_judge(self):
        cfg = make_cfg(self.llm.server_address[1], self.wport)
        claude(cfg, self.llm.server_address[1])
        res, _ = self.check(cfg=cfg, sensitivity="public", depth="deep", repeats=2, repeat_scope="all", web=False, source="public")
        judged = [f for f in res["findings"] if f["check"] == "C" and f.get("votes")]
        self.assertTrue(judged)
        self.assertTrue(all([v["model"] for v in f["votes"]] == ["main", "main", "Claude"] for f in judged))
        self.assertTrue(any(r["path"] == "/v1/messages" for r in mock_llm.REQUESTS))
        mock_llm.reset()
        res2, _ = self.check(cfg=cfg, sensitivity="public", web=False, source="public", main="claude")   # Claude が主のモデル
        self.assertEqual({r["path"] for r in mock_llm.REQUESTS}, {"/v1/messages"})
        self.assertEqual(res2["summary"]["verdicts"], self.check(cfg=cfg, sensitivity="public", web=False, source="public")[0]["summary"]["verdicts"])

    @unittest.skipUnless(HAS_CLAUDE_SDK, "anthropic（公式 SDK）が要ります")
    def test_refused_claim_does_not_stop_the_run(self):
        cfg = make_cfg(self.llm.server_address[1], self.wport)
        claude(cfg, self.llm.server_address[1])
        real = pipeline.verifier.verify

        def flaky(llm, claim, *a, **kw):
            mock_llm.CLAUDE_STOP[0] = "refusal" if "2.8年" in claim["quote"] else "end_turn"
            return real(llm, claim, *a, **kw)
        with mock.patch.object(pipeline.verifier, "verify", flaky):
            res, _ = self.check(cfg=cfg, sensitivity="public", web=False, source="public", main="claude")
        got = [f for f in res["findings"] if f["check"] == "C"]
        self.assertTrue(any(f["verdict"] == "unknown" and "断りました" in f["reason"] for f in got), got)
        self.assertTrue(any(f["verdict"] in ("support", "refute") for f in got))      # ほかの主張は照合を続ける
        self.assertTrue(any("LLM が答えなかった主張が 1 件" in n for n in res["summary"]["notes"]))

    def test_done_only_after_result_is_saved(self):
        real, seen = pipeline.Store._write, []

        def slow(path, obj):
            if path.name == "result.json":
                time.sleep(0.2)
                seen.append([r.state for r in self.store.runs.values()])
            real(path, obj)

        with mock.patch.object(pipeline.Store, "_write", staticmethod(slow)):
            res, _ = self.check(web=False)
        self.assertEqual(seen, [["running"]])               # 結果を書いている間は、まだ「終わり」にしない
        self.assertTrue(res["findings"])

    def test_marks_are_kept(self):
        res, got = self.check(web=False)
        fid = res["findings"][0]["id"]
        doc = got["meta"]["id"]
        self.assertEqual(self.store.mark(doc, fid, "wrong")["mark"], "wrong")
        self.assertEqual(self.store.get(doc)["result"]["findings"][0]["mark"], "wrong")
        rows = [json.loads(x) for x in (Path(self.tmp.name) / "marks.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual((rows[-1]["finding"], rows[-1]["mark"]), (fid, "wrong"))
        with self.assertRaises(pipeline.CheckupError):
            self.store.mark(doc, fid, "maybe")

    def test_unreadable_file(self):
        with self.assertRaises(pipeline.CheckupError):
            self.store.create("a.pptx", b"not a zip")
        with self.assertRaises(pipeline.CheckupError):
            self.store.create("a.exe", b"MZ")


@unittest.skipUnless(BROWSER, BROWSER_WHY)
class SampleWithBrowser(Base):
    browser = True

    def test_blocked_source_is_read_through_search_site(self):
        res, _ = self.check()
        f = self.find(res, "人手不足の見通し", "B")
        self.assertEqual(f["verdict"], "support", f["reason"])
        self.assertEqual([t["route"] for t in f["detail"]["tried"]][:2], ["http", "browser"])
        self.assertGreater(res["summary"]["web"]["browser"], 0)


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.llm = mock_llm.start()
        cls.tmp = tempfile.TemporaryDirectory()
        cfg = make_cfg(cls.llm.server_address[1])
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

    def setUp(self):
        mock_llm.reset()

    def call(self, path, *, method=None, data=None, raw=None, headers=None):
        body = raw if raw is not None else (json.dumps(data).encode() if data is not None else None)
        req = urllib.request.Request(self.base + path, data=body, method=method or ("POST" if body is not None else "GET"),
                                     headers=headers or {})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read().decode("utf-8"))

    def test_health_and_state(self):
        self.assertEqual(self.call("/api/health")[1]["app"], "report-checkup")
        st = self.call("/api/state")[1]
        self.assertTrue(st["llm_ready"])
        self.assertEqual(st["order"], list(pipeline.VERDICTS))
        self.assertEqual(set(st["labels"]), set(pipeline.VERDICTS))
        self.assertNotIn("sk-", json.dumps(st))

    def test_flow(self):
        code, got = self.call("/api/sample", data={})
        self.assertEqual(code, 200)
        doc = got["meta"]["id"]
        self.assertEqual(len(got["meta"]["sources"]), 1)
        code, got = self.call(f"/api/docs/{doc}/run", data={"depth": "deep", "repeats": 3, "use_alt": False, "repeat_scope": "all"})
        self.assertEqual((code, got["run"]["params"]["repeats"], got["run"]["params"]["repeat_scope"]), (200, 3, "all"))
        self.assertEqual(self.call(f"/api/docs/{doc}/run", data={})[0], 400)          # 点検の途中は重ねて始めない
        for _ in range(600):
            state = self.call(f"/api/docs/{doc}")[1]
            if state["run"]["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(state["run"]["state"], "done", state["run"])
        res = state["result"]
        judged = [f for f in res["findings"] if f["check"] == "C" and f["verdict"] in ("support", "refute")]
        self.assertTrue(judged)
        self.assertTrue(all(len(f["votes"]) == 3 for f in judged))
        fid = res["findings"][0]["id"]
        self.assertEqual(self.call(f"/api/docs/{doc}/mark", data={"finding": fid, "mark": "ok"})[1]["finding"]["mark"], "ok")
        self.assertEqual(self.call(f"/api/docs/{doc}/meta", data={"sensitivity": "public"})[1]["meta"]["sensitivity"], "public")
        sid = state["meta"]["sources"][0]["id"]
        self.assertEqual(self.call(f"/api/docs/{doc}/sources/{sid}", method="DELETE")[1]["meta"]["sources"], [])
        self.assertTrue(any(d["id"] == doc and d["last_run"] for d in self.call("/api/state")[1]["docs"]))
        self.assertEqual(self.call(f"/api/docs/{doc}", method="DELETE")[0], 200)
        self.assertEqual(self.call(f"/api/docs/{doc}")[0], 400)

    def test_upload_and_errors(self):
        name, data = samples.sample_report()
        code, got = self.call("/api/docs?name=" + urllib.request.quote(name), raw=data)
        self.assertEqual((code, got["meta"]["name"], got["meta"]["pages"]), (200, name, 5))
        self.assertEqual(self.call("/api/docs?name=x.pptx", raw=b"broken")[0], 400)
        self.assertEqual(self.call("/api/docs/../../etc")[0] in (400, 404), True)
        self.assertEqual(self.call("/api/nothing")[0], 404)
        self.call(f"/api/docs/{got['meta']['id']}", method="DELETE")

    def test_config_roundtrip(self):
        code, got = self.call("/api/config", data={"check": {"repeats": 7, "depth": "deep"}, "llm": {"profiles": [{"id": "main", "name": "main", "api_key": "sk-secret", "model": "mock", "enabled": True,
                                 "base_url": config.profile(config.load(), "main")["base_url"]}]},
                                                    "web": {"allow_private": True}})
        self.assertEqual((code, got["config"]["check"]["repeats"], got["config"]["check"]["depth"]), (200, 7, "deep"))
        self.assertEqual(got["config"]["llm"]["profiles"][0]["api_key"], "")
        self.assertTrue(got["config"]["llm"]["profiles"][0]["api_key_set"])
        self.assertFalse(config.load()["web"]["allow_private"])
        self.call("/api/config", data={"check": {"repeats": 5, "depth": "standard"}})

    def test_document_carries_the_plan(self):
        """資料を開くと、その区分で使える接続（主のモデルの候補・別モデル）が返る。区分を変えると変わる。"""
        cfg = config.load()
        saved = [dict(p) for p in cfg["llm"]["profiles"]]
        cfg["llm"]["profiles"].append(dict(saved[0], id="cloud", name="cloud", model="alt-model", location="cloud"))
        config.save(cfg)
        self.addCleanup(lambda: config.save(config.load() | {"llm": {"primary": "main", "profiles": saved}}))
        doc = self.call("/api/sample", data={})[1]["meta"]["id"]
        self.addCleanup(lambda: self.call(f"/api/docs/{doc}", method="DELETE"))
        self.assertEqual(self.call(f"/api/docs/{doc}")[1]["plan"],
                         {"main": "main", "judges": [], "usable": ["main"], "skipped": ["cloud"], "asked": ""})
        self.call(f"/api/docs/{doc}/meta", data={"sensitivity": "public"})
        got = self.call(f"/api/docs/{doc}")[1]
        self.assertEqual(got["plan"]["skipped"], ["cloud"])            # 0.4.0: 根拠の資料が社外秘のあいだは、クラウドは使わない
        self.call(f"/api/docs/{doc}/sources/{got['meta']['sources'][0]['id']}/meta", data={"sensitivity": "public"})
        plan = self.call(f"/api/docs/{doc}")[1]["plan"]
        self.assertEqual((plan["usable"], plan["judges"], plan["skipped"]), (["main", "cloud"], ["cloud"], []))
        code, got = self.call(f"/api/docs/{doc}/run", data={"main": "cloud", "web": False})
        self.assertEqual((code, got["run"]["params"]["main"]), (200, "cloud"))
        for _ in range(600):
            state = self.call(f"/api/docs/{doc}")[1]
            if state["run"]["state"] != "running":
                break
            time.sleep(0.05)
        self.assertEqual(state["result"]["summary"]["models"]["main"], "cloud / alt-model")
        st = self.call("/api/state")[1]
        self.assertEqual([p["ready"] for p in st["config"]["llm"]["profiles"]], [True, True])
        self.assertIn("anthropic", st["caps"])

    def test_llm_test_button(self):
        self.assertTrue(self.call("/api/test/llm", data={"id": "main"})[1]["ok"])
        self.assertFalse(self.call("/api/test/llm", data={"id": "nothing"})[1]["ok"])

    def test_other_sites_are_refused(self):
        self.assertEqual(self.call("/api/sample", data={}, headers={"Origin": "http://evil.example"})[0], 403)
        self.assertEqual(self.call("/api/state", headers={"Host": "evil.example"})[0], 403)

    def test_static(self):
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(self.base + "/", timeout=10) as r:
            self.assertIn("Report Checkup", r.read().decode("utf-8"))
        self.assertEqual(self.call("/..%2fserver.py")[0], 404)


if __name__ == "__main__":
    unittest.main()

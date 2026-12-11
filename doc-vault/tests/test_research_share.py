"""根拠つきで渡す（v0.21.0・第 4 段 4-3。research_share.py・pptx_writer.py）のテスト。LLM は使わない（書き出しで LLM 0 回）。

  - 部品: PowerPoint の分け方（6 文までは 1 枚・それより多いと 5 文ずつ「続き」）・stdlib だけで作った .pptx の形
  - 通し（モック LLM + 実 HTTP サーバー。まとめ・比較表・時系列の調査）:
      * 共有用の HTML: 外のファイルを読まない（script・link・img が外の URL を指さない。CSP）
      * どの文・マスからも根拠の欄が開け、事実と引用が報告書（根拠をたどる API）と同じ
      * 社外秘の報告書は先頭・節の上・ファイル名に【社外秘】。書き出す前の確かめに社外秘の文書の引用の数
      * 「引用を入れない」: 社内の文書の引用と前後の本文が HTML に入らず、文書の名前と場所だけ
      * PowerPoint: LibreOffice で開ける（あれば）・枚数が節の分け方と同じ・ノートに出典・右上に社外秘
      * 書き出したことが調査の記録に残る（誰が・いつ・形式）。前の版も書き出せる
"""
from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import zipfile
from html.parser import HTMLParser
from http.server import ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("DOCVAULT_QUIET", "1")

import mock_llm  # noqa: E402
from docvault import config, db, research  # noqa: E402
from docvault import research_share as share  # noqa: E402
from docvault.indexer import INDEXER  # noqa: E402
from docvault.pptx_writer import Pptx  # noqa: E402
from docvault.retrieval import INDEX  # noqa: E402

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
THEME = "SkyEdge S-2 の品質問題"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


class Tags(HTMLParser):
    """HTML の要素と属性を集める（外の URL を指していないかを見る）。"""

    def __init__(self):
        super().__init__()
        self.tags: list[tuple[str, dict]] = []
        self.data = ""
        self._in_json = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        self._in_json = tag == "script" and a.get("id") == "dv-data"

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_json = False

    def handle_data(self, data):
        if self._in_json:
            self.data += data


def parse_html(text: str) -> tuple[Tags, dict]:
    t = Tags()
    t.feed(text)
    return t, json.loads(t.data)


def pptx_slides(data: bytes) -> tuple[list[str], list[str]]:
    """.pptx の各スライドの文字と、各ノートの文字（stdlib の zipfile と ElementTree だけで読む）。"""
    import xml.etree.ElementTree as ET
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = z.namelist()
        pres = ET.fromstring(z.read("ppt/presentation.xml"))
        count = len(pres.find(f"{P}sldIdLst"))
        slides, notes = [], []
        for i in range(1, count + 1):
            root = ET.fromstring(z.read(f"ppt/slides/slide{i}.xml"))
            slides.append("\n".join(t.text or "" for t in root.iter(f"{A}t")))
            nn = f"ppt/notesSlides/notesSlide{i}.xml"
            if nn in names:
                root = ET.fromstring(z.read(nn))
                notes.append("\n".join(t.text or "" for t in root.iter(f"{A}t")))
            else:
                notes.append("")
    return slides, notes


class TestParts(unittest.TestCase):
    def test_chunks(self):
        self.assertEqual(share.chunks([]), [[]])                                     # 文の無い節も 1 枚
        self.assertEqual(share.chunks(list(range(6))), [list(range(6))])            # 6 文までは 1 枚
        self.assertEqual(share.chunks(list(range(7))), [[0, 1, 2, 3, 4], [5, 6]])    # 7 文で「続き」
        self.assertEqual([len(c) for c in share.chunks(list(range(12)))], [5, 5, 2])

    def test_web_source_keeps_url_and_quotes(self):
        web = {"ref": "W1", "kind": "web", "doc_title": "製品ページ", "url": "https://example.com/p", "site": "example.com",
               "site_type_label": "メーカー", "fetched": "2026-12-01", "quotes": ["公開されている言葉"], "used": True}
        v = share._source_view(web, quotes=False)
        self.assertEqual(v["url"], "https://example.com/p")
        self.assertEqual(v["fetched"], "2026-12-01")
        self.assertEqual(v["quotes"], ["公開されている言葉"])          # 外部のページの引用は残す
        self.assertEqual(share._source_view(dict(web, url="javascript:alert(1)"), quotes=True)["url"], "")
        vault = {"ref": "S1", "kind": "chunk", "doc_title": "議事録", "sensitivity": "internal", "quotes": ["社内の言葉"]}
        self.assertEqual(share._source_view(vault, quotes=False)["quotes"], [])
        self.assertEqual(share._source_view(vault, quotes=True)["quotes"], ["社内の言葉"])
        html = share._sources_html({"sources": [share._source_view(web, False)], "quotes": False, "internal": False})
        self.assertIn('href="https://example.com/p"', html)
        self.assertIn("取得日 2026-12-01", html)

    def test_pptx_writer_package(self):
        p = Pptx("試しの報告書", corner="【社外秘】", footer="試しの報告書・第 1 版")
        p.title_slide("試しの報告書", ["要旨の 1 文目。", "要旨の 2 文目。"], "2026-12-10", notes="出典: S1 仕様書")
        p.bullets_slide("観点 A", ["文 1。", "文 2。"], notes="1. 文 1。\n出典: S1", sub="出典 S1", warn={1})
        p.table_slide("比較表", ["項目", "甲", "乙"], [["重さ", "1 kg", "2 kg"]], notes="重さ: S1")
        data = p.save()
        slides, notes = pptx_slides(data)
        self.assertEqual(len(slides), 3)
        self.assertIn("要旨の 2 文目。", slides[0])
        self.assertTrue(all("【社外秘】" in s for s in slides))
        self.assertIn("1 kg", slides[2])
        self.assertIn("出典: S1 仕様書", notes[0])
        self.assertIn("重さ: S1", notes[2])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            ct = z.read("[Content_Types].xml").decode()
            self.assertIn("presentationml.slide+xml", ct)
            self.assertIn("presentationml.notesSlide+xml", ct)


class TestShareFlow(unittest.TestCase):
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
        cls.rid = cls.run_report(THEME)
        cls.cmp = cls.run_report("SkyEdge S-2 と SkyEdge S-1 の比較", "compare")
        cls.tl = cls.run_report("SkyEdge S-2 の不具合の経緯", "timeline")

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

    @classmethod
    def run_report(cls, theme: str, form: str = "") -> str:
        body = {"theme": theme, "depth": "shallow", "auto_start": True}
        if form:
            body["form"] = form
        r = cls.api("/api/research", body)
        rid = r["research"]["id"]
        deadline = time.time() + 120
        while time.time() < deadline:
            d = cls.api(f"/api/research/{rid}")
            if d["research"]["status"] == "plan":
                cls.api(f"/api/research/{rid}/start", {})
            if d["research"]["status"] in ("done", "failed", "stopped") and not d["research"].get("job"):
                assert d["research"]["status"] == "done", d["research"].get("error")
                return rid
            time.sleep(0.2)
        raise AssertionError("調査が終わりません")

    def export(self, rid, fmt, **q):
        qs = urllib.parse.urlencode({"format": fmt, **q})
        return self.api(f"/api/research/{rid}/export?{qs}", raw=True)

    def html(self, rid, **q) -> tuple[str, dict, Tags, dict]:
        data, headers = self.export(rid, "html", **q)
        self.assertIn("text/html", headers["Content-Type"])
        text = data.decode("utf-8")
        tags, d = parse_html(text)
        return text, headers, tags, d

    # ------------------------------------------------------------ 共有用の HTML
    def test_01_html_loads_nothing_outside(self):
        for rid in (self.rid, self.cmp, self.tl):
            text, headers, tags, d = self.html(rid)
            for tag, a in tags.tags:
                if tag in ("script", "img", "iframe", "audio", "video", "source", "embed", "object"):
                    self.assertFalse(a.get("src"), (tag, a))            # 外のファイルも、別のファイルも読まない
                if tag == "link":
                    self.fail(f"link 要素があります: {a}")
                for k in ("src", "srcset", "poster", "data"):
                    self.assertFalse(re.match(r"\s*(https?:)?//", a.get(k) or "", re.I), (tag, a))
            self.assertNotIn("@import", text)
            self.assertNotRegex(text, r"url\(\s*['\"]?(https?:)?//")
            csp = [a for t, a in tags.tags if t == "meta" and (a.get("http-equiv") or "").lower()
                   == "content-security-policy"]
            self.assertEqual(len(csp), 1)
            self.assertIn("default-src 'none'", csp[0]["content"])
            self.assertIn("filename*=UTF-8''", headers["Content-Disposition"])
            self.assertIn(urllib.parse.quote("_根拠つき.html"), headers["Content-Disposition"])

    def test_02_every_sentence_and_cell_opens_the_same_evidence(self):
        for rid in (self.rid, self.cmp, self.tl):
            text, _, tags, d = self.html(rid)
            spans = {a["data-s"] for t, a in tags.tags if a.get("data-s")}
            tds = {a["data-c"] for t, a in tags.tags if a.get("data-c")}
            self.assertEqual(spans, set(d["sents"]))                  # 画面のどの文にも、データの文がある
            self.assertEqual(tds, set(d["cells"]))
            self.assertTrue(d["sents"])
            n_with = 0
            for k, s in d["sents"].items():
                sec, n = k.rsplit(":", 1)
                t = self.api(f"/api/research/{rid}/trace?section={sec}&sentence={n}")
                self.assertEqual(s["facts"], [f["id"] for f in t["facts"]], k)
                self.assertEqual(s["how"], t["sentence"]["how"])
                for f in t["facts"]:
                    v = d["facts"][f["id"]]
                    self.assertEqual(v["claim"], f["claim"])
                    if f["quote"]:
                        self.assertEqual(v["around"]["hit"], f["quote"])
                        self.assertIn(f["quote"], text.replace("\\u003c", "<"))
                n_with += bool(s["facts"])
            self.assertGreater(n_with, 0)
            for k, c in d["cells"].items():
                sec, ri, j = k.split(":")
                t = self.api(f"/api/research/{rid}/trace?section={sec}&cell={ri},{j}")
                self.assertEqual(c["facts"], [f["id"] for f in t["facts"]], k)
            if rid != self.rid:
                self.assertTrue(d["cells"], rid)                        # 比較表・年表のマスもたどれる
            # 事実には文書の名前と場所。引用の前後は 200 字まで
            for v in d["facts"].values():
                self.assertTrue(v["place"]["title"])
                if v["around"]:
                    self.assertLessEqual(len(v["around"]["before"]), share.CONTEXT)
                    self.assertLessEqual(len(v["around"]["after"]), share.CONTEXT)
            self.assertTrue(any(v["around"] and (v["around"]["before"] or v["around"]["after"])
                                for v in d["facts"].values()))
            # 文書そのものは入れない: 出典は引用（4 つまで）だけ
            for s in share.share_data(rid)["sources"]:
                self.assertLessEqual(len(s["quotes"]), 4)

    def test_03_secret_marks_and_check(self):
        text, headers, tags, d = self.html(self.rid)
        self.assertTrue(d["internal"])
        self.assertIn(urllib.parse.quote("【社外秘】"), headers["Content-Disposition"])
        self.assertIn(f'<div class="secret">{share.SECRET_NOTE}</div>', text)     # 先頭に
        self.assertIn(f"<title>{share.SECRET}", text)
        n_secs = len(share.share_data(self.rid)["sections"])
        self.assertEqual(text.count(f'<div class="secret-s">{share.SECRET}</div>'), n_secs + 1)   # 節と出典の上にも
        # 社外秘でない報告書には印を入れない（公開の文書だけの調査に見立てる）
        plain = share.render_html(dict(share.share_data(self.rid), internal=False))
        self.assertNotIn(share.SECRET, plain.split('<script type="application/json"')[0])
        chk = self.api(f"/api/research/{self.rid}/export/check")
        self.assertTrue(chk["internal"])
        self.assertGreater(chk["secret_quotes"], 0)
        self.assertLessEqual(chk["secret_quotes"], chk["quotes"])
        self.assertEqual(chk["sentences"], len(d["sents"]))
        self.assertEqual(self.api("/api/research/nope/export/check").get("_status"), 404)

    def test_04_no_quotes_leaves_only_names_and_places(self):
        full_text, _, _, full = self.html(self.rid)
        text, _, tags, d = self.html(self.rid, quotes="0")
        self.assertFalse(d["quotes"])
        full_src, src = share.share_data(self.rid)["sources"], share.share_data(self.rid, quotes=False)["sources"]
        self.assertIn("引用を入れていません", text)
        # 本文と主張はそのまま入る（引用を入れないのは社内の資料の引用と前後の本文だけ）
        sd = share.share_data(self.rid)
        shown = "\n".join([x["text"] for x in sd["sections"]] + [v["claim"] for v in sd["facts"].values()]
                          + [v["place"]["title"] + "\n" + v["place"]["locator"] for v in sd["facts"].values()])
        hidden = 0
        for fid, v in d["facts"].items():
            w = full["facts"][fid]
            self.assertEqual(v["place"]["title"], w["place"]["title"])    # 文書の名前と場所は残る
            self.assertEqual(v["place"]["locator"], w["place"]["locator"])
            if v["sens"] != "public":
                self.assertIsNone(v["around"])
                self.assertTrue(v["quoteless"])
                if w["around"]:
                    hidden += 1
                    for part in (w["around"]["hit"], w["around"]["before"], w["around"]["after"]):
                        for ln in part.split("\n"):
                            ln = ln.strip()
                            if len(ln) >= 12 and ln not in shown:
                                self.assertFalse(ln in text, ln)
        self.assertGreater(hidden, 0)
        for s in src:
            if s["sens"] != "public":
                self.assertEqual(s["quotes"], [])
        for s in full_src:
            if s["sens"] != "public":
                for q in s["quotes"]:
                    if len(q) >= 12 and q not in shown:
                        self.assertFalse(q in text, q)
        self.assertGreater(len(full_text), len(text))

    def test_05_export_is_logged(self):
        self.export(self.cmp, "html", by="山田")
        self.export(self.cmp, "pptx", by="山田")
        self.export(self.cmp, "html", quotes="0")
        d = self.api(f"/api/research/{self.cmp}")
        logs = [x for x in d["log"] if x["stage"] == "書き出し"]
        self.assertEqual(d["exports"], logs)                              # 報告書の画面の「書き出した記録」
        texts = [x["text"] for x in logs]
        self.assertTrue(any("山田 が 共有用の HTML（根拠つき） で書き出しました" in t and "社内の引用を入れた" in t
                            for t in texts), texts)
        self.assertTrue(any("山田 が PowerPoint で書き出しました" in t for t in texts), texts)
        self.assertTrue(any("引用を入れない" in t for t in texts), texts)
        self.assertTrue(all("社外秘" in t for t in texts), texts)
        self.assertTrue(all(x.get("at") for x in logs))
        # 書き出せない形式は記録しない
        n = len(logs)
        self.assertEqual(self.api(f"/api/research/{self.cmp}/export?format=bogus").get("_status"), 400)
        logs = [x for x in self.api(f"/api/research/{self.cmp}")["log"] if x["stage"] == "書き出し"]
        self.assertEqual(len(logs), n)

    # ------------------------------------------------------------ PowerPoint
    def test_06_pptx_slides_notes_and_secret(self):
        for rid in (self.rid, self.cmp, self.tl):
            data, headers = self.export(rid, "pptx")
            self.assertIn("presentationml.presentation", headers["Content-Type"])
            self.assertIn(urllib.parse.quote("【社外秘】"), headers["Content-Disposition"])
            self.assertIn(urllib.parse.quote(".pptx"), headers["Content-Disposition"])
            slides, notes = pptx_slides(data)
            plan = share.slide_plan(rid)
            self.assertEqual(len(slides), len(plan), plan)
            for s, h in zip(slides, plan):
                self.assertIn(h, s)
                self.assertIn("【社外秘】", s)                              # 右上に社外秘
            d = share.share_data(rid)
            secs = [x for x in d["sections"] if x["kind"] != "summary"]
            for x in secs:                                                 # どの節にもスライドがある
                self.assertTrue(any(p == x["heading"] or p.startswith(x["heading"] + "（") for p in plan),
                                (x["heading"], plan))
            self.assertTrue(plan[-1].startswith("出典"))
            titles = {s["title"] for s in d["sources"] if s["used"]}
            all_notes = "\n".join(notes)
            self.assertTrue(any(t in all_notes for t in titles))          # ノートに出典（文書の名前）
            self.assertIn("出典:", all_notes)
            # 文は縮めずそのまま: 本文の文はどこかのスライドにそのまま入る
            all_slides = "\n".join(slides)
            for s in d["sents"].values():
                if s["sec"] != "summary" and len(s["text"]) > 4:
                    self.assertIn(re.sub(r"\s*\[[SW]\d+\]", "", s["text"]).replace("**", "")[:20],
                                  all_slides.replace("\n", ""))
            if rid != self.rid:
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    self.assertTrue(any("<a:tbl>" in z.read(n).decode() for n in z.namelist()
                                        if n.startswith("ppt/slides/slide")))   # 比較表・年表は表のスライド

    @unittest.skipUnless(shutil.which("soffice") or shutil.which("libreoffice"), "LibreOffice がありません")
    def test_07_pptx_opens_in_libreoffice(self):
        data, _ = self.export(self.cmp, "pptx")
        n = len(share.slide_plan(self.cmp))
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / "t.pptx"
            src.write_bytes(data)
            exe = shutil.which("soffice") or shutil.which("libreoffice")
            subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", d, str(src)],
                           check=True, capture_output=True, timeout=180)
            pdf = (Path(d) / "t.pdf").read_bytes()
        try:
            from pypdf import PdfReader
        except ImportError:
            self.assertTrue(pdf.startswith(b"%PDF"))
            return
        self.assertEqual(len(PdfReader(io.BytesIO(pdf)).pages), n)

    # ------------------------------------------------------------ 前の版・古い報告書
    def test_08_versions_and_errors(self):
        r = self.api(f"/api/research/{self.rid}")["research"]
        ver = int(r.get("version") or 1)
        text, headers, _, d = self.html(self.rid, version=str(ver))
        self.assertIn(f"第 {ver} 版", text)
        self.assertEqual(share.share_data(self.rid, ver)["version"], ver)
        data, _ = self.export(self.rid, "pptx", version=str(ver))
        self.assertTrue(data.startswith(b"PK"))
        self.assertEqual(self.api(f"/api/research/{self.rid}/export?format=html&version=99").get("_status") in
                         (400, 404), True)
        self.assertEqual(self.api("/api/research/nope/export?format=pptx").get("_status"), 404)
        # 節の無い古い報告書: HTML は本文だけで書き出せる・PowerPoint は書き出せない
        legacy = self.api("/api/research", {"theme": "古い報告書", "depth": "shallow"})["research"]["id"]
        db.write("UPDATE research SET status='done', report=?, body=? WHERE id=?",
                 ("# 古い報告書\n\n本文だけの古い報告書です。", json.dumps({"legacy": True}), legacy))
        text, _, _, d = self.html(legacy)
        self.assertTrue(share.share_data(legacy)["legacy"])
        self.assertEqual(d["sents"], {})
        self.assertIn("本文だけの古い報告書です。", text)
        res = self.api(f"/api/research/{legacy}/export?format=pptx")
        self.assertEqual(res.get("_status"), 400)


if __name__ == "__main__":
    unittest.main()

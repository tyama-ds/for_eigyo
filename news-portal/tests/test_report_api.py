"""レポート機能の API テスト（Phase 10: 自分のテンプレート・自由レポート・読み手と長さ・見出し単位の書き直し・
手での編集・版・根拠の確認）と、既存の主な API の動作確認。模擬の生成AIを使い、実際の生成AI・ネットワークは使わない。

    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import json
import sys
import time
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402
from support import art_id  # noqa: E402

ENV: support.Env | None = None


def setUpModule():
    global ENV
    ENV = support.Env()


def tearDownModule():
    if ENV:
        ENV.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.env = ENV
        self.S = ENV.server
        self.mock = ENV.mock
        self.mock.mode = ""
        self.mock.delay = 0.0
        self.mock.log.clear()

    def report(self, rid: str) -> dict:
        code, d = self.env.get("/api/research/report?id=" + rid)
        self.assertEqual(code, 200, d)
        return d["report"]

    def revise(self, rep: dict, section: int, expect: str = "done", **body) -> dict:
        body = {"id": rep["id"], "section": section, **body}
        code, r = self.env.post("/api/research/report/revise", body)
        self.assertEqual(code, 200, r)
        j = self.env.wait_job(r["job_id"])
        self.assertEqual(j["state"], expect, j)
        return j


class CoreSmoke(Base):
    """既存の主な入口が動くこと（Phase 10 の変更で壊していないこと）。"""

    def test_pages_and_static(self):
        for path in ("/", "/research", "/research/", "/favicon.ico", "/manifest.webmanifest"):
            code, body = self.env.get(path)
            self.assertEqual(code, 200, path)
            self.assertTrue(body, path)
        code, _ = self.env.get("/icons/../server.py")
        self.assertEqual(code, 404)

    def test_articles_and_archive(self):
        code, d = self.env.get("/api/articles")
        self.assertEqual(code, 200)
        self.assertTrue(d["articles"])
        code, d = self.env.get("/api/archive/search?q=" + "%E6%B0%B4%E7%B4%A0")   # 水素
        self.assertEqual(code, 200, d)
        self.assertEqual([a["id"] for a in d["articles"]], [art_id("steel2")])

    def test_host_and_origin_checks(self):
        for path in ("/api/research/templates", "/api/research/report/versions?id=x", "/api/research/report/evidence?id=x",
                     "/api/research/reports"):
            code, d = self.env.get(path, headers={"Host": "evil.example"})
            self.assertEqual(code, 403, path)
        for path in ("/api/research/templates", "/api/research/report/edit", "/api/research/report/revise",
                     "/api/research/report/restore", "/api/research/templates/draft"):
            code, d = self.env.post(path, {"x": 1}, headers={"Origin": "http://evil.example"})
            self.assertEqual(code, 403, path)
        code, d = self.env.delete("/api/research/templates?id=" + "0" * 16, headers={"Origin": "http://evil.example"})
        self.assertEqual(code, 403)

    def test_bad_bodies(self):
        for path in ("/api/research/templates", "/api/research/report/edit", "/api/research/report/revise",
                     "/api/research/report/restore", "/api/research/templates/draft"):
            code, d = self.env.request("POST", path, raw=b"{broken", headers={"Content-Type": "application/json"})
            self.assertEqual(code, 400, path)
            code, d = self.env.post(path, {})
            self.assertIn(code, (400, 404), path)
            self.assertFalse(d.get("ok"), path)

    def test_builtin_report_unchanged(self):
        rep = self.env.make_report(template="overview")
        self.assertEqual(rep["template"], "overview")
        self.assertNotIn("style", rep["stats"])
        self.assertNotIn("template_name", rep["stats"])
        heads = [s["head"] for s in self.S._split_sections(rep["markdown"])[1]]
        self.assertEqual(heads, [self.S._sec_title(s) for s in self.S.REPORT_TEMPLATES["overview"][1]])
        self.assertFalse(any("【書き方の指定】" in p for p in self.mock.log))
        self.assertTrue(all(1 <= int(n) <= len(rep["sources"]) for n in self.S._CITE_RE.findall(rep["markdown"])))

    def test_new_builtin_templates(self):
        code, d = self.env.get("/api/research/templates")
        keys = [b["key"] for b in d["builtin"]]
        for k in ("digest", "issues", "tech"):
            self.assertIn(k, keys)
            secs, err = self.S._clean_sections(self.S.REPORT_TEMPLATES[k][1])
            self.assertEqual(err, "", k)   # 見出しが互いに区別できる
        rep = self.env.make_report(template="digest")
        self.assertEqual(rep["template"], "digest")
        self.assertIn("## 今週の要点", rep["markdown"])

    def test_exports_md_docx(self):
        rep = self.env.make_report(template="brief")
        code, md = self.env.get("/api/research/report/export?id=" + rep["id"] + "&fmt=md")
        self.assertEqual(code, 200)
        self.assertIn("## 出典", md.decode("utf-8"))
        code, dx = self.env.get("/api/research/report/export?id=" + rep["id"] + "&fmt=docx")
        self.assertEqual(code, 200)
        with zipfile.ZipFile(io.BytesIO(dx)) as z:
            self.assertIn("word/document.xml", z.namelist())


class Templates(Base):
    def tearDown(self):
        for t in self.S.list_templates():
            self.S.delete_template(t["id"])

    def save(self, **body):
        return self.env.post("/api/research/templates", body)

    def test_crud_and_validation(self):
        code, r = self.save(name="週次の業界動向", sections="1. 今週の要点 (3項目以内)\n## 各社の動き（会社ごとに1〜2文）\n- 来週の注目点 [3]",
                            audience="boss", length="short", instructions="数値を中心に")
        self.assertEqual(code, 200, r)
        t = r["template"]
        self.assertEqual(t["sections"], ["今週の要点（3項目以内）", "各社の動き（会社ごとに1〜2文）", "来週の注目点"])
        self.assertEqual((t["audience"], t["length"], t["instructions"]), ("boss", "short", "数値を中心に"))
        # 同じ名前・標準の形式の名前・似た見出し・空・多すぎる・知らない id は断る
        self.assertEqual(self.save(name="週次の業界動向", sections="A面\nB面")[0], 400)
        self.assertEqual(self.save(name="概況レポート", sections="A面\nB面")[0], 400)
        self.assertEqual(self.save(name="x", sections="動向\n動向のまとめ")[0], 400)
        self.assertEqual(self.save(name="x", sections="")[0], 400)
        self.assertEqual(self.save(name="", sections="A面")[0], 400)
        self.assertEqual(self.save(name="x", sections="\n".join(f"見出し{i}番" for i in range(13)))[0], 400)
        self.assertEqual(self.save(name="x", sections=["あ" * 41])[0], 400)
        self.assertEqual(self.save(id="f" * 16, name="x", sections="A面")[0], 400)
        self.assertEqual(self.save(id=123, name="x", sections="A面")[0], 400)
        # 上書き（知らない読み手は「指定なし」に）
        code, r = self.save(id=t["id"], name="週次（改）", sections=["要点", "注目点（2項目）"], audience="nobody")
        self.assertEqual(code, 200, r)
        self.assertEqual((r["template"]["name"], r["template"]["audience"]), ("週次（改）", ""))
        self.assertEqual(r["template"]["created_at"], t["created_at"])
        code, d = self.env.get("/api/research/templates")
        self.assertEqual([x["name"] for x in d["templates"]], ["週次（改）"])
        self.assertEqual(self.env.delete("/api/research/templates?id=" + t["id"])[0], 200)
        self.assertEqual(self.env.delete("/api/research/templates?id=" + t["id"])[0], 404)
        self.assertEqual(self.env.delete("/api/research/templates?id=../x")[0], 404)

    def test_report_with_custom_template(self):
        code, r = self.save(name="週次の業界動向", sections="今週の要点（3項目以内。各1文）\n各社の動き\n来週の注目点", audience="boss")
        tid = r["template"]["id"]
        self.mock.log.clear()
        rep = self.env.make_report(template="custom:" + tid, length="short", instructions="数値を中心に")
        self.assertEqual(rep["template"], "custom")
        self.assertEqual(rep["stats"]["template_name"], "週次の業界動向")
        self.assertEqual(rep["stats"]["style"], {"audience": "boss", "length": "short", "instructions": "数値を中心に", "request": ""})
        self.assertTrue(rep["title"].startswith("週次の業界動向: "))
        heads = [s["head"] for s in self.S._split_sections(rep["markdown"])[1]]
        self.assertEqual(heads, ["今週の要点", "各社の動き", "来週の注目点"])
        # 書き方の指定は最終段にだけ入る（部分要約には入れない）
        maps = [p for p in self.mock.log if "箇条書きで抽出してください" in p]
        finals = [p for p in self.mock.log if "部分メモを統合し、Markdown で" in p]
        self.assertTrue(maps and finals)
        self.assertFalse(any("【書き方の指定】" in p for p in maps))
        self.assertTrue(all("上長・役員" in p and "短めに" in p and "数値を中心に" in p for p in finals))
        code, d = self.env.get("/api/research/reports")
        row = next(x for x in d["reports"] if x["id"] == rep["id"])
        self.assertEqual(row["kind_name"], "週次の業界動向")
        # テンプレートを消しても、作成済みのレポートは見出しごとに書き直せる（書き方の補足を控えてある）
        self.S.delete_template(tid)
        self.mock.log.clear()
        self.revise(rep, 0, mode="rewrite")
        self.assertIn("この見出しの書き方: 3項目以内。各1文", self.mock.log[-1])
        # 無いテンプレートでは作らない
        code, r = self.env.post("/api/research/report", {"ids": [art_id("steel1")], "template": "custom:" + tid})
        self.assertEqual(code, 400, r)

    def test_free_report(self):
        code, r = self.env.post("/api/research/templates/draft",
                                {"request": "競合3社の設備投資を会社ごとに整理し、最後に商談で使える論点を3つ", "ids": [art_id("steel1")]})
        self.assertEqual(code, 200, r)
        # 似ていて区別できない見出し（各社の設備投資 と 各社の設備投資の比較）は落とす
        self.assertEqual(r["sections"], ["各社の設備投資（会社ごとに1〜2文）", "投資の狙いの違い（3項目以内）", "商談で使える論点（3項目）"])
        self.assertIn("日本製鉄", self.mock.log[-1])   # 材料の記事の見出しを渡している
        rep = self.env.make_report(template="free", free={"name": r["name"], "sections": r["sections"]},
                                   request="競合3社の設備投資を会社ごとに整理し、最後に商談で使える論点を3つ")
        self.assertEqual(rep["template"], "custom")
        self.assertEqual(rep["stats"]["template_name"], "競合の設備投資")
        self.assertEqual([s["head"] for s in self.S._split_sections(rep["markdown"])[1]],
                         ["各社の設備投資", "投資の狙いの違い", "商談で使える論点"])
        self.assertTrue(any("利用者の依頼（こういうレポートにしたい）: 競合3社" in p for p in self.mock.log))
        # 構成が無い・壊れている自由レポートは作らない
        for free in (None, {}, {"sections": ""}, {"sections": "動向\n動向のまとめ"}, {"sections": 5}):
            code, r2 = self.env.post("/api/research/report", {"ids": [art_id("steel1")], "template": "free", "free": free})
            self.assertEqual(code, 400, (free, r2))
        self.assertEqual(self.env.post("/api/research/templates/draft", {"request": "あ"})[0], 400)
        self.mock.mode = "fail"
        code, r = self.env.post("/api/research/templates/draft", {"request": "設備投資のまとめ"})
        self.assertEqual(code, 502, r)
        self.assertIn("見出しを自分で書けば", r["error"])


class Revise(Base):
    def test_rewrite_keeps_other_sections_and_versions(self):
        rep = self.env.make_report(template="overview")
        pre0, secs0 = self.S._split_sections(rep["markdown"])
        j = self.revise(rep, 1, mode="rewrite", base_ver=1)
        self.assertEqual((j["ver"], j["report_id"]), (2, rep["id"]))
        rep2 = self.report(rep["id"])
        _, secs = self.S._split_sections(rep2["markdown"])
        self.assertEqual([s["head"] for s in secs], [s["head"] for s in secs0])
        for i, (a, b) in enumerate(zip(secs0, secs)):
            if i == 1:
                self.assertIn("書き直し: ", b["body"])
                self.assertNotEqual(a["body"], b["body"])
            else:
                self.assertEqual(a["body"], b["body"], i)
        self.assertEqual(rep2["sources"], rep["sources"])
        self.assertEqual(rep2["stats"]["ver"], 2)
        # 版: 作成時と書き直し後。前の版を読める・戻せる（戻した結果も版になる）
        code, v = self.env.get("/api/research/report/versions?id=" + rep["id"])
        self.assertEqual([(x["ver"], x["current"]) for x in v["versions"]], [(2, True), (1, False)])
        self.assertEqual(v["versions"][1]["note"], "作成時")
        self.assertIn("を書き直し", v["versions"][0]["note"])
        code, d = self.env.get("/api/research/report?id=" + rep["id"] + "&ver=1")
        self.assertEqual((d["report"]["viewing_ver"], d["report"]["markdown"]), (1, self.S._join_sections(pre0, secs0)))
        self.assertEqual(self.env.get("/api/research/report?id=" + rep["id"] + "&ver=9")[0], 404)
        self.assertEqual(self.env.get("/api/research/report?id=" + rep["id"] + "&ver=abc")[0], 404)
        code, r = self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": 1, "base_ver": 2})
        self.assertEqual(code, 200, r)
        self.assertEqual((r["report"]["stats"]["ver"], r["report"]["markdown"]), (3, d["report"]["markdown"]))
        self.assertEqual(self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": 3})[0], 400)   # いまの版
        self.assertEqual(self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": 99})[0], 404)
        self.assertEqual(self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": True})[0], 400)

    def test_modes_and_prompt(self):
        rep = self.env.make_report(template="brief")
        _, secs0 = self.S._split_sections(rep["markdown"])
        self.mock.log.clear()
        j = self.revise(rep, 0, mode="shorter")
        self.assertLess(j["after_chars"], j["before_chars"])
        p = self.mock.log[-1]
        self.assertIn("およそ半分の長さ", p)
        self.assertIn("この見出しの書き方: 5項目以内。各項目1〜2文＋出典番号", p)   # テンプレートの書き方の補足
        self.assertIn("【いまの本文（「要点ブリーフ」の見出し「要点」）】", p)
        self.assertIn("他の見出し（ひとこと所感）の内容は書かない", p)
        # 短くするときは、いまの本文が引用している出典だけを渡す
        cited = {int(n) for n in self.S._CITE_RE.findall(secs0[0]["body"])}
        shown = {n for n, *_ in self.mock._article_lines(self.mock._block(p, "記事"))}
        self.assertEqual(shown, cited)
        j = self.revise(self.report(rep["id"]), 0, mode="longer")
        self.assertGreater(j["after_chars"], j["before_chars"])
        self.assertEqual(j["shown"], 4)   # 詳しくするときは、ほかの出典も渡す
        j = self.revise(self.report(rep["id"]), 1, mode="custom", instructions="結論を先に")
        self.assertIn("- 利用者の指示: 結論を先に", self.mock.log[-1])
        self.assertIn("指示を反映: 結論を先に", self.report(rep["id"])["markdown"])
        self.assertEqual(self.report(rep["id"])["stats"]["ver"], 4)

    def test_add_articles(self):
        rep = self.env.make_report(template="brief")
        n0 = len(rep["sources"])
        add = [art_id("batt1"), art_id("batt2"), art_id("steel1")]   # steel1 は既に出典にある
        j = self.revise(rep, 0, mode="custom", instructions="電池の話も足す", add_ids=add)
        self.assertEqual((j["add_asked"], j["added"]), (2, 2))
        rep2 = self.report(rep["id"])
        self.assertEqual([s["n"] for s in rep2["sources"]], list(range(1, n0 + 3)))
        self.assertEqual({s["id"] for s in rep2["sources"][n0:]}, {art_id("batt1"), art_id("batt2")})
        self.assertEqual(rep2["article_ids"][-2:], [s["id"] for s in rep2["sources"][n0:]])
        self.assertIn(f"[{n0 + 1}]", rep2["markdown"])
        self.assertIn(f"[{n0 + 2}]", rep2["markdown"])
        # 前の版に戻すと、足した出典も元に戻る
        code, r = self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": 1})
        self.assertEqual(len(r["report"]["sources"]), n0)
        # 生成AIが追加の記事を使わなかったら、出典に足さない
        self.mock.mode = "ignore_new"
        j = self.revise(self.report(rep["id"]), 0, mode="rewrite", add_ids=[art_id("semi1")])
        self.assertEqual((j["add_asked"], j["added"]), (1, 0))
        self.assertEqual(len(self.report(rep["id"])["sources"]), n0)
        # 追加の記事の一部だけが引用されたら、番号を詰めて足す
        self.mock.mode = ""
        orig = self.mock._revise

        def partial(p):   # 2件足して、後ろの1件だけ引用する
            out = orig(p)
            return "\n".join(ln for ln in out.split("\n") if f"[{n0 + 1}]" not in ln)
        self.mock._revise = partial
        try:
            j = self.revise(self.report(rep["id"]), 0, mode="rewrite", add_ids=[art_id("semi1"), art_id("semi2")])
        finally:
            del self.mock._revise
        self.assertEqual((j["add_asked"], j["added"]), (2, 1))
        rep3 = self.report(rep["id"])
        self.assertEqual([s["n"] for s in rep3["sources"]], list(range(1, n0 + 2)))
        self.assertIn(f"[{n0 + 1}]", rep3["markdown"])
        self.assertNotIn(f"[{n0 + 2}]", rep3["markdown"])

    def test_guards(self):
        rep = self.env.make_report(template="brief")
        before = self.report(rep["id"])
        post = lambda **b: self.env.post("/api/research/report/revise", {"id": rep["id"], **b})
        self.assertEqual(post(section=99)[0], 400)
        self.assertEqual(post(section="0")[0], 400)
        self.assertEqual(post(section=True)[0], 400)
        self.assertEqual(post(section=0, base_ver=5)[0], 409)
        self.assertEqual(post(section=0, base_ver="1")[0], 400)
        self.assertEqual(post(section=0, head="別の見出し")[0], 409)
        self.assertEqual(post(section=0, mode="custom")[0], 400)                       # 指示も足す記事も無い
        self.assertEqual(post(section=0, add_ids=["a" * 16] * 2 + [f"{i:016x}" for i in range(31)])[0], 400)
        self.assertEqual(self.env.post("/api/research/report/revise", {"id": "nope", "section": 0})[0], 404)
        # 出典番号の無い回答・失敗・足す記事が見つからない → レポートは変えない
        self.mock.mode = "nocite"
        j = self.revise(rep, 0, expect="error", mode="rewrite")
        self.assertIn("出典番号がありません", j["error"])
        self.mock.mode = "fail"
        j = self.revise(rep, 0, expect="error", mode="rewrite")
        self.assertIn("書き直しに失敗しました", j["error"])
        self.mock.mode = ""
        j = self.revise(rep, 0, expect="error", mode="rewrite", add_ids=["0123456789abcdef"])
        self.assertIn("追加する記事が見つかりません", j["error"])
        self.assertEqual(self.report(rep["id"]), before)
        code, v = self.env.get("/api/research/report/versions?id=" + rep["id"])
        self.assertEqual([x["ver"] for x in v["versions"]], [1])
        # 範囲外の出典番号は除く
        self.mock.mode = "badcite"
        j = self.revise(rep, 0, mode="rewrite")
        self.assertEqual(j["bad_cites"], 1)
        self.assertNotIn("[9876]", self.report(rep["id"])["markdown"])

    def test_one_revise_at_a_time_and_conflict(self):
        rep = self.env.make_report(template="brief")
        self.mock.delay = 3.0   # 書き直しが終わる前に、次の2つの要求が必ず届く長さ
        code, r = self.env.post("/api/research/report/revise", {"id": rep["id"], "section": 0})
        self.assertEqual(code, 200, r)
        code2, r2 = self.env.post("/api/research/report/revise", {"id": rep["id"], "section": 1})
        self.assertEqual(code2, 409, r2)
        # 書き直しの間に手で編集されたら、書き直しは保存しない
        code3, r3 = self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": "## 要点\n- 手で直した [1]"})
        self.assertEqual(code3, 200, r3)
        j = self.env.wait_job(r["job_id"])
        self.assertEqual(j["state"], "error", j)
        self.assertTrue(j.get("conflict"))
        self.assertEqual(self.report(rep["id"])["markdown"], "## 要点\n- 手で直した [1]")
        self.mock.delay = 0.0
        self.revise(self.report(rep["id"]), 0)   # 終わった後は、また書き直せる

    def test_section_without_citations_and_headings_kept(self):
        """元から出典番号の無い見出し（「確認したいこと」など）は書き直せる。ほかの見出しの行は字面のまま。"""
        rep = self.env.make_report(template="brief")
        md = "## 開発言語は C#\n- 番号つき [1]\n\n##   余白つき   ##\n- 確認したい点は何か\n- もう1つの質問"
        code, r = self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": md})
        self.assertEqual(code, 200, r)
        self.mock.mode = "nocite"
        j = self.revise(self.report(rep["id"]), 1, mode="rewrite")          # 出典番号の無い見出し: 通る
        out = self.report(rep["id"])["markdown"]
        self.assertIn("## 開発言語は C#\n- 番号つき [1]", out)
        self.assertIn("##   余白つき   ##\n- 書き直し: 確認したい点は何か", out)
        j = self.revise(self.report(rep["id"]), 0, expect="error", mode="rewrite")   # 出典番号のある見出し: 番号が消えたら採用しない
        self.assertIn("出典番号がありません", j["error"])
        self.assertEqual(self.env.post("/api/research/report/restore", {"id": rep["id"], "ver": 10 ** 30})[0], 404)

    def test_article_source_limit(self):
        rep = self.env.make_report(template="brief")
        n = len(rep["sources"])
        rep["sources"] += [{"n": n + i + 1, "id": f"{i:016x}", "title": "x", "source": "s", "published": "", "link": ""}
                           for i in range(self.S.REPORT_MAX_ARTICLES - n)]
        self.S._save_report(rep)
        code, r = self.env.post("/api/research/report/revise", {"id": rep["id"], "section": 0, "add_ids": [art_id("batt1")]})
        self.assertEqual(code, 400, r)
        self.assertIn("件までです", r["error"])

    def test_long_whitespace_heading_is_fast(self):
        rep = self.env.make_report(template="brief")
        md = "## 要点" + " " * 20000 + "（補足）\n- 本文 [1]"
        t0 = time.time()
        self.assertEqual(self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": md})[0], 200)
        self.report(rep["id"])
        self.assertEqual(self.env.get("/api/research/report/evidence?id=" + rep["id"])[0], 200)
        self.assertLess(time.time() - t0, 3.0)

    def test_fallback_report_refused(self):
        rep = self.env.make_report(template="brief")
        rep["stats"]["fallback"] = True
        self.S._save_report(rep)
        code, r = self.env.post("/api/research/report/revise", {"id": rep["id"], "section": 0})
        self.assertEqual(code, 400, r)


class Edit(Base):
    def test_edit_versions_and_exports(self):
        rep = self.env.make_report(template="brief")
        md = "## 要点\r\n- 手で直した行\x00\x07 [1][999]\n\n## 追記\n- もう1行 [2]"
        code, r = self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": md, "title": " 直した\n題名 ", "base_ver": 1})
        self.assertEqual(code, 200, r)
        self.assertEqual((r["bad_cites"], r["changed"]), (1, True))
        self.assertEqual(r["report"]["markdown"], "## 要点\n- 手で直した行 [1]\n\n## 追記\n- もう1行 [2]")
        self.assertEqual(r["report"]["title"], "直した 題名")
        self.assertEqual(r["report"]["stats"]["ver"], 2)
        self.assertEqual(r["report"]["sources"], rep["sources"])
        # 同じ内容の保存は版を増やさない
        code, r = self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": r["report"]["markdown"], "base_ver": 2})
        self.assertEqual((code, r["changed"], r["report"]["stats"]["ver"]), (200, False, 2))
        # 食い違い・空・長すぎる・形の違う値
        post = lambda **b: self.env.post("/api/research/report/edit", {"id": rep["id"], **b})[0]
        self.assertEqual(post(markdown="x [1]", base_ver=1), 409)
        self.assertEqual(post(markdown="  \n "), 400)
        self.assertEqual(post(markdown="[999]"), 400)             # 範囲外の番号を除くと空
        self.assertEqual(post(markdown="a" * (self.S.REPORT_EDIT_MAX + 1)), 400)
        self.assertLess(self.S.REPORT_EDIT_MAX * 3 + 2000, self.S.MAX_BODY)   # 上限いっぱいの日本語の本文が POST の上限に収まる
        self.assertEqual(post(markdown=["x"]), 400)
        self.assertEqual(post(markdown="x", base_ver=0), 400)
        self.assertEqual(self.env.post("/api/research/report/edit", {"id": "nope", "markdown": "x"})[0], 404)
        # 書き出しは直した内容
        code, out = self.env.get("/api/research/report/export?id=" + rep["id"] + "&fmt=md")
        self.assertIn("手で直した行 [1]", out.decode("utf-8"))
        self.assertIn("# 直した 題名", out.decode("utf-8"))
        code, dx = self.env.get("/api/research/report/export?id=" + rep["id"] + "&fmt=docx")
        with zipfile.ZipFile(io.BytesIO(dx)) as z:
            self.assertIn("手で直した行", z.read("word/document.xml").decode("utf-8"))
        # 一覧に版が出る
        code, d = self.env.get("/api/research/reports")
        self.assertEqual(next(x for x in d["reports"] if x["id"] == rep["id"])["ver"], 2)

    def test_version_limit_and_delete(self):
        rep = self.env.make_report(template="brief")
        for i in range(self.S.REPORT_VERSIONS_MAX + 3):
            code, r = self.env.post("/api/research/report/edit", {"id": rep["id"], "markdown": f"## 要点\n- {i} 回目 [1]"})
            self.assertEqual(code, 200, r)
        code, v = self.env.get("/api/research/report/versions?id=" + rep["id"])
        vers = [x["ver"] for x in v["versions"]]
        self.assertEqual(len(vers), self.S.REPORT_VERSIONS_MAX)
        self.assertEqual(vers[0], self.S.REPORT_VERSIONS_MAX + 4)
        self.assertEqual(self.env.delete("/api/research/report?id=" + rep["id"])[0], 200)
        self.assertEqual(self.env.get("/api/research/report/versions?id=" + rep["id"])[0], 404)
        conn = self.S._db()
        try:
            self.assertEqual(conn.execute("SELECT count(*) FROM report_versions WHERE report_id = ?", (rep["id"],)).fetchone()[0], 0)
        finally:
            conn.close()


class Evidence(Base):
    def make(self, markdown: str, keys=("steel1", "steel2", "steel3", "batt1"), extra_sources=()) -> dict:
        arts = {a["id"]: a for a in self.env.articles}
        sources = []
        for i, k in enumerate(keys):
            a = arts[art_id(k)]
            sources.append({"n": i + 1, "id": a["id"], "title": a["title"], "source": a["source"],
                            "published": a["published"][:10], "link": a["link"]})
        sources += list(extra_sources)
        rep = {"id": self.S.secrets.token_hex(8), "created_at": time.time(), "title": "概況レポート: 根拠の確認のテスト",
               "question": "鉄鋼と電池の投資を整理する", "template": "overview", "filters": {"q": "鉄鋼"},
               "article_ids": [s["id"] for s in sources if not s["id"].startswith("doc:")], "markdown": markdown,
               "sources": sources, "model": "local:mock", "stats": {"articles": len(keys)}}
        self.S._save_report(rep)
        return rep

    def evidence(self, rep: dict) -> dict:
        code, ev = self.env.get("/api/research/report/evidence?id=" + rep["id"])
        self.assertEqual(code, 200, ev)
        return ev

    def flags(self, ev: dict, text: str) -> list[tuple[str, str]]:
        it = next((x for x in ev["items"] if text in x["text"]), None)
        self.assertIsNotNone(it, (text, [x["text"] for x in ev["items"]]))
        return [(f["kind"], f["token"]) for f in it["flags"]]

    def test_numbers_dates_names(self):
        d1 = next(a for a in self.env.articles if a["id"] == art_id("steel1"))["published"][:10]
        y, m, d = d1.split("-")
        rep = self.make("\n".join([
            "## 概況",
            "日本製鉄は電炉に1.2兆円を投資する。[1] 表記が違っても同じ: 投資は12,000億円で、CO2を３０％減らす [1]。",
            "- JFEスチールの実証炉は年5万トン（50,000トン）で300億円 [2]",
            "- 神戸製鋼所は鋼材価格を8%引き上げる [3]",                       # 記事は 5%
            "- 日本製鉄の投資額は4500億円だった [1]",                          # [4] の記事の数値
            f"- {d1} 鉄鋼新聞: 日本製鉄が発表 [1]",                            # 記事の日付
            f"- {int(m)}月{int(d)}日に発表した [1]",
            "- 2019-01-15 に発表した [1]",                                     # 記事に無い日付
            "- ブルースコープ社と Acme Corp が提携した [2]",                  # どの出典にも無い語
            "- 投資総額は9999億円にのぼる",                                    # 数値があるのに出典番号が無い
            "- 今後の動きに注目する",                                          # 出典番号も数値も無い（印は付けない）
            "（この見出しは生成できませんでした: mock）",
            "| 期間 | 件数 |", "|---|---|", "| 今期 | 120 |",
        ]))
        ev = self.evidence(rep)
        self.assertEqual(self.flags(ev, "1.2兆円を投資する"), [])
        self.assertEqual(self.flags(ev, "12,000億円"), [])
        self.assertEqual(self.flags(ev, "年5万トン"), [])
        self.assertEqual(self.flags(ev, "8%引き上げる"), [("number", "8%")])
        self.assertEqual(self.flags(ev, "4500億円だった"), [("number", "4500億")])
        it = next(x for x in ev["items"] if "4500億円だった" in x["text"])
        self.assertEqual(it["flags"][0]["elsewhere"], [4])                     # 別の出典 [4] にはある
        self.assertIn("[4] にはあります", it["flags"][0]["msg"])
        self.assertEqual(self.flags(ev, "鉄鋼新聞: 日本製鉄が発表"), [])
        self.assertEqual(self.flags(ev, "日に発表した"), [])
        self.assertEqual(self.flags(ev, "2019-01-15"), [("date", "2019-01-15")])
        self.assertEqual(self.flags(ev, "Acme"), [("weak", ""), ("name", "ブルースコープ"), ("name", "Acme"), ("name", "Corp")])
        self.assertEqual(self.flags(ev, "9999億円"), [("uncited", "9999億")])
        self.assertFalse(any("今後の動きに注目" in x["text"] or "生成できませんでした" in x["text"] or "今期" in x["text"] for x in ev["items"]))
        # 根拠の文: 出典の中でいちばん近い文
        it = next(x for x in ev["items"] if "年5万トン" in x["text"])
        self.assertEqual((it["cites"], it["quotes"][0]["n"]), ([2], 2))
        self.assertIn("処理能力は年5万トン", it["quotes"][0]["quote"])
        sm = ev["summary"]
        self.assertEqual((sm["flagged"], sm["uncited"], sm["unused_sources"], sm["missing_sources"]), (5, 2, [4], 0))
        self.assertEqual(ev["ver"], 1)

    def test_review_cases(self):
        """表記の違う複合の数・表の中の出典・Q&A の問い・変化ブリーフの件数の文・太字だけの行。"""
        rep = self.make("\n".join([
            "## 概況",
            "- 日本製鉄は1兆2000億円を投資する [1]",                   # 記事は「約1.2兆円」「約1兆2000億円」
            "- 日本製鉄の投資は2000億円だ [1]",                         # 「1兆2000億円」の一部に当てない
            "**日本製鉄（2030年目標）**",                               # 太字だけの行は小見出し
            "| 会社 | 金額 | 出典 |", "|---|---|---|", "| パナソニック | 4500億円 | [4] |",
        ]))
        ev = self.evidence(rep)
        self.assertEqual(self.flags(ev, "1兆2000億円を投資"), [])
        self.assertEqual(self.flags(ev, "2000億円だ"), [("number", "2000億")])
        self.assertFalse(any("2030年目標" in x["text"] or "パナソニック" in x["text"] for x in ev["items"]))
        self.assertEqual(ev["summary"]["unused_sources"], [2, 3])        # 表の中の [4] は使われている
        qa = self.make("## 問い\n2030年までに1.2兆円を投資するのはどこ？\n\n## 回答\n日本製鉄です [1]")
        qa["template"] = "qa"
        self.S._save_report(qa)
        ev = self.evidence(qa)
        self.assertEqual([x["text"] for x in ev["items"]], ["日本製鉄です [1]"])
        self.assertEqual(ev["summary"]["flagged"], 0)
        ch = self.make("## 変化の要約\n今期は25件で、前期の10件から15件増えた。\n- 投資額は9999億円にのぼる")
        self.assertEqual(self.evidence(ch)["summary"]["flagged"], 2)      # 概況レポートでは、数値があって出典番号の無い文に印
        ch["template"] = "change"
        self.S._save_report(ch)
        self.assertEqual(self.evidence(ch)["summary"]["flagged"], 0)      # 変化ブリーフは件数の文に出典番号を付けない決まり

    def test_missing_and_doc_sources(self):
        doc = self.S.add_doc_text("訪問メモ", "先方は来期に設備を更新する予定。予算は約80億円と聞いた。")
        chunk = self.S.doc_passages(doc["id"])[0]
        extra = [{"n": 3, "id": "feedfacefeedface", "title": "消えた記事", "source": "どこか", "published": "2026-01-01", "link": ""},
                 {"n": 4, "id": f"doc:{chunk['id']}", "title": "訪問メモ（本文）", "source": "外部資料", "published": "", "link": ""}]
        rep = self.make("## 概況\n- 消えた記事によれば売上は777億円 [3]\n- 予算は約80億円 [4]\n- 予算は約90億円 [4]\n"
                        "- 一部が消えた出典の文は判定しない 555億円 [1][3]", keys=("steel1", "steel2"), extra_sources=extra)
        ev = self.evidence(rep)
        self.assertEqual(self.flags(ev, "777億円"), [("missing", "")])
        self.assertEqual(self.flags(ev, "約80億円"), [])
        self.assertEqual(self.flags(ev, "約90億円"), [("number", "90億")])
        self.assertEqual(self.flags(ev, "555億円"), [])
        self.assertEqual(ev["summary"]["missing_sources"], 1)
        it = next(x for x in ev["items"] if "約80億円" in x["text"])
        self.assertIn("予算は約80億円と聞いた", it["quotes"][0]["quote"])
        self.assertEqual(self.env.get("/api/research/report/evidence?id=nope")[0], 404)


if __name__ == "__main__":
    unittest.main()

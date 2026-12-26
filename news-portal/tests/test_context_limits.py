"""文脈長（トークンの上限）まわりのテスト。

利用者からの報告: 論文 19 件で技術動向レポートを作ると、トークンの上限でいくつかの見出しが出力されなかった
（設定の文脈長は 8192。接続先のモデルの設定と違う可能性もある）。ここでは模擬の生成AIを実際の接続先に近づけて確かめる:
- 見出し1つが1回の回答の上限より長い → 続きを書かせて最後まで書く（メモが多くても続きを書かせられる）
- 接続先の実際の文脈長が設定より小さい（エラーで断る／接続先から読める／文脈長いっぱいで止まる）→ 合わせて作る
- 実際のトークン数が見積もりより多いモデル → usage の実測で量を減らす
"""
from __future__ import annotations

import re
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402

ENV: support.Env | None = None
PAPERS: list[str] = []
TECH_HEADS = ["技術の概況", "主な技術・方式", "各社の取り組み", "実用化の時期と課題", "今後の注目点"]


def setUpModule():
    global ENV
    ENV = support.Env()
    now = time.time()
    arts = []
    for i in range(19):   # 論文 19 件（長い題名と 300 字ほどの要旨）
        aid = support.art_id(f"paper{i}")
        PAPERS.append(aid)
        arts.append({"id": aid, "source_id": "t-paper", "source": "論文誌", "category": "論文",
                     "title": f"第{i + 1}報 水素還元製鉄における炉内反応の数値解析と実証炉での検証に関する研究（方式{i + 1}の比較と課題の整理）",
                     "link": f"https://example.com/paper{i}",
                     "summary": (f"本研究は方式{i + 1}の水素還元について、炉内の温度分布と還元率の関係を数値解析で調べ、実証炉の測定値と比べた。"
                                 "還元率は温度と水素濃度に強く依存し、条件によっては従来法より二酸化炭素の排出を大きく減らせることを示した。"
                                 "一方で、熱の補償と設備の耐久性、水素の供給コストが実用化の課題として残る。") * 2,
                     "published": time.strftime("%Y-%m-%dT09:00:00+09:00", time.gmtime(now - i * 86400 + 9 * 3600)),
                     "published_ts": now - i * 86400})
    ENV.server.archive_add(arts)
    # 論文の本文（取得済みのキャッシュ。1件 約6,000字）。fulltext=True のレポートだけが使う
    para = ("水素還元では、炉内の温度分布と還元率の関係が鍵になる。実証炉の測定では、水素濃度を上げるほど還元率が高まる一方、"
            "吸熱反応のため炉内の温度が下がり、熱の補償が要る。設備の耐久性と水素の供給コストも課題として残る。")
    ENV.server._pages_put([{"article_id": a["id"], "link": a["link"],
                            "text": "".join(f"（{i + 1}-{k + 1}）" + para for k in range(6000 // len(para) + 1)),
                            "via": "urllib", "error": "", "fetched_at": now, "chars": 6000, "pages": 1, "urls_json": "[]", "note": ""}
                           for i, a in enumerate(arts)])


def tearDownModule():
    if ENV:
        ENV.close()


class Base(unittest.TestCase):
    def setUp(self):
        self.env, self.S, self.mock = ENV, ENV.server, ENV.mock
        m = self.mock
        m.mode, m.delay, m.n_ctx, m.overflow, m.tok_ratio, m.usage = "", 0.0, 0, "error", 1.0, True
        m.reject_stream_options, m.lmstudio_ctx, m.props_ctx, m.long_items = False, 0, 0, 0
        m.rich_notes = m.think_tokens = m.think_final = 0
        m.overflows, m.max_prompt_tokens = 0, 0
        m.log.clear()
        self.S._ctx_forget()
        self.S._USAGE_REJECTED.clear()

    def tech(self, **kw) -> dict:
        return self.env.make_report(template="tech", ids=PAPERS, question="水素還元製鉄の技術動向を整理する", **kw)

    def sections(self, rep: dict) -> list[dict]:
        return self.S._split_sections(rep["markdown"])[1]

    def assert_complete(self, rep: dict):
        """5 つの見出しがすべて書けている（生成できなかった・途中で省略した見出しが無い）。"""
        secs = self.sections(rep)
        self.assertEqual([s["head"] for s in secs], TECH_HEADS)
        st = rep["stats"]
        self.assertEqual(st["sections_failed"], [], rep["markdown"][:400])
        self.assertEqual(st["sections_cut"], [])
        self.assertFalse(st["fallback"])
        self.assertNotIn("生成できませんでした", rep["markdown"])
        self.assertNotIn("以降は省略", rep["markdown"])
        for s in secs:
            self.assertTrue(self.S._CITE_RE.search(s["body"]), s["head"])


class LongSections(Base):
    """見出し1つが1回の回答の上限（約 2,250 字）より長いとき、続きを書かせて最後まで書く。"""

    def test_long_sections_are_written_to_the_end(self):
        self.mock.long_items = 60          # 見出し1つが 60 項目（約 4,500 字）
        self.mock.n_ctx = 8192             # 接続先の文脈長は設定どおり
        rep = self.tech()
        self.assert_complete(rep)
        for s in self.sections(rep):       # どの見出しも 60 項目が順番どおり、重なりなく書けている
            nums = [int(x) for x in re.findall(r"項目(\d{3})", s["body"])]
            self.assertEqual(nums, list(range(1, 61)), s["head"])
        self.assertGreaterEqual(rep["stats"]["continued"], 5)
        self.assertEqual(self.mock.overflows, 0)                       # 入力が文脈長を超えた依頼は1つも無い
        self.assertLessEqual(self.mock.max_prompt_tokens, 8192 - 900)  # 続きの依頼も、回答の分を空けて収まっている
        cont = [p for p in self.mock.log if "上の本文の続きだけを書いて" in p]
        self.assertTrue(cont)
        self.assertTrue(all("【ここまでに書いた本文の末尾】" in p and "項目001" not in p.split("【ここまでに書いた本文の末尾】")[-1] for p in cont[1:]))

    def test_very_long_section_is_cut_with_a_note(self):
        self.mock.long_items = 400         # 続きを CONT_MAX 回書かせても終わらない長さ
        self.mock.n_ctx = 8192
        rep = self.tech()
        st = rep["stats"]
        self.assertEqual(st["sections_failed"], [])
        self.assertEqual(st["sections_cut"], TECH_HEADS)               # 書き切れなかった見出しを知らせる
        for s in self.sections(rep):
            nums = [int(x) for x in re.findall(r"項目(\d{3})", s["body"])]
            self.assertEqual(nums, list(range(1, len(nums) + 1)))      # 書けた分は順番どおり
            self.assertGreater(len(nums), 100)                         # 続きを書かせた分だけ長く書けている（1回分は約30項目）
            self.assertTrue(s["body"].rstrip().endswith("（文字数の上限のため、以降は省略しました）"))

    def test_revise_long_section(self):
        rep = self.tech()
        self.mock.long_items = 0
        orig = self.mock._revise
        self.mock._revise = lambda p: self.mock._long(p)               # 書き直しの回答が上限より長い
        self.mock.long_items = 50
        try:
            code, r = self.env.post("/api/research/report/revise", {"id": rep["id"], "section": 1, "mode": "longer"})
            self.assertEqual(code, 200, r)
            j = self.env.wait_job(r["job_id"])
        finally:
            del self.mock._revise
        self.assertEqual(j["state"], "done", j)
        code, d = self.env.get("/api/research/report?id=" + rep["id"])
        body = self.S._split_sections(d["report"]["markdown"])[1][1]["body"]
        self.assertEqual([int(x) for x in re.findall(r"項目(\d{3})", body)], list(range(1, 51)))
        self.assertNotIn("以降は省略", body)


class FullTextPapers(Base):
    """報告に近い条件: 論文 19 件の本文つき（部分要約 10 回 → 多段統合 → 見出しごと）で、メモが上限まで残る。
    どれも修正前は、見出しが途中で切れる（「以降は省略」）か、最終段が丸ごと書けなかった条件。"""

    def full(self, items: int, **kw) -> dict:
        self.mock.rich_notes = 6           # 部分要約・統合のメモが上限まで長い（実際の生成AIに近い）
        self.mock.long_items = items
        for k, v in kw.items():
            setattr(self.mock, k, v)
        self._n = getattr(self, "_n", 0) + 1
        rep = self.env.make_report(template="tech", ids=PAPERS, fulltext=True,
                                   question=f"水素還元製鉄の技術動向を整理する（{self.id().rsplit('.', 1)[-1]}-{self._n}）")
        self.assert_complete(rep)
        for s in self.sections(rep):       # どの見出しも、全項目が順番どおり・重なりなく書けている
            nums = [int(x) for x in re.findall(r"項目(\d{3})", s["body"])]
            self.assertEqual(nums, list(range(1, items + 1)), s["head"])
        self.assertGreaterEqual(rep["stats"]["fulltext"], 19)
        return rep

    def test_real_context_4096_error(self):
        st = self.full(25, n_ctx=4096)["stats"]                        # 修正前: 最終段が丸ごと失敗（抽出メモだけのレポート）
        self.assertEqual((st["ctx_setting"], st["ctx_server"]), (8192, 4096))   # 3/4 に縮め続けない（以前は 2304 まで縮んだ）
        self.assertLessEqual(self.mock.overflows, 6)

    def test_real_context_5000_long_sections(self):
        st = self.full(60, n_ctx=5000)["stats"]                        # 修正前: 5 見出しとも 39/60 項目で「以降は省略」
        self.assertEqual(st["ctx_server"], 5000)
        self.assertGreaterEqual(st["continued"], 5)

    def test_context_read_from_lmstudio_long_sections(self):
        st = self.full(60, n_ctx=4096, lmstudio_ctx=4096)["stats"]     # 修正前: 16〜18/60 項目で「以降は省略」
        self.assertEqual((st["ctx_server"], st["ctx_source"]), (4096, "LM Studio"))
        self.assertEqual(self.mock.overflows, 0)                       # 最初から合わせるので、1回も断られない

    def test_heavier_tokenizer_long_sections(self):
        st = self.full(60, n_ctx=8192, tok_ratio=1.5)["stats"]         # 修正前: 49〜50/60 項目で「以降は省略」
        self.assertGreater(st["tok_scale"], 1.45)
        self.assertEqual(self.mock.overflows, 0)

    def test_heavier_tokenizer_without_usage(self):
        st = self.full(25, n_ctx=8192, tok_ratio=1.5, usage=False)["stats"]   # エラーの文面（入力のトークン数）から倍率が分かる
        self.assertGreater(st["tok_scale"], 1.45)
        self.assertLessEqual(self.mock.overflows, 6)

    def test_long_thinking_in_final_stage(self):
        st = self.full(25, n_ctx=8192, think_tokens=100, think_final=4000)["stats"]   # 修正前: 最終段が丸ごと失敗
        self.assertEqual(st["sections_failed"], [])
        self.assertGreaterEqual(st["think_seen"], 4000)


class SmallerRealContext(Base):
    """接続先の実際の文脈長が、設定（8192）より小さい。"""

    def test_overflow_error_with_context_size(self):
        self.mock.n_ctx = 3000             # 超えたら 400（llama.cpp の形。文脈長が書いてある）
        self.mock.usage = False            # usage を返さない接続先（エラーの文面だけが手がかり）
        self.mock.long_items = 20
        rep = self.tech()
        self.assert_complete(rep)
        st = rep["stats"]
        self.assertEqual((st["ctx_setting"], st["ctx_server"]), (8192, 3000))
        self.assertTrue(st["ctx_adapted"])
        self.assertLessEqual(st["ctx_used"], 3000)
        self.assertGreaterEqual(self.mock.overflows, 1)                # 最初に1回は断られる（そこで文脈長が分かる）
        self.assertLessEqual(self.mock.overflows, 3)                   # 分かった後は、はみ出す依頼を送り続けない
        # 次のレポートは最初から 3000 で作る（もう断られない）
        self.mock.overflows = 0
        self.assert_complete(self.tech())
        self.assertEqual(self.mock.overflows, 0)

    def test_length_stop_without_usage(self):
        self.mock.n_ctx = 4096             # 入力は収まるが、出力が文脈長いっぱいで止まる。usage も文脈長の問い合わせも無い
        self.mock.usage = False
        self.mock.long_items = 20
        rep = self.tech()
        self.assert_complete(rep)
        st = rep["stats"]
        self.assertTrue(3700 <= st["ctx_server"] <= 4200, st["ctx_server"])   # 入力＋出力の見積もりから
        self.assertTrue(st["ctx_adapted"])
        # 部分要約は、長さ切れで止まったチャンクを分けてやり直すので、19 件すべての出典が抽出に入っている
        notes = " ".join(p for p in self.mock.log if "【部分メモ】" in p)
        self.assertTrue({int(n) for n in re.findall(r"\[(\d+)\]", notes)} >= set(range(1, 20)))

    def test_context_read_from_server(self):
        self.mock.n_ctx = 4096
        self.mock.lmstudio_ctx = 4096      # LM Studio: 読み込み中のモデルの文脈長を読める
        self.mock.long_items = 20
        rep = self.tech()
        self.assert_complete(rep)
        st = rep["stats"]
        self.assertEqual((st["ctx_setting"], st["ctx_server"], st["ctx_source"]), (8192, 4096, "LM Studio"))
        self.assertEqual(self.mock.overflows, 0)                       # 最初から合わせるので、1回も断られない
        self.assertLessEqual(self.mock.max_prompt_tokens, 4096 - 800)

    def test_context_learned_from_length_stop(self):
        self.mock.n_ctx = 4096
        self.mock.overflow = "truncate"    # はみ出しても断らず、出力が文脈長いっぱいで止まる（usage は返す）
        rep = self.tech()
        st = rep["stats"]
        self.assertEqual(st["ctx_server"], 4096)                       # 入力＋出力が 4096 で止まったことから分かる
        self.assert_complete(rep)
        self.assertLessEqual(self.mock.max_prompt_tokens, 8192)

    def test_settings_save_forgets_learned_context(self):
        self.mock.n_ctx = 4096
        self.mock.lmstudio_ctx = 4096
        self.tech()
        cfg = self.S.ai_config()
        self.assertEqual(self.S._eff_ctx(cfg)[1]["server"], 4096)
        code, d = self.env.get("/api/settings")
        code, r = self.env.post("/api/settings", {"provider": "local", "base_url": self.mock.base_url, "model": "mock-model",
                                                  "ctx_tokens": 8192, "timeout_s": 30})
        self.assertEqual(code, 200, r)
        self.assertEqual(self.S._eff_ctx(self.S.ai_config())[1]["server"], 0)   # 設定を保存したら測り直す


class HeavierTokenizer(Base):
    """実際のトークン数が、アプリの見積もりより多いモデル（1.4 倍）。"""

    def test_usage_calibration(self):
        self.mock.n_ctx = 8192
        self.mock.tok_ratio = 1.4
        self.mock.long_items = 20
        rep = self.tech()
        self.assert_complete(rep)
        st = rep["stats"]
        self.assertGreaterEqual(st["tok_scale"], 1.4)                  # usage から倍率が分かる
        self.assertLessEqual(st["ctx_used"], int(8192 / 1.4) + 1)
        self.assertLessEqual(self.mock.overflows, 1)
        self.assertLessEqual(self.mock.max_prompt_tokens, 8192)

    def test_server_without_stream_options(self):
        self.mock.reject_stream_options = True   # stream_options を知らない接続先: 外して送り直し、以後は付けない
        rep = self.tech()
        self.assert_complete(rep)
        self.assertIn(self.S._extras_key(self.S.ai_config()), self.S._USAGE_REJECTED)


class Units(Base):
    def test_learn_from_error_messages(self):
        S = self.S
        cfg = {"provider": "local", "base_url": "http://127.0.0.1:1/v1", "model": "m", "ctx_tokens": 8192}
        cases = [
            ('HTTP 400: {"error":{"type":"exceed_context_size_error","n_prompt_tokens":5210,"n_ctx":4096,"message":"the request exceeds the available context size (4096 tokens), try increasing it"}}', 4096),
            ("HTTP 400: Trying to keep the first 5210 tokens when context the overflows. However, the model is loaded with context length of only 4096 tokens, which is not enough.", 4096),
            ("HTTP 400: This model's maximum context length is 4096 tokens. However, you requested 5210 tokens", 4096),
            ("接続先のエラー: prompt is too long: 9000 tokens > context window", 6144),   # 数字が読めない: いまの 3/4
            ("HTTP 429: rate limit exceeded", 0),
            ("HTTP 500: internal error", 0),
            ("接続エラー: timed out", 0),
        ]
        for msg, want in cases:
            S._ctx_forget()
            self.assertEqual(S._ctx_learn_from_error(cfg, msg), 2 if want else 0, msg[:50])
            self.assertEqual(S._eff_ctx(cfg)[1]["server"], want, msg[:50])
        self.assertFalse(S._ctx_learn_from_error({**cfg, "provider": "openai"}, cases[0][0]))

    def test_repeated_overflow_error_does_not_keep_shrinking(self):
        """分かった後に同じ文脈長のエラーがまた来ても（分かる前に作った依頼が遅れて断られただけ）、3/4 に縮め続けない。"""
        S = self.S
        cfg = {"provider": "local", "base_url": "http://127.0.0.1:1/v1", "model": "m", "ctx_tokens": 8192}
        lm = "HTTP 400: the model is loaded with context length of only 4096 tokens, which is not enough."
        S._ctx_forget()
        self.assertEqual(S._ctx_learn_from_error(cfg, lm, 6000), 2)
        for _ in range(3):   # 見積もりでも 4096 を超えていた依頼: 文脈長のエラーだが、新しく分かることは無い
            self.assertEqual(S._ctx_learn_from_error(cfg, lm, 6000), 1)
        self.assertEqual(S._eff_ctx(cfg), (4096, {"setting": 8192, "server": 4096, "source": "接続先のエラー（文脈長の超過）",
                                                  "scale": 1.0, "raw": 4096}))
        # 見積もりでは収まるはずの入力（3200）が断られた: 実際のトークン数は 4096 より多い → 倍率を覚える
        self.assertEqual(S._ctx_learn_from_error(cfg, lm, 3200), 2)
        eff, info = S._eff_ctx(cfg)
        self.assertEqual(info["server"], 4096)
        self.assertAlmostEqual(info["scale"], 4096 / 3200 * 1.03, places=2)
        self.assertLess(eff, 3200)
        # llama.cpp: 入力のトークン数が書いてある → 見積もりと比べて倍率を覚える
        S._ctx_forget()
        ll = 'HTTP 400: {"error":{"type":"exceed_context_size_error","n_prompt_tokens":5200,"n_ctx":4096,"message":"the request exceeds the available context size (4096 tokens)"}}'
        self.assertEqual(S._ctx_learn_from_error(cfg, ll, 4000), 2)
        self.assertEqual(S._eff_ctx(cfg)[1]["server"], 4096)
        self.assertAlmostEqual(S._eff_ctx(cfg)[1]["scale"], 5200 / 4000 * 1.03, places=2)

    def test_learn_from_length_and_scale(self):
        S = self.S
        cfg = {"provider": "local", "base_url": "http://127.0.0.1:1/v1", "model": "m", "ctx_tokens": 8192}
        S._ctx_forget()
        # 出力の上限（切りのよい数）で止まっただけ → 文脈長とはみなさない
        self.assertFalse(S._ctx_learn_from_length(cfg, {"server_length": True, "prompt_toks": 1300, "completion_toks": 512}))
        # 入力＋出力が 4096 ちょうど → 文脈長
        self.assertTrue(S._ctx_learn_from_length(cfg, {"server_length": True, "prompt_toks": 3500, "completion_toks": 596}))
        self.assertEqual(S._eff_ctx(cfg)[0], 4096)
        self.assertFalse(S._ctx_learn_from_length(cfg, {"prompt_toks": 1000, "completion_toks": 1048}))   # 長さ切れではない
        # 実測が見積もりより多いときだけ倍率を上げる
        S._tok_observe(cfg, 2000, {"prompt_toks": 1500})
        self.assertEqual(S._eff_ctx(cfg)[1]["scale"], 1.0)
        S._tok_observe(cfg, 2000, {"prompt_toks": 2600})
        self.assertAlmostEqual(S._eff_ctx(cfg)[1]["scale"], 1.339, places=2)
        self.assertEqual(S._eff_ctx(cfg)[0], int(4096 / S._eff_ctx(cfg)[1]["scale"]))
        S._tok_observe(cfg, 100, {"prompt_toks": 900})   # 短い入力では学ばない
        self.assertAlmostEqual(S._eff_ctx(cfg)[1]["scale"], 1.339, places=2)
        self.assertEqual(S._budgets(cfg)["ctx"], S._eff_ctx(cfg)[0])
        S._ctx_forget(cfg)
        self.assertEqual(S._eff_ctx(cfg)[0], 8192)

    def test_continue_prompt_is_bounded(self):
        S = self.S
        written = "\n".join(f"- 項目{i:03d}: " + "説明" * 30 for i in range(1, 41))
        p = S._continue_prompt("元の指示", written)
        self.assertLess(len(p), 2600)                       # ここまでの本文を丸ごとは添えない
        self.assertIn("項目040", p.split("【ここまでに書いた本文の末尾】")[-1])
        self.assertIn("40 個", p)
        self.assertIn("（以上）", p)
        self.assertLess(len(S._continue_prompt("元の指示", written, 120, 0)), 400)


if __name__ == "__main__":
    unittest.main()

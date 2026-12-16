"""LLM の呼び出し（接続の種類ごとの形、受け付けない指定の外し方、Claude、資料を外へ出さない守り）。"""
from __future__ import annotations

import os
import unittest
from unittest import mock

from helpers import HAS_CLAUDE_SDK, claude, make_cfg, mock_llm, prof
from checkup import config, llm as L
from checkup.llm import LLM, LLMError, PolicyError

NEED_SDK = "anthropic（公式 SDK）が要ります"


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = mock_llm.start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        mock_llm.reset()
        L._quirks.clear()
        L._no_fallback.clear()
        self.cfg = make_cfg(self.port, alt=True)

    def last(self):
        return mock_llm.REQUESTS[-1]


class OpenAICompatible(Base):
    def test_request_shape(self):
        prof(self.cfg)["api_key"] = "sk-local"
        self.assertEqual(LLM(self.cfg).chat("hello", system="sys", temperature=0.3, sensitivity="public"), "OK")
        r = self.last()
        self.assertEqual((r["path"], r["model"], r["temperature"]), ("/v1/chat/completions", "mock", 0.3))
        self.assertEqual((r["body"]["max_tokens"], r["headers"]["authorization"]), (2048, "Bearer sk-local"))
        self.assertIn("sys", r["prompt"])

    def test_name_selects_the_connection(self):
        llm = LLM(self.cfg)
        llm.chat("a", sensitivity="public")
        llm.chat("b", name="alt", sensitivity="public")
        self.assertEqual([r["model"] for r in mock_llm.REQUESTS], ["mock", "alt-model"])
        self.assertEqual([x["model"] for x in llm.log], ["main", "alt"])
        self.assertEqual(LLM(self.cfg, "alt").label(), "alt")                    # main で渡した接続が主のモデル
        with self.assertRaises(LLMError):
            llm.chat("c", name="nothing", sensitivity="public")

    def test_azure_shape(self):
        prof(self.cfg).update(provider="azure", base_url=f"http://127.0.0.1:{self.port}", model="dep-1", api_key="az-key",
                              api_version="2024-10-21")
        self.assertEqual(LLM(self.cfg).chat("hello", sensitivity="public"), "OK")
        r = self.last()
        self.assertEqual(r["path"], "/openai/deployments/dep-1/chat/completions?api-version=2024-10-21")
        self.assertEqual(r["headers"]["api-key"], "az-key")
        self.assertNotIn("model", r["body"])
        self.assertNotIn("authorization", r["headers"])

    def test_unsupported_parameters_are_dropped_and_remembered(self):
        """新しい OpenAI のモデル: max_tokens → max_completion_tokens、温度は送らない。次の呼び出しからは最初から外す。"""
        mock_llm.STRICT_MODELS.add("mock")
        llm = LLM(self.cfg)
        self.assertEqual(llm.chat("hello", temperature=0.7, sensitivity="public"), "OK")
        self.assertEqual(len(mock_llm.REQUESTS), 3)                              # 400 → 400 → 通る
        self.assertEqual(self.last()["body"], {"stream": False, "max_completion_tokens": 2048, "model": "mock"})
        self.assertEqual(llm.calls, 1)
        llm.chat("again", temperature=0.7, sensitivity="public")
        self.assertEqual(len(mock_llm.REQUESTS), 4)
        llm.chat("other", name="alt", temperature=0.7, sensitivity="public")      # 別の接続には持ち越さない
        self.assertEqual(self.last()["body"]["temperature"], 0.7)

    def test_other_400_is_reported(self):
        prof(self.cfg)["base_url"] += "/nothing-here"
        with mock.patch.object(L.LLM, "_http", side_effect=LLMError("HTTP 400: bad thing", status=400)) as m:
            with self.assertRaises(LLMError):
                LLM(self.cfg).chat("x", sensitivity="public")
            self.assertEqual(m.call_count, 1)                                     # 理由が違えば送り直さない

    def test_internal_text_never_goes_to_a_cloud_connection(self):
        prof(self.cfg, "alt")["location"] = "cloud"
        llm = LLM(self.cfg)
        with self.assertRaises(PolicyError):
            llm.chat("社外秘の本文", name="alt", sensitivity="internal")
        self.assertEqual(mock_llm.REQUESTS, [])
        self.assertEqual(llm.chat("公開の本文", name="alt", sensitivity="public"), "OK")

    def test_test_button(self):
        prof(self.cfg, "alt")["enabled"] = False                                  # 「使う」を入れる前でも試せる
        self.assertEqual(L.test(self.cfg, "alt")["model"], "alt-model")
        self.assertFalse(L.test(self.cfg, "nothing")["ok"])
        prof(self.cfg)["base_url"] = "http://127.0.0.1:9/v1"
        prof(self.cfg)["timeout"] = 2
        with mock.patch("time.sleep"):
            self.assertIn("接続できません", L.test(self.cfg, "main")["error"])


@unittest.skipUnless(HAS_CLAUDE_SDK, NEED_SDK)
class Claude(Base):
    def setUp(self):
        super().setUp()
        self.p = claude(self.cfg, self.port)
        self.llm = LLM(self.cfg)

    def ask(self, text="hello", **kw):
        return self.llm.chat(text, name="claude", sensitivity="public", **kw)

    def test_request_shape(self):
        self.assertEqual(self.ask(system="sys", temperature=0.7), "OK")           # 思考のブロックは読み飛ばし、本文だけ返す
        r = self.last()
        self.assertEqual((r["path"], r["model"]), ("/v1/messages", "claude-opus-5-5"))
        self.assertIn("sk-ant-test", r["headers"].get("x-api-key", "") + r["headers"].get("authorization", ""))
        self.assertIsNone(r["temperature"])                                       # 温度は送らない
        self.assertNotIn("top_p", r["body"])
        self.assertEqual((r["body"]["max_tokens"], r["body"]["stream"]), (16000, True))
        self.assertNotIn("output_config", r["body"])
        self.assertNotIn("fallbacks", r["body"])                                  # URL を入れた接続（中継サーバー）には付けない
        self.assertIn("sys", r["prompt"])

    def test_effort_and_max_tokens(self):
        self.p.update(effort="low", max_tokens=32000)
        self.ask()
        self.assertEqual((self.last()["body"]["output_config"], self.last()["body"]["max_tokens"]), ({"effort": "low"}, 32000))

    def test_fallback_is_requested_on_the_first_party_api(self):
        self.p["base_url"] = ""                                                   # 接続先は SDK の既定（ここでは環境変数でモックへ）
        with mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{self.port}"}):
            self.assertEqual(self.ask(), "OK")
            r = self.last()
            self.assertEqual(r["body"]["fallbacks"], "default")
            self.assertIn("server-side-fallback-2026-07-01", r["headers"]["anthropic-beta"])
            self.p["model"] = "claude-haiku-5-5"                                  # 対象でないモデルには付けない
            self.ask()
            self.assertNotIn("fallbacks", self.last()["body"])

    def test_fallback_is_dropped_when_refused(self):
        self.p["base_url"] = ""
        mock_llm.CLAUDE_NO_FALLBACK[0] = True
        with mock.patch.dict(os.environ, {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{self.port}"}):
            self.assertEqual(self.ask(), "OK")
            self.assertEqual(["fallbacks" in r["body"] for r in mock_llm.REQUESTS], [True, False])
            self.ask()
            self.assertEqual(len(mock_llm.REQUESTS), 3)                           # 覚えていて、次からは付けない

    def test_refusal_and_cut_off_are_per_claim_failures(self):
        for stop, word in (("refusal", "断りました"), ("max_tokens", "途中で切れました")):
            mock_llm.CLAUDE_STOP[0] = stop
            with self.assertRaises(LLMError) as cm:
                self.ask()
            self.assertIn(word, str(cm.exception))
            self.assertTrue(cm.exception.skip)

    def test_missing_key(self):
        self.p["api_key"] = ""
        env = {k: v for k, v in os.environ.items() if not k.startswith("ANTHROPIC_")}
        with mock.patch.dict(os.environ, env, clear=True), self.assertRaises(LLMError) as cm:
            self.ask()
        self.assertIn("API キーがありません", str(cm.exception))
        self.assertEqual(mock_llm.REQUESTS, [])

    def test_unreachable(self):
        self.p.update(base_url="http://127.0.0.1:9", timeout=5)
        with self.assertRaises(LLMError) as cm:
            self.ask()
        self.assertIn("接続できません", str(cm.exception))

    def test_internal_text_never_goes_to_claude(self):
        with self.assertRaises(PolicyError):
            self.llm.chat("社外秘の本文", name="claude", sensitivity="internal")
        self.assertEqual(mock_llm.REQUESTS, [])
        self.assertEqual(config.plan(self.cfg, "internal")["skipped"], ["claude"])


class WithoutClaudeSdk(Base):
    def test_message_when_the_sdk_is_missing(self):
        claude(self.cfg, self.port)
        with mock.patch.dict("sys.modules", {"anthropic": None}), self.assertRaises(LLMError) as cm:
            LLM(self.cfg).chat("hello", name="claude", sensitivity="public")
        self.assertIn("pip install anthropic", str(cm.exception))
        self.assertTrue(config.ready(prof(self.cfg, "claude")))                   # 設定としては「使う」のまま


if __name__ == "__main__":
    unittest.main()

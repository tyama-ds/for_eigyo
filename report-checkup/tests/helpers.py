"""テストで共通に使う部品（モック LLM と代役の Web を立てて、設定をそこへ向ける）。"""
from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_web  # noqa: E402
import mock_llm  # noqa: E402
from checkup import config  # noqa: E402

# ブラウザ（Selenium）を実際に動かすテストは、REPORT_CHECKUP_TEST_BROWSER=1 のときだけ行う。
# ドライバーとブラウザの場所は REPORT_CHECKUP_TEST_DRIVER・REPORT_CHECKUP_TEST_BINARY（空なら Selenium が探す）。
BROWSER = bool(os.environ.get("REPORT_CHECKUP_TEST_BROWSER")) and importlib.util.find_spec("selenium") is not None
BROWSER_WHY = "REPORT_CHECKUP_TEST_BROWSER=1 と selenium・Chrome が要ります"


def make_cfg(llm_port: int = 0, web_port: int = 0, *, browser: bool = False, alt: bool = False) -> dict:
    cfg = config.clean({})
    if llm_port:
        cfg["llm"]["main"].update(base_url=f"http://127.0.0.1:{llm_port}/v1", model="mock", use_proxy=False)
        if alt:
            cfg["llm"]["alt"].update(base_url=f"http://127.0.0.1:{llm_port}/v1", model="alt-model", use_proxy=False)
    cfg["web"].update(use_proxy=False, delay=0.0, timeout=10)
    if web_port:
        cfg["web"].update(allow_private=True, engine_urls=fake_web.engine_urls(f"http://127.0.0.1:{web_port}"))
    cfg["web"]["browser"].update(enabled=browser, headless=True, kind="chrome", page_timeout=20,
                                 driver_path=os.environ.get("REPORT_CHECKUP_TEST_DRIVER", ""),
                                 binary_path=os.environ.get("REPORT_CHECKUP_TEST_BINARY", ""))
    return cfg


def site(web_port: int) -> str:
    """出典のページの置き場所（検索サイト = 127.0.0.1 と別のホスト名にする）。"""
    return f"http://localhost:{web_port}"


__all__ = ["BROWSER", "BROWSER_WHY", "ROOT", "fake_web", "make_cfg", "mock_llm", "site"]

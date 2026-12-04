"""リサーチツール操作（m365_edge.ResearcherSession）を、模擬 Copilot 画面 × 本物のブラウザで通す。

M365 Copilot も msedgedriver も不要。Playwright の Chromium を Selenium と同じ呼び方で操作する
（``pw_selenium.py``）。画面の中で動く JS（入力・リサーチツールの項目探し・入力欄の推定・回答の
読み取り）、iframe の中の入力欄、同じチャットでの章の続け方を、実際の DOM で確かめる。

    pytest -q tests_e2e/test_copilot_edge_mock.py

selenium / playwright / Chromium が無ければ skip する。
"""

from __future__ import annotations

import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

pytest.importorskip("selenium")
pytest.importorskip("playwright")

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))
sys.path.insert(0, str(_HERE))

from pw_selenium import PWDriver  # noqa: E402

from llmlab import m365_edge  # noqa: E402

MOCK = (_HERE / "copilot_researcher_mock.html").read_bytes()


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(MOCK)

    def log_message(self, *a):
        pass


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/chat/"
    httpd.shutdown()


@pytest.fixture(scope="module")
def browser():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f"Chromium を起動できない: {e}")
        yield b
        b.close()


@pytest.fixture
def make_session(server, browser, monkeypatch, tmp_path):
    drivers: list[PWDriver] = []

    def launch(path, log=print):
        d = PWDriver(browser)
        drivers.append(d)
        return d

    monkeypatch.setattr(m365_edge, "launch_edge", launch)
    monkeypatch.setattr(m365_edge, "has_pyperclip", lambda: False)   # 画面の文字から読む経路

    def make(query="", asked=None, **kw):
        logs: list[str] = []

        def ask_human(message):
            if asked is not None:
                asked.append(message)
            return True

        s = m365_edge.ResearcherSession(
            driver_path="dummy", chat_url=server + "?auth=2" + (("&" + query) if query else ""),
            ask_human=ask_human, log=logs.append, length_timeout_sec=3,
            debug_dir=tmp_path / "debug", **kw)
        s.first_editor_wait_sec = 5
        s.logs = logs
        return s

    yield make
    for d in drivers:
        try:
            d.quit()
        except Exception:  # noqa: BLE001
            pass


def _mock(s, expr):
    return s.driver.page.evaluate(f"() => window.mock.{expr}")


def test_selects_researcher_by_label_and_continues_in_same_chat(make_session):
    asked: list[str] = []
    s = make_session(asked=asked)
    first = s.research("第1章: 炭素繊維の市場規模\nを調べてください")
    second = s.research("第2章: 主要メーカーの動向")
    assert _mock(s, "agent") == "リサーチツール"          # 1 番目（アナリスト）ではない
    assert len(asked) == 1 and "自動で「リサーチツール」を押しました" in asked[0]
    assert "選択状態になっています" in asked[0]
    assert "（リサーチツール・長さ=長い）" in first and "第1章: 炭素繊維" in first
    assert "第2章: 主要メーカー" in second and second != first
    assert _mock(s, "sent") == ["第1章: 炭素繊維の市場規模\nを調べてください", "go ahead",
                                "第2章: 主要メーカーの動向", "go ahead"]
    assert s.read_via == "dom"
    s.close()


@pytest.mark.parametrize("later, sent_after", [
    ("direct", ["第2章"]),                 # すぐ調査を始める → go ahead は送らない
    ("clarify", ["第2章", "go ahead"]),     # 確認の質問だけ → go ahead で続行
])
def test_second_chapter_variants(make_session, later, sent_after):
    s = make_session(query=f"later={later}")
    s.research("第1章")
    text = s.research("第2章")
    assert "受け取った指示: 第2章" in text
    assert _mock(s, "sent")[2:] == sent_after
    s.close()


def test_editor_inside_iframe_with_changed_id(make_session):
    s = make_session(query="iframe=1&editor=other")
    text = s.research("日本語の指示（iframe の中の入力欄）")
    assert "受け取った指示: 日本語の指示（iframe の中の入力欄）" in text
    assert s.editor_where.startswith("iframe[0]") and "代わりの入力欄" in s.editor_where
    assert any("代わりに" in line for line in s.logs)
    s.close()


def test_manual_mode_does_not_click(make_session):
    def human(message):
        # 人がリサーチツールを選ぶ（画面のボタンを押す）
        s.driver.switch_to.default_content()
        s.driver.page.click("nav >> text=リサーチツール")
        return True

    s = make_session(agent_select="manual")
    s.ask_human = human
    s.research("第1章")
    assert _mock(s, "agent") == "リサーチツール"
    assert not any("を押します" in line for line in s.logs)   # 自動では押していない
    s.close()


def test_failure_saves_debug_record(make_session, tmp_path):
    s = make_session(agent_select="auto")
    s.open()
    s.driver.page.evaluate(
        "() => document.getElementById('m365-chat-editor-target-element').remove()")
    s.editor_timeout_sec = 0.5
    with pytest.raises(m365_edge.CopilotStepError) as e:
        s.research("第1章")
    assert e.value.step == "入力欄"
    folder = Path(e.value.debug_path)
    assert (folder / "screen.png").exists() and (folder / "log.txt").exists()
    assert "\"step\": \"入力欄\"" in (folder / "page.json").read_text(encoding="utf-8")
    s.close()


def test_diagnose_reports_each_step(server, browser, monkeypatch):
    monkeypatch.setattr(m365_edge, "launch_edge", lambda path, log=print: PWDriver(browser))
    monkeypatch.setattr(m365_edge, "has_pyperclip", lambda: False)
    result = m365_edge.diagnose("dummy", chat_url=server + "?auth=2", login_timeout_sec=10)
    names = [x["step"] for x in result["steps"]]
    assert names == ["Edge の起動", "チャット画面と入力欄", "送信と回答の読み取り",
                     "リサーチツールの項目", "リサーチツールの入力欄"]
    assert result["ok"], result["steps"]
    assert "OK（Copilot）" in result["steps"][2]["detail"]

"""m365_edge（リサーチツールの Edge 操作）とコネクタのテスト（ブラウザ不要）。

画面の中の動き（入力・項目探し・iframe・回答の読み取り）は tests_e2e/test_copilot_edge_mock.py が
本物のブラウザで確かめる。ここでは、ブラウザに触らない判断と、コネクタの失敗の伝え方を確かめる:
- 画面の状態の説明（サインイン画面・チャット画面ではない・入力欄が無い）
- Edge の起動: driver_path で失敗したら Selenium Manager で取り直す／版ずれの警告
- クリップボード: スレッドからは tkinter を呼ばない（固まるため）
- 原文の入口（office）で自動クリックが別のエージェントを開いても、人の確認で続行できる
- 人の「中止」は Cancelled、3 回探して入力欄が無ければ段階つきの失敗
- コネクタ: 失敗の段階と記録の保存先をエラー文に入れる／中止は Edge を閉じる
"""

from __future__ import annotations

import threading

import pytest

pytest.importorskip("selenium")

from selenium.common.exceptions import NoSuchElementException  # noqa: E402
from selenium.webdriver.common.keys import Keys  # noqa: E402

from llmlab import m365_edge as me  # noqa: E402
from llmlab import m365_user_script as us  # noqa: E402
from llmlab.m365copilot import SeleniumConnector  # noqa: E402

CHAT = "https://m365.cloud.microsoft/chat/"


# ---------------------------------------------------------------- ブラウザに触らない判断

def test_describe_page_sign_in():
    text = me.describe_page({"url": "https://login.microsoftonline.com/common/oauth2/x?user=a",
                             "title": "サインイン"}, ("m365.cloud.microsoft",))
    assert "サインイン画面" in text and "user=a" not in text   # ? 以降（アカウント名）は出さない


def test_describe_page_not_chat_and_missing_editor():
    other = me.describe_page({"url": "https://www.example.com/x", "title": "x"},
                             ("m365.cloud.microsoft",))
    assert "チャット画面ではありません" in other
    missing = me.describe_page({"url": CHAT, "title": "Copilot", "dialogs": ["ようこそ"],
                                "candidates": [{"tag": "div", "id": "new-editor",
                                                "role": "textbox"}]},
                               ("m365.cloud.microsoft",))
    assert "「ようこそ」" in missing and "div#new-editor[role=textbox]" in missing


def test_is_disconnect():
    assert me.is_disconnect("disconnected: not connected to DevTools")
    assert not me.is_disconnect("no such element")


def test_launch_falls_back_to_selenium_manager(monkeypatch, tmp_path):
    drv_file = tmp_path / "msedgedriver.exe"
    drv_file.write_text("x")
    calls = []

    class Drv:
        capabilities = {"browserVersion": "131.0.1",
                        "msedge": {"msedgedriverVersion": "129.0 (x)"}}

    def fake_edge(service=None, **kw):
        calls.append(service)
        if service is not None:
            raise RuntimeError("session not created: msedgedriver only supports version 129")
        return Drv()

    monkeypatch.setattr(me.webdriver, "Edge", fake_edge)
    logs: list[str] = []
    d = me.launch_edge(str(drv_file), logs.append)
    assert isinstance(d, Drv) and len(calls) == 2 and calls[1] is None
    assert any("Selenium Manager" in x for x in logs)
    assert any("大版が違います" in x for x in logs)


def test_launch_failure_explains_version(monkeypatch):
    def fail(service=None, **kw):
        raise RuntimeError("This version of Microsoft Edge WebDriver only supports version 129")

    monkeypatch.setattr(me.webdriver, "Edge", fail)
    with pytest.raises(me.CopilotStepError, match="版が違います"):
        me.launch_edge("C:/none.exe", lambda m: None)


def test_clipboard_read_never_uses_tkinter_from_thread(monkeypatch):
    import builtins

    real_import = builtins.__import__
    touched = []

    def guard(name, *a, **kw):
        if name == "pyperclip":
            raise ImportError
        if name == "tkinter":
            touched.append(threading.current_thread().name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", guard)
    out = []
    t = threading.Thread(target=lambda: out.append(me.clipboard_read()), name="worker")
    t.start()
    t.join(5)
    assert out == [""] and touched == []
    # 原文側の読み取りも同じ（JS の navigator.clipboard は使わない）
    t = threading.Thread(target=lambda: out.append(us._read_clipboard(None)), name="worker2")
    t.start()
    t.join(5)
    assert out[-1] == "" and touched == []


# ---------------------------------------------------------------- 偽の Edge（原文の入口）

class _El:
    def __init__(self, drv, kind, idx=0):
        self.drv, self.kind, self.idx = drv, kind, idx

    def click(self):
        self.drv.on_click(self)

    def send_keys(self, *keys):
        self.drv.on_keys(keys)

    def is_displayed(self):
        return True

    def is_enabled(self):
        return True


class _SwitchTo:
    def __init__(self, drv):
        self.drv = drv

    def window(self, handle):
        self.drv.current_window_handle = handle

    def default_content(self):
        pass

    def frame(self, el):
        pass


class FakeEdge:
    """原文の入口（office.com → メニュー → 絶対 XPath の入口）を模した偽 Edge。

    entrance_opens: 入口を押したときに開く画面 "researcher" / "other"（別エージェント）/ None
    """

    capabilities = {"browserVersion": "131.0", "msedge": {"msedgedriverVersion": "131.0"}}

    def __init__(self, entrance_opens="researcher"):
        self.entrance_opens = entrance_opens
        self.pages = {"w1": "blank"}
        self.current_window_handle = "w1"
        self.switch_to = _SwitchTo(self)
        self.editor_text = ""
        self.sent: list[str] = []
        self.length_buttons = 0
        self.responses: list[str] = []
        self.generating = 0
        self.quit_called = False

    @property
    def page(self):
        return self.pages[self.current_window_handle]

    @page.setter
    def page(self, value):
        self.pages[self.current_window_handle] = value

    @property
    def window_handles(self):
        return list(self.pages)

    @property
    def current_url(self):
        return "https://www.office.com/" if self.page in ("home", "home_menu") else CHAT

    def get(self, url):
        self.page = "home"

    def quit(self):
        self.quit_called = True

    def save_screenshot(self, path):
        return True

    def execute_script(self, script, *args):
        if "insertText" in script:
            self.editor_text += args[1]
            return True
        if "e.innerText||e.textContent" in script:
            return self.editor_text
        if script == me._READ_REPLY_JS:
            return self.responses[-1]
        if script == me._PAGE_FACTS_JS:
            return {"title": self.page, "candidates": [], "dialogs": [], "frames": 0}
        return None

    def find_element(self, by, value):
        found = self.find_elements(by, value)
        if not found:
            raise NoSuchElementException(value)
        return found[0]

    def find_elements(self, by, value):
        page = self.page
        if value == us.MENU_XPATH:
            return [_El(self, "menu")] if page == "home" else []
        if value == us.AGENT_ENTRANCE_XPATH:
            ok = page == "home_menu" and self.entrance_opens is not None
            return [_El(self, "entrance")] if ok else []
        if (by, value) == us.CLOSE_TAB_LOCATOR:
            return [_El(self, "close")] if page in ("researcher", "other") else []
        if value == us.EDITOR_ID:
            return [_El(self, "editor")] if page in ("researcher", "other") else []
        if (by, value) == us.LENGTH_LOCATOR:
            return [_El(self, "length", i) for i in range(self.length_buttons)]
        if (by, value) == us.COPY_BUTTON:
            return [_El(self, "copy", i) for i in range(len(self.responses))]
        if (by, value) == us.STOP_BUTTON:
            if self.generating > 0:
                self.generating -= 1
                if self.generating == 0:
                    self.responses.append(f"回答{len(self.responses) + 1}（{self.page}）")
                return [_El(self, "stop")]
            return []
        return []

    def on_click(self, el):
        if el.kind == "menu":
            self.page = "home_menu"
        elif el.kind == "entrance":
            self.page = self.entrance_opens

    def on_keys(self, keys):
        if keys == (Keys.CONTROL, "a") or keys == (Keys.BACKSPACE,):
            self.editor_text = ""
            return
        if Keys.ENTER not in keys:
            return
        text, self.editor_text = self.editor_text, ""
        self.sent.append(text)
        if text == "go ahead" or self.page != "researcher":
            self.generating = 3
        else:
            self.length_buttons += 1


@pytest.fixture
def fast(monkeypatch):
    real_sleep = me.time.sleep
    monkeypatch.setattr(me.time, "sleep", lambda s: real_sleep(min(s, 0.001)))
    monkeypatch.setattr(us.time, "sleep", lambda s: real_sleep(min(s, 0.001)))
    monkeypatch.setattr(me, "has_pyperclip", lambda: False)


def _session(drv, monkeypatch, tmp_path, *, agent_select="assist", human=None):
    monkeypatch.setattr(me, "launch_edge", lambda path, log=print: drv)
    asked: list[str] = []

    def ask_human(message):
        asked.append(message)
        return human(drv, len(asked)) if human else True

    s = me.ResearcherSession(driver_path="dummy", agent_select=agent_select, entry="office",
                             ask_human=ask_human, length_timeout_sec=0.3,
                             debug_dir=tmp_path / "dbg")
    s.editor_timeout_sec = 0.2
    return s, asked


def _fix_agent(drv, n):
    drv.page = "researcher"
    return True


def test_office_entry_recovers_wrong_agent_by_human(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens="other")
    s, asked = _session(drv, monkeypatch, tmp_path, human=_fix_agent)
    text = s.research("第1章のプロンプト")
    assert len(asked) == 1 and "原文の手順で入口を押しました" in asked[0]
    assert text == "回答1（researcher）"
    assert drv.sent == ["第1章のプロンプト", "go ahead"]


def test_auto_mode_fails_with_step(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens=None)
    s, asked = _session(drv, monkeypatch, tmp_path, agent_select="auto")
    with pytest.raises(me.CopilotStepError) as e:
        s.research("p")
    assert e.value.step == "リサーチツールの選択" and asked == []
    assert e.value.debug_path and (tmp_path / "dbg").exists()


def test_retries_three_times_then_fails(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens=None)
    s, asked = _session(drv, monkeypatch, tmp_path, human=lambda d, n: True)
    with pytest.raises(me.CopilotStepError, match="3 回確認しました"):
        s.research("p")
    assert len(asked) == 3
    assert "入力欄が見つかりませんでした" in asked[1]       # 2 回目以降は画面の状態つきで聞き直す


def test_abort_by_human_is_cancelled(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens="other")
    s, _ = _session(drv, monkeypatch, tmp_path, human=lambda d, n: False)
    with pytest.raises(me.Cancelled):
        s.research("p")


def test_switches_to_tab_opened_by_human(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens="other")

    def open_in_new_tab(d, n):
        d.pages["w1"] = "home"
        d.pages["w2"] = "researcher"
        return True

    s, _ = _session(drv, monkeypatch, tmp_path, human=open_in_new_tab)
    assert s.research("p") == "回答1（researcher）"
    assert drv.current_window_handle == "w2"


def test_cancel_during_wait(monkeypatch, tmp_path, fast):
    drv = FakeEdge(entrance_opens="researcher")
    s, _ = _session(drv, monkeypatch, tmp_path)
    flag = {"stop": False}
    s.should_cancel = lambda: flag["stop"]
    s.open()
    flag["stop"] = True
    with pytest.raises(me.Cancelled):
        s.research("p")


def test_close_quits_browser(monkeypatch, tmp_path, fast):
    drv = FakeEdge()
    s, _ = _session(drv, monkeypatch, tmp_path)
    s.research("p")
    s.close()
    assert drv.quit_called and s.driver is None


# ---------------------------------------------------------------- コネクタ

class _FakeSession:
    def __init__(self, exc=None, text="本文 https://example.com/a"):
        self.exc, self.text, self.closed = exc, text, False
        self.ask_human = self._log_fn = self.should_cancel = None

    def research(self, prompt):
        self.prompt = prompt
        if self.exc:
            raise self.exc
        return self.text

    def save_debug(self, step):
        return "/tmp/dbg/x"

    def close(self):
        self.closed = True


def _connector(monkeypatch, tmp_path, session):
    drv = tmp_path / "msedgedriver.exe"
    drv.write_text("x")
    c = SeleniumConnector({"driver_path": str(drv)})
    monkeypatch.setattr(c, "_make_session", lambda *a: session)
    return c


def test_connector_flattens_prompt_and_reuses_session(monkeypatch, tmp_path):
    sess = _FakeSession()
    c = _connector(monkeypatch, tmp_path, sess)
    r = c.research("1行目\n\n2行目")
    assert r.ok and sess.prompt == "1行目 2行目" and r.citations == ["https://example.com/a"]
    assert c._session is sess
    c.close()
    assert sess.closed


def test_connector_reports_step_and_debug_path(monkeypatch, tmp_path):
    sess = _FakeSession(exc=me.CopilotStepError("入力欄", "サインイン画面です", "/tmp/dbg/1"))
    c = _connector(monkeypatch, tmp_path, sess)
    r = c.research("p")
    assert not r.ok and "[入力欄]" in r.error and "/tmp/dbg/1" in r.error
    assert c._session is None and not sess.closed   # ブラウザは開いたまま・次の章は開き直す


def test_connector_unexpected_error_saves_record(monkeypatch, tmp_path):
    c = _connector(monkeypatch, tmp_path, _FakeSession(exc=ValueError("x")))
    r = c.research("p")
    assert "ValueError" in r.error and "/tmp/dbg/x" in r.error


def test_connector_cancel_closes_browser(monkeypatch, tmp_path):
    sess = _FakeSession(exc=me.Cancelled("中止されました"))
    c = _connector(monkeypatch, tmp_path, sess)
    r = c.research("p")
    assert not r.ok and r.error == "中止されました" and sess.closed


def test_connector_defaults_use_chat_entry():
    c = SeleniumConnector({"chat_url": ""})
    assert c._opt("entry") == "chat" and c._opt("chat_url").startswith("https://m365.cloud")

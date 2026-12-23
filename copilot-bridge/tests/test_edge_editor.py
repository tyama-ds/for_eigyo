"""Edge 担当の「入力欄を探す」「入力欄が無いときの知らせ」「会話の削除」を、ブラウザの代わりの部品で確かめる。

実機での様子: 「入力欄 #m365-chat-editor-target-element が見つかりません」とだけ出て原因が分からず、
中継ごと使えなくなった。ここでは、サインイン画面・画面の作りが変わった・別の画面のそれぞれで、何が起きて
何と知らせるかを確かめる。Selenium は入っていなくてよい（必要な名前だけを置き換える）。
"""

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import edge, pagecheck  # noqa: E402
from bridge.config import Config, LEGACY_DRIVER_PATH, load_config  # noqa: E402
from bridge.pool import BridgeError, ChatLost, Worker, WorkerPool, WorkerRestarted  # noqa: E402

CHAT = "https://m365.cloud.microsoft/chat/?auth=2"
HOME = "https://copilot.cloud.microsoft/home"
SIGN_IN = ("https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
           "?client_id=abc&login_hint=someone%40example.com")
EDITOR = Config().selectors["editor"]
TEXTBOX = "[role='textbox'][contenteditable='true']"


class Clock:
    """待ち時間を進めるだけの時計（テストを実時間で待たせない）。"""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.now += float(seconds)


class Element:
    def __init__(self, name="", displayed=True, enabled=True, children=None):
        self.name, self.displayed, self.enabled = name, displayed, enabled
        self.children = children or {}
        self.clicks = 0
        self.keys = []

    def is_displayed(self):
        return self.displayed

    def is_enabled(self):
        return self.enabled

    def click(self):
        self.clicks += 1

    def send_keys(self, *keys):
        self.keys.append(keys)

    def find_elements(self, by, selector):
        return list(self.children.get(selector, []))


class Driver:
    def __init__(self, url=CHAT, elements=None, facts=None, current_row=""):
        self.current_url = url
        self.elements = elements or {}
        self.facts = facts or {"title": "Microsoft 365 Copilot", "candidates": [], "dialogs": [], "frames": 0}
        self.current_row = current_row
        self.guess = None   # 「入力欄らしい要素」を探す処理の結果（画面の代わり）
        self.window_handles = ["only"]
        self.current_window_handle = "only"
        self.opened = []
        self.switch_to = types.SimpleNamespace(default_content=lambda: None, frame=lambda fr: None,
                                               window=lambda handle: None)
        self.after_get = {}
        self.quota = None

    def find_elements(self, by, selector):
        return list(self.elements.get(selector, []))

    def execute_script(self, script, *args):
        if script is edge.QUOTA_JS:
            return self.quota
        if script == "return window.location.href":
            return self.current_url
        if script is edge._PAGE_FACTS_JS:
            return self.facts
        if script is edge._IS_CURRENT_ROW_JS:
            return self.current_row
        if script is edge.FIND_EDITOR_JS:
            primary, learned, fallbacks, guess, allow = args
            candidates = [(primary, "configured"), (learned, "learned")]
            if allow:
                candidates.extend((s, "discovered") for s in fallbacks)
            for selector, source in candidates:
                if not selector:
                    continue
                try:
                    matches = [e for e in self.find_elements("css", selector) if e.is_displayed() and e.is_enabled()]
                except ValueError:
                    continue
                if len(matches) > 1:
                    return {"state": "ambiguous"}
                if matches:
                    return {"element": matches[0], "source": source, "selector": selector}
            if allow and guess and self.guess:
                ident = self.guess["id"]
                return dict(self.guess, source="discovered", learn=f'span[id="{ident}"]' if ident else "")
            return {"state": "missing"}
        if script is edge.CHECK_TARGET_JS:
            return {"url": self.current_url, "connected": True, "focused": True, "text": ""}
        return None

    def get(self, url):
        self.opened.append(url)
        self.current_url = self.after_get.get(url, url)


class Chain:
    """ActionChains の代わり。何もしないが、呼ばれた回数は数える。"""

    performed = 0

    def __init__(self, driver):
        pass

    def move_to_element(self, element):
        return self

    def pause(self, seconds):
        return self

    def send_keys(self, *keys):
        return self

    def perform(self):
        type(self).performed += 1


class EdgeCase(unittest.TestCase):
    def setUp(self):
        self.saved = {name: sys.modules.get(name) for name in (
            "selenium", "selenium.webdriver", "selenium.webdriver.common", "selenium.webdriver.common.by",
            "selenium.webdriver.common.keys", "selenium.webdriver.common.action_chains")}
        for name in self.saved:
            sys.modules[name] = types.ModuleType(name)
        sys.modules["selenium.webdriver.common.by"].By = types.SimpleNamespace(CSS_SELECTOR="css", XPATH="xpath")
        sys.modules["selenium.webdriver.common.keys"].Keys = types.SimpleNamespace(
            ENTER="<enter>", ESCAPE="<esc>", CONTROL="<ctrl>", BACKSPACE="<bs>", SHIFT="<shift>")
        sys.modules["selenium.webdriver.common.action_chains"].ActionChains = Chain
        Chain.performed = 0
        self.clock = Clock()
        self.real_time = edge.time
        edge.time = self.clock
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = Config(backend="edge", chat_url=CHAT, profile_dir=tmp.name)
        self.logs = []

    def tearDown(self):
        edge.time = self.real_time
        for name, module in self.saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module

    def worker(self, driver, **settings):
        for key, value in settings.items():
            setattr(self.cfg, key, value)
        w = edge.EdgeWorker(1, self.cfg)
        w.driver = driver
        w._log = self.logs.append
        return w


class EditorTests(EdgeCase):
    def test_lexical_paragraphs_preserve_whitespace_and_user_characters(self):
        expected = "見出し\n\nA  B\u200c\n末尾"
        self.assertTrue(edge._same_text(expected, expected.replace("\n", "\r\n"), paragraphs=True))
        for altered in (expected.replace("\n\n", "\n"), expected.replace("  ", " "),
                        expected.replace("\u200c", ""), expected + "\u200b\u200c", expected[:-1]):
            with self.subTest(altered=altered):
                self.assertFalse(edge._same_text(altered, expected, paragraphs=True))

    def test_security_check_while_generating_precedes_timeout(self):
        driver = Driver()
        w = self.worker(driver)

        def generating(role):
            self.assertEqual(role, "stop_button")
            driver.quota = {"state": "security_check_required"}
            return [Element("stop")]

        exceptions = types.SimpleNamespace(StaleElementReferenceException=RuntimeError)
        with patch.dict(sys.modules, {"selenium.common.exceptions": exceptions}), \
                patch.object(w, "_controls", side_effect=generating), \
                self.assertRaises(BridgeError) as caught:
            w._wait_done(0, 0, 0.25)
        self.assertEqual(caught.exception.code, "security_check_required")
        self.assertEqual(w.describe()["ui"]["editor"], "security_check_required")

    def test_security_check_at_startup_preserves_window_for_manual_check(self):
        driver = Driver(elements={EDITOR: [Element("editor")]})
        driver.quota = {"state": "security_check_required"}
        w = self.worker(driver)
        with patch.object(w, "start", side_effect=w.new_chat):
            self.assertEqual(WorkerPool([w]).start_all(), [])
        self.assertEqual(w.describe()["ui"]["editor"], "security_check_required")
        driver.quota = None
        w.new_chat()
        self.assertEqual(w.describe()["ui"]["editor"], "configured")
        self.assertEqual(w.describe()["error"], "")

    def delayed_limit(self, driver):
        start = self.clock.now
        original = driver.execute_script

        def delayed(script, *args):
            if script is edge.QUOTA_JS and self.clock.now - start >= 3.5:
                return {"state": "usage_limit", "retry": "午前9:00"}
            return original(script, *args)

        return patch.object(driver, "execute_script", side_effect=delayed)

    def test_early_ambiguity_does_not_hide_late_limit_or_allow_send(self):
        boxes = [Element("first"), Element("second")]
        driver = Driver(elements={EDITOR: boxes})
        w = self.worker(driver)
        with self.delayed_limit(driver):
            with self.assertRaises(BridgeError) as caught:
                w.new_chat()
            self.assertEqual(caught.exception.code, "usage_limit")
        with self.assertRaises(BridgeError) as caught:
            w.new_chat()
        self.assertEqual(caught.exception.code, "unsafe_editor")
        self.assertFalse(any(box.clicks or box.keys for box in boxes))

    def test_late_usage_notice_wins_over_an_initially_editable_composer(self):
        box = Element("ready")
        driver = Driver(elements={EDITOR: [box]})
        w = self.worker(driver)
        with self.delayed_limit(driver), self.assertRaises(BridgeError) as caught:
            w.new_chat()
        self.assertEqual(caught.exception.code, "usage_limit")
        self.assertEqual(w.describe()["ui"]["retry_at"], "午前9:00")
        self.assertEqual(box.clicks, 0)
        self.assertEqual(box.keys, [])

    def test_daily_limit_before_startup_and_recovery_without_restart(self):
        box = Element("editor", enabled=False)
        driver = Driver(elements={EDITOR: [box]})
        driver.quota = {"state": "usage_limit", "retry": "午前9:00"}
        w = self.worker(driver)
        w.error = "以前のサインインエラー"
        with patch.object(w, "start", side_effect=w.new_chat):
            self.assertEqual(WorkerPool([w]).start_all(), [])
        self.assertEqual(self.clock.now, 1000.0)
        status = w.describe()
        self.assertEqual(status["ui"]["editor"], "usage_limit")
        self.assertEqual(status["ui"]["retry_at"], "午前9:00")
        self.assertIn("午前9:00", status["error"])
        self.assertEqual(box.clicks, 0)
        self.assertEqual(box.keys, [])
        driver.quota = None
        box.enabled = True
        w.new_chat()
        status = w.describe()
        self.assertEqual(status["ui"]["editor"], "configured")
        self.assertNotIn("retry_at", status["ui"])
        self.assertEqual(status["error"], "")

    def test_quota_when_opening_previous_chat_must_not_fall_back_to_new_chat(self):
        driver = Driver()
        driver.quota = {"state": "usage_limit", "retry": ""}
        w = self.worker(driver)
        with self.assertRaises(BridgeError) as caught:
            w.open_chat("https://copilot.cloud.microsoft/chat/old")
        self.assertEqual(caught.exception.code, "usage_limit")
        self.assertNotIn("retry_at", w.describe()["ui"])
        self.assertEqual(len(driver.opened), 1)

    def test_legacy_url_redirects_to_home_and_finds_fallback(self):
        box = Element("home")
        driver = Driver(elements={TEXTBOX: [box]})
        driver.after_get[CHAT] = HOME
        w = self.worker(driver)
        w.new_chat()
        self.assertTrue(w._fallback_used)
        self.assertIs(w._find_editor_here(True), box)

    def test_sign_in_tab_with_return_url_is_not_the_chat(self):
        driver = Driver(url=SIGN_IN)
        tabs = {"start": SIGN_IN, "chat": HOME + "?private=1", "login": SIGN_IN + "&redirect_uri=" + CHAT}
        driver.window_handles = list(tabs)
        driver.current_window_handle = "start"

        def switch(handle):
            driver.current_window_handle = handle
            driver.current_url = tabs[handle]

        driver.switch_to.window = switch
        w = self.worker(driver)
        w._focus_chat_window()
        self.assertEqual(driver.current_window_handle, "chat")
        self.assertNotIn("private", str(self.logs))
        tabs["login"] = CHAT
        w._focus_chat_window()
        self.assertEqual(driver.current_window_handle, "chat")  # 今の会話を優先
        tabs["chat"] = tabs["login"] = "https://example.com/"
        switch("start")
        w._focus_chat_window()
        self.assertEqual(driver.current_window_handle, "start")

    def test_sso_opens_a_new_tab_while_an_older_conversation_is_already_open(self):
        driver = Driver(url=CHAT)
        driver.current_window_handle = "start"
        driver.window_handles = ["start", "old"]
        box = Element("new chat")
        tabs = {"start": CHAT, "old": "https://copilot.cloud.microsoft/chat/old", "new": HOME}

        def switch(handle):
            driver.current_window_handle = handle
            driver.current_url = tabs[handle]
            driver.elements = {EDITOR: [box]} if handle == "new" else {EDITOR: [Element("old")]}

        driver.switch_to.window = switch
        w = self.worker(driver)
        w._navigate_chat(CHAT)
        driver.window_handles.insert(1, "new")  # 認証の途中で別タブが増えた
        self.assertIs(w._editor(3), box)
        self.assertEqual(driver.current_window_handle, "new")

    def test_editor_selector_cannot_match_a_sign_in_form_or_external_frame(self):
        for url in (SIGN_IN, "https://example.com/?return_to=" + HOME):
            w = self.worker(Driver(url=url, elements={EDITOR: [Element("other")]}))
            with self.assertRaises(edge.EditorMissing):
                w._editor(6)
        driver = Driver(url=HOME, elements={"iframe": [Element("embedded")]})
        driver.switch_to.frame = lambda fr: driver.elements.update({EDITOR: [Element("foreign")]})
        driver.switch_to.default_content = lambda: driver.elements.pop(EDITOR, None)
        driver.execute_script = lambda script, *args: SIGN_IN if "location.href" in script else None
        with self.assertRaises(edge.EditorMissing):
            self.worker(driver)._editor(6)

    def test_the_configured_editor_is_used_at_once(self):
        box = Element("editor")
        w = self.worker(Driver(elements={EDITOR: [box], TEXTBOX: [Element("other")]}))
        self.assertIs(w._editor(30.0), box)
        self.assertEqual(w.editor_selector, EDITOR)
        self.assertEqual(self.logs, [])
        self.assertEqual(self.clock.now, 1000.0)   # 待っていない

    def test_a_changed_page_falls_back_to_another_textbox_and_says_so(self):
        box = Element("new editor")
        w = self.worker(Driver(elements={TEXTBOX: [box]}))
        self.assertIs(w._editor(30.0), box)
        self.assertGreaterEqual(self.clock.now - 1000.0, edge.FALLBACK_AFTER_SEC)   # すぐには代わりを使わない
        self.assertEqual(w.editor_selector, TEXTBOX)
        self.assertEqual(len(self.logs), 1)
        self.assertIn("selectors.editor", self.logs[0])
        self.assertIn(TEXTBOX, self.logs[0])
        # 2 回目は同じ知らせを繰り返さない。送信の直前の取り直しでも、同じ代わりの入力欄を使う
        w._editor(30.0)
        self.assertEqual(len(self.logs), 1)
        self.assertIs(w._find_editor_here(w._fallback_used), box)

    def test_the_configured_editor_wins_again_once_it_is_back(self):
        box, other = Element("editor"), Element("other")
        driver = Driver(elements={TEXTBOX: [other]})
        w = self.worker(driver)
        self.assertIs(w._editor(30.0), other)
        driver.elements[EDITOR] = [box]
        self.assertIs(w._editor(30.0), box)
        self.assertEqual(w.editor_selector, EDITOR)
        self.assertFalse(w._fallback_used)

    def test_no_fallback_outside_the_chat_page(self):
        """サインイン画面などにある入力欄を、Copilot の入力欄の代わりに使わない。"""
        w = self.worker(Driver(url=SIGN_IN, elements={TEXTBOX: [Element("account name")]},
                               facts={"title": "アカウントにサインイン", "candidates": [], "dialogs": [], "frames": 0}))
        with self.assertRaises(edge.EditorMissing) as caught:
            w._editor(30.0)
        text = str(caught.exception)
        self.assertIn("サインイン画面", text)
        self.assertIn("login.microsoftonline.com/common/oauth2/v2.0/authorize", text)
        self.assertIn("w1", text)
        self.assertNotIn("login_hint", text)       # ? 以降（アカウント名など）は出さない
        self.assertNotIn("example.com", text)

    def test_fallbacks_can_be_switched_off(self):
        w = self.worker(Driver(elements={TEXTBOX: [Element("new editor")]}, facts={
            "title": "Microsoft 365 Copilot", "frames": 0, "dialogs": [],
            "candidates": [{"tag": "div", "id": "new-chat-input", "role": "textbox", "label": "Copilot へのメッセージ"}]}),
            editor_fallbacks=[])
        with self.assertRaises(edge.EditorMissing) as caught:
            w._editor(30.0)
        text = str(caught.exception)
        self.assertIn(EDITOR, text)
        self.assertIn("div#new-chat-input[role=textbox]", text)   # 設定に書く手がかり
        self.assertIn("selectors.editor", text)
        self.assertIn("30 秒", text)

    def test_a_hidden_or_disabled_editor_does_not_count(self):
        w = self.worker(Driver(elements={EDITOR: [Element(displayed=False), Element(enabled=False)]},
                               facts={"title": "Microsoft 365 Copilot", "candidates": [], "frames": 2,
                                      "dialogs": ["利用できません"]}), editor_fallbacks=[])
        with self.assertRaises(edge.EditorMissing) as caught:
            w._editor(10.0)
        self.assertIn("入力できる要素が 1 つも見当たりません", str(caught.exception))
        self.assertIn("「利用できません」", str(caught.exception))

    def test_waiting_says_what_the_page_is(self):
        """起動時は、サインインを最大 5 分待つ。その間、何を待っているのかをコンソールに出す。"""
        w = self.worker(Driver(url=SIGN_IN))
        with self.assertRaises(edge.EditorMissing):
            w._editor(65.0)
        waits = [line for line in self.logs if "入力欄を待っています" in line]
        self.assertEqual(len(waits), 3)
        self.assertIn("サインイン画面", waits[0])

    def test_with_no_selector_matching_an_input_like_element_is_found(self):
        """セレクタがどれも合わなくても、画面の中から入力欄らしい要素を探して使う（部品の内側にあっても）。"""
        box = Element("composer inside a component")
        driver = Driver()
        driver.guess = {"element": box, "tag": "span", "id": "composer-1", "role": "textbox", "label": "メッセージを入力"}
        w = self.worker(driver)
        self.assertIs(w._editor(30.0), box)
        self.assertGreaterEqual(self.clock.now - 1000.0, edge.FALLBACK_AFTER_SEC)
        self.assertEqual(w.editor_selector, 'span[id="composer-1"]')
        self.assertEqual(len(self.logs), 1)
        self.assertIn("入力欄らしい要素 span#composer-1[role=textbox]（メッセージを入力）", self.logs[0])
        self.assertIn("selectors.editor", self.logs[0])
        self.assertIs(w._find_editor_here(w._fallback_used), box)   # 送信の直前の取り直しでも同じ要素

    def test_the_search_for_an_input_like_element_can_be_switched_off(self):
        driver = Driver()
        driver.guess = {"element": Element("composer"), "tag": "div", "id": "x", "role": "", "label": ""}
        w = self.worker(driver, editor_guess=False)
        with self.assertRaises(edge.EditorMissing):
            w._editor(20.0)

    def test_an_input_like_element_is_not_looked_for_on_a_sign_in_page(self):
        driver = Driver(url=SIGN_IN)
        driver.guess = {"element": Element("account name"), "tag": "div", "id": "i0116", "role": "textbox", "label": ""}
        w = self.worker(driver)
        with self.assertRaises(edge.EditorMissing) as caught:
            w._editor(20.0)
        self.assertEqual(caught.exception.kind, "sign_in_required")

    def test_a_hidden_guess_does_not_count(self):
        driver = Driver()
        driver.guess = {"element": Element("hidden", displayed=False), "tag": "div", "id": "", "role": "", "label": ""}
        w = self.worker(driver)
        with self.assertRaises(edge.EditorMissing):
            w._editor(20.0)

    def test_a_broken_fallback_selector_is_skipped(self):
        box = Element("area")
        driver = Driver(elements={"textarea": [box]})
        real = driver.find_elements

        def find(by, selector):
            if selector == "bad[[":
                raise ValueError("invalid selector")
            return real(by, selector)

        driver.find_elements = find
        w = self.worker(driver, editor_fallbacks=["bad[[", "textarea"])
        self.assertIs(w._editor(30.0), box)


class SendTests(EdgeCase):
    def prepared_worker(self, address=HOME):
        w = self.worker(Driver(url=address), chat_url=HOME)
        w._conversation_target = (address, "only")
        w._editor = Mock(return_value=Element())
        w._check_target = Mock(return_value=Mock())
        w._type = Mock(return_value="js")
        w._controls = Mock(return_value=[])
        w._wait_done = Mock()
        w._read_last_reply = Mock(return_value="new")
        w._restart = Mock()
        return w

    def test_startup_home_is_reused_only_on_first_assignment(self):
        driver = Driver(url=HOME, elements={EDITOR: [Element()]})
        w = self.worker(driver, chat_url=HOME)
        with patch.object(w, "_launch", return_value=driver), \
                patch.object(edge.controls, "discover", return_value=([], "missing", "")):
            w.start()
            w.new_chat()
            self.assertEqual(driver.opened, [HOME])
            w.new_chat()
            self.assertEqual(driver.opened, [HOME, HOME])

    def test_disconnect_before_dispatch_can_restart_once(self):
        w = self.prepared_worker()
        w._type.side_effect = RuntimeError("invalid session id")
        with self.assertRaises(WorkerRestarted):
            w.send("before")
        w._restart.assert_called_once()
        w._check_target.return_value.click.assert_not_called()

    def test_failed_dispatch_or_wait_never_requests_replay(self):
        for phase, failure in (("click", RuntimeError("invalid session id")),
                               ("wait", RuntimeError("disconnected")),
                               ("wait", edge.ModelStalled("timeout")),
                               ("wait", WorkerRestarted("lost"))):
            with self.subTest(phase=phase, failure=failure):
                w = self.prepared_worker()
                click = w._check_target.return_value.click
                (click if phase == "click" else w._wait_done).side_effect = failure
                with self.assertRaises(BridgeError) as caught:
                    w.send("once")
                self.assertEqual(caught.exception.code, "submission_uncertain")
                self.assertTrue(caught.exception.submitted)
                self.assertNotIsInstance(caught.exception, (WorkerRestarted, edge.ModelStalled))
                click.assert_called_once()
                w._restart.assert_not_called()
                w._read_last_reply.assert_not_called()

    def test_recover_reply_verifies_original_tab_url_question_and_one_new_answer(self):
        w = self.prepared_worker()
        w._wait_done.side_effect = BridgeError("確認中", code="security_check_required")
        with self.assertRaises(BridgeError) as caught:
            w.send("line 1\r\nline 2")
        self.assertTrue(caught.exception.submitted)
        self.assertEqual(caught.exception.code, "security_check_required")
        address = "https://copilot.cloud.microsoft/chat/conversation/one"
        w.driver.current_url = address
        w.driver.current_window_handle = "other"
        w.driver.window_handles = ["only", "other"]
        w.driver.switch_to.window = lambda handle: setattr(w.driver, "current_window_handle", handle)
        self.assertIsNone(w.recover_reply())  # 回答がまだない
        self.assertEqual(w.driver.current_window_handle, "only")
        answer = Mock()
        answer.get_attribute.return_value = "late"
        rows = [answer, answer]
        w._controls.side_effect = lambda role: rows if role == "response" else []
        question = "line 1\nline 2"
        w.driver.execute_script = lambda code, *args: question if code is edge._REPLY_QUESTION_JS else None
        self.assertIsNone(w.recover_reply())  # 2 件増えた
        rows.pop()
        question = "line 1 line 2"
        self.assertIsNone(w.recover_reply())  # 改行の欠落
        question = "line 1\nline 2"
        w.driver.current_url = address + "-other"
        self.assertIsNone(w.recover_reply())
        w.driver.current_url = address
        w.reply_diagnostics = {}
        answer.get_attribute.return_value = " late\r\n"
        self.assertEqual(w.recover_reply(), " late\r\n")
        self.assertEqual(w.reply_diagnostics["source"], "recovered_dom")
        self.assertEqual(w.reply_diagnostics["read"]["chars"], len(" late\r\n"))
        self.assertEqual(w.reply_diagnostics["read"], w.reply_diagnostics["dom"])
        self.assertIsNone(w.recover_reply())
        self.assertEqual((w.turns, w.chat_turns, w.chat_address()), (1, 1, address))
        self.assertEqual(w.driver.opened, [])
        w._type.assert_called_once()
        w._check_target.return_value.click.assert_called_once()
        w._restart.assert_not_called()

    def test_redirect_after_dispatch_protects_tab_until_explicit_release(self):
        w = self.prepared_worker()
        w.chat_turns = 1
        w.cfg.delete_chat_on_close = True
        w._wait_done.side_effect = lambda *args: setattr(w.driver, "current_url", SIGN_IN)
        with self.assertRaises(BridgeError) as caught:
            w.send("once")
        self.assertTrue(caught.exception.submitted)
        self.assertEqual(caught.exception.code, "submission_uncertain")
        self.assertIsNone(w.recover_reply())
        for attempt in (w.new_chat, lambda: w.open_chat(CHAT), lambda: w.send("again")):
            with self.assertRaises(BridgeError):
                attempt()
        self.assertFalse(w.delete_current_chat()[0])
        self.assertEqual(w.driver.opened, [])
        w._check_target.return_value.click.assert_called_once()
        w.discard_pending_reply()
        with patch.object(w, "delete_current_chat") as delete:
            w.new_chat()
            delete.assert_not_called()
        self.assertEqual(w.driver.opened, [HOME])
        self.assertIsNone(w.recover_reply())

    def test_recovery_rejects_unidentified_page_after_home(self):
        w = self.prepared_worker()
        w._wait_done.side_effect = RuntimeError("disconnected")
        with self.assertRaises(BridgeError):
            w.send("first")
        w.driver.current_url = "https://copilot.cloud.microsoft/chat/other"
        w._controls.reset_mock()
        self.assertIsNone(w.recover_reply())
        w._controls.assert_not_called()

    def test_only_first_transition_from_home_to_new_chat_is_allowed(self):
        first = "https://copilot.cloud.microsoft/chat/first"
        second = "https://copilot.cloud.microsoft/chat/second"
        w = self.prepared_worker()
        w._wait_done.side_effect = lambda *args: setattr(w.driver, "current_url", first)
        self.assertEqual(w.send("first"), "new")
        self.assertEqual(w.chat_address(), first)
        w._wait_done.side_effect = lambda *args: setattr(w.driver, "current_url", second)
        w._read_last_reply.reset_mock()
        with self.assertRaises(BridgeError) as caught:
            w.send("second")
        self.assertEqual(caught.exception.code, "submission_uncertain")
        self.assertEqual(w.chat_address(), first)
        w._restart.assert_not_called()
        w._read_last_reply.assert_not_called()

    def test_closed_other_tab_can_be_recovered_without_restart(self):
        class ClosedTabDriver(Driver):
            current = ""

            @property
            def current_window_handle(self):
                if not self.current:
                    raise RuntimeError("no such window")
                return self.current

            @current_window_handle.setter
            def current_window_handle(self, value):
                self.current = value

        w = self.prepared_worker()
        w.driver = ClosedTabDriver(url=HOME)
        w.driver.current_window_handle = ""
        w.driver.switch_to.window = lambda handle: setattr(w.driver, "current_window_handle", handle)
        self.assertEqual(w.send("original"), "new")
        self.assertEqual(w.driver.current_window_handle, "only")
        w._restart.assert_not_called()

    def test_closed_owner_tab_does_not_reassign_another_chat(self):
        w = self.prepared_worker()
        w.driver.current_window_handle = "other"
        w.driver.window_handles = ["other"]
        with self.assertRaises(BridgeError) as caught:
            w.send("unavailable")
        self.assertEqual(caught.exception.code, "unsafe_editor")
        w._type.assert_not_called()
        w._restart.assert_not_called()
        self.assertEqual(w.driver.opened, [])

    def test_redirect_while_reading_is_not_a_model_failure(self):
        w = self.worker(Driver(url=HOME))
        w.driver.execute_script = lambda code, *args: SIGN_IN
        with self.assertRaises(BridgeError) as caught:
            w._controls("stop_button")
        self.assertEqual(caught.exception.code, "sign_in_required")
        self.assertNotIsInstance(caught.exception, edge.ModelStalled)
        self.assertNotIn("login_hint", str(caught.exception))

    def test_startup_diagnostics_do_not_send_or_learn(self):
        box = Element("home")
        w = self.worker(Driver(elements={EDITOR: [box]}))

        def find(driver, role, configured, learned):
            if role == "model_button":
                return [Element()], "discovered", 'button[id="model"]'
            return [], "missing", ""

        with patch.object(edge.controls, "discover", side_effect=find):
            w.new_chat()
        ui = w.describe()["ui"]
        self.assertEqual(ui["editor"], "configured")
        self.assertEqual(ui["model_button"], "discovered")
        self.assertEqual([ui[k] for k in ("copy_button", "stop_button", "response")], ["pending"] * 3)
        self.assertEqual((box.clicks, box.keys), (0, []))
        self.assertFalse(w._cache.path.exists())
        self.assertNotIn('button[id="model"]', ui.values())

    def test_recheck_rejects_changed_page_focus_content_or_existing_draft(self):
        box = Element()
        driver = Driver(url=HOME, elements={EDITOR: [box]})
        w = self.worker(driver)
        script = driver.execute_script
        for url, handle, connected, focused, text, expected in (
                (SIGN_IN, "only", True, True, "", None),
                (HOME, "other", True, True, "", None),
                (HOME, "only", True, True, "private-draft", None),
                (HOME, "only", False, True, "test", "test"),
                (HOME, "only", True, False, "test", "test"),
                (HOME, "only", True, True, "違う本文", "test")):
            driver.current_url, driver.current_window_handle = url, handle
            state = {"url": url, "connected": connected, "focused": focused, "text": text}
            driver.execute_script = lambda code, *args: state if code == edge.CHECK_TARGET_JS else script(code, *args)
            with self.subTest(state=state, handle=handle), self.assertRaises(BridgeError) as caught:
                w._check_target(box, HOME, "only", expected)
            self.assertEqual(caught.exception.code, "unsafe_editor")
            self.assertNotIsInstance(caught.exception, WorkerRestarted)
            self.assertNotIn("private-draft", str(caught.exception))
        self.assertEqual(box.keys, [])

    def test_another_chat_in_the_same_tab_is_rejected_before_typing(self):
        box = Element()
        w = self.worker(Driver(url=HOME, elements={EDITOR: [box]}))
        w._conversation_target = ("https://copilot.cloud.microsoft/chat/original", "only")
        with self.assertRaises(BridgeError) as caught:
            w.send("別の会話には送らない")
        self.assertEqual(caught.exception.code, "unsafe_editor")
        self.assertEqual((box.clicks, box.keys), (0, []))

    def test_learning_requires_a_successful_fresh_reply(self):
        from unittest.mock import Mock

        for result in ("", "問題が発生しました", "正常な回答"):
            w = self.worker(Driver(url=HOME))
            w._check_target = Mock()
            w._type = Mock(return_value="js")
            w._wait_done = Mock()
            w._controls = Mock(return_value=[])
            w._read_last_reply = Mock(return_value=result)

            def locate(timeout):
                w._proposals["editor"] = (HOME, 'span[data-testid="new-composer"]')
                return Element()

            w._editor = locate
            if result == "正常な回答":
                self.assertEqual(w.send("check"), result)
                self.assertEqual(w._cache.get(HOME, "editor"), 'span[data-testid="new-composer"]')
            else:
                with self.assertRaises(BridgeError) as caught:
                    w.send("check")
                self.assertEqual(caught.exception.code, "submission_uncertain")
                self.assertNotIsInstance(caught.exception, edge.ModelStalled)
                self.assertFalse(w._cache.path.exists())

    def test_clipboard_clear_failure_never_returns_previous_clip(self):
        from unittest.mock import Mock, patch
        w = self.worker(Driver(url=CHAT), read_mode='clipboard')
        w._controls = Mock(return_value=[Mock()])
        with patch.object(edge, '_clipboard_read', return_value='unrelated'), \
                patch.object(edge, '_clipboard_write', return_value=False), \
                patch.object(w, '_read_last_reply_dom', return_value='new'):
            self.assertEqual(w._read_last_reply(0, 0), 'new')

    def test_previous_reply_is_not_a_new_answer(self):
        from unittest.mock import Mock
        for mode in ('dom', 'auto', 'clipboard'):
            for appended in (False, True):
                with self.subTest(mode=mode, appended=appended):
                    w = self.worker(Driver(url=CHAT), read_mode=mode)
                    w._focus_chat_window = Mock()
                    w._editor = w._find_editor_here = Mock()
                    w._type = Mock()
                    old, new = Mock(), Mock()
                    old.get_attribute.return_value = new.get_attribute.return_value = 'same'
                    rows = [old]
                    w._check_target = Mock()
                    w._controls = Mock(side_effect=lambda role: rows if role == "response" else [])
                    w._wait_done = Mock(side_effect=lambda *args: rows.append(new) if appended else None)
                    if appended:
                        self.assertEqual(w._send('next'), 'same')
                    else:
                        with self.assertRaises(BridgeError) as caught:
                            w._send('next')
                        self.assertEqual(caught.exception.code, "submission_uncertain")
                        self.assertNotIsInstance(caught.exception, edge.ModelStalled)

    def test_sending_without_an_editor_asks_for_a_fresh_chat(self):
        w = self.worker(Driver(url="https://m365.cloud.microsoft/chat/conversation/gone"), editor_fallbacks=[])
        with self.assertRaises(ChatLost) as caught:
            w.send("続き")
        self.assertIsInstance(caught.exception, WorkerRestarted)   # 中継は、会話を作り直して 1 回だけやり直す
        self.assertIn("入力欄がありませんでした", str(caught.exception))
        self.assertEqual(caught.exception.code, "editor_missing")
        self.assertIsNotNone(w.driver)                             # ブラウザは起動し直さない

    def test_a_new_chat_without_an_editor_reports_the_page(self):
        driver = Driver(url=CHAT)
        driver.after_get[CHAT] = SIGN_IN
        w = self.worker(driver)
        with self.assertRaises(BridgeError) as caught:
            w.new_chat()
        text = str(caught.exception)
        self.assertEqual(driver.opened, [CHAT])
        self.assertIn("w1: 入力欄が見つかりません", text)
        self.assertIn("サインイン画面", text)
        self.assertNotIn("login_hint", text)
        self.assertEqual(caught.exception.code, "sign_in_required")   # 呼び出し元には、この語で理由が伝わる

    def test_the_reason_word_tells_the_three_cases_apart(self):
        cases = [(SIGN_IN, "アカウントにサインイン", [], "sign_in_required"),
                 ("https://www.office.com/?auth=2", "ホーム", [], "not_chat_page"),
                 (CHAT, "Microsoft 365 Copilot", [{"tag": "div", "id": "x", "role": "textbox", "label": ""}],
                  "editor_missing"),
                 (CHAT, "Microsoft 365 Copilot", [], "editor_missing")]
        for url, title, candidates, expected in cases:
            driver = Driver(url=CHAT, facts={"title": title, "candidates": candidates, "dialogs": [], "frames": 0})
            driver.after_get[CHAT] = url
            w = self.worker(driver, editor_fallbacks=[])
            with self.assertRaises(BridgeError) as caught:
                w.new_chat()
            self.assertEqual(caught.exception.code, expected, url)


class DeleteTests(EdgeCase):
    def rows(self, **extra):
        menu, delete, confirm = Element("…"), Element("削除"), Element("削除する")
        row = Element("row", children={self.cfg.selectors["chat_menu_button"]: [menu]})
        elements = {self.cfg.selectors["chat_item"]: [row], self.cfg.selectors["delete_menu_item"]: [delete],
                    self.cfg.selectors["confirm_delete"]: [confirm]}
        elements.update(extra)
        return row, menu, delete, confirm, elements

    def test_the_row_of_the_open_chat_is_deleted(self):
        row, menu, delete, confirm, elements = self.rows()
        w = self.worker(Driver(url="https://m365.cloud.microsoft/chat/conversation/1", elements=elements,
                               current_row="marked"))
        w.chat_turns = 2
        self.assertEqual(w.delete_current_chat(), (True, ""))
        self.assertEqual((menu.clicks, delete.clicks, confirm.clicks), (1, 1, 1))
        self.assertEqual(w.chat_turns, 0)

    def test_a_row_that_is_not_the_open_chat_is_never_deleted(self):
        """会話一覧には、人が自分で使っている会話も並ぶ。選択中だと確かめられない行は消さない。"""
        row, menu, delete, confirm, elements = self.rows()
        w = self.worker(Driver(url="https://m365.cloud.microsoft/chat/conversation/1", elements=elements,
                               current_row=""))
        w.chat_turns = 2
        done, why = w.delete_current_chat()
        self.assertFalse(done)
        self.assertIn("確かめられない", why)
        self.assertEqual((row.clicks, menu.clicks, delete.clicks, confirm.clicks), (0, 0, 0, 0))
        self.assertEqual(Chain.performed, 0)   # 行にホバーもしていない
        self.assertEqual(w.chat_turns, 2)

    def test_among_several_rows_only_the_open_chat_is_used(self):
        row, menu, delete, confirm, elements = self.rows()
        other_menu = Element("…")
        other = Element("someone's own chat", children={self.cfg.selectors["chat_menu_button"]: [other_menu]})
        elements[self.cfg.selectors["chat_item"]] = [other, row]
        driver = Driver(url="https://m365.cloud.microsoft/chat/conversation/1", elements=elements)
        driver.execute_script = lambda script, *args: "marked" if args and args[0] is row else ""
        w = self.worker(driver)
        w.chat_turns = 1
        self.assertEqual(w.delete_current_chat(), (True, ""))
        self.assertEqual((other_menu.clicks, menu.clicks), (0, 1))

    def test_the_default_selector_no_longer_falls_back_to_the_first_row(self):
        self.assertNotIn(")[1]", Config().selectors["chat_item"])
        self.assertNotIn("チャット", Config().selectors["history_button"])

    def test_a_history_button_that_leaves_the_chat_stops_the_deletion(self):
        row, menu, delete, confirm, elements = self.rows()
        elements.pop(self.cfg.selectors["chat_item"])
        driver = Driver(url="https://m365.cloud.microsoft/chat/conversation/1", elements=elements, current_row="marked")
        button = Element("新しいチャット")
        button.click = lambda: setattr(driver, "current_url", CHAT)
        elements[self.cfg.selectors["history_button"]] = [button]
        w = self.worker(driver)
        w.chat_turns = 1
        done, why = w.delete_current_chat()
        self.assertFalse(done)
        self.assertIn("別の画面", why)
        self.assertEqual((menu.clicks, delete.clicks), (0, 0))

    def test_a_half_open_menu_is_closed(self):
        row, menu, delete, confirm, elements = self.rows()
        elements.pop(self.cfg.selectors["delete_menu_item"])
        w = self.worker(Driver(url="https://m365.cloud.microsoft/chat/conversation/1", elements=elements,
                               current_row="address"))
        w.chat_turns = 1
        done, why = w.delete_current_chat()
        self.assertFalse(done)
        self.assertIn("delete_menu_item", why)
        self.assertEqual(menu.clicks, 1)
        self.assertEqual(Chain.performed, 2)   # ホバー 1 回と、Esc で閉じる 1 回


class PageCheckTests(unittest.TestCase):
    def test_allowed_redirects_and_unrelated_urls(self):
        for url in (HOME, HOME + "?a=b", "https://copilot.cloud.microsoft/chat/123", CHAT):
            for config in (CHAT, HOME):
                self.assertTrue(pagecheck.on_chat_host(url, config), (url, config))
                self.assertEqual(pagecheck.kind(url=url, title="", chat_url=config), "editor_missing")
        for url in (SIGN_IN, "http://copilot.cloud.microsoft/home", "https://copilot.cloud.microsoft:444/home",
                    "https://copilot.cloud.microsoft.example.org/home", "https://copilot.cloud.microsoft@example.org/",
                    "https://m365.cloud.microsoft/apps", "https://example.org/?redirect=" + HOME, "https://[bad"):
            self.assertFalse(pagecheck.on_chat_host(url, CHAT), url)
        local = "http://localhost:8080/test"
        self.assertTrue(pagecheck.on_chat_host(local, local))
        self.assertFalse(pagecheck.on_chat_host(HOME, local))
        self.assertFalse(pagecheck.on_chat_host("http://localhost:8000/test", local))

    @patch.dict(os.environ, {}, clear=True)
    def test_old_example_migrates_without_changing_custom_settings_or_file(self):
        self.assertEqual(Config().chat_url, HOME)
        self.assertIn("aria-label*='Copilot'", EDITOR)
        self.assertIn("#m365-chat-editor-target-element", EDITOR)
        example = load_config(Path(__file__).resolve().parents[1] / "config.example.json")
        self.assertEqual((example.chat_url, example.selectors["editor"]), (HOME, EDITOR))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            old = json.dumps({"chat_url": CHAT, "driver_path": LEGACY_DRIVER_PATH,
                              "selectors": {"editor": "#m365-chat-editor-target-element", "response": ".custom"}})
            path.write_text(old, encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual((cfg.chat_url, cfg.selectors["editor"]), (HOME, EDITOR))
            self.assertEqual(cfg.selectors["response"], ".custom")
            self.assertEqual(cfg.driver_path, Config().driver_path)
            self.assertEqual(path.read_text(encoding="utf-8"), old)
            custom = "https://example.org/my/chat"
            path.write_text(json.dumps({"chat_url": custom, "selectors": {"editor": "#custom"},
                                        "driver_path": "custom.exe"}), encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual((cfg.chat_url, cfg.selectors["editor"], cfg.driver_path), (custom, "#custom", "custom.exe"))
            os.environ["COPILOT_BRIDGE_CHAT_URL"] = CHAT
            self.assertEqual(load_config(path).chat_url, CHAT)
            self.assertEqual(load_config(path, {"chat_url": HOME}).chat_url, HOME)

    def test_place_drops_the_query(self):
        self.assertEqual(pagecheck.place(SIGN_IN), "login.microsoftonline.com/common/oauth2/v2.0/authorize")
        self.assertEqual(pagecheck.place(CHAT), "m365.cloud.microsoft/chat/")
        self.assertEqual(pagecheck.place(""), "-")
        self.assertEqual(pagecheck.place("?"), "-")

    def test_sign_in_pages(self):
        self.assertTrue(pagecheck.is_sign_in(SIGN_IN))
        self.assertTrue(pagecheck.is_sign_in("https://sts.example.co.jp/adfs/ls/?wa=wsignin1.0"))
        self.assertTrue(pagecheck.is_sign_in("https://portal.example.com/start", "アカウントにサインイン"))
        self.assertFalse(pagecheck.is_sign_in(CHAT, "Microsoft 365 Copilot"))

    def test_another_page(self):
        text = pagecheck.describe(url="https://www.office.com/?auth=2", title="ホーム | Microsoft 365", chat_url=CHAT,
                                  selector=EDITOR, worker="w0")
        self.assertIn("Copilot のチャット画面ではありません", text)
        self.assertIn("chat_url", text)
        self.assertIn("www.office.com/", text)

    def test_a_chat_page_that_still_shows_an_editor_is_not_called_a_sign_in_page(self):
        text = pagecheck.describe(url=CHAT, title="サインイン - Copilot", chat_url=CHAT, selector=EDITOR,
                                  candidates=[{"tag": "textarea", "id": "", "role": "", "label": ""}])
        self.assertNotIn("サインイン画面です", text)
        self.assertIn("入力できそうな要素: textarea", text)


class StartTests(unittest.TestCase):
    def test_a_window_that_cannot_start_does_not_stop_the_others(self):
        class Good(Worker):
            started = False

            def start(self):
                self.started = True

        class Bad(Worker):
            def start(self):
                raise BridgeError("w1: 入力欄が見つかりません。いまの画面はサインイン画面です")

        cfg = Config(backend="fake")
        good, bad, last = Good(0, cfg), Bad(1, cfg), Good(2, cfg)
        failed = WorkerPool([good, bad, last]).start_all()
        self.assertTrue(good.started and last.started)
        self.assertEqual(len(failed), 1)
        self.assertIn("サインイン画面", failed[0])
        self.assertIn("サインイン画面", bad.describe()["error"])

    def test_a_window_that_cannot_be_added_falls_back_to_the_windows_there_are(self):
        class Good(Worker):
            pass

        made = []

        def factory(index):
            class Bad(Worker):
                closed = False

                def start(self):
                    raise BridgeError(f"{self.id}: Edge を起動できません", code="edge_start_failed")

                def close(self):
                    self.closed = True

            made.append(Bad(index, cfg))
            return made[-1]

        cfg = Config(backend="fake")
        pool = WorkerPool([Good(0, cfg)], factory=factory, max_workers=3)
        first = pool.acquire("s1", 5)
        pool.release(first)
        second = pool.acquire("s2", 5)          # 増やせないので、s1 が使っていないウインドウを取り上げる
        self.assertIs(second, first)
        self.assertFalse(second.resumed)
        self.assertEqual(len(pool.workers), 1)
        self.assertEqual(len(made), 1)
        self.assertTrue(made[0].closed)
        pool.release(second)
        pool.acquire("s3", 5)                   # しばらくは、増やすのを試さない
        self.assertEqual(len(made), 1)

    def test_a_missing_library_still_stops_the_start(self):
        class Broken(Worker):
            def start(self):
                raise ModuleNotFoundError("No module named 'selenium'")

        with self.assertRaises(ModuleNotFoundError):
            WorkerPool([Broken(0, Config(backend="fake"))]).start_all()


if __name__ == "__main__":
    unittest.main()

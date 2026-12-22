"""edge.py の画面操作を、模擬ページ（copilot_mock.html）× 実ブラウザで通す（Copilot 不要）。

既定は Edge（Windows の想定。msedgedriver は config と同じ driver_path）。
環境変数で Chrome/Chromium に切り替えられる:

  COPILOT_BRIDGE_TEST_BROWSER=chrome
  COPILOT_BRIDGE_TEST_BINARY=/path/to/chrome      （任意）
  COPILOT_BRIDGE_TEST_DRIVER=/path/to/chromedriver（任意。無ければ Selenium Manager）
  COPILOT_BRIDGE_TEST_HEADLESS=1                   （画面なし）

selenium が無い、またはドライバが起動できなければ skip する。CI では実行しない。
"""

import os
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge.config import Config  # noqa: E402
from bridge.edge import THROTTLE_FLAGS, EdgeWorker  # noqa: E402
from bridge.pool import BridgeError  # noqa: E402
from bridge.protocol import normalize_message, parse_reply, render_delta, render_opening  # noqa: E402
from bridge.selector_cache import SelectorCache  # noqa: E402

MOCK_URL = Path(__file__).with_name("copilot_mock.html").resolve().as_uri()
BROWSER = os.environ.get("COPILOT_BRIDGE_TEST_BROWSER", "edge").lower()
HEADLESS = os.environ.get("COPILOT_BRIDGE_TEST_HEADLESS", "") == "1"

LIMIT_BANNER = (
    '<section aria-label="1 日の上限に達しました"><h2>1 日の上限に達しました</h2>'
    '<p>今すぐ使用量を増やすか、午前9:00 にもう一度ご確認ください</p></section>'
)
LIMIT_TOOLTIP = (
    '<div role="tooltip" id="msa-metering-composer-tooltip_r_1h_">'
    '1 日のチャット制限に達しました。プランをアップグレードして、より多くの Copilot 機能と使用状況を取得します。</div>'
)


class MockWorker(EdgeWorker):
    """起動だけ差し替える（Chrome 指定時）。操作は EdgeWorker のまま。"""

    def start(self):
        if BROWSER != "chrome":
            return super().start()
        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        profile = self.cfg.resolved_profile_dir() / self.id
        profile.mkdir(parents=True, exist_ok=True)
        opts = Options()
        if os.environ.get("COPILOT_BRIDGE_TEST_BINARY"):
            opts.binary_location = os.environ["COPILOT_BRIDGE_TEST_BINARY"]
        opts.add_argument(f"--user-data-dir={profile}")
        if HEADLESS:
            opts.add_argument("--headless=new")
        for f in THROTTLE_FLAGS + ["--no-sandbox", "--no-proxy-server", "--disable-background-networking",
                                   "--disable-component-update", "--disable-dev-shm-usage"]:
            opts.add_argument(f)
        drv = os.environ.get("COPILOT_BRIDGE_TEST_DRIVER")
        service = Service(drv) if drv else None
        self.driver = webdriver.Chrome(service=service, options=opts)
        self.new_chat(timeout=self.cfg.login_timeout_sec)


def _cfg(tmp: Path) -> Config:
    return Config(backend="edge", chat_url=MOCK_URL, reply_timeout_sec=30, login_timeout_sec=30,
                  profile_dir=str(tmp / "profiles"), headless=HEADLESS, read_mode="dom" if HEADLESS else "clipboard",
                  driver_path=os.environ.get("COPILOT_BRIDGE_TEST_DRIVER") or Config().driver_path)


class EdgeMockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            import selenium  # noqa: F401
        except ImportError:
            raise unittest.SkipTest("selenium が無い")
        import tempfile

        cls.tmp = Path(tempfile.mkdtemp(prefix="copilot-bridge-mock-"))
        cls.cfg = _cfg(cls.tmp)
        cls.workers = []
        try:
            cls.workers = [MockWorker(i, cls.cfg) for i in range(3)]
            for w in cls.workers:
                w.start()
        except Exception as e:  # noqa: BLE001
            for w in cls.workers:
                w.close()
            raise unittest.SkipTest(f"ブラウザを起動できない: {type(e).__name__}: {e}")

    @classmethod
    def tearDownClass(cls):
        for w in getattr(cls, "workers", []):
            w.close()

    def test_long_prompt_tool_call_and_continuation(self):
        w = self.workers[0]
        w.new_chat()   # 他のテストの会話をリセット
        msgs = [normalize_message({"role": "system", "content": "sys"}),
                normalize_message({"role": "user", "content": "A" * 20000 + "\n行2\n行3 END"})]
        tools = [{"type": "function", "function": {"name": "read_file", "parameters": {
            "type": "object", "properties": {"path": {"type": "string"}}}}}]
        r1 = w.send(render_opening(msgs, tools))
        self.assertIn("head=あなたは", r1)   # 規則文の先頭
        self.assertIn("tail=戻されます。", r1)   # 2 万字を越えて末尾（念押し文）まで届いた
        _, calls = parse_reply(r1)
        self.assertEqual(calls[0]["function"]["name"], "read_file")
        r2 = w.send(render_delta([normalize_message(
            {"role": "tool", "name": "read_file", "content": "hello"})]))
        self.assertTrue(r2.startswith("turn=2"))  # 同じ会話の続き
        self.assertIn("完了しました", r2)

    def test_delete_current_chat(self):
        from selenium.webdriver.common.by import By

        w = self.workers[0]
        w.send("削除試験")
        ok, why = w.delete_current_chat()
        self.assertTrue(ok, why)
        self.assertEqual(w.driver.find_element(By.ID, "deleted").text, "1")
        self.assertEqual(w.chat_turns, 0)

    def test_dom_read_without_known_selector(self):
        """selectors.response が合っていなくても、コピーボタンの祖先から回答 1 件分の本文を読める。"""
        import copy

        cfg = copy.deepcopy(self.cfg)
        cfg.read_mode = "dom"
        cfg.selectors = dict(cfg.selectors, response="#no-such-element")
        w = MockWorker(3, cfg)
        w.start()
        try:
            w.send("1 回目")
            r2 = w.send("2 回目 " + "x" * 20)
            self.assertTrue(r2.startswith("turn=2"), r2)
            self.assertNotIn("turn=1", r2)       # 前の回答を含まない
            self.assertNotIn("いいね", r2)        # ボタンの文字を含まない
            self.assertNotIn("[user", r2)        # 自分の発言を含まない
        finally:
            w.close()

    def test_home_editor_without_legacy_id(self):
        """ホームの入力欄を、先にある一般のテキスト欄と取り違えずに送信できる。"""
        w = self.workers[0]
        w.new_chat()
        expected, other = w.driver.execute_script("""
            // 元の要素を親として残し、子から伝わる Enter を既存の送信処理で受け取る。
            const parent = document.getElementById('m365-chat-editor-target-element');
            parent.removeAttribute('id');
            parent.removeAttribute('contenteditable');
            parent.insertAdjacentHTML('beforebegin',
                '<div role="textbox" contenteditable="true" style="min-height:40px"></div>');
            parent.innerHTML = '<span role="textbox" contenteditable="true" aria-multiline="true" ' +
                'aria-label="Copilot にメッセージしてください" data-lexical-editor="true" ' +
                'style="display:block;min-height:40px"></span>';
            window.editor = parent.firstElementChild;
            return [window.editor, parent.previousElementSibling];
        """)
        self.assertEqual(w._editor(1.0), expected)  # 5 秒後の代替探索を待たない
        self.assertIn("head=入力欄テスト", w.send("入力欄テスト"))
        self.assertEqual(other.get_attribute("innerText"), "")

    def _mock_composer(self):
        """画面ごとに入力と Enter を記録する。モックの送信処理はそのまま残す。"""
        w = self.workers[0]
        w.new_chat()
        self.addCleanup(w.new_chat)
        self.addCleanup(w.discard_pending_reply)
        w.driver.execute_script("""
            window.inputs = 0;
            window.enters = 0;
            document.addEventListener('input', () => ++window.inputs, true);
            document.addEventListener('keydown', e => {
                if (e.key === 'Enter') ++window.enters;
            }, true);
            editor.removeAttribute('id');
            editor.style.minHeight = '48px';
            editor.setAttribute('role', 'textbox');
            editor.setAttribute('aria-multiline', 'true');
            editor.setAttribute('aria-label', 'Copilot にメッセージしてください');
        """)
        return w

    def _lexical_composer(self):
        w = self._mock_composer()
        w.driver.execute_script(r"""
            editor.setAttribute('data-lexical-editor', 'true');
            editor.addEventListener('paste', e => {
                e.preventDefault();
                window.pasted = e.clipboardData.getData('text/plain');
                editor.replaceChildren();
                for (const line of window.pasted.split('\n')) {
                    const p = document.createElement('p');
                    if (line) p.textContent = line;
                    else p.append(document.createElement('br'));
                    editor.append(p);
                }
                const marker = document.createElement('span');
                marker.setAttribute('data-lexical-text', 'true');
                marker.setAttribute('aria-hidden', 'true');
                marker.textContent = '\u200b\u200c';
                editor.lastChild.append(marker);
                if (window.mutate) window.mutate(marker);
            });
        """)
        return w

    def test_lexical_multiline_and_hidden_end_marker(self):
        w = self._lexical_composer()
        text = "見出し\n\nA  B\u200c\n37 × 19"
        self.assertIn("turn=1", w.send(text))
        self.assertEqual(w.driver.execute_script("return [window.pasted, window.enters]"), [text, 1])

    def test_lexical_uses_own_send_button_once(self):
        w = self._lexical_composer()
        w.driver.execute_script("""
            const group = document.createElement('div');
            group.setAttribute('data-chat-input-pill', '');
            editor.before(group);
            group.append(editor);
            const btn = document.createElement('button');
            btn.setAttribute('aria-label', '送信');
            group.append(btn);
            window.clicks = 0;
            btn.onclick = () => {
                ++window.clicks;
                editor.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));
            };
            const unrelated = btn.cloneNode(true);
            unrelated.onclick = () => {window.clicks = 100;};
            group.after(unrelated);
        """)
        self.assertIn("turn=1", w.send("改行\n本文"))
        self.assertEqual(w.driver.execute_script("return [window.clicks, turn]"), [1, 1])

    def test_lexical_ambiguous_send_buttons_do_not_fall_back_to_enter(self):
        w = self._lexical_composer()
        w.driver.execute_script("""
            const group = document.createElement('div');
            group.setAttribute('data-chat-input-pill', '');
            editor.before(group);
            group.append(editor);
            window.clicks = 0;
            for (let i=0; i<2; ++i) {
                const btn = document.createElement('button');
                btn.setAttribute('aria-label', '送信');
                btn.onclick = () => ++window.clicks;
                group.append(btn);
            }
        """)
        with self.assertRaises(BridgeError) as caught:
            w.send("上書き\nしない")
        self.assertEqual(caught.exception.code, "unsafe_editor")
        self.assertEqual(w.driver.execute_script("return [window.clicks, window.enters, turn]"), [0, 0, 0])

    def test_lexical_ignores_send_button_in_adjacent_panel(self):
        w = self._lexical_composer()
        w.driver.execute_script("""
            const row = document.createElement('div');
            editor.before(row);
            row.innerHTML = '<aside><button aria-label="送信">送信</button></aside>';
            row.prepend(editor);
            window.clicks = 0;
            row.querySelector('button').onclick = () => ++window.clicks;
        """)
        self.assertIn("turn=1", w.send("改行\n本文"))
        self.assertEqual(w.driver.execute_script("return [window.clicks, window.enters, turn]"), [0, 1, 1])

    def test_lexical_changed_input_is_never_submitted(self):
        w = self._lexical_composer()
        for change in ("editor.children[1].remove()", "editor.firstChild.textContent = '別の本文'",
                       "marker.removeAttribute('aria-hidden')", "marker.after('追記')"):
            with self.subTest(change=change):
                w.driver.execute_script("editor.replaceChildren(); window.mutate = marker => { " + change + " };")
                with self.assertRaises(BridgeError) as caught:
                    w.send("見出し\n\n本文")
                self.assertEqual(caught.exception.code, "unsafe_editor")
                self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [0, 0])

    def _assert_unsafe(self, w, *, typed=False):
        with self.assertRaises(BridgeError) as caught:
            w.send("送信禁止")
        self.assertEqual(caught.exception.code, "unsafe_editor")
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [0, 0])
        if not typed:
            self.assertEqual(w.driver.execute_script("""
                return [window.inputs, ...Array.from(document.querySelectorAll('[contenteditable=true]'),
                                                    e => e.textContent)];
            """), [0, "", ""])

    def test_editor_rejects_two_copilot_composers(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.after(editor.cloneNode(true));
        """)
        self._assert_unsafe(w)

    def test_editor_rejects_search_and_dialog_only(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            const dialog = document.createElement('div');
            dialog.setAttribute('role', 'dialog');
            dialog.appendChild(editor.cloneNode(true));
            editor.after(dialog);
            editor.setAttribute('aria-label', '検索');
            const search = document.createElement('div');
            search.setAttribute('role', 'search');
            editor.before(search);
            search.appendChild(editor);
        """)
        self._assert_unsafe(w)

    def test_editor_rejects_ambiguous_labels_and_cached_feedback_field(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.setAttribute('aria-label', 'フィードバックメッセージ');
            editor.dataset.testid = 'feedback-composer';
            editor.insertAdjacentHTML('afterend', '<input type="text" aria-label="質問のタイトル">' +
                '<div contenteditable="true" style="height:40px" aria-label="質問"></div>');
        """)
        self.assertTrue(w._cache.remember(MOCK_URL, {"editor": 'div[data-testid="feedback-composer"]'}))
        self._assert_unsafe(w)

    def test_existing_draft_is_not_overwritten(self):
        w = self._mock_composer()
        w.driver.execute_script("editor.textContent = '書きかけの文章'")
        self._assert_unsafe(w, typed=True)
        self.assertEqual(w.driver.execute_script("return [window.inputs,editor.innerText]"), [0, "書きかけの文章"])

    def _assert_usage_limit(self, w, *, enters=0):
        with self.assertRaises(BridgeError) as caught:
            w.send("上限の動作確認")
        self.assertEqual(caught.exception.code, "usage_limit")
        self.assertEqual(w.describe()["ui"]["editor"], "usage_limit")
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [enters, 0])
        return str(caught.exception)

    def test_usage_limit_before_typing(self):
        """入力欄がまだ有効でも、利用上限が出ていれば下書きを作らない。"""
        w = self._mock_composer()
        w.driver.execute_script("editor.insertAdjacentHTML('beforebegin', arguments[0])", LIMIT_BANNER)
        self.assertIn("9:00", self._assert_usage_limit(w))
        self.assertEqual(w.driver.execute_script("return [window.inputs, editor.textContent]"), [0, ""])

    def test_usage_limit_with_disabled_editor(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.setAttribute('aria-disabled', 'true');
            editor.insertAdjacentHTML('afterend', arguments[0]);
        """, LIMIT_TOOLTIP)
        self._assert_usage_limit(w)
        self.assertEqual(w.driver.execute_script("return [window.inputs, editor.textContent]"), [0, ""])

    def test_usage_limit_between_typing_and_enter(self):
        """入力後に欄が無効化された実機のケースを再現する。"""
        w = self._mock_composer()
        w.driver.execute_script("""
            const tooltip = arguments[0];
            editor.addEventListener('input', () => {
                editor.setAttribute('aria-disabled', 'true');
                editor.insertAdjacentHTML('afterend', tooltip);
            }, {once: true});
        """, LIMIT_TOOLTIP)
        self._assert_usage_limit(w)
        self.assertGreater(w.driver.execute_script("return window.inputs"), 0)

    def test_usage_limit_after_enter(self):
        """送信後、回答の代わりに表示された上限を検出し、再送しない。"""
        w = self._mock_composer()
        w.driver.execute_script("""
            const banner = arguments[0];
            editor.addEventListener('keydown', e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopImmediatePropagation();
                editor.insertAdjacentHTML('beforebegin', banner);
            }, true);
        """, LIMIT_BANNER)
        self._assert_usage_limit(w, enters=1)

    def test_usage_limit_words_in_conversation_do_not_block(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            document.getElementById('log').innerHTML =
                '<div class="assistant-message"><div data-testid="chat-message-content">' +
                arguments[0] + '</div></div>';
        """, LIMIT_BANNER)
        self.assertIn("turn=1", w.send("「1 日のチャット制限に達しました」という表示について教えてください"))
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [1, 1])

    def test_shadow_editor_with_nearby_send_button(self):
        w = self._mock_composer()
        expected = w.driver.execute_script("""
            editor.remove();
            const box = document.createElement('div');
            document.body.appendChild(box);
            const root = box.attachShadow({mode: 'open'});
            root.innerHTML = '<form><textarea></textarea><button aria-label="メッセージを送信">↗</button></form>';
            return root.querySelector('textarea');
        """)
        self.assertEqual(w._scan_editors(True), expected)
        self.assertEqual(w.describe()["ui"]["editor"], "discovered")

    def test_editor_replaced_before_enter(self):
        """同じ属性と本文の別要素に差し替わっても、そこに Enter を送らない。"""
        w = self._mock_composer()
        original_type = w._type

        def replace_after_typing(element, text):
            mode = original_type(element, text)
            w.driver.execute_script("""
                const replacement = arguments[0].cloneNode(true);
                arguments[0].replaceWith(replacement);
                window.replacedText = replacement.innerText;
            """, element)
            return mode

        with patch.object(w, "_type", side_effect=replace_after_typing):
            self._assert_unsafe(w, typed=True)
        self.assertEqual(w.driver.execute_script("return window.replacedText"), "送信禁止")

    def test_ui_discovers_changed_composer_and_buttons(self):
        w = self._mock_composer()
        # 共用の模擬画面は旧停止ボタンの id が同じ。初回検出を他のテストの記録と分離する。
        path = self.tmp / "changed-ui.json"
        self.addCleanup(setattr, w, "_cache", w._cache)
        w._cache = SelectorCache(path)
        self.assertFalse(path.exists())
        w.driver.execute_script("""
            editor.setAttribute('aria-label', 'メッセージを入力');
            editor.dataset.testid = 'new-composer';
            const stop = document.getElementById('stop');
            stop.setAttribute('aria-label', '生成を停止');
            stop.dataset.testid = 'new-stop-generation';
            // 元のモックが回答を追加した直後にコピーの属性だけを変更する。
            const log = document.getElementById('log');
            new MutationObserver(() => {
                for (const button of log.querySelectorAll('button[aria-label="応答のコピー"]')) {
                    button.setAttribute('aria-label', '回答をコピー');
                    button.dataset.testid = 'new-copy-response';
                }
            }).observe(log, {childList: true});
        """)
        self.assertIn("head=変更後の送信", w.send("変更後の送信"))
        self.assertEqual(w.describe()["ui"]["editor"], "discovered")
        self.assertEqual(w.describe()["ui"]["copy_button"], "discovered")
        self.assertEqual(w.describe()["ui"]["stop_button"], "discovered")
        self.assertEqual(w._cache.get(MOCK_URL, "stop_button"), 'button[data-testid="new-stop-generation"]')
        self.assertEqual(w._cache.get(MOCK_URL, "copy_button"), 'button[data-testid="new-copy-response"]')
        self.assertEqual(w.driver.execute_script("""
            return [window.enters, turn, document.querySelectorAll(
                'button[data-testid="new-copy-response"][aria-label="回答をコピー"]').length];
        """), [1, 1, 1])
        # 同じ画面を新しい担当が開いたときもファイルから再利用する。
        fresh = EdgeWorker(0, w.cfg)
        fresh.driver = w.driver
        fresh._cache = SelectorCache(path)
        self.assertIsNotNone(fresh._editor(1.0))
        self.assertEqual(fresh.describe()["ui"]["editor"], "learned")
        self.assertEqual(len(fresh._controls("copy_button")), 1)
        self.assertEqual(fresh.describe()["ui"]["copy_button"], "learned")
        w.driver.execute_script("document.getElementById('stop').style.display='inline-block'")
        self.assertEqual(len(fresh._controls("stop_button")), 1)
        self.assertEqual(fresh.describe()["ui"]["stop_button"], "learned")

    def test_response_without_buttons_needs_a_completion_signal(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.addEventListener('keydown', e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopImmediatePropagation();
                const answer = document.createElement('div');
                answer.dataset.testid = 'assistant-response-content';
                answer.textContent = '途中';
                document.getElementById('log').appendChild(answer);
                setTimeout(() => {answer.textContent = '完了'; answer.dataset.status = 'complete';}, 2500);
            }, true);
        """)
        self.assertEqual(w.send("動作確認"), "完了")
        self.assertEqual(w.describe()["ui"]["response"], "discovered")

    def test_select_model(self):
        from selenium.webdriver.common.by import By

        w = self.workers[0]
        w.new_chat(model="Claude Opus")
        self.assertEqual(w.driver.find_element(By.ID, "model").text, "Claude Opus")
        self.assertEqual(w.current_model, "Claude Opus")
        self.assertEqual(w.current_model_label(), "Claude Opus")   # aria-label から今のモデルを読める
        ok, _ = w.select_model("Sonnet5")                           # Sonnet5.5 ではなく完全一致の Sonnet5
        self.assertTrue(ok)
        self.assertEqual(w.driver.find_element(By.ID, "model").text, "Sonnet5")
        ok, _ = w.select_model("Sonnet5")                           # すでに選択済みなら何もしない
        self.assertTrue(ok)
        ok, why = w.select_model("No Such Model")
        self.assertFalse(ok)

    def _other_chat_tab(self):
        """同じ URL の別タブに、誤って送受信してはいけない下書きと既存回答を用意する。"""
        w = self.workers[0]
        w.new_chat()
        d = w.driver
        original = d.current_window_handle
        d.switch_to.new_window("tab")
        other = d.current_window_handle

        def restore():
            try:
                if other in d.window_handles:
                    d.switch_to.window(other)
                    d.close()
            finally:
                d.switch_to.window(original)

        self.addCleanup(restore)
        d.get(MOCK_URL)
        d.execute_script("""
            editor.textContent = '別タブの下書き';
            document.getElementById('log').innerHTML =
                '<div class="assistant-message"><div data-testid="chat-message-content">別タブの回答</div></div>';
        """)
        return w, original, other

    def _assert_pinned_reply(self, w, original, other, reply):
        d = w.driver
        self.assertEqual(d.current_window_handle, original)
        self.assertIn("head=元のタブ宛", reply)
        self.assertNotIn("別タブの回答", reply)
        self.assertEqual(d.execute_script("return [turn,document.querySelectorAll('.user').length]"), [1, 1])
        d.switch_to.window(other)
        self.assertEqual(d.execute_script("return [turn,editor.textContent]"), [0, "別タブの下書き"])

    def test_pinned_tab_before_send(self):
        w, original, other = self._other_chat_tab()
        self._assert_pinned_reply(w, original, other, w.send("元のタブ宛"))

    def test_pinned_tab_after_typing(self):
        w, original, other = self._other_chat_tab()
        w.driver.switch_to.window(original)
        enter_text = w._type

        def switch_after_typing(*args):
            mode = enter_text(*args)
            w.driver.switch_to.window(other)
            return mode

        with patch.object(w, "_type", side_effect=switch_after_typing):
            reply = w.send("元のタブ宛")
        self._assert_pinned_reply(w, original, other, reply)

    def test_pinned_tab_on_new_chat(self):
        w, original, other = self._other_chat_tab()
        w.new_chat()
        self.assertEqual(w.driver.current_window_handle, original)
        w.driver.switch_to.window(other)
        self.assertEqual(w.driver.execute_script("return [turn,editor.textContent]"), [0, "別タブの下書き"])

    def test_submission_uncertain_without_generation(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.addEventListener('keydown', e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopImmediatePropagation();
            }, true);
        """)
        with patch.object(w.cfg, "start_timeout_sec", 1), self.assertRaises(BridgeError) as caught:
            w.send("再送しない")
        self.assertEqual(caught.exception.code, "submission_uncertain")
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [1, 0])

    def test_submission_uncertain_after_switching_chat_on_same_tab(self):
        w = self._mock_composer()
        w.driver.execute_script("""
            editor.addEventListener('keydown', e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopImmediatePropagation();
                location.hash = 'other-chat';
                editor.insertAdjacentHTML('beforebegin', arguments[0]);
            }, true);
        """, LIMIT_BANNER)
        with self.assertRaises(BridgeError) as caught:
            w.send("別会話の上限表示を無視")
        self.assertEqual(caught.exception.code, "submission_uncertain")
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [1, 0])

    def test_pinned_tab_while_waiting(self):
        w, original, other = self._other_chat_tab()
        w.driver.execute_script("editor.insertAdjacentHTML('beforebegin', arguments[0])", LIMIT_BANNER)
        w.driver.switch_to.window(original)
        wait = w._wait_done

        def switch_before_wait(*args, **kwargs):
            w.driver.switch_to.window(other)
            return wait(*args, **kwargs)

        with patch.object(w, "_wait_done", side_effect=switch_before_wait) as waiting:
            reply = w.send("元のタブ宛")
            waiting.assert_called_once()
        self._assert_pinned_reply(w, original, other, reply)

    def test_pinned_tab_before_read(self):
        w, original, other = self._other_chat_tab()
        w.driver.switch_to.window(original)
        read = w._read_last_reply

        def switch_before_read(*args, **kwargs):
            w.driver.switch_to.window(other)
            return read(*args, **kwargs)

        with patch.object(w.cfg, "read_mode", "dom"), \
                patch.object(w, "_read_last_reply", side_effect=switch_before_read) as reading:
            reply = w.send("元のタブ宛")
            reading.assert_called_once()
        self._assert_pinned_reply(w, original, other, reply)

    def test_parallel_windows_do_not_mix(self):
        """先に送信した担当の回答待ち中にもう一方が送受信を完了する。次の往復では順番を逆にする。"""
        a, b = self.workers[1:]
        a.new_chat()
        b.new_chat()
        with ThreadPoolExecutor(max_workers=2) as pool:
            for turn, (slow, fast) in enumerate(((a, b), (b, a)), 1):
                sent, resume = threading.Event(), threading.Event()
                wait = slow._wait_done

                def pause(*args, **kwargs):
                    sent.set()
                    if not resume.wait(25):
                        raise TimeoutError("もう一方の送受信を待ち切れませんでした")
                    return wait(*args, **kwargs)

                with patch.object(slow, "_wait_done", side_effect=pause):
                    first = pool.submit(slow.send, f"{slow.id}-r{turn:02d}")
                    try:
                        self.assertTrue(sent.wait(15))
                        second = pool.submit(fast.send, f"{fast.id}-r{turn:02d}")
                        fast_reply = second.result(timeout=20)
                        self.assertFalse(first.done())
                    finally:
                        resume.set()
                    slow_reply = first.result(timeout=20)
                for worker, reply in ((fast, fast_reply), (slow, slow_reply)):
                    self.assertTrue(reply.startswith(f"turn={turn} "), reply)
                    self.assertIn(f"head={worker.id}-r{turn:02d}", reply)
                    self.assertEqual(worker.driver.execute_script("return turn"), turn)

    def _security_dialog(self, *, visible=False, show_on_enter=False):
        w = self._mock_composer()
        w.driver.execute_script("""
            const dialog = document.createElement('div');
            dialog.setAttribute('role', 'dialog');
            dialog.setAttribute('aria-modal', 'true');
            dialog.setAttribute('aria-label', 'セキュリティ チェックが必要です');
            dialog.style.cssText = 'display:flex;width:340px;height:125px';
            dialog.style.visibility = arguments[0] ? 'visible' : 'hidden';
            document.body.append(dialog);
            if (arguments[1]) editor.addEventListener('keydown', e => {
                if (e.key !== 'Enter') return;
                e.preventDefault();
                e.stopImmediatePropagation();
                dialog.style.visibility = 'visible';
            }, true);
        """, visible, show_on_enter)
        return w

    def test_hidden_security_dialog_allows_send(self):
        w = self._security_dialog()
        self.assertIn("turn=1", w.send("動作確認"))
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [1, 1])

    def test_visible_security_dialog_blocks_before_typing(self):
        w = self._security_dialog(visible=True)
        with self.assertRaises(BridgeError) as caught:
            w.send("動作確認")
        self.assertEqual(caught.exception.code, "security_check_required")
        self.assertFalse(getattr(caught.exception, "submitted", False))
        self.assertIsNone(w.recover_reply())
        self.assertEqual(w.driver.execute_script(
            "return [window.inputs, editor.textContent, window.enters, turn]"), [0, "", 0, 0])

    def test_security_dialog_after_enter_stops_without_retry(self):
        w = self._security_dialog(show_on_enter=True)
        with self.assertRaises(BridgeError) as caught:
            w.send("動作確認")
        self.assertEqual(caught.exception.code, "security_check_required")
        self.assertTrue(caught.exception.submitted)
        self.assertIsNone(w.recover_reply())
        self.assertEqual(w.driver.execute_script("return [window.enters, turn]"), [1, 0])

    def test_recover_reply_after_security_dialog_without_replay(self):
        w = self._security_dialog(show_on_enter=True)
        d = w.driver
        with self.assertRaises(BridgeError) as caught:
            w.send("初回の質問")
        self.assertTrue(caught.exception.submitted)
        with self.assertRaises(BridgeError):
            w.new_chat()
        self.assertEqual(d.execute_script("return editor.innerText"), "初回の質問")
        d.execute_script("""
            document.querySelector('[role=dialog][aria-modal=true]').remove();
            editor.textContent = '';
            document.getElementById('log').innerHTML =
                '<article id="question">You said:<br>別の質問</article>' +
                '<article class="assistant-message" id="answer" data-is-streaming="true">' +
                '<div data-testid="chat-message-content">遅れて届いた回答</div>' +
                '<button aria-label="応答のコピー">copy</button></article>';
        """)
        self.assertIsNone(w.recover_reply())
        d.execute_script("document.getElementById('answer').dataset.isStreaming = 'false'")
        self.assertIsNone(w.recover_reply())  # 別の質問への回答
        d.execute_script("""
            document.getElementById('question').innerHTML = 'You said:<br>初回の質問';
            document.getElementById('stop').style.display = 'inline-block';
        """)
        self.assertIsNone(w.recover_reply())
        d.execute_script("document.getElementById('stop').style.display = 'none'")
        with patch.object(w, "_read_last_reply", side_effect=AssertionError("コピー操作はしない")):
            self.assertEqual(w.recover_reply(), "遅れて届いた回答")
        self.assertIsNone(w.recover_reply())
        self.assertEqual(w.chat_turns, 1)
        self.assertEqual(d.execute_script("return [window.enters, turn]"), [1, 0])


if __name__ == "__main__":
    unittest.main()

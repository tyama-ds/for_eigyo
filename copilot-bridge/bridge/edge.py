"""Selenium で Edge の M365 Copilot チャットを操作する作業担当。

実運用で動作確認済みの操作（jupyter-local-llm の m365_user_script.py）を土台に、
複数ウインドウで並列に使えるように次を変えている。

- ウインドウごとに別のユーザープロファイル（``--user-data-dir``）で Edge を起動する
  （同じプロファイルは同時に 1 つの Edge しか使えないため）。社内 SSO が通ればログインは自動
- 担当ごとにタブを固定し、入力から送信までを一続きの操作として順番に実行する
- 回答の生成待ちは並行し、コピーや画面を切り替える操作だけを再び順番待ちにする
- 背後のウインドウが省電力で遅くならないよう起動オプションを付ける

設定、成功した画面から保存した候補、現在の画面の役割やラベルを使って操作対象を確認する。
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import controls, pagecheck
from .diagnostics import record_read
from .editor import CHECK_TARGET_JS, FIND_EDITOR_JS, INSERT_TEXT_JS
from .interaction import interactions, serialized
from .pool import BridgeError, ChatLost, ModelStalled, Worker, WorkerPool, WorkerRestarted
from .quota import QUOTA_JS
from .selector_cache import SelectorCache

THROTTLE_FLAGS = [
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--disable-features=msEdgeSleepingTabs,CalculateNativeWinOcclusion",
    "--no-first-run",
    "--no-default-browser-check",
]

# 設定の入力欄（selectors.editor）がこの秒数たっても無ければ、代わりの入力欄（editor_fallbacks）も探す
FALLBACK_AFTER_SEC = 5.0
# 入力欄を待っている間、この秒数ごとに、いまの画面が何かをコンソールへ出す
WAIT_NOTICE_SEC = 20.0
# 実機では上限の案内が入力欄より数秒遅れ、Edge の初回起動ではさらに遅れる。
# 新しい会話を開くときに限り、下記の時間内で確認する。既存会話の続きでは待たない。
USAGE_NOTICE_WAIT_SEC = 4.0
STARTUP_NOTICE_WAIT_SEC = 10.0

# 入力欄が無いときに、画面の題名・入力できそうな要素・案内（ダイアログ）を集める。本文は読まない
_PAGE_FACTS_JS = """
var out = {title: (document.title || '').slice(0, 80), candidates: [], dialogs: [],
           frames: document.querySelectorAll('iframe').length};
var seen = document.querySelectorAll("[contenteditable='true'],[contenteditable=''],[role='textbox'],textarea");
for (var i = 0; i < seen.length && out.candidates.length < 5; i++) {
  var e = seen[i], r = e.getBoundingClientRect();
  if (!r.width || !r.height) continue;
  out.candidates.push({tag: e.tagName.toLowerCase(), id: e.id || '', role: e.getAttribute('role') || '',
                       label: (e.getAttribute('aria-label') || e.getAttribute('placeholder') || '').slice(0, 30)});
}
var boxes = document.querySelectorAll("[role='dialog'],[role='alertdialog']");
for (var j = 0; j < boxes.length && out.dialogs.length < 2; j++) {
  var b = boxes[j], q = b.getBoundingClientRect();
  if (!q.width || !q.height) continue;
  var head = b.querySelector('h1,h2,h3,[role=heading]');
  out.dialogs.push((b.getAttribute('aria-label') || (head && head.innerText) || '').slice(0, 40));
}
return out;
"""

# 会話一覧の行が「いま開いている会話」の行かを確かめる（そうだと分からない行は、削除しない）
_IS_CURRENT_ROW_JS = r"""
var row = arguments[0], here = arguments[1];
function marked(n) {
  if (!n || !n.getAttribute) return false;
  var c = n.getAttribute('aria-current');
  if (c && c !== 'false') return true;
  return n.getAttribute('aria-selected') === 'true';
}
function clean(u) { return String(u || '').split('#')[0].replace(/\/+$/, ''); }
if (marked(row)) return 'marked';
if (/(^|[\s_-])(selected|active)(\s|$)/i.test(String(row.className || ''))) return 'marked';
var inner = row.querySelectorAll('[aria-current],[aria-selected]');
for (var i = 0; i < inner.length; i++) { if (marked(inner[i])) return 'marked'; }
if (here) {
  var links = row.matches && row.matches('a[href]') ? [row] : [];
  var more = row.querySelectorAll('a[href]');
  for (var j = 0; j < more.length; j++) links.push(more[j]);
  for (var k = 0; k < links.length; k++) { if (clean(links[k].href) === clean(here)) return 'address'; }
}
return '';
"""


# 本人確認の後で遅れて届いた回答は、直前の質問と完了の印を確認できる場合だけ使う。
# 入力欄・クリップボードには触れず、質問の本文も保存しない。
_REPLY_QUESTION_JS = r"""
const [answer, copy] = arguments;
const anchor = answer || copy;
if (!anchor || !anchor.isConnected || (copy && !copy.isConnected)) return null;
const busy = '[aria-busy=true],[data-is-streaming=true],[data-status=streaming],[data-state=streaming]';
if (anchor.closest(busy) || (copy && copy.closest(busy))) return null;
if (!copy && !anchor.closest('[data-is-streaming=false],[data-status=complete],[data-status=completed],' +
                              '[data-state=complete],[data-state=completed],[aria-busy=false]')) return null;
const article = 'article,[role="article"]';
const container = anchor.closest(article);
if (copy && container && !container.contains(copy)) return null;
const rows = Array.from(document.querySelectorAll(article + ',[data-message-author-role="user"],' +
    '[data-author="user"],[data-message-role="user"]')).filter(e =>
        !e.closest('nav,aside,[hidden],[inert],[aria-hidden=true],[role=dialog],pre,code') &&
        e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}));
const last = rows.filter(e => e !== container && !container?.contains(e)).at(-1);
if (!last || !(last.compareDocumentPosition(anchor) & Node.DOCUMENT_POSITION_FOLLOWING)) return null;
const text = last.innerText.trim();
if (last.matches('[data-message-author-role="user"],[data-author="user"],[data-message-role="user"]')) {
    return text;
}
const label = /^(?:You said|あなたの発言|あなた)\s*[:：]\s*/i;
return label.test(text) ? text.replace(label, '') : null;
"""


def _question_digest(text: str) -> bytes:
    return hashlib.sha256(text.replace("\r\n", "\n").strip().encode("utf-8")).digest()


@dataclass(frozen=True)
class _PendingReply:
    address: str
    handle: str
    before: int
    old_nodes: int
    question: bytes
    editor_source: str


class EditorMissing(TimeoutError):
    """入力欄が、待っても見つからなかった。文には、いまの画面が何か（サインイン画面・別の画面・作りが変わった）を入れる。
    kind は、その種類を表す短い語（pagecheck.kind）。"""

    def __init__(self, message: str, kind: str = "editor_missing"):
        super().__init__(message)
        self.kind = kind


class EdgeWorker(Worker):
    def __init__(self, index: int, cfg, clipboard_lock=None):
        super().__init__(index, cfg)
        self.editor_selector = cfg.selectors["editor"]   # いま入力欄として使っているセレクタ（代わりを使うと変わる）
        self._fallback_used = False
        self.driver = None
        self._other_windows = set()  # 移動前から別タブに開いていた会話には切り替えない
        self.launch_mode = ""
        self.chat_turns = 0   # 今の Copilot 会話で送った回数（削除要否の判定用）
        self.current_model = ""   # 画面で選んだモデルの表示名
        self.clipboard_lock = clipboard_lock or WorkerPool.clipboard_lock
        self.reply_diagnostics: dict | None = None
        self.sel = cfg.selectors
        self._cache = SelectorCache(cfg.resolved_profile_dir() / "selectors.json" if cfg.selector_learning else None)
        self._ui = dict.fromkeys(("editor", "model_button", "stop_button", "copy_button", "response"), "pending")
        self._ui["learning"] = "enabled" if cfg.selector_learning else "off"
        self._proposals = {}
        self._conversation_target = None
        self._awaiting_reply = False
        self._pending_reply: _PendingReply | None = None
        self._startup_home = False

    def describe(self) -> dict:
        # /status は別のスレッドから呼ばれる。この場でブラウザや会話の本文には触らない。
        return {**super().describe(), "ui": self._ui.copy()}

    def _unsafe(self, reason: str):
        self._ui["editor"] = "unsafe_editor"
        self._ui.pop("retry_at", None)
        self.error = f"{self.id}: {reason}。誤送信を防ぐため送信を中止しました"
        raise BridgeError(self.error, code="unsafe_editor")

    def _check_chat_notice(self) -> None:
        """表示中の本人確認と利用上限を調べる。どちらも他のモデルへの再送はしない。"""
        self._check_usage_limit(self._read_chat_notice())

    def _read_chat_notice(self) -> dict | None:
        """本人確認なら直ちに止める。上限は直前の回答が届いているかを見てから判定する。"""
        info = self.driver.execute_script(QUOTA_JS)
        if isinstance(info, dict) and info.get("state") == "security_check_required":
            self._ui.pop("retry_at", None)
            self._ui["editor"] = "security_check_required"
            self.error = f"{self.id}: Edge でセキュリティ チェックを完了し、送信状況を確認してください。"
            raise BridgeError(self.error, code="security_check_required")
        return info

    def _check_usage_limit(self, info: dict | None) -> None:
        if not isinstance(info, dict) or info.get("state") != "usage_limit":
            return
        retry = info.get("retry") or ""
        self._ui["editor"] = "usage_limit"
        self._ui.pop("retry_at", None)
        message = f"{self.id}: Copilot の1日のチャット利用上限に達しました。"
        if retry:
            self._ui["retry_at"] = retry
            message += f"画面の案内では {retry} にもう一度ご確認ください。"
        self.error = message
        raise BridgeError(message, code="usage_limit")

    def _controls(self, role: str) -> list:
        self._check_conversation()
        url = _safe_url(self.driver)
        for location in (url, self.driver.execute_script("return window.location.href")):
            if not pagecheck.on_chat_host(location, self.cfg.chat_url):
                code = pagecheck.kind(url=location, title="", chat_url=self.cfg.chat_url)
                self._ui[role] = self._ui["editor"] = code
                raise BridgeError(f"{self.id}: チャット画面を確認できません（{pagecheck.place(location)}）", code=code)
        elements, source, candidate = controls.discover(
            self.driver, role, self.sel.get(role, ""), self._cache.get(url, role))
        if role == "stop_button" and source == "missing" and self._ui[role] == "ambiguous":
            self._ui[role] = "pending"
        elif source != "missing" or role != "stop_button":
            self._ui[role] = source
        if elements:
            self._proposals.pop(role, None)
        if candidate and elements:
            self._proposals[role] = (url, candidate)
        return elements

    def _wait_usage_notice(self, seconds: float) -> None:
        """読み込み中の入力欄の状態だけで判断せず、遅れて表示される上限通知を確認する。"""
        url = _safe_url(self.driver)
        if not pagecheck.on_chat_host(url, self.cfg.chat_url):
            return
        wait = seconds if pagecheck.host(url) in pagecheck.COPILOT_HOSTS else 0
        deadline = time.monotonic() + wait
        self._check_chat_notice()
        while time.monotonic() < deadline:
            time.sleep(0.25)
            if _safe_url(self.driver) != url:
                break
            self._check_chat_notice()

    def _diagnose(self) -> None:
        """ホームの診断は読み取りだけ。送信後に現れる部品は未確認として扱う。"""
        for role in ("model_button", "stop_button", "copy_button", "response"):
            self._ui[role] = "pending"
            try:
                self._controls(role)
            except BridgeError:
                raise
            except Exception as exc:  # 任意のボタンが未対応でも入力欄の確認結果は残す
                if _is_disconnect(str(exc)):
                    raise
                self._ui[role] = "unavailable"
            if role != "model_button" and self._ui[role] == "missing":
                self._ui[role] = "pending"
        self._log("画面診断 " + " ".join(f"{key}={value}" for key, value in self._ui.items()))

    def _remember(self, roles) -> None:
        if not self.cfg.selector_learning:
            return
        by_url = {}
        for role in roles:
            if role in self._proposals:
                url, selector = self._proposals[role]
                by_url.setdefault(url, {})[role] = selector
        for url, selectors in by_url.items():
            if not self._cache.remember(url, selectors):
                self._ui["learning"] = "write_failed"
                self._log("入力欄やボタンの識別子を保存できませんでした。今回はそのまま続けます")
                return
            self._ui["learning"] = "saved"

    # ---------------------------------------------------------------- 起動
    @serialized
    def _launch(self, mode: str):
        """Edge を起動する。mode: separate（専用プロファイル＋起動オプション）/ temp（プロファイル指定なし、
        起動オプションあり）/ bare（実績スクリプトと同じ素の起動）。"""
        from selenium import webdriver
        from selenium.webdriver.edge.options import Options
        from selenium.webdriver.edge.service import Service

        # manager: driver_path を使わず Selenium Manager に Edge の版に合う msedgedriver を取らせる
        service = None if mode == "manager" or not self.cfg.driver_path else Service(self.cfg.driver_path)
        if mode == "bare":
            return webdriver.Edge(service=service)
        opts = Options()
        if mode == "separate":
            profile = self.cfg.resolved_profile_dir() / self.id
            profile.mkdir(parents=True, exist_ok=True)
            opts.add_argument(f"--user-data-dir={profile}")
        for flag in THROTTLE_FLAGS:
            opts.add_argument(flag)
        if self.cfg.headless:
            opts.add_argument("--headless=new")
            opts.add_argument(f"--window-size={self.cfg.window_width},{self.cfg.window_height}")
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        return webdriver.Edge(service=service, options=opts)

    def start(self) -> None:
        # 社内 PC ではポリシーでプロファイルの場所が固定され、--user-data-dir 指定だと Edge が即終了する
        # ことがある（"Chrome instance exited"）。profile_mode=auto なら separate → temp → bare の順に試す
        modes = (["separate", "temp", "bare", "manager"] if self.cfg.profile_mode == "auto"
                 else [self.cfg.profile_mode])
        if self.cfg.profile_mode == "auto" and not self.cfg.driver_path:
            modes.remove("manager")  # 既に各方式で自動取得する
        if self.cfg.headless:
            # bare は起動オプションを付けないので headless にならない
            modes = [m for m in modes if m != "bare"] or ["separate"]
            if self.cfg.read_mode == "clipboard":
                self.cfg.read_mode = "auto"
                self._log("headless のため read_mode を auto（画面の要素→だめならクリップボード）にします。"
                          "確実にするには config で read_mode: dom を指定してください")
        last: Exception | None = None
        for mode in modes:
            try:
                self.driver = self._launch(mode)
                self.launch_mode = mode
                break
            except Exception as e:  # noqa: BLE001
                last = e
                msg = str(e).splitlines()[0] if str(e) else type(e).__name__
                hint = ""
                if mode == "separate" and "exited" in msg:
                    hint = ("（同じプロファイルを使う Edge が既に開いていませんか? サーバと probe の同時実行や、"
                            "前回のウインドウの閉じ忘れが原因になります）")
                print(f"[{self.id}] 起動失敗（{mode}）: {msg}{hint} → 次の方式を試します", flush=True)
        else:
            raise BridgeError(f"{self.id}: Edge を起動できません（{modes} を試行）: {last}",
                              code="edge_start_failed") from last
        if self.launch_mode != "separate":
            print(f"[{self.id}] 起動方式: {self.launch_mode}（ウインドウごとの専用プロファイルは使えないため、"
                  "一時プロファイルで動作。ログインは毎回 SSO 経由）", flush=True)
        self._log_versions()
        try:
            x = (self.index * 60) % 600
            y = (self.index * 40) % 300
            with interactions:
                self.driver.set_window_rect(x, y, self.cfg.window_width, self.cfg.window_height)
        except Exception:  # noqa: BLE001  位置調整は失敗しても構わない
            pass
        self.new_chat(timeout=self.cfg.login_timeout_sec)
        self._startup_home = _safe_url(self.driver) == self.cfg.chat_url

    def close(self) -> None:
        self.discard_pending_reply()
        if self.driver is not None:
            try:
                if self.cfg.delete_chat_on_close and self.chat_turns > 0:
                    try:
                        self.delete_current_chat()
                    except Exception:  # noqa: BLE001
                        pass
                with interactions:
                    self.driver.quit()
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.driver = None
                self._conversation_target = None
                self._startup_home = False

    def _log_versions(self) -> None:
        """Edge と msedgedriver の版を表示し、ずれていれば警告する（社内配布で Edge だけ更新されることがある）。"""
        try:
            caps = self.driver.capabilities or {}
            browser = str(caps.get("browserVersion") or "?")
            drv = str((caps.get("msedge") or caps.get("chrome") or {}).get("msedgedriverVersion")
                      or (caps.get("msedge") or caps.get("chrome") or {}).get("chromedriverVersion") or "?")
            drv_short = drv.split(" ")[0]
            self._log(f"Edge {browser} / msedgedriver {drv_short}")
            if browser.split(".")[:3] != drv_short.split(".")[:3] and "?" not in (browser, drv_short):
                self._log("警告: Edge と msedgedriver の版の先頭 3 項目が違います。接続切れの原因になります。"
                          "https://developer.microsoft.com/microsoft-edge/tools/webdriver/ から Edge と同じ版を"
                          "取得するか、--profile-mode manager で自動取得を試してください")
        except Exception:  # noqa: BLE001
            pass

    # ---------------------------------------------------------------- 画面操作
    def _editor(self, timeout: float):
        """サインインを待ち、設定・学習済み・代替の順に安全な入力先を探す。"""
        started = noticed = time.monotonic()
        while True:
            fallback = time.monotonic() - started >= FALLBACK_AFTER_SEC
            try:
                el = self._scan_editors(fallback)
                if el is not None:
                    # 上限解除・サインイン完了後に以前の診断を残さない。
                    self._ui.pop("retry_at", None)
                    self.error = ""
                    return el
                self._focus_chat_window(check_editor=True, fallback=fallback)
            except BridgeError:
                raise
            except Exception as exc:
                if _is_disconnect(str(exc)):
                    raise
            now = time.monotonic()
            if now > started + timeout:
                what, text = self._page_state()
                self._ui["editor"] = what
                raise EditorMissing(f"{text}（{timeout:.0f} 秒待ちました）", what)
            if now - noticed >= WAIT_NOTICE_SEC:
                noticed = now
                self._log(f"入力欄を待っています（残り {max(0, started + timeout - now):.0f} 秒）: {self._page_state()[1]}")
            time.sleep(1.0)

    def _scan_editors(self, fallback: bool):
        """メイン文書と許可した枠を通して 1 つだけなら、その枠で返す。"""
        from selenium.webdriver.common.by import By

        self._check_conversation()
        self.driver.switch_to.default_content()
        if not pagecheck.on_chat_host(_safe_url(self.driver), self.cfg.chat_url):
            return None
        self._weak_editor = False
        chosen = self._find_editor_here(fallback)
        chosen_frame = None
        frames = self.driver.find_elements(By.CSS_SELECTOR, "iframe")
        for frame in frames:
            self.driver.switch_to.default_content()
            self.driver.switch_to.frame(frame)
            frame_url = self.driver.execute_script("return window.location.href")
            if not pagecheck.on_chat_host(frame_url, self.cfg.chat_url):
                continue
            el = self._find_editor_here(fallback)
            if el is not None:
                if chosen is not None:
                    self._unsafe("複数の枠にチャット入力欄があります")
                chosen, chosen_frame = el, frame
        if frames:
            self.driver.switch_to.default_content()
            if chosen_frame is not None:
                self.driver.switch_to.frame(chosen_frame)
        if chosen is None and fallback and self._weak_editor:
            self._unsafe("チャット用と確認できる入力欄がありません")
        return chosen

    def _find_editor_here(self, fallback: bool = False):
        url = _safe_url(self.driver)
        self._check_chat_notice()
        learned = self._cache.get(url, "editor") if self.cfg.editor_guess or self.cfg.editor_fallbacks else ""
        got = self.driver.execute_script(FIND_EDITOR_JS, self.sel["editor"], learned,
                                         self.cfg.editor_fallbacks or [], self.cfg.editor_guess, fallback)
        if not isinstance(got, dict):
            return None
        if got.get("state") == "ambiguous":
            self._unsafe("チャット入力欄の候補が複数あります")
        if got.get("state") == "weak":
            self._weak_editor = True
        el = got.get("element")
        if el is None or not el.is_displayed() or not el.is_enabled():
            return None
        source = got["source"]
        self._ui["editor"] = source
        selector = got.get("selector") or got.get("learn") or self.sel["editor"]
        shown = pagecheck.candidate_label(got) if not got.get("selector") else ""
        self._note_editor(selector, source == "discovered", shown=shown)
        self._proposals.pop("editor", None)
        if got.get("learn"):
            self._proposals["editor"] = (url, got["learn"])
        return el

    def _check_target(self, editor, address, handle, expected=None):
        """入力前と送信直前に同じタブ・アドレス・要素・本文を確認する。失敗時に代替送信しない。"""
        self._check_conversation()
        try:
            if (not pagecheck.on_chat_host(address, self.cfg.chat_url)
                    or _safe_url(self.driver) != address or self.driver.current_window_handle != handle
                    or self._scan_editors(True) != editor):
                self._unsafe("入力先のタブ、画面または入力欄が変わりました")
            state = self.driver.execute_script(CHECK_TARGET_JS, editor)
            if (not state["connected"] or not pagecheck.on_chat_host(state["url"], self.cfg.chat_url)
                    or _safe_url(self.driver) != address):
                self._unsafe("入力欄が元の画面にありません")
            if expected is None:
                if state["text"].strip():
                    self._unsafe("入力欄に既存の下書きがあります")
            elif not state["focused"]:
                self._unsafe("入力後にフォーカスが移動しました")
            elif not _same_text(state["text"], expected, paragraphs=state.get("paragraphs", False)):
                self._unsafe("入力欄の本文と送信予定の内容が一致しません")
            elif state.get("sendBlocked"):
                self._unsafe("有効な送信ボタンを一つに絞れません")
            else:
                return state.get("sendButton")
        except BridgeError:
            raise
        except Exception:
            self._unsafe("入力先を再確認できませんでした")

    def _note_editor(self, selector: str, fallback: bool, shown: str = "") -> None:
        if fallback and (not self._fallback_used or selector != self.editor_selector):
            self._log("設定の入力欄（selectors.editor）が見つからないため、代わりに "
                      + (f"入力欄らしい要素 {shown} を探して使います。" if shown else f"{selector} を使います。")
                      + "送信前に入力先をもう一度確認します")
        self._fallback_used = fallback
        self.editor_selector = selector

    def _page_state(self) -> tuple[str, str]:
        """入力欄が無い今の画面の（種類を表す短い語, 人が読む文）。アドレスは ? より前だけ。本文は読まない。"""
        url = _safe_url(self.driver)
        facts: dict = {}
        try:
            self.driver.switch_to.default_content()
            got = self.driver.execute_script(_PAGE_FACTS_JS)
            if isinstance(got, dict):
                facts = got
        except Exception as e:  # noqa: BLE001
            if _is_disconnect(str(e)):
                raise
        title, candidates = facts.get("title") or "", facts.get("candidates") or ()
        return (pagecheck.kind(url=url, title=title, chat_url=self.cfg.chat_url, candidates=candidates),
                pagecheck.describe(url=url, title=title, chat_url=self.cfg.chat_url, selector=self.sel["editor"],
                                   worker=self.id, candidates=candidates, dialogs=facts.get("dialogs") or (),
                                   frames=facts.get("frames") or 0))

    # ---------------------------------------------------------------- 生存確認・再起動
    def _alive(self) -> tuple[bool, str]:
        """driver と Edge の接続が生きているか。"""
        if self.driver is None:
            return False, "driver なし"
        try:
            self.driver.window_handles
            return True, ""
        except Exception as e:  # noqa: BLE001
            return False, (str(e).splitlines()[0] if str(e) else type(e).__name__)

    def _restart(self, reason: str) -> None:
        """接続が切れた Edge を閉じて起動し直す。Copilot 側の会話は失われる。"""
        self._log(f"ブラウザとの接続が切れました（{reason}）。Edge を起動し直します")
        self.close()
        self.start()

    def _uncertain(self, reason: str) -> BridgeError:
        self.error = f"{self.id}: {reason}。送信状況を確認してください。自動再送はしません"
        return BridgeError(self.error, code="submission_uncertain")

    def _restore_tab(self) -> None:
        """同じ URL でも別のタブには操作しない。切り替わったときだけ元のハンドルに戻す。"""
        if self._conversation_target is None:
            return
        _, handle = self._conversation_target
        try:
            if self.driver.current_window_handle == handle:
                return
        except Exception as exc:  # 別タブが閉じた場合にも、担当のタブが残っていれば戻れる。
            if not _is_disconnect(str(exc)):
                raise
        with interactions:
            if handle in self.driver.window_handles:
                self.driver.switch_to.window(handle)
                if self.driver.current_window_handle == handle:
                    return
            if self._awaiting_reply:
                raise self._uncertain("送信したタブに戻れません")
            self._unsafe("担当のタブに戻れません")

    def _check_conversation(self) -> None:
        if self._conversation_target is None:
            return
        self._restore_tab()
        address, handle = self._conversation_target
        here = self.driver.current_url
        if here == address:
            return
        if not self._awaiting_reply:
            self._unsafe("担当のタブで別の会話が開かれました")
        if not pagecheck.on_chat_host(here, self.cfg.chat_url):
            raise self._uncertain("回答の取得中にチャット画面から移動しました")
        # 初回の送信でホームに会話 ID が発行されるときだけ移動先を一度記録する。
        if not self.chat_turns and _new_conversation_url(address, here, self.cfg.chat_url):
            self._conversation_target = (here, handle)
            return
        raise self._uncertain("回答を待っている間に別の会話に移動しました")

    @serialized
    def _navigate_chat(self, url: str) -> None:
        self._restore_tab()
        self._startup_home = False
        self._conversation_target = None
        handles = self.driver.window_handles
        self._other_windows = set(handles) - {self.driver.current_window_handle} if len(handles) > 1 else set()
        self.driver.get(url)
        self._focus_chat_window()

    @serialized
    def _focus_chat_window(self, *, check_editor=False, fallback=False) -> None:
        """タブ/ウインドウが複数あれば Copilot のタブへ切り替える（SSO 経由で増えることがある）。"""
        if self._conversation_target:
            self._check_conversation()
            return
        handles = self.driver.window_handles
        if len(handles) <= 1:
            return
        # 新しい会話を開いたタブが有効なら、別の会話に移らない。認証 URL 内の戻り先も無視する。
        if not check_editor and pagecheck.on_chat_host(_safe_url(self.driver), self.cfg.chat_url):
            return
        original = self.driver.current_window_handle
        for h in reversed(handles):
            if h == original or h in self._other_windows:
                continue
            try:
                self.driver.switch_to.window(h)
                url = self.driver.current_url
            except Exception:  # noqa: BLE001
                continue
            if pagecheck.on_chat_host(url, self.cfg.chat_url):
                if check_editor and self._find_editor_here(fallback) is None:
                    continue
                self._log(f"タブが {len(handles)} 個あるため Copilot のタブへ切り替え: {pagecheck.place(url)}")
                return
        self.driver.switch_to.window(original)

    def _log(self, msg: str) -> None:
        print(f"[{self.id}] {msg}", flush=True)

    def _find(self, selector: str, timeout: float = 5.0):
        """先頭が // なら XPath、それ以外は CSS で、表示されている要素を 1 つ返す（無ければ None）。"""
        from selenium.webdriver.common.by import By

        by = By.XPATH if selector.startswith("//") else By.CSS_SELECTOR
        deadline = time.monotonic() + timeout
        while True:
            for el in self.driver.find_elements(by, selector):
                try:
                    if el.is_displayed():
                        return el
                except Exception:  # noqa: BLE001
                    continue
            if time.monotonic() > deadline:
                return None
            time.sleep(0.3)

    @serialized
    def delete_current_chat(self) -> tuple[bool, str]:
        """今の会話を Copilot の履歴から削除する（画面操作。セレクタは config.selectors で調整）。

        手順: 会話一覧の行（chat_item）にホバー → 行の中の「…」（chat_menu_button、行に対する相対 XPath）
        → メニューの「削除」（delete_menu_item）→ 確認ダイアログの「削除」（confirm_delete、出なければ省略）。

        会話一覧には、同じアカウントの会話が全部並ぶ（人が自分で使っている会話も含む）。行が「いま開いている
        会話」だと確かめられたときだけ削除し、確かめられなければ何も消さない。途中で止めたときは、開いた
        メニューを閉じてから戻る。
        """
        if self._pending_reply:
            return False, "送信済みの可能性がある質問の回答を確認中です"
        if self.driver is None or self.chat_turns == 0:
            return False, "削除する会話がない"
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.by import By

        opened = False
        try:
            self._check_conversation()
            self.driver.switch_to.default_content()
            here = _safe_url(self.driver)
            item = self._find(self.sel.get("chat_item", ""), 3.0) if self.sel.get("chat_item") else None
            if item is None and self.sel.get("history_button"):
                # 会話一覧が畳まれていれば開いてから探し直す
                btn = self._find(self.sel["history_button"], 2.0)
                if btn is not None:
                    btn.click()
                    time.sleep(0.8)
                    if not _same_page(_safe_url(self.driver), here):
                        return False, "会話一覧を開こうとしたら、別の画面に移りました（selectors.history_button を確かめてください）"
                    item = self._find(self.sel["chat_item"], 3.0)
            if item is None:
                return False, "会話一覧の行（selectors.chat_item）が見つからない"
            # 合う行が複数あれば、いま開いている会話だと確かめられた行だけを使う
            address = here if not _same_page(here, self.cfg.chat_url) else ""
            by = By.XPATH if self.sel["chat_item"].startswith("//") else By.CSS_SELECTOR
            rows = [item] + [el for el in self.driver.find_elements(by, self.sel["chat_item"]) if el != item]
            item = None
            for row in rows[:50]:
                try:
                    if row.is_displayed() and self.driver.execute_script(_IS_CURRENT_ROW_JS, row, address):
                        item = row
                        break
                except Exception as e:  # noqa: BLE001
                    if _is_disconnect(str(e)):
                        raise
            if item is None:
                return False, ("会話一覧の行が、いま開いている会話のものだと確かめられないので、削除しませんでした"
                               "（別の会話を消さないため。selectors.chat_item を、選択中の行だけに合うようにしてください）")
            ActionChains(self.driver).move_to_element(item).pause(0.5).perform()
            rel = self.sel.get("chat_menu_button", ".//button[last()]")
            menu_btn = None
            for el in item.find_elements(By.XPATH if rel.startswith(".") else By.CSS_SELECTOR, rel):
                try:
                    if el.is_displayed():
                        menu_btn = el
                except Exception:  # noqa: BLE001
                    continue
            if menu_btn is None:
                return False, "行の中の「…」ボタン（selectors.chat_menu_button）が見つからない"
            menu_btn.click()
            opened = True
            time.sleep(0.8)
            del_item = self._find(self.sel.get("delete_menu_item", ""), 5.0)
            if del_item is None:
                return False, "メニューの削除項目（selectors.delete_menu_item）が見つからない"
            del_item.click()
            time.sleep(0.8)
            confirm = self._find(self.sel.get("confirm_delete", ""), 3.0) if self.sel.get("confirm_delete") else None
            if confirm is not None:
                confirm.click()
                time.sleep(0.8)
            opened = False
            self.chat_turns = 0
            self._conversation_target = None
            self._log("会話を削除しました")
            return True, ""
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            if _is_disconnect(msg):
                raise
            return False, msg
        finally:
            if opened:
                self._close_menus()

    def _close_menus(self) -> None:
        """開いたままのメニューや確認の窓を Esc で閉じる（次の操作の邪魔をさせない）。"""
        try:
            from selenium.webdriver.common.action_chains import ActionChains
            from selenium.webdriver.common.keys import Keys

            ActionChains(self.driver).send_keys(Keys.ESCAPE).pause(0.3).send_keys(Keys.ESCAPE).perform()
        except Exception:  # noqa: BLE001
            pass

    def _model_button(self, timeout: float):
        deadline = time.monotonic() + timeout
        while True:
            buttons = self._controls("model_button")
            if buttons:
                return buttons[0]
            if self._ui["model_button"] == "ambiguous" or time.monotonic() >= deadline:
                return None
            time.sleep(0.3)

    def current_model_label(self) -> str:
        """モデル選択ボタンの aria-label「<今のモデル>、モデル セレクター」から今のモデル名を読む（無ければ空）。"""
        try:
            self.driver.switch_to.default_content()
            btn = self._model_button(2.0)
            if btn is None:
                return ""
            label = (btn.get_attribute("aria-label") or "").strip()
            for sep in ("、", ",", "，"):
                if sep in label:
                    return label.split(sep, 1)[0].strip()
            return label
        except Exception:  # noqa: BLE001
            return ""

    @serialized
    def select_model(self, label: str) -> tuple[bool, str]:
        """画面のモデル切り替えで label を選ぶ（selectors.model_button / model_item）。
        すでにそのモデルなら何もしない。項目は完全一致 → 部分一致の順に探す。"""
        if not label:
            return True, ""
        try:
            self._check_conversation()
            now = self.current_model_label()
            if now and now == label:
                self.current_model = label
                return True, ""
            self.driver.switch_to.default_content()
            btn = self._model_button(5.0)
            if btn is None:
                return False, "モデル選択ボタン（selectors.model_button）が見つからない"
            btn.click()
            time.sleep(0.8)
            item = None
            for key in ("model_item", "model_item_loose"):
                sel = self.sel.get(key, "")
                if sel:
                    item = self._find(sel.replace("{label}", label), 3.0)
                if item is not None:
                    break
            if item is None:
                try:
                    btn.click()   # メニューを閉じる
                except Exception:  # noqa: BLE001
                    pass
                return False, f"モデル項目「{label}」（selectors.model_item）が見つからない"
            item.click()
            time.sleep(0.8)
            if self.current_model_label() != label:
                return False, "モデル切り替え後の表示を確認できませんでした"
            self._remember(["model_button"])
            self.current_model = label
            self._log(f"モデルを「{now or '?'}」から「{label}」に切り替えました")
            return True, ""
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            if _is_disconnect(msg):
                raise
            return False, msg

    def new_chat(self, timeout: float | None = None, model: str | None = None) -> None:
        """チャット画面を開き直して新しい会話にする。入力欄が出るまで待つ（SSO/手動ログイン込み）。
        model（画面の表示名）があれば、開いた後にモデルを切り替える。"""
        self._ensure_no_pending_reply()
        ok, reason = self._alive()
        if not ok:
            # 接続が切れていれば起動し直す（start() が new_chat() を呼ぶのでここで戻る）
            self._restart(reason)
            if model:
                self.select_model(model)
            return
        if self.cfg.delete_chat_on_close and self.chat_turns > 0:
            done, why = self.delete_current_chat()
            if not done:
                self._log(f"会話を削除できませんでした: {why}")
        reuse = self._startup_home and not self.chat_turns and self._conversation_target is not None
        self._startup_home = False
        if reuse:
            self._check_conversation()
            if any(self._controls(role) for role in ("response", "copy_button", "stop_button")):
                reuse = False
        self.chat_turns = 0
        if not reuse:
            self._navigate_chat(self.cfg.chat_url)
        notice_wait = STARTUP_NOTICE_WAIT_SEC if timeout is not None else USAGE_NOTICE_WAIT_SEC
        try:
            self._editor(timeout or 60.0)
        except BridgeError as exc:
            if exc.code == "unsafe_editor":
                # 読み込み中だけ複数の枠に入力欄が見える場合も、上限の表示を先に確認する。
                # 案内が無ければ元の安全確認エラーを維持し、別の欄に送信しない。
                self.driver.switch_to.default_content()
                self._wait_usage_notice(2.0 + notice_wait)
            raise
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            raise BridgeError(f"{self.id}: 入力欄が見つかりません。{msg}",
                              code=getattr(e, "kind", "") or "editor_missing") from e
        # 読み込み直後にページが自分でタブを開き直すことがあるので、少し待ってもう一度 Copilot のタブへ寄せる
        time.sleep(2.0)
        self._focus_chat_window()
        self._wait_usage_notice(notice_wait)
        self._diagnose()
        self._conversation_target = (self.driver.current_url, self.driver.current_window_handle)
        if model:
            done, why = self.select_model(model)
            if not done:
                self._log(f"モデルを切り替えられませんでした（{why}）。今のモデルのまま続けます")
        try:
            n = len(self.driver.window_handles)
        except Exception:  # noqa: BLE001
            n = -1
        self._log(f"チャット画面の準備完了 tabs={n} url={pagecheck.place(_safe_url(self.driver))}")

    def chat_address(self) -> str | None:
        """今の会話のアドレス。画面が会話ごとのアドレスを持たない（最初の画面と同じ）なら None。"""
        url = self._conversation_target[0] if self._conversation_target else ""
        if not pagecheck.on_chat_host(url, self.cfg.chat_url) or _same_page(url, self.cfg.chat_url) or self.chat_turns == 0:
            return None
        return url

    def open_chat(self, address: str) -> bool:
        """前の会話を開き直す。アドレスがそのまま開き、これまでの回答が画面に出ていれば、続きを送れる。"""
        self._ensure_no_pending_reply()
        ok, _ = self._alive()
        if not ok or not pagecheck.on_chat_host(address, self.cfg.chat_url) or _same_page(address, self.cfg.chat_url):
            return False
        try:
            self._navigate_chat(address)
            self._editor(60.0)
            time.sleep(2.0)
            self._focus_chat_window()
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and not self._controls("copy_button"):
                self._check_chat_notice()
                time.sleep(0.5)
            here = self.driver.current_url
            shown = len(self._controls("copy_button"))
        except Exception as e:  # noqa: BLE001
            if isinstance(e, BridgeError) and e.code in ("usage_limit", "security_check_required"):
                raise
            self._log(f"前の会話を開けませんでした: {e}")
            return False
        if not _same_page(here, address) or shown == 0:
            self._log(f"前の会話を開き直せませんでした（別の画面になった／回答が出ていない）url={pagecheck.place(here)} 回答 {shown} 件")
            return False
        self.chat_turns = max(1, shown)
        self._conversation_target = (here, self.driver.current_window_handle)
        self._log(f"前の会話を開き直しました（回答 {shown} 件）url={pagecheck.place(here)}")
        return True

    # 入力方式。社内 Edge では DevTools 関連のポリシーで CDP（Input.insertText）が接続切れを招くことが
    # あるため、既定（auto）は CDP を使わない: js → paste → keys の順
    INPUT_ORDER = {"auto": ["js", "paste", "keys"], "js": ["js"], "paste": ["paste"], "keys": ["keys"],
                   "cdp": ["cdp", "js", "paste", "keys"]}

    @serialized
    def _type(self, editor, text: str) -> str:
        """入力欄に本文を入れる。成功した方式名を返す。"""
        self._check_conversation()
        editor.click()
        errors = []
        for mode in self.INPUT_ORDER.get(self.cfg.input_mode, self.INPUT_ORDER["auto"]):
            try:
                self._check_chat_notice()
                if not self.driver.execute_script(
                        "return arguments[0].getRootNode().activeElement === arguments[0]", editor):
                    self._unsafe("入力欄にフォーカスがありません")
                getattr(self, f"_type_{mode}")(editor, text)
                entered = self._editor_text(editor)
                if entered is None:
                    self._unsafe("入力した本文を読み取れません")
                if entered.strip():
                    return mode
                errors.append(f"{mode}: 入力欄が空のまま")
            except BridgeError:
                raise
            except Exception as e:  # noqa: BLE001
                msg = str(e).splitlines()[0] if str(e) else type(e).__name__
                if _is_disconnect(msg):
                    raise
                if self._editor_text(editor) not in ("", "\n"):
                    self._unsafe("入力処理に失敗し、入力欄が空だと確認できません")
                errors.append(f"{mode}: {msg}")
        raise BridgeError(f"{self.id}: 入力欄に文字を入れられません（{' / '.join(errors)}）")

    def _editor_text(self, editor) -> str | None:
        try:
            return self.driver.execute_script(
                "const e=arguments[0]; return e.value ?? e.innerText ?? '';", editor)
        except Exception:  # noqa: BLE001
            return None

    def _type_js(self, editor, text: str) -> None:
        """Lexical の複数行は paste イベント、それ以外は insertText を使う。"""
        ok = self.driver.execute_script(INSERT_TEXT_JS, editor, text)
        if not ok:
            raise RuntimeError("入力欄がテキストの挿入を受け付けませんでした")

    def _type_paste(self, editor, text: str) -> None:
        """クリップボード経由（Ctrl+V）。クリップボードは PC で 1 つなので排他する。"""
        from selenium.webdriver.common.keys import Keys

        with self.clipboard_lock:
            if not _clipboard_write(text):
                raise RuntimeError("クリップボードに書けない（pyperclip なし）")
            editor.click()
            editor.send_keys(Keys.CONTROL, "v")
            time.sleep(0.5)

    def _type_keys(self, editor, text: str) -> None:
        """1 行ずつ send_keys（改行は Shift+Enter）。遅いが確実。"""
        from selenium.webdriver.common.keys import Keys

        for i, line in enumerate(text.split("\n")):
            if i:
                editor.send_keys(Keys.SHIFT, Keys.ENTER)
            if line:
                editor.send_keys(line)

    def _type_cdp(self, editor, text: str) -> None:
        self.driver.execute_cdp_cmd("Input.insertText", {"text": text})

    def _wait_done(self, copy_count_before: int, old_nodes: int, timeout: float) -> None:
        """生成停止、回答用コピー、回答本文の順に進捗を確認する。"""
        from selenium.common.exceptions import StaleElementReferenceException

        start = time.monotonic()
        saw_stop = False
        start_limit = float(self.cfg.start_timeout_sec or 0)
        previous, stable_since = "", None
        while True:
            self._check_conversation()
            notice = self._read_chat_notice()
            elapsed = time.monotonic() - start
            if elapsed > timeout:
                if previous:
                    raise BridgeError("回答の生成完了を確認できませんでした", code="reply_unconfirmed")
                self._check_usage_limit(notice)
                raise self._uncertain(f"{timeout:.0f} 秒以内に回答が終わりませんでした")
            if start_limit and not saw_stop and not previous and elapsed > start_limit:
                self._check_usage_limit(notice)
                raise self._uncertain(f"{start_limit:.0f} 秒たっても生成が始まりません")
            try:
                if self._controls("stop_button"):
                    saw_stop = True
                elif self._ui["stop_button"] == "ambiguous":
                    raise BridgeError("停止ボタンの候補が複数あり、生成完了を確認できません", code="ambiguous_control")
                elif saw_stop:
                    return
                elif len(self._controls("copy_button")) > copy_count_before:
                    time.sleep(2.0)
                    if not self._controls("stop_button") and self._ui["stop_button"] != "ambiguous":
                        return
                    saw_stop = True
                else:
                    # ボタンが両方消えても、生成の一時停止だけでは完了と判定しない。
                    rows = self._controls("response")[old_nodes:]
                    content = (rows[-1].get_attribute("innerText") or "").strip() if rows else ""
                    # 最後の1回の正常な回答と、次回分の上限表示が同時に出ることもある。
                    if not content:
                        self._check_usage_limit(notice)
                    complete = rows and self.driver.execute_script(
                        "const e=arguments[0]; return !e.closest('[aria-busy=true],[data-is-streaming=true]') && "
                        "!!e.closest('[data-is-streaming=false],[data-status=complete],[data-status=completed],"
                        "[data-state=complete],[data-state=completed],[aria-busy=false]')", rows[-1])
                    if not complete:
                        stable_since = None
                    elif not content or content != previous or stable_since is None:
                        stable_since = time.monotonic()
                    elif time.monotonic() - stable_since >= 2.0:
                        return
                    previous = content
            except StaleElementReferenceException:
                stable_since = None
            time.sleep(0.5)

    def _read_last_reply(self, old_buttons: int, old_nodes: int) -> str:
        """最後の回答本文を取る。コピーボタン（Markdown が保たれる）→ だめなら DOM の文字。"""
        if self.driver is None:
            raise BridgeError("回答取得時にブラウザがありません")
        self._check_conversation()
        mode = self.cfg.read_mode
        if mode in ("dom", "auto"):
            # 画面の回答要素から直接読む（クリップボードを使わない）。auto は要素が見つかったときだけ
            text = self._read_last_reply_dom(old_buttons, old_nodes)
            if text or mode == "dom":
                return record_read(self.reply_diagnostics, "dom", text)
        buttons = self._controls("copy_button")[old_buttons:]
        if buttons:
            with interactions, self.clipboard_lock:
                self._check_conversation()
                # 画面上では Markdown によってバックスラッシュが減ることがある。
                # コピーを優先し、診断時だけ同じタブの表示との差も調べる。
                dom = None
                if self.reply_diagnostics is not None:
                    try:
                        dom = self._read_last_reply_dom(old_buttons, old_nodes)
                    except BridgeError:
                        raise
                    except Exception:  # 診断用の表示を取得できなくてもコピーは使える。
                        pass
                    self._check_conversation()
                # 利用者のクリップボード（文字列）を退避し、読み終えたら戻す
                saved = _clipboard_read(self.driver)
                if not _clipboard_write("") or _clipboard_read(self.driver):
                    # Never mistake existing clipboard text for a fresh model answer.
                    return record_read(self.reply_diagnostics, "dom", self._read_last_reply_dom(old_buttons, old_nodes))
                try:
                    try:
                        self.driver.execute_script("arguments[0].scrollIntoView();", buttons[-1])
                        buttons[-1].click()
                    except Exception:  # noqa: BLE001
                        pass
                    else:
                        for _ in range(20):
                            time.sleep(0.25)
                            v = _clipboard_read(self.driver)
                            if v.strip():
                                self._check_conversation()
                                return record_read(self.reply_diagnostics, "clipboard", v, dom)
                finally:
                    if saved:
                        _clipboard_write(saved)
        return record_read(self.reply_diagnostics, "dom", self._read_last_reply_dom(old_buttons, old_nodes))

    def _read_last_reply_dom(self, old_buttons: int, old_nodes: int) -> str:
        """画面の回答本文を読む。selectors.response で見つからなければ、最後の「応答のコピー」ボタンの
        祖先をたどって本文を含む要素を探す（セレクタが分からなくても読めるようにする）。"""
        if self.driver is None:
            raise BridgeError("回答取得時にブラウザがありません")
        nodes = self._controls("response")[old_nodes:]
        if nodes:
            return nodes[-1].get_attribute("innerText") or nodes[-1].text or ""
        buttons = self._controls("copy_button")
        if len(buttons) <= old_buttons:
            return ""
        try:
            text = self.driver.execute_script(
                """
                var el = arguments[0], copies = arguments[1];
                for (var i = 0; i < 12 && el; i++) {
                  el = el.parentElement;
                  if (!el) break;
                  if (el.querySelector('textarea,[contenteditable=true],[role=textbox]')) break;
                  if (copies.filter(b => el.contains(b)).length > 1) break;
                  // ボタン類（コピー・いいね等）を除いた本文
                  var clone = el.cloneNode(true);
                  clone.querySelectorAll('button, [role=toolbar], [role=button]').forEach(function (b) { b.remove(); });
                    var body = clone.innerText || '';
                    if (body.trim()) return body;
                }
                return '';
                """, buttons[-1], buttons)
            return text or ""
        except Exception:  # noqa: BLE001
            return ""

    def send(self, text: str) -> str:
        self._ensure_no_pending_reply()
        ok, reason = self._alive()
        if not ok:
            # 切れていたら起動し直し、呼び出し側（server）に会話の作り直しを頼む
            self._restart(reason)
            raise WorkerRestarted(f"{self.id}: ブラウザを再起動しました（{reason}）")
        try:
            return self._send(text)
        except BridgeError:
            raise
        except EditorMissing as e:
            # ブラウザは生きているが、入力欄が無い（別の画面になった・会話が消えた・案内が出ている）。
            # 呼び出し側（server）が、チャット画面を開き直して会話を作り直し、1 回だけやり直す
            raise ChatLost(f"{self.id}: 送ろうとしたら入力欄がありませんでした。{e}", code=e.kind) from e
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            if _is_disconnect(msg):
                self._restart(msg)
                raise WorkerRestarted(f"{self.id}: 操作中に接続が切れたためブラウザを再起動しました（{msg}）") from e
            raise BridgeError(f"{self.id}: 操作に失敗: {msg}（画面 {pagecheck.place(_safe_url(self.driver))}）") from e

    def _send(self, text: str) -> str:
        self._startup_home = False
        self._focus_chat_window()
        self._log(f"入力欄を探す url={pagecheck.place(_safe_url(self.driver))}")
        self._proposals.clear()
        self._ui["stop_button"] = "pending"
        editor = self._editor(30.0)
        self._check_conversation()
        address, handle = _safe_url(self.driver), self.driver.current_window_handle
        return self._submit_and_collect(editor, address, handle, text)

    def _submit_and_collect(self, editor, address, handle, text, mode=None):
        """同じ入力欄と全文を再確認し、一度だけ送信して新しい回答を待つ。"""
        from selenium.webdriver.common.keys import Keys

        if self._conversation_target and (address, handle) != self._conversation_target:
            self._unsafe("前回の回答を取得した会話から移動しています")
        self._conversation_target = (address, handle)
        try:
            with interactions:
                if mode is None:
                    self._check_target(editor, address, handle)
                    self._log(f"入力 {len(text)} 文字")
                    mode = self._type(editor, text)
                    time.sleep(0.3)
                before = len(self._controls("copy_button"))
                old_nodes = len(self._controls("response"))
                button = self._check_target(editor, address, handle, text)
                # クリック自体が失敗を返しても、ブラウザでは送信済みの可能性がある。
                pending = _PendingReply(address, handle, before, old_nodes, _question_digest(text), self._ui["editor"])
                self._awaiting_reply = True
                if button is not None:
                    button.click()
                    action = "送信ボタン"
                else:
                    editor.send_keys(Keys.ENTER)
                    action = "Enter"
            self._log(f"送信（入力方式 {mode}、{action}）。回答を待つ")
            return self._collect_reply(before, old_nodes)
        except Exception as exc:
            if not self._awaiting_reply:
                raise
            self._pending_reply = pending
            if (isinstance(exc, BridgeError) and not isinstance(exc, (ModelStalled, WorkerRestarted))
                    and exc.code not in ("sign_in_required", "not_chat_page")):
                exc.submitted = True
                raise
            failure = self._uncertain("送信操作後に接続または画面を確認できませんでした")
            failure.submitted = True
            raise failure from exc
        finally:
            self._awaiting_reply = False

    def _ensure_no_pending_reply(self) -> None:
        if self._pending_reply is not None:
            raise self._uncertain("前の質問の送信結果が未確認です")

    def discard_pending_reply(self) -> None:
        """会話を明示的に閉じたとき、未確認の送信との対応を解除する。"""
        if self._pending_reply is not None:
            self._pending_reply = None
            # 次の割り当てや終了時にも、送信結果が分からない会話を自動削除しない。
            self.chat_turns = 0

    def recover_reply(self) -> str | None:
        """直前の送信に一致する完成済みの回答を一度だけ読む。再入力・再送信・ページ移動はしない。"""
        pending = self._pending_reply
        if not pending or not self.driver or not self._conversation_target or self._awaiting_reply:
            return None
        if self._conversation_target[1] != pending.handle:
            return None
        self._awaiting_reply = True
        try:
            self._check_conversation()
            address, _ = self._conversation_target
            if address != pending.address:
                path = urlsplit(address).path.rstrip("/").split("/")
                if (not _new_conversation_url(pending.address, address, self.cfg.chat_url)
                        or len(path) != 4 or path[1:3] != ["chat", "conversation"]):
                    return None
            self._check_chat_notice()
            if self._controls("stop_button") or self._ui["stop_button"] == "ambiguous":
                return None
            buttons, rows = self._controls("copy_button"), self._controls("response")
            copies = len(buttons) - pending.before
            bodies = len(rows) - pending.old_nodes
            if (copies, bodies) not in ((1, 1), (1, 0), (0, 1)):
                return None
            question = self.driver.execute_script(
                _REPLY_QUESTION_JS, rows[-1] if bodies else None, buttons[-1] if copies else None)
            if not question or _question_digest(question) != pending.question:
                return None
            reply = self._read_last_reply_dom(pending.before, pending.old_nodes)
            if not reply.strip() or any(phrase and phrase in reply for phrase in self.cfg.error_phrases):
                return None
            if buttons != self._controls("copy_button") or rows != self._controls("response"):
                return None
            if self._controls("stop_button") or self._ui["stop_button"] == "ambiguous":
                return None
            self._check_chat_notice()
            self._check_conversation()
            if self._conversation_target != (address, pending.handle):
                return None
        except Exception:  # 画面の変更・本人確認中・接続切れのときも、ブラウザを起動し直さない。
            return None
        finally:
            self._awaiting_reply = False
        self._pending_reply = None
        self.turns += 1
        self.chat_turns += 1
        self._ui["editor"] = pending.editor_source
        self._ui.pop("retry_at", None)
        self.error = ""
        return record_read(self.reply_diagnostics, "recovered_dom", reply)

    def _collect_reply(self, before: int, old_nodes: int) -> str:
        t0 = time.monotonic()
        self._wait_done(before, old_nodes, self.cfg.reply_timeout_sec)
        time.sleep(1.0)
        for _ in range(12):
            new_copy = len(self._controls("copy_button")) > before
            new_body = len(self._controls("response")) > old_nodes
            if new_copy or new_body:
                break
            time.sleep(0.25)
        self._check_conversation()
        reply = self._read_last_reply(before, old_nodes) or ""
        self._check_conversation()
        if not reply.strip():
            self._check_chat_notice()
            raise self._uncertain("回答を読み取れませんでした（コピーボタン/DOM とも空）")
        self._log(f"回答 {len(reply)} 文字（{time.monotonic() - t0:.0f} 秒）")
        for phrase in self.cfg.error_phrases:
            if phrase and phrase in reply:
                self._check_chat_notice()
                raise self._uncertain(f"Copilot が制限・障害を返しました（{phrase}）")
        self.turns += 1
        self.chat_turns += 1
        verified = ["editor", "stop_button"]
        if new_copy:
            verified.append("copy_button")
        if new_body:
            verified.append("response")
        self._remember(verified)
        self.error = ""
        return reply


_DISCONNECT_MARKS = ("not connected to devtools", "disconnected", "invalid session id",
                     "no such window", "target window already closed", "chrome not reachable",
                     "session deleted", "target frame detached")


def _is_disconnect(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in _DISCONNECT_MARKS)


def _same_text(actual: str, expected: str, *, paragraphs: bool = False) -> bool:
    """段落を読み取れる場合は改行コード以外の差を認めない。"""
    if paragraphs:
        return bool(expected.strip()) and actual == expected.replace("\r\n", "\n").replace("\r", "\n")
    return bool(expected.strip()) and actual.split() == expected.split()


def _new_conversation_url(address: str, here: str, chat_url: str) -> bool:
    """初回の送信でホームから会話固有の URL に移る場合だけを許す。"""
    if not pagecheck.on_chat_host(address, chat_url) or not pagecheck.on_chat_host(here, chat_url):
        return False
    old, new = urlsplit(address), urlsplit(here)
    return (old.path.lower().rstrip("/") in ("/home", "/chat")
            and new.path.lower().rstrip("/").startswith("/chat/"))


def _same_page(a: str, b: str) -> bool:
    """2 つのアドレスが同じ画面を指すか（末尾の / と # 以降は見ない）。"""
    clean = lambda url: str(url or "").split("#", 1)[0].rstrip("/")  # noqa: E731
    return clean(a) == clean(b)


def _safe_url(driver) -> str:
    try:
        return driver.current_url if driver is not None else "-"
    except Exception:  # noqa: BLE001
        return "?"


# ---------------------------------------------------------------- クリップボード

def _clipboard_write(value: str) -> bool:
    try:
        import pyperclip

        pyperclip.copy(value)
        return True
    except Exception:  # noqa: BLE001
        return False


def _clipboard_read(driver=None) -> str:
    try:
        import pyperclip

        v = pyperclip.paste()
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    # navigator.clipboard.readText() は使わない: 自動操作中は権限待ちで戻らないことがある
    # （模擬ページで再現。script timeout も効かず固まった）。
    # tkinter も使わない: 作業担当はスレッドで動くため、メインスレッド以外からの Tk() は固まる。
    # pyperclip が無ければ空を返し、呼び出し側が DOM から本文を読む
    return ""

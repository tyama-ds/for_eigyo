"""Selenium で Edge の M365 Copilot チャットを操作する作業担当。

実運用で動作確認済みの操作（jupyter-local-llm の m365_user_script.py）を土台に、
複数ウインドウで並列に使えるように次を変えている。

- ウインドウごとに別のユーザープロファイル（``--user-data-dir``）で Edge を起動する
  （同じプロファイルは同時に 1 つの Edge しか使えないため）。社内 SSO が通ればログインは自動
- 入力はクリップボードを使わず CDP の ``Input.insertText`` で入れる（長文でも速く、前面に出す必要が無い）
- 回答のコピーは ``clipboard_lock`` で全ウインドウ横断の順番待ちにし、取り違えを防ぐ
- 背後のウインドウが省電力で遅くならないよう起動オプションを付ける

セレクタは config の ``selectors`` で差し替えられる（UI 改定への対応はそこだけ）。
"""

from __future__ import annotations

import time

from . import pagecheck
from .pool import BridgeError, ChatLost, ModelStalled, Worker, WorkerPool, WorkerRestarted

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

# 設定の入力欄も代わりの入力欄も無いときに、画面の中から「入力欄らしい要素」を 1 つ選ぶ。
# 文字を打てる要素（textarea / contenteditable / role=textbox）を、部品の内側（開いた shadow DOM）まで探し、
# 検索欄・メニュー・案内（ダイアログ）・見出し部分の中のものと、小さすぎるもの・見えないものを除く。
# 残りから、幅が広い・画面の下の方にある・名前に「メッセージ」などを含むものを選ぶ。本文は読まない
_GUESS_EDITOR_JS = r"""
var want = /メッセージ|質問|入力|Copilot|message|ask|prompt|chat/i;
function editable(e) {
  if (!e.getAttribute) return false;
  if (e.tagName === 'TEXTAREA') return !e.readOnly && !e.disabled;
  if (e.tagName === 'INPUT') return false;
  var ce = e.getAttribute('contenteditable');
  if (ce === '' || ce === 'true' || ce === 'plaintext-only') return true;
  return e.getAttribute('role') === 'textbox' && e.getAttribute('aria-readonly') !== 'true'
      && e.getAttribute('aria-disabled') !== 'true';
}
function walk(root, out, depth) {
  var all = root.querySelectorAll('*');
  for (var i = 0; i < all.length && out.length < 200; i++) {
    var e = all[i];
    if (editable(e)) out.push(e);
    if (e.shadowRoot && depth < 6) walk(e.shadowRoot, out, depth + 1);
  }
}
function outside(e) {
  // 検索欄・メニュー・案内・見出し部分の中か（部品の境界 shadow DOM をまたいで親をたどる）
  for (var n = e; n; n = n.parentNode || n.host) {
    if (n.nodeType !== 1) continue;
    var role = n.getAttribute('role') || '', tag = n.tagName;
    if (role === 'search' || role === 'dialog' || role === 'alertdialog' || role === 'menu' || role === 'navigation'
        || tag === 'NAV' || tag === 'HEADER') return true;
  }
  return false;
}
var found = [];
walk(document, found, 0);
var best = null, bestScore = -1;
for (var i = 0; i < found.length; i++) {
  var e = found[i], r = e.getBoundingClientRect();
  if (r.width < 40 || r.height < 8) continue;
  var style = window.getComputedStyle(e);
  if (style.visibility === 'hidden' || style.display === 'none') continue;
  if (outside(e)) continue;
  var p = e.parentElement, nested = false;
  for (; p; p = p.parentElement) { if (editable(p)) { nested = true; break; } }
  if (nested) continue;   // 入力欄の中の入力欄は、外側を使う
  var label = [e.getAttribute('aria-label'), e.getAttribute('placeholder'), e.getAttribute('data-placeholder'),
               e.getAttribute('aria-placeholder'), e.id].join(' ');
  var score = r.width + Math.max(0, r.top) + (want.test(label) ? 2000 : 0);
  if (score > bestScore) { best = e; bestScore = score; }
}
if (!best) return null;
return {element: best, tag: best.tagName.toLowerCase(), id: best.id || '', role: best.getAttribute('role') || '',
        label: (best.getAttribute('aria-label') || best.getAttribute('placeholder') || '').slice(0, 30)};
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
        self.sel = cfg.selectors

    # ---------------------------------------------------------------- 起動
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
            self.driver.set_window_rect(x, y, self.cfg.window_width, self.cfg.window_height)
        except Exception:  # noqa: BLE001  位置調整は失敗しても構わない
            pass
        self.new_chat(timeout=self.cfg.login_timeout_sec)

    def close(self) -> None:
        if self.driver is not None:
            try:
                if self.cfg.delete_chat_on_close and self.chat_turns > 0:
                    try:
                        self.delete_current_chat()
                    except Exception:  # noqa: BLE001
                        pass
                self.driver.quit()
            except Exception:  # noqa: BLE001
                pass
            finally:
                self.driver = None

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
        """入力欄を探す。メイン文書に無ければ iframe の中も順に探し、見つかった枠に切り替えたまま返す。

        設定の入力欄（selectors.editor）がしばらく見つからず、画面が Copilot のチャット画面なら、代わりの
        入力欄（editor_fallbacks）も探す。Copilot の画面の作りが変わっても、設定を直すまで動かせるようにする。
        時間切れのときは、いまの画面が何か（サインイン画面・別の画面・作りが変わった）を調べて知らせる。
        """
        from selenium.webdriver.common.by import By

        started = time.monotonic()
        deadline = started + timeout
        noticed = started
        last_err = "見つからない"
        while True:
            try:
                self.driver.switch_to.default_content()
                on_chat = pagecheck.on_chat_host(_safe_url(self.driver), self.cfg.chat_url)
                fallback = (time.monotonic() - started >= FALLBACK_AFTER_SEC
                            and bool(self.cfg.editor_fallbacks or self.cfg.editor_guess))
                el = self._find_editor_here(fallback) if on_chat else None
                if el is not None:
                    return el
                frames = self.driver.find_elements(By.CSS_SELECTOR, "iframe") if on_chat else []
                for i, fr in enumerate(frames):
                    try:
                        self.driver.switch_to.default_content()
                        self.driver.switch_to.frame(fr)
                        # Selenium の current_url は枠の外を指す。埋め込まれた認証画面は対象外。
                        frame_url = self.driver.execute_script("return window.location.href")
                        if not pagecheck.on_chat_host(frame_url, self.cfg.chat_url):
                            continue
                        el = self._find_editor_here(fallback)
                        if el is not None:
                            if not getattr(self, "_in_frame_logged", False):
                                self._log(f"入力欄は iframe[{i}] の中にあります（枠に切り替えて操作）")
                                self._in_frame_logged = True
                            return el
                    except Exception as e:  # noqa: BLE001
                        last_err = str(e).splitlines()[0] if str(e) else type(e).__name__
                        if _is_disconnect(last_err):
                            raise
                self.driver.switch_to.default_content()
                # 認証後に元のタブを残したまま、別タブに入力欄が現れることがある。
                self._focus_chat_window(check_editor=True, fallback=fallback)
            except Exception as e:  # noqa: BLE001
                last_err = str(e).splitlines()[0] if str(e) else type(e).__name__
                if _is_disconnect(last_err):
                    raise
            now = time.monotonic()
            if now > deadline:
                what, text = self._page_state()
                raise EditorMissing(f"{text}（{timeout:.0f} 秒待ちました）", what)
            if now - noticed >= WAIT_NOTICE_SEC:
                noticed = now
                self._log(f"入力欄を待っています（残り {max(0, deadline - now):.0f} 秒）: {self._page_state()[1]}")
            time.sleep(1.0)

    def _find_editor_here(self, fallback: bool = False):
        """いまの枠で、入力欄を 1 つ返す（無ければ None）。fallback なら、代わりの入力欄も順に探す。"""
        from selenium.webdriver.common.by import By

        selectors = [self.sel["editor"]]
        if fallback:
            selectors += [str(x) for x in (self.cfg.editor_fallbacks or []) if x and x != self.sel["editor"]]
        for index, selector in enumerate(selectors):
            try:
                found = self.driver.find_elements(By.CSS_SELECTOR, selector)
            except Exception as e:  # noqa: BLE001
                if index == 0 or _is_disconnect(str(e)):
                    raise
                continue   # 代わりのセレクタの書き方が悪いだけなら、次を試す
            for el in found:
                try:
                    if el.is_displayed() and el.is_enabled():
                        self._note_editor(selector, index > 0)
                        return el
                except Exception:  # noqa: BLE001
                    continue
        return self._guess_editor_here() if fallback and self.cfg.editor_guess else None

    def _guess_editor_here(self):
        """セレクタでは見つからないとき、いまの枠の中から入力欄らしい要素を 1 つ選ぶ（無ければ None）。"""
        try:
            got = self.driver.execute_script(_GUESS_EDITOR_JS)
        except Exception as e:  # noqa: BLE001
            if _is_disconnect(str(e)):
                raise
            return None
        el = got.get("element") if isinstance(got, dict) else None
        if el is None:
            return None
        try:
            if not (el.is_displayed() and el.is_enabled()):
                return None
        except Exception:  # noqa: BLE001
            return None
        ident = str(got.get("id") or "")
        # 回答の読み取りで入力欄を除くのに使うセレクタ。id が無ければ、設定の値のまま（合わなくても害は無い）
        selector = f"[id='{ident}']" if ident and "'" not in ident and "\\" not in ident else self.sel["editor"]
        self._note_editor(selector, True, shown=pagecheck.candidate_label(got))
        return el

    def _note_editor(self, selector: str, fallback: bool, shown: str = "") -> None:
        if fallback and (not self._fallback_used or selector != self.editor_selector):
            self._log(f"設定の入力欄 {self.sel['editor']} が見つからないため、代わりに "
                      + (f"入力欄らしい要素 {shown} を探して使います。" if shown else f"{selector} を使います。")
                      + "Copilot の画面の作りが変わった可能性があります。config.json の selectors.editor を、"
                        "いまの入力欄に合わせて直してください")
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

    def _navigate_chat(self, url: str) -> None:
        handles = self.driver.window_handles
        self._other_windows = set(handles) - {self.driver.current_window_handle} if len(handles) > 1 else set()
        self.driver.get(url)
        self._focus_chat_window()

    def _focus_chat_window(self, *, check_editor=False, fallback=False) -> None:
        """タブ/ウインドウが複数あれば Copilot のタブへ切り替える（SSO 経由で増えることがある）。"""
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

    def delete_current_chat(self) -> tuple[bool, str]:
        """今の会話を Copilot の履歴から削除する（画面操作。セレクタは config.selectors で調整）。

        手順: 会話一覧の行（chat_item）にホバー → 行の中の「…」（chat_menu_button、行に対する相対 XPath）
        → メニューの「削除」（delete_menu_item）→ 確認ダイアログの「削除」（confirm_delete、出なければ省略）。

        会話一覧には、同じアカウントの会話が全部並ぶ（人が自分で使っている会話も含む）。行が「いま開いている
        会話」だと確かめられたときだけ削除し、確かめられなければ何も消さない。途中で止めたときは、開いた
        メニューを閉じてから戻る。
        """
        if self.driver is None or self.chat_turns == 0:
            return False, "削除する会話がない"
        from selenium.webdriver.common.action_chains import ActionChains
        from selenium.webdriver.common.by import By

        opened = False
        try:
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

    def current_model_label(self) -> str:
        """モデル選択ボタンの aria-label「<今のモデル>、モデル セレクター」から今のモデル名を読む（無ければ空）。"""
        try:
            self.driver.switch_to.default_content()
            btn = self._find(self.sel.get("model_button", ""), 2.0) if self.sel.get("model_button") else None
            if btn is None:
                return ""
            label = (btn.get_attribute("aria-label") or "").strip()
            for sep in ("、", ",", "，"):
                if sep in label:
                    return label.split(sep, 1)[0].strip()
            return label
        except Exception:  # noqa: BLE001
            return ""

    def select_model(self, label: str) -> tuple[bool, str]:
        """画面のモデル切り替えで label を選ぶ（selectors.model_button / model_item）。
        すでにそのモデルなら何もしない。項目は完全一致 → 部分一致の順に探す。"""
        if not label:
            return True, ""
        try:
            now = self.current_model_label()
            if now and now == label:
                self.current_model = label
                return True, ""
            self.driver.switch_to.default_content()
            btn = self._find(self.sel.get("model_button", ""), 5.0) if self.sel.get("model_button") else None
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
        self.chat_turns = 0
        self._navigate_chat(self.cfg.chat_url)
        try:
            self._editor(timeout or 60.0)
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0] if str(e) else type(e).__name__
            raise BridgeError(f"{self.id}: 入力欄が見つかりません。{msg}",
                              code=getattr(e, "kind", "") or "editor_missing") from e
        # 読み込み直後にページが自分でタブを開き直すことがあるので、少し待ってもう一度 Copilot のタブへ寄せる
        time.sleep(2.0)
        self._focus_chat_window()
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
        try:
            url = self.driver.current_url if self.driver is not None else ""
        except Exception:  # noqa: BLE001
            return None
        if not pagecheck.on_chat_host(url, self.cfg.chat_url) or _same_page(url, self.cfg.chat_url) or self.chat_turns == 0:
            return None
        return url

    def open_chat(self, address: str) -> bool:
        """前の会話を開き直す。アドレスがそのまま開き、これまでの回答が画面に出ていれば、続きを送れる。"""
        ok, _ = self._alive()
        if not ok or not pagecheck.on_chat_host(address, self.cfg.chat_url) or _same_page(address, self.cfg.chat_url):
            return False
        try:
            self._navigate_chat(address)
            self._editor(60.0)
            time.sleep(2.0)
            self._focus_chat_window()
            deadline = time.monotonic() + 15.0
            while time.monotonic() < deadline and self._count(self.sel["copy_button"]) == 0:
                time.sleep(0.5)
            here = self.driver.current_url
            shown = self._count(self.sel["copy_button"])
        except Exception as e:  # noqa: BLE001
            self._log(f"前の会話を開けませんでした: {e}")
            return False
        if not _same_page(here, address) or shown == 0:
            self._log(f"前の会話を開き直せませんでした（別の画面になった／回答が出ていない）url={pagecheck.place(here)} 回答 {shown} 件")
            return False
        self.chat_turns = max(1, shown)
        self._log(f"前の会話を開き直しました（回答 {shown} 件）url={pagecheck.place(here)}")
        return True

    # 入力方式。社内 Edge では DevTools 関連のポリシーで CDP（Input.insertText）が接続切れを招くことが
    # あるため、既定（auto）は CDP を使わない: js → paste → keys の順
    INPUT_ORDER = {"auto": ["js", "paste", "keys"], "js": ["js"], "paste": ["paste"], "keys": ["keys"],
                   "cdp": ["cdp", "js", "paste", "keys"]}

    def _type(self, editor, text: str) -> str:
        """入力欄に本文を入れる。成功した方式名を返す。"""
        editor.click()
        errors = []
        for mode in self.INPUT_ORDER.get(self.cfg.input_mode, self.INPUT_ORDER["auto"]):
            try:
                getattr(self, f"_type_{mode}")(editor, text)
                ok, why = self._editor_text_ok(editor, text)
                if not ok:
                    errors.append(f"{mode}: {why}")
                    self._log(f"入力方式 {mode} は不可（{why}）→ 次の方式を試します")
                    self._clear_editor(editor)
                    continue
                return mode
            except Exception as e:  # noqa: BLE001
                msg = str(e).splitlines()[0] if str(e) else type(e).__name__
                if _is_disconnect(msg):
                    raise
                errors.append(f"{mode}: {msg}")
        raise BridgeError(f"{self.id}: 入力欄に文字を入れられません（{' / '.join(errors)}）")

    def _editor_text(self, editor) -> str | None:
        try:
            return self.driver.execute_script(
                "var e=arguments[0]; return (e.innerText||e.textContent||e.value||'');", editor)
        except Exception:  # noqa: BLE001
            return None

    def _editor_text_ok(self, editor, text: str) -> tuple[bool, str]:
        """入力欄に本文が入ったか。日本語などが ? に化けていないかも確かめる（send_keys で起きることがある）。"""
        got = self._editor_text(editor)
        if got is None:
            return True, ""  # 確認できなければ入ったものとして進む
        if not got.strip():
            return False, "入力欄が空のまま"
        sample = [ch for ch in text if ord(ch) > 127][:8]
        if sample and not any(ch in got for ch in sample):
            return False, "日本語などが入力欄に入っていない（? に化けた可能性）"
        return True, ""

    def _clear_editor(self, editor) -> None:
        from selenium.webdriver.common.keys import Keys

        try:
            editor.click()
            editor.send_keys(Keys.CONTROL, "a")
            editor.send_keys(Keys.BACKSPACE)
        except Exception:  # noqa: BLE001
            pass

    def _type_js(self, editor, text: str) -> None:
        """execCommand('insertText'): contenteditable に対して beforeinput/input を発生させる標準の経路。"""
        ok = self.driver.execute_script(
            "var e=arguments[0], t=arguments[1]; e.focus();"
            "try{return document.execCommand('insertText', false, t);}catch(err){return false;}",
            editor, text)
        if not ok:
            raise RuntimeError("execCommand が false")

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

    def _count(self, selector: str) -> int:
        from selenium.webdriver.common.by import By

        return len(self.driver.find_elements(By.CSS_SELECTOR, selector))

    def _wait_done(self, copy_count_before: int, timeout: float) -> None:
        """停止ボタンが「出た→消えた」になるまで待つ。出ないまま新しいコピーボタンが増えたら完了扱い。"""
        from selenium.common.exceptions import StaleElementReferenceException
        from selenium.webdriver.common.by import By

        start = time.monotonic()
        saw_stop = False
        start_limit = float(self.cfg.start_timeout_sec or 0)
        while True:
            elapsed = time.monotonic() - start
            if elapsed > timeout:
                raise ModelStalled(f"{self.id}: {timeout:.0f} 秒以内に回答が終わりませんでした")
            if start_limit and not saw_stop and elapsed > start_limit:
                raise ModelStalled(f"{self.id}: {start_limit:.0f} 秒たっても生成が始まりません（モデルが詰まった可能性）")
            try:
                visible = [e for e in self.driver.find_elements(By.CSS_SELECTOR, self.sel["stop_button"])
                           if e.is_displayed()]
                if visible:
                    saw_stop = True
                elif saw_stop:
                    return
                elif self._count(self.sel["copy_button"]) > copy_count_before:
                    # 停止ボタンを見ずにコピーボタンが増えた（短い回答で見逃した等）。
                    # 送った自分の発言分で増えただけの可能性があるので、少し待って停止ボタンが
                    # 出ていないことを再確認してから完了とみなす
                    time.sleep(2.0)
                    if not any(e.is_displayed() for e in
                               self.driver.find_elements(By.CSS_SELECTOR, self.sel["stop_button"])):
                        return
                    saw_stop = True
            except StaleElementReferenceException:
                pass
            time.sleep(0.5)

    def _read_last_reply(self, old_buttons: int, old_nodes: int) -> str:
        """最後の回答本文を取る。コピーボタン（Markdown が保たれる）→ だめなら DOM の文字。"""
        from selenium.webdriver.common.by import By

        if self.driver is None:
            raise BridgeError("回答取得時にブラウザがありません")
        mode = self.cfg.read_mode
        if mode in ("dom", "auto"):
            # 画面の回答要素から直接読む（クリップボードを使わない）。auto は要素が見つかったときだけ
            text = self._read_last_reply_dom(old_buttons, old_nodes)
            if text or mode == "dom":
                return text
        buttons = self.driver.find_elements(By.CSS_SELECTOR, self.sel["copy_button"])[old_buttons:]
        if buttons:
            with self.clipboard_lock:
                # 利用者のクリップボード（文字列）を退避し、読み終えたら戻す
                saved = _clipboard_read(self.driver)
                if not _clipboard_write("") or _clipboard_read(self.driver):
                    # Never mistake existing clipboard text for a fresh model answer.
                    return self._read_last_reply_dom(old_buttons, old_nodes)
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
                            if v:
                                return v
                finally:
                    if saved:
                        _clipboard_write(saved)
        return self._read_last_reply_dom(old_buttons, old_nodes)

    def _read_last_reply_dom(self, old_buttons: int, old_nodes: int) -> str:
        """画面の回答本文を読む。selectors.response で見つからなければ、最後の「応答のコピー」ボタンの
        祖先をたどって本文を含む要素を探す（セレクタが分からなくても読めるようにする）。"""
        from selenium.webdriver.common.by import By

        if self.driver is None:
            raise BridgeError("回答取得時にブラウザがありません")
        nodes = self.driver.find_elements(By.CSS_SELECTOR, self.sel["response"])[old_nodes:]
        if nodes:
            return nodes[-1].get_attribute("innerText") or nodes[-1].text or ""
        buttons = self.driver.find_elements(By.CSS_SELECTOR, self.sel["copy_button"])[old_buttons:]
        if not buttons:
            return ""
        try:
            text = self.driver.execute_script(
                """
                var el = arguments[0], editorSel = arguments[1], copySel = arguments[2];
                var editor = document.querySelector(editorSel);
                var best = '';
                for (var i = 0; i < 12 && el; i++) {
                  el = el.parentElement;
                  if (!el) break;
                  if (editor && el.contains(editor)) break;              // 入力欄まで含む大きさは行き過ぎ
                  if (el.querySelectorAll(copySel).length > 1) break;    // 他の回答まで含んだら行き過ぎ
                  // ボタン類（コピー・いいね等）を除いた本文
                  var clone = el.cloneNode(true);
                  clone.querySelectorAll('button, [role=toolbar], [role=button]').forEach(function (b) { b.remove(); });
                  var body = (clone.innerText || '').trim();
                  if (body.length > 0) best = body;                      // 広げられる限り広げた入れ物の本文
                }
                return best;
                """, buttons[-1], self.editor_selector, self.sel["copy_button"])
            return text or ""
        except Exception:  # noqa: BLE001
            return ""

    def send(self, text: str) -> str:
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
        from selenium.webdriver.common.keys import Keys

        self._focus_chat_window()
        self._log(f"入力欄を探す url={pagecheck.place(_safe_url(self.driver))}")
        editor = self._editor(30.0)
        self._log(f"入力 {len(text)} 文字")
        mode = self._type(editor, text)
        time.sleep(0.3)
        # 再描画で参照が古くなることがあるので、送信前に入力欄を取り直す
        try:
            editor = self._find_editor_here(self._fallback_used) or editor
        except Exception:  # noqa: BLE001
            pass
        # Capture both channels immediately before Enter. A stop button disappearing
        # does not imply that the new answer or its copy control is mounted yet.
        before = self._count(self.sel["copy_button"])
        old_nodes = self._count(self.sel["response"])
        editor.send_keys(Keys.ENTER)
        self._log(f"送信（入力方式 {mode}）。回答を待つ")
        t0 = time.monotonic()
        self._wait_done(before, self.cfg.reply_timeout_sec)
        time.sleep(1.0)
        for _ in range(12):
            if (self._count(self.sel["copy_button"]) > before
                    or self._count(self.sel["response"]) > old_nodes):
                break
            time.sleep(0.25)
        reply = (self._read_last_reply(before, old_nodes) or "").strip()
        self._log(f"回答 {len(reply)} 文字（{time.monotonic() - t0:.0f} 秒）")
        self.turns += 1
        self.chat_turns += 1
        if not reply:
            raise ModelStalled(f"{self.id}: 回答を読み取れませんでした（コピーボタン/DOM とも空）")
        for phrase in self.cfg.error_phrases:
            if phrase and phrase in reply:
                self.error = phrase
                raise ModelStalled(f"{self.id}: Copilot が制限・障害を返しました（{phrase}）")
        self.error = ""
        return reply


_DISCONNECT_MARKS = ("not connected to devtools", "disconnected", "invalid session id",
                     "no such window", "target window already closed", "chrome not reachable",
                     "session deleted", "target frame detached")


def _is_disconnect(msg: str) -> bool:
    m = msg.lower()
    return any(k in m for k in _DISCONNECT_MARKS)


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

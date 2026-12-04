"""M365 Copilot リサーチツール（Researcher）を Edge で操作する、実機向けの操作部品。

v0.9.3 までの ``ResearcherSession`` は、ユーザースクリプトの操作をそのまま章ごとに繰り返していた。
実機では動かなかったため、同じリポジトリの copilot-bridge（実機の Windows + Edge + M365 Copilot で
作業の完遂まで確認済み）が実機で踏んだ不具合と対処を、ここにまとめて取り込む。

実機で起きること（copilot-bridge の記録）→ v0.9.3 の動き → ここでの対処:

- 応答のコピー後、JS の ``navigator.clipboard.readText`` が権限待ちで戻らない／スレッドから
  tkinter を呼ぶと固まる → pyperclip が無いと JS → tkinter を順に試して固まる
  → pyperclip → 画面の文字（DOM）の 2 段。tkinter はメインスレッドのときだけ
- コピーしても前の章の文字がクリップボードに残っている → そのまま読む
  → 読む前に空にし、新しい文字が入るまで待つ。利用者の文字は戻す
- ``send_keys`` で日本語が ``?`` に化ける・長文が遅い → 章の指示を ``send_keys`` で送る
  → ``execCommand('insertText')`` → 貼り付け → ``send_keys`` の順。入ったか確かめる
- 入力欄が iframe の中・id が変わる → 最上位の文書で id だけを探す
  → 全タブ × 最上位と iframe × 既定の id → 代わりのセレクタ → 入力欄らしい要素
- Edge が自動更新され msedgedriver と版がずれる → 起動失敗の例外だけ
  → 版を表示してずれを警告。起動に失敗したら Selenium Manager で取り直す
- 「エージェント一覧の 1 番目」を押す絶対 XPath が別のエージェントを開く → 人の確認で補うだけ
  → チャット画面（copilot-bridge の入口）で「リサーチツール」と書かれた項目を探して押す
- 完了を ■ だけで見ると、■ の見逃し・再読み込みの後に永久に待つ → ■ の出現→消失だけ
  → ■ の消失、または新しいコピーボタンが増えて ■ が出ていない、のどちらかで完了
- 接続が切れる（not connected to DevTools） → 例外の文だけ
  → 切れたと分かる文にし、次の章は Edge を開き直す
- どこで止まったか分からない → 例外の文だけ
  → 画面の状態（サインイン画面か等）を文にし、画面の写真と記録を保存する
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from selenium import webdriver
from selenium.common.exceptions import StaleElementReferenceException
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys

from . import m365_user_script as us

# copilot-bridge が実機で使っている入口（Copilot のチャット画面。サイドバーにリサーチツールがある）
CHAT_URL = "https://m365.cloud.microsoft/chat/?auth=2"
# サイドバー・エージェント一覧のリサーチツールの表示名（日本語 UI / 英語 UI）
RESEARCHER_LABELS = ("リサーチツール", "Researcher")
# 既定の入力欄（#m365-chat-editor-target-element）が無いときの代わり
# （チャット画面のホストでだけ使う）
EDITOR_FALLBACKS = (
    "[role='textbox'][contenteditable='true']",
    "[contenteditable='true'][aria-multiline='true']",
    "textarea:not([readonly]):not([disabled])",
)
DEBUG_DIR = Path.home() / ".llmlab" / "copilot_debug"

_DISCONNECT_MARKS = ("not connected to devtools", "disconnected", "invalid session id",
                     "no such window", "target window already closed", "chrome not reachable",
                     "session deleted", "target frame detached")

AskHumanFn = Callable[[str], bool]   # 案内文を見せ「準備完了」なら True、中止なら False
LogFn = Callable[[str], None]


class CopilotStepError(RuntimeError):
    """どの段階で止まったか（step）と、いまの画面の説明・記録の保存先を持つ失敗。"""

    def __init__(self, step: str, message: str, debug_path: str = ""):
        self.step, self.debug_path = step, debug_path
        super().__init__(f"[{step}] {message}" + (f"（記録: {debug_path}）" if debug_path else ""))


class Cancelled(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 画面の中で動かす JS（本文は読まない。copilot-bridge の実機対応をそのまま使う）
# ---------------------------------------------------------------------------

_PAGE_FACTS_JS = """
var out = {title: (document.title || '').slice(0, 80), candidates: [], dialogs: [],
           frames: document.querySelectorAll('iframe').length};
var seen = document.querySelectorAll(
  "[contenteditable='true'],[contenteditable=''],[role='textbox'],textarea");
for (var i = 0; i < seen.length && out.candidates.length < 5; i++) {
  var e = seen[i], r = e.getBoundingClientRect();
  if (!r.width || !r.height) continue;
  out.candidates.push({tag: e.tagName.toLowerCase(), id: e.id || '',
                       role: e.getAttribute('role') || '',
                       label: (e.getAttribute('aria-label') || e.getAttribute('placeholder') || '')
                         .slice(0, 30)});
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

# 入力欄らしい要素を 1 つ選ぶ（文字を打てる要素のうち、検索欄・メニュー・案内・見出しの中を除き、
# 幅が広い・下の方・名前に「メッセージ」等を含むもの。shadow DOM の内側も探す）
_GUESS_EDITOR_JS = r"""
var want = /メッセージ|質問|入力|Copilot|リサーチ|message|ask|prompt|chat/i;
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
  for (var n = e; n; n = n.parentNode || n.host) {
    if (n.nodeType !== 1) continue;
    var role = n.getAttribute('role') || '', tag = n.tagName;
    if (role === 'search' || role === 'dialog' || role === 'alertdialog' || role === 'menu'
        || role === 'navigation' || tag === 'NAV' || tag === 'HEADER') return true;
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
  if (nested) continue;
  var label = [e.getAttribute('aria-label'), e.getAttribute('placeholder'),
               e.getAttribute('data-placeholder'), e.getAttribute('aria-placeholder'),
               e.id].join(' ');
  var score = r.width + Math.max(0, r.top) + (want.test(label) ? 2000 : 0);
  if (score > bestScore) { best = e; bestScore = score; }
}
if (!best) return null;
return {element: best, tag: best.tagName.toLowerCase(), id: best.id || '',
        role: best.getAttribute('role') || '',
        label: (best.getAttribute('aria-label') || best.getAttribute('placeholder') || '')
          .slice(0, 30)};
"""

# 押せる要素のうち、表示名（文字・aria-label・title）がリサーチツールのものを探す。
# 回答の本文の中（「リサーチツールでは…」という文）や入力欄の中は除き、表示名の短いものを選ぶ
_FIND_AGENT_JS = r"""
var re = new RegExp(arguments[0], 'i');
var sel = "button,a,[role=button],[role=link],[role=menuitem],[role=menuitemradio],[role=option],"
        + "[role=tab],[role=treeitem]";
function vis(e) {
  var r = e.getBoundingClientRect();
  if (!r.width || !r.height) return false;
  var s = window.getComputedStyle(e);
  return s.visibility !== 'hidden' && s.display !== 'none';
}
function excluded(e) {
  for (var n = e; n; n = n.parentElement) {
    if (n.isContentEditable) return true;
    var role = n.getAttribute && (n.getAttribute('role') || '');
    if (role === 'log' || role === 'article') return true;
    var tid = n.getAttribute && (n.getAttribute('data-testid') || '');
    if (/message|response|answer/i.test(tid)) return true;
  }
  return false;
}
var all = document.querySelectorAll(sel), best = null, bestLen = 1e9, names = [];
for (var i = 0; i < all.length; i++) {
  var e = all[i];
  if (!vis(e) || excluded(e)) continue;
  var text = (e.innerText || '').replace(/\s+/g, ' ').trim();
  var label = ((e.getAttribute('aria-label') || '') + ' ' + (e.getAttribute('title') || '')).trim();
  if (!re.test(text) && !re.test(label)) continue;
  var len = (text || label).length;
  if (len > 60) continue;   // 長い文（説明文・カード）は項目ではない
  names.push((text || label).slice(0, 40));
  if (len < bestLen) { best = e; bestLen = len; }
}
return {element: best, names: names.slice(0, 5)};
"""

# リサーチツールが選ばれているように見えるか（選択状態の項目・見出し・入力欄の案内文）
_AGENT_ACTIVE_JS = r"""
var re = new RegExp(arguments[0], 'i');
var marked = document.querySelectorAll(
  "[aria-current]:not([aria-current='false']),[aria-selected='true'],"
  + "[aria-pressed='true'],[aria-checked='true']");
for (var i = 0; i < marked.length; i++) {
  var m = marked[i];
  if (re.test(m.innerText || '') || re.test(m.getAttribute('aria-label') || '')) return 'selected';
}
var heads = document.querySelectorAll("h1,h2,h3,[role=heading]");
for (var j = 0; j < heads.length; j++) { if (re.test(heads[j].innerText || '')) return 'heading'; }
var eds = document.querySelectorAll("[contenteditable],[role=textbox],textarea");
for (var k = 0; k < eds.length; k++) {
  var d = eds[k];
  var t = [d.getAttribute('aria-label'), d.getAttribute('placeholder'),
           d.getAttribute('data-placeholder'), d.getAttribute('aria-placeholder')].join(' ');
  if (re.test(t)) return 'editor';
}
return '';
"""

# 最後のコピーボタンの祖先をたどり、コピーボタンをちょうど 1 つ含む範囲（＝回答 1 件）の本文を読む
_READ_REPLY_JS = r"""
var el = arguments[0], copySel = arguments[1];
var best = '';
for (var i = 0; i < 14 && el; i++) {
  el = el.parentElement;
  if (!el) break;
  // 入力欄まで含めば行き過ぎ・他の回答まで含めば行き過ぎ
  if (el.querySelector("[contenteditable='true'],[role='textbox'],textarea")) break;
  if (el.querySelectorAll(copySel).length > 1) break;
  var clone = el.cloneNode(true);
  clone.querySelectorAll('button, [role=toolbar], [role=button]')
    .forEach(function (b) { b.remove(); });
  var body = (clone.innerText || '').trim();
  if (body.length > 0) best = body;
}
return best;
"""


# ---------------------------------------------------------------------------
# ブラウザに触らない小道具
# ---------------------------------------------------------------------------

def place(url) -> str:
    """アドレスの「ホスト名/パス」（? 以降はアカウント名などを含むので出さない）。"""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return "-"
    if not parts.hostname:
        return str(url or "-").split("?", 1)[0][:80] or "-"
    return (parts.hostname + (parts.path or "/"))[:120]


def host(url) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


_SIGN_IN_HOSTS = ("login.microsoftonline.", "login.microsoft.", "login.live.", "login.windows.",
                  "account.activedirectory.", "device.login.", "sts.", "adfs.", "sso.")
_SIGN_IN_TITLES = ("サインイン", "sign in", "sign-in", "ログイン", "log in", "アカウントを選択",
                   "pick an account")


def is_sign_in(url, title="") -> bool:
    h = host(url)
    path = (urlsplit(str(url or "")).path or "").lower() if url else ""
    return (any(h.startswith(m) for m in _SIGN_IN_HOSTS)
            or any(m in path for m in ("/oauth2/", "/adfs/", "/saml2", "/kmsi"))
            or any(m in str(title or "").lower() for m in _SIGN_IN_TITLES))


def is_disconnect(err) -> bool:
    m = str(err).lower()
    return any(k in m for k in _DISCONNECT_MARKS)


def short(err) -> str:
    s = str(err).strip().splitlines()
    return s[0][:300] if s and s[0] else type(err).__name__


def describe_page(facts: dict, chat_hosts: tuple[str, ...]) -> str:
    """入力欄が無いときの「いまの画面」と次にすること（copilot-bridge の pagecheck と同じ）。"""
    url, title = facts.get("url", ""), facts.get("title", "")
    shown = place(url) + (f"、題名「{title[:60]}」" if title else "")
    if is_sign_in(url, title):
        return f"いまの画面はサインイン画面です（{shown}）。Edge でサインインしてください"
    if host(url) not in chat_hosts:
        return (f"いまの画面は Copilot のチャット画面ではありません（{shown}）。"
                "入口の URL（chat_url / researcher_url）を確かめてください")
    notes = [f"Copilot の画面（{shown}）に入力欄 #{us.EDITOR_ID} がありません"]
    if facts.get("dialogs"):
        shown_d = " / ".join(f"「{d}」" for d in facts["dialogs"])
        notes.append(f"案内（ダイアログ）が出ています: {shown_d}")
    cands = facts.get("candidates") or []
    if cands:
        notes.append("入力できそうな要素: " + "、".join(
            f"{c.get('tag')}{'#' + c['id'] if c.get('id') else ''}"
            f"{'[role=' + c['role'] + ']' if c.get('role') else ''}" for c in cands)
            + "（画面の作りが変わった可能性。m365_user_script.EDITOR_ID を直してください）")
    else:
        frames = f"。枠 iframe が {facts['frames']} 個あります" if facts.get("frames") else ""
        notes.append("入力できる要素が見当たりません（読み込み中・利用できない旨の案内・"
                     "別の画面など）" + frames)
    return "。".join(notes)


# ---------------------------------------------------------------------------
# クリップボード（copilot-bridge と同じく、固まる方法は使わない）
# ---------------------------------------------------------------------------

_clipboard_lock = threading.Lock()


def has_pyperclip() -> bool:
    try:
        import pyperclip  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def clipboard_read() -> str:
    """pyperclip → （メインスレッドのときだけ）tkinter。JS の navigator.clipboard は使わない。"""
    try:
        import pyperclip

        v = pyperclip.paste()
        if v:
            return v
    except Exception:  # noqa: BLE001
        pass
    if threading.current_thread() is threading.main_thread():
        try:
            import tkinter

            r = tkinter.Tk()
            r.withdraw()
            try:
                return r.clipboard_get() or ""
            finally:
                r.destroy()
        except Exception:  # noqa: BLE001
            pass
    return ""


def clipboard_write(value: str) -> bool:
    try:
        import pyperclip

        pyperclip.copy(value)
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Edge の起動
# ---------------------------------------------------------------------------

def launch_edge(driver_path: str | None, log: LogFn = print):
    """原文と同じ素の起動（driver_path の msedgedriver）→ だめなら Selenium Manager に版の合う
    msedgedriver を取らせる。起動したら Edge と msedgedriver の版を表示し、ずれていれば警告する。"""
    import os

    from selenium.webdriver.edge.service import Service as EdgeService

    tried = []
    attempts = []
    if driver_path and os.path.exists(driver_path):
        attempts.append(("driver_path", lambda: webdriver.Edge(service=EdgeService(driver_path))))
    else:
        tried.append(f"driver_path: ファイルがありません（{driver_path}）")
    attempts.append(("Selenium Manager", lambda: webdriver.Edge()))
    driver = None
    for name, start in attempts:
        try:
            driver = start()
            if name != "driver_path":
                log(f"Edge を {name} で起動しました（msedgedriver は Edge の版に合わせて自動取得）")
            break
        except Exception as e:  # noqa: BLE001
            tried.append(f"{name}: {short(e)}")
            log(f"Edge の起動に失敗（{name}）: {short(e)}")
    if driver is None:
        hint = ""
        if any("version" in t.lower() for t in tried):
            hint = ("。Edge と msedgedriver の版が違います。Edge の「設定 → Microsoft Edge"
                    " について」の版と同じ msedgedriver を "
                    "https://developer.microsoft.com/microsoft-edge/tools/webdriver/ "
                    "から取得してください")
        raise CopilotStepError("起動", "Edge を起動できません: " + " / ".join(tried) + hint)
    try:
        caps = driver.capabilities or {}
        browser = str(caps.get("browserVersion") or "?")
        info = caps.get("msedge") or caps.get("chrome") or {}
        drv = str(info.get("msedgedriverVersion") or info.get("chromedriverVersion") or "?")
        drv = drv.split(" ")[0]
        log(f"Edge {browser} / msedgedriver {drv}")
        if "?" not in (browser, drv) and browser.split(".")[0] != drv.split(".")[0]:
            log("警告: Edge と msedgedriver の大版が違います。途中で接続が切れる原因になります")
    except Exception:  # noqa: BLE001
        pass
    return driver


# ---------------------------------------------------------------------------
# セッション
# ---------------------------------------------------------------------------

_SELECT_MESSAGE = (
    "Edge でリサーチツールを開いてください。\n"
    "① サインインを求められたら完了する\n"
    "② 左のエージェント一覧から「リサーチツール」を選ぶ"
    "（自動で開いていれば、リサーチツールになっているか確認するだけで OK）\n"
    "③ チャットの入力欄が表示されたら「準備完了」を押す"
)
_RETRY_MESSAGE = (
    "リサーチツールの入力欄が見つかりませんでした。\n"
    "{state}\n"
    "Edge の画面がリサーチツールのチャット（入力欄がある画面）になっているか確認して、"
    "もう一度「準備完了」を押してください。"
)


class ResearcherSession:
    """同じ Edge・同じリサーチツールのチャットで、章を続けて調べるセッション。

    agent_select（リサーチツールの選び方）:
      "assist" : 自動で「リサーチツール」を押した後、人に確認してもらう（既定）
      "manual" : 自動では押さず、人がリサーチツールを選ぶ
      "auto"   : 自動のみ（人に聞かない）
    entry（自動で開くときの入口）:
      "chat"   : Copilot のチャット画面（chat_url。copilot-bridge で実機確認済み）を開き、
                 「リサーチツール」と書かれた項目を探して押す（既定）
      "office" : 原文どおり office.com を開き、メニュー → 絶対 XPath の入口を押す
    researcher_url を指定すると、そのページを直接開く（リサーチツールを開いた状態のアドレス）。
    """

    def __init__(self, driver_path: str | None = None, total_timeout_sec: float | None = None,
                 agent_select: str = "assist", researcher_url: str = "",
                 ask_human: AskHumanFn | None = None, log: LogFn | None = None,
                 length_timeout_sec: float = 50, chat_url: str = CHAT_URL, entry: str = "chat",
                 login_timeout_sec: float = 300, should_cancel: Callable[[], bool] | None = None,
                 debug_dir: str | Path | None = None):
        self.driver_path = driver_path
        self.total_timeout_sec = total_timeout_sec
        self.agent_select = (agent_select or "assist").lower()
        self.researcher_url = (researcher_url or "").strip()
        self.chat_url = (chat_url or CHAT_URL).strip()
        self.entry = (entry or "chat").lower()
        self.ask_human = ask_human
        self._log_fn = log or (lambda msg: None)
        self.length_timeout_sec = float(length_timeout_sec)
        self.login_timeout_sec = float(login_timeout_sec)
        self.editor_timeout_sec = 15.0       # 「準備完了」後に入力欄を探す秒数
        self.first_editor_wait_sec = 30.0    # 人に聞く前に、入力欄（＝サインイン済み）を待つ秒数
        self.start_notice_sec = 120.0        # 送信後、生成が始まらないまま経ったら知らせる秒数
        # これより長い回答は「確認の質問」ではなく調査結果とみなす
        self.report_min_chars = 1500
        self.should_cancel = should_cancel or (lambda: False)
        self.debug_dir = Path(debug_dir) if debug_dir else DEBUG_DIR
        self.driver = None
        self.history: list[str] = []         # 記録（失敗時に保存する）
        self.read_via = ""                   # 最後の回答をどう読んだか（clipboard / dom）
        self.editor_where = ""               # 入力欄を見つけた場所（main / iframe[i] / 代わり）

    # ---- 記録 ----------------------------------------------------------------

    def log(self, msg: str) -> None:
        self.history.append(f"{datetime.now():%H:%M:%S} {msg}")
        self._log_fn(msg)

    def _check_cancel(self) -> None:
        if self.should_cancel():
            raise Cancelled("中止されました")

    def _chat_hosts(self) -> tuple[str, ...]:
        hosts = {host(self.chat_url), host(self.researcher_url), "m365.cloud.microsoft",
                 "copilot.cloud.microsoft", "www.office.com", "m365.cloud.microsoft.com"}
        return tuple(h for h in hosts if h)

    # ---- 開く（起動 → 入口 → リサーチツール） ------------------------------------

    def open(self) -> None:
        self.log("Edge を起動します")
        self.driver = launch_edge(self.driver_path, self.log)
        if self.researcher_url:
            self.log(f"指定の URL でリサーチツールを開きます（{place(self.researcher_url)}）")
            self.driver.get(self.researcher_url)
        elif self.entry == "office":
            self.log(f"office.com を開きます（原文の入口 {place(us.LOGIN_URL)}）")
            self.driver.get(us.LOGIN_URL)
        else:
            self.log(f"Copilot のチャット画面を開きます（{place(self.chat_url)}）")
            self.driver.get(self.chat_url)
        time.sleep(1)

        auto_note = ""
        if not self.researcher_url and self.agent_select in ("assist", "auto"):
            auto_note = self._auto_select()
        if self.agent_select in ("assist", "manual"):
            self._confirm_by_human(auto_note)
        elif not self._locate_editor(self.editor_timeout_sec):
            raise self._fail("入力欄", self._page_state_text()
                             + "（agent_select を 'assist' にすると人が選び直せます）")

    def _auto_select(self) -> str:
        """自動でリサーチツールを開く。人への案内に添える一言を返す。"""
        if self.entry == "office":
            try:
                self.log("リサーチツールを自動で開きます（原文の手順: メニュー → 入口）")
                us._open_researcher_auto(self.driver)
                return "原文の手順で入口を押しました。"
            except Exception as e:  # noqa: BLE001
                if self.agent_select == "auto":
                    raise self._fail("リサーチツールの選択",
                                     f"原文の手順で開けません: {short(e)}") from e
                self.log(f"原文の手順で開けませんでした（{type(e).__name__}）")
                return "自動では開けませんでした。"
        # チャット画面: まず入力欄（＝サインイン済みでチャット画面が出た）を待つ
        wait = self.login_timeout_sec if self.agent_select == "auto" else self.first_editor_wait_sec
        if not self._locate_editor(wait, notice=True):
            if self.agent_select == "auto":
                raise self._fail("チャット画面", self._page_state_text())
            self.log("チャット画面の入力欄が出ません（サインイン待ちの可能性）。人に任せます")
            return "チャット画面がまだ出ていません（サインインが必要かもしれません）。"
        ok, note = self.select_researcher()
        if not ok and self.agent_select == "auto":
            raise self._fail("リサーチツールの選択", note)
        return note

    def select_researcher(self) -> tuple[bool, str]:
        """画面から「リサーチツール」と書かれた項目を探して押す。(押せたか, 案内の一言)。"""
        self.driver.switch_to.default_content()
        pattern = "|".join(RESEARCHER_LABELS)
        got = self._js(_FIND_AGENT_JS, pattern)
        el = got.get("element") if isinstance(got, dict) else None
        if el is None:
            return False, ("「リサーチツール」と書かれた項目が画面に見当たりませんでした"
                           "（左のエージェント一覧が畳まれている・表示名が違う可能性）。")
        names = got.get("names") or []
        self.log(f"「{names[0] if names else 'リサーチツール'}」を押します"
                 + (f"（候補 {len(names)} 件）" if len(names) > 1 else ""))
        try:
            self._js("arguments[0].scrollIntoView({block:'center'});", el)
            el.click()
        except Exception as e:  # noqa: BLE001  手前に重なりがある等。JS で押す
            if is_disconnect(e):
                raise
            self._js("arguments[0].click();", el)
        time.sleep(3)
        active = self._js(_AGENT_ACTIVE_JS, pattern) or ""
        how = {"selected": "選択状態になっています", "heading": "見出しに出ています",
               "editor": "入力欄の案内に出ています"}.get(str(active),
                                                        "選択状態は確認できませんでした")
        self.log(f"リサーチツール: {how}")
        return True, f"自動で「リサーチツール」を押しました（{how}）。"

    def _confirm_by_human(self, auto_note: str = "") -> None:
        if self.ask_human is None:
            raise self._fail("リサーチツールの選択", "人に確認する手段がありません"
                             "（アプリの画面から実行するか、agent_select='auto' にしてください）")
        message = (auto_note + "\n" if auto_note else "") + _SELECT_MESSAGE
        for _ in range(3):
            self._check_cancel()
            self.log("リサーチツールの選択を待っています（アプリ画面の「準備完了」を押してください）")
            if not self.ask_human(message):
                raise Cancelled("リサーチツールの選択が中止されました")
            if self._locate_editor(self.editor_timeout_sec):
                self.log(f"リサーチツールの入力欄を確認しました（{self.editor_where}）")
                return
            message = _RETRY_MESSAGE.format(state=self._page_state_text())
        raise self._fail("リサーチツールの選択",
                         "入力欄が見つかりませんでした（3 回確認しました）。"
                         + self._page_state_text())

    # ---- 入力欄を探す ----------------------------------------------------------

    def _locate_editor(self, timeout: float, notice: bool = False):
        """全タブ × 最上位と iframe で入力欄を探す。見つかったタブ・枠に切り替えたまま返す。"""
        deadline = time.monotonic() + timeout
        noticed = time.monotonic()
        while True:
            self._check_cancel()
            el = self._editor_anywhere()
            if el is not None:
                return el
            now = time.monotonic()
            if now >= deadline:
                return None
            if notice and now - noticed >= 20:
                noticed = now
                self.log(f"入力欄を待っています（残り {deadline - now:.0f} 秒）: "
                         f"{self._page_state_text()}")
            time.sleep(1)

    def _editor_anywhere(self):
        driver = self.driver
        try:
            handles = list(driver.window_handles)
            current = driver.current_window_handle
        except Exception as e:  # noqa: BLE001
            if is_disconnect(e):
                raise self._fail("接続", f"Edge との接続が切れました（{short(e)}）") from e
            raise
        order = [current] + [h for h in handles if h != current]
        for handle in order:
            try:
                if handle != driver.current_window_handle:
                    driver.switch_to.window(handle)
                el = self._editor_in_window()
            except Exception as e:  # noqa: BLE001
                if is_disconnect(e):
                    raise self._fail("接続", f"Edge との接続が切れました（{short(e)}）") from e
                continue
            if el is not None:
                if handle != current:
                    self.log("入力欄のあるタブへ切り替えました")
                return el
        try:
            driver.switch_to.window(current)
        except Exception:  # noqa: BLE001
            pass
        return None

    def _editor_in_window(self):
        driver = self.driver
        driver.switch_to.default_content()
        on_chat = host(self._url()) in self._chat_hosts()
        el = self._editor_here(on_chat, "main")
        if el is not None:
            return el
        frames = driver.find_elements(By.CSS_SELECTOR, "iframe")
        for i, fr in enumerate(frames):
            try:
                driver.switch_to.default_content()
                driver.switch_to.frame(fr)
                el = self._editor_here(on_chat, f"iframe[{i}]")
                if el is not None:
                    return el
            except Exception as e:  # noqa: BLE001
                if is_disconnect(e):
                    raise
        driver.switch_to.default_content()
        return None

    def _editor_here(self, on_chat: bool, where: str):
        """いまの枠で入力欄を返す。既定の id →（チャット画面なら）代わり → 入力欄らしい要素。"""
        for el in self.driver.find_elements(By.ID, us.EDITOR_ID):
            if _shown(el):
                self.editor_where = where
                return el
        if not on_chat:   # サインイン画面などの入力欄に打ち込まない
            return None
        for sel in EDITOR_FALLBACKS:
            for el in self.driver.find_elements(By.CSS_SELECTOR, sel):
                if _shown(el):
                    self._note_fallback(where, sel)
                    return el
        got = self._js(_GUESS_EDITOR_JS)
        el = got.get("element") if isinstance(got, dict) else None
        if el is not None and _shown(el):
            self._note_fallback(where, f"{got.get('tag')}#{got.get('id')}" if got.get("id")
                                else str(got.get("tag")))
            return el
        return None

    def _note_fallback(self, where: str, what: str) -> None:
        label = f"{where}・代わりの入力欄 {what}"
        if self.editor_where != label:
            self.log(f"既定の入力欄 #{us.EDITOR_ID} が無いため、代わりに {what} を使います"
                     "（画面の作りが変わった可能性）")
        self.editor_where = label

    # ---- 1 章分 ---------------------------------------------------------------

    def research(self, prompt: str) -> str:
        if self.driver is None:
            self.open()
        self._check_alive()
        editor = self._locate_editor(self.editor_timeout_sec)
        if editor is None:
            raise self._fail("入力欄", self._page_state_text())
        # 同じチャットでは前の章のボタンも残るので、送信前の個数を控える（入力欄と同じ枠で数える）
        n_length_before = self._count(us.LENGTH_LOCATOR)
        n_copy_sent = self._count(us.COPY_BUTTON)

        self.log(f"プロンプトを送信します（{len(prompt)} 文字）")
        self._send_text(editor, prompt)

        # レポートの長さ「長い」（新しく出たボタンだけ）。原文と同じく 50 秒待つ
        clicked_length = self._click_new_length(n_length_before)

        # 選択肢が出ず、生成も終わって新しい回答が出ている: 長ければ調査結果（もう終わった）、
        # 短ければ確認の質問（go ahead で続行）
        finished = False
        if not clicked_length and not self._is_generating() \
                and self._count(us.COPY_BUTTON) > n_copy_sent:
            newest = self._newest_reply_dom()
            finished = len(newest) >= self.report_min_chars
            self.log(f"新しい回答が出ています（{len(newest)} 文字）→ "
                     + ("調査結果とみなします" if finished
                        else "確認の質問とみなし go ahead を送ります"))

        # 長さを選んだ、または（選択肢が出ず）生成も始まっていない＝確認待ち → おまかせで続行
        if not finished and (clicked_length or not self._is_generating()):
            editor = self._locate_editor(self.editor_timeout_sec)
            if editor is None:
                raise self._fail("go ahead", self._page_state_text())
            self.log("go ahead を送ります（おまかせで調査を開始）")
            self._send_text(editor, "go ahead")

        if not finished:
            n_copy = self._count(us.COPY_BUTTON)
            self.log("リサーチの完了を待っています（■ の消失、または新しい回答を待つ）")
            self._wait_reply(n_copy)
        text = self._read_newest_reply()
        if not text:
            raise self._fail("回答の読み取り",
                             "回答を読み取れませんでした（コピー・画面の文字とも空）")
        self.log(f"回答を受け取りました（{len(text)} 文字・{self.read_via}）")
        return text

    def _check_alive(self) -> None:
        try:
            self.driver.window_handles  # noqa: B018  生存確認
        except Exception as e:  # noqa: BLE001
            raise self._fail("接続", f"Edge との接続が切れています（{short(e)}）。"
                             "次の章で Edge を開き直します", dump=False) from e

    def _send_text(self, editor, text: str) -> None:
        mode = self._type(editor, text)
        time.sleep(0.3)
        # 再描画で参照が古くなることがあるので、送信前に取り直す
        editor = self._editor_anywhere() or editor
        editor.send_keys(Keys.ENTER)
        self.log(f"送信しました（入力方式 {mode}）")
        # 送れたか: 入力欄が空になる（送信できないと文字が残る）
        head = text.strip()[:20]
        for _ in range(10):
            time.sleep(0.3)
            left = self._editor_text(editor)
            if left is None or head not in left:
                return
        self.log("注意: 送信後も入力欄に文字が残っています（送信できていない可能性）")

    # 入力方式。社内 Edge では CDP（Input.insertText）が接続切れを招くことがあるので使わない
    INPUT_ORDER = ("js", "paste", "keys")

    def _type(self, editor, text: str) -> str:
        try:
            editor.click()
        except Exception as e:  # noqa: BLE001
            if is_disconnect(e):
                raise
        self._clear(editor)
        errors = []
        for mode in self.INPUT_ORDER:
            try:
                getattr(self, f"_type_{mode}")(editor, text)
            except Exception as e:  # noqa: BLE001
                if is_disconnect(e):
                    raise
                errors.append(f"{mode}: {short(e)}")
                continue
            ok, why = self._text_ok(editor, text)
            if ok:
                return mode
            errors.append(f"{mode}: {why}")
            self.log(f"入力方式 {mode} は不可（{why}）→ 次の方式を試します")
            self._clear(editor)
        raise self._fail("入力", "入力欄に文字を入れられません（" + " / ".join(errors) + "）")

    def _type_js(self, editor, text: str) -> None:
        ok = self._js("var e=arguments[0], t=arguments[1]; e.focus();"
                      "try{return document.execCommand('insertText', false, t);}"
                      "catch(err){return false;}", editor, text)
        if not ok:
            raise RuntimeError("execCommand が false")

    def _type_paste(self, editor, text: str) -> None:
        with _clipboard_lock:
            saved = clipboard_read()
            if not clipboard_write(text):
                raise RuntimeError("クリップボードに書けない（pyperclip なし）")
            try:
                editor.click()
                editor.send_keys(Keys.CONTROL, "v")
                time.sleep(0.5)
            finally:
                if saved:
                    clipboard_write(saved)

    def _type_keys(self, editor, text: str) -> None:
        for i, line in enumerate(text.split("\n")):
            if i:
                editor.send_keys(Keys.SHIFT, Keys.ENTER)
            if line:
                editor.send_keys(line)

    def _editor_text(self, editor) -> str | None:
        try:
            v = self._js("var e=arguments[0]; return (e.innerText||e.textContent||e.value||'');",
                         editor)
            return v if isinstance(v, str) else None
        except Exception:  # noqa: BLE001
            return None

    def _text_ok(self, editor, text: str) -> tuple[bool, str]:
        got = self._editor_text(editor)
        if got is None:
            return True, ""   # 確かめられなければ入ったものとして進む
        if not got.strip():
            return False, "入力欄が空のまま"
        sample = [ch for ch in text if ord(ch) > 127][:8]
        if sample and not any(ch in got for ch in sample):
            return False, "日本語などが入っていない（? に化けた可能性）"
        return True, ""

    def _clear(self, editor) -> None:
        try:
            if self._editor_text(editor):
                editor.send_keys(Keys.CONTROL, "a")
                editor.send_keys(Keys.BACKSPACE)
        except Exception as e:  # noqa: BLE001
            if is_disconnect(e):
                raise

    def _click_new_length(self, n_before: int) -> bool:
        deadline = time.monotonic() + self.length_timeout_sec
        while self._count(us.LENGTH_LOCATOR) <= n_before:
            self._check_cancel()
            if time.monotonic() >= deadline:
                self.log("長さの選択肢は出ませんでした")
                return False
            time.sleep(1)
        elem = self.driver.find_elements(*us.LENGTH_LOCATOR)[-1]
        self._js("arguments[0].scrollIntoView();", elem)
        time.sleep(5)
        # よくわからないけど、ここで再定義必要みたい。（原文のコメント）
        elem = self.driver.find_elements(*us.LENGTH_LOCATOR)[-1]
        try:
            elem.click()
        except Exception as e:  # noqa: BLE001
            if is_disconnect(e):
                raise
            self._js("arguments[0].click();", elem)
        self.log("レポートの長さ「長い」を選びました")
        return True

    def _wait_reply(self, copy_before: int) -> None:
        """■ が「出た→消えた」、または新しいコピーボタンが増えて ■ が出ていない、で完了。"""
        start = time.monotonic()
        saw_stop = False
        last_report = start
        while True:
            self._check_cancel()
            now = time.monotonic()
            elapsed = now - start
            if self.total_timeout_sec and elapsed > self.total_timeout_sec:
                raise self._fail("完了待ち", f"{self.total_timeout_sec:.0f} 秒たっても"
                                 "完了しません。" + self._buttons_text())
            try:
                generating = self._is_generating()
                if generating:
                    saw_stop = True
                elif saw_stop:
                    return
                elif self._count(us.COPY_BUTTON) > copy_before:
                    time.sleep(3)   # 短い回答で ■ を見逃した等。■ が出ていないことを確かめる
                    if not self._is_generating():
                        return
                    saw_stop = True
            except StaleElementReferenceException:
                pass
            except Exception as e:  # noqa: BLE001
                if is_disconnect(e):
                    raise self._fail("完了待ち", f"Edge との接続が切れました（{short(e)}）") from e
                raise
            if now - last_report >= 60:
                last_report = now
                state = "■ 生成中" if saw_stop else "生成の開始を待っています"
                if not saw_stop and elapsed >= self.start_notice_sec:
                    state += ("（2 分以上始まりません。Edge の画面で確認の質問が"
                              "出ていないか見てください）")
                self.log(f"調査中… 経過 {elapsed / 60:.0f} 分（{state}）")
            time.sleep(1)

    def _read_newest_reply(self) -> str:
        """いちばん新しいコピーボタン → クリップボード。だめなら画面の文字（DOM）。"""
        buttons = self.driver.find_elements(*us.COPY_BUTTON)
        if not buttons:
            return ""
        newest = buttons[-1]
        if has_pyperclip():
            with _clipboard_lock:
                saved = clipboard_read()
                clipboard_write("")   # 前の章の文字を読まないように空にしてから押す
                try:
                    self._js("arguments[0].scrollIntoView();", newest)
                    newest.click()
                    for _ in range(20):
                        time.sleep(0.25)
                        v = clipboard_read()
                        if v:
                            self.read_via = "clipboard"
                            return v.strip()
                except Exception as e:  # noqa: BLE001
                    if is_disconnect(e):
                        raise
                    self.log(f"コピーボタンを押せませんでした（{short(e)}）。画面の文字を読みます")
                finally:
                    if saved:
                        clipboard_write(saved)
        else:
            self.log("pyperclip が無いため、画面の文字を読みます"
                     "（`pip install pyperclip` で書式つきで取れます）")
        self.read_via = "dom"
        return self._newest_reply_dom(newest)

    def _newest_reply_dom(self, button=None) -> str:
        """いちばん新しい回答の本文を画面の文字から読む（コピーボタンの祖先をたどる）。"""
        if button is None:
            buttons = self.driver.find_elements(*us.COPY_BUTTON)
            if not buttons:
                return ""
            button = buttons[-1]
        return str(self._js(_READ_REPLY_JS, button, us.COPY_BUTTON[1]) or "").strip()

    # ---- 小道具 ---------------------------------------------------------------

    def _js(self, script: str, *args):
        try:
            return self.driver.execute_script(script, *args)
        except Exception as e:  # noqa: BLE001
            if is_disconnect(e):
                raise
            return None

    def _url(self) -> str:
        try:
            return self.driver.current_url
        except Exception:  # noqa: BLE001
            return ""

    def _count(self, locator) -> int:
        return len(self.driver.find_elements(*locator))

    def _is_generating(self) -> bool:
        try:
            return any(_shown(e) for e in self.driver.find_elements(*us.STOP_BUTTON))
        except StaleElementReferenceException:
            return True

    def page_facts(self) -> dict:
        facts: dict = {"url": self._url()}
        try:
            self.driver.switch_to.default_content()
            got = self._js(_PAGE_FACTS_JS)
            if isinstance(got, dict):
                facts.update(got)
            facts["tabs"] = len(self.driver.window_handles)
        except Exception:  # noqa: BLE001
            pass
        return facts

    def _page_state_text(self) -> str:
        if self.driver is None:
            return "Edge が起動していません"
        return describe_page(self.page_facts(), self._chat_hosts())

    def _buttons_text(self) -> str:
        try:
            return (f"画面の状態: ■ {'あり' if self._is_generating() else 'なし'}・"
                    f"コピーボタン {self._count(us.COPY_BUTTON)} 個・"
                    f"長さボタン {self._count(us.LENGTH_LOCATOR)} 個")
        except Exception:  # noqa: BLE001
            return ""

    def save_debug(self, step: str) -> str:
        """画面の写真・画面の状態・記録を保存し、保存先を返す（本文の HTML は保存しない）。"""
        if self.driver is None:
            return ""
        try:
            folder = self.debug_dir / f"{datetime.now():%Y%m%d-%H%M%S}"
            folder.mkdir(parents=True, exist_ok=True)
            try:
                self.driver.save_screenshot(str(folder / "screen.png"))
            except Exception:  # noqa: BLE001
                pass
            facts = self.page_facts()
            facts["url"] = place(facts.get("url"))
            facts["step"] = step
            facts["editor_where"] = self.editor_where
            (folder / "page.json").write_text(json.dumps(facts, ensure_ascii=False, indent=2),
                                              encoding="utf-8")
            (folder / "log.txt").write_text("\n".join(self.history), encoding="utf-8")
            return str(folder)
        except Exception:  # noqa: BLE001
            return ""

    def _fail(self, step: str, message: str, dump: bool = True) -> CopilotStepError:
        path = self.save_debug(step) if dump else ""
        self.log(f"失敗（{step}）: {message}")
        return CopilotStepError(step, message, path)

    def close(self) -> None:
        if self.driver is not None:
            try:
                self.driver.quit()
            except Exception:  # noqa: BLE001
                pass
            self.driver = None


def _shown(el) -> bool:
    try:
        return bool(el.is_displayed() and el.is_enabled())
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# 実機診断（どの段階で止まるかを 1 つずつ確かめる）
# ---------------------------------------------------------------------------

def diagnose(driver_path: str | None, *, chat_url: str = CHAT_URL, researcher_url: str = "",
             send_test: bool = True, select_researcher: bool = True, login_timeout_sec: float = 120,
             log: LogFn | None = None, keep_open: bool = False) -> dict:
    """起動 → チャット画面 → 入力欄 →（普通のチャットで）短い送受信 → リサーチツールの項目、
    を順に確かめる。

    リサーチツールには送信しない（時間がかかるため）。結果は段階ごとの ok / 説明と、記録の保存先。
    """
    steps: list[dict] = []
    s = ResearcherSession(driver_path=driver_path, chat_url=chat_url, researcher_url=researcher_url,
                          agent_select="auto", log=log, login_timeout_sec=login_timeout_sec)
    s.editor_timeout_sec = login_timeout_sec

    def step(name: str, ok: bool, detail: str) -> bool:
        steps.append({"step": name, "ok": ok, "detail": detail})
        s.log(f"{'OK' if ok else 'NG'} {name}: {detail}")
        return ok

    try:
        try:
            s.driver = launch_edge(driver_path, s.log)
            caps = s.driver.capabilities or {}
            step("Edge の起動", True, f"Edge {caps.get('browserVersion', '?')}")
        except Exception as e:  # noqa: BLE001
            step("Edge の起動", False, short(e))
            return {"ok": False, "steps": steps, "debug": "", "pyperclip": has_pyperclip()}
        url = researcher_url or chat_url
        s.driver.get(url)
        editor = s._locate_editor(login_timeout_sec, notice=True)
        if not step("チャット画面と入力欄", editor is not None,
                    f"入力欄あり（{s.editor_where}・{place(s._url())}）" if editor is not None
                    else s._page_state_text()):
            return {"ok": False, "steps": steps, "debug": s.save_debug("診断: 入力欄"),
                    "pyperclip": has_pyperclip()}
        if send_test and not researcher_url:
            try:
                n_copy = s._count(us.COPY_BUTTON)
                s._send_text(editor, "接続テストです。「OK」とだけ返してください。")
                s.total_timeout_sec = 180
                s._wait_reply(n_copy)
                reply = s._read_newest_reply()
                step("送信と回答の読み取り", bool(reply),
                     f"{s.read_via} で {len(reply)} 文字を読み取り: {reply[:40]}" if reply else
                     "回答を読み取れませんでした")
            except Exception as e:  # noqa: BLE001
                step("送信と回答の読み取り", False, short(e))
        if select_researcher and not researcher_url:
            ok, note = s.select_researcher()
            step("リサーチツールの項目", ok, note)
            if ok:
                ed = s._locate_editor(15)
                step("リサーチツールの入力欄", ed is not None,
                     f"入力欄あり（{s.editor_where}）" if ed is not None else s._page_state_text())
        all_ok = all(x["ok"] for x in steps)
        return {"ok": all_ok, "steps": steps, "debug": "" if all_ok else s.save_debug("診断"),
                "pyperclip": has_pyperclip()}
    finally:
        if not keep_open:
            s.close()

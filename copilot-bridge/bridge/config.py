"""設定。優先順位は 引数 > 環境変数（COPILOT_BRIDGE_*） > config.json > 既定値。"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

ENV_PREFIX = "COPILOT_BRIDGE_"
DEFAULT_CHAT_URL = "https://copilot.cloud.microsoft/home"
LEGACY_CHAT_URL = "https://m365.cloud.microsoft/chat/?auth=2"
LEGACY_EDITOR = "#m365-chat-editor-target-element"
LEGACY_DRIVER_PATH = r"C:\Driver\edgedriver_win32\msedgedriver.exe"

# 入力欄の代わりの候補。チャット画面と同じホストの画面でだけ使う（サインイン画面などでは探さない）
DEFAULT_EDITOR_FALLBACKS = [
    "[role='textbox'][contenteditable='true']",
    "[contenteditable='true'][aria-multiline='true']",
    "textarea:not([readonly]):not([disabled])",
]

# Copilot 画面の操作に使うセレクタ。UI 改定で変わったら config.json の "selectors" で上書きする。
DEFAULT_SELECTORS = {
    # 現行のホームと会話画面には id が無い。回答内のコードエディターは選ばない。
    "editor": f"{LEGACY_EDITOR}, [role='textbox'][contenteditable='true'][aria-label*='Copilot' i]",
    # 生成中に表示される停止ボタン（消えたら完了）
    "stop_button": "button[aria-label='生成を停止する']",
    # 回答のコピーボタン（最後のものが最新の回答）
    "copy_button": "button[aria-label='応答のコピー']",
    # コピーが使えないときに本文を直接読む要素（未確認。実機で確認して直す）
    "response": "[data-testid='chat-message-content'], [data-tid='chat-message-content']",
    # 会話の削除（先頭が // なら XPath、それ以外は CSS）。実機の DOM: 会話一覧の 1 行は Fluent の
    # SplitNavItem（class に SplitNavItem を含む div）、削除は role="menuitem" の div（class に MenuItem）
    # 今開いている会話の行（選択状態が付いたものだけ）。一覧には同じアカウントの会話が全部並ぶので、
    # 「無ければ先頭の行」にはしない。選択中だと確かめられない行は、プログラム側でも削除しない
    "chat_item": "//*[contains(@class,'SplitNavItem')][.//*[@aria-current] or @aria-current or @aria-selected='true' or contains(@class,'selected')]",
    # 行の中の「…」ボタン（行に対する相対 XPath。ホバーしてから押す）
    "chat_menu_button": ".//button[last()]",
    "delete_menu_item": "//*[@role='menuitem'][contains(., '削除') or contains(., 'Delete')]",
    # 確認ダイアログのボタン（出なければ省略）
    "confirm_delete": "//*[@role='dialog' or @role='alertdialog']//button[contains(., '削除') or contains(., 'Delete')]",
    # 会話一覧が畳まれているときに開くボタン（任意）
    # （「チャット」を含むボタンは「新しいチャット」にも合ってしまうので、対象にしない）
    "history_button": "//button[contains(@aria-label,'ナビゲーション') or contains(@aria-label,'履歴')]",
    # モデル切り替え（実機で確認済み）: ボタンの aria-label は「<今のモデル>、モデル セレクター」、選択肢は div[role=menuitem]。
    # 項目はまず名前の完全一致で探し（Sonnet5 と Sonnet5.5 の取り違え防止）、無ければ部分一致
    "model_button": "//button[contains(@aria-label,'モデル セレクター') or contains(@aria-label,'model selector')]",
    "model_item": "//*[@role='menuitem' or @role='menuitemradio' or @role='option'][normalize-space(.)='{label}']",
    "model_item_loose": "//*[@role='menuitem' or @role='menuitemradio' or @role='option'][contains(., '{label}')]",
}

# 回答にこれらが含まれていたら、その担当は制限や障害に当たったとみなす
DEFAULT_ERROR_PHRASES = [
    "上限に達しました",
    "しばらくしてからもう一度",
    "問題が発生しました",
    "You've reached the limit",
    "Something went wrong",
]


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8800
    model_name: str = "copilot"
    # API の model 名 → Copilot 画面のモデル表示名。例 {"gpt": "GPT-5", "opus": "Claude Opus", "sonnet": "Claude Sonnet"}。
    # 空なら切り替えない。会話を新しく作るときに選ぶ（selectors.model_button / model_item）
    models: dict = field(default_factory=dict)
    # edge: Selenium で Edge を操作 / fake: ブラウザ無し（テスト・開発用）
    backend: str = "edge"
    # 同時に開くウインドウ数（＝同時に進められる会話数）
    windows: int = 2
    # 既定の 0 では起動時の数を維持する。windows より大きい値を指定すると、
    # 空きがなくなったときだけ、その合計数までウインドウを増やす。
    max_windows: int = 0
    # 既設のドライバーが無ければ専用プロファイルのまま Selenium Manager で取得する
    driver_path: str = field(default_factory=lambda: LEGACY_DRIVER_PATH if Path(LEGACY_DRIVER_PATH).is_file() else "")
    # ウインドウごとの Edge プロファイル置き場（空なら %LOCALAPPDATA%\copilot-bridge\profiles）
    profile_dir: str = ""
    # Edge の起動方式。auto: separate（専用プロファイル）→ temp（プロファイル指定なし）→ bare（素の起動）
    # → manager（Selenium Manager が Edge の版に合う msedgedriver を取得）の順に試す
    profile_mode: str = "auto"
    # 文字入力の方式。auto: js（貼り付けイベントまたは insertText）→ paste（Ctrl+V）→ keys（1 行ずつ）。
    # cdp は DevTools プロトコルを使う。社内ポリシーで接続切れを招くことがあるため既定では使わない。
    input_mode: str = "auto"
    # 回答の読み取り方式。clipboard: コピーボタン→Windows のクリップボード（利用者のクリップボードは退避・復元）、
    # dom: 画面の回答要素（selectors.response）から直接読む（クリップボードを使わない）、
    # auto: dom で読めれば dom、だめなら clipboard
    read_mode: str = "clipboard"
    chat_url: str = DEFAULT_CHAT_URL
    # 起動後、入力欄が出るまで待つ上限（SSO が通らず手でログインする時間を含む）
    login_timeout_sec: float = 300.0
    # 1 回の回答を待つ上限
    reply_timeout_sec: float = 600.0
    # 送信後、生成開始を待つ上限（0 で無効）。Edge で送信状況が不明なら自動再送しない。
    start_timeout_sec: float = 90.0
    # モデルが詰まったときに切り替える順（API の model 名または画面の表示名）。例 ["opus", "gpt"]。
    # 切り替え可能な失敗だけに使う。送信状況が不明なときと候補が空のときは切り替えない。
    model_fallbacks: list = field(default_factory=list)
    # 詰まったモデルを使わない時間（秒）。その間の要求は最初から次のモデルへ回す
    model_cooldown_sec: float = 600.0
    # 冷却を挟んでもこの回数詰まり続けたら「その日の枠を使い切った」とみなし、日付が変わる（ローカル 0 時）か
    # サーバを再起動するまで切り替えたままにする。0 で無効（毎回 cooldown だけ）
    model_exhaust_after: int = 2
    # 空きウインドウを待つ上限
    acquire_timeout_sec: float = 900.0
    # 送信後に回答を確認できなかった会話（確認待ち）が、ウインドウを確保し続ける時間。
    # この間は、同じ要求の再試行で遅れて届いた回答を回収できる。過ぎたら、ウインドウをほかの会話が使え、
    # その会話自身の次の要求は、新しい Copilot 会話に履歴を送り直して続ける。0 = 無期限（0.1.9 以前の動作）
    pending_hold_sec: float = 120.0
    # 送信したのに回答が来ない（生成が始まらない・終わらない）／利用上限の表示が出たとき、その場で
    # 新しい Copilot 会話に履歴を送り直す回数。model_fallbacks があれば、次のモデルに切り替えて送る
    # （利用上限のときは、切り替え先があるときだけ）。同じ会話への再送はしない。0 = しない（エラーを返す）
    stall_retries: int = 1
    # 画面なしで Edge を動かす（--headless=new）。コピーボタンがクリップボードに届かないことがあるので
    # read_mode は dom（または auto）にする。初回のログインは画面ありで済ませておくと確実
    headless: bool = False
    # ウインドウを並べる位置（index 順に横へずらす）
    window_width: int = 900
    window_height: int = 900
    # 1 回の投稿に入れる上限文字数。これを超える送信は、切り詰めずに何通かに分けて送る
    # （最後の 1 通以外は「了解」とだけ答えてもらい、その返事は読み捨てる）。0 で分けない。
    # 既定は、実際に通ることを確かめてある長さ（2 万字）。もっと長く通る環境なら上げると往復が減る
    # （python tools\probe.py long --chars 40000 などで確かめる）
    max_message_chars: int = 20000
    # Copilot へ送るツール結果 1 件の上限文字数（超えたら中央を省略）。この中継の書式を使う呼び出し元だけに効く
    max_tool_result_chars: int = 40000
    # 会話を作り直して全履歴を送るときの上限文字数（決まり＋会話の合計。max_message_chars ごとに分けて送る）
    max_resend_chars: int = 160000
    # そのとき、決まり（規則・操作一覧・呼び出し元の指示）がどれだけ長くても、会話に確保する文字数。
    # 収まらないときは、最初の依頼と新しいほうのやり取りを残し、古いほうを発言の単位で省く
    min_history_chars: int = 30000
    # ツールがあるのに <tool_call> を出さず「自分で探して無かった」「ツールが使えない」等と答えたときの言い直し回数
    nudge_retries: int = 2
    # Copilot 自身の機能でファイルを作らせない（作られても依頼者の PC に届かない）。
    # true: 新しい会話の冒頭に注意を付け、回答に Copilot 側のファイル（sandbox: / /mnt/data へのリンク）が
    # あれば同じ会話でやり直させる（file_redo_retries 回まで）。false: 何もしない
    forbid_copilot_files: bool = True
    file_redo_retries: int = 1
    # Copilot へ送る規則文の言語（ja / en）。日本語で断られるときは en を試す
    prompt_lang: str = "ja"
    # 暖機: 新しい会話を始めるとき、決まり（規則・操作一覧・元の指示）だけを先に送って「了解」をもらい、
    # 会話はその次の発言で送る。1 通にまとめると最初の返事で操作の書式が出ないことがあるため。
    # client = 呼び出し元がヘッダ X-Bridge-Warmup: 1 で頼んだ要求だけ / always = いつも / off = しない。
    # 新しい会話ごとに Copilot との往復が 1 回増える
    warmup: str = "client"
    # 呼び出し元が自分の書式を持つとき（操作一覧を tools ではなく指示（system）の中に書いている）、
    # この中継の規則・書式・念押し・言い直しを付けず、呼び出し元の指示と会話だけをそのまま送り、回答もそのまま返す。
    # client = 呼び出し元がヘッダ X-Bridge-Format: own で頼んだ、tools の無い要求だけ / off = いつもこの中継の書式
    own_format: str = "client"
    # 送受信ログの保存先（相対なら copilot-bridge フォルダ基準。空なら保存しない）。
    # <log_dir>/YYYYMMDD.jsonl に全往復、<log_dir>/sessions/<日時>_<会話>.md に会話ごとの全文を残す
    log_dir: str = "logs"
    # ウインドウが別の会話に移っていたら、保存したアドレスで元の会話を開く。
    # 会話 ID があり、元の会話を復元できなければ送信を止める。delete_chat_on_close が有効なときは復元しない。
    restore_chats: bool = True
    # 続きの会話で、呼び出し元の指示が少しだけ変わったとき:
    # changes = 変わった行・項目だけを伝える（違いが多いときは全文）/ full = いつも指示の全文を送り直す
    instruction_updates: str = "changes"
    # 呼び出し元が「この作業の会話を閉じて」と頼んだとき（POST /v1/conversations/close）、Copilot 側の会話を
    # 画面操作で削除する。agent-workbench は、作業が終わった・止めたときに頼む（エラーで終わった作業は頼まない）。
    # false にすると、頼まれても削除せず、この中継の中の記録だけを片づける
    delete_chats_on_request: bool = True
    # 使い終えた Copilot の会話を画面操作で削除する（次の会話に移るとき・終了時）。
    # 削除メニューのセレクタ（selectors.chat_menu_button / delete_menu_item / confirm_delete）は要確認なので既定は無効
    delete_chat_on_close: bool = False
    selectors: dict = field(default_factory=lambda: dict(DEFAULT_SELECTORS))
    # 設定の入力欄（selectors.editor）が Copilot のチャット画面に無いときに、代わりに探す入力欄（CSS。上から順）。
    # Copilot の画面の作りが変わっても、selectors.editor を直すまで動かせるようにする。空にすると代わりを探さない
    editor_fallbacks: list = field(default_factory=lambda: list(DEFAULT_EDITOR_FALLBACKS))
    # 編集可能でチャット用と分かる要素を、開いた Shadow DOM も含めて探す。候補が複数なら送信しない。
    editor_guess: bool = True
    # 送受信が成立した画面に限り、安定した識別子をプロファイル置き場に保存する。
    selector_learning: bool = True
    error_phrases: list = field(default_factory=lambda: list(DEFAULT_ERROR_PHRASES))

    def resolved_profile_dir(self) -> Path:
        if self.profile_dir:
            return Path(self.profile_dir).expanduser()
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        return Path(base) / "copilot-bridge" / "profiles"

    def to_dict(self) -> dict:
        return asdict(self)


def _coerce(value: str, kind):
    if kind is bool:
        return value.lower() in ("1", "true", "yes", "on")
    if kind is int:
        return int(value)
    if kind is float:
        return float(value)
    if kind in (dict, list):
        return json.loads(value)
    return value


def load_config(path: str | os.PathLike | None = None, overrides: dict | None = None) -> Config:
    """config.json → 環境変数 → overrides の順に重ねて Config を作る。"""
    cfg = Config()
    data: dict = {}
    if path and Path(path).exists():
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        # 旧配布例を写した設定だけを読み込み時に移行する。ファイルは変更せず、環境変数・引数を優先。
        if data.get("chat_url") == LEGACY_CHAT_URL:
            data["chat_url"] = DEFAULT_CHAT_URL
        if data.get("driver_path") == LEGACY_DRIVER_PATH:
            data["driver_path"] = cfg.driver_path
        if (data.get("selectors") or {}).get("editor") == LEGACY_EDITOR:
            data["selectors"]["editor"] = DEFAULT_SELECTORS["editor"]
    for f in fields(Config):
        if f.name in data and data[f.name] is not None:
            v = data[f.name]
            if f.name == "selectors":
                v = {**DEFAULT_SELECTORS, **v}
            setattr(cfg, f.name, v)
        env = os.environ.get(ENV_PREFIX + f.name.upper())
        if env is not None:
            setattr(cfg, f.name, _coerce(env, f.type if isinstance(f.type, type) else type(getattr(cfg, f.name))))
    for k, v in (overrides or {}).items():
        if v is not None and hasattr(cfg, k):
            setattr(cfg, k, v)
    return cfg

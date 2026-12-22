"""入力欄が見つからないときに、いまの画面が何なのかを言葉にする（ブラウザに触らない部分）。

実機での様子: 「入力欄 #m365-chat-editor-target-element が見つかりません」とだけ出て、サインイン画面なのか、
Copilot の画面の作りが変わったのか、別の画面なのかが分からなかった。ここでは、画面のアドレス・題名・
入力できそうな要素の一覧から、原因と次にすることを 1 つの文にする。

アドレスは「ホスト名/パス」までしか出さない（サインイン画面のアドレスは ? 以降にアカウント名などを含む）。
"""

from __future__ import annotations

from urllib.parse import urlsplit

COPILOT_HOSTS = {"copilot.cloud.microsoft", "m365.cloud.microsoft"}

# サインイン画面のホスト名（先頭一致）。社内の認証基盤（ADFS など）は題名と道筋でも見分ける
SIGN_IN_HOSTS = ("login.microsoftonline.", "login.microsoft.", "login.live.", "login.windows.",
                 "account.activedirectory.", "device.login.", "sts.", "adfs.", "sso.")
SIGN_IN_PATHS = ("/oauth2/", "/adfs/", "/saml2", "/common/login", "/common/reprocess", "/kmsi")
SIGN_IN_TITLES = ("サインイン", "sign in", "sign-in", "ログイン", "log in", "アカウントを選択", "pick an account")


def place(url) -> str:
    """アドレスの「ホスト名/パス」。? と # 以降は出さない。読めなければ - 。"""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return "-"
    if not parts.hostname:
        return str(url or "-").split("?", 1)[0].split("#", 1)[0][:80] or "-"
    return (parts.hostname + (parts.path or "/"))[:120]


def host(url) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def on_chat_host(url, chat_url) -> bool:
    """設定先と同じオリジンか、Microsoft の新旧チャット画面間の転送かを調べる。"""
    try:
        here, chat = urlsplit(str(url or "")), urlsplit(str(chat_url or ""))
        if here.scheme != chat.scheme or here.username is not None or chat.username is not None:
            return False
        if chat.scheme == "file":  # tests_browser の模擬画面に限って同じファイルを許す
            return bool(chat.path) and (here.netloc, here.path) == (chat.netloc, chat.path)
        if not here.hostname or chat.scheme not in ("https", "http") or is_sign_in(url):
            return False
        if chat.hostname in COPILOT_HOSTS:
            path = here.path.lower().rstrip("/")
            configured = here.hostname == chat.hostname and path == chat.path.lower().rstrip("/")
            return (here.hostname in COPILOT_HOSTS and chat.scheme == "https"
                    and here.port in (None, 443) and chat.port in (None, 443)
                    and (configured or path in ("/home", "/chat") or path.startswith("/chat/")))
        default_port = 443 if chat.scheme == "https" else 80
        here_port = here.port if here.port is not None else default_port
        chat_port = chat.port if chat.port is not None else default_port
        return here.hostname == chat.hostname and here_port == chat_port
    except ValueError:
        return False


def is_sign_in(url, title="") -> bool:
    here = host(url)
    try:
        path = (urlsplit(str(url or "")).path or "").lower()
    except ValueError:
        path = ""
    if any(here.startswith(mark) for mark in SIGN_IN_HOSTS):
        return True
    if any(mark in path for mark in SIGN_IN_PATHS):
        return True
    lowered = str(title or "").lower()
    return any(mark in lowered for mark in SIGN_IN_TITLES)


def kind(*, url, title, chat_url, candidates=()) -> str:
    """入力欄が無い画面の種類。呼び出し元（agent-workbench）には、文ではなくこの短い語で理由を伝える。

    sign_in_required: サインイン画面 / not_chat_page: Copilot のチャット画面ではない /
    editor_missing: チャット画面だが入力欄が無い（作りが変わった・案内が出ている・読み込み中）
    """
    if is_sign_in(url, title) and not (on_chat_host(url, chat_url) and candidates):
        return "sign_in_required"
    if not on_chat_host(url, chat_url):
        return "not_chat_page"
    return "editor_missing"


def candidate_label(item: dict) -> str:
    """入力できそうな要素を、selectors.editor に書ける形に近い短い表記にする。"""
    tag = str(item.get("tag") or "?")[:20]
    ident = str(item.get("id") or "")[:60]
    role = str(item.get("role") or "")[:20]
    label = " ".join(str(item.get("label") or "").split())[:30]
    text = tag + (f"#{ident}" if ident else "") + (f"[role={role}]" if role else "")
    return text + (f"（{label}）" if label else "")


def describe(*, url, title, chat_url, selector, worker="", candidates=(), dialogs=(), frames=0) -> str:
    """入力欄が見つからない理由と、次にすることを 1 つの文にする。"""
    where = place(url)
    name = " ".join(str(title or "").split())[:60]
    shown = f"{where}" + (f"、題名「{name}」" if name else "")
    window = f"（{worker}）" if worker else ""
    what = kind(url=url, title=title, chat_url=chat_url, candidates=candidates)
    if what == "sign_in_required":
        return (f"いまの画面はサインイン画面です（{shown}）。開いている Edge のウインドウ{window}でサインインしてから、"
                "もう一度実行してください。サインインは、ウインドウごとに 1 回ずつ必要です")
    if what == "not_chat_page":
        return (f"いまの画面は Copilot のチャット画面ではありません（{shown}）。Edge のウインドウ{window}を確かめ、"
                "アドレスが違うなら config.json の chat_url を直してください")
    notes = []
    labels = [" ".join(str(d or "").split())[:40] for d in dialogs if str(d or "").strip()][:2]
    if labels:
        notes.append("画面に案内（ダイアログ）が出ています: " + " / ".join(f"「{d}」" for d in labels))
    found = [candidate_label(c) for c in candidates if isinstance(c, dict)][:5]
    if found:
        notes.append("入力できそうな要素: " + "、".join(found)
                     + "。Copilot の画面の作りが変わった可能性があります。config.json の selectors.editor に、"
                       "この要素（例: #要素の id）を指定してください")
    else:
        notes.append("入力できる要素が 1 つも見当たりません（読み込み中・利用できない旨の案内・別の画面など）。"
                     f"Edge のウインドウ{window}を見て確かめてください" + (f"（枠 iframe {int(frames)} 個）" if frames else ""))
    return f"Copilot の画面（{shown}）に入力欄 {selector} がありません。" + "。".join(notes)

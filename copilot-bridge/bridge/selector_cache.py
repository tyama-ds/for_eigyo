"""動作を確認できたセレクタの保存。読み出した候補は利用時にもう一度画面で確かめる。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

_LOCK = threading.Lock()  # 同じファイルを使う複数の担当で、読み込みから置き換えまでを直列化する
_ROLES = {"editor", "copy_button", "stop_button", "response", "model_button"}
_SELECTOR = re.compile(
    r'(?:input|textarea|div|span|button|article|section)'
    r'\[(?:(?:data-testid|data-tid|id|data-automation-id)="[A-Za-z0-9_-]{1,80}"|data-lexical-editor="true")\]'
)


def _origin(url: str) -> str:
    """パス、クエリ、アカウント情報を保存しない。模擬画面のローカルファイルは個別に扱う。"""
    if not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url)
        if parts.scheme == "file" and not parts.netloc and parts.path.startswith("/"):
            return "file:sha256:" + hashlib.sha256(parts.path.encode("utf-8")).hexdigest()
        if parts.scheme not in ("http", "https") or parts.username is not None:
            return ""
        host, port = parts.hostname, parts.port
        if not host or not re.fullmatch(r"[a-z0-9.:-]+", host):
            return ""
        if ":" in host:
            host = f"[{host}]"
        default = 443 if parts.scheme == "https" else 80
        suffix = "" if port in (None, default) else f":{port}"
        return f"{parts.scheme}://{host}{suffix}"
    except ValueError:
        return ""


def _valid(selectors: dict) -> dict[str, str]:
    if not isinstance(selectors, dict):
        return {}
    return {key: value for key, value in selectors.items()
            if key in _ROLES and isinstance(value, str) and _SELECTOR.fullmatch(value)}


def _load(path: Path) -> dict[str, dict[str, str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, RecursionError):
        return {}
    if not isinstance(data, dict):
        return {}
    clean = {}
    for key, group in data.items():
        if not key or not (re.fullmatch(r"file:sha256:[a-f0-9]{64}", key) or key == _origin(key)):
            continue
        selectors = _valid(group)
        if selectors:
            clean[key] = selectors
    return clean


class SelectorCache:
    """保存先が None なら学習を無効にする。保存できなくても会話を続けられる。"""

    def __init__(self, path: Path | None):
        self.path = path

    def get(self, url: str, role: str) -> str:
        origin = _origin(url)
        if self.path is None or not origin or role not in _ROLES:
            return ""
        with _LOCK:
            try:
                return _load(self.path).get(origin, {}).get(role, "")
            except OSError:
                return ""

    def remember(self, url: str, selectors: dict[str, str]) -> bool:
        if self.path is None:
            return True
        origin, updates = _origin(url), _valid(selectors)
        if not origin or not updates:
            return False
        with _LOCK:
            temp = None
            try:
                data = _load(self.path)
                current = data.setdefault(origin, {})
                if all(current.get(k) == v for k, v in updates.items()):
                    return True
                current.update(updates)
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as f:
                    temp = f.name
                    json.dump(data, f, indent=2, sort_keys=True)
                os.replace(temp, self.path)  # Windows では一時ファイルを閉じてから置き換える
                return True
            except (OSError, ValueError):
                if temp is not None:
                    with suppress(OSError):
                        os.unlink(temp)
                return False

"""会話の割り当て前に、同じ要求の再送をプロセス内でまとめる。"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Callable

from .pool import BridgeError


# 匿名の要求は回答を共有しない。再実行で二重送信や画面の再起動を招く失敗だけ保護する。
_PROTECTED = frozenset({
    "reply_unconfirmed", "submission_uncertain", "security_check_required", "usage_limit",
    "unsafe_editor", "edge_start_failed", "ambiguous_control",
})


@dataclass
class _Request:
    digest: bytes
    done: threading.Event = field(default_factory=threading.Event)
    expires: float = float("inf")
    result: dict | None = None
    error: tuple[str, str] | None = None
    recheck: bool = False

    def replay(self) -> dict:
        self.done.wait()
        if self.error:
            code, message = self.error
            raise BridgeError(message, code=code)
        if self.result is None:
            raise BridgeError("先の要求が中断されました。送信状況を確認してください", code="submission_uncertain")
        return deepcopy(self.result)


def request_digest(body: dict, conversation: str, request_id: str, warmup: bool, own_format: bool) -> bytes:
    # 配信方法だけ変えて再接続した場合も、同じ会話に二度投稿しない。
    # 明示した要求 ID を使い回す場合は本文全体の一致を要求する。
    comparable = {k: v for k, v in body.items() if k != "stream"} if conversation and not request_id else body
    payload = json.dumps([comparable, warmup, own_format, request_id], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).digest()


class RequestGuard:
    """会話 ID または Idempotency-Key の付いた要求だけ、同じ結果を短時間再利用する。"""

    def __init__(self, ttl: float = 120.0, max_entries: int = 128):
        if not 0 < ttl <= 120 or max_entries < 1:
            raise ValueError("期限は 0 秒超 120 秒以内、保持件数は 1 件以上を指定してください")
        self._ttl = ttl
        self._limit = max_entries
        self._entries: dict[tuple, _Request] = {}
        self._lock = threading.Lock()

    def run(self, body: dict, conversation_key: str | None, request_id: str | None,
            warmup: bool, own_format: bool, operation: Callable[[], dict]) -> dict:
        conversation = (conversation_key or "").strip()
        request_id = (request_id or "").strip()
        identified = bool(conversation or request_id)
        digest = request_digest(body, conversation, request_id, warmup, own_format)
        # 同じ会話でも別の要求 ID は独立。ID を使い回した場合は内容の変更を検出する。
        key = (conversation, request_id, None if request_id else digest)
        with self._lock:
            now = time.monotonic()
            for expired in [k for k, v in self._entries.items() if v.expires <= now]:
                del self._entries[expired]
            entry = self._entries.get(key)
            owner = entry is None
            if owner:
                if len(self._entries) >= self._limit:
                    oldest = min(self._entries, key=lambda k: self._entries[k].expires)
                    if not self._entries[oldest].done.is_set():
                        raise BridgeError("処理中の要求が上限に達しました", code="dedupe_busy")
                    del self._entries[oldest]
                entry = self._entries[key] = _Request(digest)
            elif entry.digest != digest:
                raise BridgeError("同じ Idempotency-Key に異なる要求が届きました", code="idempotency_conflict")
            elif entry.done.is_set() and entry.recheck:
                # 元タブで遅い回答を確認する。先行要求を待っているスレッドの結果は変えない。
                owner = True
                entry = self._entries[key] = _Request(digest)
            elif not identified and not entry.done.is_set():
                raise BridgeError("同じ要求を処理中です。送信状況を確認してください", code="duplicate_in_progress")

        # 実行も先行要求の完了待ちもロック外。別の会話や別の内容は独立して進められる。
        if not owner:
            return entry.replay()
        try:
            result = operation()
            if isinstance(result, BridgeError):
                raise result
            if identified:
                entry.result = deepcopy(result)
            return result
        except BridgeError as exc:
            if identified:
                entry.error = (exc.code, str(exc))
                entry.recheck = bool(conversation and exc.recheck)
            elif exc.code in _PROTECTED:
                entry.error = (exc.code, "直前に同じ要求が失敗したため、再送を止めました。画面を確認してください")
            raise
        finally:
            # 例外オブジェクトやトレースバックを保持しない。予期しない例外でも待機者を起こす。
            with self._lock:
                if entry.error is None and entry.result is None:
                    del self._entries[key]
                else:
                    entry.expires = time.monotonic() + self._ttl
                entry.done.set()

    def forget(self, conversation_key: str) -> None:
        """明示的に閉じた会話の完了済みの回答を消す。"""
        with self._lock:
            for k in [k for k, v in self._entries.items() if k[0] == conversation_key and v.done.is_set()]:
                del self._entries[k]

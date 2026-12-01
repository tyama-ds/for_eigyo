"""ブラウザ無しで動く作業担当（テスト・開発用）。

``FakeWorker.responder`` に「送信文 → 回答文」の関数を入れ替えると、テストから
Copilot の返事を好きに作れる。既定は送信文の末尾を返すだけ。
"""

from __future__ import annotations

import threading
import time

from .pool import Worker


def default_responder(text: str, worker: "FakeWorker") -> str:
    tail = text.strip().splitlines()[-1] if text.strip() else ""
    return f"（fake {worker.id}）{tail[:200]}"


class FakeWorker(Worker):
    responder = staticmethod(default_responder)
    delay_sec = 0.0

    def __init__(self, index: int, cfg):
        super().__init__(index, cfg)
        self.chats = 0
        self.models_selected: list = []
        self.sent_texts: list[str] = []
        self._lock = threading.Lock()

    # テスト用: True にすると、会話ごとのアドレスを持つ画面（開き直せる）をまねる。既定は持たない画面
    addresses = False
    known_chats: set = set()

    def new_chat(self, model: str | None = None) -> None:
        self.chats += 1
        self.models_selected.append(model)
        self.address = f"fake://chat/{self.id}/{self.chats}"
        type(self).known_chats.add(self.address)

    deleted: list = []

    def delete_current_chat(self) -> tuple[bool, str]:
        address = getattr(self, "address", None)
        if not address or address not in type(self).known_chats:
            return False, "削除する会話がない"
        type(self).known_chats.discard(address)
        type(self).deleted.append(address)
        self.address = None
        return True, ""

    def chat_address(self) -> str | None:
        return getattr(self, "address", None) if type(self).addresses else None

    def open_chat(self, address: str) -> bool:
        if not type(self).addresses or address not in type(self).known_chats:
            return False
        self.address = address
        self.reopened = getattr(self, "reopened", 0) + 1
        return True

    def send(self, text: str) -> str:
        with self._lock:
            self.sent_texts.append(text)
            self.turns += 1
            if self.delay_sec:
                time.sleep(self.delay_sec)
            return type(self).responder(text, self)

    def describe(self) -> dict:
        d = super().describe()
        d["chats"] = self.chats
        return d

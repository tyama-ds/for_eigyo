"""API の要求が「どの会話の続きか」を見分ける。

OpenAI 形式の要求は毎回「会話の全部」を持って届き、会話 ID は無い。
そこで (system + 最初の user 発言) の指紋で候補を絞り、前回送った message 列が
今回の先頭と一致する会話を「続き」とみなして、増えた分だけを Copilot へ送る。
一致する会話が無ければ新しい会話を作る（同じ指紋の会話が並行して複数あってもよい。
サブエージェントが同じ指示で複数立つ場合に対応するため）。
"""

from __future__ import annotations

import hashlib
import itertools
import threading
import time

from .protocol import normalize_message, same_message

_counter = itertools.count(1)


def fingerprint(messages: list[dict]) -> str:
    system = "\n".join(m.get("text", "") for m in messages if m["role"] in ("system", "developer"))
    first_user = next((m.get("text", "") for m in messages if m["role"] == "user"), "")
    h = hashlib.sha1((system + "\x00" + first_user).encode("utf-8")).hexdigest()
    return h[:12]


def split_instructions(messages: list[dict]) -> tuple[list[dict], list[dict]]:
    """(先頭に並ぶ指示（system / developer）, その後の会話)。"""
    n = 0
    while n < len(messages) and messages[n]["role"] in ("system", "developer"):
        n += 1
    return messages[:n], messages[n:]


def continues_at(sent: list[dict], norm: list[dict], own_records: bool = False) -> int:
    """norm が sent の続きなら、新しく増えた分が始まる位置。続きでなければ -1。"""
    if not sent or len(sent) >= len(norm):
        return -1
    if all(same_message(a, b) for a, b in zip(sent, norm)):
        return len(sent)
    last = len(sent) - 1
    if (own_records and sent[last]["role"] == "assistant" and norm[last]["role"] == "assistant"
            and all(same_message(a, b) for a, b in zip(sent[:last], norm))):
        return last
    return -1


class Session:
    def __init__(self, fp: str):
        self.id = f"s{next(_counter)}"
        self.fingerprint = fp
        self.key: str | None = None   # 呼び出し元が付けた会話 ID（X-Conversation-Id）
        self.sent: list[dict] = []   # Copilot の今の会話に送った（正規化済み）message 列
        self.worker_id: str | None = None   # 最後に使った担当（続きを送れるかは pool が判定）
        self.chat_address: str | None = None   # この会話の Copilot 側のアドレス（別のウインドウでも開き直せる）
        self.created = time.time()
        self.last_used = self.created
        self.turns = 0
        self.contract: tuple | None = None
        self.lock = threading.Lock()   # 同じ会話への同時要求を直列化

    def delta(self, norm, own_records=False):
        # Snapshot only. The caller must recheck after acquiring the turn lock.
        sent = self.sent
        at = continues_at(sent, norm, own_records)
        if at >= 0:
            return norm[at:]
        if self.key:
            _, previous = split_instructions(sent)
            instructions, current = split_instructions(norm)
            at = continues_at(previous, current, own_records)
            if at >= 0 and instructions:
                return instructions + current[at:]
        return []

    def to_dict(self) -> dict:
        return {"id": self.id, "fingerprint": self.fingerprint, "key": self.key, "sent": len(self.sent),
                "worker": self.worker_id, "turns": self.turns,
                "last_used": round(self.last_used, 1)}


class SessionStore:
    def __init__(self, max_sessions: int = 200):
        self._by_fp: dict[str, list[Session]] = {}
        self._by_key: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.max_sessions = max_sessions

    def resolve(self, raw_messages: list[dict], key: str | None = None,
                own_records: bool = False) -> tuple[Session, list[dict], list[dict]]:
        """(会話, 正規化した全 message, 続きとして送る差分) を返す。差分が空＝作り直しが必要。

        key（X-Conversation-Id ヘッダ等）があれば、指紋ではなくその ID で会話を結びつける。
        ID が同じでも送った列と先頭が一致しなければ（要約で履歴が書き換わった等）作り直す。

        own_records: 呼び出し元が自分の書式を使っていて、直前の回答を原文ではなく自分の記録の形で送り返す
        （agent-workbench の Copilot Agent は、回答を呼び出し ID つきの履歴レコードに直して送る）。
        このときは、ID が同じで、直前の回答より前がすべて一致していれば続きとみなす。差分は、呼び出し元が
        記録した直前の回答（ID の対応が分かるように）と、その後に増えた message。
        """
        norm = [normalize_message(m) for m in raw_messages]
        fp = fingerprint(norm)
        with self._lock:
            if key:
                s = self._by_key.get(key)
                if s is None:
                    s = Session(fp)
                    s.key = key
                    self._by_key[key] = s
                    self._by_fp.setdefault(fp, []).append(s)
                    self._prune()
                    return s, norm, []
                s.last_used = time.time()
                return s, norm, s.delta(norm, own_records)
            best: Session | None = None
            for s in self._by_fp.get(fp, []):
                if s.key:
                    continue  # never attach anonymous traffic to a named conversation
                if s.sent and len(s.sent) < len(norm) and all(
                        same_message(a, b) for a, b in zip(s.sent, norm)):
                    if best is None or len(s.sent) > len(best.sent):
                        best = s
            if best is not None:
                best.last_used = time.time()
                return best, norm, norm[len(best.sent):]
            s = Session(fp)
            self._by_fp.setdefault(fp, []).append(s)
            self._prune()
            return s, norm, []

    def _prune(self) -> None:
        total = sum(len(v) for v in self._by_fp.values())
        if total <= self.max_sessions:
            return
        allsess = sorted((s for v in self._by_fp.values() for s in v), key=lambda s: s.last_used)
        for s in allsess[: total - self.max_sessions]:
            self._by_fp[s.fingerprint].remove(s)
            if not self._by_fp[s.fingerprint]:
                del self._by_fp[s.fingerprint]
            if s.key:
                self._by_key.pop(s.key, None)

    def with_prefix(self, prefix: str) -> list[Session]:
        """会話 ID（X-Conversation-Id）が prefix で始まる会話。"""
        with self._lock:
            return [s for s in self._by_key.values() if s.key and s.key.startswith(prefix)]

    def remove(self, s: Session) -> None:
        with self._lock:
            if s.key and self._by_key.get(s.key) is s:
                del self._by_key[s.key]
            group = self._by_fp.get(s.fingerprint, [])
            if s in group:
                group.remove(s)
                if not group:
                    del self._by_fp[s.fingerprint]

    def all(self) -> list[Session]:
        with self._lock:
            return [s for v in self._by_fp.values() for s in v]

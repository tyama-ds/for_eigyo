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
from dataclasses import dataclass, field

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


@dataclass(frozen=True)
class PendingTurn:
    digest: bytes
    recoverable: bool
    since: float = field(default_factory=time.monotonic)   # 確認待ちになった時刻

    def expired(self, hold_sec: float) -> bool:
        """確認待ちのまま hold_sec を過ぎたか（0 以下なら、過ぎない）。"""
        return hold_sec > 0 and time.monotonic() - self.since >= hold_sec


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
        # 送信結果の確認待ち。完了結果の短期キャッシュが切れても別タブで再送しない。
        self.pending: PendingTurn | None = None
        self.closed = False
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

    def continuation(self, norm, own_records=False):
        """会話のロック内で、保存する履歴と今回だけ送る発言を決める。"""
        delta = self.delta(norm, own_records)
        if delta or not self.key or not self.sent:
            return norm, delta

        # ID で会話が確定している。先頭の省略や要約は、会話を作り直す理由にしない。
        old_lead, previous = split_instructions(self.sent)
        lead, current = split_instructions(norm)
        if not current or current[-1]["role"] not in ("user", "tool"):
            return self.sent, []
        update = lead if lead and lead != old_lead else []
        # 自前の書式で不正な回答を棄却し、代わりに訂正を依頼した場合。
        # 呼び出し元の履歴と揃えないと、訂正後の複数の操作結果が末尾の一件に縮む。
        if (own_records and len(current) == len(previous) and len(current) >= 2
                and previous[-1]["role"] == "assistant" and current[-1]["role"] == "user"
                and all(same_message(a, b) for a, b in zip(previous[:-1], current[:-1]))):
            return (lead or old_lead) + current, update + current[-1:]
        # 直前の回答を含む短縮履歴なら、その後に増えた発言だけを取る。
        for start in range(min(len(previous), len(current) - 1), 0, -1):
            if same_message(previous[-1], current[start - 1]) and all(
                    same_message(a, b) for a, b in zip(previous[-start:], current)):
                break
        else:
            # 要約などで重なりを確定できないときは、最後の質問か直近の一組の操作結果だけ。
            start = len(current) - 1
            if current[start]["role"] == "tool":
                while start and current[start - 1]["role"] == "tool":
                    start -= 1
        new = current[start:]
        return (lead or old_lead) + previous + new, update + new

    def to_dict(self) -> dict:
        return {"id": self.id, "fingerprint": self.fingerprint, "key": self.key, "sent": len(self.sent),
                "worker": self.worker_id, "turns": self.turns, "pending": self.pending is not None,
                "last_used": round(self.last_used, 1)}


class SessionStore:
    def __init__(self, max_sessions: int = 200):
        self._by_fp: dict[str, list[Session]] = {}
        self._by_key: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.max_sessions = max_sessions

    def resolve(self, raw_messages: list[dict], key: str | None = None,
                own_records: bool = False) -> tuple[Session, list[dict], list[dict]]:
        """(会話, 正規化した全 message, 履歴の先頭一致による暫定的な差分) を返す。

        key（X-Conversation-Id ヘッダ等）があれば、指紋ではなくその ID で会話を結びつける。
        ID が同じで履歴が省略された場合も、ロック取得後に continuation で送り方を決める。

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
        allsess = sorted((s for v in self._by_fp.values() for s in v if not s.pending and not s.lock.locked()),
                         key=lambda s: s.last_used)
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

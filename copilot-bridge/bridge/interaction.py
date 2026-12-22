"""同じプロセスの画面操作を、待ち行列に入った順に一つずつ実行する。"""

from __future__ import annotations

from collections import deque
from functools import wraps
import threading


class InteractionQueue:
    """同じスレッドでの入れ子の操作は、外側の操作が終わるまで順番を保つ。"""

    def __init__(self):
        self._condition = threading.Condition()
        self._waiters: deque[object] = deque()
        self._owner: int | None = None
        self._depth = 0

    def __enter__(self) -> InteractionQueue:
        ident = threading.get_ident()
        with self._condition:
            if self._owner == ident:
                self._depth += 1
                return self
            ticket = object()
            self._waiters.append(ticket)
            try:
                self._condition.wait_for(lambda: self._owner is None and self._waiters[0] is ticket)
            except BaseException:
                # 待機中に中断した担当の順番を残すと、後続が進めなくなる。
                self._waiters.remove(ticket)
                self._condition.notify_all()
                raise
            self._waiters.popleft()
            self._owner = ident
            self._depth = 1
            return self

    def __exit__(self, exc_type, exc, tb) -> None:
        with self._condition:
            if self._owner != threading.get_ident():
                raise RuntimeError("画面操作を開始したスレッドだけが終了できます")
            self._depth -= 1
            if not self._depth:
                self._owner = None
                self._condition.notify_all()


interactions = InteractionQueue()


def serialized(func):
    """全担当で共有する順番待ちの対象に、関数全体を含める。"""
    @wraps(func)
    def wrapper(*args, **kwargs):
        with interactions:
            return func(*args, **kwargs)

    return wrapper

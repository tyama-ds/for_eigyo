"""ウインドウ（作業担当）の割り当て。

- 同じ会話は同じ担当で続ける。自動増設は既定で無効。
- 新しい会話に空きを割り当てられなければ、一番長く使われていない担当を回す。
  元の会話に戻るときの復元や送信の判断は呼び出し側が行う。
- 全員が処理中で増設できないときは、空きができるまで待つ。
- クリップボードの読み書きは ``clipboard_lock`` で順番を管理する。
"""

from __future__ import annotations

import threading
import time


class BridgeError(RuntimeError):
    """担当や中継側の失敗。HTTP のステータスは server.py が code に応じて決める。

    送信内容が混じる可能性のあるエラー文を表示しなくても、呼び出し元は code で原因を識別できる。
    例として usage_limit、security_check_required、conversation_unavailable、submission_uncertain がある。
    """

    code = ""
    submitted = False  # 送信操作後。本人確認などの元のエラーコードは保持する。
    partial = False    # 分割送信・暖機の途中。直近の回答を本題の回答にできない。
    recheck = False    # 再試行で許すのは保留中の回答の確認だけ。

    def __init__(self, *args, code: str = ""):
        super().__init__(*args)
        if code:
            self.code = code


class ModelStalled(BridgeError):
    """別のモデルへの切り替えを検討できる失敗。送信状況が不明な場合には使わない。"""


class WorkerRestarted(BridgeError):
    """接続切れなどで担当がブラウザを起動し直した。呼び出し側が元の会話を続けられるか判断する。"""


class ChatLost(WorkerRestarted):
    """ブラウザは動作中だが、送信前に元の会話の入力欄を確認できなかった。"""


class Worker:
    """作業担当の共通インタフェース。裏方（edge / fake）は start/new_chat/send/close を実装する。"""

    def __init__(self, index: int, cfg):
        self.index = index
        self.id = f"w{index}"
        self.cfg = cfg
        self.session_id: str | None = None
        self.busy = False
        self.reserved = False
        self.reserved_since = 0.0   # 確認待ちで確保され始めた時刻（time.monotonic）
        self.last_used = 0.0
        self.turns = 0
        self.error: str = ""
        # acquire 時に設定: True なら前回と同じ会話に貼り付いたまま（Copilot 側の会話を続けられる）
        self.resumed = False

    def start(self) -> None:  # noqa: D401
        pass

    def new_chat(self, model: str | None = None) -> None:
        """新しい会話を始める。model は画面で選ぶモデルの表示名（無ければそのまま）。"""
        raise NotImplementedError

    def send(self, text: str) -> str:
        raise NotImplementedError

    def recover_reply(self) -> str | None:
        """保留中の投稿に対する、遅れて届いた回答だけを取得する。送信や移動はしない。"""
        return None

    def discard_pending_reply(self) -> None:
        """会話を明示的に閉じたときなどに、保留中の投稿への参照を捨てる。"""

    def chat_address(self) -> str | None:
        """今この担当に開いている Copilot 会話を、後で開き直せるアドレス。分からなければ None。"""
        return None

    def open_chat(self, address: str) -> bool:
        """前に使っていた Copilot 会話を開き直す。その会話の続きを送れる状態になったら True。

        元の会話を確認できなければ False を返す。会話 ID のある継続要求では呼び出し側が送信を止める。
        """
        return False

    def delete_current_chat(self) -> tuple[bool, str]:
        """今開いている Copilot 会話を、Copilot 側の履歴から削除する。(できたか, できなかった理由)。"""
        return False, "この裏方では会話を削除できません"

    def close(self) -> None:
        pass

    def describe(self) -> dict:
        return {"id": self.id, "session": self.session_id, "busy": self.busy, "reserved": self.reserved,
                "turns": self.turns, "last_used": round(self.last_used, 1), "error": self.error}


class WorkerPool:
    clipboard_lock = threading.Lock()

    # ウインドウを増やせなかったとき、この秒数は増やすのを試さない（要求のたびに起動を試して待たせないため）
    GROW_RETRY_SEC = 600.0

    def __init__(self, workers: list[Worker], *, factory=None, max_workers: int = 0,
                 pending_hold_sec: float = 0.0):
        self.workers = workers
        self._cv = threading.Condition()
        # factory(index) で担当を作れるなら、会話がウインドウより多くなったとき max_workers まで増やす
        self.factory = factory
        # 確認待ちのウインドウを、ほかの会話に使わせるまでの時間（0 = 無期限に確保する）
        self.pending_hold_sec = float(pending_hold_sec or 0)
        self.max_workers = max(len(workers), int(max_workers or 0))
        self._growing = 0
        self._next_index = len(workers)
        self._grow_blocked_until = 0.0

    def start_all(self) -> list[str]:
        """全部の担当を起動する。起動できなかった担当があっても止めず、その理由の一覧を返す。

        実機での様子: ウインドウの 1 つがサインイン待ちのまま時間切れになると、中継ごと終了していた。呼び出し元には
        「起動できなかった」としか伝わらず、理由が分からなかった。起動できなかった担当は、最初に使うときに
        もう一度起動を試み、だめならその要求に理由を返す。
        """
        failed = []
        for w in self.workers:
            try:
                w.start()
            except BridgeError as e:
                w.error = str(e)[:300]
                if e.code in ("usage_limit", "security_check_required"):
                    print(f"{e} 次の要求時に画面を再確認します。", flush=True)
                    continue
                failed.append(f"{w.id}: {e}")
        return failed

    def close_all(self) -> None:
        for w in list(self.workers):
            try:
                w.close()
            except Exception:  # noqa: BLE001
                pass

    def acquire(self, session_id: str, timeout: float, *, grow: bool = True) -> Worker:
        """会話に担当を割り当てて返す。返った担当は busy。

        同じ会話の担当がいれば、その担当が空くまで待つ。新しい会話には未割り当ての担当を優先する。
        設定で増設を許可している場合だけ max_workers まで担当を増やす。
        増設できなければ、処理中でない担当のうち最も長く使われていない担当を割り当てる。
        """
        deadline = time.monotonic() + timeout
        index = None
        with self._cv:
            while True:
                mine = next((w for w in self.workers if w.session_id == session_id), None)
                if mine is not None:
                    if not mine.busy:
                        return self._take(mine, session_id)
                else:
                    free = [w for w in self.workers if not w.busy and w.session_id is None]
                    if free:
                        return self._take(free[0], session_id)
                    if (grow and self.factory is not None and time.monotonic() >= self._grow_blocked_until
                            and len(self.workers) + self._growing < self.max_workers):
                        self._growing += 1
                        index = self._next_index
                        self._next_index += 1
                        break
                    idle = [w for w in self.workers if not w.busy and not w.reserved]
                    if idle:
                        victim = min(idle, key=lambda w: w.last_used)
                        return self._take(victim, session_id)
                    held = [w for w in self.workers if not w.busy and w.reserved]
                    if held and self.pending_hold_sec > 0:
                        # 確認待ちのまま時間が過ぎたウインドウは、ほかの会話が使う（無期限に抱えると、全部が止まる）
                        oldest = min(held, key=lambda w: w.reserved_since)
                        if time.monotonic() - oldest.reserved_since >= self.pending_hold_sec:
                            print(f"[{oldest.id}] 送信結果の確認待ちが {self.pending_hold_sec:.0f} 秒を過ぎたので、"
                                  "このウインドウをほかの会話に使います", flush=True)
                            return self._take(oldest, session_id)
                    elif held and len(held) == len(self.workers):
                        raise BridgeError("すべての担当が送信結果の確認待ちです", code="conversation_unavailable")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeError(f"空きウインドウを {timeout:.0f} 秒待ちましたが取れませんでした",
                                      code="no_free_window")
                wait = min(remaining, 5.0)
                if self.pending_hold_sec > 0:
                    # 確認待ちが明けるのを待つ（誰も release しないので、明ける時刻に自分で起きる）
                    until = [w.reserved_since + self.pending_hold_sec - time.monotonic()
                             for w in self.workers if not w.busy and w.reserved]
                    if until:
                        wait = min(wait, max(0.05, min(until)))
                self._cv.wait(timeout=wait)

        return self._grow(index, session_id, max(1.0, deadline - time.monotonic()))

    def _grow(self, index: int, session_id: str, timeout: float) -> Worker:
        """ウインドウを 1 つ増やして、この会話に割り当てる。起動できなければ、これまでどおり空きを待つ・取り上げる。"""
        worker = None
        try:
            worker = self.factory(index)
            print(f"[{worker.id}] 会話がウインドウより多いので、ウインドウを増やします"
                  f"（{len(self.workers) + 1} 個目。上限 {self.max_workers}）。サインイン画面が出たら、サインインしてください",
                  flush=True)
            worker.start()
        except BridgeError as e:
            print(f"ウインドウを増やせませんでした: {e}\n  → 今あるウインドウで続けます"
                  f"（{self.GROW_RETRY_SEC:.0f} 秒は、増やすのを試しません）", flush=True)
            if worker is not None:
                try:
                    worker.close()
                except Exception:  # noqa: BLE001
                    pass
            with self._cv:
                self._growing -= 1
                self._grow_blocked_until = time.monotonic() + self.GROW_RETRY_SEC
                self._cv.notify_all()
            return self.acquire(session_id, timeout, grow=False)
        except BaseException:
            with self._cv:
                self._growing -= 1
                self._cv.notify_all()
            raise
        with self._cv:
            self._growing -= 1
            self.workers.append(worker)
            return self._take(worker, session_id)

    def _take(self, w: Worker, session_id: str) -> Worker:
        w.resumed = (w.session_id == session_id)
        if not w.resumed:
            w.reserved = False   # 別の会話が使う: 前の会話の確認待ちは終わり
        w.busy = True
        w.session_id = session_id
        w.last_used = time.time()
        return w

    def release(self, w: Worker, *, detach: bool = False, reserve: bool = False) -> None:
        with self._cv:
            w.busy = False
            if reserve and not w.reserved:
                w.reserved_since = time.monotonic()   # 確認の再試行で延ばさない（最初に確認待ちになった時刻から数える）
            w.reserved = reserve
            w.last_used = time.time()
            if detach and not reserve:
                w.session_id = None
            self._cv.notify_all()

    def describe(self) -> list[dict]:
        with self._cv:
            return [w.describe() for w in self.workers]

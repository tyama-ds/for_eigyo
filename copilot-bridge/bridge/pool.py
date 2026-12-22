"""ウインドウ（作業担当）の割り当て。

- 担当は会話に「貼り付く」（同じ会話は同じウインドウで続きを送れる）
- 空きが無いときは、使用中でない担当のうち一番長く使われていないものを取り上げる
  （取り上げられた会話は、次に来たとき新しい Copilot 会話として全履歴を送り直す）
- それも無ければ空くまで待つ
- クリップボードはパソコン全体で 1 つなので、読み書きは ``clipboard_lock`` で順番待ちにする
"""

from __future__ import annotations

import threading
import time


class BridgeError(RuntimeError):
    """担当側の失敗。Copilot の利用上限は HTTP 429、それ以外は HTTP 503 で返す。

    code は、理由を表す短い語（英小文字と _）。呼び出し元（agent-workbench）は、失敗の文を画面に出さない
    （送った内容が混じることがあるため）ので、人に伝えたい理由はこの語で渡す:
    usage_limit / security_check_required / sign_in_required / not_chat_page / editor_missing / edge_start_failed / no_free_window
    """

    code = ""

    def __init__(self, *args, code: str = ""):
        super().__init__(*args)
        if code:
            self.code = code


class ModelStalled(BridgeError):
    """Copilot 側のモデルが詰まった（生成が始まらない・終わらない・制限の文言・空の回答）。
    呼び出し側は別のモデルに切り替えて会話を作り直せる。"""


class WorkerRestarted(BridgeError):
    """担当がブラウザを起動し直した（接続切れ）。Copilot 側の会話は失われているので、
    呼び出し側は会話を作り直して 1 回だけやり直す。"""


class ChatLost(WorkerRestarted):
    """送ろうとしたら、ウインドウに入力欄が無かった（別の画面になっている・会話が消えた・案内が出ている）。
    ブラウザは生きているので、呼び出し側は WorkerRestarted と同じく、会話を作り直して 1 回だけやり直す。"""


class Worker:
    """作業担当の共通インタフェース。裏方（edge / fake）は start/new_chat/send/close を実装する。"""

    def __init__(self, index: int, cfg):
        self.index = index
        self.id = f"w{index}"
        self.cfg = cfg
        self.session_id: str | None = None
        self.busy = False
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

    def chat_address(self) -> str | None:
        """今この担当に開いている Copilot 会話を、後で開き直せるアドレス。分からなければ None。"""
        return None

    def open_chat(self, address: str) -> bool:
        """前に使っていた Copilot 会話を開き直す。その会話の続きを送れる状態になったら True。

        実機での様子: 担当（会話）がウインドウより多いと、ウインドウを取り上げられた会話は、戻るたびに新しい
        会話として作り直していた。Copilot 側には元の会話が残っているので、それを開き直せば履歴はそのまま続く。
        開けなければ False を返し、呼び出し側はこれまでどおり作り直す。
        """
        return False

    def delete_current_chat(self) -> tuple[bool, str]:
        """今開いている Copilot 会話を、Copilot 側の履歴から削除する。(できたか, できなかった理由)。"""
        return False, "この裏方では会話を削除できません"

    def close(self) -> None:
        pass

    def describe(self) -> dict:
        return {"id": self.id, "session": self.session_id, "busy": self.busy,
                "turns": self.turns, "last_used": round(self.last_used, 1), "error": self.error}


class WorkerPool:
    clipboard_lock = threading.Lock()

    # ウインドウを増やせなかったとき、この秒数は増やすのを試さない（要求のたびに起動を試して待たせないため）
    GROW_RETRY_SEC = 600.0

    def __init__(self, workers: list[Worker], *, factory=None, max_workers: int = 0):
        self.workers = workers
        self._cv = threading.Condition()
        # factory(index) で担当を作れるなら、会話がウインドウより多くなったとき max_workers まで増やす
        self.factory = factory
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

        実機での様子: ウインドウ（2 つ）より会話（PM と作業担当）が多く、会話のたびにウインドウを取り上げ合って、
        毎回新しい Copilot 会話を作り直していた。空きが無ければ、まずウインドウを増やす（max_workers まで）。
        増やせないとき（上限・起動できない）だけ、使っていない会話からウインドウを取り上げる。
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
                    idle = [w for w in self.workers if not w.busy]
                    if idle:
                        victim = min(idle, key=lambda w: w.last_used)
                        return self._take(victim, session_id)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise BridgeError(f"空きウインドウを {timeout:.0f} 秒待ちましたが取れませんでした",
                                      code="no_free_window")
                self._cv.wait(timeout=min(remaining, 5.0))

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
        w.busy = True
        w.session_id = session_id
        w.last_used = time.time()
        return w

    def release(self, w: Worker, *, detach: bool = False) -> None:
        with self._cv:
            w.busy = False
            w.last_used = time.time()
            if detach:
                w.session_id = None
            self._cv.notify_all()

    def describe(self) -> list[dict]:
        with self._cv:
            return [w.describe() for w in self.workers]

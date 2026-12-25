"""Copilot Bridge サーバ（OpenAI 互換 API）。標準ライブラリのみ。

  python server.py                 # config.json があれば読む。既定 http://127.0.0.1:8800
  python server.py --backend fake  # ブラウザ無しで動作確認
  python server.py --windows 3     # Edge を 3 ウインドウ開く

エンドポイント:
  POST /v1/chat/completions   OpenAI Chat Completions 形式（tools / stream 対応）
  GET  /v1/models             モデル一覧（model_name と config.models の名前）
  GET  /status                ウインドウと会話の状態
  GET  /health
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

# Windows のコンソール（cp932 / cp1252）で出せない文字があっても落ちないようにする
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(errors="replace")
    except (AttributeError, ValueError):
        pass

from bridge import __version__, integrity  # noqa: E402

try:
    from bridge.config import load_config  # noqa: E402
    from bridge.dedupe import RequestGuard, request_digest  # noqa: E402
    from bridge.diagnostics import measure, record_read  # noqa: E402
    from bridge.pool import BridgeError, ModelStalled, WorkerPool, WorkerRestarted  # noqa: E402
    from bridge.protocol import (  # noqa: E402
        has_instructions, has_rules_to_explain, needs_nudge, normalize_message, nudge_invalid_text, nudge_text, parse_reply,
        render_delta, render_opening, render_warmup, split_post, validate_calls,
        has_copilot_file, redo_without_files_text,
    )
    from bridge.instdiff import changes as instruction_changes  # noqa: E402
    from bridge.session import PendingTurn, SessionStore, split_instructions  # noqa: E402
except (SyntaxError, ImportError) as _broken:
    # プログラムが書き換えられて読み込めない: どのファイルが配布版と違うかを挙げて終わる（長いエラー表示だけにしない）
    print(f"Copilot Bridge を読み込めません: {type(_broken).__name__}: {_broken}\n"
          + integrity.summary(integrity.check())
          + "\n元に戻す方法は README の「動かなくなったとき」を見てください", file=sys.stderr, flush=True)
    raise SystemExit(1) from _broken


def _next_midnight() -> float:
    """ローカル時刻の次の 0 時（枠切れのモデルを戻す時刻）。"""
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)) + 86400


class BadRequest(ValueError):
    """要求の形が不正（HTTP 400）。"""


class Bridge:
    def __init__(self, cfg):
        self.cfg = cfg
        self.store = SessionStore()
        self.requests = RequestGuard()
        try:
            if cfg.backend == "fake":
                from bridge.fake import FakeWorker as W
            else:
                from bridge.edge import EdgeWorker as W
        except (SyntaxError, ImportError) as e:
            raise SystemExit(f"Copilot Bridge を読み込めません: {type(e).__name__}: {e}\n"
                             + integrity.summary(integrity.check())
                             + "\n元に戻す方法は README の「動かなくなったとき」を見てください") from e
        self.pool = WorkerPool([W(i, cfg) for i in range(max(1, int(cfg.windows)))],
                               factory=lambda index: W(index, cfg), max_workers=int(cfg.max_windows or 0),
                               pending_hold_sec=float(cfg.pending_hold_sec or 0))
        self.started = time.time()
        self._log_lock = threading.Lock()
        self._cooldown: dict[str, float] = {}   # 画面の表示名 → この時刻まで使わない
        self._stalls: dict[str, int] = {}       # 画面の表示名 → 今日の詰まり回数（成功でリセット）
        self._cool_lock = threading.Lock()
        # プログラムが配布版のままか（別の人や AI が書き換えた後に動かなくなったとき、どこが変わったかが分かるように）
        try:
            self.integrity = integrity.check()
        except Exception:  # noqa: BLE001  確かめられなくても、中継は動かす
            self.integrity = {"known": False}

    def start(self) -> None:
        for line in self.pool.start_all():
            print(f"起動できなかったウインドウがあります: {line}\n"
                  "  → 中継は動かしたままにします。このウインドウは、最初に使うときにもう一度起動を試みます", flush=True)

    def close(self) -> None:
        self.pool.close_all()

    # ------------------------------------------------------------ 1 要求の処理
    def complete(self, body: dict, conversation_key: str | None = None, warmup: bool = False,
                 own_format: bool = False, request_id: str | None = None, diagnostics: bool = False) -> dict:
        key = (conversation_key or "").strip() or None
        # 診断の有無だけが異なる再試行でも、Copilot へ二度送らない。
        result = self.requests.run(body, key, request_id, warmup, own_format,
                                   lambda: self._complete(body, key, warmup, own_format, request_id, diagnostics))
        if not diagnostics:
            result.pop("bridge_diagnostics", None)
        return result

    def _complete(self, body: dict, conversation_key: str | None, warmup: bool, own_format: bool,
                  request_id: str | None, diagnostics: bool) -> dict:
        messages = body.get("messages") or []
        if not isinstance(messages, list) or not messages:
            raise BadRequest("messages が空です")
        tools = body.get("tools") or []
        candidates = self._model_candidates(body.get("model"))
        model_label = candidates[0] if candidates else None
        # 呼び出し元が自分の書式を持つ（ヘッダで頼まれ、tools が無く、指示がある）: この中継の書式は付けない
        own = (own_format and not tools and str(self.cfg.own_format or "client").lower() == "client"
               and any(isinstance(m, dict) and m.get("role") in ("system", "developer") for m in messages))
        session, norm, delta = self.store.resolve(messages, key=conversation_key, own_records=own)
        own = own and has_instructions(norm)
        # 届いた文字が化けていないか（PowerShell の ???? 等）をコンソールで確認できるようにする
        last_user = next((m["text"] for m in reversed(norm) if m["role"] == "user"), "")
        print(f"[{session.id}] 受信: {last_user[:80]!r}（messages={len(norm)} tools={len(tools)}）", flush=True)
        with session.lock:
            if session.closed:
                raise BridgeError("処理を待つ間に会話が閉じられました", code="conversation_unavailable")
            pending = session.pending
            hold = float(self.cfg.pending_hold_sec or 0)
            # 確認待ちのまま時間が過ぎた: 待つのをやめ、新しい Copilot 会話に履歴を送り直して続ける
            # （回答は呼び出し元に返していないので、操作が二重に実行されることはない）
            abandoned = False
            if pending and pending.expired(hold) and (not pending.recoverable or pending.digest != request_digest(
                    body, session.key, (request_id or "").strip(), warmup, own_format)):
                session.pending = pending = None
                abandoned = True
            if pending:
                if not pending.recoverable or pending.digest != request_digest(
                        body, session.key, (request_id or "").strip(), warmup, own_format):
                    blocked = BridgeError("前の送信結果が未確認です。元の会話を確認してください",
                                          code="submission_uncertain")
                    # 前の投稿を回収した直後には、まだ送っていない次の質問を処理できる。
                    blocked.recheck = pending.recoverable
                    raise blocked
            # 最新の発言だけが届いた場合も、同じ ID で合意済みの呼び出し元の書式を維持する。
            if (session.key and session.contract and session.contract[1] and own_format and not tools
                    and not split_instructions(norm)[0] and str(self.cfg.own_format or "client").lower() == "client"):
                own = True
            contract = (self._model_label(body.get("model")), own, json.dumps(tools, sort_keys=True))
            changed = session.contract is not None and session.contract != contract
            if changed:
                delta = []
            else:
                norm, delta = session.continuation(norm, own)
                if session.key and session.sent and not delta:
                    raise BadRequest("続きとして送る質問または操作結果がありません")
            worker = self.pool.acquire(session.id, self.cfg.acquire_timeout_sec)
            trace = {} if own and diagnostics else None
            worker.reply_diagnostics = trace
            detach = False
            text = None
            try:
                fresh = not delta or not session.sent
                restored = False

                def restore() -> bool:
                    nonlocal detach
                    if session.chat_address and self.cfg.restore_chats and not self.cfg.delete_chat_on_close:
                        try:
                            if worker.open_chat(session.chat_address):
                                print(f"[{session.id}] 元の会話を開き直して、続きを送ります", flush=True)
                                return True
                        except BridgeError as e:
                            if e.code in ("usage_limit", "security_check_required"):
                                detach = True
                                raise
                            print(f"[{session.id}] 前の会話を開けませんでした: {e}", flush=True)
                    if session.key:
                        detach = True
                        raise BridgeError("元の会話を確認できません。新規作成・履歴の再送は行いません",
                                          code="conversation_unavailable")
                    return False

                if pending and (not worker.resumed or session.worker_id != worker.id):
                    if hold <= 0:
                        detach = True
                        raise BridgeError("回答待ちのタブを確認できません", code="conversation_unavailable")
                    # 回答待ちのタブは、もう無い（ほかの会話が使った・Edge が起動し直された）。待っても回収できない
                    session.pending = pending = None
                    abandoned = True
                if abandoned:
                    print(f"[{session.id}] 前の送信の結果を確認できないままです → 新しい会話に履歴を送り直して続けます", flush=True)
                    worker.discard_pending_reply()
                    fresh = True
                if not fresh and not worker.resumed:
                    restored = restore()
                    fresh = not restored
                # なぜ会話を作り直すのか・続きに何を足したのかを、コンソールと記録に残す（実機で「毎回新しい会話に
                # なる」とき、理由が分からなかった）
                reason = ("" if not fresh else "前の送信の結果を確認できなかった" if abandoned else
                          "最初の要求" if not session.turns else
                          "モデル・書式・ツール定義が変わった" if changed else
                          "届いた履歴が、前回送った分の続きになっていない" if not delta else
                          "このウインドウが別の会話に使われた（ウインドウ数より会話が多い）")
                updated = bool(delta) and not fresh and delta[0]["role"] in ("system", "developer")
                if fresh and session.turns and not abandoned:
                    print(f"[{session.id}] 会話を作り直します: {reason}", flush=True)
                elif updated:
                    delta, note = self._instruction_changes(session, delta)
                    print(f"[{session.id}] 指示が変わったので、同じ会話のまま{note}", flush=True)
                lang = self.cfg.prompt_lang
                # 暖機: 決まりだけを先に送り、会話は次の発言で送る（設定と、呼び出し元の頼みで決まる）
                mode = str(self.cfg.warmup or "client").lower()
                warm = (mode == "always" or (mode == "client" and warmup)) and has_rules_to_explain(norm, tools)
                warmed = False

                def opening() -> str:
                    """新しい会話を作り、最初に送る文を返す。暖機するときは、決まりをここで先に送る。"""
                    nonlocal warmed
                    session.chat_address = None   # 新しい会話になる（前の会話のアドレスは、もうこの会話のものではない）
                    worker.new_chat(model=model_label)
                    limits = {"max_tool_result_chars": self.cfg.max_tool_result_chars,
                              "max_chars": self.cfg.max_resend_chars, "lang": lang, "own_format": own,
                              "min_history_chars": self.cfg.min_history_chars,
                              "no_copilot_files": bool(self.cfg.forbid_copilot_files)}
                    if not warm:
                        return render_opening(norm, tools, **limits)
                    rules, conversation = render_warmup(norm, tools, **limits)
                    answer = self._post(worker, session, rules, lang)   # 返事は読み捨てる（操作として読まない・呼び出し元にも返さない）
                    warmed = True
                    print(f"[{session.id}] 暖機: 決まりを先に送りました（返事 {len(answer or '')} 文字）", flush=True)
                    return conversation

                t0 = time.time()
                try:
                    reply, restarted = None, False
                    if pending:
                        # 本人確認やタイムアウトの後。ホームへの移動・再入力・再クリックはしない。
                        reply = worker.recover_reply()
                        if reply:
                            print(f"[{session.id}] 元のタブで保留中の回答を取得しました", flush=True)
                            session.pending = None
                            text = ""
                        elif pending.expired(hold):
                            # 待っても回答が来なかった。同じタブで待ち続けず、新しい会話でやり直す
                            print(f"[{session.id}] 確認待ちが {hold:.0f} 秒を過ぎても回答がありません → "
                                  "新しい会話に履歴を送り直します", flush=True)
                            session.pending = pending = None
                            abandoned = fresh = True
                            reason = "前の送信の結果を確認できなかった"
                            worker.discard_pending_reply()
                            reply = None
                        else:
                            raise BridgeError("元のタブに新しい回答を確認できません。再送はしません",
                                              code="submission_uncertain")
                    remaining = list(candidates[1:]) if candidates else []
                    stall_retries = max(0, int(self.cfg.stall_retries or 0))
                    while reply is None:
                        try:
                            if text is None:
                                text = opening() if fresh else render_delta(
                                    delta, max_tool_result_chars=self.cfg.max_tool_result_chars, lang=lang,
                                    hints=not own)
                            reply = self._post(worker, session, text, lang)
                        except WorkerRestarted as e:
                            # 送信前に接続が切れた。既存の会話は元のアドレスにだけ戻す。
                            if warmed:
                                raise self._partial_failure() from e
                            if restarted:
                                raise
                            print(f"{e} → 送信前の接続を復旧します", flush=True)
                            if not fresh:
                                restored = restore()
                                fresh = not restored
                            restarted, text = True, None
                        except ModelStalled as e:
                            # モデルが詰まった → 冷却して、次の候補で会話を作り直してやり直す
                            self._mark_cooldown(model_label)
                            if warmed:
                                raise self._partial_failure() from e
                            if not remaining or (session.key and not fresh):
                                raise
                            nxt = remaining.pop(0)
                            print(f"{e} → モデルを「{model_label or '既定'}」から「{nxt}」に切り替えてやり直します", flush=True)
                            model_label = nxt
                            fresh, text = True, None
                        except BridgeError as e:
                            # 送信したのに回答が来ない／利用上限: 同じ会話には送り直さず、新しい会話に履歴を送ってやり直す
                            # （回答は呼び出し元に返していないので、操作が二重に実行されることはない）
                            # 分割送信・暖機の途中で切れたときは対象外（どこまで届いたか分からない）
                            stalled = e.code == "submission_uncertain" and e.submitted and not e.partial
                            limited = e.code == "usage_limit"
                            if not (stalled or limited) or stall_retries <= 0 or (limited and not remaining):
                                raise
                            stall_retries -= 1
                            self._mark_cooldown(model_label, exhausted=limited)
                            nxt = remaining.pop(0) if remaining else model_label
                            print(f"{e}\n[{session.id}] → 新しい会話に履歴を送り直します"
                                  + (f"（モデルを「{model_label or '既定'}」から「{nxt}」に切り替え）" if nxt != model_label else ""),
                                  flush=True)
                            worker.discard_pending_reply()
                            model_label = nxt
                            abandoned = fresh = True
                            reason = "回答が来なかった／利用上限のため、新しい会話でやり直した"
                            warmed, text = False, None
                except BridgeError as e:
                    print(f"{e}", flush=True)
                    detach = True
                    raise
                # Copilot 側でファイルを作った回答は、依頼者の PC に届かない。同じ会話で、作らずにやり直させる
                # （呼び出し元の書式には触れない文で頼むので、自分の書式を持つ呼び出し元でも行う）
                file_redos = 0
                while (self.cfg.forbid_copilot_files and file_redos < int(self.cfg.file_redo_retries or 0)
                       and has_copilot_file(reply)):
                    file_redos += 1
                    print(f"[{session.id}] 回答に Copilot 側のファイルがあります → 作らずにやり直させます（{file_redos} 回目）", flush=True)
                    try:
                        reply = worker.send(redo_without_files_text(lang))
                    except BridgeError as e:
                        print(f"{e}", flush=True)
                        detach = True
                        raise
                if own:
                    # 回答はそのまま返す（操作として読まない・印を取らない・言い直させない）。読むのは呼び出し元
                    content, calls = reply or "", []
                else:
                    content, calls = parse_reply(reply, id_prefix=f"call_{session.id}_{session.turns + 1}")
                # Copilot が自前の実行環境で探して「無い」と答えたら、<tool_call> で依頼するよう言い直させる
                nudges = 0
                while not own and nudges < self.cfg.nudge_retries and needs_nudge(reply, calls, tools):
                    nudges += 1
                    print(f"[{session.id}] 操作の書式が無く、断り／自前で探した様子 → 言い直し {nudges} 回目", flush=True)
                    try:
                        reply = worker.send(nudge_text(lang))
                    except BridgeError as e:
                        if isinstance(e, ModelStalled):
                            self._mark_cooldown(model_label)
                        print(f"{e}", flush=True)
                        detach = True
                        raise
                    content, calls = parse_reply(reply, id_prefix=f"call_{session.id}_{session.turns + 1}")
                # 一覧に無い操作名・壊れた arguments は、呼び出し元（agent-workbench 等）が応答ごと拒否するので
                # 中継側で言い直させ、それでも残れば弾く
                calls, bad = validate_calls(calls, tools)
                while bad and nudges < self.cfg.nudge_retries:
                    nudges += 1
                    print(f"[{session.id}] 不正な操作 {bad} → 言い直し {nudges} 回目", flush=True)
                    try:
                        reply = worker.send(nudge_invalid_text(bad, lang))
                    except BridgeError as e:
                        if isinstance(e, ModelStalled):
                            self._mark_cooldown(model_label)
                        print(f"{e}", flush=True)
                        detach = True
                        raise
                    content, calls = parse_reply(reply, id_prefix=f"call_{session.id}_{session.turns + 1}")
                    calls, bad = validate_calls(calls, tools)
                if bad and not calls:
                    # 正しい操作が 1 つも無い → 最終回答扱いにすると作業が途中で終わるので、再試行できる失敗として返す
                    detach = False
                    raise BridgeError(f"{session.id}: 一覧に無い操作名／壊れた引数のみ（{', '.join(bad)[:200]}）。"
                                      "呼び出し元の再試行で続けてください")
                if bad:
                    print(f"[{session.id}] 不正な操作を除外: {bad}", flush=True)
                if not own and needs_nudge(reply, calls, tools):
                    detach = True
                    raise BridgeError("回答の書式を確認できないため、完了扱いにしません", code="invalid_reply_format")
                self._mark_ok(model_label)
                session.contract = contract
                assistant = {"role": "assistant", "content": content or None}
                if calls:
                    assistant["tool_calls"] = calls
                session.sent = norm + [normalize_message(assistant)]
                session.worker_id = worker.id
                try:
                    session.chat_address = worker.chat_address() or session.chat_address
                except Exception:  # noqa: BLE001
                    pass
                session.turns += 1
                metadata = {}
                if trace is not None:
                    if not trace:
                        record_read(trace, "worker", reply)
                    trace["response"] = measure(assistant["content"] or "")
                    metadata["bridge_diagnostics"] = trace
                self._log({"session": session.id, "worker": worker.id, "fresh": fresh, "fresh_reason": reason, "restored": restored,
                           "instructions_updated": updated, "warmup": warmed, "own_format": own, "nudges": nudges,
                           "model": model_label,
                           "sent": text, "reply": reply, "recovered": bool(pending), "abandoned_pending": abandoned,
                           "latency_sec": round(time.time() - t0, 1), **metadata},
                          session=session)
            except BridgeError as e:
                if session.key and e.submitted and not session.pending:
                    digest = request_digest(body, session.key, (request_id or "").strip(), warmup, own_format)
                    # 暖機への返事や分割途中の「了解」を質問の回答と取り違えない。
                    session.pending = PendingTurn(digest, recoverable=not e.partial and text is not None)
                    session.worker_id = worker.id
                if session.pending:
                    # 期限がある設定では、同じ要求の再試行を必ずここまで通す（期限後に作り直せるように）
                    e.recheck = session.pending.recoverable or hold > 0
                raise
            finally:
                worker.reply_diagnostics = None
                if not session.pending:
                    worker.discard_pending_reply()
                self.pool.release(worker, detach=detach, reserve=bool(session.pending))
        return {**self._completion(body, assistant, calls), **metadata}

    def _instruction_changes(self, session, delta: list) -> tuple[list, str]:
        """続きの会話で指示が変わったとき、送る差分を「変わった部分だけ」にする。(差分, コンソールに出す説明)。

        実機での様子: 約 2 万 5 千字の指示が 1 行変わるたびに、全文を 2 通に分けて送り直していた。Copilot の会話が
        同じ指示の繰り返しで埋まり、前の話が引き継がれなくなった。違いが多いとき・設定が full のときは全文を送る。
        """
        lead, rest = split_instructions(delta)
        full = "今の指示を送ります"
        if str(self.cfg.instruction_updates or "changes").lower() != "changes":
            return delta, full
        old = "\n".join(m.get("text", "") for m in split_instructions(session.sent)[0])
        new = "\n".join(m.get("text", "") for m in lead)
        note = instruction_changes(old, new, self.cfg.prompt_lang)
        if not note:
            return delta, full
        return ([{"role": "system", "text": note, "partial": True}] + rest,
                f"変わった部分だけを送ります（{len(note)} 文字。指示の全体は {len(new)} 文字）")

    @staticmethod
    def _partial_failure() -> BridgeError:
        err = BridgeError("投稿の途中で接続が切れました。送信済みの部分を繰り返さないため、元の会話を確認してください",
                          code="submission_uncertain")
        err.submitted = err.partial = True
        return err

    def _post(self, worker, session, text: str, lang: str) -> str:
        """1 つの送信文を Copilot へ送り、その回答を返す。1 回の投稿に収まらない長さなら、何通かに分けて送る。"""
        parts = split_post(text, int(self.cfg.max_message_chars or 0), lang)
        for index, part in enumerate(parts, 1):
            try:
                answer = worker.send(part)
            except BridgeError as e:
                if index > 1 and not e.submitted:
                    raise self._partial_failure() from e
                if index < len(parts):
                    e.partial = True
                raise
            if index == len(parts):
                return answer
            print(f"[{session.id}] 分割送信 {index}/{len(parts)}（{len(part)} 文字、返事 {len(answer or '')} 文字）", flush=True)

    # ------------------------------------------------------------ 会話を閉じる
    def close_conversations(self, prefix: str, keep=()) -> dict:
        """会話 ID が prefix で始まる会話を閉じ、Copilot 側の会話を削除する（keep にある ID は残す）。

        実機での様子: 担当ごとに Copilot の会話が増えていき、作業が終わっても Copilot 側の履歴に残り続けた。
        呼び出し元（agent-workbench）が、作業の終了・停止時に「作業 ID/」を prefix にして頼む。
        """
        if not isinstance(prefix, str) or len(prefix.strip()) < 4 or len(prefix) > 200:
            raise BadRequest("prefix（会話 ID の先頭。4 文字以上）が必要です")
        keep = {str(k) for k in (keep or []) if isinstance(k, str)}
        result = {"ok": True, "sessions": 0, "deleted": 0, "kept": 0, "not_deleted": []}
        for session in self.store.with_prefix(prefix):
            result["sessions"] += 1
            if session.key in keep or not session.lock.acquire(blocking=False):
                result["kept"] += 1
                continue
            try:
                if session.closed:
                    continue
                if session.pending:
                    # 保留中の内容を明示的に破棄して担当を解放する。確認できない会話の削除操作はしない。
                    worker = self.pool.acquire(session.id, 0, grow=False)
                    try:
                        worker.discard_pending_reply()
                    finally:
                        self.pool.release(worker, detach=True)
                    done, why = False, "送信結果を確認できないため、Copilot 側の会話は残しました"
                else:
                    done, why = self._delete_chat(session)
                session.closed = True
                self.store.remove(session)
                self.requests.forget(session.key)
            finally:
                session.lock.release()
            if done:
                result["deleted"] += 1
            else:
                result["not_deleted"].append({"session": session.id, "reason": why[:200]})
            print(f"[{session.id}] 会話を閉じました（Copilot 側の会話: {'削除' if done else '残っています - ' + why}）", flush=True)
        return result

    def _delete_chat(self, session) -> tuple[bool, str]:
        if not self.cfg.delete_chats_on_request:
            return False, "設定（delete_chats_on_request）で、削除しないことになっています"
        if not session.turns:
            return False, "まだ何も送っていない会話です"
        try:
            worker = self.pool.acquire(session.id, 30)
        except BridgeError as e:
            return False, str(e)
        try:
            if not worker.resumed and not (session.chat_address and worker.open_chat(session.chat_address)):
                return False, "元の会話がどのウインドウにも開いておらず、開き直せませんでした"
            return worker.delete_current_chat()
        except Exception as e:  # noqa: BLE001
            return False, f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"
        finally:
            self.pool.release(worker, detach=True)

    def _model_label(self, name) -> str | None:
        """API の model 名を Copilot 画面のモデル表示名にする（config.models）。無ければ切り替えない。"""
        if not name or not self.cfg.models:
            return None
        name = str(name)
        if name in self.cfg.models:
            return str(self.cfg.models[name]) or None
        low = name.lower()
        for key, label in self.cfg.models.items():
            if str(key).lower() == low or str(label).lower() == low:
                return str(label) or None
        return None

    def _model_candidates(self, name) -> list:
        """要求されたモデルを先頭に、model_fallbacks の順で続ける候補列（冷却中のものは後ろへ回す）。
        表示名の対応（config.models）が無いときは [None]（切り替えない）。"""
        first = self._model_label(name)
        chain = [first] if first else []
        for item in self.cfg.model_fallbacks or []:
            label = self._model_label(item)
            if label and label not in chain:
                chain.append(label)
        if not chain:
            return [None]
        now = time.time()
        with self._cool_lock:
            cool = [c for c in chain if self._cooldown.get(c, 0) > now]
            warm = [c for c in chain if c not in cool]
        if cool and warm:
            print(f"モデル {cool} は冷却中のため後回しにします", flush=True)
        return warm + cool

    def _mark_cooldown(self, label, exhausted: bool = False) -> None:
        """詰まったモデルを冷却する。規定回数続いたら「今日の枠切れ」として日付が変わるまで外す。

        exhausted: 画面に利用上限の表示が出た。回数を待たず、日付が変わるまで外す。
        """
        if not label:
            return
        with self._cool_lock:
            n = self._stalls.get(label, 0) + 1
            self._stalls[label] = n
            limit = int(self.cfg.model_exhaust_after or 0)
            if exhausted or (limit and n >= limit):
                until = _next_midnight()
                self._cooldown[label] = until
                print(f"モデル「{label}」は{'利用上限の表示が出た' if exhausted else f' {n} 回続けて詰まった'}ため、今日の枠切れとみなし日付が変わるまで"
                      f"（{time.strftime('%m/%d %H:%M', time.localtime(until))}）使いません", flush=True)
                return
            if self.cfg.model_cooldown_sec:
                self._cooldown[label] = time.time() + float(self.cfg.model_cooldown_sec)
                print(f"モデル「{label}」を {self.cfg.model_cooldown_sec:.0f} 秒のあいだ使いません（詰まり {n} 回目）", flush=True)

    def _mark_ok(self, label) -> None:
        """正常に返事が返ったら、そのモデルの詰まり回数をリセットする。"""
        if not label:
            return
        with self._cool_lock:
            self._stalls.pop(label, None)

    def model_ids(self) -> list[str]:
        ids = [self.cfg.model_name] + [str(k) for k in self.cfg.models.keys() if str(k) != self.cfg.model_name]
        return ids

    def _completion(self, body: dict, assistant: dict, calls: list) -> dict:
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": body.get("model") or self.cfg.model_name,
            "choices": [{"index": 0, "message": assistant,
                         "finish_reason": "tool_calls" if calls else "stop"}],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }

    def _log_root(self) -> Path | None:
        if not self.cfg.log_dir:
            return None
        p = Path(self.cfg.log_dir)
        return p if p.is_absolute() else Path(__file__).resolve().parent / p

    def _log(self, rec: dict, session=None) -> None:
        """全往復を jsonl に、会話ごとの全文を sessions/<日時>_<会話>.md に残す（Copilot 側の履歴を消しても手元に残る）。"""
        root = self._log_root()
        if root is None:
            return
        rec["time"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        with self._log_lock:
            root.mkdir(parents=True, exist_ok=True)
            with (root / (time.strftime("%Y%m%d") + ".jsonl")).open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            if session is not None:
                sdir = root / "sessions"
                sdir.mkdir(parents=True, exist_ok=True)
                stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(session.created))
                path = sdir / f"{stamp}_{session.id}.md"
                new = not path.exists()
                with path.open("a", encoding="utf-8") as f:
                    if new:
                        f.write(f"# 会話 {session.id}（開始 {stamp}）\n\n")
                    f.write(f"## 往復 {session.turns}（{rec['time']} / {rec.get('worker')} / "
                            f"{'新規（' + str(rec.get('fresh_reason') or '') + '）' if rec.get('fresh') else '続き（指示を更新）' if rec.get('instructions_updated') else '続き'} / 言い直し {rec.get('nudges', 0)} / "
                            f"{rec.get('latency_sec')} 秒）\n\n### 送信\n\n{rec.get('sent', '')}\n\n"
                            f"### 回答\n\n{rec.get('reply', '')}\n\n")

    def status(self) -> dict:
        return {"version": __version__, "backend": self.cfg.backend, "model": self.cfg.model_name,
                "uptime_sec": round(time.time() - self.started),
                "program": {"as_distributed": integrity.same(self.integrity),
                            **{key: list(self.integrity.get(key) or [])
                               for key in ("changed", "missing", "added", "broken")}},
                "windows": self.pool.describe(),
                "cooldown": {k: round(v - time.time()) for k, v in self._cooldown.items() if v > time.time()},
                "stalls": dict(self._stalls),
                "sessions": [s.to_dict() for s in self.store.all()]}


# ---------------------------------------------------------------- HTTP

def make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # noqa: D401
            sys.stderr.write("%s - %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

        def _json(self, code: int, obj) -> None:
            data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _error(self, code: int, message: str, kind: str = "server_error", reason: str = "") -> None:
            # reason: 理由を表す短い語（BridgeError.code）。呼び出し元は文を画面に出さないので、理由はここで伝える
            self._json(code, {"error": {"message": message, "type": kind, "code": reason or code}})

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in ("/health", "/"):
                self._json(200, {"ok": True, "version": __version__})
            elif path == "/v1/models":
                self._json(200, {"object": "list", "data": [
                    {"id": mid, "object": "model", "created": int(bridge.started), "owned_by": "copilot-bridge"}
                    for mid in bridge.model_ids()]})
            elif path == "/status":
                self._json(200, bridge.status())
            else:
                self._error(404, f"not found: {path}", "invalid_request_error")

        def do_POST(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path not in ("/v1/chat/completions", "/chat/completions", "/v1/conversations/close"):
                return self._error(404, f"not found: {path}", "invalid_request_error")
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except (ValueError, json.JSONDecodeError) as e:
                return self._error(400, f"JSON を読めません: {e}", "invalid_request_error")
            if path == "/v1/conversations/close":
                try:
                    return self._json(200, bridge.close_conversations(body.get("prefix"), body.get("keep")))
                except BadRequest as e:
                    return self._error(400, str(e), "invalid_request_error")
                except Exception as e:  # noqa: BLE001
                    return self._error(500, f"{type(e).__name__}: {e}")
            # 呼び出し元が会話 ID を付けてくれれば、指紋の推測ではなく確実に続きを結びつける
            key = (self.headers.get("X-Conversation-Id") or self.headers.get("X-Session-Id") or "").strip() or None
            # 呼び出し元が暖機を頼んでいるか（設定 warmup が client のときだけ効く）
            asked = (self.headers.get("X-Bridge-Warmup") or "").strip().lower() in ("1", "true", "yes", "on")
            # 呼び出し元が自分の書式を持つか（設定 own_format が client のときだけ効く）
            own = (self.headers.get("X-Bridge-Format") or "").strip().lower() == "own"
            try:
                result = bridge.complete(body, conversation_key=key, warmup=asked, own_format=own,
                                         request_id=self.headers.get("Idempotency-Key"),
                                         diagnostics=(self.headers.get("X-Bridge-Diagnostics") or "").strip() == "1")
            except BadRequest as e:
                return self._error(400, str(e), "invalid_request_error")
            except BridgeError as e:
                if e.code == "usage_limit":
                    return self._error(429, str(e), "rate_limit_error", reason=e.code)
                if e.code == "security_check_required":
                    return self._error(403, str(e), "permission_error", reason=e.code)
                if e.code in ("conversation_unavailable", "submission_uncertain", "reply_unconfirmed",
                              "duplicate_in_progress", "idempotency_conflict", "dedupe_busy"):
                    return self._error(422, str(e), reason=e.code)
                return self._error(503, str(e), reason=str(getattr(e, "code", "") or ""))
            except Exception as e:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                return self._error(500, f"{type(e).__name__}: {e}")
            if body.get("stream"):
                return self._stream(result)
            self._json(200, result)

        def _stream(self, result: dict) -> None:
            """回答が出そろってから SSE で流す（途中経過は無い）。"""
            msg = result["choices"][0]["message"]
            base = {"id": result["id"], "object": "chat.completion.chunk",
                    "created": result["created"], "model": result["model"]}
            chunks = [{"role": "assistant", "content": ""}]
            if msg.get("content"):
                chunks.append({"content": msg["content"]})
            if msg.get("tool_calls"):
                chunks.append({"tool_calls": [dict(tc, index=i) for i, tc in enumerate(msg["tool_calls"])]})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "close")
            self.end_headers()
            for delta in chunks:
                self._sse(dict(base, choices=[{"index": 0, "delta": delta, "finish_reason": None}]))
            if "bridge_diagnostics" in result:
                base["bridge_diagnostics"] = result["bridge_diagnostics"]
            self._sse(dict(base, choices=[{"index": 0, "delta": {},
                                           "finish_reason": result["choices"][0]["finish_reason"]}],
                           usage=result["usage"]))
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def _sse(self, obj: dict) -> None:
            self.wfile.write(("data: " + json.dumps(obj, ensure_ascii=False) + "\n\n").encode("utf-8"))
            self.wfile.flush()

    return Handler


def serve(cfg, *, ready=None):
    bridge = Bridge(cfg)
    bridge.start()
    httpd = ThreadingHTTPServer((cfg.host, cfg.port), make_handler(bridge))
    httpd.daemon_threads = True
    if ready is not None:
        ready(httpd, bridge)
    print(f"Copilot Bridge v{__version__}  http://{cfg.host}:{httpd.server_address[1]}/v1  "
          f"backend={cfg.backend} windows={len(bridge.pool.workers)}", flush=True)
    if not integrity.same(bridge.integrity):
        print("注意: このフォルダのプログラムは、配布版と違います。\n  "
              + integrity.summary(bridge.integrity).replace("\n", "\n  ")
              + "\n  動きがおかしいときは  python tools/verify.py  で確かめ、README の「動かなくなったとき」で元に戻してください",
              flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        bridge.close()


def main(argv=None):
    p = argparse.ArgumentParser(description="Copilot Bridge: M365 Copilot を OpenAI 互換 API にする")
    p.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.json"))
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.add_argument("--backend", choices=["edge", "fake"])
    p.add_argument("--windows", type=int)
    p.add_argument("--driver-path", dest="driver_path")
    p.add_argument("--chat-url", dest="chat_url")
    p.add_argument("--profile-mode", dest="profile_mode",
                   choices=["auto", "separate", "temp", "bare", "manager"])
    p.add_argument("--input-mode", dest="input_mode", choices=["auto", "js", "paste", "keys", "cdp"])
    p.add_argument("--read-mode", dest="read_mode", choices=["clipboard", "dom", "auto"])
    p.add_argument("--headless", dest="headless", action="store_const", const=True, default=None,
                   help="Edge を画面なしで動かす（read_mode は dom 推奨）")
    p.add_argument("--prompt-lang", dest="prompt_lang", choices=["ja", "en"], help="規則文の言語")
    p.add_argument("--own-format", dest="own_format", choices=["client", "off"],
                   help="呼び出し元が自分の書式を持つとき、この中継の書式を付けない（client=頼まれたときだけ）")
    p.add_argument("--warmup", choices=["client", "always", "off"],
                   help="新しい会話で決まりだけを先に送る（client=呼び出し元が頼んだときだけ）")
    p.add_argument("--log-dir", dest="log_dir")
    a = p.parse_args(argv)
    cfg = load_config(a.config, {k: v for k, v in vars(a).items() if k != "config"})
    serve(cfg)


if __name__ == "__main__":
    main()

"""LLM クライアント（ローカル / クラウドの切替とデータ区分ポリシーの強制）。

対応プロバイダ:
  - openai   : OpenAI 互換 API 全般（Ollama / LM Studio / vLLM / llama.cpp / OpenAI /
               Gemini の OpenAI 互換エンドポイント等）。標準ライブラリの urllib で呼ぶ
  - azure    : Azure OpenAI（/openai/deployments/<deployment>/…?api-version=）
  - anthropic: Claude（公式 SDK ``anthropic`` を使用。``pip install anthropic``）

すべての呼び出しは ``sensitivity``（扱うデータの区分 internal / public）を伴い、
cloud プロファイルへ internal データを送ろうとすると PolicyError を送出する。
"""
from __future__ import annotations

import http.client
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from typing import Iterator

from .config import chat_ready, embed_ready

# Claude の server-side refusal fallback（"default" 指定）に対応するモデル
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1"}
_NO_LOGPROBS: set = set()        # logprobs を拒否した接続先（base_url, model）
_THINK_BLOCK_RE = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL | re.IGNORECASE)


class LLMError(RuntimeError):
    """接続・API エラー。UI にそのまま表示できる日本語メッセージを持つ。

    kind（取り込みでやり直すかの判断に使う）:
      transient … タイムアウト・接続断・HTTP 5xx / 429 など、待てば通る見込みがある
      config    … 認証・モデル名・URL の誤り・ポリシー違反など、設定を直さない限り通らない
      request   … その依頼だけの問題（文脈長の超過など HTTP 400 系）。次のチャンクは通る見込みがある
      other     … それ以外
    """

    def __init__(self, message: str = "", *, kind: str = "other", status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


class PolicyError(LLMError):
    """データ区分ポリシー違反（社外秘データをクラウドへ送ろうとした）。"""

    def __init__(self, message: str = ""):
        super().__init__(message, kind="config")


TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


def connection_error(e: Exception, during: str = "") -> LLMError:
    """接続・受信の失敗（タイムアウト・切断）を「やり直せる」エラーにする。"""
    what = "タイムアウト" if isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in str(e) else str(e)
    return LLMError(f"LLM に接続できません{during}: {what}", kind="transient")


def no_think_model(model: str) -> bool:
    """思考を /no_think で止められるモデル（Qwen3 の思考切り替え型）か。"""
    return "qwen3" in (model or "").lower().replace("-", "").replace("_", "")


# 調査で思考を止める方法（v0.27.0。プロファイルの「調査での思考: 止める」。計画・抜き出しの呼び出しにだけ付ける）
THINK_METHODS = {
    "none": "思考を使わない呼び出しです（止める必要はありません）",
    "cannot": "このモデルは思考を止められません。上限を広げて読みます",
    "no_think": "Qwen3 系: プロンプトの末尾に /no_think を付けます",
    "ollama": "Ollama: think: false を送ります",
    "effort": "OpenAI 互換: reasoning_effort: low を送ります（受け付けないモデルでは外して送り直します）",
    "template": "vLLM など: chat_template_kwargs の enable_thinking: false を送ります（受け付けないサーバーでは外して送り直します）",
}
THINK_KEYS = ("think", "reasoning_effort", "chat_template_kwargs")
_CANNOT_RE = re.compile(r"deepseek[-_ ]?r1|deepseek-reasoner|qwq|(?:^|[-_/:])r1(?:[-_:.]|$)|reasoning", re.IGNORECASE)
_NO_THINK_PARAMS: set[tuple] = set()          # 思考を止める指定を受け付けなかった (接続先, モデル, 指定)
_NO_THINK_LOCK = threading.Lock()


def think_method(p: dict, model: str = "") -> str:
    """プロファイル p・モデルで思考を止める方法（THINK_METHODS のキー）。"""
    model = model or p.get("model") or ""
    if p.get("provider") == "anthropic":
        return "none"
    if _CANNOT_RE.search(model):
        return "cannot"
    if no_think_model(model):
        return "no_think"
    base = (p.get("base_url") or "").lower()
    if ":11434" in base or "ollama" in base:
        return "ollama"
    if p.get("provider") == "azure" or "api.openai.com" in base:
        return "effort"
    return "template"


def think_off_params(p: dict, model: str = "") -> dict:
    """思考を止めるために payload に足す項目（/no_think はプロンプトに足すので含めない）。受け付けなかった項目は外す。"""
    method = think_method(p, model)
    extra = {"ollama": {"think": False}, "effort": {"reasoning_effort": "low"},
             "template": {"chat_template_kwargs": {"enable_thinking": False}}}.get(method, {})
    key = ((p.get("base_url") or "").rstrip("/"), model or p.get("model") or "")
    with _NO_THINK_LOCK:
        return {k: v for k, v in extra.items() if key + (k,) not in _NO_THINK_PARAMS}


def _drop_think(p: dict, payload: dict, err: Exception) -> bool:
    """思考を止める指定を受け付けない接続先（HTTP 400 などでその項目の名前を返した）: 外して覚える。外したら True。"""
    msg = str(err).lower()
    hit = [k for k in THINK_KEYS if k in payload and (k in msg or "unrecognized" in msg or "extra" in msg
                                                      or "unknown" in msg or "not permitted" in msg)]
    if not hit:
        return False
    key = ((p.get("base_url") or "").rstrip("/"), payload.get("model") or p.get("model") or "")
    with _NO_THINK_LOCK:
        for k in hit:
            _NO_THINK_PARAMS.add(key + (k,))
    for k in hit:
        payload.pop(k, None)
    return True


def json_failure_reason(info: dict, text: str) -> str:
    """JSON を取り出せなかった理由（画面・警告に出す）。"""
    limit = info.get("max_tokens")
    limit = f"{limit:,}" if isinstance(limit, int) else limit
    if info["finish"] == "repetition":
        where = "思考" if info["think_chars"] > info["content_chars"] else "出力"
        return f"{where}が同じ内容の繰り返しに入ったため打ち切りました"
    if info["finish"] == "length":
        if info["think_chars"] and info["content_chars"] < 20:
            return (f"思考だけで出力の上限（{limit} トークン）に達し、JSON が出る前に切れました"
                    "（推論モデル。設定 › LLM の Max Tokens を増やすか、思考の短いモデルにしてください）")
        return f"出力の上限（{limit} トークン）で切れ、JSON を復元できませんでした"
    if not text.strip():
        return "応答が空でした"
    return f"JSON ではない文章が返りました（冒頭: {text.strip()[:40]}）"



def think_cut(info: dict) -> bool:
    """推論モデルが思考だけで出力の上限に達し、答え（JSON・文）がほとんど出なかったか。"""
    return info.get("finish") == "length" and bool(info.get("think_chars")) and info.get("content_chars", 0) < 20


def classify_failure(info: dict | None = None, err: Exception | None = None) -> dict:
    """LLM の失敗を「設定で直るもの」（kind=config）と「たまたまのもの」（kind=chance）に分ける（v0.24.0）。
    調査は、設定で直る失敗が 2 回・どちらでも 3 回続いたら止めて、reason（何が起きたか）と fix（直し方）を出す。
    setting は画面の［設定を開く］で開く所（llm.max_tokens / llm.timeout / llm / research.batch）。"""
    if err is not None:
        msg = str(err)
        kind = getattr(err, "kind", "other")
        if kind == "config":
            return {"kind": "config", "reason": msg, "setting": "llm",
                    "fix": "設定 › LLM の接続先（Base URL）・モデル名・API キーを確かめてください"}
        if kind == "transient":
            if "タイムアウト" in msg or "timed out" in msg:
                return {"kind": "config", "reason": msg, "setting": "llm.timeout",
                        "fix": "LLM の 1 回の答えが Timeout までに返りません。設定 › LLM の Timeout を延ばすか、"
                               "深さを浅くするか、軽いモデルにしてください"}
            return {"kind": "config", "reason": msg, "setting": "llm",
                    "fix": "LLM のサーバー（Ollama・LM Studio・vLLM など）が動いているか、"
                           "設定 › LLM の接続先（Base URL）が合っているかを確かめてください"}
        if kind == "request" and re.search(r"context|token|length|too long|長", msg, re.IGNORECASE):
            return {"kind": "config", "reason": msg, "setting": "research.batch",
                    "fix": "LLM に送った文が長すぎます。設定 › 調査 の「事実の抜き出し 1 回で LLM に渡す段落の数」を"
                           "減らすか、設定 › LLM の Context Window を LLM の実際の値に合わせてください"}
        return {"kind": "chance", "reason": msg, "setting": "llm",
                "fix": "LLM の呼び出しが続けて失敗しました。LLM のサーバーの記録（ログ）を確かめてください"}
    info = info or {}
    reason = info.get("reason") or "結果（JSON）を読み取れませんでした"
    if think_cut(info):
        limit = info.get("max_tokens")
        now = f"（いま {limit:,} トークンまで使いました）" if isinstance(limit, int) else ""
        reason = re.sub(r"（推論モデル。[^（）]*）\s*$", "", reason)     # 直し方は fix に書くので、理由からは外す
        return {"kind": "config", "reason": reason, "setting": "llm.max_tokens",
                "fix": f"設定 › LLM › 詳細設定の Max Tokens と Context Window を増やすか{now}、"
                       "思考を止められるモデル（Qwen3 など）か思考の短いモデルに替えてください"}
    return {"kind": "chance", "reason": reason, "setting": "research.batch",
            "fix": "LLM の答えが続けて JSON になりませんでした。設定 › 調査 の「事実の抜き出し 1 回で LLM に渡す段落の数」を"
                   "減らすか、指示に従いやすいモデルに替えてください"}

# 推論モデルが思考だけで出力の上限に達したら、上限を広げて 1 回だけやり直す（v0.21.1）。
# 広げた上限は接続先・モデルごとに覚え、次の呼び出しから最初に使う（同じ空振りを繰り返さない）。
GROW_MAX = 16384
_GROWN: dict[tuple, int] = {}
_GROWN_LOCK = threading.Lock()


def _grow_key(p: dict, model: str) -> tuple:
    return (p.get("provider") or "", (p.get("base_url") or "").rstrip("/"), model or "")


def grown_limit(p: dict, model: str) -> int:
    """この接続先・モデルで広げて覚えている上限（無ければ 0）。"""
    with _GROWN_LOCK:
        return _GROWN.get(_grow_key(p, model), 0)


def _remember_grown(p: dict, model: str, limit: int) -> None:
    with _GROWN_LOCK:
        key = _grow_key(p, model)
        _GROWN[key] = max(_GROWN.get(key, 0), int(limit))


def grow_cap(p: dict, prompt_chars: int) -> int:
    """広げてよい上限: GROW_MAX と、Context Window から送る文の分（1 字 ≒ 1 トークンと多めに見る）を引いた残り。"""
    room = int(p.get("context_window") or 32768) - int(prompt_chars) - 512
    return max(0, min(GROW_MAX, room))


def strip_think(text: str) -> str:
    """推論モデルの <think>…</think>（閉じタグだけ・未閉じも）を除去する。"""
    if not text:
        return ""
    out = _THINK_BLOCK_RE.sub("", text)
    low = out.lower()
    for tag in ("</think>", "</thinking>"):
        idx = low.rfind(tag)
        if idx != -1:
            out = out[idx + len(tag):]
            break
    m = re.search(r"<think(?:ing)?>", out, re.IGNORECASE)
    if m:
        out = out[:m.start()]
    return out.strip()


class _ThinkFilter:
    """ストリーミング中の <think>…</think> を取り除くフィルタ。"""

    def __init__(self):
        self.buf = ""
        self.inside = False
        self.started = False

    def feed(self, piece: str) -> str:
        self.buf += piece
        out = ""
        while self.buf:
            low = self.buf.lower()
            if self.inside:
                idx = low.find("</think")
                if idx == -1:
                    self.buf = self.buf[-12:]
                    return out
                end = low.find(">", idx)
                if end == -1:
                    return out
                self.buf = self.buf[end + 1:]
                self.inside = False
                continue
            idx = low.find("<think")
            if idx == -1:
                # 閉じタグだけが来る場合（テンプレートが開始タグを消費）にも備える
                cidx = low.find("</think")
                if cidx != -1 and not self.started:
                    end = low.find(">", cidx)
                    if end == -1:
                        return out
                    self.buf = self.buf[end + 1:]
                    out = ""
                    continue
                safe = len(self.buf) - 8          # タグの途中で切れている可能性を残す
                if safe > 0:
                    out += self.buf[:safe]
                    self.started = self.started or bool(self.buf[:safe].strip())
                    self.buf = self.buf[safe:]
                return out
            out += self.buf[:idx]
            end = low.find(">", idx)
            if end == -1:
                self.buf = self.buf[idx:]
                return out
            self.buf = self.buf[end + 1:]
            self.inside = True
        return out

    def flush(self) -> str:
        rest = "" if self.inside else self.buf
        self.buf = ""
        return rest


class LLM:
    """設定（2プロファイル）を受けて chat / stream / embed を提供する。統計も集計する。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self._lock = threading.Lock()
        self.stats = {"calls": {"local": 0, "cloud": 0}, "embed_texts": 0,
                      "prompt_chars": 0, "completion_chars": 0, "seconds": 0.0}

    # ------------------------------------------------------------ ポリシー
    def guard(self, profile: str, sensitivity: str) -> None:
        if profile not in ("local", "cloud"):
            raise LLMError(f"不明なプロファイルです: {profile}")
        if profile == "cloud" and sensitivity != "public":
            raise PolicyError("社外秘（internal）のデータはクラウド LLM へ送信できません"
                              "（文書の区分を「公開」にするか、ローカル LLM を設定してください）")

    def ready(self, profile: str) -> bool:
        return chat_ready(self.cfg, profile)

    def embed_ready(self, profile: str) -> bool:
        return embed_ready(self.cfg, profile)

    def _prof(self, profile: str) -> dict:
        return self.cfg["profiles"][profile]

    def _count(self, profile: str, prompt_chars: int, completion: str, started: float):
        with self._lock:
            self.stats["calls"][profile] += 1
            self.stats["prompt_chars"] += prompt_chars
            self.stats["completion_chars"] += len(completion)
            self.stats["seconds"] += time.time() - started

    # ------------------------------------------------------------ chat
    def chat(self, profile: str, prompt: str | list[dict], *, sensitivity: str,
             system: str = "", max_tokens: int | None = None, purpose: str = "answer") -> str:
        """回答テキスト（think 除去済み）を返す。prompt は文字列か messages 配列。"""
        self.guard(profile, sensitivity)
        if not self.ready(profile):
            raise LLMError(f"{_label(profile)} LLM が未設定です（設定タブで接続先とモデルを登録してください）",
                           kind="config")
        messages = _as_messages(prompt)
        started = time.time()
        p = self._prof(profile)
        sent = sum(len(m["content"]) for m in messages) + len(system)
        if p["provider"] == "anthropic":
            text = strip_think("".join(self._anthropic(p, messages, system, max_tokens, purpose, stream=False)))
        else:
            text = self._chat_growing(p, messages, system, max_tokens, purpose, sent)
        self._count(profile, sent, text, started)
        return text

    def _chat_growing(self, p: dict, messages: list[dict], system: str, max_tokens: int | None, purpose: str,
                      sent: int) -> str:
        """OpenAI 互換・Azure の chat。推論モデルが思考だけで上限に達して答えが空なら、chat_json と同じく上限を
        2 倍（GROW_MAX と Context Window の残りまで）に広げて 1 回やり直し、広げた上限を覚える（v0.24.0。
        相談の判定・根拠チェックなど上限 1,024 の短い呼び出しが、思考で使い切って空になっていた）。
        広げて覚えた上限があれば、呼び出し側の上限より大きいときは最初からそれを使う。"""
        model = p.get("model") or ""
        if purpose == "ingest" and p.get("ingest_model") and p["provider"] != "azure":
            model = p["ingest_model"]
        cap = grow_cap(p, sent)
        limit = int(max_tokens or p.get("max_tokens") or 4096)
        limit = max(limit, min(grown_limit(p, model), cap))
        raw, finish, think = self._openai_chat_full(p, messages, system, limit, purpose)
        text = strip_think(raw)
        think += max(0, len(raw) - len(text))
        if think_cut({"finish": finish, "think_chars": think, "content_chars": len(text.strip())}):
            wider = min(cap, limit * 2)
            if wider >= limit + 512:
                _remember_grown(p, model, wider)
                try:
                    raw2, _, _ = self._openai_chat_full(p, messages, system, wider, purpose)
                except LLMError as e:
                    if e.kind == "transient":
                        raise
                else:
                    text = strip_think(raw2)
        return text

    def _openai_chat_full(self, p, messages, system, max_tokens, purpose) -> tuple[str, str, int]:
        """(本文, finish_reason, 思考欄の字数)。思考欄は reasoning_content / reasoning。"""
        url, headers, payload = self._payload(p, messages, system, max_tokens, purpose)
        data = self._post_adaptive(p, url, payload, headers)
        choices = data.get("choices") or []
        ch = choices[0] if choices else {}
        msg = ch.get("message") or {}
        think = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        return msg.get("content") or "", ch.get("finish_reason") or "stop", len(think)

    def stream(self, profile: str, prompt: str | list[dict], *, sensitivity: str,
               system: str = "", max_tokens: int | None = None,
               purpose: str = "answer") -> Iterator[str]:
        """回答をトークン（断片）単位で返すジェネレータ。think は除去される。"""
        self.guard(profile, sensitivity)
        if not self.ready(profile):
            raise LLMError(f"{_label(profile)} LLM が未設定です（設定タブで接続先とモデルを登録してください）",
                           kind="config")
        messages = _as_messages(prompt)
        p = self._prof(profile)
        started = time.time()
        produced = []
        filt = _ThinkFilter()
        if p["provider"] == "anthropic":
            source = self._anthropic(p, messages, system, max_tokens, purpose, stream=True)
        else:
            source = self._openai_stream(p, messages, system, max_tokens, purpose)
        for piece in source:
            out = filt.feed(piece)
            if out:
                produced.append(out)
                yield out
        rest = filt.flush()
        if rest:
            produced.append(rest)
            yield rest
        self._count(profile, sum(len(m["content"]) for m in messages) + len(system),
                    "".join(produced), started)

    def chat_json(self, profile: str, prompt: str, *, sensitivity: str, system: str = "",
                  max_tokens: int | None = None, purpose: str = "ingest",
                  temperature: float | None = None, on_progress=None, timeout: float | None = None,
                  think: bool | None = None):
        """JSON を書かせる呼び出し。(解析結果 or None, 情報) を返す（rag-orchestrator の chat_json と同じ考え方）。

        ローカル LLM は JSON を書き終えても説明を続けたり、同じ行を繰り返したり、考え続けたりして、
        出力の上限まで止まらないことがある。そこで OpenAI 互換・Azure では:
          - ストリーミングで受け取り、JSON が閉じたら・同じ内容の繰り返しに入ったら打ち切る
          - Qwen3 系には /no_think を付けて思考を止める
          - 上限で切れた JSON からは、書けた要素までを取り出す
        Claude（公式 SDK）は JSON を閉じて止まるので、通常の呼び出しのまま。
        受信の途中で切れた・止まったとき（タイムアウト）は、書けた分から JSON を取り出せればそれを使い、
        取り出せなければ「やり直せる」LLMError（kind=transient）にする。timeout は1回の待ち時間の上書き。

        出力の上限は、呼び出し側の max_tokens と設定の Max Tokens の大きい方（v0.21.1。以前は呼び出し側の
        2048 などが設定より優先され、設定を増やしても効かなかった）。推論モデルが思考だけで上限に達して
        JSON が出なかったときは、上限を 2 倍（GROW_MAX と Context Window の残りまで）に広げて 1 回だけ
        やり直し、広げた上限を接続先・モデルごとに覚えて次から使う。広げたときは info["grown"] = [前, 後]。

        think=False（v0.27.0。調査の「思考を止める」）: LLM に合わせて思考を止める指定を付ける（think_method）。
        info["think_method"] に止め方を残す。None は何も付けない（Qwen3 の /no_think はいままでどおり付ける）。
        """
        self.guard(profile, sensitivity)
        if not self.ready(profile):
            raise LLMError(f"{_label(profile)} LLM が未設定です（設定タブで接続先とモデルを登録してください）",
                           kind="config")
        p = self._prof(profile)
        model = p.get("model") or ""
        if purpose == "ingest" and p.get("ingest_model") and p["provider"] != "azure":
            model = p["ingest_model"]
        if no_think_model(model) and "/no_think" not in prompt:
            prompt = prompt + "\n\n/no_think"
        # 上限は「呼び出し側の指定・設定の Max Tokens・広げて覚えた上限」の大きい方。
        # JSON が閉じた所・繰り返しに入った所で打ち切るので、上限を大きくしても普段の時間は変わらない
        cap = grow_cap(p, len(prompt) + len(system))
        limit = max(int(max_tokens or 0), int(p.get("max_tokens") or 4096), min(grown_limit(p, model), cap))
        args = (profile, p, prompt, system, sensitivity, purpose, temperature, on_progress, timeout, model, think)
        data, info = self._chat_json_once(*args, limit)
        if data is None and info["finish"] == "length" and info["think_chars"] > info["content_chars"]:
            wider = min(cap, limit * 2)
            if wider >= limit + 512:
                first = info
                _remember_grown(p, model, wider)       # 広げても足りなくても、次からはこの上限で始める
                try:
                    data, info = self._chat_json_once(*args, wider)
                except LLMError as e:
                    if e.kind == "transient":         # 待てば通る → 呼び出し側（Patient）がやり直す。次は広げた上限で始まる
                        raise
                    data, info = None, first          # 広げた呼び出しを受け付けない（文脈の長さ超過など）→ 最初の結果
                else:
                    info["seconds"] = round(info["seconds"] + first["seconds"], 1)
                    if data is None:
                        info["reason"] = (f"思考だけで出力の上限に達したため {limit:,} → {wider:,} トークンに"
                                          f"広げてやり直しましたが、{info['reason']}")
                info["grown"] = [limit, wider]
        if think is False:
            info["think_method"] = think_method(p, model)
        return data, info

    def _chat_json_once(self, profile, p, prompt, system, sensitivity, purpose, temperature, on_progress,
                        timeout, model, think, limit: int):
        """chat_json の 1 回分（上限 limit トークン）。"""
        from .textutil import extract_json, salvage_json

        started = time.time()
        finish, reasoning, content, interrupted = "stop", "", "", ""
        if p["provider"] == "anthropic":
            text = self.chat(profile, prompt, sensitivity=sensitivity, system=system,
                             max_tokens=limit, purpose=purpose)
            think_chars = 0
        else:
            messages = _as_messages(prompt)
            url, headers, payload = self._payload(p, messages, system, limit, purpose)
            if temperature is not None:
                payload["temperature"] = temperature
            if think is False:
                payload.update(think_off_params(p, payload.get("model") or model))
            payload["stream"] = True
            try:
                try:
                    res = self._request(p, url, payload, headers, timeout=timeout)
                except urllib.error.HTTPError as e:
                    err = _http_error(e)              # 本文はここで読む（2 回は読めない）
                    if err.status == 400 and _drop_think(p, payload, err):
                        res = self._request(p, url, payload, headers, timeout=timeout)   # 止める指定を外して送り直す
                    else:
                        raise _Answered(err) from e
            except (urllib.error.HTTPError, _Answered) as e:
                err = e.err if isinstance(e, _Answered) else _http_error(e)
                if "stream" not in str(err).lower():
                    raise err from e
                payload.pop("stream", None)                  # ストリーム非対応 → 一括
                res = None
                data = self._post_adaptive(p, url, payload, headers)
                ch = (data.get("choices") or [{}])[0]
                msg = ch.get("message") or {}
                content = msg.get("content") or ""
                reasoning = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
                finish = ch.get("finish_reason") or "stop"
            except (urllib.error.URLError, socket.timeout, OSError) as e:
                raise connection_error(e) from e
            if res is not None:
                got = {"content": "", "reasoning": "", "finish": "stop"}
                try:
                    with res:
                        _collect_json_stream(res, got, started, on_progress)
                except (socket.timeout, OSError, http.client.HTTPException, ValueError) as e:
                    interrupted = str(connection_error(e, "（受信の途中）"))
                    got["finish"] = "interrupted"
                content, reasoning, finish = got["content"], got["reasoning"], got["finish"]
            text = strip_think(content)
            think_chars = len(reasoning) + max(0, len(content) - len(text))   # 思考欄＋本文中の <think>
            self._count(profile, len(prompt) + len(system), text, started)
        data = extract_json(text)
        salvaged = False
        if data is None:
            data = salvage_json(text)
            salvaged = data is not None
        info = {"finish": finish or "stop", "content_chars": len(text), "think_chars": think_chars,
                "seconds": round(time.time() - started, 1), "salvaged": salvaged, "max_tokens": limit,
                "reason": "", "text": text[:4000]}
        if data is None:
            if interrupted:                      # 途中で切れて何も取り出せない → 待ってやり直せる
                raise LLMError(f"{interrupted}（{len(content):,} 字受信した所で切れました）", kind="transient")
            info["reason"] = json_failure_reason(info, text)
        elif interrupted:
            info["salvaged"] = True
        return data, info

    def chat_logprobs(self, profile: str, prompt: str | list[dict], *, sensitivity: str,
                      system: str = "", max_tokens: int | None = None,
                      purpose: str = "router") -> tuple[str, list | None]:
        """(回答テキスト（think 未除去）, トークンごとの logprobs) を返す。

        OpenAI 互換 / Azure は logprobs（上位候補つき）を要求する。Claude や logprobs を
        受け付けない接続先は (テキスト, None)。DecisionRAG の確率スコアに使う。
        """
        self.guard(profile, sensitivity)
        if not self.ready(profile):
            raise LLMError(f"{_label(profile)} LLM が未設定です（設定タブで接続先とモデルを登録してください）",
                           kind="config")
        p = self._prof(profile)
        key = (p.get("base_url"), p.get("model"))
        if p["provider"] == "anthropic" or key in _NO_LOGPROBS:
            return self.chat(profile, prompt, sensitivity=sensitivity, system=system,
                             max_tokens=max_tokens, purpose=purpose), None
        messages = _as_messages(prompt)
        url, headers, payload = self._payload(p, messages, system, max_tokens, purpose)
        payload["logprobs"] = True
        payload["top_logprobs"] = 10
        started = time.time()
        try:
            data = self._post_adaptive(p, url, payload, headers)
        except LLMError as e:
            if "logprob" not in str(e).lower():
                raise
            _NO_LOGPROBS.add(key)                 # 次回からは logprobs を要求しない
            return self.chat(profile, prompt, sensitivity=sensitivity, system=system,
                             max_tokens=max_tokens, purpose=purpose), None
        choices = data.get("choices") or []
        choice = choices[0] if choices else {}
        text = (choice.get("message") or {}).get("content") or ""
        lp = (choice.get("logprobs") or {}).get("content") if isinstance(choice.get("logprobs"), dict) else None
        self._count(profile, sum(len(m["content"]) for m in messages) + len(system), text, started)
        return text, (lp if isinstance(lp, list) and lp else None)

    # ------------------------------------------------------------ embeddings
    def embed(self, profile: str, texts: list[str], *, sensitivity: str) -> list[list[float]]:
        self.guard(profile, sensitivity)
        if not self.embed_ready(profile):
            raise LLMError(f"{_label(profile)} の埋め込みモデルが未設定です")
        p = self._prof(profile)
        provider = p["embed_provider"] if p["embed_provider"] != "anthropic" else "openai"
        base = (p.get("embed_base_url") or p.get("base_url") or "").rstrip("/")
        key = p.get("embed_api_key") or p.get("api_key") or ""
        model = p["embed_model"]
        out: list[list[float]] = []
        for i in range(0, len(texts), 64):
            batch = [t[:6000] or " " for t in texts[i:i + 64]]
            if provider == "azure":
                url = (f"{base}/openai/deployments/{model}/embeddings"
                       f"?api-version={p.get('api_version') or '2024-10-21'}")
                data = self._post(p, url, {"input": batch}, {"api-key": key} if key else {})
            else:
                data = self._post(p, f"{base}/embeddings", {"model": model, "input": batch},
                                  {"Authorization": f"Bearer {key}"} if key else {})
            rows = data.get("data") or []
            if len(rows) != len(batch):
                raise LLMError(f"埋め込み応答の件数が不正です: {len(rows)} != {len(batch)}")
            rows.sort(key=lambda r: r.get("index", 0))
            for row in rows:
                vec = row.get("embedding")
                if not isinstance(vec, list) or not vec:
                    raise LLMError("埋め込み応答に embedding がありません")
                out.append([float(x) for x in vec])
            with self._lock:
                self.stats["embed_texts"] += len(batch)
        return out

    # ------------------------------------------------------------ OpenAI 互換 / Azure
    @staticmethod
    def _opener(p: dict) -> urllib.request.OpenerDirector:
        if not p.get("use_proxy"):
            handler = urllib.request.ProxyHandler({})
        elif p.get("proxy_url"):
            handler = urllib.request.ProxyHandler({"http": p["proxy_url"], "https": p["proxy_url"]})
        else:
            handler = urllib.request.ProxyHandler()
        return urllib.request.build_opener(handler)

    def _request(self, p: dict, url: str, payload: dict, headers: dict, timeout: float | None = None):
        hdrs = {"Content-Type": "application/json", **headers}
        req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                     method="POST", headers=hdrs)
        return self._opener(p).open(req, timeout=float(timeout or p.get("timeout") or 180))

    def _post(self, p: dict, url: str, payload: dict, headers: dict) -> dict:
        last: Exception | None = None
        for attempt in range(2):
            try:
                with self._request(p, url, payload, headers) as res:
                    return json.loads(res.read().decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as e:
                raise _http_error(e) from e
            except (urllib.error.URLError, socket.timeout, OSError, ValueError) as e:
                last = e
                if attempt == 0:
                    time.sleep(1.0)
        raise connection_error(last) from last

    def _chat_target(self, p: dict) -> tuple[str, dict, dict]:
        base = (p.get("base_url") or "").rstrip("/")
        key = p.get("api_key") or ""
        if p["provider"] == "azure":
            url = (f"{base}/openai/deployments/{p['model']}/chat/completions"
                   f"?api-version={p.get('api_version') or '2024-10-21'}")
            return url, ({"api-key": key} if key else {}), {}
        return (f"{base}/chat/completions", ({"Authorization": f"Bearer {key}"} if key else {}),
                {"model": p["model"]})

    def _payload(self, p: dict, messages: list[dict], system: str, max_tokens: int | None,
                 purpose: str) -> tuple[str, dict, dict]:
        url, headers, base_payload = self._chat_target(p)
        msgs = ([{"role": "system", "content": system}] if system else []) + messages
        payload = {**base_payload, "messages": msgs,
                   "max_tokens": int(max_tokens or p.get("max_tokens") or 4096),
                   "temperature": 0.0 if purpose != "answer" else 0.2}
        if purpose == "ingest" and p.get("ingest_model") and p["provider"] != "azure":
            payload["model"] = p["ingest_model"]
        if purpose == "ingest" and no_think_model(payload.get("model") or p.get("model") or ""):
            last = msgs[-1]
            if last.get("role") == "user" and "/no_think" not in str(last.get("content", "")):
                msgs[-1] = {**last, "content": f"{last['content']}\n\n/no_think"}
        return url, headers, payload

    def _openai_chat(self, p, messages, system, max_tokens, purpose) -> str:
        return self._openai_chat_full(p, messages, system, max_tokens, purpose)[0]

    def _post_adaptive(self, p, url, payload, headers) -> dict:
        """新しめの OpenAI モデルが max_tokens / temperature を拒否したら形を変えて再送する。"""
        for _ in range(3):
            try:
                return self._post(p, url, payload, headers)
            except LLMError as e:
                msg = str(e)
                if "max_tokens" in msg and "max_completion_tokens" not in payload:
                    payload["max_completion_tokens"] = payload.pop("max_tokens")
                    continue
                if "temperature" in msg and "temperature" in payload:
                    payload.pop("temperature")
                    continue
                raise
        return self._post(p, url, payload, headers)

    def _openai_stream(self, p, messages, system, max_tokens, purpose) -> Iterator[str]:
        url, headers, payload = self._payload(p, messages, system, max_tokens, purpose)
        payload["stream"] = True
        try:
            res = self._request(p, url, payload, headers)
        except urllib.error.HTTPError as e:
            err = _http_error(e)
            if "stream" in str(err).lower():           # ストリーム非対応サーバ → 一括
                payload.pop("stream", None)
                yield self._openai_chat(p, messages, system, max_tokens, purpose)
                return
            raise err from e
        except (urllib.error.URLError, socket.timeout, OSError) as e:
            raise connection_error(e) from e
        try:
            yield from self._stream_body(res)
        except (socket.timeout, OSError, http.client.HTTPException) as e:
            raise connection_error(e, "（受信の途中）") from e

    @staticmethod
    def _stream_body(res) -> Iterator[str]:
        with res:
            ctype = res.headers.get("Content-Type", "")
            if "event-stream" not in ctype and "ndjson" not in ctype:
                # stream を無視して一括 JSON を返すサーバ
                data = json.loads(res.read().decode("utf-8", errors="replace") or "{}")
                choices = data.get("choices") or []
                yield ((choices[0].get("message") or {}).get("content") or "") if choices else ""
                return
            for raw in res:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                body = line[5:].strip()
                if body == "[DONE]":
                    break
                try:
                    chunk = json.loads(body)
                except ValueError:
                    continue
                for ch in chunk.get("choices") or []:
                    piece = (ch.get("delta") or {}).get("content")
                    if piece:
                        yield piece

    # ------------------------------------------------------------ Anthropic（公式 SDK）
    def _anthropic(self, p, messages, system, max_tokens, purpose, *, stream: bool) -> Iterator[str]:
        try:
            import anthropic
        except ImportError as e:
            raise LLMError("Claude を使うには公式 SDK が必要です: pip install anthropic") from e
        client_kwargs: dict = {"timeout": float(p.get("timeout") or 180), "max_retries": 2}
        if p.get("api_key"):
            client_kwargs["api_key"] = p["api_key"]       # 空なら環境変数 / ant auth を使う
        if p.get("base_url"):
            client_kwargs["base_url"] = p["base_url"]
        client_kwargs["http_client"] = anthropic_http_client(anthropic, p)
        client = anthropic.Anthropic(**client_kwargs)

        model = p["model"]
        if purpose == "ingest" and p.get("ingest_model"):
            model = p["ingest_model"]
        # Claude は思考にもトークンを使うため、出力上限は余裕を持たせる
        limit = max(int(max_tokens or p.get("max_tokens") or 4096), 16000)
        kwargs: dict = {"model": model, "max_tokens": limit, "messages": messages}
        if system:
            kwargs["system"] = system
        effort = p.get("effort") or ("low" if purpose in ("ingest", "router", "grade") else "")
        if effort:
            kwargs["output_config"] = {"effort": effort}
        use_fallback = model in _FALLBACK_MODELS and not p.get("base_url")
        api = client.beta.messages if use_fallback else client.messages
        if use_fallback:
            # 安全分類器による拒否時、サーバ側で推奨モデルへ自動フォールバックする
            kwargs["betas"] = ["server-side-fallback-2026-07-01"]
            kwargs["extra_body"] = {"fallbacks": "default"}
        try:
            if stream:
                with api.stream(**kwargs) as st:
                    for text in st.text_stream:
                        yield text
                    final = st.get_final_message()
            else:
                final = api.create(**kwargs)
                yield "".join(getattr(b, "text", "") for b in final.content
                              if getattr(b, "type", "") == "text")
        except anthropic.AuthenticationError as e:
            raise LLMError("Claude API の認証に失敗しました（API キーを確認してください）", kind="config") from e
        except anthropic.RateLimitError as e:
            raise LLMError("Claude API のレート制限に達しました。しばらく待って再実行してください",
                           kind="transient", status=429) from e
        except anthropic.APIStatusError as e:
            code = int(getattr(e, "status_code", 0) or 0)
            kind = "transient" if code in TRANSIENT_STATUS else "config" if code in (401, 403, 404) \
                else "request" if 400 <= code < 500 else "other"
            raise LLMError(f"Claude API エラー HTTP {e.status_code}: {getattr(e, 'message', e)}",
                           kind=kind, status=code) from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"Claude API に接続できません（プロキシ設定を確認）: {e}", kind="transient") from e
        if getattr(final, "stop_reason", "") == "refusal":
            raise LLMError("Claude がこの依頼への回答を辞退しました（安全上の理由）")


def _collect_json_stream(res, got: dict, started: float, on_progress) -> None:
    """JSON を書かせる呼び出しの応答（SSE か一括 JSON）を got に溜める。

    JSON が閉じたら・同じ内容の繰り返しに入ったら打ち切る。受信中の例外は呼び出し側で受け、
    それまでに溜まった分（got）から JSON を取り出す。
    """
    from .textutil import find_repetition, json_end

    ctype = res.headers.get("Content-Type", "")
    if "event-stream" not in ctype and "ndjson" not in ctype:
        data = json.loads(res.read().decode("utf-8", errors="replace") or "{}")
        ch = (data.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        got["content"] = msg.get("content") or ""
        got["reasoning"] = str(msg.get("reasoning_content") or msg.get("reasoning") or "")
        got["finish"] = ch.get("finish_reason") or "stop"
        return
    checked, last_note = 0, 0.0
    for raw in res:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body == "[DONE]":
            break
        try:
            ch = (json.loads(body).get("choices") or [{}])[0]
        except ValueError:
            continue
        delta = ch.get("delta") or {}
        got["content"] += delta.get("content") or ""
        got["reasoning"] += str(delta.get("reasoning_content") or delta.get("reasoning") or "")
        if ch.get("finish_reason"):
            got["finish"] = ch["finish_reason"]
        content, reasoning = got["content"], got["reasoning"]
        size = len(content) + len(reasoning)
        if size - checked >= 64:              # 64 字ごとに打ち切りを判定
            checked = size
            visible = strip_think(content)
            if json_end(visible) is not None:
                got["finish"] = "json_complete"
                break
            if find_repetition(visible) or find_repetition(reasoning) \
                    or find_repetition(content[:len(content) - len(visible)] if visible else content):
                got["finish"] = "repetition"
                break
        if on_progress and time.time() - last_note >= 1.0:
            last_note = time.time()
            on_progress(size, time.time() - started)


_PROXY_KEYS = ("http://", "https://", "all://")


def system_proxy() -> str:
    """環境変数（HTTPS_PROXY / HTTP_PROXY）、無ければ Windows のシステム設定のプロキシ。"""
    proxies = urllib.request.getproxies()       # Windows では環境変数が無ければレジストリを読む
    return proxies.get("https") or proxies.get("http") or ""


def trust_context():
    """OS の証明書ストア＋certifi を信頼する SSL コンテキスト。

    社内プロキシが SSL を検査して社内 CA で再署名する環境では、certifi だけを使う
    httpx（Claude SDK）が証明書エラーになる。OS のストア（Windows は証明書ストア）も信頼する。
    """
    import ssl
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


def anthropic_http_client(anthropic, p: dict):
    """Claude SDK の HTTP クライアントをプロキシ設定どおりに作る。

    SDK の DefaultHttpxClient は環境変数のプロキシを常に組み込む（trust_env=False でも外れない）
    ため、http:// https:// all:// の経路を明示的に上書きする。
      - use_proxy=False        : 環境変数があっても直結
      - use_proxy + proxy_url  : 指定のプロキシ
      - use_proxy + 空         : 環境変数、無ければ Windows のシステム設定のプロキシ
    NO_PROXY に書かれたホストは SDK の既定どおり直結のまま。
    """
    ctx = trust_context()
    if not p.get("use_proxy"):
        return anthropic.DefaultHttpxClient(verify=ctx, mounts={k: None for k in _PROXY_KEYS})
    url = p.get("proxy_url") or system_proxy()
    if not url:
        return anthropic.DefaultHttpxClient(verify=ctx)
    try:
        import httpx2 as hx                     # anthropic 1.x 以降
    except ImportError:
        try:
            import httpx as hx                  # 旧 SDK（0.x）
        except ImportError:                     # pragma: no cover - SDK が入っていれば必ずある
            return anthropic.DefaultHttpxClient(verify=ctx, proxy=url)
    return anthropic.DefaultHttpxClient(
        verify=ctx, mounts={k: hx.HTTPTransport(proxy=url, verify=ctx) for k in _PROXY_KEYS})


def _as_messages(prompt) -> list[dict]:
    if isinstance(prompt, str):
        return [{"role": "user", "content": prompt}]
    out = []
    for m in prompt:
        role = m.get("role")
        if role in ("user", "assistant") and str(m.get("content", "")).strip():
            out.append({"role": role, "content": str(m["content"])})
    # 先頭は user、同じ role の連続は結合（API 制約）
    merged: list[dict] = []
    for m in out:
        if merged and merged[-1]["role"] == m["role"]:
            merged[-1]["content"] += "\n\n" + m["content"]
        else:
            merged.append(dict(m))
    while merged and merged[0]["role"] != "user":
        merged.pop(0)
    return merged or [{"role": "user", "content": " "}]


class _Answered(Exception):
    """HTTP エラーの本文を読んだ後に、外側の扱いへ渡すための包み。"""

    def __init__(self, err: "LLMError"):
        super().__init__(str(err))
        self.err = err


def _http_error(e: urllib.error.HTTPError) -> LLMError:
    detail = ""
    try:
        detail = e.read().decode("utf-8", errors="replace")[:400]
    except OSError:
        pass
    if e.code in TRANSIENT_STATUS:
        kind = "transient"
    elif e.code in (401, 403, 404, 405):
        kind = "config"
    elif 400 <= e.code < 500:
        kind = "request"
    else:
        kind = "other"
    return LLMError(f"LLM API エラー HTTP {e.code}: {detail or e.reason}", kind=kind, status=e.code)


def _label(profile: str) -> str:
    return "ローカル" if profile == "local" else "クラウド"

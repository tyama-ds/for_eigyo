"""LLM の呼び出し。

接続の種類:
  - openai    : OpenAI 互換（Ollama / LM Studio / vLLM のローカル LLM、OpenAI）。標準ライブラリの urllib
  - azure     : Azure OpenAI。標準ライブラリの urllib
  - anthropic : Claude。公式 SDK（pip install anthropic。入れていなければ、この種類の接続だけ使えない）

すべての呼び出しは、扱う資料の区分（internal = 社外秘 / public = 公開）を伴う。
location が cloud の接続へ社外秘の資料を送ろうとすると PolicyError で止まる
（点検では config.plan が先に外すので、ここは二重の守り）。
"""
from __future__ import annotations

import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request

from . import config

_THINK_RE = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL | re.IGNORECASE)
TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}
CLAUDE_MIN_TOKENS = 16000         # Claude は思考にも出力の枠を使うので、これより小さくしない
# 安全上の理由で断られたとき、Anthropic の側で別のモデルに答えさせる指定（fallbacks）を付けるモデル
CLAUDE_FALLBACK = {"claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5"}
CLAUDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_PROXY_KEYS = ("http://", "https://", "all://")
_quirks: dict[tuple, set] = {}    # (base_url, model) → 接続先が受け付けなかった指定（次からは送らない）
_no_fallback: set = set()         # fallbacks を受け付けなかった (base_url, model)


class LLMError(RuntimeError):
    """接続・API の失敗。画面にそのまま出せる日本語の文を持つ。"""

    def __init__(self, message: str = "", *, transient: bool = False, status: int = 0, skip: bool = False):
        super().__init__(message)
        self.transient = transient        # 少し待てば通りそう
        self.status = status              # HTTP の番号（分かるとき）
        self.skip = skip                  # この 1 件だけ答えが得られなかった（接続は生きている）


class PolicyError(LLMError):
    """社外秘の資料をクラウドの接続へ送ろうとした。"""


def strip_think(text: str) -> str:
    """推論モデルの思考（<think>…</think>）を落とす。閉じていない思考は、その後ろをすべて落とす。"""
    text = _THINK_RE.sub("", text or "")
    m = re.search(r"<think(?:ing)?>", text, re.IGNORECASE)
    if m:
        text = text[:m.start()]
    return text.strip()


def _opener(p: dict) -> urllib.request.OpenerDirector:
    if not p.get("use_proxy"):
        proxy = urllib.request.ProxyHandler({})
    elif p.get("proxy_url"):
        proxy = urllib.request.ProxyHandler({"http": p["proxy_url"], "https": p["proxy_url"]})
    else:
        proxy = urllib.request.ProxyHandler()
    return urllib.request.build_opener(proxy, urllib.request.HTTPSHandler(context=ssl.create_default_context()))


def _request(p: dict, messages: list[dict], temperature: float, max_tokens: int) -> urllib.request.Request:
    base = (p.get("base_url") or "").rstrip("/")
    quirks = _quirks.get((base, p.get("model")), ())
    body: dict = {"messages": messages, "stream": False}
    # 新しい OpenAI のモデルは max_tokens の代わりに max_completion_tokens を取り、温度を変えられないものがある
    body["max_completion_tokens" if "max_completion_tokens" in quirks else "max_tokens"] = max_tokens
    if "no_temperature" not in quirks:
        body["temperature"] = temperature
    headers = {"Content-Type": "application/json"}
    if p.get("provider") == "azure":
        url = f"{base}/openai/deployments/{p.get('model')}/chat/completions?api-version={p.get('api_version')}"
        if p.get("api_key"):
            headers["api-key"] = p["api_key"]
    else:
        url = f"{base}/chat/completions"
        body["model"] = p.get("model")
        if p.get("api_key"):
            headers["Authorization"] = f"Bearer {p['api_key']}"
    return urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                  headers=headers, method="POST")


def _learn(p: dict, err: "LLMError") -> bool:
    """HTTP 400 の理由が「この指定は受け付けない」なら覚える。覚えたら True（送り直す）。"""
    if err.status != 400:
        return False
    key = ((p.get("base_url") or "").rstrip("/"), p.get("model"))
    have = _quirks.setdefault(key, set())
    msg = str(err).lower()
    add = "max_completion_tokens" if "max_completion_tokens" in msg else "no_temperature" if "temperature" in msg else ""
    if not add or add in have:
        return False
    have.add(add)
    return True


def _http_error(e: urllib.error.HTTPError) -> LLMError:
    try:
        detail = e.read(2000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        detail = ""
    finally:
        e.close()
    m = re.search(r'"message"\s*:\s*"([^"]{1,300})', detail)
    msg = m.group(1) if m else detail[:200]
    hint = {401: "API キーを確かめてください", 403: "接続先に断られました", 404: "URL かモデル名を確かめてください"}.get(e.code, "")
    return LLMError(f"LLM の呼び出しに失敗しました（HTTP {e.code}）{('。' + hint) if hint else ''}"
                    f"{('：' + msg) if msg else ''}", transient=e.code in TRANSIENT, status=e.code)


# ------------------------------------------------------------ Claude（公式 SDK）

def system_proxy() -> str:
    """環境変数（HTTPS_PROXY / HTTP_PROXY）、無ければ Windows のシステムのプロキシ。"""
    proxies = urllib.request.getproxies()
    return proxies.get("https") or proxies.get("http") or ""


def trust_context() -> ssl.SSLContext:
    """OS の証明書ストア＋certifi を信頼する（社内プロキシが社内の証明書で署名し直す環境のため）。"""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except (ImportError, OSError):
        pass
    return ctx


def _claude_http(anthropic, p: dict):
    """SDK の HTTP クライアントを、接続のプロキシの設定どおりに作る。

    SDK の既定は環境変数のプロキシを必ず使うので、経路を明示して上書きする
    （use_proxy=False: 直結 / proxy_url あり: そのプロキシ / 空: 環境変数、無ければシステムのプロキシ）。
    """
    ctx = trust_context()
    if not p.get("use_proxy"):
        return anthropic.DefaultHttpxClient(verify=ctx, mounts={k: None for k in _PROXY_KEYS})
    url = p.get("proxy_url") or system_proxy()
    if not url:
        return anthropic.DefaultHttpxClient(verify=ctx)
    try:
        import httpx2 as hx
    except ImportError:
        try:
            import httpx as hx
        except ImportError:                      # pragma: no cover - SDK が入っていれば必ずある
            return anthropic.DefaultHttpxClient(verify=ctx, proxy=url)
    return anthropic.DefaultHttpxClient(verify=ctx, mounts={k: hx.HTTPTransport(proxy=url, verify=ctx) for k in _PROXY_KEYS})


def _claude(p: dict, system: str, prompt: str) -> str:
    """Claude を 1 回呼ぶ。温度は送らない（今のモデルは受け付けない）。やり直しは SDK に任せる。"""
    try:
        import anthropic
    except ImportError as e:
        raise LLMError("Claude を使うには公式 SDK が必要です（pip install anthropic）") from e
    kw: dict = {"timeout": float(p.get("timeout") or 300), "max_retries": 2, "http_client": _claude_http(anthropic, p)}
    if p.get("api_key"):
        kw["api_key"] = p["api_key"]             # 空なら SDK が環境変数・ant auth login の資格情報を探す
    if p.get("base_url"):
        kw["base_url"] = p["base_url"]
    model = p["model"]
    args: dict = {"model": model, "max_tokens": max(int(p.get("max_tokens") or 0), CLAUDE_MIN_TOKENS),
                  "messages": [{"role": "user", "content": prompt}]}
    if system:
        args["system"] = system
    if p.get("effort"):
        args["output_config"] = {"effort": p["effort"]}
    key = (p.get("base_url") or "", model)
    with anthropic.Anthropic(**kw) as client:
        for _ in range(2):
            fallback = model in CLAUDE_FALLBACK and not p.get("base_url") and key not in _no_fallback
            api = client.beta.messages if fallback else client.messages
            # fallbacks は extra_body で送る（SDK の版によって引数に無いことがあるため）
            extra = {"betas": [CLAUDE_FALLBACK_BETA], "extra_body": {"fallbacks": "default"}} if fallback else {}
            try:
                with api.stream(**args, **extra) as st:     # 長い思考でも時間切れにならないよう、流しながら受ける
                    final = st.get_final_message()
                break
            except anthropic.BadRequestError as e:
                if not fallback:
                    raise LLMError(f"Claude の呼び出しに失敗しました（HTTP 400）：{_claude_msg(e)}", status=400) from e
                _no_fallback.add(key)                        # fallbacks を受け付けない接続先: 外してもう一度
            except anthropic.AuthenticationError as e:
                raise LLMError("Claude の認証に失敗しました。API キーを確かめてください", status=401) from e
            except anthropic.RateLimitError as e:
                raise LLMError("Claude の利用の上限に達しました。しばらく待ってからやり直してください", status=429) from e
            except anthropic.APIStatusError as e:
                code = int(getattr(e, "status_code", 0) or 0)
                hint = {403: "。この API キーでは使えません", 404: "。モデル名を確かめてください"}.get(code, "")
                raise LLMError(f"Claude の呼び出しに失敗しました（HTTP {code}）{hint}：{_claude_msg(e)}", status=code) from e
            except anthropic.APIConnectionError as e:
                raise LLMError("Claude に接続できません。プロキシの設定を確かめてください"
                               f"（{str(getattr(e, '__cause__', None) or e)[:120]}）") from e
            except TypeError as e:                           # SDK が資格情報を見つけられなかった
                if "authentication" not in str(e).lower():
                    raise LLMError(f"Claude の SDK が古い可能性があります（pip install -U anthropic）：{str(e)[:120]}") from e
                raise LLMError("Claude の API キーがありません（設定に入れるか、環境変数 ANTHROPIC_API_KEY を設定してください）",
                               status=401) from e
    stop = getattr(final, "stop_reason", "") or ""
    if stop == "refusal":
        raise LLMError("Claude がこの内容への回答を断りました（安全上の理由）", skip=True)
    text = "".join(getattr(b, "text", "") for b in final.content if getattr(b, "type", "") == "text").strip()
    if not text and stop == "max_tokens":
        raise LLMError("Claude の答えが途中で切れました（思考で上限を使い切りました）。設定の Max Tokens を増やしてください", skip=True)
    return text


def _claude_msg(e) -> str:
    return str(getattr(e, "message", "") or e)[:200]


# ------------------------------------------------------------ 呼び出しの入口

class LLM:
    """設定の接続を呼ぶ。name は接続の id。"main" は、この点検の主のモデル（main で渡した接続）。

    calls に回数、log に 1 回ごとの記録（仕事の名前・接続・秒数・結果）を残す。別々の接続を同時に呼んでよい。
    """

    def __init__(self, cfg: dict, main: str = ""):
        self.cfg = cfg
        self.main = main or cfg["llm"].get("primary") or ""
        self.calls = 0
        self.log: list[dict] = []
        self._lock = threading.Lock()

    def profile(self, name: str = "main") -> dict:
        return config.profile(self.cfg, self.main if name == "main" else name)

    def ready(self, name: str = "main") -> bool:
        return config.ready(self.profile(name))

    def label(self, name: str = "main") -> str:
        p = self.profile(name)
        return str(p.get("name") or p.get("model") or name)

    def chat(self, prompt: str, *, name: str = "main", sensitivity: str = "internal", system: str = "",
             temperature: float = 0.0, task: str = "") -> str:
        p = self.profile(name)
        if not config.configured(p):
            raise LLMError("LLM が設定されていません（設定の画面で接続先とモデルを入れてください）")
        if not config.allowed(p, sensitivity):
            raise PolicyError("社外秘の資料は、公開の資料だけに使う接続（クラウド）へ送れません"
                              "（社外秘を送ってよい接続を使うか、資料の区分を「公開」にしてください）")
        started = time.time()
        err: LLMError | None = None
        for attempt in range(2):                      # 待てば通りそうな失敗は 1 回だけやり直す
            try:
                text = self._once(p, system, prompt, temperature)
                self._record(task, p["id"], started, "ok")
                return text
            except LLMError as e:
                err = e
                if not e.transient or attempt:
                    break
                time.sleep(1.5)
        self._record(task, p["id"], started, str(err)[:120])
        raise err                                       # type: ignore[misc]

    def _once(self, p: dict, system: str, prompt: str, temperature: float) -> str:
        if p.get("provider") == "anthropic":
            return _claude(p, system, prompt)
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        while True:
            try:
                return self._http(p, messages, temperature)
            except LLMError as e:
                if not _learn(p, e):                  # 受け付けない指定を外して、すぐ送り直す
                    raise

    def _http(self, p: dict, messages: list[dict], temperature: float) -> str:
        req = _request(p, messages, temperature, int(p.get("max_tokens") or 2048))
        try:
            with _opener(p).open(req, timeout=float(p.get("timeout") or 180)) as res:
                data = json.loads(res.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            raise _http_error(e) from e
        except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as e:
            what = "時間切れ" if "timed out" in str(e) or isinstance(e, (socket.timeout, TimeoutError)) else str(
                getattr(e, "reason", e))
            raise LLMError(f"LLM に接続できません（{what}）。接続先の URL と、LLM が起動しているかを確かめてください",
                           transient=True) from e
        except ValueError as e:
            raise LLMError("LLM の応答を読めませんでした（JSON ではありません）") from e
        try:
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            raise LLMError(f"LLM の応答の形が違います: {str(data)[:160]}") from e
        text = strip_think(text)
        if not text and choice.get("finish_reason") == "length":
            raise LLMError("LLM の答えが途中で切れました（思考で上限を使い切った可能性）。設定の Max Tokens を増やしてください")
        if not text and choice.get("finish_reason") == "content_filter":
            raise LLMError("LLM がこの内容への回答を断りました（接続先のフィルター）", skip=True)
        return text

    def _record(self, task: str, name: str, started: float, result: str) -> None:
        with self._lock:
            self.calls += 1
            self.log.append({"task": task, "model": name, "sec": round(time.time() - started, 2), "result": result})
            del self.log[:-400]


def test(cfg: dict, name: str = "") -> dict:
    """設定の画面の「試す」: 短い呼び出しを 1 回（「使う」を入れていない接続も試せる）。"""
    llm = LLM(cfg)
    name = name or "main"
    if not llm.profile(name):
        return {"ok": False, "error": "この接続は保存されていません"}
    started = time.time()
    try:
        text = llm.chat("「OK」とだけ答えてください。", name=name, sensitivity="public", task="test")
        return {"ok": True, "text": text[:80], "sec": round(time.time() - started, 2), "model": llm.profile(name).get("model")}
    except LLMError as e:
        return {"ok": False, "error": str(e)}

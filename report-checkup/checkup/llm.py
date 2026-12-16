"""LLM の呼び出し（OpenAI 互換 / Azure OpenAI。標準ライブラリの urllib だけ）。

すべての呼び出しは、扱う資料の区分（internal = 社外秘 / public = 公開）を伴う。
location が cloud の接続へ社外秘の資料を送ろうとすると PolicyError で止まる。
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

_THINK_RE = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL | re.IGNORECASE)
TRANSIENT = {408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524, 529}


class LLMError(RuntimeError):
    """接続・API の失敗。画面にそのまま出せる日本語の文を持つ。"""

    def __init__(self, message: str = "", *, transient: bool = False):
        super().__init__(message)
        self.transient = transient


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
    body = {"messages": messages, "temperature": temperature, "max_tokens": max_tokens, "stream": False}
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
                    f"{('：' + msg) if msg else ''}", transient=e.code in TRANSIENT)


class LLM:
    """設定の接続（main / alt）を呼ぶ。calls に回数、log に 1 回ごとの記録（仕事の名前・秒数・結果）を残す。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.calls = 0
        self.log: list[dict] = []
        self._lock = threading.Lock()

    def ready(self, name: str = "main") -> bool:
        p = self.cfg["llm"].get(name) or {}
        return bool(p.get("base_url") and p.get("model"))

    def label(self, name: str = "main") -> str:
        return str((self.cfg["llm"].get(name) or {}).get("model") or name)

    def chat(self, prompt: str, *, name: str = "main", sensitivity: str = "internal", system: str = "",
             temperature: float = 0.0, task: str = "") -> str:
        p = self.cfg["llm"].get(name) or {}
        if not self.ready(name):
            raise LLMError("LLM が設定されていません（設定の画面で接続先とモデルを入れてください）")
        if sensitivity != "public" and p.get("location") == "cloud":
            raise PolicyError("社外秘の資料はクラウドの LLM へ送れません（設定で接続先を「社内・ローカル」にするか、"
                              "資料の区分を「公開」にしてください）")
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        started = time.time()
        err: LLMError | None = None
        for attempt in range(2):                      # 待てば通りそうな失敗は 1 回だけやり直す
            try:
                text = self._once(p, messages, temperature)
                self._record(task, name, started, "ok")
                return text
            except LLMError as e:
                err = e
                if not e.transient or attempt:
                    break
                time.sleep(1.5)
        self._record(task, name, started, str(err)[:120])
        raise err                                       # type: ignore[misc]

    def _once(self, p: dict, messages: list[dict], temperature: float) -> str:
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
        return text

    def _record(self, task: str, name: str, started: float, result: str) -> None:
        with self._lock:
            self.calls += 1
            self.log.append({"task": task, "model": name, "sec": round(time.time() - started, 2), "result": result})
            del self.log[:-400]


def test(cfg: dict, name: str = "main") -> dict:
    """設定の画面の「試す」: 短い呼び出しを 1 回。"""
    llm = LLM(cfg)
    started = time.time()
    try:
        text = llm.chat("「OK」とだけ答えてください。", name=name, sensitivity="public", task="test")
        return {"ok": True, "text": text[:80], "sec": round(time.time() - started, 2)}
    except LLMError as e:
        return {"ok": False, "error": str(e)}

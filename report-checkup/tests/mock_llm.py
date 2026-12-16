"""テスト・デモ用のモック LLM（OpenAI 互換 /chat/completions、Azure OpenAI の形、Claude の /v1/messages）。

プロンプトの [TASK:...] を見て、決まった規則で答える。実際の LLM なしで、主張の抜き出し →
目隠しの判定 → 突き合わせを通しで確かめられる。

  python tests/mock_llm.py --port 8771      # 単体で起動（設定の接続先を http://127.0.0.1:8771/v1 にする）
"""
from __future__ import annotations

import json
import re
import sys
import threading
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from checkup import numbers as N  # noqa: E402

REQUESTS: list[dict] = []        # 送られてきた内容（テストから調べる）
NEI_EVERY = [0]                  # 目隠しの判定の N 回に 1 回「根拠に無い」と答える（判定が割れる LLM）
FAKE_QUOTE = [False]             # 目隠しの判定で、根拠に無い引用を返す（引用を作る LLM）
BAD_EXTRACT = [False]            # 主張の抜き出しに、本文に無い文を 1 つ混ぜる
NAIVE_FAKE_QUOTE = [False]       # 素の判定で、根拠に無い引用を返す
ALT_SAYS_NEI = [False]           # モデル名が alt-model のとき、目隠しの判定で「根拠に無い」と答える
NEI_MODELS: set[str] = set()     # 目隠しの判定で「根拠に無い」と答えるモデル名
STRICT_MODELS: set[str] = set()  # max_tokens と温度の指定を受け付けないモデル名（新しい OpenAI のモデルの形）
CLAUDE_STOP = ["end_turn"]       # Claude の答えの終わり方（refusal・max_tokens にすると本文は空）
CLAUDE_NO_FALLBACK = [False]     # Claude: fallbacks の指定を HTTP 400 で断る
OVERRIDE: dict = {}              # テストが答えを決める: {"rc_blind": lambda prompt, model: dict か str か None（None なら既定の答え）}
_blind = [0]
SYNONYMS = {"投資回収期間": "payback period"}
CITE = r"\[\d+(?:\s*[,、\-]\s*\d+)*\]"     # 引用の印（[1]・[1, 3]）は数値ではない
OPINION = re.compile(r"考えられる|見込み|べき|期待|だろう|と思われる|提案")


def _bigrams(s: str) -> set[str]:
    s = re.sub(r"[\s、。,.「」（）()\[\]|:：]", "", unicodedata.normalize("NFKC", s)).lower()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _overlap(q: str, s: str) -> float:
    a, b = _bigrams(q), _bigrams(s)
    for ja, en in SYNONYMS.items():
        if ja in q and en in s.lower():
            return 0.9
    return len(a & b) / max(1, len(a))


def _sentences(text: str) -> list[str]:
    out = []
    for line in text.split("\n"):
        out += [s.strip() for s in re.findall(r"[^。]+。?", line) if s.strip()]
    return out


def _is_year(n: dict) -> bool:
    return n["unit"] == "年" and 1900 <= n["value"] <= 2100


def _value(sentence: str) -> tuple[str, str]:
    """(値, 時点)。「2024年度」のような年は時点とし、それ以外の最後の数値を値にする。時点は、値の手前でいちばん近い年。"""
    nums = N.find_numbers(re.sub(CITE, lambda m: " " * len(m.group(0)), N.nfkc(sentence)))
    times = [n for n in nums if _is_year(n)]
    rest = [n for n in nums if n not in times]
    if rest:
        near = [t for t in times if t["start"] < rest[-1]["start"]] or times
        return rest[-1]["text"], (near[-1]["text"] if near else "")
    return (times[-1]["text"], "") if times else ("", "")


def _answer(topic: str, sentence: str, percent: bool) -> str:
    """質問の項目・時点に当たる値（文に値がいくつもあるとき）。別の年が付いた値は除き、項目の言葉が手前にある値を選ぶ。"""
    text = re.sub(CITE, lambda m: " " * len(m.group(0)), N.nfkc(sentence))      # 引用の印 [1] は数値ではない
    nums = N.find_numbers(text)
    rest = [n for n in nums if not _is_year(n) and (not percent or n["unit"] == "%")]
    if percent and not rest:
        return ""
    if len(rest) < 2:
        return _value(sentence)[0]
    asked = set(re.findall(r"(?:19|20)\d{2}", N.nfkc(topic)))
    item = re.sub(r"[（(][^）)]*[）)]", "", topic).rpartition("の")[2]
    rows, prev = [], 0
    for n in rest:
        label = text[prev:n["start"]]
        prev = n["end"]
        years = set(re.findall(r"(?:19|20)\d{2}", label))
        if asked and years and not asked & years:
            continue
        rows.append(((_overlap(item, label), bool(asked & years)), n))
    if not rows:
        return _value(sentence)[0]
    top = max(sc for sc, _ in rows)
    return [n for sc, n in rows if sc == top][-1]["text"]


def extract(prompt: str) -> str:
    body = prompt.split("# 本文", 1)[-1].split("\n", 1)[-1]
    claims = []
    for s in _sentences(body):
        if "|" in s or re.match(r"\s*[\[［(（]?\d+[\]］)）.]", s) or len(s) < 10 or "http" in s:
            continue
        plain = re.sub(CITE, "", s)
        if not s.endswith("。"):                    # 見出し・箇条書きの切れ端は主張にしない
            continue
        value, when = _value(plain)
        if OPINION.search(s):
            claims.append({"quote": s, "kind": "opinion", "question": ""})
            continue
        if not value:
            continue
        topic = plain.split("は", 1)[0]
        topic = re.sub(r"^\d{4}年度?(末)?[のに]?", "", topic)
        subject, _, item = topic.rpartition("の")
        unit = N.find_numbers(N.nfkc(value))[0]["unit"]
        kind = "date" if unit == "年" and float(N.find_numbers(N.nfkc(value))[0]["value"]) > 1000 else "number"
        tail = "いつですか" if kind == "date" else "何%ですか" if unit == "%" else "いくつですか"
        claims.append({"quote": s, "kind": kind, "subject": subject or topic, "item": item or topic, "value": value,
                       "unit": unit, "time": when, "question": f"{topic}{'（' + when + '）' if when else ''}は{tail}"})
    if BAD_EXTRACT[0]:
        claims.insert(0, {"quote": "この文は本文のどこにもありません。", "kind": "number", "value": "42件",
                          "question": "件数はいくつですか"})
    return "```json\n" + json.dumps({"claims": claims}, ensure_ascii=False) + "\n```"


def _best(prompt: str, question: str) -> tuple[str, float]:
    block = prompt.split("# 根拠", 1)[-1].split("# 質問")[0].split("# 主張")[0]
    best, score = "", 0.0
    for s in _sentences(re.sub(r"^\[\d+\]\s*", "", block, flags=re.M)):
        sc = _overlap(question, s)
        if sc > score:
            best, score = s, sc
    return best, score


def blind(prompt: str, model: str) -> str:
    question = prompt.split("# 質問", 1)[-1].strip()
    percent = question.endswith("何%ですか")
    topic = re.sub(r"は(いくつ|いつ|何%)ですか$", "", question)
    if percent:                                  # 割合を聞かれたら、割合の書かれた文から答える
        block = prompt.split("# 根拠", 1)[-1].split("# 質問")[0]
        with_pct = [x for x in _sentences(re.sub(r"^\[\d+\]\s*", "", block, flags=re.M)) if "%" in N.nfkc(x)]
        item = re.sub(r"[（(][^）)]*[）)]", "", topic)
        best, score = max(((x, _overlap(item, x)) for x in with_pct), key=lambda r: r[1], default=("", 0.0))
    else:
        best, score = _best(prompt, topic)
    _blind[0] += 1
    forced = (NEI_EVERY[0] and _blind[0] % NEI_EVERY[0] == 0) or (ALT_SAYS_NEI[0] and model == "alt-model") \
        or model in NEI_MODELS
    value = _answer(topic, best, percent) if best else ""
    if score < 0.5 or forced or not value:
        return json.dumps({"found": False, "answer": "", "value": "", "quote": ""}, ensure_ascii=False)
    quote = "根拠にはこのように書かれています（作った引用）。" if FAKE_QUOTE[0] else best
    return json.dumps({"found": True, "answer": best, "value": value, "quote": quote}, ensure_ascii=False)


def same_item(prompt: str) -> str:
    """主張の項目と、根拠の文の ■ が同じ対象・項目か（値は伏せられている）。"""
    a = prompt.split("# 主張の項目", 1)[-1].split("# 根拠の文")[0].strip()
    b = prompt.split("# 根拠の文", 1)[-1].strip()
    topic = re.sub(r"[（(][^）)]*[）)]", "", a)
    names = lambda x: set(re.findall(r"[A-Za-z]+社", N.nfkc(x)))  # noqa: E731
    if names(topic) and names(b) and not names(topic) & names(b):
        return json.dumps({"relation": "different"})
    score = _overlap(topic, b)
    return json.dumps({"relation": "same" if score >= 0.5 else "different" if score < 0.2 else "unclear"})


def compare(prompt: str) -> str:
    """B（根拠から得た答え）の数値がすべて A（主張）にあれば same、同じ単位で違う値があれば different。"""
    a = prompt.split("# 文 A", 1)[-1].split("# 文 B")[0]
    b = prompt.split("# 文 B", 1)[-1]
    def nums(t):
        got = N.find_numbers(N.nfkc(t))
        rest = [n for n in got if not (n["unit"] == "年" and 1900 <= n["value"] <= 2100)]
        return rest or got                      # 「2024年度」は時点。ほかに数値があれば比べない
    na, nb = nums(a), nums(b)
    if na and nb:
        if all(any(N.same(x, y) for y in na) for x in nb):
            rel = "same"
        elif any(x["unit"] == y["unit"] for x in nb for y in na):
            rel = "different"
        else:
            rel = "unclear"
    else:
        rel = "same" if _overlap(a, b) > 0.5 else "unclear"
    return json.dumps({"relation": rel})


def naive(prompt: str) -> str:
    claim = prompt.split("# 主張", 1)[-1].strip()
    best, score = _best(prompt, claim)
    if score < 0.45:
        return json.dumps({"verdict": "nei", "quote": ""})
    verdict = "refute" if N.compare(claim, best) == "different" else "support"
    quote = "根拠にはこのように書かれています（作った引用）。" if NAIVE_FAKE_QUOTE[0] else best
    return json.dumps({"verdict": verdict, "quote": quote}, ensure_ascii=False)


def respond(prompt: str, model: str = "") -> str:
    m = re.search(r"\[TASK:([a-z_]+)\]", prompt)
    task = m.group(1) if m else ""
    if task in OVERRIDE:
        got = OVERRIDE[task](prompt, model)
        if got is not None:
            return got if isinstance(got, str) else json.dumps(got, ensure_ascii=False)
    if task == "rc_extract":
        return extract(prompt)
    if task == "rc_blind":
        return blind(prompt, model)
    if task == "rc_compare":
        return compare(prompt)
    if task == "rc_same":
        return same_item(prompt)
    if task == "rc_naive":
        return naive(prompt)
    return "OK"


def _sse(events: list[dict]) -> bytes:
    return "".join(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n" for e in events).encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def _send(self, out: bytes, status: int = 200, ctype: str = "application/json") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        path = self.path.split("?")[0]
        m = re.search(r"/deployments/([^/]+)/", path)                  # Azure はモデル（デプロイ名）が URL にある
        model = str(body.get("model") or (m.group(1) if m else ""))
        parts = [body["system"]] if isinstance(body.get("system"), str) else []
        parts += [str(x.get("content") or "") for x in body.get("messages", [])]
        prompt = "\n".join(parts)
        REQUESTS.append({"path": self.path, "model": model, "temperature": body.get("temperature"), "prompt": prompt,
                         "body": {k: v for k, v in body.items() if k not in ("messages", "system")},
                         "headers": {k.lower(): v for k, v in self.headers.items()}})
        if path.endswith("/messages"):
            return self._claude(body, model, prompt)
        if model in STRICT_MODELS:
            bad = "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead." \
                if "max_tokens" in body else \
                "Unsupported value: 'temperature' does not support 0 with this model. Only the default (1) value is supported." \
                if "temperature" in body else ""
            if bad:
                return self._send(json.dumps({"error": {"message": bad, "type": "invalid_request_error"}}).encode(), 400)
        text = respond(prompt, model)
        self._send(json.dumps({"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]},
                              ensure_ascii=False).encode("utf-8"))

    def _claude(self, body: dict, model: str, prompt: str) -> None:
        """Claude の /v1/messages（stream なら SSE）。思考のブロックの後ろに本文のブロックを返す。"""
        bad = "temperature: this model does not accept sampling parameters" if "temperature" in body else \
            "fallbacks: Extra inputs are not permitted" if "fallbacks" in body and CLAUDE_NO_FALLBACK[0] else ""
        if bad:
            return self._send(json.dumps({"type": "error", "error": {"type": "invalid_request_error", "message": bad}}).encode(), 400)
        stop = CLAUDE_STOP[0]
        text = respond(prompt, model) if stop == "end_turn" else ""
        think = {"type": "thinking", "thinking": "", "signature": "sig"}
        msg = {"id": "msg_mock", "type": "message", "role": "assistant", "model": model, "stop_sequence": None,
               "usage": {"input_tokens": 10, "output_tokens": 10}}
        if not body.get("stream"):
            return self._send(json.dumps(msg | {"content": [think] + ([{"type": "text", "text": text}] if text else []),
                                                "stop_reason": stop}, ensure_ascii=False).encode("utf-8"))
        events = [{"type": "message_start", "message": msg | {"content": [], "stop_reason": None}},
                  {"type": "content_block_start", "index": 0, "content_block": think},
                  {"type": "content_block_stop", "index": 0}]
        if text:
            half = len(text) // 2
            events += [{"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}] + [
                {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": t}}
                for t in (text[:half], text[half:]) if t] + [{"type": "content_block_stop", "index": 1}]
        events += [{"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None}, "usage": {"output_tokens": 10}},
                   {"type": "message_stop"}]
        self._send(_sse(events), ctype="text/event-stream")


def start(port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def reset() -> None:
    REQUESTS.clear()
    NEI_EVERY[0], FAKE_QUOTE[0], BAD_EXTRACT[0], ALT_SAYS_NEI[0], _blind[0] = 0, False, False, False, 0
    NAIVE_FAKE_QUOTE[0] = False
    NEI_MODELS.clear()
    STRICT_MODELS.clear()
    OVERRIDE.clear()
    CLAUDE_STOP[0], CLAUDE_NO_FALLBACK[0] = "end_turn", False


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8771)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock LLM: http://127.0.0.1:{args.port}/v1")
    server.serve_forever()

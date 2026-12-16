"""テスト・デモ用のモック LLM（OpenAI 互換 /chat/completions）。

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
_blind = [0]
SYNONYMS = {"投資回収期間": "payback period"}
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


def _value(sentence: str) -> tuple[str, str]:
    """(値, 時点)。「2024年度」のような年は時点とし、それ以外の最後の数値を値にする。"""
    nums = N.find_numbers(N.nfkc(sentence))
    times = [n for n in nums if n["unit"] == "年" and 1900 <= n["value"] <= 2100]
    rest = [n for n in nums if n not in times]
    if rest:
        return rest[-1]["text"], (times[0]["text"] if times else "")
    return (times[-1]["text"], "") if times else ("", "")


def extract(prompt: str) -> str:
    body = prompt.split("# 本文", 1)[-1].split("\n", 1)[-1]
    claims = []
    for s in _sentences(body):
        if "|" in s or re.match(r"\s*[\[［(（]?\d+[\]］)）.]", s) or len(s) < 10 or "http" in s:
            continue
        plain = re.sub(r"\[\d+\]", "", s)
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
        tail = "いつですか" if kind == "date" else "いくつですか"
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
    topic = re.sub(r"は(いくつ|いつ)ですか$", "", question)
    best, score = _best(prompt, topic)
    _blind[0] += 1
    forced = (NEI_EVERY[0] and _blind[0] % NEI_EVERY[0] == 0) or (ALT_SAYS_NEI[0] and model == "alt-model")
    if score < 0.5 or forced:
        return json.dumps({"found": False, "answer": "", "value": "", "quote": ""}, ensure_ascii=False)
    value, _ = _value(best)
    quote = "根拠にはこのように書かれています（作った引用）。" if FAKE_QUOTE[0] else best
    return json.dumps({"found": True, "answer": best, "value": value, "quote": quote}, ensure_ascii=False)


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
    if task == "rc_extract":
        return extract(prompt)
    if task == "rc_blind":
        return blind(prompt, model)
    if task == "rc_compare":
        return compare(prompt)
    if task == "rc_naive":
        return naive(prompt)
    return "OK"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # noqa: D401
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        prompt = "\n".join(str(m.get("content") or "") for m in body.get("messages", []))
        REQUESTS.append({"path": self.path, "model": body.get("model"), "temperature": body.get("temperature"),
                         "prompt": prompt})
        text = respond(prompt, str(body.get("model") or ""))
        out = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]},
                         ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


def start(port: int = 0) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def reset() -> None:
    REQUESTS.clear()
    NEI_EVERY[0], FAKE_QUOTE[0], BAD_EXTRACT[0], ALT_SAYS_NEI[0], _blind[0] = 0, False, False, False, 0
    NAIVE_FAKE_QUOTE[0] = False


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8771)
    args = ap.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock LLM: http://127.0.0.1:{args.port}/v1")
    server.serve_forever()

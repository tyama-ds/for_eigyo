"""検査 C: 根拠との照合（4 層の検証役）。

層 1 根拠の捏造 … 根拠の一字一句の引用を必須にし、文字列で照合する。一致しない判定は採用しない（プログラム）
層 2 偽の反証   … 反証にも矛盾箇所の引用を必須にする。示せない反証は「根拠不足」に下げる（プログラム）
層 3 同調       … 主張を見せず、根拠と質問だけを渡して答えさせ、その答えと主張を突き合わせる（LLM・目隠し）。
                  数値・日付は、確かめた引用の中の数値と主張の値をプログラムで比べる
層 4 偽の支持   … 判定を複数回と別モデルで取り、入れ替わる割合（フリップ率）を見る。割れたら「要確認」（LLM と集計）

1 回の判定の結果（outcome）:
  support … 根拠の答えが主張と同じ      refute  … 根拠の答えが主張と食い違う
  nei     … 根拠に答えが無い            invalid … LLM の引用が根拠に無い（採用しない）
  unclear … 同じかどうか判定できない
"""
from __future__ import annotations

import math
import random
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from . import numbers as N
from . import quotes
from .textutil import extract_json

OUTCOME_VERDICT = {"support": "support", "refute": "refute", "nei": "weak", "invalid": "weak", "unclear": "review"}
OUTCOME_LABEL = {"support": "支持", "refute": "反証", "nei": "根拠不足", "invalid": "引用不一致", "unclear": "判定できず"}

BLIND = """[TASK:rc_blind]
下の「根拠」だけを読んで「質問」に答えます。

決まり:
- 根拠に答えが書かれていなければ found を false にします。推測しません。あなた自身の知識は使いません
- quote には、答えの根拠になる文を、根拠から一字一句そのまま写します（1〜2 文）
- value には、答えの数値・日付・名前を、根拠の表記どおりに書きます（無ければ空）

JSON だけを返します:
{{"found": true, "answer": "答えを 1 文で", "value": "…", "quote": "…"}}

# 根拠
{passages}

# 質問
{question}
"""

COMPARE = """[TASK:rc_compare]
文 A と文 B が、同じ事柄について同じ内容を述べているかを判定します。

- same: 同じ内容（言い回しの違いだけ）
- different: 同じ事柄について食い違う内容（数値・日付・名前・肯定と否定が違う）
- unclear: 別の事柄を述べている、またはどちらとも言えない

JSON だけを返します: {{"relation": "same"}}

# 文 A
{a}

# 文 B
{b}
"""

NAIVE = """[TASK:rc_naive]
「主張」が「根拠」で裏づけられるかを判定します。

- support: 根拠が主張を裏づけている   - refute: 根拠が主張と食い違う   - nei: 根拠からは分からない
- quote には、判定の根拠になる文を、根拠から一字一句そのまま写します（nei のときは空）

JSON だけを返します: {{"verdict": "support", "quote": "…"}}

# 根拠
{passages}

# 主張
{claim}
"""

_WORD = re.compile(r"[a-z0-9][a-z0-9_\-\.]*[a-z0-9]|[a-z0-9]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿]+")


def tokens(text: str) -> set[str]:
    """照合に使う語（英数字の語と、日本語の 2 文字ずつ）。"""
    t = N.nfkc(text).lower().replace(",", "")
    out = set(_WORD.findall(t))
    for run in _CJK.findall(t):
        out.update(run[i:i + 2] for i in range(len(run) - 1)) if len(run) > 1 else out.add(run)
    return out


def retrieve(query: str, units: list[dict], k: int = 4, max_chars: int = 2600) -> list[dict]:
    """主張に関係のありそうな根拠の段落（LLM 0 回。珍しい語ほど重く数える）。"""
    q = tokens(query)
    if not q or not units:
        return []
    sets = [tokens(u["text"]) for u in units]
    df = Counter(t for s in sets for t in s if t in q)
    n = len(units)
    scored = []
    for u, s in zip(units, sets):
        hit = q & s
        if len(hit) < max(2, math.ceil(len(q) * 0.12)):
            continue
        scored.append((sum(math.log(1 + n / df[t]) for t in hit) / math.sqrt(1 + len(s) / 200), u))
    scored.sort(key=lambda x: -x[0])
    out, used = [], 0
    for _, u in scored[:k]:
        if used + len(u["text"]) > max_chars and out:
            break
        out.append(u)
        used += len(u["text"])
    return out


def _passages(passages: list[dict], order: list[int]) -> str:
    return "\n\n".join(f"[{n + 1}] {passages[i]['text'][:1400]}" for n, i in enumerate(order))


def _find_quote(quote: str, passages: list[dict]) -> tuple[int, str, dict | None]:
    """引用のある段落の番号と、載せる引用。無ければ (-1, 引用, いちばん近い所の情報)。"""
    best = None
    for i, p in enumerate(passages):
        ok, shown, near = quotes.check_quote(quote, p["text"])
        if ok:
            return i, shown, near
        if near and (best is None or near["score"] > best["score"]):
            best = near
    return -1, quote, best


def _years(text: str) -> set[str]:
    return set(re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", N.nfkc(str(text or ""))))


def _claim_value(claim: dict) -> str:
    value = str(claim.get("value") or "")
    unit = str(claim.get("unit") or "")
    return value + (unit if unit and unit not in value else "")


def judge(llm, claim: dict, passages: list[dict], *, sensitivity: str, name: str = "main",
          temperature: float = 0.0, rng: random.Random | None = None) -> dict:
    """目隠しの判定を 1 回（層 1〜3）。{outcome, answer, value, quote, src, model, why}。"""
    order = list(range(len(passages)))
    if rng:
        rng.shuffle(order)                      # 繰り返すときは段落の並びを変える
    shown = [passages[i] for i in order]
    vote = {"outcome": "unclear", "answer": "", "value": "", "quote": "", "src": -1,
            "model": llm.label(name), "why": ""}
    data = extract_json(llm.chat(BLIND.format(passages=_passages(passages, order), question=claim["question"]),
                                 name=name, sensitivity=sensitivity, temperature=temperature, task="blind"))
    if not isinstance(data, dict):
        vote["why"] = "LLM の答えを読めませんでした"
        return vote
    vote["answer"] = str(data.get("answer") or "")[:300]
    vote["value"] = str(data.get("value") or "")[:120]
    quote = str(data.get("quote") or "").strip()
    if data.get("found") is False or str(data.get("found")).lower() == "false" or not quote:
        vote.update(outcome="nei", why="根拠に答えが書かれていません")
        return vote
    at, shown_quote, near = _find_quote(quote, shown)
    if at < 0:                                   # 層 1・2: 引用が根拠に無い判定は採用しない
        vote.update(outcome="invalid", quote=quote[:300],
                    why="LLM が示した引用が根拠にありません" + (
                        "（近い文はあるが" + {"num": "数字が違う", "neg": "打ち消しが違う"}.get(near["why"], "言い回しが違う") + "）"
                        if near else ""))
        return vote
    vote.update(quote=shown_quote[:400], src=order[at])
    when, seen = _years(claim.get("time", "")), _years(shown_quote)
    if when and seen and not when & seen:        # 別の時点の値と比べて「反証」にしない
        vote.update(outcome="nei", why=f"根拠の引用は別の時点（{'・'.join(sorted(seen))}年）の記述です")
        return vote
    value = _claim_value(claim)
    if N.find_numbers(N.nfkc(value)):            # 層 3: 数値・日付は、確かめた引用の数値と主張の値をプログラムで比べる
        r = N.compare(value, shown_quote)
        if r == "same":
            vote.update(outcome="support", why="根拠の引用に、主張と同じ値があります")
            return vote
        if r == "different" and (not vote["value"] or N.compare(vote["value"], shown_quote) == "same"):
            vote.update(outcome="refute", why="根拠の引用の値が、主張の値と違います")
            return vote
    rel = extract_json(llm.chat(COMPARE.format(a=claim["quote"], b=vote["answer"] or shown_quote), name=name,
                                sensitivity=sensitivity, temperature=0.0, task="compare"))
    relation = str((rel or {}).get("relation") or "").strip().lower() if isinstance(rel, dict) else ""
    if relation == "same":
        vote.update(outcome="support", why="根拠から得た答えが、主張と同じ内容です")
    elif relation == "different":
        vote.update(outcome="refute", why="根拠から得た答えが、主張と食い違います")
    else:
        vote["why"] = "根拠から得た答えと主張が同じかどうか、判定できません"
    return vote


def judge_naive(llm, claim_text: str, passages: list[dict], *, sensitivity: str, check_quote: bool,
                name: str = "main") -> dict:
    """比較用の素の判定（実験の条件 1・2）。主張と根拠を見せて判定させる。check_quote で引用の照合を足す。"""
    order = list(range(len(passages)))
    data = extract_json(llm.chat(NAIVE.format(passages=_passages(passages, order), claim=claim_text), name=name,
                                 sensitivity=sensitivity, task="naive"))
    verdict = str((data or {}).get("verdict") or "").strip().lower() if isinstance(data, dict) else ""
    vote = {"outcome": verdict if verdict in ("support", "refute", "nei") else "unclear",
            "quote": str((data or {}).get("quote") or "")[:400] if isinstance(data, dict) else "", "quote_ok": None}
    if vote["outcome"] in ("support", "refute"):
        vote["quote_ok"] = bool(vote["quote"]) and _find_quote(vote["quote"], passages)[0] >= 0
        if check_quote and not vote["quote_ok"]:
            vote["outcome"] = "invalid"
    return vote


def tally(votes: list[dict]) -> tuple[str, float | None, str]:
    """(多数の結果, フリップ率, 内訳の文)。フリップ率 = 多数と違う判定の割合（1 回だけなら None）。"""
    count = Counter(v["outcome"] for v in votes)
    top, n = count.most_common(1)[0]
    flip = None if len(votes) < 2 else round(1 - n / len(votes), 3)
    detail = "・".join(f"{OUTCOME_LABEL[k]} {c}" for k, c in count.most_common())
    return top, flip, detail


def verify(llm, claim: dict, units: list[dict], params: dict, *, sensitivity: str, cancelled=None) -> dict:
    """主張 1 件を根拠と照合する。{verdict, reason, votes, flip, evidence, passages}。

    params: depth（standard / deep）・repeats・repeat_scope（support / all）・judges（別モデルにする接続の id）・
            flip_limit・repeat_temperature
    念入りでは、主のモデルが判定を繰り返すあいだに、別モデルもそれぞれ 1 回ずつ同時に判定する。
    """
    passages = retrieve(claim["quote"] + " " + claim.get("question", ""), units)
    if not passages:
        return {"verdict": "weak", "reason": "根拠の資料に、この主張に関係する箇所が見つかりません", "votes": [],
                "flip": None, "evidence": [], "passages": 0}
    votes = [judge(llm, claim, passages, sensitivity=sensitivity)]
    deep = params.get("depth") == "deep" and (params.get("repeat_scope") == "all" or votes[0]["outcome"] == "support")
    notes = []
    if deep:
        rng = random.Random(claim.get("id", ""))
        others = [j for j in params.get("judges") or [] if llm.ready(j)]
        with ThreadPoolExecutor(max_workers=max(1, len(others))) as pool:
            waiting = [(j, pool.submit(judge, llm, claim, passages, sensitivity=sensitivity, name=j)) for j in others]
            for _ in range(max(1, int(params.get("repeats", 5))) - 1):
                if cancelled and cancelled():
                    break
                votes.append(judge(llm, claim, passages, sensitivity=sensitivity, rng=rng,
                                   temperature=float(params.get("repeat_temperature", 0.7))))
            for j, job in waiting:
                try:
                    votes.append(job.result())
                except Exception as e:  # noqa: BLE001 - 別モデルが止まっていても、ほかの判定は使う
                    notes.append(f"別モデル（{llm.label(j)}）の判定は取れませんでした（{str(e)[:80]}）")
    top, flip, detail = tally(votes)
    pick = next(v for v in votes if v["outcome"] == top)
    if flip is not None and flip > float(params.get("flip_limit", 0.2)) + 1e-9:
        verdict = "review"
        reason = f"判定が割れました（{len(votes)} 回のうち {detail}。フリップ率 {flip:.0%}）"
    else:
        verdict = OUTCOME_VERDICT[top]
        reason = pick["why"]
        if top == "refute" and (pick["value"] or pick["answer"]):
            mine = _claim_value(claim)
            reason += f"（根拠は「{pick['value'] or pick['answer']}」" + (f"、主張は「{mine}」" if mine else "") + "）"
        if flip:
            reason += f"（{len(votes)} 回のうち {detail}）"
    evidence = []
    if pick["src"] >= 0:
        p = passages[pick["src"]]
        evidence.append({"label": p.get("label", ""), "url": p.get("url", ""), "loc": p.get("loc", ""),
                         "quote": pick["quote"], "answer": pick["answer"], "page": p.get("page")})
    return {"verdict": verdict, "reason": reason + ("。" + "。".join(notes) if notes else ""), "votes": votes,
            "flip": flip, "evidence": evidence, "passages": len(passages)}

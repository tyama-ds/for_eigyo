"""検査 C: 根拠との照合（4 層の検証役）。

層 1 根拠の捏造 … 根拠の一字一句の引用を必須にし、文字列で照合する。一致しない判定は採用しない（プログラム）
層 2 偽の反証   … 反証にも矛盾箇所の引用を必須にする。示せない反証は「根拠不足」に下げる（プログラム）
層 3 同調       … 主張を見せず、根拠と質問だけを渡して答えさせ、その答えと主張を突き合わせる（LLM・目隠し）。
                  数値・日付は、確かめた引用の中で「主張と同じ項目・時点・条件の値」をプログラムが選び（bind.py）、
                  その値と主張の値を比べる。引用に主張の数字があるだけでは支持にしない。LLM の答えの値が、引用の中で
                  別の項目・別の時点の値なら「判定できず」にする
層 4 偽の支持   … 判定を複数回と別の接続で取る（LLM と集計）。
                  ・同じモデルの繰り返しで入れ替わる割合（フリップ率）が上限を超えたら「要確認」
                  ・引用の確かめを通った「支持」と「反証」が両方あれば、回数や上限によらず「要確認」（双方の引用を示す）
                  ・別の接続が「根拠に無い」・引用不一致・失敗のときは、主のモデルの判定を保ち、食い違いとして記録する

根拠の探し方: 主張の文での検索に加えて、主張の値を除いた質問・対象・項目・時点でも探し、両方の候補を合わせる
（主張の誤った値と同じ数字を持つだけの段落に、正しい値の段落が押し出されないようにする）。
長い根拠は重なりを持たせて分け、LLM には分けた範囲をそのまま見せる。引用の確かめは、見せた範囲に対して行う。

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
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor

from . import bind as B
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

SAME = """[TASK:rc_same]
「主張の項目」と、根拠の文の ■ に入る値が、同じ対象・同じ項目・同じ時点のものかを判定します。値は伏せてあります（＿ は別の値）。

- same: 同じ対象・同じ項目（言い回しの違いだけ。根拠の側で対象が省かれているだけのときも same）
- different: 別の対象・別の項目・別の時点・別の条件（連結と単体、予測と実績、国内と海外 など）
- unclear: どちらとも言えない

JSON だけを返します: {{"relation": "same"}}

# 主張の項目
{a}

# 根拠の文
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


CHUNK, OVERLAP = 700, 150               # 長い根拠を分ける長さと、隣どうしの重なり（文字）
_BREAK = re.compile(r"[。．！？!?\n]|\.(?=\s)")


def chunks(unit: dict) -> list[dict]:
    """長い根拠を、重なりを持たせて分ける（文の切れ目で切る）。短ければそのまま 1 つ。"""
    text = unit["text"]
    if len(text) <= CHUNK:
        return [unit]
    ends = [m.end() for m in _BREAK.finditer(text)]
    out, start = [], 0
    while True:
        end = min(len(text), start + CHUNK)
        if end < len(text):
            i = bisect_right(ends, end)
            if i and ends[i - 1] > start + CHUNK - 200:
                end = ends[i - 1]
        out.append({k: v for k, v in unit.items() if not k.startswith("_")} | {"text": text[start:end], "part": len(out) + 1})
        if end >= len(text):
            return out
        i = bisect_right(ends, end - OVERLAP)            # 次は、重なりの手前の文の頭から
        nxt = ends[i - 1] if i and ends[i - 1] > start else end - OVERLAP
        start = nxt if nxt > start else end


def _pool(units: list[dict]) -> list[dict]:
    """根拠を分けたもの（語の集まりつき）。同じ根拠を何度も分けないよう、根拠に覚えさせる。"""
    out = []
    for u in units:
        if "_chunks" not in u:
            u["_chunks"] = [c | {"_tok": tokens(c["text"])} for c in chunks(u)]
        out += u["_chunks"]
    return out


def blind_query(claim: dict) -> str:
    """主張の値を除いた検索の言葉（質問・対象・項目・時点）。年度や社名の数字は残す。"""
    text = N.nfkc(" ".join(str(claim.get(k) or "") for k in ("question", "subject", "item", "time"))).replace(",", "")
    for t in tokens(_claim_value(claim)):
        if t[0].isdigit():
            text = re.sub(rf"(?<![\d.]){re.escape(t)}(?![\d.])", " ", text, flags=re.I)
    return text.strip()


def _rank(q: set[str], pool: list[dict]) -> list[int]:
    """関係のありそうな順の番号（珍しい語ほど重く数える）。"""
    if not q:
        return []
    df = Counter(t for c in pool for t in c["_tok"] if t in q)
    n = len(pool)
    scored = []
    for i, c in enumerate(pool):
        hit = q & c["_tok"]
        if len(hit) < max(2, math.ceil(len(q) * 0.12)):
            continue
        scored.append((sum(math.log(1 + n / df[t]) for t in hit) / math.sqrt(1 + len(c["_tok"]) / 200), i))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [i for _, i in scored]


def retrieve(queries, units: list[dict], k: int = 5, max_chars: int = 3200) -> list[dict]:
    """主張に関係のありそうな根拠の段落（LLM 0 回）。検索の言葉ごとの順位を、1 つずつ交互に取って合わせる。"""
    queries = [queries] if isinstance(queries, str) else list(queries)
    if not units:
        return []
    pool = _pool(units)
    ranks = [r for r in (_rank(tokens(q), pool) for q in queries if q) if r]
    out, seen, used = [], set(), 0
    for depth in range(max((len(r) for r in ranks), default=0)):
        for r in ranks:
            if depth >= len(r) or r[depth] in seen or len(out) >= k:
                continue
            c = pool[r[depth]]
            if used + len(c["text"]) > max_chars and out:
                continue
            seen.add(r[depth])
            out.append(c)
            used += len(c["text"])
    return out


def _passages(passages: list[dict], order: list[int]) -> str:
    """LLM に見せる根拠（分けた範囲をそのまま。途中で切らない = 引用の確かめと同じ範囲）。"""
    return "\n\n".join(f"[{n + 1}] {passages[i]['text']}" for n, i in enumerate(order))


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


def _same_item(llm, tgt: dict, fact: dict, *, name: str, sensitivity: str, memo: dict | None) -> str:
    """語の重なりでは確かめ切れないとき、同じ対象・項目かを LLM に聞く（値は伏せる）。same / different / unclear。"""
    key = (name, tgt["phrase"], fact["masked"])
    if memo is not None and key in memo:
        return memo[key]
    rel = extract_json(llm.chat(SAME.format(a=tgt["phrase"], b=fact["masked"]), name=name, sensitivity=sensitivity,
                                temperature=0.0, task="same"))
    out = str((rel or {}).get("relation") or "").strip().lower() if isinstance(rel, dict) else ""
    out = out if out in ("same", "different") else "unclear"
    if memo is not None:
        memo[key] = out
    return out


def _window(quote: str, hit: list[int] | None, size: int = 400) -> tuple[str, list[int] | None]:
    """載せる引用（長いときは、比べた値が見える範囲を切り出す）と、その中での値の位置。"""
    if len(quote) <= size or not hit:
        return quote[:size], hit if hit and hit[1] <= size else None
    start = max(0, min(hit[0] - size // 3, len(quote) - size))
    return quote[start:start + size], [hit[0] - start, hit[1] - start]


def judge(llm, claim: dict, passages: list[dict], *, sensitivity: str, name: str = "main",
          temperature: float = 0.0, rng: random.Random | None = None, memo: dict | None = None) -> dict:
    """目隠しの判定を 1 回（層 1〜3）。

    {outcome, answer, value, quote, src, model, conn, why, raw, quote_check, bound, hit}
      raw         … LLM の答えそのものの種類（found / notfound / unreadable）
      quote_check … 引用の照合（ok 一致 / bad 根拠に無い / none 引用を示さなかった / skip 照合していない）
      bound       … 引用の中で、主張の項目・時点の値としてプログラムが選んだ数値   hit … その値の、quote の中での位置
    """
    order = list(range(len(passages)))
    if rng:
        rng.shuffle(order)                      # 繰り返すときは段落の並びを変える
    shown = [passages[i] for i in order]
    vote = {"outcome": "unclear", "answer": "", "value": "", "quote": "", "src": -1, "model": llm.label(name),
            "conn": name, "why": "", "raw": "unreadable", "quote_check": "skip", "bound": "", "hit": None}
    data = extract_json(llm.chat(BLIND.format(passages=_passages(passages, order), question=claim["question"]),
                                 name=name, sensitivity=sensitivity, temperature=temperature, task="blind"))
    if not isinstance(data, dict):
        vote["why"] = "LLM の答えを読めませんでした"
        return vote
    vote["answer"] = str(data.get("answer") or "")[:300]
    vote["value"] = str(data.get("value") or "")[:120]
    quote = str(data.get("quote") or "").strip()
    if data.get("found") is False or str(data.get("found")).lower() == "false":
        vote.update(outcome="nei", raw="notfound", nei="notin", why="根拠に答えが書かれていません")
        return vote
    vote["raw"] = "found"
    if not quote:                                # 答えたのに引用を示さない判定も採用しない
        vote.update(outcome="invalid", quote_check="none", why="LLM が、答えの根拠になる引用を示しませんでした")
        return vote
    at, shown_quote, near = _find_quote(quote, shown)
    if at < 0:                                   # 層 1・2: 引用が根拠に無い判定は採用しない
        vote.update(outcome="invalid", quote=quote[:300], quote_check="bad",
                    why="LLM が示した引用が根拠にありません" + (
                        "（近い文はあるが" + {"num": "数字が違う", "neg": "打ち消しが違う"}.get(near["why"], "言い回しが違う") + "）"
                        if near else ""))
        return vote
    vote.update(quote=shown_quote[:400], src=order[at], quote_check="ok")
    tgt = B.target(claim)
    if tgt["num"] is not None:                   # 層 3: 数値・日付は、引用の中の「同じ項目・時点の値」と比べる
        return _judge_number(llm, tgt, shown_quote, vote, name=name, sensitivity=sensitivity, memo=memo)
    when, seen = _years(claim.get("time", "")), _years(shown_quote)
    if when and seen and not when & seen:        # 別の時点の記述と比べて「反証」にしない
        vote.update(outcome="nei", nei="other", why=f"根拠の引用は別の時点（{'・'.join(sorted(seen))}年）の記述です")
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


def _judge_number(llm, tgt: dict, quote: str, vote: dict, *, name: str, sensitivity: str, memo: dict | None) -> dict:
    """数値・日付の主張: 引用の中で主張に当たる値をプログラムが選び、主張の値と比べる。決められなければ、そう返す。"""
    m = B.match(tgt, quote, vote["value"])
    f = m["fact"]
    if f:
        vote["bound"] = f["text"]
        vote["quote"], vote["hit"] = _window(quote, B.locate(quote, f))
    if m["status"] == "none":
        vote["why"] = "根拠の引用に、主張の値と比べられる数値がありません"
    elif m["status"] == "other":
        vote.update(outcome="nei", nei="other", why=m["why"])
    elif m["status"] != "ok":                    # conflict・ambiguous
        vote["why"] = m["why"]
    else:
        rel = _same_item(llm, tgt, f, name=name, sensitivity=sensitivity, memo=memo) if m["ask"] else "same"
        got = B.compare(tgt, f)
        if rel == "different":
            vote.update(outcome="nei", nei="other", why=f"根拠の引用にあるのは、主張とは別の対象・項目の値です（{f['noun'][:30] or f['text']}）")
        elif rel != "same":
            vote["why"] = "根拠の引用の値が、主張と同じ対象・項目のものか、確かめられません"
        elif got == "same":
            vote.update(outcome="support", why="根拠の引用で、主張と同じ項目の値が、主張と同じです")
        elif got == "different":
            vote.update(outcome="refute", why="根拠の引用の値が、主張の値と違います")
        else:
            vote["why"] = f"根拠には「{f['text']}{'以上' if f['bound'][:1] == '>' else '以下' if f['bound'] else ''}」と書かれていて、主張の値と同じとは言えません"
    return vote


def judge_naive(llm, claim_text: str, passages: list[dict], *, sensitivity: str, check_quote: bool,
                name: str = "main") -> dict:
    """比較用の素の判定（実験の条件 1・2）。主張と根拠を見せて判定させる。check_quote で引用の照合を足す。

    {outcome, quote, quote_ok, raw, quote_check}
      raw         … LLM の答えそのもの（found 支持か反証と答えた / notfound 根拠からは分からないと答えた / unreadable）
      quote_check … ok 一致 / bad 根拠に無い / none 引用を示さなかった / skip 確かめていない（支持・反証でないとき）
    """
    passages = [c for p in passages for c in chunks(p)]         # 見せる範囲と、引用を確かめる範囲を同じにする
    order = list(range(len(passages)))
    data = extract_json(llm.chat(NAIVE.format(passages=_passages(passages, order), claim=claim_text), name=name,
                                 sensitivity=sensitivity, task="naive"))
    verdict = str((data or {}).get("verdict") or "").strip().lower() if isinstance(data, dict) else ""
    vote = {"outcome": verdict if verdict in ("support", "refute", "nei") else "unclear",
            "quote": str((data or {}).get("quote") or "")[:400] if isinstance(data, dict) else "", "quote_ok": None,
            "raw": {"support": "found", "refute": "found", "nei": "notfound"}.get(verdict, "unreadable"), "quote_check": "skip"}
    if vote["outcome"] in ("support", "refute"):
        vote["quote_check"] = "none" if not vote["quote"] else "ok" if _find_quote(vote["quote"], passages)[0] >= 0 else "bad"
        vote["quote_ok"] = vote["quote_check"] == "ok"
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


def _evidence(p: dict, vote: dict, conns: list[str]) -> dict:
    return {"label": p.get("label", ""), "url": p.get("url", ""), "loc": p.get("loc", ""), "quote": vote["quote"],
            "answer": vote["answer"], "page": p.get("page"), "value": vote["bound"], "hit": vote["hit"],
            "origin": p.get("origin", ""), "source": p.get("source", ""), "side": vote["outcome"], "conns": conns}


def verify(llm, claim: dict, units: list[dict], params: dict, *, sensitivity: str, cancelled=None) -> dict:
    """主張 1 件を根拠と照合する。

    {verdict, code, reason, votes, flip, split, by_conn, evidence, passages, note}
      flip    … 主のモデルの繰り返しの中で、多数と違う判定の割合（1 回だけなら None）
      split   … 主のモデルの多数と違う結果を出した、別の接続 [{conn, label, outcome}]
      by_conn … 接続ごとの判定 [{conn, label, model, role: main / other, votes: {結果: 回数}, same_model, failed}]
      code    … 判定の決まり方（match 一致 / differ 食い違い / notin / other / badquote / ambiguous / split 揺れた /
                conflict 支持と反証が併存 / unsure 抜き出しがあいまい）
    params: depth（standard / deep）・repeats・repeat_scope（support / all）・judges（別に判定させる接続の id）・
            flip_limit（同じモデルの揺れの上限）・repeat_temperature
    念入りでは、主のモデルが判定を繰り返すあいだに、別の接続もそれぞれ 1 回ずつ同時に判定する。
    """
    blank = {"votes": [], "flip": None, "split": [], "by_conn": [], "evidence": [], "passages": 0, "note": ""}
    if claim.get("unsure"):                     # 抜き出しがあいまいな主張は、誤った値で根拠に当てない
        return blank | {"verdict": "review", "code": "unsure",
                        "reason": f"主張の抜き出しがあいまいなので、照合していません（{claim['unsure']}）"}
    passages = retrieve([blind_query(claim), claim["quote"] + " " + claim.get("question", "")], units)
    memo: dict = {}
    if not passages:
        return blank | {"verdict": "weak", "code": "notin", "reason": "この主張に関係する箇所が見つかりません"}
    mine = [judge(llm, claim, passages, sensitivity=sensitivity, memo=memo)]
    deep = params.get("depth") == "deep" and (params.get("repeat_scope") == "all" or mine[0]["outcome"] == "support")
    others, failed = [], {}
    asked = [j for j in params.get("judges") or [] if llm.ready(j)] if deep else []
    if deep:
        rng = random.Random(claim.get("id", ""))
        with ThreadPoolExecutor(max_workers=max(1, len(asked))) as pool:
            waiting = [(j, pool.submit(judge, llm, claim, passages, sensitivity=sensitivity, name=j, memo=memo))
                       for j in asked]
            for _ in range(max(1, int(params.get("repeats", 5))) - 1):
                if cancelled and cancelled():
                    break
                mine.append(judge(llm, claim, passages, sensitivity=sensitivity, rng=rng, memo=memo,
                                  temperature=float(params.get("repeat_temperature", 0.7))))
            for j, job in waiting:
                try:
                    others.append(job.result())
                except Exception as e:  # noqa: BLE001 - 別の接続が止まっていても、ほかの判定は使う
                    failed[j] = str(e)[:80]
    votes = mine + others
    top, flip, detail = tally(mine)                 # フリップ率は、同じモデル（主のモデル）の繰り返しの中だけで数える
    pick = next(v for v in mine if v["outcome"] == top)
    split = [{"conn": v["conn"], "label": v["model"], "outcome": v["outcome"]} for v in others if v["outcome"] != top]
    main_model = str(llm.profile().get("model") or "")
    by_conn = [{"conn": "main", "label": llm.label(), "model": main_model, "role": "main",
                "votes": dict(Counter(v["outcome"] for v in mine)), "same_model": False, "failed": ""}]
    for j in asked:
        model = str(llm.profile(j).get("model") or "")
        by_conn.append({"conn": j, "label": llm.label(j), "model": model, "role": "other",
                        "votes": dict(Counter(v["outcome"] for v in others if v["conn"] == j)),
                        "same_model": bool(model) and model == main_model, "failed": failed.get(j, "")})
    twins = [b["label"] for b in by_conn if b["same_model"]]
    note = f"接続 {'・'.join(twins)} は、主のモデルと同じモデル名（{main_model}）です。独立した判定とは限りません" if twins else ""

    def who(outcome: str) -> tuple[str, list[str]]:
        conns = list(dict.fromkeys(v["conn"] for v in votes if v["outcome"] == outcome))
        return "・".join(f"{llm.label(c)} {sum(v['conn'] == c and v['outcome'] == outcome for v in votes)} 回" for c in conns), conns

    def shown(outcome: str) -> list[dict]:
        v = next((v for v in votes if v["outcome"] == outcome and v["src"] >= 0), None)
        return [_evidence(passages[v["src"]], v, who(outcome)[1])] if v else []

    limit = float(params.get("flip_limit", 0.2))
    has = {v["outcome"] for v in votes}
    if {"support", "refute"} <= has:               # どちらも引用の確かめを通っている: 回数の多さでは決めない
        verdict, code = "review", "conflict"
        reason = f"引用の確かめを通った「支持」と「反証」の両方があります（支持: {who('support')[0]}／反証: {who('refute')[0]}）"
        evidence = shown("support") + shown("refute")
    elif flip is not None and flip > limit + 1e-9:
        verdict, code = "review", "split"
        reason = f"同じモデルに繰り返し聞くと、判定が揺れました（{llm.label()} の {len(mine)} 回のうち {detail}。フリップ率 {flip:.0%}）"
        evidence = shown(top)
    else:
        verdict = OUTCOME_VERDICT[top]
        code = {"support": "match", "refute": "differ", "nei": pick.get("nei", "notin"), "invalid": "badquote",
                "unclear": "ambiguous"}[top]
        reason = pick["why"]
        if top == "refute" and (pick["bound"] or pick["value"] or pick["answer"]):
            value = _claim_value(claim)
            reason += f"（根拠は「{pick['bound'] or pick['value'] or pick['answer']}」" + (f"、主張は「{value}」" if value else "") + "）"
        if flip:
            reason += f"（{llm.label()} の {len(mine)} 回のうち {detail}）"
        evidence = shown(top) if top in ("support", "refute") else []
    if split and code != "conflict":
        reason += "。別の接続（" + "・".join(f"{x['label']}: {OUTCOME_LABEL[x['outcome']]}" for x in split) + "）は、違う結果でした"
    for j, why in failed.items():
        reason += f"。別の接続（{llm.label(j)}）の判定は取れませんでした（{why}）"
    return {"verdict": verdict, "code": code, "reason": reason, "votes": votes, "flip": flip, "split": split,
            "by_conn": by_conn, "evidence": evidence, "passages": len(passages), "note": note}

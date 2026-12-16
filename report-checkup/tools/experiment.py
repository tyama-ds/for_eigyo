"""検証役の設計を数字で比べる（誤りを埋め込んだデータで 4 条件を測る）。

段落（根拠）から数値を含む文を 1 つ選び、次の 3 種類の主張を作る。正解が分かっているので、検証役の誤りを数えられる。
  faithful … 元の文のまま                       → 正解は「支持」
  altered  … 数値を書き換えた文                 → 正解は「反証」
  absent   … 元の文。ただし根拠からその文を除く → 正解は「根拠不足」

条件
  1 素の判定           主張と根拠を見せて判定させる
  2 ＋引用の照合       1 に、引用が根拠に一字一句あるかの確認を足す（層 1・2）
  3 ＋目隠し           主張を質問に変え、根拠だけで答えさせて突き合わせる（層 1〜3 = 標準）
  4 ＋繰り返し・別の接続 3 を N 回＋別の接続で取り、揺れたら・支持と反証が併存したら要確認へ（層 1〜4 = 念入り）

記録
  1 件・1 条件ごとに、変換前の各票（LLM の答えの種類 raw・引用の確かめ quote_check・その票の結果 outcome）と、
  最終判定（final）を分けて持つ。条件 4（念入り）は、主のモデルの繰り返しと別の接続の、全部の票を持つ。

指標（どれも 分子／分母 を一緒に出す。分母が 0 のときは「算出不能」）
  最終判定で数えるもの
    偽の支持率     正解が「反証」「根拠不足」の件のうち、最終判定が「支持」だった件 ÷ 正解が「反証」「根拠不足」の件
    偽の反証率     正解が「支持」の件のうち、最終判定が「反証」だった件 ÷ 正解が「支持」の件
    支持の適合率   最終判定が「支持」の件のうち、正解も「支持」だった件 ÷ 最終判定が「支持」の件
    反証の再現率   正解が「反証」の件のうち、最終判定が「反証」だった件 ÷ 正解が「反証」の件
    保留の割合     最終判定が「支持」「反証」「根拠不足」のどれでもない件（要確認・引用不一致で不採用・判定できず・答えなし）÷ 全部の件
    正解率         最終判定が正解と同じ件 ÷ 全部の件
  票で数えるもの
    生の引用不一致率 引用が根拠と一致しなかった票 ÷ 引用の確かめを行った票（引用を示した票）。
                     引用を示さなかった票・答えを断った票・「根拠に無い」と答えた票・確かめていない票は分母に入れず、別に数える
    フリップ率       条件 4 で、主のモデルの繰り返しの中で多数と違った判定の割合の、件ごとの平均 ÷ 繰り返した件

--sample の結果は、モック LLM（決まった規則で答えるプログラム）での動作確認で、実際のモデルの精度ではない。

  python tools/experiment.py --sample                         # 付属の段落とモック LLM で動きを確かめる
  python tools/experiment.py --input paras.jsonl --repeats 5  # 1 行 1 段落の JSONL（{"text": "…"}）かテキスト。設定の LLM を使う
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from checkup import claims as C, config, numbers as N, verifier as V  # noqa: E402
from checkup.llm import LLM, LLMError  # noqa: E402

KINDS = {"faithful": "support", "altered": "refute", "absent": "nei"}
CONDITIONS = ("1 素の判定", "2 ＋引用の照合", "3 ＋目隠し", "4 ＋繰り返し・別の接続")
DECIDED = ("support", "refute", "nei")          # これ以外の最終判定は「保留」
DEFINITIONS = {
    "偽の支持率": "正解が「反証」「根拠不足」の件のうち、最終判定が「支持」だった件。分母 = 正解が「反証」「根拠不足」の件",
    "偽の反証率": "正解が「支持」の件のうち、最終判定が「反証」だった件。分母 = 正解が「支持」の件",
    "支持の適合率": "最終判定が「支持」の件のうち、正解も「支持」だった件。分母 = 最終判定が「支持」の件",
    "反証の再現率": "正解が「反証」の件のうち、最終判定が「反証」だった件。分母 = 正解が「反証」の件",
    "保留の割合": "最終判定が「支持」「反証」「根拠不足」のどれでもない件（要確認・引用不一致で不採用・判定できず・答えなし）。分母 = 全部の件",
    "生の引用不一致率": "引用が根拠と一致しなかった票。分母 = 引用の確かめを行った票（条件 4 は全部の票。引用の無い票・断った票・「根拠に無い」の票は入れない）",
    "フリップ率": "条件 4 で、主のモデルの繰り返しの中で多数と違った判定の割合の平均。分母 = 繰り返した件",
    "正解率": "最終判定が正解と同じ件。分母 = 全部の件",
}
_DIGITS = re.compile(r"\d[\d,]*(?:\.\d+)?")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in re.findall(r"[^。\n]+。", text) if len(s.strip()) >= 12]


def alter(sentence: str, rng: random.Random) -> str | None:
    """文の中の数値を 1 つ、別の値に書き換える（年は避ける。桁区切りと小数の桁はそのまま）。"""
    nums = N.find_numbers(sentence)
    pick = [n for n in nums if not (n["unit"] in ("年", "年度") and 1900 <= n["value"] <= 2100)] or nums
    if not pick:
        return None
    n = pick[-1]
    m = _DIGITS.search(sentence, n["start"], n["end"])
    if not m:
        return None
    raw = m.group(0)
    dec = len(raw.split(".")[1]) if "." in raw else 0
    old = float(raw.replace(",", ""))
    new = old
    while abs(new - old) < 10 ** -dec:
        new = round(old * rng.choice((0.6, 0.75, 1.2, 1.35, 1.5)) + (1 if old < 5 and not dec else 0), dec)
    text = f"{new:,.{dec}f}" if "," in raw else f"{new:.{dec}f}"
    return sentence[:m.start()] + text + sentence[m.end():]


def build(paragraphs: list[str], seed: int = 0) -> list[dict]:
    rng, items = random.Random(seed), []
    for i, para in enumerate(paragraphs):
        cands = [s for s in sentences(para) if N.find_numbers(s)]
        if not cands:
            continue
        base = rng.choice(cands)
        changed = alter(base, rng)
        rest = para.replace(base, "").strip()
        if not changed or len(rest) < 20:
            continue
        items += [{"id": f"P{i + 1}-faithful", "kind": "faithful", "claim": base, "evidence": para},
                  {"id": f"P{i + 1}-altered", "kind": "altered", "claim": changed, "evidence": para},
                  {"id": f"P{i + 1}-absent", "kind": "absent", "claim": base, "evidence": rest}]
    return items


def as_claim(llm: LLM, item: dict, sensitivity: str) -> dict | None:
    got, _ = C.extract(llm, [{"page": 1, "locator": "", "heading": "", "text": item["claim"]}], sensitivity=sensitivity,
                       min_chars=1)
    got = [c for c in got if c["question"]]
    return dict(got[0], id=item["id"]) if got else None


def _vote(v: dict) -> dict:
    """検証役の 1 票から、記録に残す部分（変換前の答えの種類・引用の確かめ・その票の結果）。"""
    return {"conn": v.get("conn", "main"), "raw": v.get("raw", ""), "quote_check": v.get("quote_check", "skip"),
            "outcome": v.get("outcome", "")}


REFUSED = {"conn": "main", "raw": "refused", "quote_check": "skip", "outcome": "refused"}


def run_item(llm: LLM, item: dict, params: dict, sensitivity: str) -> dict:
    """1 件を 4 条件で判定する。{条件: {final 最終判定, votes 各票（変換前）, flip, note}}"""
    units = [{"label": "根拠", "loc": "", "text": t} for t in V_paragraphs(item["evidence"])]
    try:
        naive = V.judge_naive(llm, item["claim"], units, sensitivity=sensitivity, check_quote=False)
        one = {"conn": "main", "raw": naive["raw"], "quote_check": naive["quote_check"], "outcome": naive["outcome"]}
        bad = naive["quote_check"] in ("bad", "none")
        out = {CONDITIONS[0]: {"final": naive["outcome"], "votes": [one], "flip": None},
               CONDITIONS[1]: {"final": "invalid" if bad else naive["outcome"], "flip": None,
                               "votes": [one | {"outcome": "invalid" if bad else naive["outcome"]}]}}
    except LLMError as e:
        out = {c: {"final": "error", "votes": [REFUSED], "flip": None, "note": str(e)[:120]} for c in CONDITIONS[:2]}
    try:
        claim = as_claim(llm, item, sensitivity)
    except LLMError:
        claim = None
    if claim is None:
        out[CONDITIONS[2]] = out[CONDITIONS[3]] = {"final": "unclear", "votes": [], "flip": None,
                                                   "note": "主張を抜き出せませんでした"}
        return out
    for name, depth in ((CONDITIONS[2], "standard"), (CONDITIONS[3], "deep")):
        try:
            r = V.verify(llm, claim, units, {**params, "depth": depth}, sensitivity=sensitivity)
        except LLMError as e:
            out[name] = {"final": "error", "votes": [REFUSED], "flip": None, "note": str(e)[:120]}
            continue
        final = {"support": "support", "refute": "refute", "weak": "nei", "review": "review"}[r["verdict"]]
        out[name] = {"final": final, "votes": [_vote(v) for v in r["votes"]], "flip": r["flip"], "code": r["code"],
                     "split": len(r["split"])}
    return out


def V_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()] or [text]


def count_votes(votes: list[dict]) -> dict:
    """票の内訳。引用の確かめを行った票（checked）と、行わなかった理由ごとの票を別々に数える。"""
    out = {"votes": len(votes), "checked": 0, "bad": 0, "missing_quote": 0, "notfound": 0, "refused": 0, "unchecked": 0}
    for v in votes:
        check = v.get("quote_check")
        if check in ("ok", "bad"):
            out["checked"] += 1
            out["bad"] += check == "bad"
        elif check == "none":
            out["missing_quote"] += 1               # 答えたのに引用を示さなかった
        elif v.get("raw") == "refused":
            out["refused"] += 1                     # LLM が答えを断った・返さなかった
        elif v.get("raw") == "notfound":
            out["notfound"] += 1                    # 「根拠に無い」と答えた（引用は要らない）
        else:
            out["unchecked"] += 1                   # 答えを読めなかった など
    return out


def _rate(num: int, den: int) -> dict:
    return {"value": round(num / den, 3) if den else None, "num": num, "den": den}


def score(items: list[dict], results: list[dict]) -> dict:
    """{条件: {指標: {value, num, den}, "票": 票の内訳}}。value が None = 分母が 0（算出不能）。"""
    table = {}
    for cond in CONDITIONS:
        rows = [(it, r[cond]) for it, r in zip(items, results)]
        truth = lambda kind: [x for it, x in rows if KINDS[it["kind"]] == kind]  # noqa: E731
        wrong = truth("refute") + truth("nei")
        said = lambda final: [(it, x) for it, x in rows if x["final"] == final]  # noqa: E731
        counts = count_votes([v for _, x in rows for v in x.get("votes") or []])
        flips = [x["flip"] for _, x in rows if x.get("flip") is not None] if cond == CONDITIONS[3] else []
        table[cond] = {
            "偽の支持率": _rate(sum(x["final"] == "support" for x in wrong), len(wrong)),
            "偽の反証率": _rate(sum(x["final"] == "refute" for x in truth("support")), len(truth("support"))),
            "支持の適合率": _rate(sum(it["kind"] == "faithful" for it, _ in said("support")), len(said("support"))),
            "反証の再現率": _rate(sum(x["final"] == "refute" for x in truth("refute")), len(truth("refute"))),
            "保留の割合": _rate(sum(x["final"] not in DECIDED for _, x in rows), len(rows)),
            "生の引用不一致率": _rate(counts["bad"], counts["checked"]),
            "フリップ率": {"value": round(sum(flips) / len(flips), 3) if flips else None, "num": len(flips), "den": len(flips)},
            "正解率": _rate(sum(x["final"] == KINDS[it["kind"]] for it, x in rows), len(rows)),
        }
        table[cond]["票"] = counts
    return table


def _cell(name: str, cell: dict) -> str:
    if cell["value"] is None:
        return f"算出不能 ({cell['num']}/{cell['den']})"
    if name == "フリップ率":
        return f"{cell['value']:.1%} ({cell['den']} 件の平均)"
    return f"{cell['value']:.1%} ({cell['num']}/{cell['den']})"


def show(table: dict, n: int, mock: bool = False) -> str:
    cols = [c for c in next(iter(table.values())) if c != "票"]
    lines = []
    if mock:
        lines += ["※ モック LLM（決まった規則で答えるプログラム）での動作確認です。実際のモデルの精度ではありません。", ""]
    lines += [f"{n} 件（3 種類 × {n // 3} 段落）。各マスは 割合 (分子/分母)", "条件 | " + " | ".join(cols),
              "--- | " + " | ".join("---" for _ in cols)]
    for cond, row in table.items():
        lines.append(cond + " | " + " | ".join(_cell(c, row[c]) for c in cols))
    if any("票" in row for row in table.values()):
        lines += ["", "票の内訳（引用の確かめを行った票と、行わなかった理由）",
                  "条件 | 票 | 引用を確かめた | うち不一致 | 引用を示さなかった | 「根拠に無い」 | 答えを断った | 確かめていない",
                  "--- | --- | --- | --- | --- | --- | --- | ---"]
        for cond, row in table.items():
            v = row.get("票")
            if v:
                lines.append(f"{cond} | {v['votes']} | {v['checked']} | {v['bad']} | {v['missing_quote']} | {v['notfound']} | "
                             f"{v['refused']} | {v['unchecked']}")
    lines += ["", "指標の定義と分母"] + [f"- {c}: {DEFINITIONS[c]}" for c in cols if c in DEFINITIONS]
    return "\n".join(lines)


def load_paragraphs(path: str) -> list[str]:
    text = Path(path).read_text(encoding="utf-8")
    if path.endswith(".jsonl"):
        return [str(json.loads(line).get("text") or "") for line in text.splitlines() if line.strip()]
    return V_paragraphs(text)


SAMPLE = [
    "2024年度の国内出荷台数は12,400台であった。前年度は10,000台であった。出荷先は自動車と電機が中心である。",
    "導入企業の平均の投資回収期間は3.4年であった。回答した企業は212社である。調査は2024年の秋に行った。",
    "国内の導入事業所は2024年度末に8,700か所となった。5年前は3,100か所であった。中小の事業所が増えている。",
    "国内の協働ロボットの市場規模は2024年度に820億円となった。2022年度は640億円であった。伸びは続いている。",
    "製造業の就業者は2023年に1,055万人となった。20年前は1,178万人であった。高齢の就業者の割合が上がっている。",
    "安全柵の無い設置は全体の62.5%を占めた。可搬質量の中央値は10.0kgであった。溶接の用途は少ない。",
]


def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):       # 日本語を出せないコンソール（英語版 Windows など）でも落とさない
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--input", help="段落のファイル（.jsonl は 1 行 1 段落、ほかは空行で区切る）")
    ap.add_argument("--sample", action="store_true", help="付属の段落とモック LLM で動かす（LLM の設定は要らない）")
    ap.add_argument("--limit", type=int, default=150, help="使う段落の数（既定 150 = 450 件）")
    ap.add_argument("--repeats", type=int, default=5, help="条件 4 で判定を取る回数")
    ap.add_argument("--no-alt", action="store_true", help="条件 4 で別の接続を使わない")
    ap.add_argument("--main", default="", help="主のモデルにする接続の id（既定: 設定の主のモデル）")
    ap.add_argument("--sensitivity", default="internal", choices=("internal", "public"))
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--out", help="結果を書く JSON")
    args = ap.parse_args(argv)
    if args.sample:
        sys.path.insert(0, str(ROOT / "tests"))
        import mock_llm
        srv = mock_llm.start()
        cfg = config.clean({"llm": {"primary": "mock", "profiles": [
            {"id": "mock", "name": "mock", "base_url": f"http://127.0.0.1:{srv.server_address[1]}/v1", "model": "mock",
             "enabled": True}]}})
        paragraphs = SAMPLE
    elif args.input:
        cfg, paragraphs = config.load(), load_paragraphs(args.input)
        if not config.plan(cfg, args.sensitivity, args.main)["main"]:
            print("[エラー] 使える LLM の接続がありません（アプリの「設定」で入れてください。社外秘の段落には"
                  "「社外秘も送ってよい」接続が要ります。公開の段落なら --sensitivity public）")
            return 2
    else:
        ap.print_help()
        return 2
    items = build(paragraphs[:args.limit], args.seed)
    if not items:
        print("[エラー] 数値を含む文のある段落がありません")
        return 2
    use = config.plan(cfg, args.sensitivity, args.main)      # 段落の区分で使える接続（主のモデルと別モデル）
    llm = LLM(cfg, use["main"])
    params = {"repeats": args.repeats, "repeat_scope": "all", "judges": [] if args.no_alt else use["judges"],
              "flip_limit": cfg["check"]["flip_limit"], "repeat_temperature": cfg["check"]["repeat_temperature"]}
    results = []
    for i, it in enumerate(items, 1):
        results.append(run_item(llm, it, params, args.sensitivity))
        if i % 10 == 0 or i == len(items):
            print(f"{i} / {len(items)} 件（LLM {llm.calls} 回）", file=sys.stderr, flush=True)
    table = score(items, results)
    print(show(table, len(items), mock=args.sample))
    if args.out:
        Path(args.out).write_text(json.dumps({"params": params, "model": llm.label("main"), "judges": [llm.label(j) for j in params["judges"]],
                                              "mock": bool(args.sample), "definitions": DEFINITIONS, "table": table,
                                              "items": [dict(it, result=r) for it, r in zip(items, results)]},
                                             ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

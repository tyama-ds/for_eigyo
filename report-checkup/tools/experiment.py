"""検証役の設計を数字で比べる（誤りを埋め込んだデータで 4 条件を測る）。

段落（根拠）から数値を含む文を 1 つ選び、次の 3 種類の主張を作る。正解が分かっているので、検証役の誤りを数えられる。
  faithful … 元の文のまま                       → 正解は「支持」
  altered  … 数値を書き換えた文                 → 正解は「反証」
  absent   … 元の文。ただし根拠からその文を除く → 正解は「根拠不足」

条件
  1 素の判定           主張と根拠を見せて判定させる
  2 ＋引用の照合       1 に、引用が根拠に一字一句あるかの確認を足す（層 1・2）
  3 ＋目隠し           主張を質問に変え、根拠だけで答えさせて突き合わせる（層 1〜3 = 標準）
  4 ＋繰り返し・別モデル 3 を N 回＋別モデルで取り、割れたら要確認へ（層 1〜4 = 念入り）

指標
  偽の支持率   正解が「反証」「根拠不足」の主張を「支持」とした割合（いちばん危ない誤り）
  偽の反証率   正解が「支持」の主張を「反証」とした割合
  引用不一致率 支持・反証の判定のうち、示した引用が根拠に無かった割合（条件 2 以降は採用しない）
  フリップ率   条件 4 で、多数と違った判定の割合の平均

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
from checkup.llm import LLM  # noqa: E402

KINDS = {"faithful": "support", "altered": "refute", "absent": "nei"}
CONDITIONS = ("1 素の判定", "2 ＋引用の照合", "3 ＋目隠し", "4 ＋繰り返し・別モデル")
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


def run_item(llm: LLM, item: dict, params: dict, sensitivity: str) -> dict:
    """1 件を 4 条件で判定する。{条件: {outcome, quote_bad, flip}}"""
    units = [{"label": "根拠", "loc": "", "text": t} for t in V_paragraphs(item["evidence"])]
    naive = V.judge_naive(llm, item["claim"], units, sensitivity=sensitivity, check_quote=False)
    bad = naive["quote_ok"] is False
    out = {CONDITIONS[0]: {"outcome": naive["outcome"], "quote_bad": bad},
           CONDITIONS[1]: {"outcome": "invalid" if bad else naive["outcome"], "quote_bad": bad}}
    claim = as_claim(llm, item, sensitivity)
    if claim is None:
        out[CONDITIONS[2]] = out[CONDITIONS[3]] = {"outcome": "unclear", "quote_bad": False}
        return out
    one = V.verify(llm, claim, units, {**params, "depth": "standard"}, sensitivity=sensitivity)
    many = V.verify(llm, claim, units, {**params, "depth": "deep"}, sensitivity=sensitivity)
    for name, r in ((CONDITIONS[2], one), (CONDITIONS[3], many)):
        first = r["votes"][0]["outcome"] if r["votes"] else "nei"
        outcome = {"support": "support", "refute": "refute", "weak": "nei", "review": "review"}[r["verdict"]]
        out[name] = {"outcome": outcome, "quote_bad": first == "invalid", "flip": r["flip"]}
    return out


def V_paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()] or [text]


def score(items: list[dict], results: list[dict]) -> dict:
    table = {}
    for cond in CONDITIONS:
        rows = [(it, r[cond]) for it, r in zip(items, results)]
        wrong = [x for it, x in rows if it["kind"] != "faithful"]
        right = [x for it, x in rows if it["kind"] == "faithful"]
        judged = [x for _, x in rows if x["outcome"] in ("support", "refute", "invalid")]
        flips = [x["flip"] for _, x in rows if x.get("flip") is not None]
        rate = lambda hit, base: round(hit / len(base), 3) if base else None  # noqa: E731
        table[cond] = {
            "偽の支持率": rate(sum(x["outcome"] == "support" for x in wrong), wrong),
            "偽の反証率": rate(sum(x["outcome"] == "refute" for x in right), right),
            "引用不一致率": rate(sum(x["quote_bad"] for x in judged), judged),
            "フリップ率": round(sum(flips) / len(flips), 3) if flips and cond == CONDITIONS[3] else None,
            "要確認へ回した割合": rate(sum(x["outcome"] == "review" for _, x in rows), rows),
            "正解率": rate(sum(x["outcome"] == KINDS[it["kind"]] for it, x in rows), rows),
        }
    return table


def show(table: dict, n: int) -> str:
    cols = list(next(iter(table.values())))
    lines = [f"{n} 件（3 種類 × {n // 3} 段落）", "条件 | " + " | ".join(cols), "--- | " + " | ".join("---" for _ in cols)]
    for cond, row in table.items():
        lines.append(cond + " | " + " | ".join("—" if row[c] is None else f"{row[c]:.1%}" for c in cols))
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
    ap.add_argument("--no-alt", action="store_true", help="条件 4 で別モデルを使わない")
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
    print(show(table, len(items)))
    if args.out:
        Path(args.out).write_text(json.dumps({"params": params, "model": llm.label("main"), "judges": [llm.label(j) for j in params["judges"]], "table": table,
                                              "items": [dict(it, result=r) for it, r in zip(items, results)]},
                                             ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())

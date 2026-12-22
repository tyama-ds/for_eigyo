"""調査の時間（v0.27.0）: 所要時間の見込みと、時間の上限。

見込み: 調査が LLM を呼んだ記録（research_calls。v0.19.0）から、LLM（プロファイルとモデル）ごと・仕事の種類
（計画・事実の抜き出し・執筆）ごとに 1 回の時間の中央値を出し、「回数 × 中央値」の和で見積もる。点検の中央値 1 つで
見積もっていた前の版と違い、仕事の種類の違い（推論モデルは抜き出しの思考が長い、など）が入る。

- 記録が MIN_RECORDS 回に満たない LLM は、いまどおり点検の中央値か既定の目安（1 回の秒数）を使い「目安」と出す。
  記録はあるが、まだ呼んでいない種類（ひな形から始めて計画が無い、など）は、その LLM のすべての記録の中央値を使う。
- 読み済みの段落（v0.26.0）で省ける抜き出しの回数は引く。
- 「同時に送る数」（取り込みと共用）が 2 以上なら、観点を 2 つずつ並べて読み、節を 2 つずつ並べて書く分を縮める
  （要旨は節がそろってから書くので縮めない。比較表は対象どうしで段落を分け合うため、読むのは 1 つずつ）。

時間の上限: 依頼・計画・自動の更新で「なし／10 分／30 分／1 時間」を選ぶ。上限から執筆の分（執筆の回数 × 執筆 1 回の
中央値）を引いた時刻で読むのをやめ、残りの観点は読まずに執筆へ移る（research.run）。
"""
from __future__ import annotations

import statistics
import time

from . import db

KINDS = {"plan": "計画", "extract": "抜き出し", "write": "執筆"}
WRITE_TASKS = ("research_section", "research_target", "research_period", "research_summary",
               "research_compare_summary", "research_timeline_summary")
MIN_RECORDS = 5             # これより記録が少ない LLM は「目安」（点検の中央値か既定の秒数）
RECENT = 200                # 仕事の種類ごとに見る、最近の記録の数
LANES = 2                   # 「同時に送る数」が 2 以上のとき、並べて読む観点・書く節の数
LIMITS = (0, 10, 30, 60)    # 画面の選択肢（分。0 は上限なし）
MAX_LIMIT = 24 * 60         # 受け付ける上限（分）


def kind_of(task: str) -> str:
    """呼んだ記録の仕事（[TASK:...]）を種類に分ける。報告書の書き直し（research_rewrite）など調査の外の仕事は ''。"""
    task = str(task or "")
    if task.startswith("research_plan"):
        return "plan"
    if task.startswith("research_extract"):
        return "extract"
    if task in WRITE_TASKS:
        return "write"
    return ""


def clean_limit(value) -> float:
    """時間の上限（分）。0・空・読めない値は上限なし。テストのために小数も受け付ける。"""
    try:
        v = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    if v != v or v <= 0:          # NaN・0 以下
        return 0.0
    return round(min(MAX_LIMIT, v), 3)


def limit_label(minutes: float) -> str:
    m = float(minutes or 0)
    if m <= 0:
        return "なし"
    if m >= 60 and m % 60 == 0:
        return f"{int(m // 60)} 時間"
    if m < 1:
        return f"{round(m * 60)} 秒"
    return f"{m:g} 分"


def sec_label(s: float) -> str:
    s = float(s or 0)
    if s < 90:
        return f"{max(1, round(s))} 秒" if s > 0 else "0 秒"
    if s < 3600:
        return f"{round(s / 60)} 分"
    return f"{s / 3600:.1f} 時間"


def lanes(parallel: int, form: str = "overview") -> int:
    """並べて読む観点の数: 同時に送る数が 2 以上なら LANES（比較表の読みは 1 つずつ。執筆は並べる）。"""
    return LANES if int(parallel or 1) >= 2 else 1


def _samples(key: str) -> dict[str, list[float]]:
    by: dict[str, list[float]] = {k: [] for k in KINDS}
    rows = db.query("SELECT task, seconds FROM research_calls WHERE llm=? AND shape!='error' ORDER BY at DESC LIMIT ?",
                    (key, RECENT * 6))
    for row in rows:
        k = kind_of(row["task"])
        if k and len(by[k]) < RECENT:
            by[k].append(float(row["seconds"] or 0))
    return by


def per_call(key: str, fallback: float, parallel: int = 1) -> dict:
    """LLM 1 回の時間（仕事の種類ごと）。key は reuse.llm_key（プロファイル:モデル）、fallback は記録が少ないときの秒数。
    {llm, records, rough, kinds: {plan: {sec, n}, extract: …, write: …}, fallback, parallel}"""
    by = _samples(key)
    total = sum(len(v) for v in by.values())
    rough = total < MIN_RECORDS
    every = [s for v in by.values() for s in v]
    overall = statistics.median(every) if every and not rough else float(fallback)
    kinds = {}
    for k in KINDS:
        v = by[k]
        sec = statistics.median(v) if v and not rough else overall
        kinds[k] = {"sec": round(float(sec), 1), "n": len(v), "label": KINDS[k]}
    return {"llm": key, "records": total, "rough": rough, "kinds": kinds, "fallback": round(float(fallback), 1),
            "parallel": max(1, int(parallel or 1)), "min_records": MIN_RECORDS}


def breakdown(pc: dict, counts: dict, *, saved: int = 0, form: str = "overview", web_seconds: float = 0.0,
              aspects: int = 0) -> dict:
    """見込みの内訳。counts: {plan, extract, write, sections}（sections は執筆のうち並べて書ける節の数）。
    saved は読み済みで省ける抜き出しの回数。web_seconds は Web の検索とページの取得の分（LLM の外）。
    {seconds, minutes, rough, parts: [{kind, label, calls, each}], saved, lanes, text}"""
    ln = lanes(pc.get("parallel", 1), form)
    n_ext = max(0, int(counts.get("extract") or 0) - int(saved or 0))
    calls = {"plan": max(0, int(counts.get("plan") or 0)), "extract": n_ext, "write": max(0, int(counts.get("write") or 0))}
    sections = min(calls["write"], max(0, int(counts.get("sections") or 0)))
    parts, total = [], 0.0
    for k, label in KINDS.items():
        n = calls[k]
        each = float(pc["kinds"][k]["sec"])
        if not n:
            continue
        t = n * each
        if ln >= 2 and k == "extract" and form != "compare" and aspects >= 2:
            t /= ln
        if ln >= 2 and k == "write" and sections >= 2:
            t = (sections / ln + (n - sections)) * each
        total += t
        parts.append({"kind": k, "label": label, "calls": n, "each": round(each, 1)})
    total += float(web_seconds or 0) / (ln if ln >= 2 and form != "compare" and aspects >= 2 else 1)
    minutes = max(1, round(total / 60)) if total > 0 else 0
    inner = "・".join(f"{p['label']} {p['calls']} 回" + (f" {sec_label(p['each'])}" if p["calls"] == 1
                                                      else f" 各 {sec_label(p['each'])}") for p in parts)
    tail = []
    if saved:
        tail.append(f"読み済みで {int(saved)} 回分を省く")
    if ln >= 2 and (aspects >= 2 or sections >= 2):
        tail.append(f"{ln} つずつ並べて{'書く' if form == 'compare' else '読む'}")
    text = f"{'目安 ' if pc.get('rough') else ''}約 {minutes} 分" + (f"（{inner}{'。' + '・'.join(tail) if tail else ''}）"
                                                                 if inner else "")
    return {"seconds": round(total, 1), "minutes": minutes, "rough": bool(pc.get("rough")), "parts": parts,
            "saved": int(saved or 0), "lanes": ln, "text": text, "records": pc.get("records", 0)}


def writing_seconds(pc: dict, write: int, sections: int) -> float:
    """執筆に残す時間（時間の上限から引く分）: 節は並べて書けるなら縮め、要旨は 1 回分。"""
    each = float(pc["kinds"]["write"]["sec"])
    ln = lanes(pc.get("parallel", 1))
    sections = min(int(write), max(0, int(sections)))
    if ln >= 2 and sections >= 2:
        return (sections / ln + (int(write) - sections)) * each
    return int(write) * each


def clock(ts: float) -> str:
    return time.strftime("%H:%M", time.localtime(ts))

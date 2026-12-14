"""GraphRAG Zero の重みの効き目を、Doc Vault の段落で確かめる（学習はしない）。

RAG Orchestrator の GraphRAG-Zlearning で学習した重みは、RAG Orchestrator の段落の切り方で学んだもの。
Doc Vault の段落（見出しごと）でも効くかを、学習と同じ教師の採点の基準（zerocore.GRADE_PROMPT）で確かめる。

流れ（LLM を呼ぶのは 2・4 だけ）:
  1. 質問を集める: 相談の履歴の質問（任意）と、段落から LLM が作る質問（作った元の段落は「自動の正解」）
  2. 段落から質問を作る（1 問 1 回）
  3. 質問ごとに GraphRAG Zero の候補（24 段落）を出し、固定の重みと学習した重みのそれぞれの判定を記録する
  4. どちらかが残す段落・自動の正解の段落はすべて、残りはそのほかから 4 つを抽選して教師が 0〜3 点で採点する
     （抽選した段落は、選ばなかった段落の分まで数える）
  5. 教師の採点（2 点以上 = 役立つ）を正解に、それぞれの重みの判定の一致（F2・役立つ段落を外した割合）を比べる

LLM は相談と同じ決まりで選ぶ（社外秘の段落・社外秘に触れた相談の質問はローカル LLM だけ）。
結果は data/zero/eval.json（質問と段落の ID・採点。本文はこの PC の中だけ。外へは書き出さない）。
"""
from __future__ import annotations

import json
import random
import threading
import time
import traceback
from pathlib import Path

from . import config, db, zerocore, zeroindex
from .llm import LLMError

EVAL_VERSION = 1
QUESTIONS_DEFAULT = 20
QUESTIONS_MAX = 100
REST_PICK = 4                 # どちらも残さない段落から抽選して採点する数
SOURCE_MIN_CHARS = 80         # 質問を作る段落の最低の長さ
EXAMPLES = 8                  # 判定が分かれた例として画面に出す数
FAILURES_MAX = 5              # LLM の失敗が続いたら止める
CLEAR_DIFF = 0.02             # F2 の差がこれ以上なら「差がある」


def _file() -> Path:
    return db.DATA_DIR / "zero" / "eval.json"


def load_result() -> dict | None:
    try:
        data = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("version") == EVAL_VERSION else None


def _save(result: dict) -> None:
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def estimate_calls(questions: int) -> int:
    """LLM の呼び出し回数の見込み（質問を作る 1 回 + 採点 1 問あたり 2〜3 回）。"""
    return int(questions) * 4


# ---------------------------------------------------------------- 質問を集める

def history_questions(limit: int) -> list[dict]:
    """相談の履歴の質問（新しい順・同じ質問は 1 つ）。言い直しの依頼（「もっと短く」など）は除く。"""
    from .rag import _REWRITE_RE
    out, seen = [], set()
    for r in db.query("SELECT m.content, c.touched_internal FROM messages m JOIN chats c ON c.id=m.chat_id "
                      "WHERE m.role='user' ORDER BY m.created_at DESC"):
        text = " ".join(str(r["content"] or "").split())[:500]
        if len(text) < 6 or text in seen or _REWRITE_RE.match(text):
            continue
        seen.add(text)
        out.append({"text": text, "kind": "history", "source": "",
                    "sensitivity": "internal" if r["touched_internal"] else "public"})
        if len(out) >= limit:
            break
    return out


# ---------------------------------------------------------------- 実行

class EvalRun:
    """評価の実行（同時に 1 つだけ。バックグラウンドの thread）。"""

    def __init__(self):
        self.lock = threading.Lock()
        self._stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.state = self._idle()

    @staticmethod
    def _idle() -> dict:
        return {"running": False, "phase": "", "message": "", "done": 0, "total": 0, "calls": 0,
                "started": None, "error": "", "log": []}

    def _set(self, **kw) -> None:
        with self.lock:
            self.state.update(kw)

    def log(self, text: str) -> None:
        with self.lock:
            self.state["log"] = (self.state["log"] + [text])[-30:]

    def status(self) -> dict:
        with self.lock:
            st = dict(self.state, log=list(self.state["log"]))
        st["result"] = load_result()
        return st

    def start(self, questions: int = QUESTIONS_DEFAULT, *, history: bool = True, seed: int = 0) -> dict:
        n = max(2, min(QUESTIONS_MAX, int(questions or QUESTIONS_DEFAULT)))
        with self.lock:
            if self.state["running"]:
                return {"error": "評価はすでに実行中です"}
            self.state = dict(self._idle(), running=True, phase="準備", started=time.time(), total=n)
            self._stop.clear()

        def run():
            try:
                result = evaluate(self, n, history=history, seed=seed)
                if result:
                    _save(result)
                    self.log(result["verdict"]["text"])
            except Exception as e:  # noqa: BLE001  失敗は画面に出す
                self._set(error=f"{type(e).__name__}: {e}")
                self.log(traceback.format_exc(limit=3))
            finally:
                self._set(running=False, phase="終わり" if not self.state["error"] else "失敗")
                db.close()

        self.thread = threading.Thread(target=run, name="zero-eval", daemon=True)
        self.thread.start()
        return {"ok": True}

    def stop(self) -> None:
        self._stop.set()


RUN = EvalRun()


def _decide(scorer: dict, feats: dict) -> bool:
    """判定だけ（基準以上を残す）。RAG Orchestrator の学習時の評価と同じ数え方。"""
    return scorer["score"](feats) >= scorer["threshold"]


def evaluate(run: EvalRun, n: int, *, history: bool = True, seed: int = 0) -> dict | None:
    from .rag import Ctx
    rng = random.Random(seed or int(time.time()))
    cfg = config.load_config()
    ctx = Ctx({}, cfg)
    index, stale = zeroindex.ZERO.get()
    if index is None:
        raise RuntimeError(zeroindex.ZERO.error or "GraphRAG Zero の索引がありません（文書を取り込んでください）")
    chunks = index["chunks"]
    doc_sens = {d["id"]: d.get("sensitivity") or "internal" for d in db.list_docs()}
    weights = zeroindex.active_weights()
    scorers = {"fixed": zerocore.fixed_scorer()}
    if weights is not None:
        scorers["learned"] = zerocore.weights_scorer(weights)

    def sens_of(pos: int) -> str:
        return "public" if doc_sens.get(chunks[pos]["doc_id"]) == "public" else "internal"

    calls = [0]
    failures = [0]

    def ask_json(prompt: str, sensitivity: str, purpose: str):
        prof = ctx.profile("helper", sensitivity)
        if not prof:
            raise LLMError("使える LLM がありません（社外秘の段落はローカル LLM だけで採点します）", kind="config")
        data, info = ctx.llm.chat_json(prof, prompt, sensitivity=sensitivity, system=zerocore.GRADE_SYSTEM,
                                       max_tokens=1024, purpose=purpose)
        calls[0] += 1
        run._set(calls=calls[0])
        return data

    # 1. 履歴の質問（半分まで）と 2. 段落から作る質問
    questions = history_questions(n // 2) if history else []
    if questions:
        run.log(f"相談の履歴から質問を {len(questions)} 件使います")
    want = n - len(questions)
    by_pos = {c["id"]: i for i, c in enumerate(chunks)}
    pool = [i for i, c in enumerate(chunks) if len(c["text"]) >= SOURCE_MIN_CHARS]
    run._set(phase="質問を作る")
    made = 0
    for k, pos in enumerate(rng.sample(pool, min(len(pool), want * 2))):
        if made >= want or run._stop.is_set():
            break
        run._set(message=f"段落から質問を作る {made + 1}/{want}")
        try:
            data = ask_json(zerocore.question_prompt(chunks[pos]["text"]), sens_of(pos), "grade")
            failures[0] = 0
        except LLMError as e:
            failures[0] += 1
            run.log(f"質問を作れませんでした: {e}")
            if e.kind == "config" or failures[0] >= FAILURES_MAX:
                raise
            continue
        text = " ".join(str((data or {}).get("question", "")).split())[:500] if isinstance(data, dict) else ""
        if text and all(text != q["text"] for q in questions):
            questions.append({"text": text, "kind": "synthetic", "source": chunks[pos]["id"],
                              "sensitivity": sens_of(pos)})
            made += 1
    if len(questions) < 2:
        raise RuntimeError("質問を 2 つ以上集められませんでした")
    run.log(f"段落から質問を {made} 件作りました")

    # 3〜4. 候補・判定・採点
    run._set(phase="採点", total=len(questions), done=0)
    pairs: list[dict] = []
    per_q: list[dict] = []
    for qi, q in enumerate(questions):
        if run._stop.is_set():
            run.log("止めました（ここまでの採点で集計します）")
            break
        run._set(message=f"質問 {qi + 1}/{len(questions)} を採点", done=qi)
        plans = {k: zerocore.plan(index, q["text"], s) for k, s in scorers.items()}
        cands = plans["fixed"]["candidates"]
        if not cands:
            per_q.append({"q": qi, "skipped": "候補の段落がありません"})
            continue
        keep = {c["pos"]: {k: _decide(s, c["feats"]) for k, s in scorers.items()} for c in cands}
        src = by_pos.get(q["source"]) if q["source"] else None
        must = [c for c in cands if any(keep[c["pos"]].values()) or c["pos"] == src]
        rest = [c for c in cands if c not in must]
        picked = rng.sample(rest, min(REST_PICK, len(rest)))
        rest_w = len(rest) / len(picked) if picked else 0.0
        graded = must + picked
        order = list(graded)
        rng.shuffle(order)
        grades: dict[int, int] = {}
        for s in range(0, len(order), zerocore.GRADE_BATCH):
            batch = order[s:s + zerocore.GRADE_BATCH]
            sens = "internal" if q["sensitivity"] != "public" or any(sens_of(c["pos"]) != "public" for c in batch) \
                else "public"
            try:
                data = ask_json(zerocore.grade_prompt(q["text"], [chunks[c["pos"]]["text"] for c in batch]),
                                sens, "grade")
                failures[0] = 0
            except LLMError as e:
                failures[0] += 1
                run.log(f"採点できませんでした（質問 {qi + 1}）: {e}")
                if e.kind == "config" or failures[0] >= FAILURES_MAX:
                    raise
                continue
            got = zerocore.grade_rows(data, len(batch))
            grades.update({batch[i]["pos"]: g for i, g in got.items()})
        rows = []
        for c in graded:
            if c["pos"] not in grades:
                continue
            rows.append({"q": qi, "chunk": chunks[c["pos"]]["id"], "feats": c["feats"],
                         "grade": grades[c["pos"]], "weight": 1.0 if c in must else round(rest_w, 3),
                         "keep": keep[c["pos"]], "source": c["pos"] == src})
        pairs.extend(rows)
        per_q.append({"q": qi, "candidates": len(cands), "graded": len(rows),
                      "source_in_candidates": None if src is None else any(c["pos"] == src for c in cands),
                      "kept": {k: len(p["kept"]) for k, p in plans.items()}})
    run._set(done=len(per_q), phase="集計", message="")
    if not pairs:
        raise RuntimeError("採点できた段落がありません")
    return summarize(questions, pairs, per_q, scorers, weights, index, stale, calls[0])


# ---------------------------------------------------------------- 集計

def _source_kept(questions, pairs, per_q, key: str) -> dict | None:
    """作った質問の元の段落を残せた割合（候補に入らなかったものは残せなかったと数える）。"""
    syn = [p for p in per_q if p.get("source_in_candidates") is not None]
    if not syn:
        return None
    kept = sum(1 for r in pairs if r["source"] and r["keep"].get(key))
    return {"questions": len(syn), "kept": round(kept / len(syn), 3),
            "in_candidates": round(sum(1 for p in syn if p["source_in_candidates"]) / len(syn), 3)}


def _question_f2(pairs, key: str) -> dict[int, float]:
    out: dict[int, list] = {}
    for r in pairs:
        out.setdefault(r["q"], []).append((r["keep"][key], r["grade"] >= zerocore.RELEVANT, r["weight"]))
    return {q: zerocore.decision_metrics(rows)["f2"] for q, rows in out.items()
            if any(rel for _, rel, _ in rows)}


def summarize(questions, pairs, per_q, scorers, weights, index, stale, calls) -> dict:
    metrics = {}
    for key in scorers:
        m = zerocore.decision_metrics([(r["keep"][key], r["grade"] >= zerocore.RELEVANT, r["weight"])
                                       for r in pairs])
        done = [p for p in per_q if "kept" in p]
        m["kept_per_question"] = round(sum(p["kept"][key] for p in done) / len(done), 1) if done else None
        m["source"] = _source_kept(questions, pairs, per_q, key)
        metrics[key] = m

    compare = None
    if "learned" in scorers:
        a, b = _question_f2(pairs, "fixed"), _question_f2(pairs, "learned")
        common = [q for q in a if q in b]
        compare = {"questions": len(common),
                   "better": sum(1 for q in common if b[q] > a[q] + 1e-9),
                   "worse": sum(1 for q in common if b[q] + 1e-9 < a[q]),
                   "same": sum(1 for q in common if abs(b[q] - a[q]) <= 1e-9)}

    graded_q = len({r["q"] for r in pairs})
    examples = []
    if "learned" in scorers:
        diff = [r for r in pairs if r["keep"]["fixed"] != r["keep"]["learned"]]
        # 学習した重みが役立つ段落を外した例を先に
        diff.sort(key=lambda r: (not (r["grade"] >= zerocore.RELEVANT and not r["keep"]["learned"]), -r["grade"]))
        by_id = {c["id"]: c for c in index["chunks"]}
        for r in diff[:EXAMPLES]:
            c = by_id.get(r["chunk"]) or {}
            examples.append({"question": questions[r["q"]]["text"], "doc_title": c.get("doc_title", ""),
                             "text": " ".join((c.get("text") or "").split())[:160], "grade": r["grade"],
                             "fixed": r["keep"]["fixed"], "learned": r["keep"]["learned"]})

    return {"version": EVAL_VERSION, "evaluated_at": time.time(), "prompt": zerocore.PROMPT_VERSION,
            "questions": {"total": len(questions), "graded": graded_q,
                          "history": sum(1 for q in questions if q["kind"] == "history"),
                          "synthetic": sum(1 for q in questions if q["kind"] == "synthetic")},
            "pairs": len(pairs), "calls": calls, "stale_index": stale,
            "index": {"chunks": len(index["chunks"]), "documents": index["stats"].get("documents")},
            "weights": None if weights is None else {
                "label": scorers["learned"]["label"], "threshold": weights["threshold"],
                "teacher": (weights.get("teacher") or {}).get("model", ""),
                "orchestrator": ((weights.get("metrics") or {}).get("learned") or {}).get("f2"),
                "orchestrator_baseline": ((weights.get("metrics") or {}).get("baseline") or {}).get("f2")},
            "metrics": metrics, "compare": compare, "examples": examples,
            "verdict": verdict(metrics, compare, graded_q, weights)}


def _pct(v) -> str:
    return "—" if v is None else f"{round(v * 100, 1):g}%"


def verdict(metrics: dict, compare: dict | None, graded_q: int, weights: dict | None) -> dict:
    """結果の読み方（1〜2 文）。level: good / bad / even / info。"""
    few = graded_q < 10
    tail = f"（採点できた質問が {graded_q} 問と少ないので参考程度です。20 問以上を勧めます）" if few else ""
    f = metrics["fixed"]
    if "learned" not in metrics:
        return {"level": "info",
                "text": f"固定の重みだけを評価しました（F2 {f['f2']}・役立つ段落を外した割合 {_pct(f['wrongly_removed'])}）。"
                        f"学習した重みを読み込むと、同じ段落で比べられます。{tail}"}
    lm = metrics["learned"]
    d = lm["f2"] - f["f2"]
    wr_f, wr_l = f["wrongly_removed"] or 0.0, lm["wrongly_removed"] or 0.0
    base = (f"教師の採点との一致（F2）: 固定の重み {f['f2']} → 学習した重み {lm['f2']}、"
            f"役立つ段落を外した割合: {_pct(f['wrongly_removed'])} → {_pct(lm['wrongly_removed'])}。")
    orch = ((weights or {}).get("metrics") or {}).get("learned") or {}
    if orch.get("f2") is not None and lm["f2"] + 0.10 < orch["f2"]:
        base += (f"RAG Orchestrator での評価（F2 {orch['f2']}）より低く、段落の切り方の違いが効いている"
                 "かもしれません。")
    c = compare or {}
    better, worse = c.get("better", 0), c.get("worse", 0)
    # 全体の差に加えて、質問ごとでも同じ向きが多いときだけ「良い / 悪い」と言う（数問の偶然で決めない）
    if d >= CLEAR_DIFF and wr_l <= wr_f + 0.02 and better > worse:
        return {"level": "good", "text": base + f"質問ごとでも良くなった {better} 問・悪くなった {worse} 問で、"
                "学習した重みのほうが Doc Vault の段落でも良い判定です。" + tail}
    if (d <= -CLEAR_DIFF and worse > better) or wr_l >= wr_f + 0.05:
        return {"level": "bad", "text": base + f"質問ごとでも悪くなった {worse} 問・良くなった {better} 問で、"
                "学習した重みのほうが悪いので、固定の重みに戻すことを考えてください。" + tail}
    return {"level": "even", "text": base + "差は小さく、どちらを使ってもほぼ同じです。" + tail}


"""GraphRAG-Zlearning の学習: 強い LLM の採点から、段落の関連の重みを学ぶ（標準ライブラリのみ）。

GraphRAG Zero は段落の関連を「質問の語の含有率・グラフで広げた語の重み・字句の近さ」の固定の重みで
確かめる。GraphRAG-Zlearning は同じ手がかりで、重みとしきい値を強い LLM（教師）の 0〜3 点の採点から学ぶ。
検索のときは LLM を呼ばない（学んだ重みの JSON を読むだけ）。

学習の流れ（LLM を呼ぶのは 2・4・5 だけ）:
  1. 質問を集める（利用者が入れた実際の質問 + 段落から教師が作る質問）
  2. 段落から質問を作る。作った元の段落は「自動の正解」になる（拾えたかで取りこぼしを測る）
  3. 質問ごとに検索して候補の段落と手がかりを記録し、教師に回す段落を選ぶ
     （上位・判定の境目付近・下位からの抽選。全部は聞かない）
  4. 教師が採点する。並び順と組み合わせを変えて 2 回、2 点以上割れた組だけ 3 回目。平均を正解にする
  5. 別の LLM（任意）にも同じ組を採点させ、教師と 2 点以上割れた組を「人が確認する組」にする
  6. ロジスティック回帰で重みを学ぶ（今の重みに引き寄せる正則化つき）。質問単位の交差検証で
     しきい値を決め、今の重みと比べて「採用してよいか」を判定する
採点は保存して使い回す（学び直しは数秒。LLM を呼び直さない）。保存先は data/zlearn/（文書の本文は保存しない）。
"""
from __future__ import annotations

import json
import math
import random
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import store
from .llm import LLMError
from .textutil import extract_json

FORMAT = "graphrag-zlearning-weights"
FORMAT_VERSION = 1
FEATURES = ("coverage", "graph", "lexical")
FEATURE_VERSION = "zero-v1"          # 手がかりの作り方の版（変えたら古い重みは読み込まない）
PROMPT_VERSION = "zlearn-grade-v1"   # 採点の指示文の版（変えたら採点し直す）

BATCH = 6                 # 1 回の採点で見せる段落の数（LazyGraphRAG と同じ）
PER_QUESTION = 12         # 1 問あたり教師に回す段落の上限
TOP_PICK = 3              # 今の点数の上位から必ず入れる数
LOW_PICK = 2              # 下位から抽選する数（判定していない段落を「無関係」とみなさないため）
BAND = (0.15, 0.60)       # 今の点数がこの範囲なら「判定の境目付近」（Zero の基準は 0.30）
RELEVANT = 2.0            # 平均点がこれ以上なら「役立つ」
SPLIT = 2                 # 採点がこれ以上違えば「割れた」
PASSAGE_CHARS = 700       # 採点で見せる段落の長さ

# 今の判定（Zero の固定の重み: 0.45・0.35・0.20 の和が 0.30 以上）と同じになるロジスティックの重み。
# σ(10 × (点数 − 0.30)) ≥ 0.5 ⇔ 点数 ≥ 0.30。学習の出発点で、正則化はここへ引き寄せる
PRIOR = {"weights": {"coverage": 4.5, "graph": 3.5, "lexical": 2.0}, "bias": -3.0, "threshold": 0.5}
L2 = 0.05
EPOCHS = 400
LEARNING_RATE = 1.0

GRADE_SYSTEM = "指示された JSON だけを出力してください。"
GRADE_PROMPT = """[TASK:zlearn_grade]
次の質問に答えるのに、各段落が役立つかを 0〜3 点で採点してください。
質問の語が出てくるだけで答えが書かれていない段落は 1 点以下にしてください。

# 質問
{question}

# 段落
{passages}

# 出力
次の JSON だけを出力してください。段落ごとに 1 件、番号の順に。
{{"results": [{{"i": 1, "score": 0}}]}}
score: 3 = 質問に直接答えている / 2 = 答えの一部が書いてある / 1 = 話題は同じだが答えは書いていない / 0 = 関係しない"""

QUESTION_PROMPT = """[TASK:zlearn_question]
次の段落を読んで、この段落に答えが書かれている質問を 1 つ作ってください。
社内の人が実際に尋ねそうな言い方にし、段落の文をそのまま写さないでください。

# 段落
{text}

# 出力
次の JSON だけを出力してください。
{{"question": "質問"}}"""

_lock = threading.RLock()


# ---------------------------------------------------------------- 保存先

def _dir() -> Path:
    return store.DATA_DIR / "zlearn"


def _labels_file() -> Path:
    return _dir() / "labels.json"


def _weights_file() -> Path:
    return _dir() / "weights.json"


def _read(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def empty_labels() -> dict:
    return {"questions": [], "pairs": {}, "reviews": {}, "last_train": None}


def load_labels() -> dict:
    with _lock:
        data = _read(_labels_file(), None)
        if not isinstance(data, dict):
            return empty_labels()
        out = empty_labels()
        for key in ("questions", "pairs", "reviews"):
            if isinstance(data.get(key), type(out[key])):
                out[key] = data[key]
        if isinstance(data.get("last_train"), dict):
            out["last_train"] = data["last_train"]
        return out


def save_labels(labels: dict) -> None:
    with _lock:
        _write(_labels_file(), labels)


def clear_labels() -> None:
    with _lock:
        _write(_labels_file(), empty_labels())


# ---------------------------------------------------------------- モデル（ロジスティック回帰）

def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def predict(model: dict, feats: dict) -> float:
    """手がかり → 役立つ確率（0〜1）。"""
    w = model["weights"]
    return sigmoid(model["bias"] + sum(w[f] * float(feats.get(f, 0.0)) for f in FEATURES))


def fit(X: list[list[float]], y: list[float], sw: list[float], *, prior: dict = PRIOR,
        l2: float = L2, epochs: int = EPOCHS, lr: float = LEARNING_RATE) -> dict:
    """ソフトラベル（0〜1）と重み付きのロジスティック回帰。正則化は prior の重みへ引き寄せる。

    データが少ないうちは今の判定から大きく外れず、データが増えるほど採点に合わせて動く。
    """
    w0 = [float(prior["weights"][f]) for f in FEATURES]
    b0 = float(prior["bias"])
    w, b = list(w0), b0
    total = sum(sw) or 1.0
    d = len(FEATURES)
    for _ in range(epochs):
        gw = [0.0] * d
        gb = 0.0
        for xi, yi, si in zip(X, y, sw):
            z = b + sum(wj * xj for wj, xj in zip(w, xi))
            g = (sigmoid(z) - yi) * si
            for j in range(d):
                gw[j] += g * xi[j]
            gb += g
        for j in range(d):
            w[j] -= lr * (gw[j] / total + l2 * (w[j] - w0[j]))
        b -= lr * (gb / total + l2 * (b - b0))
    return {"weights": {f: round(w[j], 4) for j, f in enumerate(FEATURES)}, "bias": round(b, 4),
            "threshold": prior.get("threshold", 0.5)}


# ---------------------------------------------------------------- 採点のまとめ

def mean_grade(pair: dict) -> float | None:
    g = pair.get("teacher") or []
    return sum(g) / len(g) if g else None


def is_split(grades: list[int]) -> bool:
    return len(grades) >= 2 and max(grades) - min(grades) >= SPLIT


def pair_weight(pair: dict) -> float:
    """学習での重み: 教師の採点が割れた組は半分（捨てると境目の判断が学べないので残す）。"""
    g = pair.get("teacher") or []
    return 0.5 if is_split(g) else 1.0


def disputed(pair: dict) -> bool:
    """人が確認する組: 別の LLM と教師の平均が 2 点以上割れた。"""
    m = mean_grade(pair)
    c = pair.get("checker")
    return m is not None and c is not None and abs(m - c) >= SPLIT


def parse_grades(text, n: int) -> dict[int, int]:
    """採点の応答 → {段落番号(0 始まり): 点}。"""
    data = extract_json(text) if isinstance(text, str) else text
    rows = data.get("results") if isinstance(data, dict) else data
    out: dict[int, int] = {}
    if not isinstance(rows, list):
        return out
    for k, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("i", k)) - 1
            score = max(0, min(3, int(round(float(row.get("score", 0))))))
        except (TypeError, ValueError):
            continue
        if 0 <= i < n and i not in out:
            out[i] = score
    return out


def grade_batch(llm, question: str, texts: list[str]) -> dict[int, int]:
    passages = "\n\n".join(f"[{i + 1}] {t[:PASSAGE_CHARS]}" for i, t in enumerate(texts))
    text = llm.chat(GRADE_PROMPT.format(question=question, passages=passages),
                    system=GRADE_SYSTEM, temperature=0.0, max_tokens=1024)
    return parse_grades(text, len(texts))


def grade_round(llm, question: str, keys: list[str], text_of: dict[str, str], rng: random.Random) -> dict[str, int]:
    """1 回分の採点: 並び順をシャッフルして BATCH ずつ見せる。"""
    order = list(keys)
    rng.shuffle(order)
    out: dict[str, int] = {}
    for s in range(0, len(order), BATCH):
        chunk = order[s:s + BATCH]
        got = grade_batch(llm, question, [text_of[k] for k in chunk])
        out.update({chunk[i]: g for i, g in got.items()})
    return out


# ---------------------------------------------------------------- 教師に回す段落を選ぶ

def select_candidates(candidates: list[dict], *, source: str | None, chunk_id_of, rng: random.Random,
                      limit: int = PER_QUESTION) -> list[dict]:
    """上位・判定の境目付近・下位からの抽選で、教師に回す段落を選ぶ（作った元の段落は必ず入れる）。"""
    ranked = sorted(candidates, key=lambda c: -c["base"])
    picked: list[dict] = []

    def add(c):
        if c not in picked and len(picked) < limit:
            picked.append(c)

    if source:
        for c in ranked:
            if chunk_id_of(c) == source:
                add(c)
    for c in ranked[:TOP_PICK]:
        add(c)
    band = [c for c in ranked if BAND[0] <= c["base"] <= BAND[1]]
    for c in band[:max(0, limit - LOW_PICK - len(picked))]:
        add(c)
    rest = [c for c in ranked if c not in picked]
    low = rest[len(rest) // 2:] or rest
    for c in rng.sample(low, min(LOW_PICK, len(low))):
        add(c)
    for c in rest:
        if len(picked) >= limit:
            break
        add(c)
    return picked


# ---------------------------------------------------------------- 学習と評価

def _f_beta(tp: int, fp: int, fn: int, beta: float = 2.0) -> float:
    if tp == 0:
        return 0.0
    p = tp / (tp + fp)
    r = tp / (tp + fn)
    b2 = beta * beta
    return (1 + b2) * p * r / (b2 * p + r)


def decision_metrics(rows: list[tuple[bool, bool]]) -> dict:
    """(残したか, 役立つか) の組 → 指標。誤除去率 = 役立つ段落のうち外した割合。"""
    tp = sum(1 for k, r in rows if k and r)
    fp = sum(1 for k, r in rows if k and not r)
    fn = sum(1 for k, r in rows if not k and r)
    tn = sum(1 for k, r in rows if not k and not r)
    rel = tp + fn
    return {"pairs": len(rows), "relevant": rel, "kept": tp + fp,
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / rel, 3) if rel else None,
            "f2": round(_f_beta(tp, fp, fn), 3),
            "wrongly_removed": round(fn / rel, 3) if rel else None,
            "accuracy": round((tp + tn) / len(rows), 3) if rows else None}


def best_threshold(scored: list[tuple[float, bool, float]]) -> float:
    """(確率, 役立つか, 重み) から、F2（取りこぼしを重く見る）が最大になるしきい値。"""
    best_t, best_f = 0.5, -1.0
    for step in range(5, 96):
        t = step / 100
        tp = sum(w for p, r, w in scored if p >= t and r)
        fp = sum(w for p, r, w in scored if p >= t and not r)
        fn = sum(w for p, r, w in scored if p < t and r)
        f = _f_beta(tp, fp, fn) if tp else 0.0
        if f > best_f + 1e-9 or (abs(f - best_f) <= 1e-9 and abs(t - 0.5) < abs(best_t - 0.5)):
            best_t, best_f = t, f
    return best_t


def _rows(labels: dict) -> list[dict]:
    """学習に使える組（教師の採点があるもの）。"""
    qkind = {q["id"]: q for q in labels["questions"]}
    rows = []
    for key, p in sorted(labels["pairs"].items()):
        m = mean_grade(p)
        if m is None or p.get("q") not in qkind:
            continue
        rows.append({"key": key, "q": p["q"], "x": [float(p["feats"].get(f, 0.0)) for f in FEATURES],
                     "y": m / 3.0, "relevant": m >= RELEVANT, "w": pair_weight(p), "pair": p})
    return rows


def train(labels: dict) -> dict:
    """保存した採点から重みを学び、今の重みと比べる（LLM は呼ばない。数秒）。"""
    started = time.time()
    rows = _rows(labels)
    qids = sorted({r["q"] for r in rows})
    result = {"trained_at": time.time(), "questions": len(qids), "pairs": len(rows), "model": None,
              "cv": None, "baseline": None, "learned": None, "source": None, "checker": None,
              "human": None, "passed": False, "reasons": []}
    if len(rows) < 8 or len(qids) < 2:
        result["reasons"].append("採点した組が少なすぎます（2 問・8 組以上が必要です）")
        return result

    # 質問単位の交差検証（同じ質問の段落が学習と評価に分かれないようにする）
    folds = min(5, len(qids))
    fold_of = {q: i % folds for i, q in enumerate(qids)}
    oof: dict[str, float] = {}
    fold_thresholds = []
    for k in range(folds):
        tr = [r for r in rows if fold_of[r["q"]] != k]
        te = [r for r in rows if fold_of[r["q"]] == k]
        if not tr or not te:
            continue
        m = fit([r["x"] for r in tr], [r["y"] for r in tr], [r["w"] for r in tr])
        # しきい値は学習側の当てはまりで決める（評価側を見ない）
        m["threshold"] = best_threshold([(predict(m, dict(zip(FEATURES, r["x"]))), r["relevant"], r["w"])
                                         for r in tr])
        fold_thresholds.append(m["threshold"])
        for r in te:
            oof[r["key"]] = (predict(m, dict(zip(FEATURES, r["x"]))), m["threshold"])

    model = fit([r["x"] for r in rows], [r["y"] for r in rows], [r["w"] for r in rows])
    model["threshold"] = round(best_threshold([(predict(model, dict(zip(FEATURES, r["x"]))), r["relevant"], r["w"])
                                               for r in rows]), 2)

    def base_keep(r):
        return predict(PRIOR, dict(zip(FEATURES, r["x"]))) >= PRIOR["threshold"]

    def learned_keep(r):
        p, t = oof.get(r["key"], (None, None))
        return p is not None and p >= t

    evald = [r for r in rows if r["key"] in oof]
    result["cv"] = {"folds": folds, "evaluated": len(evald),
                    "thresholds": [round(t, 2) for t in fold_thresholds]}
    result["baseline"] = decision_metrics([(base_keep(r), r["relevant"]) for r in evald])
    result["learned"] = decision_metrics([(learned_keep(r), r["relevant"]) for r in evald])

    # 自動の正解: 合成した質問の元の段落を残せたか
    src_of = {q["id"]: q.get("source") for q in labels["questions"] if q.get("kind") == "synthetic"}
    src_rows = [r for r in evald if src_of.get(r["q"]) and r["pair"].get("chunk") == src_of[r["q"]]]
    if src_rows:
        result["source"] = {"questions": len(src_rows),
                            "baseline_kept": round(sum(base_keep(r) for r in src_rows) / len(src_rows), 3),
                            "learned_kept": round(sum(learned_keep(r) for r in src_rows) / len(src_rows), 3)}

    # 別の LLM との突き合わせ
    checked = [r for r in rows if r["pair"].get("checker") is not None]
    if checked:
        agree = sum(1 for r in checked if not disputed(r["pair"]))
        same = sum(1 for r in checked if (r["pair"]["checker"] >= RELEVANT) == r["relevant"])
        result["checker"] = {"pairs": len(checked), "within_1": round(agree / len(checked), 3),
                             "same_decision": round(same / len(checked), 3),
                             "disputed": len(checked) - agree,
                             "reviewed": sum(1 for r in checked if r["key"] in labels["reviews"])}

    # 人の確認（割れた組だけ）: 人の判定を正解として、教師・今の重み・学習した重みを比べる
    reviewed = [r for r in rows if isinstance(labels["reviews"].get(r["key"]), int)]
    if reviewed:
        human = {r["key"]: labels["reviews"][r["key"]] >= RELEVANT for r in reviewed}
        result["human"] = {
            "pairs": len(reviewed),
            "teacher_agree": round(sum(r["relevant"] == human[r["key"]] for r in reviewed) / len(reviewed), 3),
            "checker_agree": round(sum((r["pair"].get("checker", -9) >= RELEVANT) == human[r["key"]]
                                       for r in reviewed) / len(reviewed), 3),
            "baseline_agree": round(sum(base_keep(r) == human[r["key"]] for r in reviewed) / len(reviewed), 3),
            "learned_agree": round(sum(learned_keep(r) == human[r["key"]] for r in reviewed
                                       if r["key"] in oof) / max(1, sum(r["key"] in oof for r in reviewed)), 3)}

    # 採用の判定
    reasons = []
    passed = True
    if len(qids) < 4:
        passed = False
        reasons.append(f"質問が {len(qids)} 問しかなく、比べる材料が足りません（4 問以上で判定します）")
    b, l = result["baseline"], result["learned"]
    if l["f2"] + 1e-9 < b["f2"]:
        passed = False
        reasons.append(f"教師の採点との一致（F2）が今の重みより下がりました（{b['f2']} → {l['f2']}）")
    else:
        reasons.append(f"教師の採点との一致（F2）: {b['f2']} → {l['f2']}")
    if b["wrongly_removed"] is not None and l["wrongly_removed"] is not None:
        reasons.append(f"役立つ段落を外した割合: {b['wrongly_removed']} → {l['wrongly_removed']}")
    src = result["source"]
    if src:
        if src["learned_kept"] + 0.05 < src["baseline_kept"]:
            passed = False
            reasons.append(f"作った質問の元の段落を残せた割合が下がりました（{src['baseline_kept']} → {src['learned_kept']}）")
        else:
            reasons.append(f"作った質問の元の段落を残せた割合: {src['baseline_kept']} → {src['learned_kept']}")
    hum = result["human"]
    if hum and hum["pairs"] >= 5 and hum["teacher_agree"] < 0.6:
        passed = False
        reasons.append(f"人の確認と教師の判定の一致が低いです（{hum['teacher_agree']}）。教師か指示文を見直してください")
    result.update(model=model, passed=passed, reasons=reasons, seconds=round(time.time() - started, 2))
    return result


# ---------------------------------------------------------------- 重みの JSON（PC 間で持ち運ぶ）

def weights_document(model: dict, result: dict | None, teacher: dict | None) -> dict:
    """書き出す JSON（文書の本文・質問は入れない）。"""
    res = result or {}
    return {"format": FORMAT, "version": FORMAT_VERSION, "feature_version": FEATURE_VERSION,
            "features": list(FEATURES), "weights": dict(model["weights"]), "bias": model["bias"],
            "threshold": model["threshold"],
            "teacher": {"model": (teacher or {}).get("model", ""), "prompt": PROMPT_VERSION},
            "trained": {"date": time.strftime("%Y-%m-%d %H:%M", time.localtime(res.get("trained_at") or time.time())),
                        "questions": res.get("questions", 0), "pairs": res.get("pairs", 0)},
            "metrics": {k: res.get(k) for k in ("baseline", "learned", "source", "checker", "human")}}


def validate_weights(doc) -> dict:
    """読み込んだ JSON を確かめて、正規化した形で返す。おかしければ ValueError（理由は日本語）。"""
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("GraphRAG-Zlearning の重みファイルではありません")
    if doc.get("version") != FORMAT_VERSION:
        raise ValueError(f"重みファイルの版（{doc.get('version')}）に対応していません")
    if doc.get("feature_version") != FEATURE_VERSION:
        raise ValueError(f"手がかりの版が違います（ファイル: {doc.get('feature_version')} / このアプリ: {FEATURE_VERSION}）")
    w = doc.get("weights")
    if not isinstance(w, dict) or set(w) != set(FEATURES):
        raise ValueError(f"重みの項目が違います（必要: {', '.join(FEATURES)}）")
    try:
        weights = {f: float(w[f]) for f in FEATURES}
        bias = float(doc.get("bias"))
        threshold = float(doc.get("threshold"))
    except (TypeError, ValueError) as e:
        raise ValueError("重み・bias・threshold は数値で書いてください") from e
    if not all(math.isfinite(v) and abs(v) <= 100 for v in [*weights.values(), bias]):
        raise ValueError("重みの値が大きすぎます（±100 以内）")
    if not 0.0 < threshold < 1.0:
        raise ValueError("threshold は 0 と 1 の間で書いてください")
    out = dict(doc)
    out.update(weights=weights, bias=bias, threshold=threshold)
    return out


_active_cache: dict = {"mtime": None, "path": None, "doc": None}


def active_weights() -> dict | None:
    """適用中の重み（data/zlearn/weights.json）。無ければ None（Zero と同じ判定で動く）。"""
    path = _weights_file()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _lock:
        if _active_cache["path"] == str(path) and _active_cache["mtime"] == mtime:
            return _active_cache["doc"]
        try:
            doc = validate_weights(_read(path, None))
        except ValueError:
            doc = None
        _active_cache.update(path=str(path), mtime=mtime, doc=doc)
        return doc


def set_active(doc: dict) -> dict:
    doc = validate_weights(doc)
    with _lock:
        _write(_weights_file(), doc)
    return doc


def reset_active() -> None:
    with _lock:
        try:
            _weights_file().unlink()
        except OSError:
            pass


# ---------------------------------------------------------------- 学習の実行（バックグラウンド）

def _qid(n: int) -> str:
    return f"Q{n}"


class LearnRun:
    """1 回の学習の実行。画面はこれの状態を読む。同時に 1 つだけ。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {"status": "idle", "phase": "", "progress": 0.0, "message": "", "logs": [],
                      "started_at": None, "finished_at": None, "error": "",
                      "calls": {"teacher": 0, "checker": 0}, "result": None}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def snapshot(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state, ensure_ascii=False))

    @property
    def running(self) -> bool:
        return self.state["status"] == "running"

    def _set(self, **kw) -> None:
        with self.lock:
            self.state.update(kw)

    def log(self, msg: str) -> None:
        with self.lock:
            self.state["logs"] = (self.state["logs"] + [time.strftime("%H:%M:%S ") + msg])[-60:]

    def stop(self) -> None:
        self._stop.set()

    def start(self, **kw) -> None:
        if self.running:
            raise RuntimeError("学習を実行中です")
        self._stop.clear()
        with self.lock:
            self.state = {"status": "running", "phase": "準備", "progress": 0.0, "message": "", "logs": [],
                          "started_at": time.time(), "finished_at": None, "error": "",
                          "calls": {"teacher": 0, "checker": 0}, "result": None}
        self._thread = threading.Thread(target=self._run, kwargs=kw, daemon=True)
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def _run(self, **kw) -> None:
        try:
            result = run_learning(self, **kw)
            self._set(status="stopped" if self._stop.is_set() else "done", progress=1.0,
                      phase="完了", result=result, finished_at=time.time())
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            self._set(status="error", error=f"{type(e).__name__}: {e}", finished_at=time.time())


def run_learning(run: LearnRun, *, engine, index: dict, ctx, teacher, checker=None,
                 questions: list[str] | None = None, synthetic: int = 0, parallel: int = 2,
                 teacher_model: str = "", checker_model: str = "", seed: int = 0) -> dict:
    """学習の本体。teacher / checker は chat() を持つ LLM クライアント（checker は省略可）。"""
    rng = random.Random(seed or int(time.time()))
    chunks = index["chunks"]
    by_id = {c["id"]: c for c in chunks}
    labels = load_labels()
    known = {q["text"] for q in labels["questions"]}
    next_n = len(labels["questions"]) + 1

    def calls(kind: str) -> None:
        with run.lock:
            run.state["calls"][kind] += 1

    # 1. 実際の質問
    new_qs = []
    for text in questions or []:
        text = " ".join(str(text).split())[:500]
        if text and text not in known:
            new_qs.append({"id": _qid(next_n), "text": text, "kind": "real", "source": ""})
            known.add(text)
            next_n += 1

    # 2. 段落から質問を作る（作った元の段落が自動の正解）
    if synthetic > 0:
        run._set(phase="質問を作る", progress=0.02)
        used = {q.get("source") for q in labels["questions"]}
        pool = [c for c in chunks if c["id"] not in used and len(c["text"]) >= 80]
        dup = 0
        for i, c in enumerate(rng.sample(pool, min(synthetic, len(pool)))):
            if run._stop.is_set():
                break
            run._set(message=f"質問を作成 {i + 1}/{min(synthetic, len(pool))}")
            try:
                data = extract_json(teacher.chat(QUESTION_PROMPT.format(text=c["text"][:1200]),
                                                 system=GRADE_SYSTEM, temperature=0.7, max_tokens=512))
                calls("teacher")
            except LLMError as e:
                run.log(f"質問を作れませんでした（{c['id']}）: {e}")
                continue
            text = " ".join(str((data or {}).get("question", "")).split())[:500] if isinstance(data, dict) else ""
            if text in known:
                dup += 1
            elif text:
                new_qs.append({"id": _qid(next_n), "text": text, "kind": "synthetic", "source": c["id"]})
                known.add(text)
                next_n += 1
        run.log(f"段落から質問を {sum(q['kind'] == 'synthetic' for q in new_qs)} 件作りました"
                + (f"（すでにある質問と同じ {dup} 件は除きました）" if dup else ""))
    with _lock:
        labels["questions"].extend(new_qs)
        save_labels(labels)

    # 3〜5. 採点していない質問ごとに: 候補 → 選ぶ → 教師 2〜3 回 → 別の LLM
    graded_q = {p["q"] for p in labels["pairs"].values()
                if p.get("teacher_model") == teacher_model and p.get("prompt") == PROMPT_VERSION}
    todo = [q for q in labels["questions"] if q["id"] not in graded_q]
    run.log(f"採点する質問: {len(todo)} 問（採点済み {len(graded_q)} 問は飛ばします）")
    done = [0]

    def one(q: dict) -> None:
        if run._stop.is_set():
            return
        plan = engine._plan(index, q["text"], ctx, scorer=engine.base_scorer())
        cands = [dict(c, base=c["score"]) for c in plan["candidates"]]
        qrng = random.Random(f"{seed}-{q['id']}")
        picked = select_candidates(cands, source=q.get("source") or None,
                                   chunk_id_of=lambda c: chunks[c["pos"]]["id"], rng=qrng)
        keys = [chunks[c["pos"]]["id"] for c in picked]
        text_of = {k: by_id[k]["text"] for k in keys}
        feats = {chunks[c["pos"]]["id"]: (c["feats"], c["base"], c["rank"]) for c in picked}
        grades: dict[str, list[int]] = {k: [] for k in keys}
        try:
            for _round in range(2):
                for k, g in grade_round(teacher, q["text"], keys, text_of, qrng).items():
                    grades[k].append(g)
                for _ in range((len(keys) + BATCH - 1) // BATCH):
                    calls("teacher")
            again = [k for k in keys if is_split(grades[k]) or len(grades[k]) < 2]
            if again:
                for k, g in grade_round(teacher, q["text"], again, text_of, qrng).items():
                    grades[k].append(g)
                for _ in range((len(again) + BATCH - 1) // BATCH):
                    calls("teacher")
            checks: dict[str, int] = {}
            if checker is not None:
                checks = grade_round(checker, q["text"], keys, text_of, qrng)
                for _ in range((len(keys) + BATCH - 1) // BATCH):
                    calls("checker")
        except LLMError as e:
            run.log(f"{q['id']} の採点に失敗しました: {e}")
            return
        with _lock:
            cur = load_labels()
            for k in keys:
                if not grades[k]:
                    continue
                f, base, rank = feats[k]
                cur["pairs"][f"{q['id']}|{k}"] = {
                    "q": q["id"], "chunk": k, "feats": f, "base": round(base, 4), "rank": rank,
                    "teacher": grades[k], "teacher_model": teacher_model, "prompt": PROMPT_VERSION,
                    "checker": checks.get(k), "checker_model": checker_model if k in checks else "",
                    "graded_at": time.time()}
            save_labels(cur)
        with run.lock:
            done[0] += 1
            run.state["progress"] = round(0.05 + 0.85 * done[0] / max(1, len(todo)), 3)
            run.state["message"] = f"採点 {done[0]}/{len(todo)} 問"

    run._set(phase="採点", progress=0.05)
    with ThreadPoolExecutor(max_workers=max(1, min(8, int(parallel or 1)))) as pool:
        list(pool.map(one, todo))
    if run._stop.is_set():
        run.log("止めました（採点済みの分は保存してあります。もう一度始めると続きから採点します）")

    # 6. 学習と採用の判定
    run._set(phase="学習", progress=0.92, message="重みを学習")
    labels = load_labels()
    result = train(labels)
    result["teacher_model"] = teacher_model
    result["checker_model"] = checker_model
    with _lock:
        labels["last_train"] = result
        save_labels(labels)
    run.log(f"学習: {result['questions']} 問・{result['pairs']} 組 → {'合格' if result['passed'] else '不合格'}")
    for r in result["reasons"]:
        run.log("  " + r)
    return result


def retrain() -> dict:
    """保存した採点だけで学び直す（LLM を呼ばない）。"""
    with _lock:
        labels = load_labels()
        prev = labels.get("last_train") or {}
        result = train(labels)
        result["teacher_model"] = prev.get("teacher_model", "")
        result["checker_model"] = prev.get("checker_model", "")
        labels["last_train"] = result
        save_labels(labels)
    return result


def summary() -> dict:
    """画面に出す集計。"""
    labels = load_labels()
    pairs = labels["pairs"].values()
    qs = labels["questions"]
    return {"questions": len(qs), "real": sum(q["kind"] == "real" for q in qs),
            "synthetic": sum(q["kind"] == "synthetic" for q in qs),
            "graded_questions": len({p["q"] for p in pairs}), "pairs": len(labels["pairs"]),
            "split": sum(1 for p in pairs if is_split(p.get("teacher") or [])),
            "checked": sum(1 for p in pairs if p.get("checker") is not None),
            "disputed": sum(1 for p in pairs if disputed(p)),
            "reviewed": len(labels["reviews"]),
            "teacher_models": sorted({p.get("teacher_model", "") for p in pairs} - {""}),
            "last_train": labels.get("last_train")}


def review_items(index: dict | None, limit: int = 50) -> list[dict]:
    """人が確認する組（別の LLM と教師が割れた組）。段落の本文はインデックスから引く。"""
    labels = load_labels()
    qtext = {q["id"]: q["text"] for q in labels["questions"]}
    by_id = {c["id"]: c for c in (index or {}).get("chunks", [])}
    out = []
    for key, p in sorted(labels["pairs"].items()):
        if not disputed(p):
            continue
        c = by_id.get(p["chunk"])
        out.append({"key": key, "question": qtext.get(p["q"], ""), "chunk": p["chunk"],
                    "doc_title": (c or {}).get("doc_title", ""), "text": (c or {}).get("text", "（段落が見つかりません）"),
                    "teacher": p["teacher"], "checker": p["checker"],
                    "human": labels["reviews"].get(key)})
    out.sort(key=lambda r: (r["human"] is not None, r["key"]))
    return out[:limit]


def set_review(key: str, grade) -> dict:
    with _lock:
        labels = load_labels()
        if key not in labels["pairs"]:
            raise ValueError("その組は見つかりません")
        if grade is None:
            labels["reviews"].pop(key, None)
        else:
            try:
                g = int(grade)
            except (TypeError, ValueError) as e:
                raise ValueError("点数は 0〜3 で指定してください") from e
            if not 0 <= g <= 3:
                raise ValueError("点数は 0〜3 で指定してください")
            labels["reviews"][key] = g
        save_labels(labels)
        return {"reviewed": len(labels["reviews"])}


RUN = LearnRun()

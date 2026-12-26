"""ハイパーパラメータの自動チューニング（標準ライブラリのみ・torch 非依存）。

学習を「試行」として何度も回し、検証データの指標が最も良かった設定のモデルを残す。

  1. 試行 1 は画面の設定そのまま（基準）。続く数回は探索空間からランダムに選ぶ
  2. その後は TPE（Tree-structured Parzen Estimator, Bergstra+ 2011）で選ぶ: これまでの試行を成績の良い組と
     それ以外に分け、「良い組でよく出て、それ以外ではあまり出ない値」を次に試す
  3. 各エポックの検証指標が、それまでの試行の同じエポックでの中央値を下回る試行は途中で打ち切る
     （median stopping rule, Golovin+ 2017）
  4. エポック数は上限として使い、各試行は早期終了で自分で止まる。完了した試行のうち検証指標が最良の
     run だけを残し、試行の記録をその run に書き込む

テストデータは探索に使わない（選んだモデルの評価用に残す）。
"""
from __future__ import annotations

import gc
import itertools
import math
import random
import statistics
import time
import zlib

from .catalog import HPARAMS, TUNE, TUNE_DIVISIBLE, TUNE_PATIENCE, TUNE_TRIALS, coerce_hparams, tune_space
from .catalog import family as family_info
from .jobs import JobCancelled
from .metrics import primary_metric
from .prep import PrepError, build_spec

GAMMA = 0.25                # 「良い組」に入れる試行の割合
MAX_GOOD = 25               # 「良い組」の大きさの上限
N_CANDIDATES = 24           # TPE が 1 項目あたりに引く候補の数
MIN_STARTUP, MAX_STARTUP = 4, 10    # TPE に切り替える前の試行数（試行 1 の基準を含む）の下限と上限
PRUNE_MIN_PEERS = 4         # 途中打ち切りを始めるのに必要な、比べる相手の試行数
PRUNE_WARMUP = 0.25         # エポック数の上限のうち、打ち切りを判断しない最初の割合（出足の遅い設定を切らない）
SMALL_VAL = 100             # 検証データがこの行数より少ないと、指標のばらつきが大きいと注意する
SMALL_CLASS = 10            # 分類: 検証データでの件数がこれより少ないクラスがあると注意する
EDGE = 0.02                 # 小数の項目: 範囲の端からこの割合以内なら「端にある」とみなす
MAX_FAILS_IN_A_ROW = 3      # 連続で失敗したら探索をやめる
TIME_LIMIT_MAX_MIN = 24 * 60


class TrialPruned(Exception):
    """見込みが薄い / 予算が尽きたので、この試行を途中でやめる。"""


class StudyAbort(PrepError):
    """設定を変えても直らない問題。探索全体をやめる。"""


# ---------------------------------------------------------------- 探索空間と値の変換

def to_unit(item: dict, value) -> float:
    """値 → 0〜1（対数の項目は対数の上で）。choice は選択肢の番号（順序つきなら 0〜1 に並べた位置）。"""
    if item["kind"] == "choice":
        i = item["choices"].index(value)
        return (i + 0.5) / len(item["choices"]) if item.get("ordered") else float(i)
    lo, hi = float(item["low"]), float(item["high"])
    v = min(max(float(value), lo), hi)
    if item["kind"] == "int":
        return (v - lo + 0.5) / (hi - lo + 1)
    if hi <= lo:
        return 0.5
    if item.get("log"):
        return (math.log(v) - math.log(lo)) / (math.log(hi) - math.log(lo))
    return (v - lo) / (hi - lo)


def from_unit(item: dict, u: float):
    """0〜1 → 値。小数は有効 3 桁に丸める（画面で読める値にする）。"""
    u = min(max(float(u), 0.0), 1.0)
    if item["kind"] == "choice":                             # 順序つきの選択肢: 0〜1 を等分した位置
        return item["choices"][min(int(u * len(item["choices"])), len(item["choices"]) - 1)]
    lo, hi = item["low"], item["high"]
    if item["kind"] == "int":
        return int(lo) + min(int(u * (int(hi) - int(lo) + 1)), int(hi) - int(lo))
    lo, hi = float(lo), float(hi)
    if item.get("log"):
        v = math.exp(math.log(lo) + u * (math.log(hi) - math.log(lo)))
    else:
        v = lo + u * (hi - lo)
    return min(max(float(f"{v:.3g}"), lo), hi)


def resolve_space(fid: str, task: str, keys: list[str] | None, base: dict) -> list[dict]:
    """探索する項目。現在の設定（base）が範囲・選択肢の外にあれば、それを含むように広げる。"""
    space = []
    for item in tune_space(fid, task, keys):
        item = dict(item)
        cur = base.get(item["key"])
        if item["kind"] == "choice":
            item["choices"] = list(item["choices"])
            if cur is not None and cur not in item["choices"]:
                item["choices"].append(cur)
                if item.get("ordered"):
                    item["choices"].sort()
        elif isinstance(cur, (int, float)) and not isinstance(cur, bool):
            if not (item.get("log") and cur <= 0):       # 対数の項目は 0 以下を含められない
                item["low"], item["high"] = min(item["low"], cur), max(item["high"], cur)
        space.append(item)
    # 片方だけを動かす組（d_model と nhead など）は、固定した相手と割り切れる値だけを残す
    by_key = {item["key"]: item for item in space}
    for a, b in TUNE_DIVISIBLE:
        ia, ib = by_key.get(a), by_key.get(b)
        if ia and not ib and _whole(base.get(b)):
            ia["choices"] = [c for c in ia["choices"] if c % base[b] == 0]
        if ib and not ia and _whole(base.get(a)):
            ib["choices"] = [c for c in ib["choices"] if base[a] % c == 0]
    return [item for item in space if item["kind"] != "choice" or item["choices"]]


def _whole(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def compatible(hp: dict) -> bool:
    """一緒に使える組み合わせか（d_model が nhead で割り切れる、など）。"""
    return all(not (_whole(hp.get(a)) and _whole(hp.get(b)) and hp[a] % hp[b]) for a, b in TUNE_DIVISIBLE)


def incompatible(hp: dict) -> str:
    """一緒に使えない組があれば、その説明（無ければ空文字）。"""
    for a, b in TUNE_DIVISIBLE:
        if _whole(hp.get(a)) and _whole(hp.get(b)) and hp[a] % hp[b]:
            return f"{a}({hp[a]}) はヘッド数({hp[b]})で割り切れる必要があります"
    return ""


def base_params(space: list[dict], base: dict) -> dict:
    """試行 1 に使う値: 現在の設定そのまま。

    resolve_space が範囲と選択肢を現在の設定まで広げているので、ふつうは探索空間の中にある。
    対数の項目の 0（Weight decay 0 など）だけは範囲に入れられないが、そのまま使う（基準を黙って変えない）。
    """
    out = {}
    for item in space:
        cur = base.get(item["key"])
        if item["kind"] == "choice":
            out[item["key"]] = cur if cur in item["choices"] else item["choices"][0]
        elif not isinstance(cur, (int, float)) or isinstance(cur, bool):
            out[item["key"]] = item["low"]
        else:
            out[item["key"]] = int(cur) if item["kind"] == "int" else float(cur)
    return out


def edge_side(item: dict, value, field: dict | None = None) -> str:
    """値が探索範囲の端にあるか → "low" / "high" / ""。

    フォームの上下限と同じ端（それより外を試せない: Dropout 0、層数 1 など）と、範囲の外の値
    （対数の項目の 0）は含めない。順序の無い選択肢に端は無い。
    """
    field = field or {}
    if item["kind"] == "choice":
        choices = item["choices"]
        if not item.get("ordered") or len(choices) < 2 or value not in choices:
            return ""
        lo, hi = choices[0], choices[-1]
        side = "low" if value == lo else "high" if value == hi else ""
    else:
        lo, hi = item["low"], item["high"]
        if not isinstance(value, (int, float)) or isinstance(value, bool) or hi <= lo or not lo <= value <= hi:
            return ""
        if item["kind"] == "int":
            side = "low" if value == lo else "high" if value == hi else ""
        else:
            u = to_unit(item, value)
            side = "low" if u <= EDGE else "high" if u >= 1.0 - EDGE else ""
    if side == "low" and "min" in field and lo <= field["min"]:
        return ""
    if side == "high" and "max" in field and hi >= field["max"]:
        return ""
    return side


def format_params(space: list[dict], params: dict) -> str:
    def show(v):
        if isinstance(v, bool):
            return "ON" if v else "OFF"
        if isinstance(v, float):
            return f"{v:.3g}"
        return "なし" if v == "" else str(v)
    return ", ".join(f"{item['key']}={show(params[item['key']])}" for item in space if item["key"] in params)


# ---------------------------------------------------------------- TPE

def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


class _Parzen:
    """0〜1 の上のパルツェン推定量: 観測点ごとの正規分布（0〜1 に切り詰め）と、広い事前分布 1 つの混合。

    幅は隣の点までの距離（近くに点が多い所ほど細く）。Optuna の TPE と同じ考え方で、下限と上限をつける。
    """

    def __init__(self, points: list[float]):
        pts = sorted([(min(max(p, 0.0), 1.0), False) for p in points] + [(0.5, True)])
        n = len(pts)
        sig_min = 1.0 / min(100.0, 1.0 + n)
        self.comps = []
        for i, (x, prior) in enumerate(pts):
            left = x - (pts[i - 1][0] if i > 0 else 0.0)
            right = (pts[i + 1][0] if i < n - 1 else 1.0) - x
            sigma = 1.0 if prior else min(max(max(left, right), sig_min), 1.0)
            mass = _norm_cdf((1.0 - x) / sigma) - _norm_cdf((0.0 - x) / sigma)
            self.comps.append((x, sigma, max(mass, 1e-12)))

    def sample(self, rng: random.Random) -> float:
        x, sigma, _ = self.comps[rng.randrange(len(self.comps))]
        for _ in range(30):
            u = rng.gauss(x, sigma)
            if 0.0 <= u <= 1.0:
                return u
        return min(max(rng.gauss(x, sigma), 0.0), 1.0)

    def logpdf(self, u: float) -> float:
        logs = []
        for x, sigma, mass in self.comps:
            z = (u - x) / sigma
            logs.append(-0.5 * z * z - math.log(sigma * math.sqrt(2.0 * math.pi)) - math.log(mass))
        top = max(logs)
        return top + math.log(sum(math.exp(v - top) for v in logs)) - math.log(len(logs))


class Sampler:
    """次に試す設定を選ぶ。最初の n_startup 回はランダム、その後は TPE（項目ごとに独立）。"""

    def __init__(self, space: list[dict], seed: int = 0, n_startup: int = MIN_STARTUP,
                 gamma: float = GAMMA, n_candidates: int = N_CANDIDATES, valid=None):
        self.space = space
        self.valid = valid or (lambda params: True)         # 一緒に使えない組み合わせを除く
        # 乱数は自前の生成器から引く（学習側が毎回 random.seed() で全体の乱数を巻き戻すため）
        self.rng = random.Random(int(seed) * 7919 + 17)
        self.n_startup = max(1, int(n_startup))
        self.gamma = gamma
        self.n_candidates = n_candidates
        self.last_how = "ランダム"                         # 直前の suggest がどちらで選んだか

    def random(self) -> dict:
        out = {}
        for item in self.space:
            if item["kind"] == "choice":
                out[item["key"]] = self.rng.choice(item["choices"])
            else:
                out[item["key"]] = from_unit(item, self.rng.random())
        return out

    def split(self, trials: list[dict]) -> tuple[list[dict], list[dict]]:
        """→ (良い組, それ以外)。

        良い組は完了した試行の上位から取る。途中で打ち切った試行のスコアは途中までの値で、完了した試行とは
        比べられないので、完了した試行の後ろに並べる（完了した試行が無いときだけ良い組に入る）。
        失敗した試行（スコアなし）は「それ以外」に入れ、その辺りを避ける。
        """
        scored = [t for t in trials if t.get("score") is not None]
        ranked = (sorted((t for t in scored if t.get("state") != "pruned"), key=lambda t: -t["score"])
                  + sorted((t for t in scored if t.get("state") == "pruned"),
                           key=lambda t: (-len(t.get("curve") or []), -t["score"])))
        n_done = sum(1 for t in scored if t.get("state") != "pruned")
        n_good = min(MAX_GOOD, max(1, math.ceil(self.gamma * len(scored))))
        if n_done:
            n_good = min(n_good, n_done)
        return ranked[:n_good], ranked[n_good:] + [t for t in trials if t.get("score") is None]

    def _pick_choice(self, item: dict, good: list[dict], bad: list[dict]):
        k = len(item["choices"])

        def probs(group):
            return [(sum(1 for t in group if t["params"].get(item["key"]) == c) + 1.0 / k) / (len(group) + 1.0)
                    for c in item["choices"]]
        pg, pb = probs(good), probs(bad)
        cands = self.rng.choices(range(k), weights=pg, k=self.n_candidates)
        return item["choices"][max(cands, key=lambda i: pg[i] / pb[i])]

    def _pick_number(self, item: dict, good: list[dict], bad: list[dict]):
        def units(group):
            return [to_unit(item, t["params"][item["key"]]) for t in group if item["key"] in t["params"]]
        lg, lb = _Parzen(units(good)), _Parzen(units(bad))
        cands = [lg.sample(self.rng) for _ in range(self.n_candidates)]
        return from_unit(item, max(cands, key=lambda u: lg.logpdf(u) - lb.logpdf(u)))

    def suggest(self, trials: list[dict]) -> dict:
        tried = {self.key(t["params"]) for t in trials}
        good, bad = self.split(trials)
        use_tpe = len(trials) >= self.n_startup and good and len(good) + len(bad) >= 2
        for attempt in range(12):
            if use_tpe and attempt < 8:
                self.last_how = "TPE"
                params = {item["key"]: (self._pick_choice(item, good, bad)
                                        if item["kind"] == "choice" and not item.get("ordered")
                                        else self._pick_number(item, good, bad)) for item in self.space}
            else:
                self.last_how = "ランダム"
                params = self.random()
            if self.key(params) not in tried and self.valid(params):    # 同じ設定を 2 度試さない
                return params
        self.last_how = "ランダム"
        rest = self.untried(trials)
        if rest:                                            # 数えられる空間: 残りの組み合わせから選ぶ（重複させない）
            return self.rng.choice(rest)
        fallback = params
        for _ in range(300):                                # 使える組み合わせが少ない空間: 引き当てるまで
            params = self.random()
            if self.valid(params):
                if self.key(params) not in tried:
                    return params
                fallback = params
        return fallback

    def key(self, params: dict) -> tuple:
        return tuple(params.get(item["key"]) for item in self.space)

    def combos(self, limit: int = 5000) -> list[dict] | None:
        """選べる組み合わせの一覧（連続値の項目がある・多すぎて数えないときは None）。"""
        axes = []
        total = 1
        for item in self.space:
            if item["kind"] == "float":
                return None
            axes.append(item["choices"] if item["kind"] == "choice"
                        else list(range(int(item["low"]), int(item["high"]) + 1)))
            total *= len(axes[-1])
            if total > limit:
                return None
        out = []
        for combo in itertools.product(*axes):
            params = {self.space[i]["key"]: v for i, v in enumerate(combo)}
            if self.valid(params):
                out.append(params)
        return out

    def n_combos(self, limit: int = 5000) -> int | None:
        combos = self.combos(limit)
        return None if combos is None else len(combos)

    def untried(self, trials: list[dict]) -> list[dict] | None:
        """まだ試していない組み合わせ（数えられない空間は None）。"""
        combos = self.combos()
        if combos is None:
            return None
        tried = {self.key(t["params"]) for t in trials}
        return [params for params in combos if self.key(params) not in tried]

    def exhausted(self, trials: list[dict]) -> bool:
        """選べる組み合わせをすべて試し終えたか（1 つも試していないうちは False）。"""
        return bool(trials) and self.untried(trials) == []


# ---------------------------------------------------------------- 途中打ち切り

class MedianPruner:
    """各エポックで「それまでの最良」が、ほかの試行の同じエポックでの中央値を下回ったら打ち切る。

    - 比べる相手は完了した試行と打ち切った試行。早期終了で先に終わった試行は、その最良を後のエポックにも
      引き継ぐ（引き継がないと、後半は長く続いた試行だけが相手になり、基準が上がりすぎる）
    - warmup エポックまでは判断しない（学習率が低い・ウォームアップが長いなど、出足の遅い設定を切らない）
    - margin(中央値) だけ下回るまでは続ける（検証データのばらつきの範囲の差では切らない）
    """

    def __init__(self, min_peers: int = PRUNE_MIN_PEERS, warmup: int = 0, margin=None):
        self.min_peers = max(1, int(min_peers))
        self.warmup = max(0, int(warmup))
        self.margin = margin

    @staticmethod
    def value_at(trial: dict, epoch: int):
        curve = trial.get("curve") or []
        if len(curve) >= epoch:
            return curve[epoch - 1]
        return curve[-1] if curve and trial.get("state") == "done" else None

    def should_prune(self, epoch: int, value: float, trials: list[dict]) -> bool:
        if epoch <= self.warmup:
            return False
        peers = [v for v in (self.value_at(t, epoch) for t in trials if t.get("state") in ("done", "pruned"))
                 if v is not None]
        if len(peers) < self.min_peers:
            return False
        median = statistics.median(peers)
        return value < median - (self.margin(median) if self.margin else 0.0)


# ---------------------------------------------------------------- 設定

def tune_settings(req: dict) -> dict:
    """リクエストの tune 設定を検証して整える。"""
    raw = req.get("tune") or {}

    def number(key, default):
        try:
            v = float(raw.get(key, default))
            return v if math.isfinite(v) else default
        except (TypeError, ValueError):
            return default
    n_trials = int(min(max(number("n_trials", TUNE_TRIALS["default"]), TUNE_TRIALS["min"]), TUNE_TRIALS["max"]))
    limit_min = min(max(number("time_limit_min", 0), 0), TIME_LIMIT_MAX_MIN)
    keys = raw.get("params")
    keys = [str(k) for k in keys] if isinstance(keys, list) else None
    return {"n_trials": n_trials, "time_limit_sec": float(limit_min) * 60.0, "params": keys,
            "prune": raw.get("prune", True) is not False}


# ---------------------------------------------------------------- 試行ごとのジョブ

class TrialJob:
    """1 試行ぶんのジョブ。学習側（train_run）からは通常のジョブに見える。

    ログと進捗は親のジョブへ流し、エポックごとの検証指標で途中打ち切りを判断する。
    例外を上げるのは check_cancel / epoch_done だけ（どちらも run を保存する前に呼ばれるので、
    途中でやめてもファイルは残らない）。update / log は保存中にも呼ばれるため、例外を外へ出さない。
    """

    def __init__(self, study: Study, trial: dict):
        self.study = study
        self.trial = trial
        self.id = study.job.id
        self.log_lines = study.job.log_lines
        self.pct = 0.0

    @property
    def curves(self) -> list:
        return self.study.job.curves

    @property
    def step_losses(self) -> list:
        return self.study.job.step_losses

    @property
    def cancelled(self) -> bool:
        return self.study.job.cancelled

    def log(self, msg: str) -> None:
        try:
            self.study.job.log(f"[試行 {self.trial['n']}] {msg}")
        except Exception:  # noqa: BLE001
            pass

    def update(self, **kw) -> None:
        try:
            if kw.get("pct") is not None:
                self.pct = float(kw["pct"])
            if kw.get("steps"):
                self.trial["_steps"] = int(kw["steps"])     # 1 エポックのステップ数（終了後のチャートの横軸）
            self.study.trial_progress(self.trial, {**kw, "pct": self.pct})   # pct の無い更新でバーを戻さない
        except Exception:  # noqa: BLE001
            pass

    def step_loss(self, step: int, loss: float) -> None:
        self.study.job.step_loss(step, loss)

    def check_cancel(self) -> None:
        self.study.job.check_cancel()
        reason = self.study.interrupted()
        if reason and self.study.best is not None:          # すでに残せるモデルがある: すぐやめる
            raise TrialPruned(reason)

    def stop_requested(self) -> bool:
        """このエポックで学習を切り上げるか（残せるモデルがまだ無いときは、ここまでの最良を保存させる）。"""
        reason = self.study.interrupted()
        if reason:
            self.trial["_cut"] = reason
        return bool(reason)

    def epoch_done(self, record: dict) -> None:
        bad = [k for k, v in record.items() if isinstance(v, float) and not math.isfinite(v)]
        if bad:                                             # NaN / inf は画面にも記録にも流さない
            raise PrepError(f"検証の値が数値になりませんでした（{', '.join(bad)}）。学習が発散した可能性があります")
        self.study.job.epoch_done(record)
        _, score = primary_metric(self.study.task, record)
        if score is None:
            return
        t = self.trial
        best = score if not t["curve"] else max(t["curve"][-1], score)
        t["curve"].append(best)
        t["value"] = abs(best)
        t["epochs"] = len(t["curve"])
        self.study.publish()
        if self.study.pruner is not None and self.study.pruner.should_prune(t["epochs"], best, self.study.trials):
            raise TrialPruned("同じエポックでの中央値を下回った")


# ---------------------------------------------------------------- 探索の本体

TRIAL_KEYS = ("epoch", "epochs", "step", "steps", "loss", "lr", "global_step", "total_steps")   # 試行ごとの進捗
TRIAL_FIELDS = ("n", "state", "params", "value", "epochs", "best_epoch", "sec", "reason", "how", "cut")   # 画面に出す


class Study:
    """自動チューニング 1 回ぶん。__init__ で設定を確かめ（問題があれば PrepError）、run(job) で実行する。"""

    def __init__(self, table: dict, req: dict, train_fn, store=None, after_trial=None):
        if store is None:
            from . import runs as store
        self.table, self.req, self.train_fn, self.store = table, req, train_fn, store
        self.after_trial = after_trial
        self.job = None
        self.fid = req.get("family") or ""
        fam = family_info(self.fid)
        if fam is None or not TUNE.get(self.fid):
            raise PrepError("このモデルファミリーは自動チューニングに対応していません")
        spec = build_spec(table, req.get("spec") or {})
        self.task = spec["task"]
        if not spec["split"]["val"] > 0:
            raise PrepError("自動チューニングには検証データが必要です"
                            "（タスク設定で検証の割合を 0 より大きくしてください）")
        self.settings = tune_settings(req)
        self.base_hp = coerce_hparams(self.fid, self.task, req.get("hparams"))
        why = incompatible(self.base_hp)                     # ふつうの学習と同じ理由で、始める前に断る
        if why:
            raise PrepError(why)
        self.space = resolve_space(self.fid, self.task, self.settings["params"], self.base_hp)
        if not self.space:
            raise PrepError("調整する項目が選ばれていません")
        self.max_epochs = int(self.base_hp.get("epochs", 1))
        self.patience = int(self.base_hp.get("early_stopping", 0) or 0) or TUNE_PATIENCE
        n = self.settings["n_trials"]
        # 試行が少ないうちは TPE の当てが外れやすいので、全体の 1/3（4〜10 回。項目数 + 1 以上）はランダムに広く見る
        # 乱数の種は分割の seed と現在の設定から作る（同じ設定なら同じ探索になり、設定を変えて
        # やり直すと別の点を試す。hash() はプロセスごとに変わるので使わない）
        seed = zlib.crc32(repr((int(spec["split"]["seed"]), self.fid,
                                sorted(base_params(self.space, self.base_hp).items()))).encode("utf-8"))
        self.sampler = Sampler(self.space, seed=seed,
                               n_startup=min(MAX_STARTUP, max(MIN_STARTUP, len(self.space) + 1, round(n / 3))),
                               valid=lambda params: compatible({**self.base_hp, **params}))
        self.n_val = max(1, round(table.get("synthetic_from", table.get("n_rows", 0)) * spec["split"]["val"]))
        self.val_classes: list[int] = []                    # 分類: 検証データでのクラスごとの件数（実行後に分かる）
        self.pruner = None                                  # エポックが 2 以下なら、打ち切っても節約にならない
        if self.settings["prune"] and self.max_epochs > 2:
            self.pruner = MedianPruner(warmup=max(1, math.ceil(PRUNE_WARMUP * self.max_epochs)),
                                       margin=lambda median: 0.5 * self.noise(abs(median)))
        self.trials: list[dict] = []
        self.best: dict | None = None
        self.leftover: list[str] = []                       # 削除に失敗した run（最後にもう一度試す）
        self.cache: dict = {}                               # 試行をまたいで使い回す計算結果（文埋め込みなど）
        self.started = time.time()
        self.stop_reason = ""
        self.metric_name, _ = primary_metric(self.task, {})
        self.higher_is_better = self.task != "regression"

    def n_eff(self) -> float:
        """ばらつきの見積もりに使う検証データの行数。

        分類の macro-F1 はクラスごとの F1 の平均なので、件数の少ないクラスの数件で大きく動く。
        クラスごとの件数 n_k から K² / Σ(1/n_k) を使う（件数がそろっていれば全体の行数と同じ。偏るほど小さい）。
        """
        n = max(int(self.n_val), 1)
        seen = [c for c in self.val_classes if c > 0]
        if self.task == "regression" or not seen:
            return float(n)
        return max(1.0, min(float(n), len(seen) ** 2 / sum(1.0 / c for c in seen)))

    def noise(self, value: float) -> float:
        """検証指標のばらつきの目安（標準誤差）。分類は割合の、回帰は RMSE の標準誤差の近似。"""
        n = self.n_eff()
        if self.task == "regression":
            return abs(value) / math.sqrt(2.0 * n)
        p = min(max(float(value), 0.05), 0.95)
        return math.sqrt(p * (1.0 - p) / n)

    # ---- 予算と割り込み
    def interrupted(self) -> str:
        """探索をやめる理由（やめないなら空文字）。"""
        if getattr(self.job, "finish_requested", False):
            return "ここまでの最良で確定"
        limit = self.settings["time_limit_sec"]
        if limit and time.time() - self.started >= limit:
            return "時間の上限"
        return ""

    def _delete(self, run_id) -> None:
        """run を消す。消せなくても探索は止めない（開いているファイルがある等。最後にもう一度試す）。"""
        if not run_id:
            return
        try:
            self.store.delete_run(run_id)
        except Exception as e:  # noqa: BLE001
            if run_id not in self.leftover:
                self.leftover.append(run_id)
            self.job.log(f"run {run_id} を削除できませんでした（{type(e).__name__}: {e}）。あとでもう一度試します")

    def _sweep(self) -> None:
        for run_id in list(self.leftover):
            try:
                self.store.delete_run(run_id)
                self.leftover.remove(run_id)
            except Exception as e:  # noqa: BLE001
                self.job.log(f"run {run_id} が残りました（{type(e).__name__}: {e}）。学習履歴から削除してください")

    # ---- 進捗
    def summary(self, final: bool = False) -> dict:
        count = {s: sum(1 for t in self.trials if t["state"] == s) for s in ("done", "pruned", "failed")}
        best = None
        if self.best is not None:
            t = self.best["trial"]
            best = {"n": t["n"], "value": t["value"], "params": dict(t["params"]), "run_id": self.best["run_id"]}
        out = {
            "n_trials": self.settings["n_trials"], "n_run": len(self.trials), "n_done": count["done"],
            "n_pruned": count["pruned"], "n_failed": count["failed"],
            "metric": self.metric_name, "higher_is_better": self.higher_is_better, "best": best,
            "space": [{k: (list(item[k]) if k == "choices" else item[k])
                       for k in ("key", "label", "kind", "low", "high", "log", "choices", "ordered") if k in item}
                      for item in self.space],
            "trials": [{k: (dict(t[k]) if k == "params" else t[k])
                        for k in TRIAL_FIELDS if k in t} for t in self.trials],
            "time_limit_sec": self.settings["time_limit_sec"], "elapsed_sec": round(time.time() - self.started, 1),
            "max_epochs": self.max_epochs, "patience": self.patience, "startup": self.sampler.n_startup,
            "prune": self.pruner is not None, "warmup": self.pruner.warmup if self.pruner is not None else 0,
            "stop_reason": self.stop_reason,
        }
        if final and self.best is not None:
            t = self.best["trial"]
            done = [x for x in self.trials if x["state"] == "done"]
            se = self.noise(t["value"])
            first = next((x for x in self.trials if x["n"] == 1), None)
            # テストデータの指標は、選んだモデルと元の設定（試行 1）のものだけを出す（試行ごとには見せない:
            # テストを見て選び直すと、テストの指標も当てにならなくなる）
            out["best"]["test"] = t.get("_test")
            out["base"] = None if first is None else {
                "value": first.get("value"), "state": first["state"], "params": dict(first["params"]),
                "test": first.get("_test"),
                "within_noise": (first["state"] == "done" and first.get("value") is not None
                                 and abs(first["value"] - t["value"]) <= se)}
            seen = [c for c in self.val_classes if c > 0]
            few = min(seen) if seen else None               # 検証データで最も件数の少ないクラスの行数
            out["noise"] = {"se": se, "n_val": self.n_val, "small": self.n_val < SMALL_VAL,
                            "n_eff": round(self.n_eff(), 1), "min_class": few,
                            "few_class": few is not None and few < SMALL_CLASS,
                            "empty_class": len(self.val_classes) - len(seen),      # 検証データに 1 行も無いクラスの数
                            "widened": self.n_eff() < self.n_val - 0.5,            # 件数の偏りで目安を広げたか
                            "within": sum(1 for x in done if x is not t and abs(x["value"] - t["value"]) <= se)}
            # 最良の値が探索範囲の端にある項目（その先にもっと良い値があるかもしれない）と、どちらの端か
            fields = {f["key"]: f for f in HPARAMS.get(self.fid, [])}
            out["edge"] = {item["key"]: side for item in self.space
                           if (side := edge_side(item, t["params"][item["key"]], fields.get(item["key"])))}
            out["at_edge"] = list(out["edge"])
            # エポック数の上限まで走り、最良が最後のほうにある: 上限を増やせば、まだ良くなるかもしれない
            # （早期終了の待ちが上限より長い設定でも、最良が前半なら出さない）
            window = min(self.patience, max(1, self.max_epochs // 2))
            out["at_cap"] = bool(t.get("best_epoch") and t.get("epochs") == self.max_epochs
                                 and t["best_epoch"] > self.max_epochs - window)
            out["best"]["cut"] = t.get("cut") or ""        # 確定の要求・時間の上限で、学習を途中で切り上げた
            # 「フォームに反映」で使う値: 探索が実際に指定したもの（学習中に書き換わる実効値ではなく）。
            # 早期終了は試行で使った値（フォームが 0 でも、学習し直して同じ所で止まるように）
            out["hparams"] = {**self.base_hp, **t["params"], "early_stopping": self.patience}
        return out

    def publish(self) -> None:
        """試行の一覧を進捗に出す（試行の開始・エポックの終わり・試行の終わりだけ。毎ステップは作り直さない）。"""
        self.job.update(tuning=self.summary())

    def trial_progress(self, trial: dict, kw: dict) -> None:
        n, total = trial["n"], self.settings["n_trials"]
        pct = min(max(float(kw.get("pct") or 0.0), 0.0), 100.0) / 100.0
        frac = (n - 1 + pct) / total
        limit = self.settings["time_limit_sec"]
        elapsed = time.time() - self.started
        if limit:
            frac = max(frac, min(elapsed / limit, 1.0))
        out = {k: v for k, v in kw.items() if k not in ("pct", "phase", "eta_sec")}
        finished = [t["sec"] for t in self.trials if t.get("sec") is not None and t is not trial]
        eta = None
        if finished:
            eta = statistics.mean(finished) * max(total - n + 1 - pct, 0.0)
            if limit:
                eta = min(eta, max(limit - elapsed, 0.0))
        elif limit:
            eta = max(limit - elapsed, 0.0)
        phase = f"試行 {n}/{total}" + (f" · {kw['phase']}" if kw.get("phase") else "")
        self.job.update(pct=min(99.0, 100.0 * frac), phase=phase, eta_sec=eta, **out)

    # ---- 1 試行
    def _run_trial(self, n: int) -> dict:
        if n == 1:
            params, how = base_params(self.space, self.base_hp), "現在の設定"
        else:
            params = self.sampler.suggest(self.trials)
            how = self.sampler.last_how
        trial = {"n": n, "state": "running", "params": params, "how": how, "curve": [], "value": None,
                 "score": None, "epochs": 0, "sec": None}
        self.trials.append(trial)
        self.job.log(f"試行 {n}/{self.settings['n_trials']}（{how}）: {format_params(self.space, params)}")
        if hasattr(self.job, "reset_curves"):
            self.job.reset_curves()
        self.job.update(**dict.fromkeys(TRIAL_KEYS))        # 前の試行の epoch / loss などを消す
        hp = {**self.base_hp, **params, "epochs": self.max_epochs, "early_stopping": self.patience}
        t0 = time.time()
        tj = TrialJob(self, trial)
        tj.update(pct=0.0, phase="準備中")
        self.publish()
        try:
            res = self.train_fn(self.table, {**self.req, "hparams": hp, "_cache": self.cache}, tj)
            self._finish_trial(trial, res)
        except TrialPruned as e:
            trial.update(state="pruned", reason=str(e), score=trial["curve"][-1] if trial["curve"] else None)
            self.job.log(f"試行 {n}: 打ち切り（{e}・{trial['epochs']} エポック）")
        except JobCancelled:
            trial["state"] = "cancelled"
            raise
        except Exception as e:  # noqa: BLE001 — 1 つの設定が失敗しても探索は続ける
            trial.update(state="failed", reason=f"{type(e).__name__}: {e}"[:300], score=None, value=None)
            self.job.log(f"試行 {n}: 失敗（{trial['reason']}）")
            # 設定を変えても直らない失敗（モデルが読めない・検証データが無い）は、探索をやめる
            if isinstance(e, StudyAbort) or type(e).__name__ == "ModelLoadError":
                raise
        finally:
            trial["sec"] = round(time.time() - t0, 1)
            gc.collect()
            if self.after_trial is not None:                # GPU メモリの解放など（torch 側の後始末）
                try:
                    self.after_trial()
                except Exception:  # noqa: BLE001
                    pass
        return trial

    def _finish_trial(self, trial: dict, res: dict) -> None:
        pm = (res or {}).get("primary_metric") or {}
        value = pm.get("value")
        run_id = (res or {}).get("run_id")
        if self.best is not None and run_id == self.best["run_id"]:
            raise RuntimeError(f"run の ID が重複しました（{run_id}）")
        try:
            meta = (self.store.load_meta(run_id) if run_id else None) or {}
            if meta.get("n_val") == 0:
                raise StudyAbort("検証データが 0 行になりました（データが少ないか、クラスごとの件数が少なすぎます）。"
                                 "タスク設定で検証の割合を増やしてください")
            val = ((res or {}).get("metrics") or {}).get("val") or {}
            if (value is None or not math.isfinite(float(value))
                    or any(isinstance(v, float) and not math.isfinite(v) for v in val.values())):
                raise PrepError("検証指標を計算できませんでした（値が数値になりません）")
            score = float(value) if pm.get("higher_is_better", self.higher_is_better) else -float(value)
            _, test = primary_metric(self.task, (meta.get("metrics") or {}).get("test") or {})
        except BaseException:
            self._delete(run_id)                            # 結果として使えない run は残さない
            raise
        if meta.get("n_val"):
            self.n_val = int(meta["n_val"])                 # 実際の検証データの行数
        per_class = ((meta.get("metrics") or {}).get("val") or {}).get("per_class") or []
        if per_class:
            self.val_classes = [int(c.get("support") or 0) for c in per_class if isinstance(c, dict)]
        trial.update(state="done", score=score, value=float(value), best_epoch=meta.get("best_epoch"),
                     epochs=meta.get("epochs_run") or trial["epochs"],
                     _test=abs(test) if test is not None and math.isfinite(test) else None)
        cut = trial.pop("_cut", "")
        if cut and trial["epochs"] < self.max_epochs:       # 上限より前に、確定の要求・時間の上限で学習を終えた
            trial.update(cut=cut, reason=f"{cut}のため {trial['epochs']} エポックで切り上げ")
        if self.best is None or score > self.best["score"]:
            old = self.best
            self.best = {"run_id": run_id, "score": score, "trial": trial, "result": res}
            if old is not None:
                self._delete(old["run_id"])
            self.job.log(f"試行 {trial['n']}: {self.metric_name} = {float(value):.4g} ★ これまでの最良")
        else:
            self._delete(run_id)
            self.job.log(f"試行 {trial['n']}: {self.metric_name} = {float(value):.4g}"
                         f"（最良は試行 {self.best['trial']['n']} の {self.best['trial']['value']:.4g}）")

    # ---- 全体
    def run(self, job) -> dict:
        self.job = job
        self.started = time.time()
        s = self.settings
        limit = f"・時間の上限 {s['time_limit_sec'] / 60:.0f} 分" if s["time_limit_sec"] else ""
        job.log(f"自動チューニング: 最大 {s['n_trials']} 試行{limit} / 調整する項目: "
                + ", ".join(item["label"] for item in self.space))
        job.log(f"エポック数は上限 {self.max_epochs}、検証指標が {self.patience} エポック改善しなければ各試行を終了。"
                + (f"{self.pruner.warmup + 1} エポック目以降、成績が中央値をはっきり下回る試行は途中で打ち切り"
                   if self.pruner else "途中打ち切りなし"))
        fails = 0
        try:
            for n in range(1, s["n_trials"] + 1):
                job.check_cancel()
                reason = self.interrupted()
                if reason and (self.best is not None or n > 1):
                    self.stop_reason = reason
                    break
                if self.sampler.exhausted(self.trials):
                    self.stop_reason = "選べる組み合わせをすべて試した"
                    break
                try:
                    trial = self._run_trial(n)
                except JobCancelled:
                    raise
                except Exception as e:  # noqa: BLE001 — 続けられない失敗。残せるモデルがあれば、それで確定する
                    if self.best is None:
                        self._give_up("失敗")
                        raise
                    self.stop_reason = f"エラーで中断（{type(e).__name__}: {e}）"[:200]
                    job.log(f"探索を中断します: {self.stop_reason}")
                    break
                self.publish()
                fails = fails + 1 if trial["state"] == "failed" else 0
                if fails >= MAX_FAILS_IN_A_ROW:
                    self.stop_reason = f"{fails} 回続けて失敗"
                    break
                reason = self.interrupted()
                if reason and self.best is not None:
                    self.stop_reason = reason
                    break
            job.check_cancel()                              # 最後の試行の保存中に届いた中止も、ここで拾う
            if self.best is None:
                self._give_up("失敗")
                last = next((t.get("reason") for t in reversed(self.trials) if t.get("reason")), "")
                raise PrepError("完了した試行がありません" + (f"（{last}）" if last else ""))
            return self._finalize()
        except JobCancelled:                                # 中止: 途中の結果は残さない（残すなら「確定」を使う）
            if self.best is not None:
                self._delete(self.best["run_id"])
                self.best = None
            self._give_up("中止しました（結果は残していません）")
            raise

    def _give_up(self, phase: str) -> None:
        """モデルを残さずに終えるときの後始末: 消し残した run を片づけ、画面の一覧を最後の状態にする。"""
        self._sweep()
        for t in self.trials:
            if t["state"] == "running":                     # 途中だった試行を「実行中」のまま残さない
                t["state"] = "cancelled"
        try:
            self.job.update(phase=phase, eta_sec=None, tuning=self.summary())
        except Exception:  # noqa: BLE001 — 元の例外を隠さない
            pass

    def _finalize(self) -> dict:
        if not self.stop_reason:
            self.stop_reason = "予定の試行を終了"
        self._sweep()
        summary = self.summary(final=True)
        run_id, res = self.best["run_id"], self.best["result"]
        meta = self.store.load_meta(run_id)
        if meta is None:
            self.best = None                                # 画面の一覧に、もう無いモデルを「最良」と出さない
            self._give_up("失敗")
            raise PrepError(f"最良のモデル（{run_id}）が見つかりません。探索中に削除された可能性があります")
        meta["tuning"] = summary
        meta["tuned"] = {"trials": summary["n_run"], "done": summary["n_done"], "pruned": summary["n_pruned"]}
        if not (self.req.get("name") or "").strip():
            meta["name"] = f"{meta.get('name', '')}（自動調整）"[:80]
        self.store.save_meta(run_id, meta)
        # 中止の最後の確認。ここを過ぎたら完了として扱う（この後に届いた中止では、モデルは残る）。
        # 「完了」をログと画面に出してから取り消すと、消したモデルが完了と表示されたままになる
        self.job.check_cancel()
        t = self.best["trial"]
        self.job.log(f"自動チューニング完了（{self.stop_reason}）: {summary['n_run']} 試行（完了 {summary['n_done']}・"
                     f"打ち切り {summary['n_pruned']}・失敗 {summary['n_failed']}）。最良は試行 {t['n']}: "
                     f"{self.metric_name} = {t['value']:.4g} / {format_params(self.space, t['params'])}")
        if hasattr(self.job, "show_run"):                   # 学習画面のチャートを、選んだ試行のものにする
            self.job.show_run(meta.get("curves"), meta.get("step_losses"))
        # steps: 1 エポックのステップ数（エポックごとの損失を、ステップ損失と同じ横軸に置くのに使う）
        self.job.update(pct=100.0, phase=f"完了（試行 {t['n']} を採用）", eta_sec=None, tuning=summary,
                        steps=t.get("_steps"))
        return {"run_id": run_id, "metrics": res.get("metrics"), "primary_metric": res.get("primary_metric"),
                "tuning": {k: summary[k] for k in ("n_run", "n_done", "n_pruned", "n_failed", "best", "stop_reason")}}


def run_study(table: dict, req: dict, job, train_fn, store=None, after_trial=None) -> dict:
    """自動チューニングを実行し、最良の run を返す（train_fn は train_run と同じ呼び出し方）。"""
    return Study(table, req, train_fn, store, after_trial).run(job)

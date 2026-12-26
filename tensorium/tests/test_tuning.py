"""自動チューニングの探索ロジックのテスト（標準ライブラリのみ。学習は偽の関数で置き換える）。"""
from __future__ import annotations

import contextlib
import io
import math
import os
import statistics
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_TMP = tempfile.mkdtemp(prefix="tensorium-tune-")
os.environ.setdefault("TENSORIUM_DATA_DIR", _TMP)
os.environ.setdefault("TENSORIUM_CONFIG_FILE", str(Path(_TMP) / "config.json"))

from tcore import dataio, tuning  # noqa: E402
from tcore.catalog import HPARAMS, TUNE, coerce_hparams, tune_space  # noqa: E402
from tcore.jobs import Job, JobCancelled, JobManager  # noqa: E402
from tcore.prep import PrepError  # noqa: E402

SAMPLES = ROOT / "sample_data"
SPEC = {"target": "価格_万円", "task": "regression",
        "roles": {"車両説明": "ignore", "メーカー": "categorical", "年式": "numeric", "走行距離_万km": "numeric",
                  "排気量_cc": "numeric", "色": "categorical", "車検": "categorical"},
        "split": {"val": 0.2, "test": 0.1, "seed": 1}}
SPEC_CLS = dict(SPEC, target="メーカー", task="classification",
                roles={**{k: v for k, v in SPEC["roles"].items() if k != "メーカー"}, "価格_万円": "numeric"})
BASE_HP = {"epochs": 8, "lr": 1e-2, "dropout": 0.4, "d_token": 128, "layers": 4}
STEPS = 6                   # 偽の学習が報告する、1 エポックのステップ数


def rmse_of(hp: dict) -> float:
    """偽の目的関数: lr=1e-3, dropout=0.1, d_token=64, layers=2 で最小（10）。離れるほど悪い。"""
    return (10 + 30 * abs(math.log10(hp["lr"]) + 3) + 40 * abs(hp["dropout"] - 0.1)
            + 6 * abs(math.log2(hp["d_token"]) - 6) + 4 * abs(hp["layers"] - 2))


class Store:
    """runs モジュールの代わり（メモリ上）。"""

    def __init__(self):
        self.runs: dict[str, dict] = {}
        self.deleted: list[str] = []
        self.locked: set[str] = set()

    def load_meta(self, run_id):
        return self.runs.get(run_id)

    def save_meta(self, run_id, meta):
        self.runs[run_id] = meta

    def delete_run(self, run_id):
        if run_id in self.locked:                             # 開いているファイルがあって消せない（Windows など）
            self.locked.discard(run_id)
            raise PermissionError(f"使用中: {run_id}")
        self.deleted.append(run_id)
        self.runs.pop(run_id, None)


class FakeTrain:
    """train_run の代わり。エポックごとに検証指標を報告し、最後に run を保存する。"""

    def __init__(self, store: Store, fail=None, sleep: float = 0.0, on_epoch=None, n_val=104, record=None,
                 val_extra=None, objective=None, peak=None, classes=None, on_done=None):
        self.store, self.fail, self.sleep, self.on_epoch = store, fail, sleep, on_epoch
        self.n_val, self.record, self.val_extra = n_val, record, val_extra
        self.objective = objective or rmse_of                 # 設定 → 最終的な誤差（小さいほど良い）
        self.peak = peak                                      # peak(n) → 検証指標が最良になるエポック（以降は悪化）
        self.classes = classes                                # 分類として動かす: 検証データのクラスごとの件数
        self.on_done = on_done                                # on_done(n): run を保存した直後（最後の中止確認より後）
        self.calls: list[dict] = []
        self.caches: list = []

    def __call__(self, table, req, job):
        hp = req["hparams"]
        n = len(self.calls) + 1
        self.calls.append(dict(hp))
        self.caches.append(req.get("_cache"))
        if self.fail is not None:
            self.fail(n, hp)
        final = self.objective(hp)
        peak = self.peak(n) if self.peak is not None else None
        f1 = lambda v: max(0.0, 1.0 - v / 100.0)              # noqa: E731 — 分類のとき: 誤差 → F1（大きいほど良い）
        best, best_ep, bad, ep = None, 0, 0, 0
        for ep in range(1, hp["epochs"] + 1):
            job.check_cancel()
            if self.sleep:
                time.sleep(self.sleep)
            if self.on_epoch is not None:
                self.on_epoch(n, ep)
                job.check_cancel()                                        # 学習中はステップごとに確認が入る
            rmse = final + 60.0 * math.exp(-min(ep, peak or ep) / 2.0) + (2.0 * (ep - peak) if peak and ep > peak else 0)
            job.update(phase="学習中", pct=5.0 + 90.0 * ep / hp["epochs"], epoch=ep, epochs=hp["epochs"], loss=0.5,
                       step=STEPS, steps=STEPS)
            rec = {"epoch": ep, "train_loss": rmse / 100, "val_loss": rmse / 100}
            rec.update({"f1_macro": f1(rmse), "accuracy": f1(rmse)} if self.classes else {"rmse": rmse})
            if self.record is not None:
                rec.update(self.record(n, ep) or {})
            job.epoch_done(rec)
            if best is None or rmse < best:
                best, best_ep, bad = rmse, ep, 0
            else:                                                         # 本物の学習と同じ早期終了
                bad += 1
                if hp.get("early_stopping") and bad >= hp["early_stopping"]:
                    break
            if getattr(job, "stop_requested", lambda: False)() and ep < hp["epochs"]:
                break
        run_id = f"run{n:03d}"
        job.update(phase="保存中")                                         # pct の無い更新
        if self.classes:
            name, value, test, higher = "f1_macro", f1(best), f1(final + 2.0), True
            extra = {"per_class": [{"class": str(i), "support": c} for i, c in enumerate(self.classes)]}
        else:
            name, value, test, higher, extra = "rmse", best, final + 2.0, False, {}
        val = {name: value, **extra, **((self.val_extra(n) or {}) if self.val_extra else {})}
        self.store.save_meta(run_id, {"id": run_id, "name": "FT → 価格", "best_epoch": best_ep, "epochs_run": ep,
                                      "curves": [{"epoch": ep, name: value}], "step_losses": [[1, 0.5]],
                                      "n_val": self.n_val, "hparams": {**hp, "loops_eval": 7},
                                      "metrics": {"val": val, "test": {name: test}}})
        if self.on_done is not None:
            self.on_done(n)
        return {"run_id": run_id, "metrics": {"val": val, "test": {name: test}},
                "primary_metric": {"name": name, "value": value, "higher_is_better": higher}}


def quiet(fn, *args, **kwargs):
    with contextlib.redirect_stdout(io.StringIO()):
        return fn(*args, **kwargs)


class TestSpace(unittest.TestCase):
    def test_every_tunable_key_is_a_real_hyperparameter_with_legal_values(self):
        for fid, items in TUNE.items():
            fields = {f["key"]: f for f in HPARAMS[fid]}
            for item in items:
                f = fields[item["key"]]                                   # 存在しない項目なら KeyError
                if item["kind"] == "choice":
                    for c in item["choices"]:                             # 選択肢はすべてフォームの検証を通る値
                        self.assertEqual(coerce_hparams(fid, f.get("task", "classification"), {f["key"]: c})[f["key"]], c,
                                         (fid, f["key"], c))
                else:
                    self.assertLess(item["low"], item["high"], (fid, item["key"]))
                    self.assertGreaterEqual(item["low"], f.get("min", item["low"]), (fid, item["key"]))
                    self.assertLessEqual(item["high"], f.get("max", item["high"]), (fid, item["key"]))
                    if item.get("log"):
                        self.assertGreater(item["low"], 0)
            self.assertTrue(any(i.get("on") for i in items), fid)         # 既定で調整する項目が 1 つはある
            keys = {i["key"] for i in items}
            self.assertFalse({"epochs", "early_stopping"} & keys, fid)    # エポック数と早期終了は探索しない
        self.assertNotIn("baseline", TUNE)

    def test_default_and_selected_keys_and_task_filter(self):
        self.assertEqual([i["key"] for i in tune_space("tabular", "regression")],
                         ["lr", "dropout", "d_token", "layers", "weight_decay"])
        self.assertEqual([i["key"] for i in tune_space("tabular", "regression", ["dropout", "loss", "class_weight"])],
                         ["dropout", "loss"])                             # class_weight は分類だけ
        self.assertEqual([i["key"] for i in tune_space("tabular", "classification", ["loss", "class_weight"])],
                         ["class_weight"])
        self.assertEqual(tune_space("baseline", "regression"), [])
        self.assertTrue(all(i["label"] for i in tune_space("hf", "classification")))

    def test_unit_conversion(self):
        lr = {"key": "lr", "kind": "float", "low": 1e-5, "high": 1e-3, "log": True}
        self.assertAlmostEqual(tuning.to_unit(lr, 1e-4), 0.5)
        self.assertEqual(tuning.from_unit(lr, 0.5), 1e-4)
        self.assertEqual((tuning.from_unit(lr, -1), tuning.from_unit(lr, 2)), (1e-5, 1e-3))      # 範囲に収める
        self.assertEqual(tuning.from_unit(lr, 0.123), float(f"{tuning.from_unit(lr, 0.123):.3g}"))   # 有効 3 桁
        drop = {"key": "dropout", "kind": "float", "low": 0.0, "high": 0.4}
        self.assertAlmostEqual(tuning.to_unit(drop, 0.1), 0.25)
        self.assertAlmostEqual(tuning.from_unit(drop, 0.25), 0.1)
        layers = {"key": "layers", "kind": "int", "low": 1, "high": 4}
        self.assertEqual([tuning.from_unit(layers, u) for u in (0.0, 0.24, 0.26, 0.5, 0.76, 1.0)], [1, 1, 2, 3, 4, 4])
        for v in (1, 2, 3, 4):
            self.assertEqual(tuning.from_unit(layers, tuning.to_unit(layers, v)), v)
        pool = {"key": "pooling", "kind": "choice", "choices": ["cls", "mean"]}
        self.assertEqual(tuning.to_unit(pool, "mean"), 1.0)

    def test_space_grows_to_include_the_current_settings(self):
        base = coerce_hparams("tabular", "regression", {"lr": 0.05, "d_token": 96, "layers": 6, "weight_decay": 0.0})
        space = {i["key"]: i for i in tuning.resolve_space("tabular", "regression", None, base)}
        self.assertEqual(space["lr"]["high"], 0.05)                       # 範囲の外の現在値を含むように広げる
        self.assertIn(96, space["d_token"]["choices"])
        self.assertEqual(space["layers"]["high"], 6)
        self.assertEqual(space["weight_decay"]["low"], 1e-6)              # 対数の項目に 0 は入れられない
        first = tuning.base_params(list(space.values()), base)
        self.assertEqual((first["lr"], first["d_token"], first["layers"]), (0.05, 96, 6))
        self.assertEqual(first["weight_decay"], 0.0)                      # 0 もそのまま（基準を黙って変えない）
        self.assertEqual(tuning.to_unit(space["weight_decay"], 0.0), 0.0)  # 探索の上では範囲の下端として扱う
        self.assertEqual(TUNE["tabular"][2]["choices"], [32, 64, 128])    # 元の定義は書き換えない

    def test_edge_of_the_range(self):
        """最良の値が範囲の端にあるか。フォームの上下限と同じ端（その先を試せない）は数えない。"""
        fields = {f["key"]: f for f in HPARAMS["tabular"]}
        space = {i["key"]: i for i in tuning.resolve_space(
            "tabular", "regression", ["lr", "dropout", "d_token", "layers", "weight_decay", "loss"],
            coerce_hparams("tabular", "regression", {}))}

        def side(key, value):
            return tuning.edge_side(space[key], value, fields[key])
        self.assertEqual((side("layers", 4), side("layers", 2)), ("high", ""))       # 整数: 値そのもので比べる
        self.assertEqual(side("layers", 1), "")                                      # 層数 1 はフォームの下限
        self.assertEqual((side("d_token", 128), side("d_token", 32), side("d_token", 64)), ("high", "low", ""))
        self.assertEqual((side("lr", 3e-3), side("lr", 1e-4), side("lr", 1e-3)), ("high", "low", ""))
        self.assertEqual((side("dropout", 0.0), side("dropout", 0.4)), ("", "high"))  # Dropout 0 より下は無い
        self.assertEqual((side("weight_decay", 1e-6), side("weight_decay", 0.0)), ("low", ""))   # 0 は範囲の外
        self.assertEqual(side("loss", "mse"), "")                                    # 順序の無い選択肢に端は無い
        loops = next(i for i in tune_space("looped", "regression") if i["key"] == "loops")
        self.assertEqual(tuning.edge_side(loops, 2, {"min": 1, "max": 64}), "low")   # 2 より小さい値を試せる

    def test_ordered_choices_keep_their_order(self):
        d = {"key": "d_token", "kind": "choice", "choices": [32, 64, 128], "ordered": True}
        self.assertEqual([tuning.from_unit(d, tuning.to_unit(d, v)) for v in d["choices"]], d["choices"])
        self.assertEqual([tuning.from_unit(d, u) for u in (0.0, 0.33, 0.34, 0.66, 0.67, 1.0)],
                         [32, 32, 64, 64, 128, 128])
        self.assertLess(tuning.to_unit(d, 32), tuning.to_unit(d, 64))     # 隣の値が近くに並ぶ
        base = coerce_hparams("tabular", "regression", {"d_token": 96})
        space = {i["key"]: i for i in tuning.resolve_space("tabular", "regression", None, base)}
        self.assertEqual(space["d_token"]["choices"], [32, 64, 96, 128])  # 足した現在値も大きさの順に入る
        for fid, items in TUNE.items():                                   # 順序つきの選択肢は小さい順
            for item in items:
                if item.get("ordered"):
                    self.assertEqual(item["choices"], sorted(item["choices"]), (fid, item["key"]))

    def test_only_combinations_that_divide_are_searched(self):
        """d_model / d_token は nhead で割り切れる値だけを試す（割り切れないと学習が始まらない）。"""
        def choices(fid, keys, **hp):
            base = coerce_hparams(fid, "regression", hp)
            return {i["key"]: i.get("choices") for i in tuning.resolve_space(fid, "regression", keys, base)}
        self.assertEqual(choices("tabular", ["d_token"], nhead=8)["d_token"], [32, 64, 128])
        self.assertEqual(choices("tabular", ["d_token"], nhead=6, d_token=96)["d_token"], [96])
        self.assertNotIn("d_token", choices("tabular", ["d_token", "lr"], nhead=5, d_token=64))   # 使える値が無い
        self.assertEqual(choices("scratch", ["nhead"], d_model=100)["nhead"], [2, 4])
        self.assertEqual(choices("looped", ["d_model"], nhead=3, d_model=96)["d_model"], [96])
        both = choices("scratch", ["d_model", "nhead"], d_model=100)       # 両方を動かすときは絞らない
        self.assertEqual((both["d_model"], both["nhead"]), ([32, 64, 100, 128, 256], [2, 4, 8]))
        self.assertTrue(tuning.compatible({"d_model": 64, "nhead": 8, "d_token": 32}))
        self.assertFalse(tuning.compatible({"d_model": 100, "nhead": 8}))
        self.assertTrue(tuning.compatible({"lr": 0.1}))


class TestSampler(unittest.TestCase):
    def setUp(self):
        self.space = tuning.resolve_space("tabular", "regression", None, coerce_hparams("tabular", "regression", {}))

    def test_parzen_is_a_density_on_the_unit_interval(self):
        import random
        est = tuning._Parzen([0.1, 0.12, 0.5, 0.9])
        n = 4000
        area = sum(math.exp(est.logpdf((i + 0.5) / n)) for i in range(n)) / n
        self.assertAlmostEqual(area, 1.0, places=2)
        rng = random.Random(0)
        xs = [est.sample(rng) for _ in range(2000)]
        self.assertTrue(all(0.0 <= x <= 1.0 for x in xs))
        near = sum(1 for x in xs if abs(x - 0.11) < 0.05) / len(xs)        # 点が集まっている所からよく引く
        far = sum(1 for x in xs if abs(x - 0.3) < 0.05) / len(xs)
        self.assertGreater(near, far)
        self.assertEqual(len(tuning._Parzen([]).comps), 1)                 # 観測が無くても事前分布だけで動く

    def test_random_then_tpe_and_determinism(self):
        def run(seed):
            s = tuning.Sampler(self.space, seed=seed, n_startup=4)
            trials, how = [], []
            for _ in range(14):
                p = s.suggest(trials)
                how.append(s.last_how)
                for item in self.space:                                   # 値は必ず範囲・選択肢の中
                    if item["kind"] == "choice":
                        self.assertIn(p[item["key"]], item["choices"])
                    else:
                        self.assertTrue(item["low"] <= p[item["key"]] <= item["high"], (item["key"], p))
                trials.append({"params": p, "score": -rmse_of(p), "state": "done"})
            return trials, how
        a, how = run(3)
        b, _ = run(3)
        self.assertEqual([t["params"] for t in a], [t["params"] for t in b])        # 同じ seed なら同じ探索
        self.assertNotEqual([t["params"] for t in a], [t["params"] for t in run(4)[0]])
        self.assertEqual(how[:4], ["ランダム"] * 4)
        self.assertEqual(set(how[4:]), {"TPE"})

    def test_tpe_moves_toward_the_good_region(self):
        """良かった試行の近くを次に試す: TPE が選ぶ学習率は、最適値（1e-3）にランダムより近い。"""
        lr = next(i for i in self.space if i["key"] == "lr")
        dist_tpe, dist_rand = [], []
        for seed in range(8):
            s = tuning.Sampler(self.space, seed=seed, n_startup=8)
            trials = []
            for _ in range(8):
                p = s.random()
                trials.append({"params": p, "score": -rmse_of(p), "state": "done"})
            for _ in range(12):
                p = s.suggest(trials)
                dist_tpe.append(abs(math.log10(p["lr"]) + 3))
                dist_rand.append(abs(math.log10(s.random()["lr"]) + 3))
                trials.append({"params": p, "score": -rmse_of(p), "state": "done"})
            self.assertTrue(all(lr["low"] <= t["params"]["lr"] <= lr["high"] for t in trials))
        self.assertLess(statistics.mean(dist_tpe), statistics.mean(dist_rand) * 0.8)

    def test_does_not_use_the_global_random_state(self):
        """学習側は試行のたびに random.seed() で全体の乱数を巻き戻す。それでも毎回ちがう設定を出す。"""
        import random
        s = tuning.Sampler(self.space, seed=5, n_startup=3)
        trials, seen = [], set()
        for _ in range(10):
            random.seed(1)
            p = s.suggest(trials)
            seen.add(s.key(p))
            trials.append({"params": p, "score": -rmse_of(p), "state": "done"})
        self.assertEqual(len(seen), 10)

    def test_incompatible_combinations_are_never_suggested(self):
        space = [{"key": "d_model", "kind": "choice", "choices": [30, 64, 100], "ordered": True},
                 {"key": "nhead", "kind": "choice", "choices": [2, 4, 8], "ordered": True}]
        s = tuning.Sampler(space, seed=2, n_startup=2, valid=tuning.compatible)
        self.assertEqual(s.n_combos(), 6)                                  # 30:2 / 64:2,4,8 / 100:2,4
        trials = []
        for _ in range(6):
            self.assertFalse(s.exhausted(trials))
            p = s.suggest(trials)
            self.assertTrue(tuning.compatible(p), p)
            trials.append({"params": p, "score": float(p["d_model"]), "state": "done"})
        self.assertEqual(len({s.key(t["params"]) for t in trials}), 6)     # 6 通りを重複なく
        self.assertTrue(s.exhausted(trials))
        self.assertIsNone(tuning.Sampler(self.space).n_combos())           # 連続値があれば数えない

    def test_a_countable_space_is_searched_without_repeats(self):
        """組み合わせを数えられる空間では、最後の 1 つまで重複なしで選ぶ（同じ設定の学習に時間を使わない）。"""
        base = coerce_hparams("scratch", "regression", {})
        space = tuning.resolve_space("scratch", "regression", ["d_model", "layers", "nhead", "pooling"], base)
        for seed in range(4):
            s = tuning.Sampler(space, seed=seed, n_startup=6, valid=lambda p: tuning.compatible({**base, **p}))
            total = s.n_combos()
            self.assertEqual(total, 4 * 4 * 3 * 2)
            self.assertFalse(s.exhausted([]))
            trials, rng = [], __import__("random").Random(seed)
            for i in range(total):
                self.assertFalse(s.exhausted(trials), (seed, i))
                params = s.suggest(trials)
                self.assertNotIn(s.key(params), {s.key(t["params"]) for t in trials}, (seed, i))
                score = -rng.random()
                trials.append({"params": params, "state": "done", "score": score, "curve": [score]})
            self.assertTrue(s.exhausted(trials))
            self.assertEqual(s.untried(trials), [])
        lr = tuning.Sampler(tuning.resolve_space("scratch", "regression", ["lr"], base))
        self.assertIsNone(lr.untried([]))                                  # 連続値があれば数えない
        self.assertFalse(lr.exhausted([{"params": {"lr": 1e-3}}]))

    def test_pruned_trials_rank_after_completed_ones(self):
        s = tuning.Sampler(self.space, seed=1)
        mk = lambda score, state, n=3: {"params": s.random(), "score": score, "state": state, "curve": [0] * n}  # noqa: E731
        trials = [mk(-50, "done"), mk(-10, "pruned", 2), mk(-60, "done"), mk(-70, "done"), mk(-5, "pruned", 4)]
        good, bad = s.split(trials)
        self.assertEqual([t["score"] for t in good], [-50, -60])           # 途中までの値が良くても、良い組は完了から
        self.assertEqual([t["score"] for t in bad], [-70, -5, -10])
        only_pruned = [mk(-10, "pruned", 2), mk(-5, "pruned", 4), mk(-7, "pruned", 4)]
        self.assertEqual([t["score"] for t in s.split(only_pruned)[0]], [-5])   # 完了が無ければ、長く進んだものから

    def test_failed_trials_go_to_the_bad_group_and_no_duplicates(self):
        s = tuning.Sampler(self.space, seed=1)
        trials = [{"params": s.random(), "score": float(i), "state": "done"} for i in range(8)]
        trials.append({"params": s.random(), "score": None, "state": "failed"})
        good, bad = s.split(trials)
        self.assertEqual([t["score"] for t in good], [7.0, 6.0])           # 上位 25%（切り上げ）
        self.assertEqual(len(bad), 7)
        self.assertIn(None, [t["score"] for t in bad])
        small = [{"key": "pooling", "kind": "choice", "choices": ["cls", "mean"]},
                 {"key": "flag", "kind": "choice", "choices": [False, True]}]
        s2 = tuning.Sampler(small, seed=0, n_startup=1)
        seen = []
        for _ in range(4):                                                 # 4 通りしかない空間を重複なく回る
            p = s2.suggest(seen)
            self.assertNotIn(s2.key(p), {s2.key(t["params"]) for t in seen})
            seen.append({"params": p, "score": 1.0, "state": "done"})
        self.assertEqual(len({s2.key(t["params"]) for t in seen}), 4)


class TestPruner(unittest.TestCase):
    def test_median_rule(self):
        done = [{"state": "done", "curve": [-50, -40, -30]}, {"state": "done", "curve": [-45, -35, -25]},
                {"state": "pruned", "curve": [-80]}, {"state": "done", "curve": [-60, -50, -45]}]
        p = tuning.MedianPruner(min_peers=4)
        self.assertTrue(p.should_prune(1, -70, done))                      # 1 エポック目の中央値 −55 を下回る
        self.assertFalse(p.should_prune(1, -52, done))
        self.assertFalse(p.should_prune(2, -99, done))                     # 2 エポック目まで進んだ相手は 3 つだけ
        self.assertTrue(tuning.MedianPruner(min_peers=3).should_prune(2, -41, done))
        self.assertFalse(tuning.MedianPruner(min_peers=3).should_prune(2, -40, done))    # 中央値と同じなら続ける
        self.assertFalse(tuning.MedianPruner(min_peers=4, warmup=1).should_prune(1, -999, done))
        running = [{"state": "running", "curve": [-1]}, {"state": "failed", "curve": [-1]}] * 4
        self.assertFalse(p.should_prune(1, -999, running))                 # 実行中・失敗は比べる相手にしない

    def test_early_stopped_trials_stay_as_peers_and_small_gaps_are_kept(self):
        # 早期終了で 2 エポックで終わった試行は、その最良を 3 エポック目以降にも引き継いで相手にする
        done = [{"state": "done", "curve": [-50, -40]}, {"state": "done", "curve": [-45, -35]},
                {"state": "done", "curve": [-60, -50, -45, -44]}, {"state": "done", "curve": [-30, -20]},
                {"state": "pruned", "curve": [-90, -85]}]
        p = tuning.MedianPruner(min_peers=4)
        self.assertEqual([p.value_at(t, 4) for t in done], [-40, -35, -44, -20, None])   # 打ち切った試行は引き継がない
        self.assertTrue(p.should_prune(4, -42, done))                      # 中央値は −37.5
        self.assertFalse(p.should_prune(4, -37, done))
        # ばらつきの範囲の差では打ち切らない
        soft = tuning.MedianPruner(min_peers=4, margin=lambda median: 5.0)
        self.assertFalse(soft.should_prune(4, -42, done))
        self.assertTrue(soft.should_prune(4, -43, done))
        # 出足の遅い設定を切らない: warmup エポックまでは判断しない
        slow = tuning.MedianPruner(min_peers=4, warmup=2)
        self.assertEqual([slow.should_prune(e, -999, done) for e in (1, 2, 3)], [False, False, True])


class TestStudy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = dataio.read_table_bytes((SAMPLES / "used_cars_ja.csv").read_bytes(), "used_cars_ja.csv")

    def study(self, tune=None, hparams=None, spec=None, family="tabular", **fake):
        store = Store()
        train = FakeTrain(store, **fake)
        req = {"family": family, "spec": spec or SPEC, "hparams": dict(hparams or BASE_HP),
               "tune": {"n_trials": 20, **(tune or {})}}
        job = Job("tune", {})
        return store, train, job, req

    def test_full_study_keeps_only_the_best_run(self):
        store, train, job, req = self.study()
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual(list(store.runs), [res["run_id"]])               # 残るのは最良の run だけ
        self.assertEqual(len(store.deleted), t["n_done"] - 1)
        self.assertEqual((t["n_run"], t["n_done"] + t["n_pruned"] + t["n_failed"]), (20, 20))
        self.assertGreater(t["n_pruned"], 0)                               # 見込みの薄い試行は打ち切る
        self.assertEqual(len(train.calls), 20)
        # 試行 1 は画面の設定そのまま
        self.assertEqual({k: train.calls[0][k] for k in ("lr", "dropout", "d_token", "layers")},
                         {"lr": 1e-2, "dropout": 0.4, "d_token": 128, "layers": 4})
        self.assertEqual((t["trials"][0]["how"], t["base"]["value"]), ("現在の設定", t["trials"][0]["value"]))
        # 最良は完了した試行の中で検証指標が最小で、元の設定より良い
        done = [x for x in t["trials"] if x["state"] == "done"]
        self.assertEqual(t["best"]["value"], min(x["value"] for x in done))
        self.assertLess(t["best"]["value"], t["base"]["value"])
        self.assertEqual(res["primary_metric"]["value"], t["best"]["value"])
        self.assertEqual(res["tuning"]["best"]["n"], t["best"]["n"])
        self.assertEqual((t["metric"], t["higher_is_better"], t["stop_reason"]), ("rmse", False, "予定の試行を終了"))
        # 打ち切った試行は保存していない（run を作っていない）
        self.assertEqual(len(store.deleted) + 1, t["n_done"])
        meta = store.runs[res["run_id"]]
        self.assertEqual(meta["tuned"], {"trials": 20, "done": t["n_done"], "pruned": t["n_pruned"]})
        self.assertTrue(meta["name"].endswith("（自動調整）"))
        # エポック数は上限、早期終了は既定の我慢エポック数で各試行へ渡る。探索する値はフォームの検証を通る
        self.assertTrue(all(c["epochs"] == 8 and c["early_stopping"] == 8 for c in train.calls))
        for c in train.calls:
            self.assertEqual(coerce_hparams("tabular", "regression", c), c)
        self.assertEqual([x["how"] for x in t["trials"][:7]], ["現在の設定"] + ["ランダム"] * 6)
        self.assertIn("TPE", {x["how"] for x in t["trials"]})
        # 試行をまたいで同じキャッシュを渡す
        self.assertTrue(all(c is train.caches[0] for c in train.caches) and isinstance(train.caches[0], dict))
        # 進捗: 試行の一覧と最良、終了後のチャートは採用した run のもの
        prog = job.progress
        self.assertEqual((prog["pct"], prog["tuning"]["n_run"]), (100.0, 20))
        self.assertIn(f"試行 {t['best']['n']} を採用", prog["phase"])
        self.assertEqual((job.curves, job.step_losses), (meta["curves"], meta["step_losses"]))
        self.assertNotIn("epoch", prog)
        self.assertEqual(prog["steps"], STEPS)      # 1 エポックのステップ数は残す（損失チャートの横軸に使う）
        self.assertEqual(t["best"]["cut"], "")
        self.assertTrue(all("_steps" not in x and "_cut" not in x for x in t["trials"]))

    def test_result_is_reported_honestly(self):
        """元の設定との比較・テストデータの指標・ばらつきの目安・範囲の端を、結果に書く。"""
        store, train, job, req = self.study(hparams=dict(BASE_HP, early_stopping=0, lr=3e-3))
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        best = next(x for x in t["trials"] if x["n"] == t["best"]["n"])
        self.assertEqual(t["best"]["test"], rmse_of(best["params"]) + 2.0)             # 選んだモデルのテスト指標
        self.assertEqual(t["base"]["test"], rmse_of(t["trials"][0]["params"]) + 2.0)   # 元の設定のテスト指標
        self.assertTrue(all("test" not in x and "_test" not in x for x in t["trials"]))  # 試行ごとには出さない
        se = t["best"]["value"] / math.sqrt(2 * 104)
        self.assertAlmostEqual(t["noise"]["se"], se)
        self.assertEqual((t["noise"]["n_val"], t["noise"]["small"]), (104, False))
        done = [x for x in t["trials"] if x["state"] == "done" and x["n"] != t["best"]["n"]]
        self.assertEqual(t["noise"]["within"], sum(1 for x in done if abs(x["value"] - t["best"]["value"]) <= se))
        self.assertEqual(t["base"]["within_noise"], abs(t["base"]["value"] - t["best"]["value"]) <= se)
        # 「フォームに反映」用の値は探索が指定したもの。早期終了は試行で実際に使った 3（フォームの 0 のままだと、
        # 学習し直したときに止まる所が変わる）。学習側が書き換えた値は使わない
        self.assertEqual({k: t["hparams"][k] for k in t["best"]["params"]}, t["best"]["params"])
        self.assertEqual((t["hparams"]["early_stopping"], t["hparams"]["epochs"]), (3, 8))
        self.assertTrue(all(c["early_stopping"] == 3 for c in train.calls))
        self.assertEqual(t["hparams"]["loops_eval"], 0)                    # 保存された実効値（7）ではなく、指定した 0
        self.assertEqual((t["patience"], t["warmup"], t["prune"]), (3, 2, True))
        self.assertTrue(t["at_cap"])                                       # 上限の 8 エポックまで改善が続いた
        self.assertEqual(t["best"]["run_id"], res["run_id"])
        # 検証データが少ないときの注意と、最良が範囲の端にあるときの注意
        store, train, job, req = self.study(tune={"n_trials": 4, "params": ["layers"]}, n_val=40,
                                            hparams=dict(BASE_HP, lr=1e-3, dropout=0.1, d_token=64, layers=4))
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["noise"]["n_val"], t["noise"]["small"]), (40, True))
        self.assertEqual(t["best"]["params"]["layers"], 2)
        self.assertEqual((t["at_edge"], t["edge"]), ([], {}))
        self.assertTrue(t["at_cap"])
        self.assertEqual((t["n_run"], t["stop_reason"]), (4, "予定の試行を終了"))

    def test_edge_cap_and_noise_flags_have_both_sides(self):
        """範囲の端・エポック上限・ばらつきの注意が、出るべきときに出て、出るべきでないときに出ない。"""
        def run(objective, hparams=None, tune=None, **fake):
            store, train, job, req = self.study(tune={"n_trials": 4, "params": ["layers"], **(tune or {})},
                                                hparams=dict(BASE_HP, lr=1e-3, dropout=0.1, d_token=64, layers=2,
                                                             **(hparams or {})), objective=objective, **fake)
            res = quiet(tuning.run_study, self.table, req, job, train, store=store)
            return store.runs[res["run_id"]]["tuning"]
        # 層が多いほど良い: 最良は範囲の上端（4）。その先を試せるので注意を出す
        t = run(lambda hp: 30.0 - 4.0 * hp["layers"])
        self.assertEqual((t["best"]["params"]["layers"], t["at_edge"], t["edge"]), (4, ["layers"], {"layers": "high"}))
        # 層が少ないほど良い: 最良は 1。フォームの下限なので、範囲を広げる案内は出さない
        t = run(lambda hp: 30.0 + 4.0 * hp["layers"])
        self.assertEqual((t["best"]["params"]["layers"], t["at_edge"]), (1, []))
        # 2 エポック目が最良で、あとは悪化: 早期終了（3）で止まる。上限に達していないので注意は出さない
        t = run(lambda hp: 30.0 + 4.0 * hp["layers"], hparams={"early_stopping": 3}, peak=lambda n: 2)
        best = next(x for x in t["trials"] if x["n"] == t["best"]["n"])
        self.assertEqual((best["epochs"], best["best_epoch"], t["at_cap"]), (5, 2, False))
        # 早期終了の待ち（8）がエポック上限（8）以上でも、最良が前半なら「上限を増やせば」とは言わない
        t = run(lambda hp: 30.0 + 4.0 * hp["layers"], hparams={"early_stopping": 8}, peak=lambda n: 2)
        best = next(x for x in t["trials"] if x["n"] == t["best"]["n"])
        self.assertEqual((best["epochs"], best["best_epoch"], t["at_cap"]), (8, 2, False))
        t = run(lambda hp: 30.0 + 4.0 * hp["layers"], hparams={"early_stopping": 8}, peak=lambda n: 7)
        self.assertTrue(t["at_cap"])                                       # 最良が終盤なら出す
        # 設定による差がばらつきより小さい: 元の設定との差も、ほかの試行との差も「区別できない」
        t = run(lambda hp: 20.0 - 0.01 * hp["layers"], tune={"prune": False})
        # 最良の検証 RMSE は 20 - 0.04 + 60·e⁻⁴ = 21.06。ばらつきの目安は 21.06 / √(2 × 104) = 1.46
        self.assertAlmostEqual(t["best"]["value"], 21.059, places=3)
        self.assertAlmostEqual(t["noise"]["se"], 1.460, places=3)
        self.assertEqual((t["best"]["n"] != 1, t["base"]["within_noise"], t["noise"]["within"]), (True, True, 3))
        t = run(lambda hp: 20.0 - 5.0 * hp["layers"], tune={"prune": False})              # はっきり差がある
        self.assertEqual((t["base"]["within_noise"], t["noise"]["within"]), (False, 0))

    def test_classification_study_maximizes_and_widens_the_noise_for_rare_classes(self):
        """分類は macro-F1 が大きいほうを選ぶ。件数の少ないクラスがあれば、ばらつきを広めに見積もる。"""
        def run(classes):
            store, train, job, req = self.study(spec=SPEC_CLS, classes=classes, tune={"n_trials": 12})
            res = quiet(tuning.run_study, self.table, req, job, train, store=store)
            return res, store.runs[res["run_id"]]["tuning"]
        res, t = run([35, 35, 34])
        done = [x for x in t["trials"] if x["state"] == "done"]
        self.assertEqual((t["metric"], t["higher_is_better"]), ("f1_macro", True))
        self.assertEqual(t["best"]["value"], max(x["value"] for x in done))            # 大きいほうが最良
        self.assertGreater(t["best"]["value"], t["base"]["value"])
        self.assertGreater(t["n_pruned"], 0)                                             # 打ち切りも向きが合っている
        self.assertTrue(all(x["value"] <= t["best"]["value"] for x in t["trials"] if x["value"] is not None))
        # テストの F1 は 1 - (誤差 + 2) / 100、検証の最良は 8 エポック目の 1 - (誤差 + 60·e⁻⁴) / 100
        self.assertAlmostEqual(t["best"]["test"], t["best"]["value"] - (2.0 - 60.0 * math.exp(-4.0)) / 100.0)
        self.assertEqual(res["primary_metric"], {"name": "f1_macro", "value": t["best"]["value"], "higher_is_better": True})
        p = t["best"]["value"]
        self.assertAlmostEqual(t["noise"]["n_eff"], 104.0, delta=0.1)                    # 件数がそろっていれば行数どおり
        self.assertAlmostEqual(t["noise"]["se"], math.sqrt(p * (1 - p) / 103.98), places=4)
        self.assertEqual((t["noise"]["min_class"], t["noise"]["few_class"]), (34, False))
        self.assertEqual((t["noise"]["widened"], t["noise"]["empty_class"]), (False, 0))
        # 90 / 10 / 4 行: 3² / (1/90 + 1/10 + 1/4) = 24.9 行ぶんの情報しかない
        res, t = run([90, 10, 4])
        p = t["best"]["value"]
        self.assertAlmostEqual(t["noise"]["n_eff"], 24.9, delta=0.05)
        self.assertAlmostEqual(t["noise"]["se"], math.sqrt(p * (1 - p) / 24.923), places=4)
        self.assertEqual((t["noise"]["n_val"], t["noise"]["small"], t["noise"]["min_class"], t["noise"]["few_class"]),
                         (104, False, 4, True))
        self.assertEqual((t["noise"]["widened"], t["noise"]["empty_class"]), (True, 0))
        # どのクラスも同じく少ない（13 クラス × 8 行）: 少ないことは伝えるが、目安は広がっていない
        res, t = run([8] * 13)
        nz = t["noise"]
        self.assertAlmostEqual(nz["n_eff"], 104.0, delta=0.05)
        self.assertEqual((nz["min_class"], nz["few_class"], nz["widened"], nz["empty_class"]), (8, True, False, 0))
        # 検証データに 1 行も無いクラス: 「0 行しかないクラス」とは言わず、別に数える
        res, t = run([50, 54, 0])
        nz = t["noise"]
        self.assertEqual((nz["min_class"], nz["few_class"], nz["widened"], nz["empty_class"]), (50, False, False, 1))

    def test_trial_one_is_the_form_as_it_is(self):
        # Weight decay 0 は対数の範囲に入らないが、試行 1 はフォームの値のまま学習する
        store, train, job, req = self.study(tune={"n_trials": 4, "prune": False}, hparams=dict(BASE_HP, weight_decay=0))
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((train.calls[0]["weight_decay"], t["trials"][0]["params"]["weight_decay"]), (0.0, 0.0))
        self.assertTrue(all(1e-6 <= c["weight_decay"] <= 1e-2 for c in train.calls[1:]))
        # 割り切れない組（d_token 100 / ヘッド数 8）: ふつうの学習と同じ理由で、始める前に断る
        for params in (None, ["d_token", "nhead"], ["layers"]):
            store, train, job, req = self.study(hparams=dict(BASE_HP, d_token=100, nhead=8),
                                                tune={"params": params} if params else None)
            with self.assertRaises(PrepError) as cm:
                tuning.Study(self.table, req, train, store)
            self.assertIn("d_token(100) はヘッド数(8)で割り切れる必要があります", str(cm.exception))
            self.assertEqual(train.calls, [])

    def test_a_new_baseline_explores_new_points(self):
        """同じ設定なら同じ探索を再現し、設定を変えてやり直すと別の点を試す。"""
        def calls(hparams):
            store, train, job, req = self.study(tune={"n_trials": 5, "prune": False}, hparams=hparams)
            quiet(tuning.run_study, self.table, req, job, train, store=store)
            return [{k: c[k] for k in ("lr", "dropout", "d_token", "layers", "weight_decay")} for c in train.calls]
        first, again = calls(BASE_HP), calls(BASE_HP)
        self.assertEqual(first, again)
        other = calls(dict(BASE_HP, lr=4.4e-4, dropout=0.21))
        self.assertFalse(any(a == b for a, b in zip(first[1:], other[1:], strict=True)))

    def test_search_stops_when_every_combination_was_tried(self):
        store, train, job, req = self.study(tune={"n_trials": 30, "params": ["d_token", "nhead"], "prune": False})
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["stop_reason"]), (9, "選べる組み合わせをすべて試した"))   # 3 × 3 通り
        self.assertEqual(len({(c["d_token"], c["nhead"]) for c in train.calls}), 9)

    def test_progress_never_goes_back_and_trial_values_are_cleared(self):
        store, train, job, req = self.study(tune={"n_trials": 6, "prune": False})
        seen, stale = [], []
        update = job.update

        def spy(**kw):
            update(**kw)
            seen.append(job.progress["pct"])
            if str(job.progress.get("phase", "")).endswith("準備中"):
                stale.append(job.progress.get("epoch"))
        job.update = spy
        quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual(seen, sorted(seen))                               # 「保存中」など pct の無い更新でも戻らない
        self.assertEqual((seen[-1], set(stale)), (100.0, {None}))          # 次の試行に前の epoch を残さない
        self.assertGreaterEqual(len(stale), 6)

    def test_a_broken_trial_never_costs_the_best_model(self):
        # 最良を更新したとき、前の最良の run が消せなくても、新しい最良を保ったまま最後にもう一度消す
        store, train, job, req = self.study(tune={"n_trials": 8, "prune": False})
        store.locked.add("run001")
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual(list(store.runs), [res["run_id"]])
        self.assertIn("run001", store.deleted)
        self.assertTrue(any("削除できませんでした" in line for line in job.log_lines))

        # 途中からモデルが読めなくなった: そこで探索をやめ、それまでの最良を残す
        class ModelLoadError(Exception):
            pass

        def fail(n, hp):
            if n == 4:
                raise ModelLoadError("モデルを取得できません")
        store, train, job, req = self.study(tune={"n_trials": 10, "prune": False}, fail=fail)
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["n_done"], t["n_failed"]), (4, 3, 1))
        self.assertIn("エラーで中断", t["stop_reason"])
        self.assertEqual(list(store.runs), [res["run_id"]])

        # 探索中に最良の run を消された: 黙って別の run を結果にしない
        def wipe(n, hp):
            if n == 3:
                store.runs.clear()
                raise PrepError("この設定では学習できません")
        store, train, job, req = self.study(tune={"n_trials": 3, "prune": False}, fail=wipe)
        with self.assertRaises(PrepError) as cm:
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertIn("見つかりません", str(cm.exception))
        self.assertIsNone(job.progress["tuning"]["best"])                  # もう無いモデルを「最良」と出したままにしない

    def test_non_finite_values_fail_the_trial(self):
        """学習が発散した試行（NaN / inf）は失敗として扱い、画面にも記録にも流さない。"""
        nan = float("nan")
        store, train, job, req = self.study(tune={"n_trials": 5, "prune": False},
                                            record=lambda n, ep: {"val_loss": nan} if (n, ep) == (2, 3) else None,
                                            val_extra=lambda n: {"log_loss": float("inf")} if n == 4 else None)
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual([x["state"] for x in t["trials"]], ["done", "failed", "done", "failed", "done"])
        self.assertIn("数値になりません", t["trials"][1]["reason"])
        self.assertIn("run004", store.deleted)                             # 保存済みでも結果には使わず、消す
        self.assertEqual(list(store.runs), [res["run_id"]])
        import json
        json.dumps(job.snapshot(), allow_nan=False)                        # 進捗に NaN が混ざらない
        json.dumps(store.runs[res["run_id"]], allow_nan=False)

    def test_empty_validation_split_aborts(self):
        store, train, job, req = self.study(n_val=0)
        with self.assertRaises(tuning.StudyAbort) as cm:
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertIn("検証データが 0 行", str(cm.exception))
        self.assertEqual((len(train.calls), store.runs), (1, {}))          # 学習行での評価を結果にしない

    def test_selected_params_and_named_run(self):
        store, train, job, req = self.study(tune={"n_trials": 6, "params": ["dropout", "loss"]})
        req["name"] = "価格モデル v2"
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        meta = store.runs[res["run_id"]]
        self.assertEqual([s["key"] for s in meta["tuning"]["space"]], ["dropout", "loss"])
        self.assertEqual({c["lr"] for c in train.calls}, {1e-2})           # 選ばなかった項目はフォームの値のまま
        self.assertGreater(len({c["dropout"] for c in train.calls}), 3)
        self.assertEqual(meta["name"], "FT → 価格")                        # 名前を付けた実行には何も足さない

    def test_failures_are_skipped_and_too_many_stop_the_search(self):
        def fail_some(n, hp):
            if n in (2, 4):
                raise PrepError("損失が発散しました")
        store, train, job, req = self.study(tune={"n_trials": 8, "prune": False}, fail=fail_some)
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["n_failed"], t["n_done"]), (8, 2, 6))
        self.assertIn("発散", t["trials"][1]["reason"])
        self.assertIsNone(t["trials"][1]["value"])

        def fail_later(n, hp):
            if n >= 2:
                raise ValueError("out of memory")
        store, train, job, req = self.study(tune={"n_trials": 10}, fail=fail_later)
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["n_failed"], t["best"]["n"]), (4, 3, 1))    # 3 回続けて失敗したらやめ、最良は残す
        self.assertIn("続けて失敗", t["stop_reason"])

        def fail_all(n, hp):
            raise PrepError("テキスト列が必要です")
        store, train, job, req = self.study(tune={"n_trials": 10}, fail=fail_all)
        with self.assertRaises(PrepError) as cm:
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertIn("テキスト列が必要です", str(cm.exception))
        self.assertEqual(len(train.calls), 3)
        self.assertEqual(store.runs, {})

    def test_model_load_error_aborts_at_once(self):
        class ModelLoadError(Exception):
            pass

        def fail(n, hp):
            raise ModelLoadError("モデルを取得できません")
        store, train, job, req = self.study(fail=fail)
        with self.assertRaises(ModelLoadError):
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual(len(train.calls), 1)
        shown = job.progress["tuning"]                                     # 画面の一覧も「失敗」で終わる
        self.assertEqual(([x["state"] for x in shown["trials"]], shown["n_failed"], shown["best"]), (["failed"], 1, None))

    def test_leftover_runs_are_swept_when_nothing_could_be_kept(self):
        """使えない run の削除に一度失敗しても、モデルを残せずに終わるときにもう一度消す。"""
        store, train, job, req = self.study(tune={"n_trials": 2, "prune": False},
                                            val_extra=lambda n: {"log_loss": float("inf")})
        store.locked = {"run001"}
        with self.assertRaises(PrepError) as cm:
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertIn("完了した試行がありません", str(cm.exception))
        self.assertEqual((store.runs, sorted(store.deleted)), ({}, ["run001", "run002"]))
        self.assertEqual([x["state"] for x in job.progress["tuning"]["trials"]], ["failed", "failed"])

    def test_cancel_discards_everything(self):
        store, train, job, req = self.study(tune={"n_trials": 10, "prune": False})
        train.on_epoch = lambda n, ep: job._cancel.set() if (n, ep) == (3, 2) else None
        with self.assertRaises(JobCancelled):
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual(store.runs, {})                                   # 中止したら途中の最良も残さない
        self.assertEqual(len(train.calls), 3)
        shown = job.progress["tuning"]                # 画面の一覧: 「実行中」「★ 最良」を残さない
        self.assertEqual(([x["state"] for x in shown["trials"]], shown["best"]), (["done", "done", "cancelled"], None))
        self.assertIn("結果は残していません", job.progress["phase"])

    def test_cancel_that_arrives_while_the_last_trial_is_saved(self):
        """最後の試行の保存中（中止を確かめる最後の機会より後）に届いた中止でも、結果を残さない。"""
        store, train, job, req = self.study(tune={"n_trials": 3, "prune": False})
        train.on_done = lambda n: job._cancel.set() if n == 3 else None
        with self.assertRaises(JobCancelled):
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual((store.runs, len(train.calls)), ({}, 3))
        self.assertIsNone(job.progress["tuning"]["best"])

    def test_cancel_that_arrives_while_the_result_is_written(self):
        """探索の記録を書いている最中の中止: モデルを消し、「完了」を画面にもログにも出さない。"""
        store, train, job, req = self.study(tune={"n_trials": 3, "prune": False})
        save = store.save_meta

        def save_meta(run_id, meta):
            save(run_id, meta)
            if "tuning" in meta:                                           # 最良のモデルに探索の記録を書いた直後
                job._cancel.set()
        store.save_meta = save_meta
        with self.assertRaises(JobCancelled):
            quiet(tuning.run_study, self.table, req, job, train, store=store)
        self.assertEqual(store.runs, {})
        self.assertLess(job.progress["pct"], 100.0)
        self.assertIn("中止しました", job.progress["phase"])
        self.assertIsNone(job.progress["tuning"]["best"])
        self.assertFalse([line for line in job.log_lines if "自動チューニング完了" in line])

    def test_finish_now_keeps_the_best_so_far(self):
        store, train, job, req = self.study(tune={"n_trials": 30, "prune": False})
        train.on_epoch = lambda n, ep: job._finish.set() if (n, ep) == (4, 2) else None
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["n_done"], t["stop_reason"]), (4, 3, "ここまでの最良で確定"))
        self.assertEqual(t["trials"][3]["state"], "pruned")                # 実行中だった試行はすぐやめる
        self.assertEqual(list(store.runs), [res["run_id"]])
        self.assertEqual(t["best"]["cut"], "")                             # 残したモデルは最後まで学習したもの
        # 残せるモデルがまだ無いうちの確定: 最初の試行をそのエポックで切り上げて、それを結果にする
        store, train, job, req = self.study(tune={"n_trials": 30})
        train.on_epoch = lambda n, ep: job._finish.set() if (n, ep) == (1, 3) else None
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertEqual((t["n_run"], t["n_done"], t["best"]["n"], t["trials"][0]["epochs"]), (1, 1, 1, 3))
        # 途中で切り上げたモデルだと分かるようにする（エポック上限の注意は出さない）
        self.assertEqual((t["best"]["cut"], t["trials"][0]["cut"], t["at_cap"]), ("ここまでの最良で確定",) * 2 + (False,))
        self.assertIn("3 エポックで切り上げ", t["trials"][0]["reason"])

    def test_time_limit(self):
        store, train, job, req = self.study(tune={"n_trials": 50, "time_limit_min": 0.004}, sleep=0.02)
        t0 = time.time()
        res = quiet(tuning.run_study, self.table, req, job, train, store=store)
        t = store.runs[res["run_id"]]["tuning"]
        self.assertLess(time.time() - t0, 5.0)
        self.assertEqual(t["stop_reason"], "時間の上限")
        self.assertLess(t["n_run"], 50)
        self.assertGreaterEqual(t["n_done"], 1)                            # 時間切れでも最初の試行は結果にする
        self.assertEqual(t["time_limit_sec"], 0.24)

    def test_rejects_what_cannot_be_tuned(self):
        store, train, job, req = self.study(spec=dict(SPEC, split={"val": 0.0, "test": 0.2, "seed": 1}))
        with self.assertRaises(PrepError) as cm:
            tuning.run_study(self.table, req, job, train, store=store)
        self.assertIn("検証データ", str(cm.exception))
        store, train, job, req = self.study(family="baseline")
        with self.assertRaises(PrepError):
            tuning.run_study(self.table, req, job, train, store=store)
        store, train, job, req = self.study(tune={"params": ["class_weight"]})    # 回帰に無い項目だけ
        with self.assertRaises(PrepError) as cm:
            tuning.run_study(self.table, req, job, train, store=store)
        self.assertIn("調整する項目", str(cm.exception))
        self.assertEqual(train.calls, [])

    def test_settings_are_clamped(self):
        self.assertEqual(tuning.tune_settings({})["n_trials"], 15)
        s = tuning.tune_settings({"tune": {"n_trials": "9999", "time_limit_min": -5, "params": ["lr", 3], "prune": False}})
        self.assertEqual((s["n_trials"], s["time_limit_sec"], s["params"], s["prune"]), (200, 0.0, ["lr", "3"], False))
        s = tuning.tune_settings({"tune": {"n_trials": 1, "time_limit_min": "abc", "params": "lr"}})
        self.assertEqual((s["n_trials"], s["time_limit_sec"], s["params"], s["prune"]), (2, 0.0, None, True))
        self.assertEqual(tuning.tune_settings({"tune": {"n_trials": float("nan")}})["n_trials"], 15)


class TestJobHooks(unittest.TestCase):
    def test_reset_show_and_finish(self):
        job = Job("tune", {})
        job.epoch_done({"epoch": 1})
        for i in range(5):
            job.step_loss(i, 1.0)
        job.update(epoch=1, loss=0.5, pct=10.0)
        job.reset_curves()
        self.assertEqual((job.curves, job.step_losses, job._step_every), ([], [], 1))
        job.show_run([{"epoch": 2}], [[1, 0.1]])
        self.assertEqual((job.curves, job.step_losses), ([{"epoch": 2}], [[1, 0.1]]))
        self.assertEqual(job.progress, {"pct": 10.0, "phase": "待機中"})
        self.assertFalse(job.finish_requested)
        jm = JobManager()
        self.assertFalse(jm.finish("nope"))
        done = quiet(jm.start, "train", {}, lambda j: {"ok": True})        # 学習ジョブには「確定」は無い
        self.assertFalse(jm.finish(done.id))
        for _ in range(200):
            if done.status == "done":
                break
            time.sleep(0.01)
        go = __import__("threading").Event()
        tune = quiet(jm.start, "tune", {}, lambda j: go.wait(10))
        try:
            self.assertTrue(quiet(jm.finish, tune.id))
            self.assertTrue(quiet(jm.cancel, tune.id))
            self.assertFalse(jm.finish(tune.id))                            # 中止が先に届いていたら、確定は受け付けない
        finally:
            go.set()


if __name__ == "__main__":
    unittest.main()

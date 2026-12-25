"""torch 系ファミリーの学習・保存・予測テスト。torch が無ければ skip。

HF Hub には接続しない: hf / sbert はテスト内で作る極小 BERT（ランダム初期化）をローカルパスで使う。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
_TMP = tempfile.mkdtemp(prefix="tensorium-engine-")
os.environ["TENSORIUM_DATA_DIR"] = _TMP
os.environ["TENSORIUM_CONFIG_FILE"] = str(Path(_TMP) / "config.json")
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_VERBOSITY"] = "error"

try:
    import torch  # noqa: F401
    HAVE_TORCH = True
except ImportError:
    HAVE_TORCH = False
try:
    import transformers  # noqa: F401
    HAVE_TF = True
except ImportError:
    HAVE_TF = False

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tiny_models import make_tiny_bert  # noqa: E402

from tcore import dataio  # noqa: E402
from tcore.jobs import Job, JobCancelled  # noqa: E402

SAMPLES = ROOT / "sample_data"
SPEC_CLS = {"target": "評価", "task": "classification",
            "roles": {"レビュー本文": "text", "カテゴリ": "categorical", "商品": "ignore", "価格": "numeric", "購入回数": "numeric"},
            "split": {"val": 0.2, "test": 0.1, "seed": 1}}
SPEC_REG = {"target": "価格_万円", "task": "regression",
            "roles": {"車両説明": "text", "メーカー": "categorical", "年式": "numeric", "走行距離_万km": "numeric",
                      "排気量_cc": "numeric", "色": "categorical", "車検": "categorical"},
            "split": {"val": 0.2, "test": 0.1, "seed": 1}}


def load(name):
    return dataio.read_table_bytes((SAMPLES / name).read_bytes(), name)


@unittest.skipUnless(HAVE_TORCH, "torch が無いため skip")
class TestTorchFamilies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.reviews = load("reviews_ja.csv")
        cls.cars = load("used_cars_ja.csv")
        cls.tmp = Path(tempfile.mkdtemp(prefix="tensorium-tiny-"))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)
        shutil.rmtree(_TMP, ignore_errors=True)

    def _train(self, table, req):
        from tcore.engine.pipeline import train_run
        job = Job("train", req)
        res = train_run(table, req, job)
        self.assertIn("run_id", res)
        return res, job

    def _roundtrip(self, run_id, table, n=5):
        from tcore.engine.predictor import Predictor
        p = Predictor(run_id)
        small = {"name": "x", "columns": table["columns"], "rows": table["rows"][:n], "n_rows": n}
        out = p.predict_table(small)
        self.assertEqual(len(out["predictions"]), n)
        return p, out

    def test_scratch_classification_learns(self):
        req = {"family": "scratch", "spec": SPEC_CLS,
               "hparams": {"epochs": 8, "batch_size": 32, "lr": 1e-3, "d_model": 64, "nhead": 4, "layers": 2, "ff_dim": 128,
                           "early_stopping": 0}}
        res, job = self._train(self.reviews, req)
        m = res["metrics"]["val"]
        self.assertGreater(m["accuracy"], 0.6, "文字 Transformer がテンプレ文を学習できていない")
        self.assertEqual(len(job.curves), 8)
        self.assertTrue(job.step_losses)
        p, out = self._roundtrip(res["run_id"], self.reviews)
        self.assertIn(out["predictions"][0]["pred"], p.classes)
        self.assertEqual(len(out["actual"]), 5)

    def test_looped_text_classification(self):
        req = {"family": "looped", "spec": SPEC_CLS,
               "hparams": {"epochs": 6, "batch_size": 32, "lr": 1e-3, "d_model": 64, "nhead": 4, "ff_dim": 128,
                           "loops": 3, "loops_min": 1, "core_layers": 1, "prelude_layers": 1, "coda_layers": 1,
                           "state_init": "noise", "backprop_loops": 2, "early_stopping": 0}}
        res, job = self._train(self.reviews, req)
        self.assertGreater(res["metrics"]["val"]["accuracy"], 0.6)
        from tcore.runs import load_meta
        meta = load_meta(res["run_id"])
        self.assertEqual(meta["loops_train"], 3)
        self.assertEqual(len(meta["loop_curve"]), 8)                       # max(2*loops, 8)
        self.assertEqual([c["loops"] for c in meta["loop_curve"]], list(range(1, 9)))
        self.assertTrue(1 <= meta["loops_selected"] <= 8)
        self.assertEqual(meta["hparams"]["loops_eval"], meta["loops_selected"])
        self.assertTrue(any("ループ回数 → 検証指標" in line for line in job.log_lines))
        # 予測: 既定はと選択されたループ回数、上書きも可能
        p, out = self._roundtrip(res["run_id"], self.reviews)
        self.assertTrue(p.looped)
        self.assertEqual(out["loops"], meta["loops_selected"])
        out1 = p.predict_table({"name": "x", "columns": self.reviews["columns"], "rows": self.reviews["rows"][:5], "n_rows": 5}, loops=1)
        self.assertEqual(out1["loops"], 1)
        self.assertEqual(len(out1["predictions"]), 5)
        # 指定したループ回数は自動選択されない
        req2 = dict(req, hparams=dict(req["hparams"], epochs=1, loops_eval=5))
        res2, _ = self._train(self.reviews, req2)
        self.assertEqual(load_meta(res2["run_id"])["loops_selected"], 5)

    def test_looped_core_mechanics(self):
        import torch

        from tcore.engine.looped import LoopedCore
        core = LoopedCore(16, 4, 32, 0.0, prelude_layers=1, core_layers=1, coda_layers=0, loops=5, loops_min=2,
                          backprop_loops=2, injection="concat", state_init="noise", noise_std=0.1)
        x = torch.randn(2, 7, 16)
        core.train()
        seen = {core.sample_train_loops() for _ in range(200)}
        self.assertEqual(seen, {2, 3, 4, 5})
        y = core(x)
        self.assertEqual(tuple(y.shape), (2, 7, 16))
        y.sum().backward()                                                  # truncated backprop でも勾配が流れる
        self.assertIsNotNone(core.core.layers[0].linear1.weight.grad)
        core.eval()
        core.set_loops(3)
        y3 = core(x)
        self.assertEqual(core.last_loops, 3)
        y9 = core(x, loops=9)
        self.assertEqual(core.last_loops, 9)
        self.assertFalse(torch.allclose(y3, y9))
        self.assertTrue(torch.allclose(core(x, loops=3), y3))               # 推論は決定的
        with self.assertRaises(ValueError):
            LoopedCore(15, 4, 32, 0.0, prelude_layers=1, core_layers=1, coda_layers=1, loops=2)
        add = LoopedCore(16, 4, 32, 0.0, prelude_layers=0, core_layers=1, coda_layers=0, loops=2, injection="add")
        self.assertIsNone(add.adapter)
        self.assertEqual(tuple(add(x).shape), (2, 7, 16))

    def test_tabular_looped_regression(self):
        req = {"family": "tabular", "spec": SPEC_REG,
               "hparams": {"epochs": 20, "batch_size": 64, "lr": 2e-3, "layers": 1, "loops": 3, "loops_min": 1,
                           "early_stopping": 0}}
        res, _ = self._train(self.cars, req)
        self.assertGreater(res["metrics"]["val"]["r2"], 0.3)
        from tcore.runs import load_meta
        meta = load_meta(res["run_id"])
        self.assertEqual(meta["loops_train"], 3)
        self.assertTrue(meta["loop_curve"])
        p, out = self._roundtrip(res["run_id"], self.cars)
        self.assertTrue(p.looped)
        self.assertEqual(out["loops"], meta["loops_selected"])

    def test_tabular_regression(self):
        req = {"family": "tabular", "spec": SPEC_REG, "hparams": {"epochs": 25, "batch_size": 64, "lr": 2e-3, "early_stopping": 0}}
        res, _ = self._train(self.cars, req)
        m = res["metrics"]["val"]
        self.assertGreater(m["r2"], 0.3)
        p, out = self._roundtrip(res["run_id"], self.cars)
        self.assertIsInstance(out["predictions"][0]["pred"], float)

    def test_early_stopping_and_cancel(self):
        req = {"family": "scratch", "spec": SPEC_CLS,
               "hparams": {"epochs": 30, "batch_size": 64, "lr": 1e-3, "d_model": 16, "nhead": 2, "layers": 1, "ff_dim": 32,
                           "early_stopping": 1}}
        res, job = self._train(self.reviews, req)
        self.assertLess(len(job.curves), 30)
        # 中止
        from tcore.engine.pipeline import train_run
        job2 = Job("train", req)
        job2._cancel.set()
        with self.assertRaises(JobCancelled):
            train_run(self.reviews, req, job2)

    def test_bad_hparams_message(self):
        from tcore.engine.pipeline import train_run
        from tcore.prep import PrepError
        req = {"family": "scratch", "spec": SPEC_CLS, "hparams": {"epochs": 1, "d_model": 30, "nhead": 4}}
        with self.assertRaises(PrepError):
            train_run(self.reviews, req, Job("t", req))

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_hf_finetune_local_model(self):
        path = make_tiny_bert(self.tmp / "tiny", [r[0] for r in self.reviews["rows"]])
        req = {"family": "hf", "model": path, "spec": SPEC_CLS,
               "hparams": {"epochs": 1, "batch_size": 32, "lr": 1e-3, "max_len": 48, "early_stopping": 0, "head_hidden": "16"}}
        res, job = self._train(self.reviews, req)
        self.assertIn("accuracy", res["metrics"]["val"])
        from tcore.runs import run_dir
        d = run_dir(res["run_id"])
        self.assertTrue((d / "encoder" / "config.json").exists())
        self.assertTrue((d / "head.pt").exists())
        p, out = self._roundtrip(res["run_id"], self.reviews)
        self.assertAlmostEqual(sum(out["predictions"][0]["probs"]), 1.0, places=4)

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_sbert_head_regression(self):
        path = make_tiny_bert(self.tmp / "tiny2", [r[0] for r in self.cars["rows"]])
        req = {"family": "sbert", "model": path, "spec": SPEC_REG,
               "hparams": {"epochs": 15, "batch_size": 64, "lr": 2e-3, "max_len": 48, "early_stopping": 0, "head_hidden": "32"}}
        res, job = self._train(self.cars, req)
        self.assertGreater(res["metrics"]["val"]["r2"], 0.2)      # 表形式特徴の融合だけでも学習できる
        p, out = self._roundtrip(res["run_id"], self.cars)
        self.assertEqual(len(out["predictions"]), 5)

    # ---- Looped × 事前学習モデル（looped_hf）

    @staticmethod
    def _tiny_cfg(kind: str = "bert", layers: int = 6):
        from transformers import AlbertConfig, BertConfig, ModernBertConfig
        kw = {"vocab_size": 60, "hidden_size": 32, "num_hidden_layers": layers, "num_attention_heads": 2,
              "intermediate_size": 64, "max_position_embeddings": 64}
        if kind == "albert":
            return AlbertConfig(embedding_size=16, **kw)
        if kind == "modernbert":
            return ModernBertConfig(global_attn_every_n_layers=3, local_attention=8, pad_token_id=0, bos_token_id=1,
                                    eos_token_id=2, cls_token_id=1, sep_token_id=2, **kw)
        return BertConfig(**kw)

    @staticmethod
    def _tiny_batch():
        import torch
        g = torch.Generator().manual_seed(0)
        ids = torch.randint(3, 60, (3, 10), generator=g)
        mask = torch.ones(3, 10, dtype=torch.long)
        mask[1, 7:] = 0
        mask[2, 4:] = 0
        return {"input_ids": ids * mask, "attention_mask": mask}

    def test_looped_hf_partition_and_indices(self):
        from tcore.engine.looped_hf import layout_partition, plan_partition, stepwise_indices
        # 構成プリセット: 深くする = 全層を 3 等分、軽くする = 両端 N/6 層 + 2 層以上のコア
        deepen = {12: (4, 4, 4), 6: (2, 2, 2), 24: (8, 8, 8), 22: (7, 8, 7), 5: (1, 3, 1), 4: (1, 2, 1), 3: (1, 1, 1),
                  2: (0, 2, 0), 1: (0, 1, 0)}
        compress = {12: (2, 2, 2), 6: (1, 2, 1), 24: (4, 4, 4), 22: (3, 3, 3), 4: (0, 2, 0), 2: (0, 2, 0), 1: (0, 1, 0)}
        for n, want in deepen.items():
            self.assertEqual(layout_partition(n, "deepen"), want, n)
            self.assertEqual(sum(want), n)                                 # 全層を残す
        for n, want in compress.items():
            self.assertEqual(layout_partition(n, "compress"), want, n)
        self.assertEqual(layout_partition(12, "custom", 3, 2, 1), (3, 2, 1))
        self.assertEqual(plan_partition(12, 2, 2, 2), (2, 2, 2))
        self.assertEqual(plan_partition(6, 2, 2, 2), (2, 2, 2))
        self.assertEqual(plan_partition(4, 2, 2, 2), (1, 2, 1))            # 入り切らない分は coda → prelude の順に減らす
        self.assertEqual(plan_partition(2, 2, 2, 2), (0, 2, 0))
        self.assertEqual(plan_partition(1, 2, 2, 2), (0, 1, 0))            # 1 層のモデルでもコアは 1 層
        self.assertEqual(plan_partition(12, 0, 99, 0), (0, 12, 0))
        self.assertEqual(stepwise_indices(8, 2), [3, 7])
        self.assertEqual(stepwise_indices(8, 4), [1, 3, 5, 7])
        self.assertEqual(stepwise_indices(8, 3), [2, 4, 7])
        self.assertEqual(stepwise_indices(5, 5), [0, 1, 2, 3, 4])
        for m in range(1, 25):                                             # 常に範囲内・狭義単調増加・末尾の層を含む
            for k in range(1, m + 1):
                idx = stepwise_indices(m, k)
                self.assertEqual(idx[-1], m - 1)
                self.assertTrue(all(0 <= a < b for a, b in zip(idx, idx[1:], strict=False)) and idx[0] >= 0, (m, k, idx))

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_identity_and_loops(self):
        """全層を使って 1 ループなら元のモデルと同じ出力。ループ回数で出力が変わり、復元しても一致する。"""
        import copy

        import torch
        from transformers import AutoModel

        from tcore.engine.looped_hf import LoopedHFEncoder, apply_looping, restore_kwargs
        batch = self._tiny_batch()
        for kind, modes in (("bert", ("block", "sequence")), ("modernbert", (None,))):
            torch.manual_seed(0)
            cfg = self._tiny_cfg(kind)
            base = AutoModel.from_config(cfg).eval()
            with torch.no_grad():
                ref = base(**batch).last_hidden_state[:, 0]
            for mode in modes:
                m = copy.deepcopy(base)
                ctrl, info = apply_looping(m, 2, 2, 2, loops=1, core_init="contiguous", mode=mode)
                self.assertEqual((info["prelude"], info["core"], info["coda"], info["unique_layers"]), (2, 2, 2, 6))
                self.assertEqual(info["core_src"], [2, 3])
                if kind == "modernbert":
                    # エンコーダが層ごとの属性を見る版（transformers 5 系）では sequence に自動で切り替わる
                    self.assertIn(info["mode"], ("block", "sequence"))
                else:
                    self.assertEqual(info["mode"], mode)
                enc = LoopedHFEncoder(m, ctrl, info).eval()
                with torch.no_grad():
                    self.assertTrue(torch.allclose(enc(batch), ref, atol=1e-5), f"{kind}/{mode}: 1 ループで元と一致しない")
                    out3 = enc({**batch, "loops": 3})
                self.assertEqual(ctrl.last_loops, 3)
                self.assertFalse(torch.allclose(out3, ref, atol=1e-4))
                self.assertIsNone(ctrl.override)                         # 上書きは 1 回の呼び出しだけ
                enc.set_loops(2)
                with torch.no_grad():
                    out2 = enc(batch)
                # 設定ファイルだけから骨組みを作り直し、state_dict を読み込めば同じ出力
                m2 = AutoModel.from_config(cfg)
                c2, i2 = apply_looping(m2, **restore_kwargs(info, {"loops_eval": 2}))
                enc2 = LoopedHFEncoder(m2, c2, i2).eval()
                enc2.load_state_dict(enc.state_dict())
                with torch.no_grad():
                    self.assertTrue(torch.allclose(enc2(batch), out2, atol=1e-6), f"{kind}/{mode}: 復元後に出力が変わる")
                self.assertEqual(i2["mode"], info["mode"])
        # sequence モードの重みキーは元のモデルと同じ形式（層番号が詰まるだけ）
        m = AutoModel.from_config(self._tiny_cfg("bert"))
        ctrl, info = apply_looping(m, 1, 2, 1, mode="sequence")
        idx = {int(k.split(".")[2]) for k in m.state_dict() if k.startswith("encoder.layer.")}
        self.assertEqual(idx, {0, 1, 2, 3})

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_architectures(self):
        """README に「確認済み」と書いたアーキテクチャ: 全層 1 ループで元と一致し、保存した重みを骨組みから復元できる。

        入っている transformers に無いもの・torch と合わず読み込めないものは飛ばす。非対応と書いたものは断ること。
        """
        import copy

        import torch
        import transformers as T
        from transformers import AutoModel

        from tcore.engine.looped_hf import (
            LoopedHFEncoder,
            LoopError,
            apply_looping,
            canonical_state,
            localize_state,
            restore_kwargs,
        )
        kw = {"vocab_size": 60, "hidden_size": 32, "num_hidden_layers": 6, "num_attention_heads": 2,
              "intermediate_size": 64, "max_position_embeddings": 64}
        rel = {"relative_attention": True, "pos_att_type": ["p2c", "c2p"]}
        tok = {"pad_token_id": 0, "bos_token_id": 1, "eos_token_id": 2}
        specs = {
            "BertConfig": kw, "RobertaConfig": {**kw, "pad_token_id": 1}, "XLMRobertaConfig": {**kw, "pad_token_id": 1},
            "ElectraConfig": {**kw, "embedding_size": 32}, "MPNetConfig": {**kw, "pad_token_id": 1},
            "DebertaV2Config": {**kw, **rel, "position_buckets": 16, "norm_rel_ebd": "layer_norm", "share_att_key": True},
            "DebertaConfig": {**kw, **rel, "max_relative_positions": 16},
            "DistilBertConfig": {"vocab_size": 60, "dim": 32, "n_layers": 6, "n_heads": 2, "hidden_dim": 64,
                                 "max_position_embeddings": 64},
            "LukeConfig": {**kw, "entity_vocab_size": 10, "entity_emb_size": 16, "pad_token_id": 1},
            "MobileBertConfig": {**kw, "embedding_size": 16, "intra_bottleneck_size": 16},
            "ConvBertConfig": {**kw, "embedding_size": 32}, "RoFormerConfig": {**kw, "embedding_size": 32},
            "ModernBertConfig": {**kw, **tok, "global_attn_every_n_layers": 3, "local_attention": 8,
                                 "cls_token_id": 1, "sep_token_id": 2},
            "EuroBertConfig": {**kw, **tok}, "NomicBertConfig": kw,
            "LongformerConfig": {**kw, "attention_window": [4] * 6, "pad_token_id": 1},
        }
        batch = self._tiny_batch()

        def build(name, args):
            cls = getattr(T, name, None)
            if cls is None:
                return None
            try:
                torch.manual_seed(0)
                return AutoModel.from_config(cls(**args)).eval()
            except (AttributeError, ImportError, ValueError):
                return None

        tested = []
        for name, args in specs.items():
            base = build(name, args)
            if base is None:
                continue
            with self.subTest(arch=name), torch.no_grad():
                ref = base(**batch).last_hidden_state[:, 0]
                for layout in ("deepen", "compress"):
                    m = copy.deepcopy(base)
                    ctrl, info = apply_looping(m, layout=layout, loops=1 if layout == "deepen" else 0)
                    enc = LoopedHFEncoder(m, ctrl, info).eval()
                    out = enc(batch)
                    if layout == "deepen":
                        self.assertTrue(torch.allclose(out, ref, atol=1e-5), "1 ループで元のモデルと一致しない")
                    else:
                        self.assertEqual((info["unique_layers"], ctrl.loops), (4, 2))
                    m2 = build(name, args)
                    c2, i2 = apply_looping(m2, **restore_kwargs({**info, "state_layout": "canonical"},
                                                                {"loops_eval": ctrl.loops_eval}))
                    enc2 = LoopedHFEncoder(m2, c2, i2).eval()
                    enc2.load_state_dict(localize_state(canonical_state(enc.state_dict(), info, "model."), i2, "model."))
                    self.assertTrue(torch.allclose(enc2(batch), out, atol=1e-6), "復元後に出力が変わる")
            tested.append(name)
        self.assertGreaterEqual(len(tested), 8, tested)
        refused = {
            "XLMConfig": {"vocab_size": 60, "emb_dim": 32, "n_layers": 4, "n_heads": 2, "max_position_embeddings": 64},
            "GPT2Config": {"vocab_size": 60, "n_embd": 32, "n_layer": 4, "n_head": 2, "n_positions": 64},
            "SqueezeBertConfig": {**kw, "embedding_size": 32, "q_groups": 1, "k_groups": 1, "v_groups": 1,
                                  "post_attention_groups": 1, "intermediate_groups": 1, "output_groups": 1},
        }
        for name, args in refused.items():
            base = build(name, args)
            if base is None:
                continue
            with self.subTest(refused=name), self.assertRaises(LoopError):
                apply_looping(base, layout="deepen")

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_saved_weights_do_not_depend_on_mode(self):
        """保存する重みは差し替え方に依らない並び。block で学習した重みを sequence で（その逆も）読み込める。

        transformers の版が変わると使える差し替え方が変わるモデルがあるため（ModernBERT は 4 系 block / 5 系 sequence）。
        """
        import torch
        from transformers import AutoModel

        from tcore.engine.looped_hf import (
            LoopedHFEncoder,
            apply_looping,
            canonical_state,
            localize_state,
            restore_kwargs,
        )
        batch = self._tiny_batch()
        cfg = self._tiny_cfg("bert")
        for src_mode, dst_mode in (("block", "sequence"), ("sequence", "block")):
            torch.manual_seed(3)
            m = AutoModel.from_config(cfg)
            ctrl, info = apply_looping(m, 1, 2, 2, loops=3, core_init="average", injection="gate", mode=src_mode)
            enc = LoopedHFEncoder(m, ctrl, info).eval()
            with torch.no_grad():
                ctrl.inj_gate.fill_(0.3)
                want = enc(batch)
            saved = canonical_state(enc.state_dict(), info, "model.")
            layer_keys = [k for k in saved if k.startswith("model.encoder.layer.")]
            self.assertEqual({int(k.split(".")[3]) for k in layer_keys}, {0, 1, 2, 3, 4})   # prelude 1 + コア 2 + coda 2
            self.assertFalse(any(".layers." in k for k in layer_keys))
            self.assertEqual(len(saved), len(enc.state_dict()))
            # 保存時と違う方式で組み込んだモデルに読み込む
            m2 = AutoModel.from_config(cfg)
            kw = restore_kwargs({**info, "state_layout": "canonical"}, {"loops_eval": 3})
            self.assertEqual((kw["mode"], kw["prefer"]), (None, src_mode))
            c2, i2 = apply_looping(m2, **{**kw, "mode": dst_mode})
            enc2 = LoopedHFEncoder(m2, c2, i2).eval()
            enc2.load_state_dict(localize_state(saved, i2, "model."))
            with torch.no_grad():
                self.assertTrue(torch.allclose(enc2(batch), want, atol=1e-6), f"{src_mode} → {dst_mode}")
        # 古い保存形式（並びが方式ごと）は保存時の方式に固定して読む
        self.assertEqual(restore_kwargs(info, {})["mode"], "sequence")

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_core_init_and_training_controls(self):
        import torch
        from transformers import AutoModel

        from tcore.engine.looped_hf import LoopedHFEncoder, LoopError, apply_looping, find_layer_list
        batch = self._tiny_batch()
        w = torch.linspace(-1, 1, 32)
        cfg = self._tiny_cfg("bert")
        # 自動のループ回数 = 元と同じ深さ（中間 4 層 / コア 2 層 = 2 回）。stepwise は各区間の最後の層
        torch.manual_seed(1)
        m = AutoModel.from_config(cfg)
        ctrl, info = apply_looping(m, 1, 2, 1, core_init="stepwise")
        self.assertEqual((info["natural_loops"], ctrl.loops, info["core_src"]), (2, 2, [2, 4]))
        self.assertEqual(LoopedHFEncoder(m, ctrl, info).depth(), 6)
        ctrl, info = apply_looping(AutoModel.from_config(cfg), 1, 2, 1, core_init="late")
        self.assertEqual(info["core_src"], [3, 4])                         # coda の直前の 2 層
        # 構成プリセット: 深くする = 全層を残す（自動のループ回数は 2）、軽くする = 中間 4 層を 2 層 × 2 ループに
        ctrl, info = apply_looping(AutoModel.from_config(cfg), layout="deepen")
        self.assertEqual((info["prelude"], info["core"], info["coda"], info["unique_layers"]), (2, 2, 2, 6))
        self.assertEqual((info["natural_loops"], ctrl.loops, info["core_init"]), (1, 2, "kept"))
        ctrl, info = apply_looping(AutoModel.from_config(cfg), layout="compress")
        self.assertEqual((info["prelude"], info["core"], info["coda"], info["unique_layers"]), (1, 2, 1, 4))
        self.assertEqual((info["natural_loops"], ctrl.loops, info["core_src"]), (2, 2, [2, 4]))
        ctrl, info = apply_looping(AutoModel.from_config(cfg), 1, 1, 1)
        self.assertIn("2 層以上のコアを推奨", info["note"])                # 1 層コアは注意を出す
        # average: 束ねる層（2 層目と 4 層目、3 層目と 5 層目）の重みの平均
        torch.manual_seed(1)
        m = AutoModel.from_config(cfg)
        orig = [layer.state_dict() for layer in m.encoder.layer]
        ctrl, info = apply_looping(m, 1, 2, 1, core_init="average", mode="sequence")
        self.assertEqual(info["core_groups"], [[1, 3], [2, 4]])
        from tcore.engine.looped_hf import describe
        self.assertIn("第 2・4 層の平均 / 第 3・5 層の平均", describe(info))
        key = "attention.self.query.weight"
        got = list(m.encoder.layer._modules.values())
        self.assertTrue(torch.allclose(got[1].state_dict()[key], (orig[1][key] + orig[3][key]) / 2, atol=1e-7))
        self.assertTrue(torch.allclose(got[2].state_dict()[key], (orig[2][key] + orig[4][key]) / 2, atol=1e-7))
        self.assertTrue(torch.equal(got[0].state_dict()[key], orig[0][key]))            # prelude / coda は元のまま
        self.assertTrue(torch.equal(got[3].state_dict()[key], orig[5][key]))
        for mode in ("block", "sequence"):
            # 学習時のループ回数は loops_min..loops の一様ランダム
            m = AutoModel.from_config(cfg)
            ctrl, info = apply_looping(m, 1, 1, 1, loops=4, loops_min=2, mode=mode)
            enc = LoopedHFEncoder(m, ctrl, info).train()
            seen = set()
            for _ in range(40):
                enc(batch)
                seen.add(ctrl.last_loops)
            self.assertEqual(seen, {2, 3, 4}, mode)
            # truncated backprop（末尾 1 ループだけ勾配）: 注入なしなら prelude に勾配は届かない
            m = AutoModel.from_config(cfg)
            ctrl, info = apply_looping(m, 1, 1, 1, loops=3, backprop_loops=1, mode=mode)
            enc = LoopedHFEncoder(m, ctrl, info).train()
            (enc(batch) * w).pow(2).sum().backward()
            layers = list(find_layer_list(m)[2]._modules.values())
            self.assertFalse(any(p.grad is not None and float(p.grad.abs().sum()) > 0 for p in layers[0].parameters()), mode)
            self.assertTrue(any(p.grad is not None and float(p.grad.abs().sum()) > 0 for p in layers[1].parameters()), mode)
            # ゲート付き入力注入: ゲートは 0 で始まり（= 注入なしと同じ出力）、勾配が流れて prelude にも届く
            torch.manual_seed(2)
            m = AutoModel.from_config(cfg)
            plain = AutoModel.from_config(cfg)
            plain.load_state_dict(m.state_dict())
            ctrl, info = apply_looping(m, 1, 1, 1, loops=3, backprop_loops=1, injection="gate", mode=mode)
            c0, i0 = apply_looping(plain, 1, 1, 1, loops=3, mode=mode)
            enc, enc0 = LoopedHFEncoder(m, ctrl, info), LoopedHFEncoder(plain, c0, i0)
            self.assertIn("loop.inj_gate", dict(enc.named_parameters()))
            with torch.no_grad():
                self.assertTrue(torch.allclose(enc.eval()(batch), enc0.eval()(batch), atol=1e-6), mode)
                ctrl.inj_gate.fill_(0.5)
                self.assertFalse(torch.allclose(enc(batch), enc0(batch), atol=1e-4), mode)
                # 注入は 2 回目以降のループだけ: ゲートが 0 でなくても 1 ループなら注入なしと同じ
                self.assertTrue(torch.allclose(enc({**batch, "loops": 1}), enc0({**batch, "loops": 1}), atol=1e-6), mode)
            enc.train()
            (enc(batch) * w).pow(2).sum().backward()
            self.assertGreater(float(ctrl.inj_gate.grad.abs()), 0.0, mode)
            layers = list(find_layer_list(m)[2]._modules.values())
            self.assertTrue(any(p.grad is not None and float(p.grad.abs().sum()) > 0 for p in layers[0].parameters()), mode)
        # ループ回数の一時上書きはスレッドごと（予測器は複数のリクエストで共有されるので、混ざってはいけない）
        import threading
        seen_in_thread, started, release = [], threading.Event(), threading.Event()

        def other():
            ctrl.override = 3
            started.set()
            release.wait(5)
            seen_in_thread.append(ctrl.override)
            ctrl.override = None

        t = threading.Thread(target=other)
        t.start()
        started.wait(5)
        self.assertIsNone(ctrl.override)
        ctrl.override = 5
        release.set()
        t.join(5)
        self.assertEqual((seen_in_thread, ctrl.override), ([3], 5))
        ctrl.override = None
        self.assertIsNone(ctrl.override)
        # 凍結
        m = AutoModel.from_config(cfg)
        ctrl, info = apply_looping(m, 2, 1, 1)
        enc = LoopedHFEncoder(m, ctrl, info, freeze="prelude")
        layers = list(find_layer_list(m)[2]._modules.values())
        self.assertFalse(any(p.requires_grad for p in m.embeddings.parameters()))
        self.assertFalse(any(p.requires_grad for layer in layers[:2] for p in layer.parameters()))
        self.assertTrue(all(p.requires_grad for layer in layers[2:] for p in layer.parameters()))
        m = AutoModel.from_config(cfg)
        ctrl, info = apply_looping(m, 2, 1, 1)
        LoopedHFEncoder(m, ctrl, info, freeze="embeddings")                 # 埋め込みだけ凍結: 層はすべて学習対象
        self.assertFalse(any(p.requires_grad for p in m.embeddings.parameters()))
        self.assertTrue(all(p.requires_grad for p in m.encoder.parameters()))
        # 層が少なくて減らせないモデルで「軽くする」を選ぶと注意を出す
        from transformers import BertConfig
        two = AutoModel.from_config(BertConfig(vocab_size=60, hidden_size=32, num_hidden_layers=2, num_attention_heads=2,
                                               intermediate_size=64, max_position_embeddings=64))
        ctrl, info = apply_looping(two, layout="compress")
        self.assertEqual((info["unique_layers"], info["n_layers"]), (2, 2))
        self.assertIn("層は減りません", info["note"])
        # エンコーダ・デコーダ型は断る
        from transformers import T5Config
        t5 = AutoModel.from_config(T5Config(vocab_size=60, d_model=32, d_kv=16, d_ff=64, num_layers=2, num_heads=2))
        with self.assertRaises(LoopError):
            apply_looping(t5, 1, 1, 1)

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_self_check_picks_safe_mode_or_refuses(self):
        """差し替え時の自己検証: 出力が黙ってずれる組み込み方は選ばれず、直せなければ断って元に戻す。"""
        import copy
        from types import SimpleNamespace

        import torch
        from torch import nn
        from transformers import AutoModel, DebertaV2Config

        from tcore.engine.looped_hf import LoopedHFEncoder, LoopError, apply_looping
        batch = self._tiny_batch()
        # DeBERTa-v2（畳み込みあり）は「リストの先頭の層の直後」に畳み込みを掛ける。prelude なしで block にすると
        # 畳み込みの位置がずれるため、検証で block が落ちて sequence が選ばれ、1 ループで元と同じ出力になる
        torch.manual_seed(0)
        cfg = DebertaV2Config(vocab_size=60, hidden_size=32, num_hidden_layers=4, num_attention_heads=2,
                              intermediate_size=64, max_position_embeddings=64, relative_attention=True,
                              position_buckets=16, pos_att_type=["p2c", "c2p"], norm_rel_ebd="layer_norm",
                              share_att_key=True, conv_kernel_size=3, conv_act="gelu")
        try:
            base = AutoModel.from_config(cfg).eval()
        except (AttributeError, ImportError, ValueError):                   # torch と合わない版の transformers では読めない
            base = None
        if base is not None:
            with torch.no_grad():
                ref = base(**batch).last_hidden_state[:, 0]
            m = copy.deepcopy(base)
            ctrl, info = apply_looping(m, 0, 2, 2, loops=1)
            self.assertEqual(info["mode"], "sequence")
            with torch.no_grad():
                self.assertTrue(torch.allclose(LoopedHFEncoder(m, ctrl, info).eval()(batch), ref, atol=1e-5))
            with self.assertRaises(LoopError):                              # block を強制すると断る
                apply_looping(copy.deepcopy(base), 0, 2, 2, loops=1, mode="block")

        # 層の「位置」で引数が変わるエンコーダ: ループで位置がずれると、層が学習時と違う引数を受け取ってしまう
        class ToyLayer(nn.Module):
            def __init__(self):
                super().__init__()
                self.lin = nn.Linear(8, 8)

            def forward(self, hidden_states, scale=1.0):
                return hidden_states + scale * torch.tanh(self.lin(hidden_states))

        class Toy(nn.Module):
            def __init__(self, by_position: bool, attr: str = "layers"):
                super().__init__()
                self.config = SimpleNamespace(vocab_size=60, num_hidden_layers=4, pad_token_id=0, hidden_size=8)
                self.emb = nn.Embedding(60, 8)
                setattr(self, attr, nn.ModuleList([ToyLayer() for _ in range(4)]))
                self.attr = attr
                self.by_position = by_position

            def get_input_embeddings(self):
                return self.emb

            def forward(self, input_ids, attention_mask=None):
                h = self.emb(input_ids)
                for i, layer in enumerate(getattr(self, self.attr)):
                    h = layer(h, scale=0.5 + i if self.by_position else 1.0)
                return SimpleNamespace(last_hidden_state=h)

        class AfterFirst(Toy):
            """リストの先頭の要素の直後に、もう 1 つ処理をはさむエンコーダ（DeBERTa-v2 の畳み込みと同じ形）。"""

            def forward(self, input_ids, attention_mask=None):
                h = self.emb(input_ids)
                for i, layer in enumerate(self.layers):
                    h = layer(h)
                    if i == 0:
                        h = h * 0.5
                return SimpleNamespace(last_hidden_state=h)

        class Twice(Toy):
            """層のリストを 2 周するエンコーダ: 各層が 1 回ずつ呼ばれるという前提が成り立たない。"""

            def forward(self, input_ids, attention_mask=None):
                h = self.emb(input_ids)
                for _ in range(2):
                    for layer in self.layers:
                        h = layer(h)
                return SimpleNamespace(last_hidden_state=h)

        torch.manual_seed(5)
        af = AfterFirst(by_position=False)
        with torch.no_grad():
            ref_af = af(**batch).last_hidden_state
        ctrl, info = apply_looping(af, 0, 2, 2, loops=1)                    # prelude なし: block だと処理の位置がずれる
        self.assertEqual(info["mode"], "sequence")
        with torch.no_grad():
            self.assertTrue(torch.allclose(af(**batch).last_hidden_state, ref_af, atol=1e-6))
        with self.assertRaises(LoopError):
            apply_looping(AfterFirst(by_position=False), 0, 2, 2, loops=1, mode="block")
        with self.assertRaises(LoopError) as cm:                            # 呼び出し回数の確認で断る
            apply_looping(Twice(by_position=False), layout="deepen")
        self.assertIn("1 回ずつ", str(cm.exception))
        ok = Toy(by_position=False)
        ctrl, info = apply_looping(ok, layout="compress")                   # 位置に依らないモデルはそのまま通る
        self.assertEqual((info["prelude"], info["core"], info["coda"]), (0, 2, 0))
        bad = Toy(by_position=True)
        before = list(bad.layers)
        with self.assertRaises(LoopError) as cm:
            apply_looping(bad, layout="deepen")                             # 1 / 2 / 1 を 2 ループ → coda の位置がずれる
        self.assertIn("引数", str(cm.exception))
        self.assertIs(type(bad.layers), nn.ModuleList)                      # 失敗したら元の層リストに戻す
        self.assertEqual([id(x) for x in bad.layers], [id(x) for x in before])
        # 既知の場所に無い層リスト（層数の一致で見つける）でも、ループ化後に prelude を凍結できる
        odd = Toy(by_position=False, attr="my_blocks")
        first = odd.my_blocks[0]
        ctrl, info = apply_looping(odd, layout="deepen")
        self.assertEqual((info["list_path"], info["prelude"]), ("my_blocks", 1))
        LoopedHFEncoder(odd, ctrl, info, freeze="prelude")
        self.assertFalse(any(q.requires_grad for q in first.parameters()))
        self.assertFalse(odd.emb.weight.requires_grad)
        # 入力の長さで注意の方式を恒久的に切り替える BigBird は断る（検証の入力でモデルの設定が変わってしまう）
        try:
            from transformers import BigBirdConfig
            bird = AutoModel.from_config(BigBirdConfig(
                vocab_size=60, hidden_size=32, num_hidden_layers=4, num_attention_heads=2, intermediate_size=64,
                max_position_embeddings=128, attention_type="block_sparse", block_size=2, num_random_blocks=2))
        except (AttributeError, ImportError, ValueError):
            bird = None
        if bird is not None:
            with self.assertRaises(LoopError):
                apply_looping(bird, layout="deepen")
            self.assertEqual(bird.attention_type, "block_sparse")           # モデルには触らない

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_albert_keeps_pretrained_sharing(self):
        """ALBERT は元から重み共有: 元の層数ぶんループすれば元と同じ出力で、回数だけを変えられる。"""
        import copy

        import torch
        from transformers import AutoModel

        from tcore.engine.looped_hf import LoopedHFEncoder, apply_looping, restore_kwargs
        torch.manual_seed(0)
        cfg = self._tiny_cfg("albert", layers=5)
        base = AutoModel.from_config(cfg).eval()
        batch = self._tiny_batch()
        with torch.no_grad():
            ref = base(**batch).last_hidden_state[:, 0]
        m = copy.deepcopy(base)
        ctrl, info = apply_looping(m, 2, 2, 2)                              # 分割の指定は無視される
        self.assertEqual((info["kind"], info["natural_loops"], ctrl.loops), ("albert", 5, 5))
        self.assertEqual(m.config.num_hidden_layers, 5)                     # モデルの設定は書き換えない
        enc = LoopedHFEncoder(m, ctrl, info).eval()
        with torch.no_grad():
            self.assertTrue(torch.allclose(enc(batch), ref, atol=1e-5))
            self.assertFalse(torch.allclose(enc({**batch, "loops": 2}), ref, atol=1e-4))
        m2 = AutoModel.from_config(cfg)
        c2, i2 = apply_looping(m2, **restore_kwargs(info, {"loops_eval": 5}))
        enc2 = LoopedHFEncoder(m2, c2, i2).eval()
        enc2.load_state_dict(enc.state_dict())
        with torch.no_grad():
            self.assertTrue(torch.allclose(enc2(batch), ref, atol=1e-5))
        # 層グループの中に複数の層がある ALBERT（inner_group_num = 2）
        from transformers import AlbertConfig
        cfg2 = AlbertConfig(vocab_size=60, embedding_size=16, hidden_size=32, num_hidden_layers=3, num_attention_heads=2,
                            intermediate_size=64, max_position_embeddings=64, inner_group_num=2)
        base2 = AutoModel.from_config(cfg2).eval()
        with torch.no_grad():
            ref2 = base2(**batch).last_hidden_state[:, 0]
        ctrl2, info2 = apply_looping(base2)
        self.assertEqual((info2["core"], info2["natural_loops"]), (2, 3))
        with torch.no_grad():
            self.assertTrue(torch.allclose(LoopedHFEncoder(base2, ctrl2, info2).eval()(batch), ref2, atol=1e-5))
        # 層グループが複数ある ALBERT は断り、モデルは元のまま
        from tcore.engine.looped_hf import LoopError
        multi = AutoModel.from_config(AlbertConfig(
            vocab_size=60, embedding_size=16, hidden_size=32, num_hidden_layers=4, num_hidden_groups=2,
            num_attention_heads=2, intermediate_size=64, max_position_embeddings=64)).eval()
        with torch.no_grad():
            before = multi(**batch).last_hidden_state
        with self.assertRaises(LoopError):
            apply_looping(multi)
        with torch.no_grad():
            self.assertTrue(torch.equal(multi(**batch).last_hidden_state, before))

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_train_save_predict(self):
        path = make_tiny_bert(self.tmp / "tiny4", [r[0] for r in self.reviews["rows"]], layers=4)
        req = {"family": "looped_hf", "model": path, "spec": SPEC_CLS,
               "hparams": {"epochs": 2, "batch_size": 32, "lr": 1e-5, "max_len": 4000, "early_stopping": 0,
                           "head_hidden": "16", "layout": "custom", "prelude_layers": 1, "core_layers": 1,
                           "coda_layers": 1, "core_init": "average", "loops_min": 1, "injection": "gate",
                           "pooling": "mean"}}
        res, job = self._train(self.reviews, req)
        self.assertIn("accuracy", res["metrics"]["val"])
        from tcore.runs import load_meta, run_dir
        meta = load_meta(res["run_id"])
        arch = meta["loop_arch"]
        self.assertEqual((arch["n_layers"], arch["prelude"], arch["core"], arch["coda"], arch["unique_layers"]), (4, 1, 1, 1, 3))
        self.assertEqual((arch["natural_loops"], arch["core_init"], arch["injection"]), (2, "average", "gate"))
        self.assertEqual(meta["loops_train"], 2)                            # loops = 0（自動）→ 元と同じ深さの 2 回
        self.assertEqual(meta["hparams"]["loops"], 2)
        self.assertEqual(meta["hparams"]["max_len"], 128)                   # トークナイザが宣言するモデルの上限に丸める
        self.assertEqual([c["loops"] for c in meta["loop_curve"]], [1, 2, 3, 4])
        self.assertIn(meta["loops_selected"], (1, 2, 3, 4))
        self.assertTrue(meta["name"].startswith("Looped "))
        self.assertTrue(any("Looped 化" in line for line in job.log_lines))
        d = run_dir(res["run_id"])
        self.assertTrue((d / "encoder" / "config.json").exists())
        self.assertTrue((d / "model.pt").exists())
        self.assertFalse(list((d / "encoder").glob("*.safetensors")) + list((d / "encoder").glob("*.bin")))
        import torch
        saved_keys = list(torch.load(d / "model.pt", map_location="cpu"))
        self.assertEqual({int(k.split(".")[4]) for k in saved_keys if k.startswith("encoder.model.encoder.layer.")}, {0, 1, 2})
        self.assertFalse(any(".layers." in k for k in saved_keys))             # 差し替え方に依らない並びで保存
        p, out = self._roundtrip(res["run_id"], self.reviews)
        self.assertTrue(p.looped)
        self.assertEqual(out["loops"], meta["loops_selected"])
        self.assertAlmostEqual(sum(out["predictions"][0]["probs"]), 1.0, places=4)
        small = {"name": "x", "columns": self.reviews["columns"], "rows": self.reviews["rows"][:5], "n_rows": 5}
        again = p.predict_table(small)
        self.assertEqual([r["probs"] for r in again["predictions"]], [r["probs"] for r in out["predictions"]])
        out3 = p.predict_table(small, loops=3)
        self.assertEqual(out3["loops"], 3)
        self.assertEqual(p.model.encoder.loop.last_loops, 3)                # 指定した回数で実際にループしている
        out1 = p.predict_table(small, loops=1)
        self.assertEqual(p.model.encoder.loop.last_loops, 1)
        self.assertNotEqual([r["probs"] for r in out1["predictions"]], [r["probs"] for r in out3["predictions"]])
        self.assertEqual(arch["core_groups"], [[1, 2]])                     # 平均した層（2・3 層目）を記録
        # 復元した予測器は、学習時に検証データで測った指標をそのまま再現する（重み・プーリング・ループ回数が正しく戻る）
        from tcore.engine.datasetup import prepare
        from tcore.engine.predictor import Predictor
        p2 = Predictor(res["run_id"])
        self.assertEqual(p2.model.encoder.loops_eval, meta["loops_selected"])
        b = prepare(self.reviews, req)
        val_rows = [self.reviews["rows"][b["examples"][k]["i"]] for k in b["split"]["val"]]
        val_out = p2.predict_table({"name": "val", "columns": self.reviews["columns"], "rows": val_rows,
                                    "n_rows": len(val_rows)})
        hit = sum(1 for r, y in zip(val_out["predictions"], val_out["actual"], strict=True) if r["pred"] == y)
        self.assertAlmostEqual(hit / len(val_rows), meta["metrics"]["val"]["accuracy"], places=6)
        # 保存時と違う差し替え方でも復元でき、同じ予測になる（transformers の版が変わった場合に相当）
        import json
        arch_file = d / "arch.json"
        arch_json = json.loads(arch_file.read_text(encoding="utf-8"))
        self.assertEqual((arch_json["loop"]["state_layout"], arch_json["loop"]["mode"]), ("canonical", "block"))
        arch_json["loop"]["mode"] = "sequence"
        arch_file.write_text(json.dumps(arch_json, ensure_ascii=False), encoding="utf-8")
        p3 = Predictor(res["run_id"])
        self.assertEqual(p3.model.encoder.info["mode"], "sequence")
        other = p3.predict_table(small)
        for a, b in zip(other["predictions"], out["predictions"], strict=True):
            for x, y in zip(a["probs"], b["probs"], strict=True):
                self.assertAlmostEqual(x, y, places=5)
        # 注入ゲートは 0 から動く。事前学習済みの重みとは別の、学習率の高いグループで学習される
        from tcore.engine.pipeline import FAST_LR, param_groups
        gate = float(torch.load(d / "model.pt", map_location="cpu")["encoder.loop.inj_gate"])
        self.assertGreater(abs(gate), 5e-4)       # 学習率 1e-5 のままでは届かない大きさ（高い学習率のグループで学習されている）
        groups = param_groups(p2.model, 1e-5)
        self.assertEqual(len(groups), 2)
        self.assertEqual((len(groups[1]["params"]), groups[1]["lr"], groups[1]["weight_decay"]), (1, FAST_LR, 0.0))
        self.assertIs(groups[1]["params"][0], p2.model.encoder.loop.inj_gate)
        self.assertFalse(any(q is p2.model.encoder.loop.inj_gate for q in groups[0]["params"]))
        # 既定の設定（構成 = 深くする）: 4 層を 1 / 2 / 1 に分け、全層を残して 1〜2 ループ
        req2 = {"family": "looped_hf", "model": path, "spec": SPEC_CLS,
                "hparams": {"epochs": 1, "batch_size": 32, "lr": 1e-3, "max_len": 48, "early_stopping": 0}}
        res2, _ = self._train(self.reviews, req2)
        meta2 = load_meta(res2["run_id"])
        self.assertEqual(meta2["n_trainable"], meta2["n_params"])           # 既定は全体を微調整
        # 凍結の指定が学習に反映される（学習対象のパラメータが減る。prelude まで凍結するとさらに減る）
        trainable = {}
        for part in ("embeddings", "prelude"):
            req3 = dict(req2, hparams=dict(req2["hparams"], freeze=part))
            res3, _ = self._train(self.reviews, req3)
            trainable[part] = load_meta(res3["run_id"])["n_trainable"]
        self.assertLess(trainable["prelude"], trainable["embeddings"])
        self.assertLess(trainable["embeddings"], meta2["n_params"])
        a2 = meta2["loop_arch"]
        self.assertEqual((a2["layout"], a2["prelude"], a2["core"], a2["coda"], a2["unique_layers"]), ("deepen", 1, 2, 1, 4))
        self.assertEqual((meta2["loops_train"], meta2["hparams"]["loops"], meta2["hparams"]["loops_min"]), (2, 2, 1))
        self.assertEqual(len(meta2["loop_curve"]), 4)
        self._roundtrip(res2["run_id"], self.reviews)

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_looped_hf_requires_model(self):
        from tcore.engine.pipeline import train_run
        from tcore.prep import PrepError
        req = {"family": "looped_hf", "spec": SPEC_CLS, "hparams": {"epochs": 1}}
        with self.assertRaises(PrepError):
            train_run(self.reviews, req, Job("t", req))

    # ---- 自動チューニング（実際の学習で）

    def test_auto_tuning_keeps_one_run_and_it_predicts(self):
        from tcore import tuning
        from tcore.engine.pipeline import train_run
        from tcore.runs import list_runs, load_meta
        before = {r["id"] for r in list_runs()}
        req = {"family": "tabular", "spec": SPEC_REG, "hparams": {"epochs": 6, "early_stopping": 2, "batch_size": 64},
               "tune": {"n_trials": 5}}
        job = Job("tune", req)
        res = tuning.run_study(self.cars, req, job, train_run)
        self.assertEqual({r["id"] for r in list_runs()} - before, {res["run_id"]})      # 残る run は最良の 1 つ
        meta = load_meta(res["run_id"])
        t = meta["tuning"]
        self.assertEqual((t["n_run"], t["n_done"] + t["n_pruned"] + t["n_failed"]), (5, 5))
        self.assertGreaterEqual(t["n_done"], 1)
        self.assertEqual(t["best"]["value"], meta["metrics"]["val"]["rmse"])            # 記録と保存したモデルが一致
        done = [x["value"] for x in t["trials"] if x["state"] == "done"]
        self.assertEqual(t["best"]["value"], min(done))
        for item in t["space"]:
            self.assertEqual(meta["hparams"][item["key"]], t["best"]["params"][item["key"]], item["key"])
        self.assertEqual((meta["hparams"]["epochs"], meta["hparams"]["early_stopping"]), (6, 2))
        self.assertEqual(next(r for r in list_runs() if r["id"] == res["run_id"])["tuned"]["trials"], 5)
        self.assertEqual(job.curves, meta["curves"])                                    # チャートは採用した試行
        p, out = self._roundtrip(res["run_id"], self.cars)
        self.assertIsInstance(out["predictions"][0]["pred"], float)
        # 選ばれた設定を「フォームに反映」して普通に学習し直すと、同じ結果になる（試行の順番に依らない）
        self.assertEqual(t["hparams"]["early_stopping"], 2)
        again, _ = self._train(self.cars, {"family": "tabular", "spec": SPEC_REG, "hparams": t["hparams"]})
        self.assertAlmostEqual(again["metrics"]["val"]["rmse"], t["best"]["value"], delta=1e-3 * t["best"]["value"])
        self.assertAlmostEqual(again["metrics"]["test"]["rmse"], t["best"]["test"], delta=1e-3 * t["best"]["test"])

    def test_trainer_stops_at_epoch_end_when_asked(self):
        """時間切れ・確定の要求: いまのエポックが終わったところで切り上げ、そこまでの最良を保存する。"""
        from tcore.engine.pipeline import train_run
        from tcore.runs import load_meta

        class StopJob(Job):
            def stop_requested(self):
                return len(self.curves) >= 2
        req = {"family": "tabular", "spec": SPEC_REG, "hparams": {"epochs": 10, "early_stopping": 0}}
        job = StopJob("train", req)
        res = train_run(self.cars, req, job)
        meta = load_meta(res["run_id"])
        self.assertEqual((meta["epochs_run"], len(meta["curves"])), (2, 2))
        self.assertTrue(any("切り上げ" in line for line in job.log_lines))
        self.assertIn(meta["best_epoch"], (1, 2))

    @unittest.skipUnless(HAVE_TF, "transformers が無いため skip")
    def test_auto_tuning_embeds_sentences_once(self):
        """文埋め込みはヘッドの設定に依らないので、試行をまたいで 1 回だけ計算する。"""
        from unittest import mock

        import tcore.engine.pipeline as pl
        from tcore import tuning
        path = make_tiny_bert(self.tmp / "tiny-tune", [r[0] for r in self.cars["rows"]])
        made = []

        class Counting(pl.SentenceEmbedder):
            def __init__(self, *a, **k):
                made.append(1)
                super().__init__(*a, **k)
        req = {"family": "sbert", "model": path, "spec": SPEC_REG, "tune": {"n_trials": 3, "prune": False},
               "hparams": {"epochs": 3, "early_stopping": 0, "max_len": 48}}
        job = Job("tune", req)
        with mock.patch.object(pl, "SentenceEmbedder", Counting):
            res = tuning.run_study(self.cars, req, job, pl.train_run)
            self.assertEqual(len(made), 1)
            pl.train_run(self.cars, {k: v for k, v in req.items() if k != "tune"}, Job("train", req))
            self.assertEqual(len(made), 2)                                              # 通常の学習は毎回計算する
        self.assertEqual(sum("使い回します" in line for line in job.log_lines), 2)
        self.assertEqual(sum("文埋め込みモデルを読み込み" in line for line in job.log_lines), 1)
        self._roundtrip(res["run_id"], self.cars)
        # 埋め込みを使い回した試行も、同じ設定で普通に学習し直したときと同じ結果になる
        from tcore.runs import load_meta
        t = load_meta(res["run_id"])["tuning"]
        self.assertEqual((t["hparams"]["early_stopping"], t["patience"]), (3, 3))        # フォームは 0。試行で使った値を返す
        again = pl.train_run(self.cars, {"family": "sbert", "model": path, "spec": SPEC_REG,   # 「フォームに反映」と同じ値で
                                         "hparams": t["hparams"]}, Job("train", req))
        self.assertAlmostEqual(again["metrics"]["val"]["rmse"], t["best"]["value"], delta=1e-3 * t["best"]["value"])

    def test_max_len_follows_model_limit(self):
        from types import SimpleNamespace as NS

        from tcore.engine.text import effective_max_len
        declared, unlimited = NS(model_max_length=512), NS(model_max_length=int(1e30))
        bert = NS(max_position_embeddings=512, position_embedding_type="absolute")
        self.assertEqual(effective_max_len(declared, 4000, bert), 512)      # トークナイザが宣言する上限
        self.assertEqual(effective_max_len(declared, 128, bert), 128)
        self.assertEqual(effective_max_len(unlimited, 4000, bert), 510)     # 宣言が無ければ位置埋め込み数 − 2
        self.assertEqual(effective_max_len(unlimited, 4000, NS(max_position_embeddings=512)), 510)
        relative = NS(max_position_embeddings=512, position_biased_input=False)
        self.assertEqual(effective_max_len(unlimited, 4000, relative), 4000)  # 相対位置だけのモデルは切らない
        self.assertEqual(effective_max_len(unlimited, 4000, None), 4000)
        self.assertEqual(effective_max_len(NS(), 300, NS()), 300)

    def test_model_load_error_is_explained(self):
        from tcore.engine.pipeline import train_run
        from tcore.engine.text import ModelLoadError
        req = {"family": "hf", "model": str(self.tmp / "does-not-exist"), "spec": SPEC_CLS, "hparams": {"epochs": 1}}
        if not HAVE_TF:
            self.skipTest("transformers なし")
        with self.assertRaises(ModelLoadError) as cm:
            train_run(self.reviews, req, Job("t", req))
        self.assertIn("does-not-exist", str(cm.exception))


if __name__ == "__main__":
    unittest.main()

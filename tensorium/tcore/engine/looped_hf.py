"""事前学習済みエンコーダ（BERT 系）の層を重み共有でループさせる Looped Transformer。

  埋め込み → prelude（先頭 p 層）→ 再帰コア（k 層を 1 組の重みとして r 回適用）→ coda（末尾 c 層）→ プーリング

元のモデルが N 層のとき、中間の M = N − p − c 層を k 層のコアに置き換える。構成は 2 通りの使い方がある:

  - deepen（深くする）  : 全層を残す（M = k）。1 ループなら元のモデルと完全に同じ計算で、ループを増やすと
                          パラメータ数はそのままに深さだけが増える（Encode-Think-Decode, Koishekenov+ 2025 の構成）
  - compress（軽くする）: 中間 M 層を少ない k 層にまとめ、r = M / k 回ループして元と同じ深さにする。
                          固有の層は p + k + c に減る（Relaxed Recursive Transformers, Bae+ 2024 の考え方）

層を減らすとき、コアの重みは事前学習済みの層から作る:

  - stepwise  : 中間 M 層から等間隔に k 層を選ぶ（Bae+ で、厳密な重み共有では最良と報告）
  - average   : 同じ位置に束ねられる層（j, j+k, j+2k, …）の重みを平均する
  - contiguous: 中間の先頭 k 層をそのまま使う
  - late      : 中間の末尾 k 層（coda の直前）を使う（Retrofitted Recurrence, McLeish+ 2025 の選び方）

先頭・末尾の層を固有に残して中間だけ共有する形は Subformer (Reid+ 2021) の sandwich 型と同じ考え方。

実装は「層リストの差し替え」で、注意マスクや相対位置などの受け渡しはモデル本来の forward に任せる。
そのため層の呼び出し方が違うモデル（BERT / RoBERTa / DeBERTa / DistilBERT / MPNet …）でも同じコードで動く。
差し替え方は 2 通りあり、小さな入力で実際に流して使える方を選ぶ:

  - block    : [prelude..., LoopBlock(core), coda...]。エンコーダからはコア全体が「1 つの層」に見える
  - sequence : LoopedLayers。固有の層だけを持ち、エンコーダが層を順に取り出すときにコアを r 回ぶん返す
               （ModernBERT のように、エンコーダが層ごとの属性を見て引数を変えるモデル向け）

ALBERT は元から重み共有で事前学習されているので、層の分割はせずループ回数だけを可変にする。
"""
from __future__ import annotations

import copy
import inspect
import random
import threading

import torch
from torch import nn

from .common import masked_mean

# よくある層リストの場所（AutoModel のルートからのパス）
_LAYER_PATHS = ("encoder.layer", "encoder.layers", "transformer.layer", "layers", "encoder.block", "layer", "h")
_COUNT_ATTRS = ("num_hidden_layers", "n_layers", "num_layers", "n_layer")
CORE_INITS = ("stepwise", "average", "contiguous", "late")
LAYOUTS = ("deepen", "compress", "custom")
MODES = ("block", "sequence")
MAX_LOOPS = 64
VERIFY_LOOPS = 8            # 自己検証で 1 回ずつ確かめるループ回数の上限（それより上は最大値だけ確かめる）


_TLS = threading.local()    # 呼び出し 1 回ぶんのループ回数の上書き（スレッドごと。予測器は複数リクエストで共有される）


class LoopError(ValueError):
    """ループ化できないモデル・設定（原因を含むメッセージ）。"""


# ---------------------------------------------------------------- 層リストの特定と分割

def _resolve(root: nn.Module, path: str):
    """'encoder.layer' → (親モジュール, 属性名, 値)。途中で見つからなければ (None, None, None)。"""
    parts = path.split(".")
    parent = root
    for name in parts[:-1]:
        parent = getattr(parent, name, None)
        if not isinstance(parent, nn.Module):
            return None, None, None
    return parent, parts[-1], getattr(parent, parts[-1], None)


def _config_layers(model: nn.Module) -> int | None:
    cfg = getattr(model, "config", None)
    for attr in _COUNT_ATTRS:
        v = getattr(cfg, attr, None)
        if isinstance(v, int) and v > 0:
            return v
    return None


def is_albert(model: nn.Module) -> bool:
    enc = getattr(model, "encoder", None)
    return isinstance(getattr(enc, "albert_layer_groups", None), nn.ModuleList)


def find_layer_list(model: nn.Module):
    """Transformer 層を持つ nn.ModuleList を探す → (親モジュール, 属性名, ModuleList)。"""
    cfg = getattr(model, "config", None)
    if getattr(cfg, "is_encoder_decoder", False) or getattr(cfg, "is_decoder", False):
        raise LoopError("エンコーダ・デコーダ型 / デコーダ型のモデルはループ化に対応していません"
                        "（BERT 系のエンコーダを指定してください）")
    n_cfg = _config_layers(model)
    found = []
    for path in _LAYER_PATHS:
        parent, name, value = _resolve(model, path)
        if isinstance(value, nn.ModuleList) and len(value) > 0:
            found.append((parent, name, value))
    for cand in found:                                   # 設定の層数と一致する候補を優先
        if n_cfg is None or len(cand[2]) == n_cfg:
            return cand
    if found:
        return found[0]
    best = None                                          # 既知のパスに無い: 層数が一致する、最も浅い位置の ModuleList
    for mod_name, mod in model.named_modules():          #（層の内側にある入れ子のリストを選ばないため）
        depth = mod_name.count(".") + (1 if mod_name else 0)
        for child_name, child in mod.named_children():
            if isinstance(child, nn.ModuleList) and len(child) > 0 and (n_cfg is None or len(child) == n_cfg):
                if best is None or depth < best[0]:
                    best = (depth, mod, child_name, child)
    if best is None:
        raise LoopError("このモデルの Transformer 層の並びを特定できませんでした（ループ化に非対応のアーキテクチャ）")
    return best[1], best[2], best[3]


def plan_partition(n_layers: int, prelude: int, core: int, coda: int) -> tuple[int, int, int]:
    """希望の (prelude, core, coda) を N 層に収まるよう詰める。コアは最低 1 層。"""
    n = max(1, int(n_layers))
    k = max(1, min(int(core), n))
    p, c = max(0, int(prelude)), max(0, int(coda))
    while p + c > n - k:                                 # 入り切らない分は coda → prelude の順に減らす
        if c >= p and c > 0:
            c -= 1
        elif p > 0:
            p -= 1
        else:
            break
    return p, k, c


def layout_partition(n_layers: int, layout: str, prelude: int = 2, core: int = 2,
                     coda: int = 2) -> tuple[int, int, int]:
    """構成プリセット → (prelude, core, coda)。

    deepen  : 全層を残して 3 等分し、中間をコアにする（12 層 → 4 / 4 / 4）
    compress: 先頭・末尾を N/6 層ずつ残し、中間を 2 層以上のコアにまとめる（12 層 → 2 / 2 / 2、中間 8 層を 4 ループ）
    custom  : 指定の層数をそのまま使う（入り切らなければ詰める）
    """
    n = max(1, int(n_layers))
    if layout == "deepen":
        edge = n // 3
        return plan_partition(n, edge, n - 2 * edge, edge)
    if layout == "compress":
        edge = n // 6
        return plan_partition(n, edge, max(2, edge), edge)
    return plan_partition(n, prelude, core, coda)


def stepwise_indices(m: int, k: int) -> list[int]:
    """M 層から等間隔に k 層（各区間の最後の層）を選ぶ。M=8, k=2 → [3, 7]。"""
    return [((j + 1) * m + k // 2) // k - 1 for j in range(k)]


def _average_layers(group: list[nn.Module]) -> nn.Module:
    """同じ構造の層の重みを平均した新しい層。構造が違えば LoopError。"""
    base = copy.deepcopy(group[0])
    if len(group) == 1:
        return base
    states = [g.state_dict() for g in group]
    keys = list(states[0].keys())
    for sd in states[1:]:
        if list(sd.keys()) != keys or any(sd[key].shape != states[0][key].shape for key in keys):
            raise LoopError("層の構造が揃っていないため重みを平均できません")
    avg = {}
    for key in keys:
        t = states[0][key]
        if t.is_floating_point():
            avg[key] = torch.stack([sd[key].float() for sd in states]).mean(0).to(t.dtype)
        else:
            avg[key] = t.clone()
    base.load_state_dict(avg)
    return base


# ---------------------------------------------------------------- ループの制御

class LoopControl(nn.Module):
    """ループ回数・truncated backprop・入力注入ゲートを持つ（学習パラメータは注入ゲートのみ）。

    loops / loops_min: 学習時のループ回数（loops_min < loops なら毎ステップ一様ランダム）
    loops_eval:        推論時のループ回数。set_loops() で変更、override で 1 回だけ上書き
    backprop_loops:    勾配を通す末尾のループ回数（0 = 全て）。前半は no_grad で走らせメモリを節約
    injection:         "none" / "gate"（2 回目以降のループの入力に g·e を足す。e はコアに入る前の状態、g は 0 で初期化）
    """

    def __init__(self, loops: int, loops_min: int = 0, loops_eval: int = 0, backprop_loops: int = 0,
                 injection: str = "none"):
        super().__init__()
        self.loops = max(1, min(MAX_LOOPS, int(loops)))
        self.loops_min = max(1, min(int(loops_min) or self.loops, self.loops))
        self.loops_eval = max(1, min(MAX_LOOPS, int(loops_eval) or self.loops))
        self.backprop_loops = max(0, int(backprop_loops))
        self.injection = injection if injection in ("none", "gate") else "none"
        self.inj_gate = nn.Parameter(torch.zeros(())) if self.injection == "gate" else None
        self.last_loops = self.loops
        self.prelude_layers: tuple = ()                   # apply_looping が入れる（凍結用の参照）
        self._rng = random.Random(0)

    @property
    def override(self) -> int | None:
        """この呼び出しだけのループ回数（None = 上書きなし）。設定したスレッドの中でだけ効く。"""
        return getattr(_TLS, "override", {}).get(id(self))

    @override.setter
    def override(self, r: int | None) -> None:
        table = _TLS.__dict__.setdefault("override", {})
        if r:
            table[id(self)] = int(r)
        else:
            table.pop(id(self), None)

    def set_loops(self, r: int) -> None:
        self.loops_eval = max(1, min(MAX_LOOPS, int(r)))

    def sample_train_loops(self) -> int:
        if self.loops_min >= self.loops:
            return self.loops
        return self._rng.randint(self.loops_min, self.loops)

    def plan(self, training: bool) -> tuple[int, int]:
        """→ (ループ回数 r, 勾配を通す末尾ループ数)。"""
        forced = self.override
        if forced:
            r = max(1, min(MAX_LOOPS, forced))
        else:
            r = self.sample_train_loops() if training else self.loops_eval
        self.last_loops = r
        n_grad = self.backprop_loops if (training and 0 < self.backprop_loops < r) else r
        return r, n_grad


def _first_param(layer: nn.Module) -> str:
    try:
        return next(iter(inspect.signature(layer.forward).parameters))
    except (StopIteration, TypeError, ValueError):
        return "hidden_states"


def _split_hidden(layer: nn.Module, args: tuple, kwargs: dict):
    """層の呼び出し引数から隠れ状態を取り出す → (h, 残りの位置引数, キーワード名 or None, 残りのキーワード)。"""
    if args:
        return args[0], args[1:], None, kwargs
    name = _first_param(layer)
    key = name if name in kwargs else next(iter(kwargs))
    rest = {k: v for k, v in kwargs.items() if k != key}
    return kwargs[key], (), key, rest


def _call(layer: nn.Module, h, rest: tuple, key: str | None, kwargs: dict):
    return layer(h, *rest, **kwargs) if key is None else layer(**{key: h}, **kwargs)


def _hidden_of(out):
    return out[0] if isinstance(out, (tuple, list)) else out


class LoopBlock(nn.Module):
    """k 層を 1 組の重みとして r 回適用する。エンコーダからは「1 つの層」に見える（block モード）。

    最初の引数（隠れ状態）だけを層から層へ受け渡し、それ以外の引数（注意マスクなど）は毎回そのまま渡す。
    戻り値は最後に呼んだ層の戻り値そのもの（テンソルでもタプルでも、元の層と同じ形）。
    """

    def __init__(self, layers: list[nn.Module], ctrl: LoopControl):
        super().__init__()
        if not layers:
            raise LoopError("再帰コアの層がありません")
        self.layers = nn.ModuleList(layers)
        self._ctrl = (ctrl,)                              # 登録は LoopedHFEncoder 側。ここでは参照だけ持つ

    def forward(self, *args, **kwargs):
        ctrl = self._ctrl[0]
        h, rest, key, kw = _split_hidden(self.layers[0], args, kwargs)
        r, n_grad = ctrl.plan(self.training)
        entry, out = h, h
        outer = torch.is_grad_enabled()
        for i in range(r):
            with torch.set_grad_enabled(outer and i >= r - n_grad):
                if i > 0 and ctrl.inj_gate is not None:
                    h = h + ctrl.inj_gate * entry
                for layer in self.layers:
                    out = _call(layer, h, rest, key, kw)
                    h = _hidden_of(out)
        return out


class _CoreStep:
    """LoopedLayers が反復時に返す「コア 1 層ぶんの呼び出し」。属性は元の層に委譲する。

    ループの先頭の層では入力注入を行い、勾配を通さないループでは no_grad で層を呼ぶ。
    """

    def __init__(self, layer: nn.Module, ctrl: LoopControl, state: dict, loop_start: int, grad: bool):
        self.layer, self.ctrl, self.state, self.loop_start, self.grad = layer, ctrl, state, loop_start, grad

    def __getattr__(self, name):                          # 自分に無い属性（attention_type など）は層のもの
        return getattr(self.layer, name)

    def __call__(self, *args, **kwargs):
        with torch.set_grad_enabled(torch.is_grad_enabled() and self.grad):
            if self.loop_start < 0:
                return self.layer(*args, **kwargs)
            h, rest, key, kw = _split_hidden(self.layer, args, kwargs)
            if self.loop_start == 0:
                self.state["entry"] = h
            elif self.ctrl.inj_gate is not None:
                h = h + self.ctrl.inj_gate * self.state["entry"]
            return _call(self.layer, h, rest, key, kw)


class LoopedLayers(nn.ModuleList):
    """prelude + core + coda を固有の層として持ち、反復するとコアを r 回ぶん返す層リスト（sequence モード）。

    エンコーダの `for layer in self.layers:` はそのままで、取り出される層の並びだけがループ構造になる。
    state_dict のキーは元のモデルと同じ形式（層番号が 0..p+k+c-1 に詰まるだけ）。
    """

    def __init__(self, prelude: list[nn.Module], core: list[nn.Module], coda: list[nn.Module], ctrl: LoopControl):
        super().__init__(list(prelude) + list(core) + list(coda))
        if not core:
            raise LoopError("再帰コアの層がありません")
        self._n_prelude, self._n_core = len(prelude), len(core)
        self._ctrl = (ctrl,)

    def __iter__(self):
        mods = list(self._modules.values())
        p, k = self._n_prelude, self._n_core
        ctrl = self._ctrl[0]
        r, n_grad = ctrl.plan(self.training)
        state: dict = {}
        yield from mods[:p]
        for i in range(r):
            grad = i >= r - n_grad
            for j in range(k):
                first = j == 0 and ctrl.inj_gate is not None
                if grad and not first:
                    yield mods[p + j]
                else:
                    yield _CoreStep(mods[p + j], ctrl, state, i if first else -1, grad)
        yield from mods[p + k:]


# ---------------------------------------------------------------- 差し替えと自己検証

class _NoHeadMask(list):
    """どの層番号を引いても None を返すヘッドマスク（層の数がループで増えても足りなくならない）。"""

    def __getitem__(self, index):
        return self if isinstance(index, slice) else None


def _patch_head_mask(model: nn.Module, on: bool) -> None:
    """transformers 4 系は「層数ぶんのヘッドマスクのリスト」を作って層番号で引く。sequence モードでは
    エンコーダから見える層の数がループで増えるので、未指定のときは長さに依らないものを返すようにする。"""
    if not on:
        model.__dict__.pop("get_head_mask", None)         # インスタンスに足した差し替えを外す
        return
    orig = getattr(type(model), "get_head_mask", None)
    if orig is None or "get_head_mask" in model.__dict__:
        return

    def get_head_mask(head_mask, num_hidden_layers, *args, **kwargs):
        if head_mask is None:
            return _NoHeadMask()
        return orig(model, head_mask, num_hidden_layers, *args, **kwargs)

    model.get_head_mask = get_head_mask


def _install(model: nn.Module, parent: nn.Module, name: str, prelude: list, core: list, coda: list,
             ctrl: LoopControl, mode: str):
    _patch_head_mask(model, mode == "sequence")
    if mode == "block":
        setattr(parent, name, nn.ModuleList(prelude + [LoopBlock(core, ctrl)] + coda))
    else:
        setattr(parent, name, LoopedLayers(prelude, core, coda, ctrl))


def _dummy_batch(model: nn.Module) -> dict:
    """自己検証用の入力（2 行。2 行目は後半がパディングで、注意マスクが効く）。

    層ごとに違う注意マスク（局所注意の窓など）を見分けられるよう、窓より長い系列にする。
    トークンは語彙の中で順に変え、モデルと同じデバイスに置く。
    """
    cfg = model.config
    vocab = int(getattr(cfg, "vocab_size", 0) or 8)
    pad = getattr(cfg, "pad_token_id", None)
    pad = pad if isinstance(pad, int) and 0 <= pad < vocab else 0
    length = max(64, int(getattr(cfg, "local_attention", 0) or 0) + 16)
    max_pos = getattr(cfg, "max_position_embeddings", None)
    if isinstance(max_pos, int) and max_pos > 0:
        length = min(length, max_pos - 2)
    length = max(length, 4)
    usable = [t for t in range(min(vocab, 64)) if t != pad] or [0]
    row = torch.tensor([usable[i % len(usable)] for i in range(length)], dtype=torch.long)
    ids = torch.stack([row, row.flip(0)])
    mask = torch.ones_like(ids)
    ids[1, length // 2:] = pad
    mask[1, length // 2:] = 0
    try:
        device = next(model.parameters()).device
    except StopIteration:
        device = torch.device("cpu")
    return {"input_ids": ids.to(device), "attention_mask": mask.to(device)}


def _attention_state(model: nn.Module):
    """入力の長さで切り替わるモデル設定（BigBird の attention_type など）。検証で変わっていないかを見る。"""
    return (getattr(model, "attention_type", None), getattr(getattr(model, "config", None), "attention_type", None))


def _probe(model: nn.Module, layers: list[nn.Module], batch: dict, ctrl: LoopControl | None = None,
           loops: int | None = None):
    """batch を流し、最終の隠れ状態と、各層が呼ばれた回数ぶんの「隠れ状態以外の引数」を返す。"""
    calls: dict[int, list] = {id(layer): [] for layer in layers}

    def hook(mod, args, kwargs):
        _, rest, _, kw = _split_hidden(mod, args, kwargs)
        calls[id(mod)].append((rest, kw))

    hooks = [layer.register_forward_pre_hook(hook, with_kwargs=True) for layer in layers]
    was_training = model.training
    try:
        model.eval()
        if ctrl is not None:
            ctrl.override = loops
        with torch.no_grad():
            out = model(**batch).last_hidden_state
    finally:
        if ctrl is not None:
            ctrl.override = None
        model.train(was_training)
        for h in hooks:
            h.remove()
    return out, calls


def _same(a, b) -> bool:
    """層に渡る引数が同じか（テンソルは値で比較）。"""
    if a is b:
        return True
    if isinstance(a, torch.Tensor) or isinstance(b, torch.Tensor):
        return (isinstance(a, torch.Tensor) and isinstance(b, torch.Tensor) and a.shape == b.shape
                and a.dtype == b.dtype and bool(torch.equal(a, b)))
    if isinstance(a, (tuple, list)) and isinstance(b, (tuple, list)):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[key], b[key]) for key in a)
    try:
        return bool(a == b)
    except Exception:  # noqa: BLE001 — 比較できないオブジェクトは同じとみなす
        return True


def _close(a: torch.Tensor, b: torch.Tensor) -> bool:
    return a.shape == b.shape and bool(torch.allclose(a, b, atol=1e-5, rtol=1e-4))


def _verify(model: nn.Module, parent: nn.Module, name: str, pre: list, region: list, core: list, origin: list,
            post: list, ctrl: LoopControl, mode: str, batch: dict, ref_out: torch.Tensor, sig: dict,
            r_max: int) -> None:
    """mode でループ構造を組み込み、正しく動くことを小さな入力で確かめる。だめなら例外。

    1. 全層を残して 1 ループ（中間の層すべてをコアにする）→ 元のモデルと同じ出力になること
    2. 実際の構成で r = 1..r_max ループ → prelude / coda が 1 回ずつ・コアの各層が r 回ずつ呼ばれ、
       どの層にも元のモデルと同じ引数（注意マスク・位置情報など）が渡っていること
    """
    _install(model, parent, name, pre, region, post, LoopControl(1), mode)
    out, _ = _probe(model, pre + region + post, batch)
    if not _close(out, ref_out):
        raise LoopError("全層を 1 ループで通しても元のモデルと出力が一致しません")
    _install(model, parent, name, pre, core, post, ctrl, mode)
    layers = pre + core + post
    for r in sorted({*range(1, min(r_max, VERIFY_LOOPS) + 1), r_max}):
        _, calls = _probe(model, layers, batch, ctrl, r)
        expect = [1] * len(pre) + [r] * len(core) + [1] * len(post)
        got = [len(calls[id(layer)]) for layer in layers]
        if got != expect:
            raise LoopError(f"層の呼び出し回数が想定と違います（{r} ループ: 想定 {expect} / 実際 {got}）")
        for layer, src in zip(layers, pre + origin + post, strict=True):
            if any(not _same(call, sig[id(src)]) for call in calls[id(layer)]):
                raise LoopError(f"{r} ループで、層に渡る引数（注意マスクや位置情報）が元のモデルと変わってしまいます")


def apply_looping(model: nn.Module, prelude: int = 2, core: int = 2, coda: int = 2, loops: int = 0,
                  loops_min: int = 0, loops_eval: int = 0, backprop_loops: int = 0, injection: str = "none",
                  core_init: str = "stepwise", core_src: list[int] | None = None, mode: str | None = None,
                  layout: str = "custom", prefer: str | None = None):
    """model の層リストをループ構造に差し替える（破壊的）。→ (LoopControl, info)

    loops = 0 は自動: 元のモデルと同じ深さになる回数（全層を残す構成では 2 回）。
    core_src を渡すと、その層番号をコアの構造として使う（保存した run の復元用。重みは後から state_dict で入る）。
    mode は差し替え方を固定、prefer は最初に試す差し替え方（だめなら他方）。info は保存・表示用の辞書。
    """
    if core_init not in CORE_INITS:
        core_init = "stepwise"
    if layout not in LAYOUTS:
        layout = "custom"
    if is_albert(model):
        return _apply_albert(model, loops, loops_min, loops_eval, backprop_loops, injection)
    parent, name, layers = find_layer_list(model)
    list_path = next((path for path, mod in model.named_modules() if mod is layers), name)
    all_layers = list(layers)
    n = len(all_layers)
    p, k, c = layout_partition(n, layout, prelude, core, coda)
    region = all_layers[p:n - c]
    m = len(region)
    note = ""
    groups = None
    if core_src is not None:                             # 復元: 構造だけ合わせる
        src = [int(i) for i in core_src]
        if len(src) != k or any(not p <= i < n - c for i in src):
            raise LoopError("保存されたループ構成がモデルの層数と合いません")
        core_layers = [all_layers[i] for i in src]
    elif core_init == "average" and m > k:
        src = [p + j for j in range(k)]
        groups = [list(range(p + j, n - c, k)) for j in range(k)]   # 束ねて平均する層（コアの各層ごと）
        try:
            core_layers = [_average_layers(region[j::k]) for j in range(k)]
        except LoopError as e:
            groups = None
            core_init, note = "stepwise", f"{e}。等間隔（stepwise）で初期化しました"
            src = [p + i for i in stepwise_indices(m, k)]
            core_layers = [all_layers[i] for i in src]
    elif core_init == "stepwise":
        src = [p + i for i in stepwise_indices(m, k)]
        core_layers = [all_layers[i] for i in src]
    elif core_init == "late":
        src = [p + m - k + j for j in range(k)]
        core_layers = [all_layers[i] for i in src]
    else:
        src = [p + j for j in range(k)]
        core_layers = [all_layers[i] for i in src]
    natural = max(1, -(-m // k))                         # ceil(M / k): 元と同じ深さになるループ回数
    ctrl = LoopControl(int(loops) or max(2, natural), loops_min, loops_eval, backprop_loops, injection)
    if layout == "compress" and p + k + c == n and core_src is None:
        note = f"{note} このモデルは {n} 層しかないため、「軽くする」構成でも層は減りません".strip()
    if k == 1 and n > 1 and core_src is None:
        warn = "コアが 1 層だけのループは事前学習済みの重みでは崩れやすいと報告されています（2 層以上のコアを推奨）"
        note = f"{note} {warn}".strip()
    pre, post = all_layers[:p], all_layers[n - c:]
    origin = [all_layers[i] for i in src]                # コアの各層の元になった層（引数の照合用）
    r_check = min(MAX_LOOPS, loop_eval_max(ctrl.loops))   # ループ回数の曲線で使う範囲まで確かめる
    errors = []
    chosen = None
    unsupported = "入力の長さで注意の方式を切り替えるモデル（BigBird など）のループ化には対応していません"
    if hasattr(model, "set_attention_type"):             # 短い入力が来ると全層の注意方式を恒久的に切り替える
        raise LoopError(unsupported)
    try:
        batch = _dummy_batch(model)
        before = _attention_state(model)
        ref_out, ref_calls = _probe(model, all_layers, batch)
        if _attention_state(model) != before:            # 検証の入力でモデルの設定が変わった
            raise LoopError(unsupported)
        if any(len(v) != 1 for v in ref_calls.values()):
            raise LoopError("層の並びを特定できませんでした（各層が 1 回ずつ呼ばれていません）")
        sig = {key: v[0] for key, v in ref_calls.items()}
    except LoopError:
        raise
    except Exception as e:  # noqa: BLE001
        raise LoopError(f"このモデルは検証用の入力を処理できませんでした（{type(e).__name__}: {str(e)[:160]}）") from e
    if mode in MODES:
        candidates = [mode]
    else:
        candidates = ([prefer] if prefer in MODES else []) + [x for x in MODES if x != prefer]
    for cand in candidates:
        try:
            _verify(model, parent, name, pre, region, core_layers, origin, post, ctrl, cand, batch, ref_out, sig,
                    r_check)
            chosen = cand
            break
        except Exception as e:  # noqa: BLE001 — モデルごとに失敗の仕方が違うので、理由を集めて次の方式を試す
            errors.append(f"{cand}: {type(e).__name__}: {str(e)[:160]}")
    if chosen is None:
        setattr(parent, name, nn.ModuleList(all_layers))  # 元に戻す
        _patch_head_mask(model, False)
        raise LoopError("このモデルはループ化できませんでした（" + " / ".join(errors) + "）")
    ctrl.prelude_layers = tuple(pre)                      # 凍結用（タプルなのでモジュールとしては登録されない）
    info = {"kind": "layers", "mode": chosen, "list_path": list_path, "layout": layout, "n_layers": n,
            "prelude": p, "core": k, "coda": c,
            "core_src": src, "core_groups": groups or [[i] for i in src],
            "core_init": core_init if m > k else "kept", "natural_loops": natural,
            "loops": ctrl.loops, "loops_min": ctrl.loops_min, "injection": ctrl.injection,
            "unique_layers": p + k + c, "note": note}
    return ctrl, info


def _apply_albert(model: nn.Module, loops: int, loops_min: int, loops_eval: int, backprop_loops: int,
                  injection: str):
    """ALBERT: 元から 1 組の層グループを num_hidden_layers 回適用している。ループ回数だけ可変にする。"""
    enc = model.encoder
    groups = list(enc.albert_layer_groups)
    if len(groups) != 1:
        raise LoopError("層グループが複数ある ALBERT（num_hidden_groups > 1）の"
                        "ループ化には対応していません")
    natural = int(enc.config.num_hidden_layers)
    ctrl = LoopControl(int(loops) or natural, loops_min, loops_eval, backprop_loops, injection)
    orig_groups, orig_config = enc.albert_layer_groups, enc.config
    try:
        batch = _dummy_batch(model)
        ref_out, _ = _probe(model, groups, batch)
        enc.albert_layer_groups = nn.ModuleList([LoopBlock(groups, ctrl)])
        enc.config = copy.copy(enc.config)               # エンコーダ側だけ「1 回呼ぶ」設定に（model.config は元のまま）
        enc.config.num_hidden_layers = 1
        enc.config.num_hidden_groups = 1
        _patch_head_mask(model, True)                    # transformers 4 系: 層グループ内の層数ぶんのヘッドマスクが要る
        out, calls = _probe(model, groups, batch, ctrl, natural)
        if len(calls[id(groups[0])]) != natural or not _close(out, ref_out):
            raise LoopError("元の層数ぶんループしても元のモデルと出力が一致しません")
    except Exception as e:  # noqa: BLE001
        enc.albert_layer_groups, enc.config = orig_groups, orig_config   # 失敗したら元の構造に戻す
        _patch_head_mask(model, False)
        if isinstance(e, LoopError):
            raise
        raise LoopError(f"この ALBERT はループ化できませんでした（{type(e).__name__}: {str(e)[:160]}）") from e
    inner = int(getattr(model.config, "inner_group_num", 1) or 1)
    info = {"kind": "albert", "mode": "block", "list_path": "", "layout": "albert", "n_layers": natural,
            "prelude": 0, "core": inner,
            "coda": 0, "core_src": [0], "core_groups": [[0]], "core_init": "shared", "natural_loops": natural,
            "loops": ctrl.loops,
            "loops_min": ctrl.loops_min, "injection": ctrl.injection, "unique_layers": inner,
            "note": "ALBERT は元から重み共有で事前学習されているため、層の分割は行わずループ回数だけを変えます"}
    return ctrl, info


# ---------------------------------------------------------------- エンコーダ

class LoopedHFEncoder(nn.Module):
    """ループ化した事前学習エンコーダ + プーリング。HFEncoder と同じ入出力。"""

    def __init__(self, model: nn.Module, ctrl: LoopControl, info: dict, pooling: str = "cls", freeze: str = "none"):
        super().__init__()
        self.model = model
        self.loop = ctrl
        self.info = info
        self.pooling = pooling
        self.out_dim = int(getattr(model.config, "hidden_size", None) or model.config.d_model)
        if freeze in ("embeddings", "prelude"):
            self._freeze(freeze == "prelude")

    def _freeze(self, with_prelude: bool) -> None:
        emb = getattr(self.model, "embeddings", None)
        if not isinstance(emb, nn.Module):
            emb = self.model.get_input_embeddings()
        for p in emb.parameters():
            p.requires_grad_(False)
        if with_prelude:
            for layer in self.loop.prelude_layers:
                for p in layer.parameters():
                    p.requires_grad_(False)

    def fast_parameters(self) -> list[nn.Parameter]:
        """新しく足したパラメータ（注入ゲート）。事前学習済みの重みより高い学習率で学習する。"""
        return [self.loop.inj_gate] if self.loop.inj_gate is not None else []

    @property
    def core(self) -> LoopControl:
        return self.loop

    @property
    def loops_eval(self) -> int:
        return self.loop.loops_eval

    def set_loops(self, r: int) -> None:
        self.loop.set_loops(r)

    def loop_eval_max(self, requested: int = 0) -> int:
        return loop_eval_max(self.loop.loops, requested)

    def depth(self, loops: int | None = None) -> int:
        i = self.info
        return i["prelude"] + i["core"] * int(loops or self.loop.loops) + i["coda"]

    def forward(self, batch: dict) -> torch.Tensor:
        kwargs = {"input_ids": batch["input_ids"], "attention_mask": batch["attention_mask"]}
        if "token_type_ids" in batch:
            kwargs["token_type_ids"] = batch["token_type_ids"]
        self.loop.override = batch.get("loops")
        try:
            out = self.model(**kwargs)
        finally:
            self.loop.override = None
        last = out.last_hidden_state
        if self.pooling == "mean":
            return masked_mean(last, batch["attention_mask"])
        return last[:, 0]


def loop_eval_max(loops: int, requested: int = 0) -> int:
    """ループ回数の曲線を測る上限。事前学習モデルは 1 回が重いので、学習時の 1.5 倍程度までにする。"""
    return max(4, loops + max(2, loops // 2), int(requested or 0))


def loop_kwargs(hp: dict) -> dict:
    """ハイパーパラメータ辞書から apply_looping の引数を取り出す。"""
    return {
        "layout": hp.get("layout", "deepen"),
        "prelude": int(hp.get("prelude_layers", 2)), "core": int(hp.get("core_layers", 2)),
        "coda": int(hp.get("coda_layers", 2)), "loops": int(hp.get("loops", 0) or 0),
        "loops_min": int(hp.get("loops_min", 0) or 0), "loops_eval": int(hp.get("loops_eval", 0) or 0),
        "backprop_loops": int(hp.get("backprop_loops", 0) or 0), "injection": hp.get("injection", "none"),
        "core_init": hp.get("core_init", "stepwise"),
    }


def restore_kwargs(info: dict, hp: dict) -> dict:
    """保存した run の loop 情報から、同じ構造を再現する apply_looping の引数。"""
    layered = info.get("kind") == "layers"
    return {
        "prelude": int(info["prelude"]), "core": len(info["core_src"]) if layered else 1,
        "coda": int(info["coda"]), "loops": int(info["loops"]), "loops_min": int(info.get("loops_min", 0) or 0),
        "loops_eval": int(hp.get("loops_eval", 0) or 0), "backprop_loops": 0,
        "injection": info.get("injection", "none"), "core_init": "contiguous", "layout": "custom",
        "core_src": list(info["core_src"]) if layered else None,
        # 重みが方式に依らない並びで保存されていれば、保存時の方式を先に試し、だめなら他方（transformers の版が
        # 変わると使える方式が変わることがある）。古い保存形式は保存時の方式でしか読めない
        "prefer": info.get("mode") if layered else None,
        "mode": info.get("mode") if (layered and info.get("state_layout") != "canonical") else None,
    }


def _remap_state(state: dict, info: dict, prefix: str, to_block: bool) -> dict:
    """層リストの重みキーを、方式に依らない並び（層番号 0..p+k+c-1）と block の並びの間で付け替える。

    block は [prelude..., LoopBlock(core), coda...] なので、コアは <p>.layers.<j>、coda は p+1+i 番になる。
    """
    if info.get("kind") != "layers":
        return state
    head = prefix + info["list_path"] + "."
    p, k = int(info["prelude"]), len(info["core_src"])
    out = {}
    for key, value in state.items():
        if not key.startswith(head):
            out[key] = value
            continue
        idx, _, tail = key[len(head):].partition(".")
        i = int(idx)
        if to_block:
            if i < p:
                new = f"{i}.{tail}"
            elif i < p + k:
                new = f"{p}.layers.{i - p}.{tail}"
            else:
                new = f"{i - k + 1}.{tail}"
        elif i < p:
            new = f"{i}.{tail}"
        elif i == p:
            j, _, rest = tail[len("layers."):].partition(".")
            new = f"{p + int(j)}.{rest}"
        else:
            new = f"{i - 1 + k}.{tail}"
        out[head + new] = value
    return out


def canonical_state(state: dict, info: dict, prefix: str = "") -> dict:
    """保存用: 重みキーを差し替え方（block / sequence）に依らない並びにする。prefix は model までのキー接頭辞。"""
    return _remap_state(state, info, prefix, to_block=False) if info.get("mode") == "block" else state


def localize_state(state: dict, info: dict, prefix: str = "") -> dict:
    """読み込み用: canonical_state の並びを、いま組み込まれている差し替え方の並びに直す。"""
    return _remap_state(state, info, prefix, to_block=True) if info.get("mode") == "block" else state


def describe(info: dict) -> str:
    """ログ・画面用の 1 行説明。"""
    if info.get("kind") == "albert":
        return f"ALBERT（共有層グループ）× {info['loops']} ループ（元の深さ {info['natural_loops']}）"
    lo = f"{info['loops_min']}〜{info['loops']}" if info["loops_min"] < info["loops"] else str(info["loops"])
    if info["core_init"] == "average":                   # 例: 元の第 3・5・7・9 層の平均 / 第 4・6・8・10 層の平均
        src = " / ".join("第 " + "・".join(str(i + 1) for i in g) + " 層の平均"
                         for g in info.get("core_groups") or [[i] for i in info["core_src"]])
        origin = f"元の{src}"
    else:
        init = {"stepwise": "・等間隔", "contiguous": "・先頭側", "late": "・末尾側"}.get(info["core_init"], "")
        origin = "元の第 " + ",".join(str(i + 1) for i in info["core_src"]) + f" 層{init}"
    return (f"{info['n_layers']} 層 → prelude {info['prelude']} 層 → コア {info['core']} 層（{origin}）× {lo} ループ"
            f" → coda {info['coda']} 層（固有の層 {info['unique_layers']} / {info['n_layers']}）")

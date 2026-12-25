"""テスト用の極小モデルをローカルに作る（HF Hub には接続しない）。"""
from __future__ import annotations

from pathlib import Path


def make_tiny_bert(out: Path, texts: list[str], layers: int = 1) -> str:
    """ランダム初期化の極小 BERT + 文字単位 WordPiece トークナイザをローカルに保存。"""
    from tokenizers import BertWordPieceTokenizer
    from transformers import BertConfig, BertModel, PreTrainedTokenizerFast

    out.mkdir(parents=True, exist_ok=True)
    chars = sorted({ch for t in texts for ch in t if not ch.isspace()})
    vocab = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"] + chars + [f"##{c}" for c in chars]
    (out / "vocab.txt").write_text("\n".join(vocab) + "\n", encoding="utf-8")
    bwp = BertWordPieceTokenizer(vocab=str(out / "vocab.txt"), lowercase=False)
    tok = PreTrainedTokenizerFast(tokenizer_object=bwp._tokenizer, unk_token="[UNK]", pad_token="[PAD]",
                                  cls_token="[CLS]", sep_token="[SEP]", mask_token="[MASK]", model_max_length=128)
    tok.save_pretrained(str(out))
    cfg = BertConfig(vocab_size=len(vocab), hidden_size=32, num_hidden_layers=layers, num_attention_heads=2,
                     intermediate_size=64, max_position_embeddings=128)
    BertModel(cfg).save_pretrained(str(out))
    return str(out)

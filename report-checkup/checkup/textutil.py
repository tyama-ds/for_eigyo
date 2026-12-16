"""文字列の小道具（Doc Vault の textutil.py から、正規化と LLM の JSON の取り出しだけを写したもの）。"""
from __future__ import annotations

import json
import re
import unicodedata


def normalize_text(text: str) -> str:
    """抽出テキストの正規化: NFKC（全角英数→半角等）・制御文字除去・空白の整理。"""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"[\x01-\x08\x0b\x0c\x0e-\x1f]", " ", text)
    text = re.sub(r"[ \t　]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_FULLWIDTH_JSON = str.maketrans({
    "”": '"', "“": '"', "〝": '"', "〟": '"', "″": '"',
    "’": "'", "‘": "'",
    "：": ":", "，": ",",
    "｛": "{", "｝": "}", "［": "[", "］": "]",
})


def _scan_json(text: str):
    start = next((i for i, ch in enumerate(text) if ch in "[{"), None)
    if start is None:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "[{":
            depth += 1
        elif ch in "]}":
            depth -= 1
            if depth == 0:
                candidate = text[start:i + 1]
                for attempt in (candidate, re.sub(r",\s*([\]}])", r"\1", candidate)):
                    try:
                        return json.loads(attempt)
                    except ValueError:
                        continue
                return None
    return None


def extract_json(text: str):
    """LLM 応答から最初の JSON オブジェクト/配列を取り出す。失敗時 None。

    コードフェンス・前後の説明文・末尾カンマ・全角記号に耐える。
    """
    if not text:
        return None
    text = re.sub(r"```(?:json)?", "", text)
    translated = text.translate(_FULLWIDTH_JSON)
    first = next((i for i, ch in enumerate(text) if ch in "[{"), len(text))
    first_t = next((i for i, ch in enumerate(translated) if ch in "[{"), len(translated))
    for candidate in ((translated, text) if first_t < first else (text, translated)):
        result = _scan_json(candidate)
        if result is not None:
            return result
    return None



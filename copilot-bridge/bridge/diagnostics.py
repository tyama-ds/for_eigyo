"""回答経路の比較用。本文、会話のアドレス、ファイル名は診断に含めない。"""

import hashlib


def measure(text: str) -> dict:
    """JSON の外枠を除いた回答文字列を、改行やエスケープも変更せずに測る。"""
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "chars": len(text), "backslashes": text.count("\\")}


def record_read(trace: dict | None, source: str, text: str, dom: str | None = None) -> str:
    if trace is not None:
        # 暖機や分割送信では最後の投稿の読み取りだけを残す。
        trace.clear()
        trace.update(source=source, read=measure(text))
        if source == "clipboard":
            trace["clipboard"] = trace["read"]
            if dom:
                trace["dom"] = measure(dom)
        elif source in ("dom", "recovered_dom"):
            trace["dom"] = trace["read"]
    return text

"""読んだ段落を使い回す（v0.26.0・調査 第 5 段 5-2）。

同じ段落（中身のハッシュ）を、同じ問い・同じ形・同じ LLM（プロファイルとモデル）で読んだことがあれば、LLM に
読ませ直さず、そのとき LLM が返した事実（主張・引用・値や日付）・まだ分からないこと・検索語を使う。
- 問いの鍵（qkey）は research.read_key が作る: テーマと観点の問い（比較表は対象と項目の組、時系列は対象と期間）。
  空白・句読点・全角半角の違いは無視する。似た問い（言葉が少し違う）は別の問いとみなす
- 引用はいまの本文でもう一度確かめる（呼ぶ側。文字の照合なので LLM は 0 回）
- 段落の本文は持たず、ハッシュだけ残す。文書を消したら、その文書の記録も消す（db.delete_doc_data）
- 調査を消しても記録は残る（ほかの調査が使い回せるように）。設定 › 調査 で件数を見て、まとめて消せる
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata

from . import db

_STRIP = re.compile(r"[\s「」『』\"'“”‘’（）()、。，．,.・:：;；!！?？\[\]［］【】]")
_PART = 400                  # IN (…) に一度に渡すハッシュの数
ROW_KEYS = ("claim", "quote", "target", "item", "value", "date", "event")


def chunk_hash(text: str) -> str:
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()[:16]


def norm(s) -> str:
    """問いを比べる形: 空白・句読点・括弧・全角半角の違いを無視する。"""
    return _STRIP.sub("", unicodedata.normalize("NFKC", str(s or ""))).lower()


def key(parts) -> str:
    return hashlib.sha1("\x1f".join(norm(p) for p in parts).encode("utf-8")).hexdigest()[:20]


def llm_key(prof: str, model: str) -> str:
    return f"{prof or ''}:{model or ''}"


def clean_rows(rows) -> list[dict]:
    """残す形: 事実ごとに主張・引用・値や日付だけ（段落の番号は外す）。"""
    out = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict):
            out.append({k: str(row[k])[:500] for k in ROW_KEYS if row.get(k) not in (None, "")})
    return out


def lookup(qkey: str, llm: str, chunks: list[dict]) -> dict[str, dict]:
    """読み済みの段落（段落の id → 記録）。記録には rows・missing・query・at・research_id・title（読んだ調査の名前）。"""
    by_hash: dict[str, list[str]] = {}
    for c in chunks:
        by_hash.setdefault(chunk_hash(c.get("text") or ""), []).append(c["id"])
    hs = list(by_hash)
    out: dict[str, dict] = {}
    for i in range(0, len(hs), _PART):
        part = hs[i:i + _PART]
        rows = db.query("SELECT m.chunk_hash, m.rows, m.missing, m.query, m.at, m.research_id, "
                        "COALESCE(r.title, '') AS title FROM research_memo m "
                        "LEFT JOIN research r ON r.id = m.research_id "
                        f"WHERE m.qkey=? AND m.llm=? AND m.chunk_hash IN ({','.join('?' * len(part))})",
                        (qkey, llm, *part))
        for row in rows:
            try:
                got = json.loads(row["rows"] or "[]")
            except ValueError:
                continue
            rec = {"rows": got if isinstance(got, list) else [], "missing": row["missing"], "query": row["query"],
                   "at": float(row["at"] or 0), "research_id": row["research_id"], "title": row["title"]}
            for cid in by_hash.get(row["chunk_hash"]) or []:
                out[cid] = rec
    return out


def known_keys(llm: str, qkeys) -> set[str]:
    """記録のある問いの鍵（見込みで、記録の無い観点は検索しない）。"""
    qs = sorted({q for q in qkeys if q})
    have: set[str] = set()
    for i in range(0, len(qs), _PART):
        part = qs[i:i + _PART]
        have.update(r["qkey"] for r in db.query(
            f"SELECT DISTINCT qkey FROM research_memo WHERE llm=? AND qkey IN ({','.join('?' * len(part))})",
            (llm, *part)))
    return have


def save(qkey: str, llm: str, form: str, question: str, per_chunk: list[tuple[dict, list[dict]]],
         missing: str, query: str, rid: str) -> None:
    """読めた段落の結果を残す（同じ段落・問い・LLM の記録は新しい読みで置き換える）。"""
    if not per_chunk:
        return
    t = db.now()
    db.write_many([("INSERT OR REPLACE INTO research_memo(qkey,chunk_hash,llm,form,question,rows,missing,query,doc_id,"
                    "research_id,at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (qkey, chunk_hash(c.get("text") or ""), llm, form, str(question or "")[:300],
                     json.dumps(clean_rows(rows), ensure_ascii=False), str(missing or "")[:300],
                     str(query or "")[:200], c.get("doc_id") or "", rid, t))
                   for c, rows in per_chunk])


def forget_doc(doc_id: str) -> None:
    """文書を消すとき: その文書の読みの記録を消す。ただし同じ名前の文書（差し替えた新しい版）に同じ中身の段落が
    あれば、その記録は新しい版に付け替えて残す（変わっていない段落は、差し替えたあとも読み直さない）。"""
    hs = {r["chunk_hash"] for r in db.query("SELECT DISTINCT chunk_hash FROM research_memo WHERE doc_id=?", (doc_id,))}
    if not hs:
        return
    doc = db.one("SELECT filename, title FROM documents WHERE id=?", (doc_id,))
    keep: dict[str, str] = {}
    if doc:
        for o in db.query("SELECT c.doc_id, c.text FROM chunks c JOIN documents d ON d.id = c.doc_id "
                          "WHERE d.id != ? AND (d.filename = ? OR d.title = ?)", (doc_id, doc["filename"], doc["title"])):
            h = chunk_hash(o["text"] or "")
            if h in hs:
                keep.setdefault(h, o["doc_id"])
    db.write_many([("UPDATE research_memo SET doc_id=? WHERE doc_id=? AND chunk_hash=?", (nd, doc_id, h))
                   for h, nd in keep.items()] + [("DELETE FROM research_memo WHERE doc_id=?", (doc_id,))])


def stats() -> dict:
    """設定 › 調査 に出す件数: 記録（段落 × 問い × LLM）・段落・問い・文書の数と、いちばん古い記録の日時。"""
    row = db.one("SELECT COUNT(*) AS n, COUNT(DISTINCT chunk_hash) AS chunks, COUNT(DISTINCT qkey) AS questions, "
                 "COUNT(DISTINCT doc_id) AS docs, MIN(at) AS oldest, MAX(at) AS newest FROM research_memo")
    return {"count": int(row["n"] or 0), "chunks": int(row["chunks"] or 0), "questions": int(row["questions"] or 0),
            "docs": int(row["docs"] or 0), "oldest": float(row["oldest"] or 0), "newest": float(row["newest"] or 0)}


def clear() -> int:
    """読みの記録をすべて消す（止まった調査の［続きから］に使う、調査ごとの読めた段落は消さない）。"""
    n = stats()["count"]
    db.write("DELETE FROM research_memo")
    return n

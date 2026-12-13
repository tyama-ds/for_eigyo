"""GraphRAG Zero の索引（試作。取り込み・検索で LLM 0 回）。

RAG Orchestrator の GraphRAG Zero と同じ作り方（zerocore.py。両方で同じ内容）で、取り込んだ全文書の段落から
語の共起グラフ（NPMI）を作り、質問のときは段落の関連を LLM ではなく点数で確かめる。点数の重みは、
RAG Orchestrator の GraphRAG-Zlearning で学習した重み（JSON）を読み込めば、それに置き換わる
（Doc Vault では学習しない）。読み込んでいなければ Zero の固定の重み。

  - 索引: data/zero/index.json（段落の集合が変わったら作り直す。作り直しはバックグラウンド）
  - 学習した重み: data/zero/weights.json（設定 › RAG の設定 › GraphRAG Zero で読み込む / 戻す）

グラフは段落の集合全体の数え上げ（NPMI）で作るため、文書を足すと全体を作り直す（3,000 段落で約 5 秒）。
作り直しのあいだの質問は、前の索引（足した文書を含まない）で答える。
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path

from . import db, zerocore
from .zero import RELEVANCE_WEIGHTS

INDEX_VERSION = 1


def _dir() -> Path:
    return db.DATA_DIR / "zero"


def _index_file() -> Path:
    return _dir() / "index.json"


def _weights_file() -> Path:
    return _dir() / "weights.json"


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- 段落

def signature() -> str:
    """段落の集合の目印（段落の ID と本文の長さ・見出し・文書のタイトル）。変われば索引を作り直す。"""
    h = hashlib.sha256()
    for r in db.query("SELECT c.id, LENGTH(c.text) AS n, c.heading, d.title FROM chunks c "
                      "JOIN documents d ON d.id=c.doc_id ORDER BY c.id"):
        h.update(f"{r['id']}\t{r['n']}\t{r['heading']}\t{r['title']}\n".encode("utf-8"))
    return h.hexdigest()[:16]


def corpus_chunks() -> list[dict]:
    """取り込んだ全文書の段落（zerocore のチャンクの形）。見出しは本文の先頭に付ける。"""
    out = []
    for r in db.query("SELECT c.id, c.doc_id, c.heading, c.text, d.title FROM chunks c "
                      "JOIN documents d ON d.id=c.doc_id ORDER BY c.doc_id, c.ord"):
        text = r["text"] or ""
        if r["heading"] and not text.lstrip().startswith(r["heading"]):
            text = f"{r['heading']}\n{text}"
        if text.strip():
            out.append({"id": r["id"], "doc_id": r["doc_id"], "doc_title": r["title"], "text": text})
    return out


# ---------------------------------------------------------------- 索引

class ZeroIndex:
    """索引の読み込み・作り直し（同時に 1 つだけ。作り直しはバックグラウンドの thread）。"""

    def __init__(self):
        self.lock = threading.RLock()
        self.index: dict | None = None
        self.sig = ""
        self.loaded_for: str | None = None
        self.building = False
        self.thread: threading.Thread | None = None
        self.error = ""
        self.doc_pos: dict[str, list[int]] = {}

    def _set(self, index: dict | None, sig: str) -> None:
        self.index, self.sig = index, sig
        self.doc_pos = {}
        for i, c in enumerate((index or {}).get("chunks") or []):
            self.doc_pos.setdefault(c["doc_id"], []).append(i)

    def _load_saved(self) -> None:
        if self.loaded_for == str(db.DATA_DIR):
            return
        self.loaded_for = str(db.DATA_DIR)
        self._set(None, "")
        saved = _read(_index_file())
        if (isinstance(saved, dict) and saved.get("version") == INDEX_VERSION
                and (saved.get("index") or {}).get("stats", {}).get("feature_version") == zerocore.FEATURE_VERSION):
            self._set(saved["index"], saved.get("signature", ""))

    def build_now(self) -> dict | None:
        """今の段落で作り直して保存する（段落が無ければ索引を消す）。"""
        sig = signature()
        chunks = corpus_chunks()
        started = time.time()
        index = None
        if chunks:
            try:
                index = zerocore.build(chunks)
            except ValueError as e:
                with self.lock:
                    self.error = str(e)
                index = None
        if index is not None:
            index["built_at"] = time.time()
            index["stats"]["seconds"] = round(time.time() - started, 2)
            index["stats"]["documents"] = len({c["doc_id"] for c in chunks})
            _write(_index_file(), {"version": INDEX_VERSION, "signature": sig, "index": index})
        else:
            try:
                _index_file().unlink()
            except OSError:
                pass
        with self.lock:
            self._set(index, sig)
            if index is not None:
                self.error = ""
        return index

    def rebuild_async(self) -> bool:
        """バックグラウンドで作り直す。すでに作り直し中なら何もしない（False）。"""
        with self.lock:
            if self.building:
                return False
            self.building = True

        def run():
            try:
                self.build_now()
            except Exception as e:  # noqa: BLE001  作り直しの失敗は画面に出す（相談は前の索引で続ける）
                with self.lock:
                    self.error = f"{type(e).__name__}: {e}"
            finally:
                with self.lock:
                    self.building = False

        self.thread = threading.Thread(target=run, name="zero-index", daemon=True)
        self.thread.start()
        return True

    def get(self) -> tuple[dict | None, bool]:
        """質問に使う索引と、それが古いか（作り直し中）。

        索引が無ければその場で作る（初回だけ数秒）。段落の集合が変わっていれば、前の索引を返しつつ
        バックグラウンドで作り直す。
        """
        with self.lock:
            self._load_saved()
            index, sig, building = self.index, self.sig, self.building
        current = signature()
        if index is None:
            self.rebuild_async()
            if self.thread:
                self.thread.join(timeout=120)
            with self.lock:
                return self.index, self.building
        if sig != current:
            self.rebuild_async()
            return index, True
        return index, building

    def positions(self, allowed_docs: set[str]) -> set[int]:
        with self.lock:
            return {i for d in allowed_docs for i in self.doc_pos.get(d, [])}

    def status(self) -> dict:
        with self.lock:
            self._load_saved()
            st = dict((self.index or {}).get("stats") or {})
            built_at = (self.index or {}).get("built_at")
            return {"built": self.index is not None, "building": self.building, "error": self.error,
                    "built_at": built_at, "stats": st}


ZERO = ZeroIndex()


# ---------------------------------------------------------------- 学習した重み（RAG Orchestrator で学習）

_weights_cache: dict = {"path": None, "mtime": None, "doc": None}
_wlock = threading.Lock()


def active_weights() -> dict | None:
    """読み込んだ学習した重み。無ければ None（Zero の固定の重みで判定する）。"""
    path = _weights_file()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return None
    with _wlock:
        if _weights_cache["path"] == str(path) and _weights_cache["mtime"] == mtime:
            return _weights_cache["doc"]
        try:
            doc = zerocore.validate_weights(_read(path))
        except ValueError:
            doc = None
        _weights_cache.update(path=str(path), mtime=mtime, doc=doc)
        return doc


def set_weights(doc) -> dict:
    """学習した重み（RAG Orchestrator の「重みを書き出す」の JSON）を確かめて保存する。おかしければ ValueError。"""
    doc = zerocore.validate_weights(doc)
    with _wlock:
        _write(_weights_file(), doc)
    return doc


def reset_weights() -> None:
    with _wlock:
        try:
            _weights_file().unlink()
        except OSError:
            pass


def scorer() -> dict:
    doc = active_weights()
    return zerocore.fixed_scorer() if doc is None else zerocore.weights_scorer(doc)


def weights_info() -> dict:
    doc = active_weights()
    if doc is None:
        return {"active": False, "label": "固定の重み（GraphRAG Zero と同じ）",
                "weights": dict(RELEVANCE_WEIGHTS), "threshold": zerocore.RELEVANCE_MIN}
    return {"active": True, "label": zerocore.weights_scorer(doc)["label"],
            "weights": doc["weights"], "bias": doc["bias"], "threshold": doc["threshold"],
            "teacher": doc.get("teacher"), "trained": doc.get("trained"),
            "metrics": {k: (doc.get("metrics") or {}).get(k) for k in ("baseline", "learned")}}


# ---------------------------------------------------------------- 検索

def search(question: str, allowed_docs: set[str], *, qvec: list[float] | None = None,
           space: str | None = None) -> dict:
    """相談先の文書だけを候補に、段落の関連を点数で確かめる（LLM 0 回）。

    戻り値: ranked（[(段落 ID, 点数)] 残した順）・removed（基準未満で外した段落 ID）・detail（検索の流れ）・
    stale（索引の作り直し中で、足した文書がまだ入っていない）・error。
    """
    index, stale = ZERO.get()
    if index is None:
        return {"ranked": [], "removed": [], "detail": None, "stale": stale,
                "error": ZERO.error or "段落がありません"}
    allowed = ZERO.positions(allowed_docs)
    chunk_vecs = _vectors_for(index, space) if qvec and space else None
    p = zerocore.plan(index, question, scorer(), allowed=allowed,
                      query_vec=qvec if chunk_vecs else None, chunk_vecs=chunk_vecs)
    chunks = index["chunks"]
    detail = zerocore.plan_detail(index, p)
    detail["candidates"] = {chunks[c["pos"]]["id"]: {"score": c["score"], "feats": c["feats"]}
                            for c in p["candidates"]}
    return {"ranked": [(chunks[c["pos"]]["id"], c["score"]) for c in p["kept"]],
            "removed": [chunks[i]["id"] for i in p["removed_pos"]],
            "detail": detail, "stale": stale, "error": ""}


_vec_cache: dict = {"key": None, "vecs": None}


def _vectors_for(index: dict, space: str) -> list[list[float]] | None:
    """索引の段落の順に並べた埋め込み（無い段落は空）。埋め込みのある段落が無ければ None。"""
    from .retrieval import INDEX
    vi = INDEX.vectors.get(space)
    if vi is None or not len(vi):
        return None
    key = (id(index), space, len(vi))
    if _vec_cache["key"] == key:
        return _vec_cache["vecs"]
    by_id = dict(zip(vi.keys, vi.vecs))
    vecs = [by_id.get(c["id"], []) for c in index["chunks"]]
    if not any(vecs):
        vecs = None
    _vec_cache.update(key=key, vecs=vecs)
    return vecs

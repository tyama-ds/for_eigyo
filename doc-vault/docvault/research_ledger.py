"""事実の台帳（v0.20.0・第 4 段 4-2）: すべての調査の事実を 1 つの台帳にまとめ、人の確かめ（誤り・人が確かめた）を
調査をまたいで伝える。LLM は使わない（0 回）。

- 同じ事実: 同じ文書の同じ引用（空白・句読点・全角半角・大文字小文字の違いは無視）。鍵（research_facts.ledger）は
  文書と正規化した引用から作るので、段落の切り方が変わっても同じ事実になる。近い引用（v0.19.0）は本文の言葉
  （near.span）で鍵を作る（LLM の言葉が少し違っても、本文の同じ所なら同じ事実）。
- 印は台帳の事実に付ける（fact_marks）。どの報告書から付けても外しても同じになる。
  - 誤り: その鍵を持つすべての調査の事実に写す（research_facts.wrong。執筆・書き直しの材料から外れ、文に黄色の印）。
    「この調査では誤りではない」（fact_skips）とした調査には写さない。どの調査から外しても、すべての調査で外れる。
  - 人が確かめた: 誰・いつ・どの調査でを残す。ほかの調査では、同じ事実が落ちていれば［使う］の候補の先頭に
    「ほかの調査で〇〇が確かめた」を付けて出す（自動では使わない）。
  - 元の文書が変わった: 文書が差し替わり（同じフォルダ・同じファイル名か題名の新しい文書）、新しい文書の本文に
    引用が無い。その事実を使うすべての報告書に印を付ける。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import unicodedata
from collections import defaultdict

from . import db

MARKS = ("wrong", "checked", "near", "dropped", "changed")
MARK_LABELS = {"wrong": "誤り", "checked": "人が確かめた", "near": "近い引用", "dropped": "落ちた",
               "changed": "元の文書が変わった"}
_CHUNK = 400                  # SQL の ? の数の上限より少なく


def norm(s: str) -> str:
    """鍵・言葉で探すための正規化: 全角半角（NFKC）・大文字小文字をそろえ、空白・句読点・記号の括弧などを除く。"""
    s = unicodedata.normalize("NFKC", s or "").lower()
    return "".join(c for c in s if unicodedata.category(c)[0] not in "PZC")


def _data(f: dict) -> dict:
    d = f.get("data")
    if isinstance(d, str):
        try:
            d = json.loads(d or "{}")
        except ValueError:
            d = {}
    return d if isinstance(d, dict) else {}


def basis_quote(f: dict) -> str:
    """鍵の元にする引用: 近い引用は本文の言葉（near.span）、それ以外は引用。"""
    near = _data(f).get("near") or {}
    return str(near.get("span") or f.get("quote") or "")


def key_of(f: dict) -> str:
    """台帳の鍵: 文書 + 正規化した引用（引用が無ければ主張）。"""
    basis = norm(basis_quote(f)) or "claim:" + norm(f.get("claim") or "")
    return "k" + hashlib.sha1(f"{f.get('doc_id') or ''}\0{basis}".encode("utf-8")).hexdigest()[:16]


def _parts(keys) -> list[list[str]]:
    keys = sorted({k for k in keys if k})
    return [keys[i:i + _CHUNK] for i in range(0, len(keys), _CHUNK)]


# ---------------------------------------------------------------- 鍵を埋める・移し替え

def ensure_keys() -> int:
    """鍵の無い事実（v0.19 までの事実・テストで直に入れた事実）に鍵を付け、台帳の誤りの印を写す。"""
    rows = db.query("SELECT id, research_id, doc_id, quote, claim, data FROM research_facts WHERE ledger=''")
    if not rows:
        return 0
    db.executemany("UPDATE research_facts SET ledger=? WHERE id=?", [(key_of(dict(r)), r["id"]) for r in rows])
    for rid in {r["research_id"] for r in rows}:
        apply(rid)
    return len(rows)


def migrate() -> bool:
    """一度だけ（meta の ledger_v1）: 鍵を埋め、事実に付いていた印（誤り・人が確かめた）を台帳へ移して、
    誤りの印をほかの調査の同じ事実にも写す。移したら True。"""
    if db.one("SELECT 1 FROM meta WHERE key='ledger_v1'"):
        return False
    with db._write_lock:
        if db.one("SELECT 1 FROM meta WHERE key='ledger_v1'"):
            return False
        rows = db.query("SELECT id, doc_id, quote, claim, data FROM research_facts WHERE ledger=''")
        if rows:
            db.executemany("UPDATE research_facts SET ledger=? WHERE id=?", [(key_of(dict(r)), r["id"]) for r in rows])
        t = db.now()
        seen: set[str] = set()
        for r in db.query("SELECT research_id, ledger, doc_id, claim, wrong_by, wrong_at FROM research_facts "
                          "WHERE wrong=1 AND ledger!='' ORDER BY wrong_at, rowid"):
            if r["ledger"] in seen:
                continue
            seen.add(r["ledger"])
            db.write("INSERT INTO fact_marks(key,doc_id,wrong,wrong_by,wrong_at,wrong_from,wrong_claim,updated_at) "
                     "VALUES(?,?,1,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET wrong=1, wrong_by=excluded.wrong_by, "
                     "wrong_at=excluded.wrong_at, wrong_from=excluded.wrong_from, wrong_claim=excluded.wrong_claim, "
                     "updated_at=excluded.updated_at",
                     (r["ledger"], r["doc_id"], r["wrong_by"], r["wrong_at"] or t, r["research_id"], r["claim"][:300], t))
        refresh_checked([r["ledger"] for r in db.query(
            "SELECT DISTINCT ledger FROM research_facts WHERE checked_at>0 AND ledger!=''")])
        sync(seen)
        db.write("INSERT OR REPLACE INTO meta(key,value) VALUES('ledger_v1','1')")
    return True


def ready() -> None:
    """台帳を使う前に: 移し替え（一度だけ）と、鍵の無い事実の鍵。"""
    if not migrate():
        ensure_keys()


# ---------------------------------------------------------------- 印を事実へ写す

_WRONG_SET = ("UPDATE research_facts SET wrong=1, "
              "wrong_by=(SELECT m.wrong_by FROM fact_marks m WHERE m.key=research_facts.ledger), "
              "wrong_at=(SELECT m.wrong_at FROM fact_marks m WHERE m.key=research_facts.ledger) "
              "WHERE {where} AND wrong=0 AND ledger IN (SELECT key FROM fact_marks WHERE wrong=1) "
              "AND NOT EXISTS (SELECT 1 FROM fact_skips s WHERE s.key=research_facts.ledger "
              "AND s.research_id=research_facts.research_id)")
_WRONG_CLEAR = ("UPDATE research_facts SET wrong=0, wrong_by='', wrong_at=0 WHERE {where} AND wrong=1 "
                "AND (ledger NOT IN (SELECT key FROM fact_marks WHERE wrong=1) OR EXISTS (SELECT 1 FROM fact_skips s "
                "WHERE s.key=research_facts.ledger AND s.research_id=research_facts.research_id))")


def sync(keys) -> None:
    """台帳の誤りの印を、その鍵を持つすべての調査の事実へ写す（切り離した調査には写さない・外れた印は外す）。"""
    for part in _parts(keys):
        where = f"ledger IN ({','.join('?' * len(part))})"
        db.write_many([(_WRONG_SET.format(where=where), tuple(part)), (_WRONG_CLEAR.format(where=where), tuple(part))])


def apply(rid: str) -> None:
    """新しく見つけた事実に、台帳の誤りの印を写す（ほかの調査で誤りと印を付けた事実は、この調査でも使わない）。"""
    db.write(_WRONG_SET.format(where="research_id=? AND ledger!=''"), (rid,))


def is_wrong(key: str) -> bool:
    m = db.one("SELECT wrong FROM fact_marks WHERE key=?", (key,)) if key else None
    return bool(m and m["wrong"])


def mark(key: str) -> dict:
    m = db.one("SELECT * FROM fact_marks WHERE key=?", (key,)) if key else None
    return dict(m) if m else {}


def set_wrong(rid: str, facts: list[dict], by: str, at: float, claim: str) -> None:
    """誤りの印を台帳に付ける（すでに付いていれば、最初に付けた人・調査のまま）。この調査の切り離しは消す。"""
    keys = {f.get("ledger") or key_of(f): f for f in facts}
    with db._write_lock:
        for k, f in keys.items():
            if is_wrong(k):
                continue
            db.write("INSERT INTO fact_marks(key,doc_id,wrong,wrong_by,wrong_at,wrong_from,wrong_claim,updated_at) "
                     "VALUES(?,?,1,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET wrong=1, wrong_by=excluded.wrong_by, "
                     "wrong_at=excluded.wrong_at, wrong_from=excluded.wrong_from, wrong_claim=excluded.wrong_claim, "
                     "updated_at=excluded.updated_at", (k, f.get("doc_id") or "", by, at, rid, (claim or "")[:300], at))
        for part in _parts(keys):
            db.write(f"DELETE FROM fact_skips WHERE research_id=? AND key IN ({','.join('?' * len(part))})",
                     (rid, *part))
    sync(keys)


def clear_wrong(keys) -> None:
    """誤りの印を外す（どの調査から外しても、すべての調査で外れる。切り離しも消す）。"""
    with db._write_lock:
        for part in _parts(keys):
            q = ",".join("?" * len(part))
            db.write_many([(f"UPDATE fact_marks SET wrong=0, wrong_by='', wrong_at=0, wrong_from='', wrong_claim='', "
                            f"updated_at=? WHERE key IN ({q})", (db.now(), *part)),
                           (f"DELETE FROM fact_skips WHERE key IN ({q})", tuple(part))])
    sync(keys)


def skip(rid: str, keys, by: str, at: float) -> None:
    """この調査では誤りではない: ほかの調査で付いた誤りの印を、この調査だけ切り離す。"""
    db.executemany("INSERT OR REPLACE INTO fact_skips(key,research_id,skip_by,skip_at) VALUES(?,?,?,?)",
                   [(k, rid, by, at) for k in {k for k in keys if k}])
    sync(keys)


def unskip(rid: str, keys) -> None:
    for part in _parts(keys):
        db.write(f"DELETE FROM fact_skips WHERE research_id=? AND key IN ({','.join('?' * len(part))})", (rid, *part))
    sync(keys)


def skipped(rid: str) -> dict[str, dict]:
    return {r["key"]: dict(r) for r in db.query("SELECT key, skip_by, skip_at FROM fact_skips WHERE research_id=?",
                                                 (rid,))}


def refresh_checked(keys) -> None:
    """人が確かめた印: その鍵の事実のうち、いちばん新しく人が確かめて使った事実（無ければ外す）。"""
    t = db.now()
    for k in {k for k in keys if k}:
        row = db.one("SELECT research_id, doc_id, checked_by, checked_at FROM research_facts WHERE ledger=? "
                     "AND checked_at>0 ORDER BY checked_at DESC LIMIT 1", (k,))
        if row:
            db.write("INSERT INTO fact_marks(key,doc_id,checked_by,checked_at,checked_from,updated_at) VALUES(?,?,?,?,?,?) "
                     "ON CONFLICT(key) DO UPDATE SET checked_by=excluded.checked_by, checked_at=excluded.checked_at, "
                     "checked_from=excluded.checked_from, updated_at=excluded.updated_at",
                     (k, row["doc_id"], row["checked_by"], row["checked_at"], row["research_id"], t))
        else:
            db.write("UPDATE fact_marks SET checked_by='', checked_at=0, checked_from='', updated_at=? "
                     "WHERE key=? AND checked_at>0", (t, k))


def forget(rid: str, keys) -> None:
    """調査を消したとき: 切り離しを消し、人が確かめた印を残りの調査から作り直す（誤りの印は台帳に残る）。"""
    db.write("DELETE FROM fact_skips WHERE research_id=?", (rid,))
    refresh_checked(keys)


# ---------------------------------------------------------------- 元の文書が変わった

_changed_lock = threading.Lock()
_changed_stamp: dict[str, tuple] = {}


def _old_doc_info() -> dict[str, dict]:
    """削除された文書の、版に残した名前（題名・フォルダ・ファイル名）。"""
    out: dict[str, dict] = {}
    for row in db.query("SELECT docs FROM research_versions"):
        try:
            docs = json.loads(row["docs"] or "{}")
        except ValueError:
            continue
        for i, d in (docs or {}).items():
            if isinstance(d, dict):
                out.setdefault(i, d)
    return out


def refresh_changed(force: bool = False) -> int:
    """文書が差し替わって（同じフォルダ・同じファイル名か題名の、新しく取り込んだ文書）、新しい文書の本文に引用が
    無い事実に「元の文書が変わった」の印を付ける（本文にあれば外す）。文書と事実が変わったときだけ調べ直す。
    印を付けた事実の数を返す。"""
    from .research import quote_in
    d = db.one("SELECT COUNT(*) AS n, COALESCE(MAX(updated_at),0) AS t FROM documents")
    f = db.one("SELECT COUNT(*) AS n, COALESCE(MAX(rowid),0) AS m FROM research_facts")
    stamp = (d["n"], d["t"], f["n"], f["m"])
    where = str(db.DATA_DIR)
    if not force and _changed_stamp.get(where) == stamp:
        return -1
    if not _changed_lock.acquire(blocking=force):
        return -1
    try:
        docs = db.list_docs()
        by_id = {x["id"]: x for x in docs}
        named: dict[tuple, list[dict]] = defaultdict(list)
        for x in docs:
            if x["status"] != "ready":
                continue
            if x.get("filename"):
                named[(x["folder"], "f", x["filename"])].append(x)
            if x.get("title"):
                named[(x["folder"], "t", x["title"])].append(x)
        cur = {m["key"]: m["changed_doc"] for m in db.query("SELECT key, changed_doc FROM fact_marks WHERE changed_at>0")}
        old = None
        texts: dict[str, str] = {}
        sets, clears = [], []
        for row in db.query("SELECT ledger, doc_id, quote, claim, data FROM research_facts WHERE origin='vault' "
                            "AND ledger!='' GROUP BY ledger"):
            doc_id, k = row["doc_id"], row["ledger"]
            info = by_id.get(doc_id)
            if info is None:
                old = _old_doc_info() if old is None else old
                info = old.get(doc_id)
            succ = None
            if info:
                folder = info.get("folder") or ""
                since = float(info.get("created_at") or 0) if doc_id in by_id else -1
                cands = {}
                for name in (("f", info.get("filename") or info.get("file") or ""), ("t", info.get("title") or "")):
                    if not name[1]:
                        continue
                    for x in named.get((folder, *name), []):
                        if x["id"] != doc_id and float(x["created_at"] or 0) > since:
                            cands[x["id"]] = x
                if cands:
                    succ = max(cands.values(), key=lambda x: float(x["created_at"] or 0))
            q = basis_quote(dict(row))
            if succ and len(norm(q)) >= 4:
                if succ["id"] not in texts:
                    texts[succ["id"]] = "\n".join(c["text"] for c in db.doc_chunks(succ["id"]))
                if not quote_in(q, texts[succ["id"]]):
                    if cur.get(k) != succ["id"]:
                        sets.append((k, doc_id, succ["id"], succ["title"]))
                    continue
            if k in cur:
                clears.append(k)
        t = db.now()
        if sets:
            db.executemany("INSERT INTO fact_marks(key,doc_id,changed_at,changed_doc,changed_title,updated_at) "
                           "VALUES(?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET changed_at=excluded.changed_at, "
                           "changed_doc=excluded.changed_doc, changed_title=excluded.changed_title, "
                           "updated_at=excluded.updated_at", [(k, o, t, n, title, t) for k, o, n, title in sets])
        if clears:
            db.executemany("UPDATE fact_marks SET changed_at=0, changed_doc='', changed_title='', updated_at=? WHERE key=?",
                           [(t, k) for k in clears])
        _changed_stamp[where] = stamp
        return len(sets)
    finally:
        _changed_lock.release()


# ---------------------------------------------------------------- 報告書の画面へ: 事実ごとの台帳の印

def _titles(ids) -> dict[str, str]:
    out = {}
    for part in _parts(ids):
        for r in db.query(f"SELECT id, title FROM research WHERE id IN ({','.join('?' * len(part))})", tuple(part)):
            out[r["id"]] = r["title"] or "（題の無い調査）"
    return out


def _marks(keys) -> dict[str, dict]:
    out = {}
    for part in _parts(keys):
        for r in db.query(f"SELECT * FROM fact_marks WHERE key IN ({','.join('?' * len(part))})", tuple(part)):
            out[r["key"]] = dict(r)
    return out


def _uses(keys) -> dict[str, int]:
    out = {}
    for part in _parts(keys):
        for r in db.query(f"SELECT ledger, COUNT(DISTINCT research_id) AS n FROM research_facts WHERE ledger IN "
                          f"({','.join('?' * len(part))}) GROUP BY ledger", tuple(part)):
            out[r["ledger"]] = r["n"]
    return out


def for_research(rid: str, facts: list[dict]) -> dict[str, dict]:
    """事実 id → 台帳の印（この報告書の画面に出す分）: 鍵・使っている調査の数・ほかの調査で付いた誤り（誰・いつ・
    どの調査・その調査の主張）と、この調査で切り離したか・ほかの調査で人が確かめた（落ちた事実だけ）・元の文書が
    変わった。"""
    keys = {f.get("ledger") for f in facts if f.get("ledger")}
    if not keys:
        return {}
    marks, uses, skips = _marks(keys), _uses(keys), skipped(rid)
    titles = _titles({m.get("wrong_from") for m in marks.values()} | {m.get("checked_from") for m in marks.values()})
    out = {}
    for f in facts:
        k = f.get("ledger")
        if not k:
            continue
        m = marks.get(k) or {}
        x = {"key": k, "uses": uses.get(k, 1)}
        if m.get("wrong") and m.get("wrong_from") != rid:
            x["wrong"] = {"by": m["wrong_by"], "at": m["wrong_at"], "from": m["wrong_from"],
                          "title": titles.get(m["wrong_from"], "（削除された調査）"), "claim": m["wrong_claim"],
                          "skipped": k in skips}
            if k in skips:
                x["wrong"].update(skip_by=skips[k]["skip_by"], skip_at=skips[k]["skip_at"])
        if m.get("checked_at") and m.get("checked_from") != rid and not f.get("checked_at"):
            x["checked"] = {"by": m["checked_by"], "at": m["checked_at"], "from": m["checked_from"],
                            "title": titles.get(m["checked_from"], "（削除された調査）")}
        if m.get("changed_at"):
            x["changed"] = {"at": m["changed_at"], "doc": m["changed_doc"], "title": m["changed_title"]}
        out[f["id"]] = x
    return out


def summary(info: dict[str, dict], facts: list[dict]) -> dict:
    """報告書の帯: ほかの調査から伝わった誤り・切り離した数・ほかの調査で確かめた落ちた事実・元の文書が変わった事実。"""
    by_id = {f["id"]: f for f in facts}
    used = [i for i, f in by_id.items() if f["verified"] and not f.get("excluded")]
    def keys(pred):
        return len({info[i]["key"] for i in info if i in by_id and pred(i)})
    changed = []
    seen = set()
    for i in used:
        x = info.get(i) or {}
        if x.get("changed") and x["key"] not in seen:
            seen.add(x["key"])
            changed.append({"fact": i, "key": x["key"], "claim": by_id[i]["claim"], "title": x["changed"]["title"]})
    return {"wrong_elsewhere": keys(lambda i: "wrong" in info[i] and not info[i]["wrong"]["skipped"]
                                    and by_id[i].get("wrong")),
            "skipped": keys(lambda i: "wrong" in info[i] and info[i]["wrong"]["skipped"]),
            "checked_elsewhere": keys(lambda i: "checked" in info[i] and not by_id[i]["verified"]),
            "changed": changed}


# ---------------------------------------------------------------- 台帳を探す

def _rows(key: str | None = None) -> list[dict]:
    sql = ("SELECT f.id, f.research_id, f.ledger, f.aspect, f.claim, f.quote, f.chunk_id, f.doc_id, f.verified, "
           "f.excluded, f.wrong, f.checked_at, f.checked_by, f.origin, f.data, f.created_at, "
           "r.title AS rtitle, r.version AS rver, r.status AS rstatus "
           "FROM research_facts f JOIN research r ON r.id=f.research_id WHERE f.ledger != ''")
    if key:
        return [dict(r) for r in db.query(sql + " AND f.ledger=? ORDER BY f.created_at, f.rowid", (key,))]
    return [dict(r) for r in db.query(sql + " ORDER BY f.created_at, f.rowid")]


def _entries(rows: list[dict]) -> dict[str, dict]:
    """鍵ごとにまとめる: 主張（調査ごとの言い方）・引用・文書・使っている報告書・近い引用・落ちた。"""
    out: dict[str, dict] = {}
    for row in rows:
        k = row["ledger"]
        data = _data(row)
        e = out.get(k)
        if e is None:
            e = out[k] = {"key": k, "doc_id": row["doc_id"], "chunk_id": row["chunk_id"], "origin": row["origin"],
                          "claims": [], "quote": "", "qv": False, "uses": {}, "near": False, "dropped": False,
                          "first": row["created_at"], "last": row["created_at"], "row": row}
        if row["claim"] and row["claim"] not in e["claims"]:
            e["claims"].append(row["claim"])
        if row["verified"] and not e["qv"]:            # 引用は、確かめられた事実の引用（本文の言葉）を先に
            e["quote"], e["qv"], e["chunk_id"], e["row"] = row["quote"], True, row["chunk_id"], row
        elif not e["quote"]:
            e["quote"] = basis_quote(row) if data.get("near") else row["quote"]
        e["near"] = e["near"] or bool((data.get("near") or {}).get("span"))
        e["last"] = max(e["last"], row["created_at"])
        u = e["uses"].get(row["research_id"])
        if u is None:
            u = e["uses"][row["research_id"]] = {
                "research_id": row["research_id"], "title": row["rtitle"] or "（題の無い調査）",
                "version": int(row["rver"] or 0), "status": row["rstatus"], "facts": [], "verified": False,
                "adopted": False, "wrong": False, "excluded": False, "claim": row["claim"]}
        u["facts"].append(row["id"])
        u["verified"] = u["verified"] or bool(row["verified"] and not row["excluded"])
        u["adopted"] = u["adopted"] or bool(row["checked_at"])
        u["wrong"] = u["wrong"] or bool(row["wrong"])
        u["excluded"] = u["excluded"] or bool(row["excluded"])
    for e in out.values():
        e["dropped"] = any(not u["verified"] and not u["excluded"] for u in e["uses"].values())
    return out


def _doc_info(entries: dict[str, dict]) -> dict[str, dict]:
    docs = {d["id"]: d for d in db.list_docs()}
    missing = {e["doc_id"] for e in entries.values() if e["doc_id"] not in docs}
    old = _old_doc_info() if missing else {}
    out = {}
    for i in {e["doc_id"] for e in entries.values()}:
        d = docs.get(i)
        if d:
            out[i] = {"id": i, "title": d["title"], "folder": d["folder"], "deleted": False}
        else:
            o = old.get(i) or {}
            out[i] = {"id": i, "title": o.get("title") or "（削除された文書）", "folder": o.get("folder") or "",
                      "deleted": True}
    return out


def _view(e: dict, doc: dict, marks: dict, skips: dict[str, list], titles: dict[str, str], chunk: dict | None) -> dict:
    m = marks.get(e["key"]) or {}
    uses = sorted(e["uses"].values(), key=lambda u: (not u["verified"], u["title"]))
    return {
        "key": e["key"], "claim": e["claims"][0] if e["claims"] else "", "claims": e["claims"][:4],
        "quote": e["quote"], "origin": e["origin"],
        "doc": dict(doc, locator=(chunk or {}).get("locator") or "", page=(chunk or {}).get("page")),
        "uses": [{k: v for k, v in u.items() if k != "facts"} | {"fact": u["facts"][0], "skipped":
                  u["research_id"] in skips.get(e["key"], [])} for u in uses],
        "marks": {
            "wrong": {"by": m["wrong_by"], "at": m["wrong_at"], "from": m["wrong_from"], "claim": m["wrong_claim"],
                      "title": titles.get(m["wrong_from"], "（削除された調査）")} if m.get("wrong") else None,
            "checked": {"by": m["checked_by"], "at": m["checked_at"], "from": m["checked_from"],
                        "title": titles.get(m["checked_from"], "（削除された調査）")} if m.get("checked_at") else None,
            "changed": {"at": m["changed_at"], "doc": m["changed_doc"], "title": m["changed_title"]}
            if m.get("changed_at") else None,
            "near": e["near"], "dropped": e["dropped"], "skipped": len(skips.get(e["key"], [])),
        },
        "last": e["last"],
    }


def _plain(s: str) -> str:
    """画面に出す文: 内部の印・太字・行頭の記号を除く（出典番号は残す）。"""
    s = re.sub(r"\[\[k:[^\]]+\]\]|\*\*", "", s or "")
    return re.sub(r"^\s*(?:[-*・●]|\d+[.)．])\s*", "", s).strip()


def _has(e: dict, m: dict, mark: str) -> bool:
    if mark == "wrong":
        return bool(m.get("wrong"))
    if mark == "checked":
        return bool(m.get("checked_at"))
    if mark == "changed":
        return bool(m.get("changed_at"))
    return bool(e.get(mark))


def search(q: str = "", folder: str = "", doc: str = "", mark: str = "", research: str = "",
           scope: dict | None = None, limit: int = 50, offset: int = 0, key: str = "") -> dict:
    """台帳を探す（LLM 0 回）: 言葉（主張・引用・文書名。空白で区切るとすべてを含む）・フォルダ（配下を含む）・
    文書・印（誤り・人が確かめた・近い引用・落ちた・元の文書が変わった）・調査・依頼の範囲・鍵。
    並びは、誤り・元の文書が変わった・人が確かめたの印がある事実を先に、その中は新しい事実から。"""
    from . import folders as F
    from .retrieval import load_chunks
    ready()
    refresh_changed()
    entries = _entries(_rows())
    docs = _doc_info(entries)
    marks = _marks(entries)
    words = [w for w in (norm(x) for x in str(q or "").split()) if w]
    folder = str(folder or "").strip().strip("/")
    scope_docs = None
    if scope:
        scope_docs = {d["id"] for d in db.list_docs() if F.in_scope(d, scope)}
    hits = []
    for e in entries.values():
        d = docs[e["doc_id"]]
        if key and e["key"] != key:
            continue
        if doc and e["doc_id"] != doc:
            continue
        if folder and not (d["folder"] == folder or d["folder"].startswith(folder + "/")):
            continue
        if research and research not in e["uses"]:
            continue
        if scope_docs is not None and e["doc_id"] not in scope_docs:
            continue
        if words:
            hay = norm(" ".join(e["claims"]) + " " + e["quote"] + " " + d["title"])
            if not all(w in hay for w in words):
                continue
        hits.append(e)
    counts = {mk: sum(1 for e in hits if _has(e, marks.get(e["key"]) or {}, mk)) for mk in MARKS}
    matched = len(hits)                 # 印で絞る前の数（「すべて」の数）
    if mark in MARKS:
        hits = [e for e in hits if _has(e, marks.get(e["key"]) or {}, mark)]
    def rank(e):                        # 人の確かめ・文書の変化の印がある事実を先に、その中は新しい順
        m = marks.get(e["key"]) or {}
        return (0 if m.get("wrong") else 1 if m.get("changed_at") else 2 if m.get("checked_at") else 3, -e["last"])
    hits.sort(key=rank)
    limit = max(1, min(200, int(limit or 50)))
    offset = max(0, int(offset or 0))
    page = hits[offset:offset + limit]
    skips: dict[str, list] = defaultdict(list)
    for part in _parts(e["key"] for e in page):
        for r in db.query(f"SELECT key, research_id FROM fact_skips WHERE key IN ({','.join('?' * len(part))})",
                          tuple(part)):
            skips[r["key"]].append(r["research_id"])
    titles = _titles({(marks.get(e["key"]) or {}).get(c) for e in page for c in ("wrong_from", "checked_from")})
    chunks = load_chunks([e["chunk_id"] for e in page])
    all_docs: dict[str, dict] = {}
    for e in entries.values():
        d = docs[e["doc_id"]]
        x = all_docs.setdefault(d["id"], {"id": d["id"], "title": d["title"], "folder": d["folder"], "facts": 0})
        x["facts"] += 1
    fl = sorted({d["folder"] for d in all_docs.values() if d["folder"]})
    return {"facts": [_view(e, docs[e["doc_id"]], marks, skips, titles, chunks.get(e["chunk_id"])) for e in page],
            "total": len(hits), "matched": matched, "all": len(entries), "counts": counts, "offset": offset, "limit": limit,
            "researches": len({rid for e in hits for rid in e["uses"]}),
            "folders": fl, "docs": sorted(all_docs.values(), key=lambda d: (d["folder"], d["title"]))[:500],
            "labels": MARK_LABELS}


def detail(key: str) -> dict:
    """1 つの事実: 主張・引用（文書の本文のどこか）・文書の場所・印と、使っている報告書ごとの文（押すとその文へ）。"""
    from . import research as R
    from . import research_trace as trace
    from . import websearch
    from .retrieval import load_chunks
    ready()
    refresh_changed()
    rows = _rows(key)
    if not rows:
        raise LookupError("台帳にその事実がありません")
    e = _entries(rows)[key]
    marks = _marks([key])
    m = marks.get(key) or {}
    skips = {r["research_id"]: dict(r) for r in db.query("SELECT * FROM fact_skips WHERE key=?", (key,))}
    titles = _titles({m.get("wrong_from"), m.get("checked_from")} | set(skips))
    chunk = load_chunks([e["chunk_id"]]).get(e["chunk_id"])
    out = _view(e, _doc_info({key: e})[e["doc_id"]], marks, {key: list(skips)}, titles, chunk)
    rep = e["row"]
    ext = websearch.external_docs({rep["doc_id"]}) if rep.get("origin") == "web" else {}
    out["place"] = trace._place(dict(rep, quote=e["quote"]), {}, chunk, ext)
    for u in out["uses"]:
        rid = u["research_id"]
        r = R.get(rid)
        u["sentences"] = []
        u["skip"] = {"by": skips[rid]["skip_by"], "at": skips[rid]["skip_at"]} if rid in skips else None
        if not r or not r.get("report"):
            continue
        r = R.ensure_body(r)
        facts = R.facts_of(rid, verified=None, excluded=None)
        mine = {f["id"] for f in facts if f.get("ledger") == key}
        for x_key, a in trace.annotate(r, facts).items():
            x = next((y for y in r["body"].get("sections") or [] if y["key"] == x_key), None)
            if not x:
                continue
            if a["sents"]:
                sents = trace.split(x.get("text") or "")[0]
                for si, s in enumerate(a["sents"]):
                    if mine & set(s["facts"]) and si < len(sents):
                        u["sentences"].append({"key": x_key, "si": si, "heading": x["heading"],
                                               "text": _plain(sents[si])[:160]})
            elif mine & set(a["trust"]["facts"]):
                u["sentences"].append({"key": x_key, "heading": x["heading"], "kind": x["kind"], "text": ""})
            if len(u["sentences"]) >= 20:
                break
    return {"fact": out}


def scope_count(scope: dict, mode: str = "") -> dict:
    """依頼の画面: 範囲の文書について、ほかの調査で確かめた事実（使っている事実）の数と、誤りの印・人が確かめた数。"""
    from . import folders as F
    ready()
    refresh_changed()
    ids = [d["id"] for d in db.list_docs() if F.in_scope(d, scope or {})
           and not (mode == "cloud" and d["sensitivity"] != "public")]
    keys: set[str] = set()
    for part in _parts(ids):
        for r in db.query(f"SELECT DISTINCT ledger FROM research_facts WHERE verified=1 AND excluded=0 AND ledger!='' "
                          f"AND doc_id IN ({','.join('?' * len(part))})", tuple(part)):
            keys.add(r["ledger"])
    marks = _marks(keys)
    rids: set[str] = set()
    for part in _parts(keys):
        for r in db.query(f"SELECT DISTINCT research_id FROM research_facts WHERE ledger IN "
                          f"({','.join('?' * len(part))})", tuple(part)):
            rids.add(r["research_id"])
    return {"facts": len(keys), "researches": len(rids),
            "wrong": sum(1 for m in marks.values() if m.get("wrong")),
            "checked": sum(1 for m in marks.values() if m.get("checked_at")),
            "changed": sum(1 for m in marks.values() if m.get("changed_at"))}

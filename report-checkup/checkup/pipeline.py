"""点検の流れ（資料の保存・点検の実行・進み具合・結果の集計）。

  取り込み ─▶ A 内部の整合（検算）─▶ 出典の読み取り（番号の対応）─▶ 主張の抜き出し（LLM）
           ─▶ B 出典の実在（外部の確認）─▶ C 根拠との照合（4 層の検証役）─▶ D 出典の無い断定 ─▶ 集計

判定（verdict）:
  support 支持 / refute 反証（検算の不一致を含む）/ nosource 出典に問題 / weak 根拠不足 /
  review 要確認（判定が割れた・題名が合わない など）/ unknown 確かめられなかった
判定の内訳（sub）は SUBS。根拠の由来（basis）は external 外部の出典 / companion 根拠の資料 / self この資料の本文。
「この資料の本文と合っている」だけの主張は support・sub=self（資料内で整合）とし、外部の根拠で確かめた件数には入れない。

資料は data/docs/<id>/ に置く（元のファイル・ページの本文・根拠の資料・結果）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path

from . import claims as C
from . import config, extract, internal, refs, sources, verifier
from .llm import LLM, LLMError
from .web import Web

VERDICTS = ("refute", "nosource", "review", "weak", "unknown", "support")       # 重い順
VERDICT_LABEL = {"support": "支持", "refute": "反証", "nosource": "出典に問題", "weak": "根拠不足",
                 "review": "要確認", "unknown": "確かめられなかった"}
# 判定の内訳: {判定: {内訳: (ラベル, 説明)}}。画面は、タイルを開いたときにこの順で件数を出し、説明を「i」で見せる
SUBS = {
    "support": {
        "ext": ("外部の出典で支持", "アプリが取ってきた出典（Web のページ・ファイル）に、主張と同じ内容が書かれていた"),
        "comp": ("根拠の資料で支持", "あなたが足した根拠の資料に、主張と同じ内容が書かれていた"),
        "self": ("資料内で整合", "この資料の別のページと合っているだけ。外部の根拠では確かめていないので、資料ごと誤っていれば誤りのまま"),
        "source_ok": ("出典を確認", "文献一覧の出典が開けて、題名も合っていた（主張の中身の確認とは別）"),
    },
    "refute": {
        "ext": ("外部の出典と食い違い", "アプリが取ってきた出典には、主張と違う内容が書かれていた"),
        "comp": ("根拠の資料と食い違い", "あなたが足した根拠の資料には、主張と違う内容が書かれていた"),
        "self": ("資料内で食い違い", "この資料の別のページと食い違っている（どちらが正しいかは分からない）"),
        "calc": ("検算が合わない", "表の合計・増減率などを計算し直すと、書かれた値と合わない（LLM は使っていない）"),
    },
    "nosource": {
        "dead": ("リンク切れ", "出典の URL を開くと「ページがありません」（HTTP 404・410）と返ってきた"),
        "unconfirmed": ("Crossref で未確認", "DOI が Crossref に登録されておらず、リンク先も開けなかった。実在しないとは限らない"),
        "uncited": ("文献一覧に無い番号", "本文で引用している番号が、文献一覧に無い"),
    },
    "review": {
        "conflict": ("支持と反証が併存", "引用の確かめを通った「支持」と「反証」の両方が出た（モデルの間、または根拠の間で食い違い）"),
        "split": ("判定が揺れた", "同じモデルに繰り返し聞くと、判定が入れ替わった（設定した割合を超えた）"),
        "ambiguous": ("同じ内容か決められない", "根拠に近い記述はあるが、主張と同じ対象・項目・時点のものか、プログラムと LLM で決められなかった"),
        "unsure": ("抜き出しがあいまい", "LLM が抜き出した主張の値が本文と合わず、どの値の主張かを決められなかったので、照合していない"),
        "title": ("出典の題名が合わない", "出典は開けたが、文献一覧に書かれた題名と違う"),
        "notfound": ("出典が見つからない", "URL も DOI も無い文献を題名で探したが、見つからなかった（無いことの証明ではない）"),
        "calc": ("検算で要確認", "構成比の合計などが 100% にならない（丸めの可能性もある）"),
    },
    "weak": {
        "nocite": ("出典が示されていない", "数値・日付・固有名詞を含む断定なのに、出典も根拠の資料も無い"),
        "notin": ("根拠に書かれていない", "出典・根拠の資料を読んだが、この主張に当たる記述が見つからなかった"),
        "other": ("別の対象・時点の値しかない", "根拠にあるのは、別の年度・別の項目・別の条件（連結と単体など）の値だった"),
        "badquote": ("引用が根拠に無い", "LLM が示した引用が根拠の文と一致しなかったので、その判定を採用していない"),
    },
    "unknown": {
        "source_issue": ("出典に問題があった", "引用している出典がリンク切れ・未確認・取得不能で、主張を確かめられなかった"),
        "blocked": ("出典に断られた", "出典のサイトがアクセスを断った（偽装や突破はしない）"),
        "error": ("出典を開けなかった", "出典に届かない・読めない形式だった"),
        "skipped": ("手がかりが無い・上限", "URL・DOI・題名が無い、または出典の数が上限を超えた"),
        "off": ("外部の確認を切っている", "外部の確認を切って点検したので、出典を開いていない"),
        "nollm": ("LLM が使えない", "使える LLM の接続が無い・途中で止まった・質問を作れなかった"),
        "refused": ("LLM が答えなかった", "この 1 件について、LLM が答えを返さなかった"),
    },
}
BASIS_SUB = {"external": "ext", "companion": "comp", "self": "self"}
BASIS_LABEL = {"external": "出典", "companion": "根拠の資料", "self": "この資料の本文"}
SUMMARY_RE = re.compile(r"要旨|概要|サマリー|まとめ|結論|総括|エグゼクティブ|ポイント|executive summary|abstract|"
                        r"key findings|summary|conclusion", re.I)
MAX_UPLOAD = 60 * 1024 * 1024
# 本文の「社外秘」などの記載（公開に切り替える前の確認と、既定が公開のときの取り違えを防ぐのに使う）
MARK_RE = re.compile(r"社外秘|部外秘|極秘|機密|秘密情報|取扱注意|取り扱い注意|関係者限り|社内限り|社内限定|"
                     r"confidential|internal use only|do not distribute|proprietary", re.I)


class CheckupError(Exception):
    """画面に出す日本語の理由。"""


def sens_of(x) -> str:
    """区分。public だけが公開で、無い・知らない値は社外秘（古い保存データを含む）。"""
    value = x.get("sensitivity") if isinstance(x, dict) else x
    return "public" if value == "public" else "internal"


def find_marks(texts) -> list[str]:
    """本文にある「社外秘」などの記載（最初の 3 種類）。"""
    out: list[str] = []
    for t in texts:
        for m in MARK_RE.finditer(t or ""):
            word = m.group(0) if not m.group(0).isascii() else m.group(0).upper()
            if word not in out:
                out.append(word)
            if len(out) >= 3:
                return out
    return out


def effective(meta: dict) -> dict:
    """点検 1 回の扱い = 資料の本体と、根拠の資料すべての中で、いちばん厳しい区分。

    {sensitivity, why: 社外秘として扱う理由になった資料 [{kind: doc / source, id, name}]}
    """
    why = [] if sens_of(meta) == "public" else [{"kind": "doc", "id": meta.get("id", ""), "name": meta.get("name", "")}]
    why += [{"kind": "source", "id": s.get("id", ""), "name": s.get("name", "")}
            for s in meta.get("sources") or [] if sens_of(s) != "public"]
    return {"sensitivity": "internal" if why else "public", "why": why}


def tidy(meta: dict | None) -> dict | None:
    """保存した meta を今の形にそろえる（区分の無い古いデータは社外秘）。"""
    if not meta:
        return meta
    meta["sensitivity"] = sens_of(meta)
    meta.setdefault("marked", [])
    meta["sources"] = [dict(s, sensitivity=sens_of(s), marked=s.get("marked") or [])
                       for s in meta.get("sources") or [] if isinstance(s, dict)]
    return meta


def to_pages(got: dict) -> list[dict]:
    """extract の結果をページ（スライド）ごとにまとめる。ページの無い形式は節を順に 1, 2, … とする。"""
    pages: dict[int, dict] = {}
    for i, s in enumerate(got["sections"], 1):
        no = s.get("page") or i
        p = pages.setdefault(no, {"page": no, "locator": s.get("locator") or f"p.{no}",
                                  "heading": s.get("heading") or "", "text": ""})
        p["text"] = (p["text"] + "\n" + s["text"]).strip()
    return [pages[k] for k in sorted(pages)]


def is_summary(page: dict) -> bool:
    head = (page.get("heading") or "") + "\n" + "\n".join(page["text"].split("\n")[:2])
    return bool(SUMMARY_RE.search(head[:200]))


def summarize(findings: list[dict], claims: list[dict], pages: list[dict], limits: dict | None = None) -> dict:
    """集計。照合できた割合は、分母 = 抜き出せた主張のうち照合の対象（checkable）、
    分子 = 外部の出典か根拠の資料で「支持」「反証」が決まった主張（verified）。この資料の本文と合っただけの主張は入れない。"""
    counts = {v: 0 for v in VERDICTS}
    subs = {v: {} for v in VERDICTS}
    by_check = {k: {v: 0 for v in VERDICTS} for k in "ABCD"}
    per_page: dict[int, dict] = {}
    for f in findings:
        counts[f["verdict"]] += 1
        subs[f["verdict"]][f.get("sub", "")] = subs[f["verdict"]].get(f.get("sub", ""), 0) + 1
        by_check[f["check"]][f["verdict"]] += 1
        pp = per_page.setdefault(f["page"], {v: 0 for v in VERDICTS})
        pp[f["verdict"]] += 1
    checkable = [c for c in claims if c["kind"] in C.CHECKABLE]
    decided = [f for f in findings if f["check"] == "C" and f["verdict"] in ("support", "refute")]
    by_basis = {b: len([f for f in decided if f.get("basis") == b]) for b in ("external", "companion", "self")}
    by_basis["none"] = max(0, len(checkable) - sum(by_basis.values()))
    verified = by_basis["external"] + by_basis["companion"]
    page_rows = []
    for p in pages:
        pc = per_page.get(p["page"], {})
        worst = next((v for v in VERDICTS if pc.get(v)), "")
        page_rows.append({"page": p["page"], "locator": p["locator"], "worst": worst,
                          "issues": sum(n for v, n in pc.items() if v != "support")})
    return {"verdicts": counts, "subs": subs, "by_check": by_check, "pages": page_rows,
            "claims": {"total": len(claims), "checkable": len(checkable), "verified": verified,
                       "coverage": round(verified / len(checkable), 3) if checkable else None,
                       "by_basis": by_basis, "limits": limits or {}}}


def upgrade(result: dict | None) -> dict | None:
    """古い結果を今の形で読めるようにする。内訳・由来の記録が無い指摘は「記録なし」のままにし、外部で確かめたとは見なさない。"""
    if not result:
        return result
    for f in result.get("findings") or []:
        f.setdefault("sub", "")
        f.setdefault("basis", "")
    claims = (result.get("summary") or {}).get("claims")
    if isinstance(claims, dict):
        claims.setdefault("by_basis", None)
        claims.setdefault("limits", None)
    return result


class Run:
    """1 回の点検の進み具合（画面が数秒おきに読む）。"""

    def __init__(self, params: dict):
        self.params = params
        self.state = "running"
        self.step = "準備"
        self.done = 0
        self.total = 0
        self.log: list[str] = []
        self.started = time.time()
        self.llm_calls = 0
        self.error = ""
        self._cancel = threading.Event()

    def note(self, msg: str) -> None:
        self.log.append(time.strftime("%H:%M:%S ") + msg)
        del self.log[:-80]

    def at(self, step: str, done: int = 0, total: int = 0) -> None:
        self.step, self.done, self.total = step, done, total

    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def public(self) -> dict:
        return {"state": self.state, "step": self.step, "done": self.done, "total": self.total,
                "log": self.log[-12:], "seconds": round(time.time() - self.started), "llm_calls": self.llm_calls,
                "error": self.error, "params": self.params}


class Store:
    def __init__(self, data_dir: str | os.PathLike):
        self.root = Path(data_dir)
        self.docs = self.root / "docs"
        self.docs.mkdir(parents=True, exist_ok=True)
        self.runs: dict[str, Run] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------ 保存

    def _dir(self, doc_id: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{12}", doc_id or ""):
            raise CheckupError("資料の ID が正しくありません")
        d = self.docs / doc_id
        if not d.is_dir():
            raise CheckupError("資料が見つかりません（消された可能性があります）")
        return d

    @staticmethod
    def _read(path: Path, default=None):
        for wait in (0.02, 0.05, 0.1, 0):          # Windows では、書き換えの最中に開けないことがある
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return default
            except (OSError, ValueError):
                time.sleep(wait)
        return default

    @staticmethod
    def _write(path: Path, obj) -> None:
        tmp = path.with_suffix(path.suffix + f".{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        for wait in (0.02, 0.05, 0.1, 0.2, 0.4):   # Windows では、誰かが読んでいる間は置き換えられない
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                time.sleep(wait)
        os.replace(tmp, path)

    def list(self) -> list[dict]:
        out = []
        for d in self.docs.iterdir():
            meta = tidy(self._read(d / "meta.json"))
            if meta:
                run = self.runs.get(meta["id"])
                meta["running"] = bool(run and run.state == "running")
                out.append(meta)
        return sorted(out, key=lambda m: m.get("created", 0), reverse=True)

    def _extract(self, name: str, data: bytes) -> dict:
        if len(data) > MAX_UPLOAD:
            raise CheckupError(f"ファイルが大きすぎます（{MAX_UPLOAD // 1024 // 1024} MB まで）")
        try:
            got = extract.extract(data, name)
        except extract.ExtractError as e:
            raise CheckupError(str(e)) from e
        except Exception as e:  # noqa: BLE001 - 壊れたファイル
            raise CheckupError(f"ファイルを読めませんでした: {e}") from e
        if not got["sections"]:
            raise CheckupError("文字を取れませんでした（スキャンした画像だけの資料は点検できません）")
        return got

    def create(self, name: str, data: bytes, sensitivity: str = "internal") -> dict:
        name = os.path.basename(name.replace("\\", "/"))[:160] or "document"
        got = self._extract(name, data)
        pages = to_pages(got)
        doc_id = uuid.uuid4().hex[:12]
        d = self.docs / doc_id
        (d / "sources").mkdir(parents=True)
        (d / ("file" + os.path.splitext(name)[1].lower())).write_bytes(data)
        have = {p["page"] for p in pages}
        total = int(got.get("pages") or len(pages))
        lost = [n for n in range(1, total + 1) if n not in have] if total >= len(pages) and total <= 2000 else []
        marked = find_marks([name] + [p["text"] for p in pages])
        meta = {"id": doc_id, "name": name, "title": got.get("title") or name, "created": time.time(),
                "pages": total, "read_pages": len(pages), "unread": lost[:200],
                "chars": sum(len(p["text"]) for p in pages), "warnings": got.get("warnings") or [],
                # 本文に「社外秘」などの記載があれば、既定が公開でも社外秘として入れる（人が画面で切り替えられる）
                "sensitivity": "internal" if marked else sens_of(sensitivity), "marked": marked,
                "sources": [], "last_run": None}
        self._write(d / "pages.json", pages)
        self._write(d / "meta.json", meta)
        return meta

    def _meta(self, d: Path) -> dict:
        return tidy(self._read(d / "meta.json"))

    def _busy(self, doc_id: str) -> None:
        run = self.runs.get(doc_id)
        if run and run.state == "running":
            raise CheckupError("点検の途中は区分を変えられません（止めるか、終わってから変えてください）")

    def add_source(self, doc_id: str, name: str, data: bytes) -> dict:
        """根拠の資料を足す。区分は社外秘から始める（公開にするのは、人が画面で切り替えたときだけ）。"""
        d = self._dir(doc_id)
        name = os.path.basename(name.replace("\\", "/"))[:160] or "source"
        got = self._extract(name, data)
        sid = uuid.uuid4().hex[:8]
        units = [{"loc": s.get("locator") or "", "text": s["text"], "label": f"根拠の資料: {name}"}
                 for s in got["sections"] if s["text"].strip()]
        self._write(d / "sources" / f"{sid}.json", {"id": sid, "name": name, "units": units})
        with self._lock:
            meta = self._meta(d)
            meta["sources"].append({"id": sid, "name": name, "chars": sum(len(u["text"]) for u in units),
                                    "sensitivity": "internal", "marked": find_marks([name] + [u["text"] for u in units])})
            self._write(d / "meta.json", meta)
        return meta

    def remove_source(self, doc_id: str, sid: str) -> dict:
        d = self._dir(doc_id)
        with self._lock:
            meta = self._meta(d)
            meta["sources"] = [s for s in meta["sources"] if s["id"] != sid]
            self._write(d / "meta.json", meta)
        if re.fullmatch(r"[0-9a-f]{8}", sid or ""):
            (d / "sources" / f"{sid}.json").unlink(missing_ok=True)
        return meta

    def set_source(self, doc_id: str, sid: str, **kw) -> dict:
        """根拠の資料の区分を変える（internal = 社外秘 / public = 公開）。"""
        d = self._dir(doc_id)
        if kw.get("sensitivity") not in ("internal", "public"):
            raise CheckupError("区分が正しくありません（社外秘か公開）")
        with self._lock:
            self._busy(doc_id)
            meta = self._meta(d)
            hit = next((s for s in meta["sources"] if s["id"] == sid), None)
            if not hit:
                raise CheckupError("根拠の資料が見つかりません")
            hit["sensitivity"] = kw["sensitivity"]
            self._write(d / "meta.json", meta)
        return meta

    def set_meta(self, doc_id: str, **kw) -> dict:
        d = self._dir(doc_id)
        with self._lock:
            meta = self._meta(d)
            if kw.get("sensitivity") in ("internal", "public") and kw["sensitivity"] != meta["sensitivity"]:
                self._busy(doc_id)
                meta["sensitivity"] = kw["sensitivity"]
            self._write(d / "meta.json", meta)
        return meta

    def get(self, doc_id: str) -> dict:
        d = self._dir(doc_id)
        run = self.runs.get(doc_id)
        meta = self._meta(d)
        return {"meta": meta, "pages": self._read(d / "pages.json", []), "effective": effective(meta),
                "result": upgrade(self._read(d / "result.json")), "run": run.public() if run else None}

    def delete(self, doc_id: str) -> None:
        d = self._dir(doc_id)
        run = self.runs.pop(doc_id, None)
        if run:
            run._cancel.set()
        shutil.rmtree(d, ignore_errors=True)

    def mark(self, doc_id: str, finding_id: str, mark: str) -> dict:
        """人の確かめ（wrong = 誤り / ok = 誤りではない / "" = 取り消し）。記録は基準の見直しに使う。"""
        if mark not in ("wrong", "ok", ""):
            raise CheckupError("印が正しくありません")
        d = self._dir(doc_id)
        with self._lock:
            result = self._read(d / "result.json")
            hit = next((f for f in (result or {}).get("findings", []) if f["id"] == finding_id), None)
            if not hit:
                raise CheckupError("指摘が見つかりません")
            hit["mark"] = mark
            self._write(d / "result.json", result)
            with open(self.root / "marks.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.time(), "doc": doc_id, "finding": finding_id, "mark": mark,
                                    "check": hit["check"], "kind": hit.get("kind"), "verdict": hit["verdict"],
                                    "flip": hit.get("flip")}, ensure_ascii=False) + "\n")
        return hit

    # ------------------------------------------------------------ 点検

    def start(self, doc_id: str, cfg: dict, params: dict | None = None) -> dict:
        self._dir(doc_id)
        with self._lock:
            run = self.runs.get(doc_id)
            if run and run.state == "running":
                raise CheckupError("この資料は点検の途中です")
            ck = config.clean({"check": {**cfg["check"], **{k: v for k, v in (params or {}).items()
                                                              if k in cfg["check"]}}})["check"]
            ck["web"] = bool((params or {}).get("web", cfg["web"]["enabled"]))
            ck["main"] = str((params or {}).get("main") or "")[:24]     # 主のモデルにする接続（空なら設定の primary）
            pages_only = (params or {}).get("pages")
            ck["pages"] = sorted({int(x) for x in pages_only if str(x).isdigit()}) if isinstance(pages_only, list) else []
            run = self.runs[doc_id] = Run(ck)
        threading.Thread(target=self._run, args=(doc_id, cfg, run), daemon=True).start()
        return run.public()

    def cancel(self, doc_id: str) -> None:
        run = self.runs.get(doc_id)
        if run and run.state == "running":
            run._cancel.set()
            run.note("止める指示を受けました（いまの 1 件が終わったら止まります）")

    def _run(self, doc_id: str, cfg: dict, run: Run) -> None:
        d = self.docs / doc_id
        web = None
        try:
            meta, pages, companions = self._snapshot(d)
            result = run_check(meta, pages, companions, cfg, run)
            web = result.pop("_web", None)
            state = "cancelled" if run.cancelled() else "done"
            if state == "cancelled":
                result["summary"]["notes"].insert(0, "点検を途中で止めました（ここまでの結果です）")
            self._write(d / "result.json", result)
            with self._lock:
                meta = self._meta(d)
                meta["last_run"] = {"at": time.time(), "state": state, "verdicts": result["summary"]["verdicts"],
                                    "depth": run.params["depth"]}
                self._write(d / "meta.json", meta)
            run.at("終わり")
            run.state = state                      # 結果を保存してから「終わり」にする（画面は状態を見て結果を読む）
        except Exception as e:  # noqa: BLE001 - 画面に理由を出す
            run.state = "error"
            run.error = str(e) if isinstance(e, (CheckupError, LLMError)) else f"点検の途中で失敗しました: {e}"
            run.note(run.error)
        finally:
            if web is not None:
                web.close()

    def _snapshot(self, d: Path) -> tuple[dict, list[dict], list[dict]]:
        """点検に使う資料を、同じ時点でまとめて読む（区分を決める一覧と、本文を読む一覧を同じものにする）。

        根拠の資料は、meta の一覧に載っているものだけを読む。一覧に無いファイルや、後から足された資料は使わない。
        """
        with self._lock:
            meta = self._meta(d)
            pages = self._read(d / "pages.json", [])
            companions = []
            for s in meta["sources"]:
                got = self._read(d / "sources" / f"{s['id']}.json") if re.fullmatch(r"[0-9a-f]{8}", s["id"]) else None
                if not got:
                    s["lost"] = True               # 一覧にはあるが読めない（区分は一覧のまま数える）
                    continue
                companions += [dict(u, origin="companion", source=s["id"]) for u in got.get("units", [])]
        return meta, pages, companions


def run_check(meta: dict, pages: list[dict], companions: list[dict], cfg: dict, run: Run) -> dict:
    """点検の本体。{claims, findings, refs, sources, summary, _web}。"""
    p = run.params
    eff = effective(meta)
    sens = eff["sensitivity"]       # 本体と根拠の資料のうち、いちばん厳しい区分。LLM への呼び出しは、すべてこの区分で行う
    scope = [pg for pg in pages if not p.get("pages") or pg["page"] in p["pages"]]
    notes: list[str] = []
    use = config.plan(cfg, sens, p.get("main", ""))
    llm = LLM(cfg, use["main"])
    names = lambda ids: "・".join(llm.label(i) for i in ids)  # noqa: E731
    if use["skipped"]:
        notes.append(f"{why_internal(eff)}ので、公開の資料だけに使う接続（{names(use['skipped'])}）へは送っていません")
    lost = [s["name"] for s in meta.get("sources") or [] if s.get("lost")]
    if lost:
        notes.append("根拠の資料を読めませんでした（照合には使っていません）: " + "・".join(lost))
    if use["asked"] and use["main"]:
        notes.append(f"主のモデルに選んだ接続（{llm.label(use['asked'])}）はこの資料に使えないので、{llm.label()} を使いました")
    findings: list[dict] = []

    run.at("検算（表の合計・増減率）")
    findings += internal.run(scope)
    run.note(f"検算: {len(findings)} 件の指摘")

    run.at("出典の読み取り")
    parsed = refs.parse(pages)
    in_scope = {pg["page"] for pg in scope}
    findings += [f for f in refs.missing_numbers(parsed) if f["page"] in in_scope]
    run.note(f"文献一覧 {len(parsed['refs'])} 件・本文の引用の印 {len(parsed['cites'])} か所・本文の URL {len(parsed['urls'])} 件")

    claims: list[dict] = []
    stats = {"calls": 0, "dropped": 0, "failed": 0, "leaked": 0, "fixed": 0, "unsure": 0, "merged": 0, "truncated": False}
    llm_ok = bool(use["main"])
    if not llm_ok:
        notes.append(("社外秘の資料に使える LLM の接続が無い" if use["skipped"] else "LLM が設定されていない") +
                     "ので、主張の抜き出しと根拠との照合は行っていません（検算と出典の確認だけです）")
    else:
        run.at("主張の抜き出し", 0, len(scope))

        def prog(i, n, pg):
            run.at("主張の抜き出し", i, n)
            run.llm_calls = llm.calls
        try:
            claims, stats = C.extract(llm, scope, sensitivity=sens, per_page=p["per_page"], max_claims=p["max_claims"],
                                      on_progress=prog, cancelled=run.cancelled)
        except LLMError as e:
            llm_ok = False
            notes.append(f"主張の抜き出しの途中で LLM が止まりました（{e}）。検算と出典の確認だけの結果です")
        run.llm_calls = llm.calls
        run.note(f"主張 {len(claims)} 件（本文に無くて捨てた文 {stats['dropped']} 件）")
        if stats["dropped"]:
            notes.append(f"LLM が抜き出した文のうち {stats['dropped']} 件は本文に無かったので、主張にしていません")
        if stats["failed"]:
            notes.append(f"主張の抜き出しで LLM の答えを読めなかった回が {stats['failed']} 回あります")
        if stats["truncated"]:
            notes.append(f"主張が上限（{p['max_claims']} 件）に達したので、後ろのページは抜き出していません")
        if stats.get("unsure"):
            notes.append(f"抜き出しがあいまいな主張が {stats['unsure']} 件あります（LLM の抜き出した値が本文と合わないので、照合していません）")
        if stats.get("fixed"):
            notes.append(f"LLM の抜き出した値・時点が本文と違っていた主張が {stats['fixed']} 件あります（本文の値に直して照合しました）")
        findings += internal.check_cross(claims)

    web = None
    src: dict[str, dict] = {}
    if p["web"] and (parsed["refs"] or parsed["urls"]) and not run.cancelled():
        web = Web(cfg, log=run.note)
        run.at("出典の確認", 0, len(parsed["refs"]) + len(parsed["urls"]))
        found, src = sources.verify(web, parsed, limit=cfg["web"]["max_sources"],
                                    on_progress=lambda i, n, r: run.at("出典の確認", i, n), cancelled=run.cancelled)
        findings += found
        run.note(f"出典の確認: {len(found)} 件（HTTP {web.stats['http']} 回・ブラウザ {web.stats['browser']} 回・"
                 f"ダウンロード {web.stats['download']} 件）")
    elif not p["web"] and (parsed["refs"] or parsed["urls"]):
        notes.append("外部の確認を切っているので、出典が実在するか・出典に書かれているかは確かめていません")

    by_num = {r["num"]: r["id"] for r in parsed["refs"] if r["num"] is not None}
    by_url = {s.get("ref_url"): sid for sid, s in src.items() if s.get("ref_url")}
    body_units = [{"label": f"この資料 {pg['locator']}", "loc": pg["locator"], "page": pg["page"], "text": t, "origin": "self"}
                  for pg in pages if not is_summary(pg) for t in _split(pg["text"])]
    summary_pages = {pg["page"] for pg in pages if is_summary(pg)}
    params = {k: p[k] for k in ("depth", "repeats", "repeat_scope", "flip_limit", "repeat_temperature")}
    params["judges"] = use["judges"] if p["use_alt"] else []
    state = {"llm_ok": llm_ok, "refused": 0}

    def ask(c: dict, units: list[dict]) -> dict | None:
        """主張 1 件を根拠と照合する。LLM がこの 1 件だけ答えなかったときは unknown、止まったときは None。"""
        try:
            return verifier.verify(llm, c, units, params, sensitivity=sens, cancelled=run.cancelled)
        except LLMError as e:
            if e.skip:                                  # この 1 件だけ答えが得られなかった: 残りは続ける
                state["refused"] += 1
                return {"verdict": "unknown", "code": "refused", "reason": f"照合できませんでした（{e}）",
                        "evidence": [], "votes": [], "flip": None}
            state["llm_ok"] = False
            notes.append(f"根拠との照合の途中で LLM が止まりました（{e}）。残りの主張は照合していません")
            return None
        finally:
            run.llm_calls = llm.calls

    todo = [c for c in claims if c["kind"] in C.CHECKABLE]
    run.at("根拠との照合", 0, len(todo))
    for i, c in enumerate(todo):
        if run.cancelled():
            break
        run.at("根拠との照合", i, len(todo))
        base = {"check": "C", "kind": c["kind"], "page": c["page"], "start": c["start"], "end": c["end"],
                "quote": c["quote"], "claim": c["id"], "basis": "", "detail": {"question": c["question"]}}
        if c.get("fixed"):
            base["detail"]["fixed"] = c["fixed"]
        if c.get("unsure"):                             # 誤った値のまま根拠に当てない
            findings.append(base | {"verdict": "review", "sub": "unsure",
                                    "reason": f"主張の抜き出しがあいまいなので、照合していません（{c['unsure']}）"})
            continue
        ids = [by_num[n] for n in c["cites"] if n in by_num] + [by_url[u] for u in c.get("urls", []) if u in by_url]
        lost = [n for n in c["cites"] if n not in by_num] if parsed["has_list"] else []
        issues = _issues(ids, lost, src)
        if issues:
            base["detail"]["source_issues"] = issues
        cited = [u for sid in ids for u in src.get(sid, {}).get("units", [])]
        outside = cited + companions                    # 外の根拠（アプリが取った出典と、人が足した根拠の資料）
        own = body_units if c["page"] in summary_pages else []      # 要旨の主張は、この資料の本文とも比べる
        cited_any = bool(ids or c["cites"])
        can = bool(c["question"])
        trouble = f"（引用している {_issue_text(issues)}）" if issues else ""

        r = ask(c, outside) if outside and can and state["llm_ok"] else None
        final, inside = None, ""
        if r and r["verdict"] in ("support", "refute", "review", "unknown"):
            final = r                                   # 外の根拠で決まった（本文の繰り返しでは打ち消さない）
        elif own and can and state["llm_ok"]:
            r2 = ask(c, own)                            # 外の根拠では決まらない: この資料の本文と比べる（資料内の整合）
            if r2 and r2["verdict"] == "support" and cited_any:
                inside = "。この資料の本文には同じ記述がありますが、引用している出典では確かめられていません"
            elif r2 and (r2["verdict"] in ("support", "refute", "unknown") or (r2["verdict"] == "review" and not cited_any)):
                final = r2
            elif r2 and r is None and not cited_any:
                r = r2                                  # 本文にも見当たらない（要旨にだけある主張）
        if final:
            basis = (final["evidence"][0].get("origin") or "") if final["evidence"] and final["verdict"] in ("support", "refute") else ""
            used = "・".join(dict.fromkeys(BASIS_LABEL.get(e.get("origin"), "根拠") for e in final["evidence"])) or \
                ("この資料の本文" if final is not r else "・".join(x for x, on in (("出典", cited), ("根拠の資料", companions)) if on))
            note = "。外部の根拠では確かめていません（資料内で整合）" if basis == "self" and final["verdict"] == "support" else ""
            findings.append(base | {"verdict": final["verdict"], "basis": basis, "sub": _sub(final, basis),
                                    "reason": f"{used}と照合: {final['reason']}{note}{trouble}",
                                    "evidence": final["evidence"], "votes": final["votes"], "flip": final["flip"],
                                    "detail": base["detail"] | {"origin": used} | _extra(final)})
        elif cited_any:
            if r and cited:                             # 出典の本文は読めたが、書かれていない
                findings.append(base | {"verdict": r["verdict"], "sub": _sub(r, ""),
                                        "reason": f"出典と照合: {r['reason']}{inside}{trouble}", "evidence": r["evidence"],
                                        "votes": r["votes"], "flip": r["flip"], "detail": base["detail"] | _extra(r)})
            elif lost and not ids:                      # 文献一覧に無い番号だけを引いている
                findings.append(base | {"check": "D", "verdict": "nosource", "sub": "uncited",
                                        "reason": "引用している " + "・".join(f"[{n}]" for n in lost) + " が文献一覧にありません"})
            elif issues:                                # 出典の側に問題がある（出典の問題は B の指摘が持つ。ここでは二重に数えない）
                findings.append(base | {"check": "D", "verdict": "unknown", "sub": "source_issue",
                                        "reason": f"引用している出典に問題があり、確かめられませんでした（{_issue_text(issues)}）{inside}"})
            else:
                sub, why = ("off", "外部の確認を切っています") if not p["web"] else \
                    ("nollm", "LLM が使えません") if not state["llm_ok"] else \
                    ("nollm", "質問を作れませんでした") if not can and cited else \
                    ("error", "出典の本文を取れませんでした")
                findings.append(base | {"check": "D", "verdict": "unknown", "sub": sub,
                                        "reason": f"出典は示されていますが、確かめられませんでした（{why}）{inside}"})
        elif r:                                         # 出典の印は無いが、根拠の資料・本文と比べた
            used = "根拠の資料" if companions else "この資料の本文"
            findings.append(base | {"verdict": r["verdict"], "sub": _sub(r, ""), "reason": f"{used}と照合: {r['reason']}",
                                    "evidence": r["evidence"], "votes": r["votes"], "flip": r["flip"],
                                    "detail": base["detail"] | _extra(r)})
        elif c["kind"] in ("number", "date", "name"):
            findings.append(base | {"check": "D", "verdict": "weak", "sub": "nocite",
                                    "reason": "出典が示されていません（数値・日付・固有名詞を含む断定）"})
    llm_ok, refused = state["llm_ok"], state["refused"]

    # 文献一覧に無い番号は、その番号を引いている主張の指摘にまとめる（同じ場所に 2 つ出さない）
    covered = [(f["page"], f["start"], f["end"] + 14) for f in findings if f["check"] == "D" and f["verdict"] == "nosource"]
    findings = [f for f in findings if not (f.get("kind") == "cite_missing" and any(
        pg == f["page"] and a <= f["start"] <= b for pg, a, b in covered))]
    findings.sort(key=lambda f: (f["page"], f["start"], VERDICTS.index(f["verdict"])))
    for i, f in enumerate(findings, 1):
        f.update(id=f"F{i}", mark="")
        f.setdefault("evidence", [])
        f.setdefault("detail", {})
        f.setdefault("basis", "")
        if f.get("sub") not in SUBS[f["verdict"]]:
            f["sub"] = _plain_sub(f)
    if refused:
        notes.append(f"LLM が答えなかった主張が {refused} 件あります（「分からない」にしています）")
    unread = meta.get("unread") or []
    if unread:
        notes.append(f"{len(unread)} ページは文字を取れませんでした（{meta_locs(unread)}。スキャン・画像の可能性）。点検していません")
    notes += [w for w in meta.get("warnings", []) if "文字が取れません" not in w]
    lone = refs.uncited(parsed)
    if lone:
        notes.append("文献一覧にあるのに本文で引用されていない文献: " + "・".join(f"[{r['num']}]" for r in lone[:20]))
    limits = {"truncated": bool(stats.get("truncated")), "max_claims": p["max_claims"], "unread_pages": len(unread),
              "failed_calls": stats.get("failed", 0), "dropped": stats.get("dropped", 0), "unsure": stats.get("unsure", 0),
              "fixed": stats.get("fixed", 0), "merged": stats.get("merged", 0), "stopped": run.cancelled(),
              "no_llm": not use["main"]}
    summary = summarize(findings, claims, scope, limits)
    summary.update(notes=notes, llm_calls=llm.calls, seconds=round(time.time() - run.started),
                   web=web.stats if web else None, extract=stats, params=p,
                   sensitivity={"effective": sens, "doc": sens_of(meta), "why": eff["why"],
                                "sources": [{"name": s["name"], "sensitivity": sens_of(s)} for s in meta.get("sources") or []]},
                   models={"main": config.title(llm.profile()) if use["main"] else "",
                           "judges": [config.title(llm.profile(j)) for j in params["judges"]] if p["depth"] == "deep" else [],
                           "skipped": [config.title(llm.profile(j)) for j in use["skipped"]]})
    return {"claims": claims, "findings": findings, "refs": parsed["refs"],
            "sources": {k: {x: v[x] for x in ("status", "url", "title", "route", "note", "label", "downloaded")
                            if x in v} for k, v in src.items()},
            "summary": summary, "finished": time.time(), "_web": web}


def _issues(ids: list[str], lost: list[int], src: dict) -> list[dict]:
    """主張が引いている出典のうち、使えなかったもの [{num, id, status, label, note}]（出典の問題は B の指摘と同じ中身）。"""
    out = []
    for sid in dict.fromkeys(ids):
        got = src.get(sid) or {}
        if got.get("status") in (None, "ok"):
            continue
        out.append({"num": got.get("num"), "id": sid, "status": got["status"],
                    "label": sources.STATUS_LABEL.get(got["status"], got["status"]), "note": (got.get("note") or "")[:200]})
    return out + [{"num": n, "id": "", "status": "uncited", "label": "文献一覧に無い番号", "note": ""} for n in lost]


def _issue_text(issues: list[dict]) -> str:
    return "、".join((f"[{i['num']}] " if i["num"] is not None else "") + i["label"] for i in issues)


def _sub(r: dict, basis: str) -> str:
    """照合の結果の内訳。支持・反証は根拠の由来、ほかは決まらなかった理由。"""
    v, code = r["verdict"], r.get("code", "")
    if v in ("support", "refute"):
        return BASIS_SUB.get(basis, "")
    if v == "review":
        return code if code in ("conflict", "split", "unsure") else "ambiguous"
    if v == "weak":
        return code if code in ("other", "badquote") else "notin"
    return code if code in SUBS["unknown"] else "nollm"


def _extra(r: dict) -> dict:
    """接続ごとの判定のまとめ（画面のカードに出す）。"""
    return {k: r[k] for k in ("by_conn", "split", "note") if r.get(k)}


def _plain_sub(f: dict) -> str:
    """検算（A）と、出典の読み取りで出した指摘の内訳。"""
    if f["check"] == "A":
        return "self" if f.get("kind") == "cross" else "calc"
    if f.get("kind") == "cite_missing":
        return "uncited"
    return f.get("sub") if f.get("sub") in SUBS[f["verdict"]] else ""


def why_internal(eff: dict) -> str:
    """社外秘として扱う理由（画面と注意書きに出す 1 文の頭）。"""
    doc = any(w["kind"] == "doc" for w in eff["why"])
    src = [w["name"] for w in eff["why"] if w["kind"] == "source"]
    if doc and src:
        return f"この資料と、根拠の資料 {len(src)} 件が社外秘な"
    if src:
        return "根拠の資料（" + "・".join(src[:3]) + ("ほか" if len(src) > 3 else "") + "）が社外秘な"
    return "この資料は社外秘な"


def meta_locs(nums: list[int]) -> str:
    return "p." + ", ".join(str(n) for n in nums[:12]) + ("…" if len(nums) > 12 else "")


def _split(text: str, size: int = 500) -> list[str]:
    from .web import _paragraphs
    return _paragraphs(text.replace("\n", "\n\n"), size)

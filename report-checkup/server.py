"""Report Checkup — 受け取った資料（PDF・PowerPoint など）のハルシネーション診断。

    python report-checkup/server.py            # http://127.0.0.1:8770
    python report-checkup/server.py --open     # 起動後にブラウザを開く

標準ライブラリだけで起動する。PDF を読むには pypdf、Selenium での確認には selenium、
Claude（Anthropic）を使うには anthropic を入れる（どれも任意）。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import mimetypes
import os
import re
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from checkup import __version__, config, llm, pipeline, samples  # noqa: E402
from checkup.web import Web  # noqa: E402

APP_ID = "report-checkup"
APP_NAME = "Report Checkup"
STATIC = BASE / "static"
STORE: pipeline.Store | None = None


def caps() -> dict:
    """入っている任意の部品（画面の案内に使う）。"""
    has = lambda m: importlib.util.find_spec(m) is not None  # noqa: E731
    return {"pdf": has("fitz") or has("pypdf"), "selenium": has("selenium"), "z3": has("z3"),
            "anthropic": has("anthropic")}


def test_web(cfg: dict, url: str, query: str) -> dict:
    """設定の画面の「通信を試す」: 検索とページの取得を 1 回ずつ行い、どの道で届いたかを返す。"""
    web = Web(cfg)
    out: dict = {}
    try:
        if query:
            got = web.search(query, n=5)
            out["search"] = {"ok": not got["error"], "engine": got["engine"], "route": got["route"],
                             "tried": got["tried"], "error": got["error"],
                             "results": [{"title": r["title"][:80], "url": r["url"]} for r in got["results"]]}
        if url:
            page = web.fetch(url)
            out["fetch"] = {"ok": page["status"] == "ok", "status": page["status"], "route": page["route"],
                            "note": page["note"], "tried": page["tried"], "title": page["title"], "kind": page["kind"],
                            "chars": sum(len(u["text"]) for u in page["units"]),
                            "head": (page["units"][0]["text"][:200] if page["units"] else "")}
    finally:
        web.close()
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "ReportCheckup/" + __version__
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # noqa: D401 - 静かにする
        if os.environ.get("REPORT_CHECKUP_LOG"):
            super().log_message(fmt, *args)

    # ------------------------------------------------------------ 入出力

    def _json(self, obj, status: int = 200) -> None:
        data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _error(self, msg: str, status: int = 400) -> None:
        self._json({"error": msg}, status)

    def _body(self, limit: int = pipeline.MAX_UPLOAD + 1024) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise pipeline.CheckupError(f"送られた内容が大きすぎます（{pipeline.MAX_UPLOAD // 1024 // 1024} MB まで）")
        return self.rfile.read(n) if n else b""

    def _data(self) -> dict:
        raw = self._body(2 * 1024 * 1024)
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except ValueError as e:
            raise pipeline.CheckupError("JSON を読めません") from e
        if not isinstance(data, dict):
            raise pipeline.CheckupError("JSON の形が違います")
        return data

    def _allowed(self) -> bool:
        """ほかのサイトのページからの要求を断る（Host と Origin が自分自身であること）。"""
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        ok_hosts = {"127.0.0.1", "localhost", "[::1]", self.server.server_address[0]}
        if self.server.server_address[0] in ("127.0.0.1", "localhost") and host not in ok_hosts:
            return False
        origin = self.headers.get("Origin")
        if origin and self.command != "GET":
            return urllib.parse.urlsplit(origin).netloc == (self.headers.get("Host") or "")
        return True

    def _static(self, path: str) -> None:
        name = "index.html" if path in ("/", "") else path.lstrip("/")
        f = (STATIC / name).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self._error("見つかりません", 404)
        data = f.read_bytes()
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith("text/") or "javascript" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _route(self) -> None:
        if not self._allowed():
            return self._error("この要求は受け付けません", 403)
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        parts = [urllib.parse.unquote(x) for x in u.path.strip("/").split("/")]
        m = self.command
        try:
            if not u.path.startswith("/api/"):
                return self._static(u.path) if m == "GET" else self._error("見つかりません", 404)
            self._api(m, parts[1:], q)
        except (pipeline.CheckupError, llm.LLMError) as e:
            self._error(str(e))
        except Exception as e:  # noqa: BLE001 - 画面に理由を出す
            self._error(f"内部の失敗: {e}", 500)

    do_GET = do_POST = do_DELETE = _route  # noqa: N815

    # ------------------------------------------------------------ API

    def _api(self, m: str, p: list[str], q: dict) -> None:
        store = STORE
        cfg = config.load()
        if p == ["health"]:
            return self._json({"app": APP_ID, "name": APP_NAME, "version": __version__})
        if p == ["state"] and m == "GET":
            return self._json({"version": __version__, "config": config.public(cfg), "docs": store.list(),
                               "caps": caps(), "llm_ready": config.llm_ready(cfg),
                               "labels": pipeline.VERDICT_LABEL, "order": list(pipeline.VERDICTS),
                               "subs": {v: [{"code": k, "label": a, "hint": b} for k, (a, b) in kinds.items()]
                                        for v, kinds in pipeline.SUBS.items()}})
        if p == ["config"] and m == "POST":
            return self._json({"config": config.public(config.update(cfg, self._data()))})
        if p == ["test", "llm"] and m == "POST":
            return self._json(llm.test(cfg, str(self._data().get("id") or "")))
        if p == ["test", "web"] and m == "POST":
            d = self._data()
            return self._json(test_web(cfg, str(d.get("url") or "").strip(), str(d.get("query") or "").strip()))
        if p == ["sample"] and m == "POST":
            name, data = samples.sample_report()
            meta = store.create(name, data, cfg["check"]["sensitivity"])
            if self._data().get("with_source", True):
                meta = store.add_source(meta["id"], *samples.sample_source())
            return self._json({"meta": meta})
        if p == ["docs"] and m == "POST":
            name = (q.get("name") or ["document"])[0]
            sens = (q.get("sensitivity") or [cfg["check"]["sensitivity"]])[0]
            return self._json({"meta": store.create(name, self._body(), sens)})
        if len(p) >= 2 and p[0] == "docs":
            doc_id, rest = p[1], p[2:]
            if not rest:
                if m == "GET":
                    doc = store.get(doc_id)     # plan: 本体と根拠の資料のいちばん厳しい区分で、使える接続・使わない接続
                    return self._json(doc | {"plan": config.plan(cfg, doc["effective"]["sensitivity"])})
                if m == "DELETE":
                    store.delete(doc_id)
                    return self._json({"ok": True})
            if rest == ["sources"] and m == "POST":
                return self._json({"meta": store.add_source(doc_id, (q.get("name") or ["source"])[0], self._body())})
            if len(rest) == 3 and rest[0] == "sources" and rest[2] == "meta" and m == "POST":
                return self._json({"meta": store.set_source(doc_id, rest[1], **self._data())})
            if len(rest) == 2 and rest[0] == "sources" and m == "DELETE":
                return self._json({"meta": store.remove_source(doc_id, rest[1])})
            if rest == ["run"] and m == "POST":
                return self._json({"run": store.start(doc_id, cfg, self._data())})
            if rest == ["cancel"] and m == "POST":
                store.cancel(doc_id)
                return self._json({"ok": True})
            if rest == ["mark"] and m == "POST":
                d = self._data()
                return self._json({"finding": store.mark(doc_id, str(d.get("finding") or ""), str(d.get("mark") or ""))})
            if rest == ["meta"] and m == "POST":
                return self._json({"meta": store.set_meta(doc_id, **self._data())})
        self._error("見つかりません", 404)


class Server(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"     # Windows では重ねて待ち受けさせない
    daemon_threads = True


def running_app(url: str, timeout: float = 1.5) -> str | None:
    """url で待ち受けている相手のアプリ名（/api/health の app）。応答が無い・別物なら None。"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/api/health", timeout=timeout) as r:
            return str(json.loads(r.read().decode("utf-8")).get("app") or "")
    except Exception:  # noqa: BLE001
        return None


def make_server(host: str, port: int, data_dir: str) -> Server:
    global STORE
    STORE = pipeline.Store(data_dir)
    return Server((host, port), Handler)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):       # 日本語を出せないコンソールでも落とさない
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    ap = argparse.ArgumentParser(description="Report Checkup — 受け取った資料のハルシネーション診断")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--data-dir", default=str(BASE / "data"))
    ap.add_argument("--config", default="", help="設定ファイルの場所（既定: checkup.config.json）")
    ap.add_argument("--open", action="store_true", help="起動後にブラウザを開く")
    args = ap.parse_args(argv)
    if args.config:
        os.environ["REPORT_CHECKUP_CONFIG"] = args.config
    if not re.fullmatch(r"[\w.\-:\[\]]+", args.host):
        print("[エラー] --host の値が正しくありません")
        return 2
    url = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    try:
        server = make_server(args.host, args.port, args.data_dir)
    except OSError:
        if running_app(url) == APP_ID:
            print(f"{APP_NAME} はすでに起動しています: {url}")
            if args.open:
                webbrowser.open(url)
            return 0
        print(f"[エラー] ポート {args.port} は別のアプリが使っています。別の番号で起動してください（例: --port {args.port + 1}）")
        return 1
    print(f"{APP_NAME} {__version__}: {url}  （終了は Ctrl+C）")
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n終了します")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

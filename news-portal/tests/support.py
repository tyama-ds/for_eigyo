"""news-portal のテスト用の土台（標準ライブラリのみ・実際の生成AIもネットワークも使わない）。

- make_env(): アプリ（server.py・docgen.py・index.html・feeds.json・icons/）を一時フォルダに写し、そこから server を
  読み込む（archive.sqlite3・settings.json・exports/ は一時フォルダにできるので、手元のデータに触れない）。
  記事を過去ログに入れ、模擬の生成AI（MockLLM）を設定し、デモ記事モードでサーバーを 127.0.0.1 の空きポートで動かす。
- MockLLM: OpenAI 互換（/v1/chat/completions・ストリーミング）の模擬サーバー。指示文の種類を見て決まった形の回答を返し、
  受け取った指示文を log に残す（指示文に何が入ったかをテストで確かめられる）。mode で失敗の再現もできる。
"""
from __future__ import annotations

import hashlib
import http.client
import importlib.util
import json
import re
import shutil
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
APP_FILES = ("server.py", "docgen.py", "index.html", "feeds.json")

_LINE_RE = re.compile(r"^\[(\d+)\] (?:〔.〕)?(\S+) ([^｜]*)｜(.*)$")
_CITE_RE = re.compile(r"\[(\d{1,4})\]")


def art_id(key: str) -> str:
    return hashlib.md5(("test:" + key).encode("utf-8")).hexdigest()[:16]


def seed_articles(now: float | None = None) -> list[dict]:
    """過去ログに入れる記事（鉄鋼・電池・半導体）。数値・日付・社名を照合のテストに使う。"""
    now = now or time.time()
    rows = [
        # (key, 日数前, 情報源, カテゴリ, 見出し, 要約)
        ("steel1", 2, "鉄鋼新聞", "鉄鋼", "日本製鉄、電炉に約1.2兆円を投資",
         "日本製鉄は電炉への転換に約1兆2000億円を投資すると発表した。2030年までにCO2排出量を30%削減する計画だ。"),
        ("steel2", 3, "日経産業", "鉄鋼", "JFEスチール、水素還元の実証炉を稼働",
         "JFEスチールは水素還元製鉄の実証炉を稼働させた。処理能力は年5万トンで、投資額は300億円。"),
        ("steel3", 5, "鉄鋼新聞", "鉄鋼", "神戸製鋼所、鋼材価格を5%引き上げ",
         "神戸製鋼所は鋼材価格を5%引き上げると発表した。原料高と電力費の上昇を理由に挙げた。"),
        ("steel4", 8, "ロイター", "鉄鋼", "粗鋼生産が前年比3割減",
         "世界の粗鋼生産は前年同月比で3割減った。中国の減産が響いた。"),
        ("batt1", 1, "日経産業", "電池", "パナソニック、車載電池の新工場を建設",
         "パナソニックは車載電池の新工場を建設する。投資額は4500億円で、2027年に稼働する。"),
        ("batt2", 4, "ロイター", "電池", "全固体電池の量産、トヨタが前倒し",
         "トヨタ自動車は全固体電池の量産開始を2027年に前倒しする方針を示した。"),
        ("semi1", 6, "日経産業", "半導体", "ラピダス、2ナノ試作ラインを公開",
         "ラピダスは北海道の工場で2ナノメートル半導体の試作ラインを公開した。"),
        ("semi2", 9, "ロイター", "半導体", "TSMC熊本第2工場、着工へ",
         "TSMCは熊本第2工場の着工を決めた。投資額は2兆円規模になる見通し。"),
    ]
    out = []
    for key, days, src, cat, title, summary in rows:
        ts = now - days * 86400
        out.append({"id": art_id(key), "source_id": "t-" + hashlib.md5(src.encode()).hexdigest()[:6], "source": src,
                    "category": cat, "title": title, "link": f"https://example.com/{key}", "summary": summary,
                    "published": time.strftime("%Y-%m-%dT09:00:00+09:00", time.gmtime(ts + 9 * 3600)), "published_ts": ts})
    return out


class MockLLM:
    """OpenAI 互換の模擬サーバー。log: 受け取った指示文（user の最後の発言）。system_log: システム文。
    mode: "" 通常 ／ "nocite" 書き直しで出典番号を付けない ／ "badcite" 書き直しに範囲外の番号を混ぜる ／
    "ignore_new" 書き直しで追加の記事を使わない ／ "fail" すべて HTTP 500。delay: 1回の応答を遅らせる秒数。"""

    def __init__(self):
        self.log: list[str] = []
        self.system_log: list[str] = []
        self.mode = ""
        self.delay = 0.0
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._send(200, {"data": [{"id": "mock-model"}]})

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
                msgs = body.get("messages") or []
                user = next((m.get("content") or "" for m in reversed(msgs) if m.get("role") == "user"), "")
                mock.log.append(user)
                mock.system_log.append(next((m.get("content") or "" for m in msgs if m.get("role") == "system"), ""))
                if mock.delay:
                    time.sleep(mock.delay)
                if mock.mode == "fail":
                    self._send(500, {"error": {"message": "mock failure"}})
                    return
                text = mock.answer(user)
                if body.get("stream"):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for i in range(0, len(text), 40):
                        chunk = {"choices": [{"delta": {"content": text[i:i + 40]}, "finish_reason": None}]}
                        self.wfile.write(("data: " + json.dumps(chunk, ensure_ascii=False) + "\n\n").encode("utf-8"))
                    self.wfile.write(b'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\ndata: [DONE]\n\n')
                else:
                    self._send(200, {"choices": [{"message": {"role": "assistant", "content": text}, "finish_reason": "stop"}]})

            def _send(self, code, obj):
                data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    # ---- 回答の組み立て
    @staticmethod
    def _article_lines(prompt: str) -> list[tuple[int, str, str, str]]:
        out = []
        for ln in prompt.split("\n"):
            m = _LINE_RE.match(ln.strip())
            if m:
                out.append((int(m.group(1)), m.group(2), m.group(3).strip(), m.group(4).strip()))
        return out

    @staticmethod
    def _block(prompt: str, name: str) -> str:
        m = re.search(r"【" + re.escape(name) + r"[^】]*】\n(.*?)(?:\n\n【|\Z)", prompt, re.S)
        return m.group(1).strip() if m else ""

    def answer(self, p: str) -> str:
        if "の本文だけを Markdown で書き直してください" in p:
            return self._revise(p)
        if "この依頼に合うレポートの構成" in p:   # 自由レポートの構成（2つ目は1つ目と似ているので、サーバーが落とす）
            return json.dumps({"name": "競合の設備投資", "sections": [
                "各社の設備投資（会社ごとに1〜2文）", "各社の設備投資の比較（3項目以内）",
                "投資の狙いの違い（3項目以内）", "商談で使える論点（3項目）"]}, ensure_ascii=False)
        if "箇条書きで抽出してください" in p:   # 部分要約（map）
            arts = self._article_lines(p)
            return "\n".join(f"- {d} {src}: {title} [{n}]" for n, d, src, title in arts[:12]) or "- 該当なし"
        if "部分メモの重複を統合し" in p:   # 多段統合
            return "\n".join(self._block(p, "部分メモ").split("\n")[:20])
        notes = [ln for ln in self._block(p, "部分メモ").split("\n") if _CITE_RE.search(ln)]
        if "部分メモを統合し、Markdown で" in p:   # 最終段（1回で全体）
            heads = re.findall(r"^\d+\. ## (.+)$", p, re.M)
            out = []
            for i, h in enumerate(heads):
                part = notes[i::max(1, len(heads))][:3] or notes[:1]
                out.append("## " + h + "\n" + "\n".join(part))
            return "\n\n".join(out)
        if "の部分だけを Markdown で書いてください" in p:   # 最終段（見出しごと）
            return "\n".join(notes[:3])
        if "【質問】" in p or "質問:" in p:   # 会話
            arts = self._article_lines(p)
            return ("模擬の回答です。" + (f"{arts[0][3]} [{arts[0][0]}]" if arts else "記事からは判断できません。"))
        return "{}"   # JSON を求める指示（要約・事実表・スライド・メールなど）は既定の動き（予備の経路）に任せる

    def _revise(self, p: str) -> str:
        cur = self._block(p, "いまの本文")
        arts = self._article_lines(self._block(p, "記事"))
        new = re.search(r"新しく追加した記事 \[(\d+)\](?:〜\[(\d+)\])?", p)
        new_ns = list(range(int(new.group(1)), int(new.group(2) or new.group(1)) + 1)) if new else []
        by_n = {n: (d, src, title) for n, d, src, title in arts}
        cur_lines = [ln for ln in cur.split("\n") if ln.strip()]
        if "およそ半分の長さ" in p:
            lines = cur_lines[:1]
        elif "いまより詳しく" in p:
            extra = [f"- {by_n[n][0]} {by_n[n][1]}: {by_n[n][2]}（補足） [{n}]" for n in list(by_n)[:3]]
            lines = cur_lines + extra
        else:
            lines = ["- 書き直し: " + re.sub(r"^\s*[-*・]\s*", "", ln) for ln in cur_lines]
        inst = re.search(r"- 利用者の指示: (.+)", p)
        if inst:
            lines.append(f"- 指示を反映: {inst.group(1).strip()} [{(arts[0][0] if arts else 1)}]")
        if new_ns and self.mode != "ignore_new":
            lines += [f"- 追加: {by_n[n][2]} [{n}]" for n in new_ns if n in by_n]
        out = "\n".join(lines)
        if self.mode == "nocite":
            out = _CITE_RE.sub("", out)
        if self.mode == "badcite":
            out += "\n- 範囲外の番号 [9876]"
        return out


class Env:
    """テスト1回分の環境: 一時フォルダのアプリ・模擬の生成AI・動いているサーバー。"""

    def __init__(self, llm: bool = True):
        self.dir = Path(tempfile.mkdtemp(prefix="prism-test-"))
        for f in APP_FILES:
            shutil.copy2(APP_DIR / f, self.dir / f)
        shutil.copytree(APP_DIR / "icons", self.dir / "icons")
        sys.path.insert(0, str(self.dir))
        for name in ("server", "docgen"):   # 前の環境の読み込みを残さない（BASE が別のフォルダを指す）
            sys.modules.pop(name, None)
        spec = importlib.util.spec_from_file_location("server", self.dir / "server.py")
        self.server = importlib.util.module_from_spec(spec)
        sys.modules["server"] = self.server
        spec.loader.exec_module(self.server)
        S = self.server
        self.mock = MockLLM() if llm else None
        if self.mock:
            S.save_settings({"ai": {"provider": "local", "base_url": self.mock.base_url, "model": "mock-model",
                                    "ctx_tokens": 8192, "timeout_s": 30, "stream": True, "no_think": True}})
        self.articles = seed_articles()
        S.archive_add(self.articles)
        S.DEMO = True   # フィードを取りに行かない（デモ記事を返す）
        with S._cache_lock:
            S._cache.update({"articles": S.demo_articles(), "errors": {}, "offline": True,
                             "updated": "2026-01-01T00:00:00+00:00", "ts": time.time()})
        self.httpd = S.ThreadingHTTPServer((S.HOST, 0), S.Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.host = f"127.0.0.1:{self.port}"
        self.url = f"http://{self.host}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.mock:
            self.mock.close()
        try:
            sys.path.remove(str(self.dir))
        except ValueError:
            pass
        shutil.rmtree(self.dir, ignore_errors=True)

    # ---- HTTP
    def request(self, method: str, path: str, body=None, headers: dict | None = None, raw: bytes | None = None):
        """戻り値 (状態, 本文)。本文は JSON なら dict、それ以外は bytes。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        h = {"Host": self.host, **(headers or {})}
        data = raw
        if body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            h.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=h)
            r = conn.getresponse()
            payload = r.read()
            ctype = r.getheader("Content-Type") or ""
            if "json" in ctype:
                return r.status, json.loads(payload.decode("utf-8"))
            return r.status, payload
        finally:
            conn.close()

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def post(self, path: str, body=None, **kw):
        return self.request("POST", path, body if body is not None else {}, **kw)

    def delete(self, path: str, **kw):
        return self.request("DELETE", path, **kw)

    def wait_job(self, job_id: str, timeout: float = 60.0) -> dict:
        """ジョブが done / error になるまで待って、その状態を返す。"""
        end = time.time() + timeout
        while time.time() < end:
            code, j = self.get("/api/research/report/status?id=" + job_id)
            if code == 200 and j.get("state") in ("done", "error"):
                return j
            time.sleep(0.05)
        raise AssertionError(f"job {job_id} did not finish in {timeout}s")

    def make_report(self, **body) -> dict:
        """レポートを作って、保存されたレポートを返す。ids を省くと鉄鋼の4件。"""
        body.setdefault("ids", [art_id(k) for k in ("steel1", "steel2", "steel3", "steel4")])
        body.setdefault("question", "鉄鋼の動向を整理する")
        code, r = self.post("/api/research/report", body)
        assert code == 200 and r.get("ok"), (code, r)
        j = self.wait_job(r["job_id"])
        assert j["state"] == "done", j
        code, d = self.get("/api/research/report?id=" + j["report_id"])
        assert code == 200, (code, d)
        return d["report"]

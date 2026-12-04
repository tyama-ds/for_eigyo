"""M365 Copilot（リサーチエージェント）への接続アダプタ。

Microsoft 365 Copilot の「Researcher（リサーチ）」エージェントに、章ごとの調査プロンプトを
投げて結果を受け取るための **差し替え可能なコネクタ** 群。上位の擬似GEPAリサーチ
（``copilotresearch.py``）はこのインタフェースだけに依存する。

コネクタの種類（``kind``）:

- ``demo``   : LLM も M365 も不要のモック。プロンプト（＝進化した指示）が「出典」「数値」
               「比較」「最新」等を含むほど濃い回答を返すので、擬似GEPAの改善曲線を体験できる。
- ``bridge`` : 人手ブリッジ。各章の完成プロンプトを UI に表示 → 人が M365 Copilot に貼り付け、
               返ってきた回答を貼り戻す。自動化/API が塞がれた社内環境でも確実に動く既定手段。
- ``selenium`` : Edge でリサーチツールを操作（``m365_edge.py``。copilot-bridge の実機対応を
               取り込んだもの）。「リサーチツールを選ぶ」1 ステップだけはアプリ画面で人に
               確認/代行してもらい（bridge と同じ仕組み）、残りは自動。章は同じチャットで
               続けて調べる。失敗時はブラウザを開いたままにし、画面の写真と記録を保存する。
- ``graph``  : 任意の HTTP エンドポイント（Microsoft Graph / 社内 Copilot プロキシ等）へ
               Bearer トークンで POST する汎用コネクタ。要求/応答の JSON パスは設定可能。

すべての ``research()`` は :class:`ChapterResult` を返す（失敗しても例外にせず ok=False で返す）。
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field

# 章プロンプト → 回答。emit で進捗、ask_bridge で人手ブリッジ（bridge コネクタのみ使用）。
EmitFn = Callable[[dict], None]
AskBridgeFn = Callable[[str, dict], dict]


@dataclass
class ChapterResult:
    """1 章分のリサーチ結果。"""

    text: str = ""
    citations: list[str] = field(default_factory=list)
    connector: str = ""
    latency_sec: float = 0.0
    ok: bool = True
    error: str = ""

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "citations": self.citations,
            "connector": self.connector,
            "latency_sec": round(self.latency_sec, 2),
            "ok": self.ok,
            "error": self.error,
        }


_URL_RE = re.compile(r"https?://[^\s)\]<>\"']+")


def extract_citations(text: str) -> list[str]:
    """回答テキストから出典（URL・「出典:」行）を素朴に拾う。重複は除く。"""
    if not text:
        return []
    found: list[str] = []
    for u in _URL_RE.findall(text):
        u = u.rstrip(".,;)]")
        if u not in found:
            found.append(u)
    # 「出典:」「参考:」「Sources:」以降の箇条書きも拾う（URL が無い社内資料参照など）。
    # URL は上で拾い済みなので取り除いてから区切る（/ で URL を割らないため区切りに / は含めない）。
    for m in re.finditer(r"(?:出典|参考(?:文献)?|参照|Sources?|References?)\s*[:：]\s*(.+)",
                         text, re.IGNORECASE):
        tail = _URL_RE.sub("", m.group(1))
        for line in re.split(r"[\n・;、,]|\s{2,}", tail):
            line = re.sub(r"^\[\d+\]\s*", "", line.strip(" -*　[]"))
            if line and "://" not in line and line not in found and 1 < len(line) < 200:
                found.append(line)
    return found[:20]


def _has_pyperclip() -> bool:
    try:
        import pyperclip  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# コネクタ基底
# ---------------------------------------------------------------------------

class BaseConnector:
    kind = "base"
    label = "base"

    def __init__(self, options: dict | None = None):
        self.options = options or {}

    def research(self, prompt: str, *, meta: dict | None = None,
                 emit: EmitFn | None = None, ask_bridge: AskBridgeFn | None = None,
                 should_cancel=None) -> ChapterResult:
        raise NotImplementedError

    def test(self) -> tuple[bool, str]:
        """接続確認。(ok, メッセージ) を返す。"""
        return True, f"{self.label}: 準備OK"

    def close(self) -> None:
        """セッションの後始末（ブラウザ終了など）。既定は何もしない。run 終了時に呼ばれる。"""

    @staticmethod
    def _emit(emit: EmitFn | None, **evt) -> None:
        if emit:
            emit(evt)


# ---------------------------------------------------------------------------
# demo — モック（LLM も M365 も不要）
# ---------------------------------------------------------------------------

class DemoConnector(BaseConnector):
    """指示（プロンプト）の充実度に応じて濃さが変わるモック回答を返す。

    擬似GEPA が指示へ「出典を付ける」「数値で比較する」「最新動向を含める」等を
    追記していくほど、回答が具体的・出典つきになる → 採点が上がる、という改善を再現する。
    """

    kind = "demo"
    label = "デモ（モック）"

    def research(self, prompt, *, meta=None, emit=None, ask_bridge=None,
                 should_cancel=None) -> ChapterResult:
        meta = meta or {}
        time.sleep(float(self.options.get("delay", 0.35)))
        chapter = str(meta.get("chapter", "この章"))
        topic = str(meta.get("topic", "対象テーマ"))
        low = prompt.lower()

        wants_cite = any(k in prompt for k in ("出典", "根拠", "引用")) or "source" in low
        wants_num = any(k in prompt for k in ("数値", "定量", "データ", "統計")) or "quantif" in low
        wants_cmp = any(k in prompt for k in ("比較", "対比", "メリット", "デメリット", "trade"))
        wants_recent = any(k in prompt for k in ("最新", "近年", "トレンド", "2024", "2025",
                                                 "2026"))

        parts = [f"【{chapter}】{topic} に関する調査結果（デモ）。",
                 f"{chapter} の基本的な論点と全体像を整理した。"]
        cites: list[str] = []
        if wants_num:
            parts.append("主要指標: 市場規模は前年比 +12.4%、導入企業は 3 年で約 2.1 倍に拡大（推計"
                         "）。")
        if wants_cmp:
            parts.append("比較: 方式A（低コスト・拡張性中）と方式B（高精度・運用負荷高）の"
                         "トレードオフを 4 観点で対照。用途別には A→小規模、B→基幹が優位。")
        if wants_recent:
            parts.append("最新動向: 直近では規制対応と社内データ連携（RAG）の実装が主戦場になりつつ"
                         "ある。")
        if wants_cite:
            parts.append("結論は下記の出典に基づく。")
            cites = [f"https://example.com/{meta.get('idx', 0)}/whitepaper",
                     f"社内資料: {topic} 調査メモ 2026 第{int(meta.get('idx', 0)) + 1}章"]
            parts.append("出典:\n[1] " + cites[0] + "\n[2] " + cites[1])
        else:
            parts.append("（注: 指示に出典要求が無いため、根拠URLは付していない）")
        text = "\n".join(parts)
        return ChapterResult(text=text, citations=cites, connector=self.kind, latency_sec=0.35)


# ---------------------------------------------------------------------------
# bridge — 人手ブリッジ（各章プロンプトを人が Copilot に貼り、回答を貼り戻す）
# ---------------------------------------------------------------------------

class BridgeConnector(BaseConnector):
    """人手ブリッジ。``ask_bridge(prompt, meta)`` で UI に問い合わせ、貼り戻しを待つ。

    上位（サーバ）が ask_bridge に SSE + 応答待ちの仕組みを渡す。自動化不可の環境で確実。
    """

    kind = "bridge"
    label = "人手ブリッジ（貼り付け）"

    def research(self, prompt, *, meta=None, emit=None, ask_bridge=None,
                 should_cancel=None) -> ChapterResult:
        if ask_bridge is None:
            return ChapterResult(ok=False, connector=self.kind,
                                 error="bridge コネクタは対話サーバ経由でのみ利用できます")
        t0 = time.time()
        resp = ask_bridge(prompt, meta or {})
        if resp.get("decision") == "skip":
            return ChapterResult(ok=False, connector=self.kind, error="ユーザーがこの章をスキップ",
                                 latency_sec=time.time() - t0)
        text = str(resp.get("text", "")).strip()
        if not text:
            return ChapterResult(ok=False, connector=self.kind, error="貼り戻しが空でした",
                                 latency_sec=time.time() - t0)
        return ChapterResult(text=text, citations=extract_citations(text),
                             connector=self.kind, latency_sec=time.time() - t0)


# ---------------------------------------------------------------------------
# selenium — ユーザースクリプト（m365_user_script.py）でリサーチツールを操作
# ---------------------------------------------------------------------------

class SeleniumConnector(BaseConnector):
    r"""Edge で M365 Copilot のリサーチツールを操作するコネクタ（``m365_edge.ResearcherSession``）。

    v0.10 で、同じリポジトリの copilot-bridge（実機で作業の完遂まで確認済み）が実機で踏んだ
    不具合への対処を取り込んだ（入口はチャット画面・「リサーチツール」を表示名で探して押す・
    iframe 内の入力欄・日本語の入力方式・固まらないクリップボード・版ずれの検出・失敗時の記録）。
    リサーチツールの選択は既定で、自動で押した後にアプリ画面で人に確認してもらう（1 回の実行で
    最初の 1 回だけ）。章は同じチャットで続けて調べる。

    options:
      agent_select      : "assist"（既定。自動で押した後に人が確認）/ "manual"（人が選ぶ）/
                          "auto"（自動のみ）
      entry             : "chat"（既定。chat_url を開き表示名で探す）/ "office"（原文の手順）
      chat_url          : Copilot のチャット画面（既定 https://m365.cloud.microsoft/chat/?auth=2）
      researcher_url    : リサーチツールを開いた状態の URL（任意。指定するとそのページを直接開く）
      session_mode      : "same_chat"（既定。同じチャットで章を続ける）/
                          "per_chapter"（章ごとに Edge を開き直す）
      driver_path       : msedgedriver の場所（既定 C:\Driver\edgedriver_win32\msedgedriver.exe。
                          環境変数 EDGEDRIVER_PATH / MSEDGEDRIVER_PATH でも指定可。無い・版が
                          合わないときは Selenium Manager で取り直す）
      total_timeout_sec : 1 章の完了待ちの上限秒（既定なし。画面の「中止」で止められる）

    失敗した章のブラウザは **開いたまま** にし、画面の写真・状態・記録を
    ``~/.llmlab/copilot_debug/<日時>/`` に保存する（エラー文に保存先が出る）。
    """

    kind = "selenium"
    label = "Selenium（リサーチツール・Edge）"

    DEFAULTS = {
        "agent_select": "assist",
        "entry": "chat",
        "chat_url": "https://m365.cloud.microsoft/chat/?auth=2",
        "researcher_url": "",
        "session_mode": "same_chat",
        "driver_path": r"C:\Driver\edgedriver_win32\msedgedriver.exe",
        "total_timeout_sec": None,
    }

    def __init__(self, options: dict | None = None):
        super().__init__(options)
        self._session = None  # same_chat のとき run の間だけ使い回す

    def _opt(self, key):
        v = self.options.get(key)
        return v if v not in (None, "") else self.DEFAULTS.get(key)

    def _driver_path(self) -> str:
        import os

        v = self.options.get("driver_path")
        if v:
            return str(v).strip()
        return (os.environ.get("EDGEDRIVER_PATH") or os.environ.get("MSEDGEDRIVER_PATH")
                or str(self.DEFAULTS["driver_path"]))

    def _total_timeout(self) -> float | None:
        raw = self._opt("total_timeout_sec")
        try:
            return float(raw) if raw not in (None, "", 0, "0") else None
        except (TypeError, ValueError):
            return None

    def test(self) -> tuple[bool, str]:
        try:
            import selenium  # noqa: F401
        except ImportError:
            return False, "selenium が未インストールです（`pip install selenium`）"
        import os

        dp = self._driver_path()
        drv = (f"driver={dp}" if os.path.exists(dp) else
               f"driver_path が見つからないため Selenium Manager で取得します（{dp}）")
        clip = ("pyperclip 検出" if _has_pyperclip() else
                "pyperclip 無し: 回答は画面の文字から読みます"
                "（書式を保つには `pip install pyperclip`）")
        how = {"assist": "自動で押した後にあなたが確認", "manual": "あなたが選ぶ",
               "auto": "自動のみ"}.get(str(self._opt("agent_select")), "")
        return True, (f"selenium 利用可（Edge / {drv} / {clip}）。リサーチツールの選択: {how}。"
                      "実機で確かめるには「実機診断」を押してください")

    def _make_session(self, ask_human, log, should_cancel):
        from . import m365_edge

        return m365_edge.ResearcherSession(
            driver_path=self._driver_path(), total_timeout_sec=self._total_timeout(),
            agent_select=str(self._opt("agent_select")), entry=str(self._opt("entry")),
            chat_url=str(self._opt("chat_url")),
            researcher_url=str(self.options.get("researcher_url") or ""),
            ask_human=ask_human, log=log, should_cancel=should_cancel)

    def research(self, prompt, *, meta=None, emit=None, ask_bridge=None,
                 should_cancel=None) -> ChapterResult:
        ok, msg = self.test()
        if not ok:
            return ChapterResult(ok=False, connector=self.kind, error=msg)

        meta = meta or {}
        # 入力欄では Enter=送信のため、章プロンプトは 1 行へ潰して送る（アプリ側の必要調整）
        research_prompt = " ".join(s.strip() for s in str(prompt).splitlines() if s.strip())
        same_chat = str(self._opt("session_mode")) != "per_chapter"

        def ask_human(message: str) -> bool:
            # アプリ画面（bridge と同じ仕組み）に案内を出し「準備完了」を待つ
            if ask_bridge is not None:
                resp = ask_bridge(message, {"kind": "navigate",
                                            "chapter": meta.get("chapter", "")})
                return resp.get("decision") == "submit"
            try:  # ノートブック等から直接呼んだ場合はコンソールで確認
                input(message + "\n準備ができたら Enter（中止は Ctrl+C）: ")
                return True
            except (EOFError, KeyboardInterrupt):
                return False

        def log(text: str) -> None:
            self._emit(emit, type="progress", stage="selenium", text=text)

        cancel = should_cancel or (lambda: False)
        session = self._session if same_chat else None
        if session is None:
            session = self._make_session(ask_human, log, cancel)
            if same_chat:
                self._session = session
        else:  # 章ごとに emit / ask_bridge / 中止判定を最新のものへ
            session.ask_human, session._log_fn, session.should_cancel = ask_human, log, cancel

        t0 = time.time()
        try:
            text = (session.research(research_prompt) or "").strip()
            if not same_chat:
                session.close()
            return ChapterResult(
                text=text, citations=extract_citations(text), connector=self.kind,
                latency_sec=time.time() - t0, ok=bool(text),
                error="" if text else "回答を読み取れませんでした")
        except Exception as e:  # noqa: BLE001  失敗は UI に返す（アプリは落とさない）
            from . import m365_edge

            # 失敗したブラウザは開いたまま残す（目視確認用）。次の章は新しく開き直す。
            if same_chat:
                self._session = None
            if isinstance(e, m365_edge.Cancelled):
                session.close()
                return ChapterResult(ok=False, connector=self.kind, latency_sec=time.time() - t0,
                                     error=str(e))
            if isinstance(e, m365_edge.CopilotStepError):
                detail = str(e)
            else:
                path = session.save_debug(type(e).__name__)
                detail = f"{type(e).__name__}: {m365_edge.short(e)}" + (f"（記録: {path}）"
                                                                         if path else "")
            return ChapterResult(
                ok=False, connector=self.kind, latency_sec=time.time() - t0,
                error=detail + "（ブラウザは開いたままです。画面でどこまで進んだか確認できます）")

    def diagnose(self, emit: EmitFn | None = None) -> dict:
        """実機診断: 起動 → チャット画面 → 入力欄 → 短い送受信 → リサーチツールの項目。"""
        try:
            from . import m365_edge
        except ImportError as e:
            return {"ok": False, "steps": [{"step": "selenium", "ok": False, "detail": str(e)}]}

        def log(text: str) -> None:
            self._emit(emit, type="progress", stage="diagnose", text=text)

        return m365_edge.diagnose(self._driver_path(), chat_url=str(self._opt("chat_url")),
                                  researcher_url=str(self.options.get("researcher_url") or ""),
                                  log=log)

    def close(self) -> None:
        """run 終了時にオーケストレータから呼ばれる。同じチャットで使った Edge を閉じる。"""
        if self._session is not None:
            self._session.close()
            self._session = None


# ---------------------------------------------------------------------------
# graph — 汎用 HTTP（Microsoft Graph / 社内 Copilot プロキシ）
# ---------------------------------------------------------------------------

class GraphConnector(BaseConnector):
    """任意の HTTP エンドポイントへ Bearer で POST する汎用コネクタ。

    Microsoft Graph の Copilot 系 API や、社内に立てた Copilot プロキシを想定。要求/応答の
    JSON 形状はデプロイ先で異なるため設定で吸収する。

    options:
      endpoint       : POST 先 URL（必須）
      token          : Bearer トークン（または token_env で環境変数名を指定）
      token_env      : トークンを読む環境変数名（既定 M365_COPILOT_TOKEN）
      prompt_field   : リクエスト JSON 内でプロンプトを入れるキー（既定 "message"。ドット区切り可）
      extra_body     : 追加で混ぜるリクエスト JSON（dict）
      answer_path    : 応答 JSON から回答文字列を取り出すパス（ドット区切り、[i] 添字可）
      timeout_sec    : タイムアウト秒（既定 180）
    """

    kind = "graph"
    label = "HTTP/Graph API"

    def _token(self) -> str:
        import os

        return str(self.options.get("token")
                   or os.environ.get(self.options.get("token_env", "M365_COPILOT_TOKEN"),
                                     "")).strip()

    def test(self) -> tuple[bool, str]:
        if not self.options.get("endpoint"):
            return False, "endpoint（POST先URL）が未設定です"
        if not self._token():
            return False, "トークンが未設定です（options.token か環境変数 M365_COPILOT_TOKEN）"
        return True, f"endpoint={self.options['endpoint']}"

    @staticmethod
    def _set_path(obj: dict, path: str, value) -> None:
        keys = path.split(".")
        for k in keys[:-1]:
            obj = obj.setdefault(k, {})
        obj[keys[-1]] = value

    @staticmethod
    def _get_path(obj, path: str):
        for part in re.findall(r"[^.\[\]]+", path):
            if isinstance(obj, list):
                obj = obj[int(part)]
            elif isinstance(obj, dict):
                obj = obj.get(part)
            else:
                return None
        return obj

    def research(self, prompt, *, meta=None, emit=None, ask_bridge=None,
                 should_cancel=None) -> ChapterResult:
        ok, msg = self.test()
        if not ok:
            return ChapterResult(ok=False, connector=self.kind, error=msg)
        import httpx

        body: dict = dict(self.options.get("extra_body") or {})
        self._set_path(body, self.options.get("prompt_field", "message"), prompt)
        headers = {"Authorization": f"Bearer {self._token()}",
                   "Content-Type": "application/json"}
        t0 = time.time()
        try:
            self._emit(emit, type="progress", stage="http", text="HTTP POST 送信")
            r = httpx.post(self.options["endpoint"], json=body, headers=headers,
                           timeout=float(self.options.get("timeout_sec", 180)))
            r.raise_for_status()
            data = r.json()
        except Exception as e:  # noqa: BLE001
            return ChapterResult(ok=False, connector=self.kind, latency_sec=time.time() - t0,
                                 error=f"{type(e).__name__}: {e}")
        answer_path = self.options.get("answer_path")
        text = self._get_path(data, answer_path) if answer_path else data
        if not isinstance(text, str):
            text = json.dumps(text, ensure_ascii=False)
        return ChapterResult(text=text.strip(), citations=extract_citations(text),
                             connector=self.kind, latency_sec=time.time() - t0,
                             ok=bool(text.strip()))


# ---------------------------------------------------------------------------
# ファクトリ
# ---------------------------------------------------------------------------

_CONNECTORS = {
    "demo": DemoConnector,
    "bridge": BridgeConnector,
    "selenium": SeleniumConnector,
    "graph": GraphConnector,
}


def make_connector(kind: str, options: dict | None = None) -> BaseConnector:
    """コネクタを生成する。未知の種類は demo にフォールバック。"""
    cls = _CONNECTORS.get((kind or "demo").lower(), DemoConnector)
    return cls(options or {})


def connector_kinds() -> list[dict]:
    """UI 用: 利用可能なコネクタの一覧（種類とラベル）。"""
    return [{"kind": k, "label": cls.label} for k, cls in _CONNECTORS.items()]

"""設定（LLM の接続・点検の既定・外部の確認）。

LLM の接続は、いくつでも登録できる（llm.profiles）。1 回の点検の中で、同時に使う:
  - 主のモデル（llm.primary、点検のたびに選べる）: 主張の抜き出しと判定
  - 別モデル（judge を付けた、主のモデルのほかの接続すべて）: 念入りの点検で、それぞれ 1 回ずつ判定する
接続の種類は openai（OpenAI 互換: Ollama / LM Studio / vLLM のローカル LLM、OpenAI）・azure（Azure OpenAI）・
anthropic（Claude。公式 SDK）。どの接続も location（local = 社外秘の資料を送ってよい / cloud = 公開の資料だけ）を持つ。
受け取った資料は既定で社外秘として扱い、社外秘の資料の点検には location が local の接続だけを使う（plan）。

設定ファイルは api_key を含むためリポジトリに入れない（.gitignore 済み）。
保存先はアプリ直下の checkup.config.json（--config または環境変数 REPORT_CHECKUP_CONFIG で変えられる）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE / "checkup.config.json"
SECRET_KEYS = ("api_key",)
PROVIDERS = ("openai", "azure", "anthropic")
EFFORTS = ("", "low", "medium", "high", "xhigh", "max")
MAX_PROFILES = 12
DEPTHS = ("standard", "deep")
SCOPES = ("support", "all")
HTTP_ENGINES = ("duckduckgo", "google", "yahoo")
BROWSER_ENGINES = ("google", "yahoo", "duckduckgo")
BROWSERS = ("auto", "edge", "chrome")

DEFAULT_PROFILE: dict = {
    "id": "",                    # 接続を区別する名前（英数字。自動で付く）
    "name": "",                  # 画面に出す名前
    "provider": "openai",        # openai（OpenAI 互換）/ azure（Azure OpenAI）/ anthropic（Claude）
    "base_url": "",              # openai: …/v1、azure: https://<res>.openai.azure.com、anthropic: 空でよい
    "api_key": "",               # anthropic は空なら環境変数（ANTHROPIC_API_KEY）や ant auth login の資格情報
    "model": "",                 # azure はデプロイ名
    "api_version": "2024-10-21",  # azure のみ
    "max_tokens": 2048,          # anthropic は思考にも使うので、16000 より小さい値は 16000 として送る
    "timeout": 180.0,
    "effort": "",                # anthropic のみ: 考える深さ（空 = モデルの既定）
    "location": "local",         # local = 社外秘の資料を送ってよい / cloud = 公開の資料だけ
    "use_proxy": False,          # False なら環境変数のプロキシも使わず直結
    "proxy_url": "",
    "enabled": False,            # 点検に使う
    "judge": True,               # 念入りの点検で、別モデルとして判定に加える
}

# 初めて起動したときに並べるひな形（必要なものだけ埋めて「使う」を入れる。要らないものは消してよい）
TEMPLATES: tuple[dict, ...] = (
    {"id": "local", "name": "ローカル LLM（Qwen など）", "provider": "openai",
     "base_url": "http://127.0.0.1:11434/v1", "location": "local", "enabled": True},
    {"id": "azure", "name": "Azure OpenAI", "provider": "azure", "location": "cloud", "use_proxy": True},
    {"id": "openai", "name": "OpenAI", "provider": "openai", "base_url": "https://api.openai.com/v1",
     "location": "cloud", "use_proxy": True},
    {"id": "anthropic", "name": "Claude（Anthropic）", "provider": "anthropic", "model": "claude-opus-5-5",
     "max_tokens": 16000, "timeout": 300.0, "location": "cloud", "use_proxy": True},
)

DEFAULT_CONFIG: dict = {
    "llm": {
        "primary": "local",           # 主のモデルにする接続の id（点検のたびに画面で変えられる）
        "profiles": [],               # 接続の一覧（clean で DEFAULT_PROFILE の形に整える。無ければ TEMPLATES）
    },
    "check": {
        "depth": "standard",          # standard = 層 1〜3 / deep = 層 1〜4（判定を繰り返す）
        "repeats": 5,                 # 念入り: 同じ主張の判定を取る回数（1 回目を含む。1〜15）
        "repeat_scope": "support",    # support = 1 回目が「支持」の主張だけ繰り返す / all = すべて
        "use_alt": True,              # 念入り: 別モデル（judge を付けたほかの接続）にも 1 回ずつ判定させる
        "flip_limit": 0.2,            # フリップ率がこれを超えたら「要確認」（0 なら少しでも割れたら要確認）
        "repeat_temperature": 0.7,    # 2 回目以降の温度（0 だと同じ答えが返りやすく、割れ方が見えない）
        "max_claims": 200,            # 1 つの資料から抜き出す主張の上限
        "per_page": 8,                # 1 ページから抜き出す主張の上限
        "sensitivity": "internal",    # 新しく入れた資料の既定の区分（internal = 社外秘 / public = 公開）
    },
    "web": {
        "enabled": True,              # 出典の確認で外へ通信する（外へ出るのは出典の URL・DOI・文献の題名だけ）
        "use_proxy": True,
        "proxy_url": "",              # 空なら環境変数、無ければ Windows のシステムのプロキシ
        "engines": ["duckduckgo", "google", "yahoo"],   # HTTP で試す検索サイトの順
        "timeout": 20.0,
        "max_mb": 20,                 # ダウンロードする 1 ファイルの上限
        "delay": 2.0,                 # 同じサイトへ続けて通信するときに空ける秒数
        "max_sources": 40,            # 1 回の点検で確かめる出典の上限
        "browser": {                  # HTTP で届かないときに切り替える Selenium
            "enabled": True,
            "kind": "auto",           # auto（Windows は Edge → Chrome、ほかは Chrome → Edge）/ edge / chrome
            "driver_path": "",        # 空なら Selenium Manager に任せる
            "binary_path": "",
            "headless": False,        # False: ブラウザの窓を出す（何を開いているか見える）
            "engines": ["google", "yahoo"],   # 目的のページへ行く前に通る検索サイトの順
            "page_timeout": 30.0,
        },
        # テスト・社内の検索サイト用: 検索サイトの URL を差し替える
        # {"google": {"search": "http://…/search?q={q}", "home": "http://…/", "box": "q"}}
        "engine_urls": {},
        "allow_private": False,       # テスト用: 社内のアドレスも取る（画面からは変えられない）
    },
}

_lock = threading.Lock()


def _merge(base: dict, data: dict) -> dict:
    """型が一致するキーだけ上書きする（知らないキー・型の違う値は捨てる）。"""
    out = copy.deepcopy(base)
    if not isinstance(data, dict):
        return out
    for key, default in base.items():
        if key not in data:
            continue
        val = data[key]
        if isinstance(default, dict):
            out[key] = _merge(default, val) if default else (copy.deepcopy(val) if isinstance(val, dict) else {})
        elif isinstance(default, bool):
            if isinstance(val, bool):
                out[key] = val
        elif isinstance(default, (int, float)):
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                out[key] = type(default)(val)
        elif isinstance(default, list):
            if isinstance(val, list):
                out[key] = [str(x) for x in val][:20]
        elif isinstance(val, type(default)):
            out[key] = val
    return out


def _pick(values, allowed, fallback) -> list[str]:
    got = [v for v in values if v in allowed]
    return list(dict.fromkeys(got)) or list(fallback)


def _profile(item: dict) -> dict:
    p = _merge(DEFAULT_PROFILE, item)
    if p["provider"] not in PROVIDERS:
        p["provider"] = "openai"
    if p["location"] not in ("local", "cloud"):
        p["location"] = "local"
    if p["effort"] not in EFFORTS:
        p["effort"] = ""
    p["max_tokens"] = max(256, min(64000, p["max_tokens"]))
    p["timeout"] = max(5.0, min(1800.0, p["timeout"]))
    p["base_url"] = p["base_url"].strip().rstrip("/")
    p["model"] = p["model"].strip()
    p["name"] = p["name"].strip()[:40]
    p["id"] = re.sub(r"[^a-z0-9_-]", "", p["id"].lower())[:24]
    return p


def _llm(raw) -> dict:
    """接続の一覧を整える。古い形（main / alt の 2 つ）は接続の一覧へ移す。"""
    raw = raw if isinstance(raw, dict) else {}
    items = raw.get("profiles")
    primary = raw.get("primary") if isinstance(raw.get("primary"), str) else ""
    if not isinstance(items, list):
        items = [dict(t) for t in TEMPLATES]
        primary = primary or "local"
        old = raw.get("main")
        if isinstance(old, dict):                 # 0.1 の設定ファイル
            items = [{**old, "id": "main", "name": "主のモデル", "enabled": True}]
            alt = raw.get("alt")
            if isinstance(alt, dict) and (alt.get("base_url") or alt.get("model")):
                items.append({**alt, "id": "alt", "name": "別モデル", "enabled": True})
            items += [dict(t) for t in TEMPLATES if t["id"] != "local"]
            primary = "main"
    out: list[dict] = []
    for item in [x for x in items if isinstance(x, dict)][:MAX_PROFILES]:
        p = _profile(item)
        taken = {x["id"] for x in out}
        if not p["id"] or p["id"] in taken:
            p["id"] = next(f"c{n}" for n in range(1, MAX_PROFILES + 2) if f"c{n}" not in taken)
        p["name"] = p["name"] or p["model"] or p["id"]
        out.append(p)
    ids = [p["id"] for p in out]
    if primary not in ids:
        primary = next((p["id"] for p in out if p["enabled"]), ids[0] if ids else "")
    return {"primary": primary, "profiles": out}


def clean(cfg: dict) -> dict:
    """値の範囲を整える。"""
    cfg = cfg if isinstance(cfg, dict) else {}
    c = _merge(DEFAULT_CONFIG, {k: v for k, v in cfg.items() if k != "llm"})
    c["llm"] = _llm(cfg.get("llm"))
    ck = c["check"]
    if ck["depth"] not in DEPTHS:
        ck["depth"] = "standard"
    if ck["repeat_scope"] not in SCOPES:
        ck["repeat_scope"] = "support"
    if ck["sensitivity"] not in ("internal", "public"):
        ck["sensitivity"] = "internal"
    ck["repeats"] = max(1, min(15, ck["repeats"]))
    ck["flip_limit"] = max(0.0, min(0.49, ck["flip_limit"]))
    ck["repeat_temperature"] = max(0.0, min(1.5, ck["repeat_temperature"]))
    ck["max_claims"] = max(1, min(2000, ck["max_claims"]))
    ck["per_page"] = max(1, min(30, ck["per_page"]))
    w = c["web"]
    w["engines"] = _pick(w["engines"], HTTP_ENGINES, DEFAULT_CONFIG["web"]["engines"])
    w["timeout"] = max(3.0, min(120.0, w["timeout"]))
    w["max_mb"] = max(1, min(200, w["max_mb"]))
    w["delay"] = max(0.0, min(30.0, w["delay"]))
    w["max_sources"] = max(1, min(500, w["max_sources"]))
    b = w["browser"]
    if b["kind"] not in BROWSERS:
        b["kind"] = "auto"
    b["engines"] = _pick(b["engines"], BROWSER_ENGINES, DEFAULT_CONFIG["web"]["browser"]["engines"])
    b["page_timeout"] = max(5.0, min(180.0, b["page_timeout"]))
    return c


def path() -> Path:
    return Path(os.environ.get("REPORT_CHECKUP_CONFIG") or CONFIG_FILE)


def load() -> dict:
    with _lock:
        try:
            data = json.loads(path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
    return clean(data)


def save(cfg: dict) -> dict:
    c = clean(cfg)
    with _lock:
        p = path()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(json.dumps(c, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, p)
    return c


def public(cfg: dict) -> dict:
    """画面へ返す形（api_key は伏せ、入っているかだけを返す）。"""
    c = copy.deepcopy(cfg)
    for p in c["llm"]["profiles"]:
        for k in SECRET_KEYS:
            p[k + "_set"] = bool(p.get(k))
            p[k] = ""
        p["ready"] = ready(p)
    c["web"].pop("allow_private", None)
    return c


def update(cfg: dict, patch: dict) -> dict:
    """画面からの変更を重ねて保存する。

    llm.profiles は一覧ごと置き換える（無くなった接続は消える）。同じ id の接続の、空の api_key は「変えない」。
    allow_private・engine_urls は画面から変えられない。
    """
    patch = copy.deepcopy(patch) if isinstance(patch, dict) else {}
    new = patch.pop("llm", None)
    llm = copy.deepcopy(cfg["llm"])
    if isinstance(new, dict):
        if isinstance(new.get("profiles"), list):
            old = {p["id"]: p for p in cfg["llm"]["profiles"]}
            for p in new["profiles"]:
                if not isinstance(p, dict):
                    continue
                for k in SECRET_KEYS:
                    if not p.get(k) and not p.pop(k + "_clear", False):
                        p[k] = old.get(str(p.get("id") or ""), {}).get(k, "")
            llm["profiles"] = new["profiles"]
        if isinstance(new.get("primary"), str):
            llm["primary"] = new["primary"]
    if isinstance(patch.get("web"), dict):
        patch["web"].pop("allow_private", None)
        patch["web"].pop("engine_urls", None)
    merged = _merge(cfg, patch)
    merged["llm"] = llm
    merged["web"]["allow_private"] = cfg["web"].get("allow_private", False)
    merged["web"]["engine_urls"] = cfg["web"].get("engine_urls", {})
    return save(merged)


# ------------------------------------------------------------ 接続の選び方

def configured(p: dict) -> bool:
    """呼び出せるだけの中身が入っている（Claude は URL が空でよい）。"""
    return bool(p and p.get("model") and (p.get("base_url") or p.get("provider") == "anthropic"))


def ready(p: dict) -> bool:
    """点検に使える（「使う」が入っていて、中身も入っている）。"""
    return bool(p and p.get("enabled")) and configured(p)


def allowed(p: dict, sensitivity: str) -> bool:
    """この区分の資料を送ってよい接続か（社外秘は local だけ）。"""
    return sensitivity == "public" or p.get("location") != "cloud"


def profile(cfg: dict, pid: str) -> dict:
    return next((p for p in cfg["llm"]["profiles"] if p["id"] == pid), {})


def title(p: dict) -> str:
    """画面・記録に出す名前（名前 / モデル）。"""
    name, model = p.get("name") or "", p.get("model") or ""
    return f"{name} / {model}" if name and model and model not in name else name or model or p.get("id", "")


def plan(cfg: dict, sensitivity: str = "internal", main: str = "") -> dict:
    """この区分の資料の点検で、どの接続を使うか。

    {main: 主のモデルの id（無ければ ""）, judges: 別モデルの id, usable: 使える接続の id,
     skipped: 資料が社外秘なので使わない接続の id, asked: 指定された主のモデルが使えなかったときの id}
    """
    on = [p for p in cfg["llm"]["profiles"] if ready(p)]
    ok = [p for p in on if allowed(p, sensitivity)]
    ids = [p["id"] for p in ok]
    want = main or cfg["llm"].get("primary") or ""
    pick = want if want in ids else (ids[0] if ids else "")
    return {"main": pick,
            "judges": [p["id"] for p in ok if p["id"] != pick and p["judge"]],
            "usable": ids,
            "skipped": [p["id"] for p in on if not allowed(p, sensitivity)],
            "asked": main if main and main != pick else ""}


def llm_ready(cfg: dict, sensitivity: str = "public") -> bool:
    """点検に使える接続が 1 つでもあるか。"""
    return bool(plan(cfg, sensitivity)["main"])

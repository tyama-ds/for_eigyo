"""設定（LLM の接続・点検の既定・外部の確認）。

LLM は 2 つ登録できる:
  - main: 主張の抜き出しと判定に使う
  - alt : 念入りの点検で「別モデル」として判定を取る（入れていなければ使わない）
どちらも location（local = 社内・ローカル / cloud = クラウド）を持つ。受け取った資料は既定で社外秘として扱い、
社外秘の資料を cloud の接続へ送ろうとすると llm.PolicyError で止まる。

設定ファイルは api_key を含むためリポジトリに入れない（.gitignore 済み）。
保存先はアプリ直下の checkup.config.json（--config または環境変数 REPORT_CHECKUP_CONFIG で変えられる）。
"""
from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CONFIG_FILE = BASE / "checkup.config.json"
SECRET_KEYS = ("api_key",)
PROVIDERS = ("openai", "azure")
DEPTHS = ("standard", "deep")
SCOPES = ("support", "all")
HTTP_ENGINES = ("duckduckgo", "google", "yahoo")
BROWSER_ENGINES = ("google", "yahoo", "duckduckgo")
BROWSERS = ("auto", "edge", "chrome")

DEFAULT_PROFILE: dict = {
    "provider": "openai",        # openai（OpenAI 互換: Ollama / LM Studio / vLLM / OpenAI など）/ azure（Azure OpenAI）
    "base_url": "",              # openai: …/v1、azure: https://<res>.openai.azure.com
    "api_key": "",
    "model": "",                 # azure はデプロイ名
    "api_version": "2024-10-21",  # azure のみ
    "max_tokens": 2048,
    "timeout": 180.0,
    "location": "local",         # local = 社外秘の資料を送ってよい / cloud = 公開の資料だけ
    "use_proxy": False,          # False なら環境変数のプロキシも使わず直結
    "proxy_url": "",
}

DEFAULT_CONFIG: dict = {
    "llm": {
        "main": {**DEFAULT_PROFILE, "base_url": "http://127.0.0.1:11434/v1"},
        "alt": {**DEFAULT_PROFILE},
    },
    "check": {
        "depth": "standard",          # standard = 層 1〜3 / deep = 層 1〜4（判定を繰り返す）
        "repeats": 5,                 # 念入り: 同じ主張の判定を取る回数（1 回目を含む。1〜15）
        "repeat_scope": "support",    # support = 1 回目が「支持」の主張だけ繰り返す / all = すべて
        "use_alt": True,              # 念入り: 別モデル（llm.alt）にも 1 回判定させる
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


def clean(cfg: dict) -> dict:
    """値の範囲を整える。"""
    c = _merge(DEFAULT_CONFIG, cfg)
    for name in ("main", "alt"):
        p = c["llm"][name]
        if p["provider"] not in PROVIDERS:
            p["provider"] = "openai"
        if p["location"] not in ("local", "cloud"):
            p["location"] = "local"
        p["max_tokens"] = max(256, min(32768, p["max_tokens"]))
        p["timeout"] = max(5.0, min(1800.0, p["timeout"]))
        p["base_url"] = p["base_url"].strip().rstrip("/")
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
    for p in c["llm"].values():
        for k in SECRET_KEYS:
            p[k + "_set"] = bool(p.get(k))
            p[k] = ""
    c["web"].pop("allow_private", None)
    return c


def update(cfg: dict, patch: dict) -> dict:
    """画面からの変更を重ねて保存する。空の api_key は「変えない」。allow_private は画面から変えられない。"""
    patch = copy.deepcopy(patch) if isinstance(patch, dict) else {}
    for name, p in (patch.get("llm") or {}).items():
        if isinstance(p, dict) and name in cfg["llm"]:
            for k in SECRET_KEYS:
                if not p.get(k) and not p.pop(k + "_clear", False):
                    p[k] = cfg["llm"][name].get(k, "")
    if isinstance(patch.get("web"), dict):
        patch["web"].pop("allow_private", None)
        patch["web"].pop("engine_urls", None)
    merged = _merge(cfg, patch)
    merged["web"]["allow_private"] = cfg["web"].get("allow_private", False)
    merged["web"]["engine_urls"] = cfg["web"].get("engine_urls", {})
    return save(merged)


def llm_ready(cfg: dict, name: str = "main") -> bool:
    p = cfg["llm"].get(name) or {}
    return bool(p.get("base_url") and p.get("model"))

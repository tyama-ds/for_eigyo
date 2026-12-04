"""このフォルダのプログラムが、配布したときのままかを確かめる。

実機での様子: 別の AI がこのフォルダのプログラムを書き換えた後、中継ごと動かなくなった。どのファイルが
変わったのかが分からず、直しようがなかった。ここでは、配布時の各ファイルの指紋（SHA-256）の一覧
（``bridge/manifest.json``）と今のファイルを比べ、変わった・無くなった・増えた・文法が壊れたファイルを挙げる。

- 比べるのはプログラムだけ（``server.py``・``start.bat``・``bridge/``・``tools/``・``config.example.json``・
  ``requirements.txt``）。``config.json``・ログ・プロファイルは見ない（人が変えるものなので）
- 改行（CRLF / LF）の違いは、違いに数えない（Windows の git は改行を変えることがある）
- 見るだけで、何も書き換えない。元に戻すのは人（README の「動かなくなったとき」）
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "bridge/manifest.json"
TOP_FILES = ("server.py", "start.bat", "config.example.json", "requirements.txt")
FOLDERS = ("bridge", "tools")


def listed(root: Path = ROOT) -> list[str]:
    """確かめる対象のファイル（フォルダからの相対パス、/ 区切り、並べ替え済み）。"""
    root = Path(root)
    names = [name for name in TOP_FILES if (root / name).is_file()]
    for folder in FOLDERS:
        base = root / folder
        if base.is_dir():
            names += [f"{folder}/{p.name}" for p in base.iterdir() if p.is_file() and p.suffix == ".py"]
    return sorted(names)


def fingerprint(path: Path) -> str:
    data = Path(path).read_bytes().replace(b"\r\n", b"\n")
    return hashlib.sha256(data).hexdigest()


def build(root: Path = ROOT, version: str = "") -> dict:
    root = Path(root)
    return {"version": version, "files": {name: fingerprint(root / name) for name in listed(root)}}


def syntax_error(path: Path) -> str:
    """Python のファイルが読み込めるか。壊れていれば「行番号: 理由」、問題なければ空。"""
    try:
        compile(Path(path).read_bytes(), str(path), "exec")
    except SyntaxError as e:
        return f"{e.lineno or '?'} 行目: {e.msg}"
    except (OSError, ValueError) as e:
        return str(e)[:120]
    return ""


def check(root: Path = ROOT) -> dict:
    """配布時と比べた結果。known が False なら、指紋の一覧そのものが無い・読めない。"""
    root = Path(root)
    result = {"known": False, "version": "", "changed": [], "missing": [], "added": [], "broken": []}
    for name in listed(root):
        if name.endswith(".py"):
            why = syntax_error(root / name)
            if why:
                result["broken"].append(f"{name}（{why}）")
    try:
        manifest = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
        files = dict(manifest["files"])
    except (OSError, ValueError, KeyError, TypeError):
        return result
    result["known"] = True
    result["version"] = str(manifest.get("version") or "")
    present = set(listed(root))
    for name, digest in sorted(files.items()):
        if name not in present:
            result["missing"].append(name)
        elif fingerprint(root / name) != digest:
            result["changed"].append(name)
    result["added"] = sorted(present - set(files))
    return result


def same(result: dict) -> bool:
    return bool(result.get("known")) and not any(result.get(key) for key in ("changed", "missing", "added", "broken"))


def summary(result: dict) -> str:
    """確かめた結果を、人が読む文にする。"""
    lines = []
    if not result.get("known"):
        lines.append(f"配布時の指紋の一覧（{MANIFEST}）が無い、または読めません。配布版と比べられません")
    for key, label in (("broken", "文法が壊れていて読み込めないファイル"), ("changed", "配布版から書き換えられたファイル"),
                       ("missing", "配布版にあるのに無いファイル"), ("added", "配布版に無いファイル")):
        if result.get(key):
            lines.append(f"{label}: " + "、".join(result[key]))
    if not lines:
        return f"配布版（{result.get('version') or '?'}）のままです"
    return "\n".join(lines)

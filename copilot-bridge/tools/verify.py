"""このフォルダのプログラムが、配布したときのままかを確かめる（見るだけで、何も書き換えない）。

    python tools/verify.py

- 「配布版のままです」と出れば、プログラムは変わっていない
- 書き換えられた・無い・増えた・文法が壊れたファイルがあれば、名前を挙げて終了コード 1 で終わる
- 元に戻す方法は README の「動かなくなったとき」

開発用: ``--write`` で、今のファイルから指紋の一覧（bridge/manifest.json）を作り直す（配布する側だけが使う）。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass

from bridge import integrity  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="copilot-bridge のプログラムが配布版のままかを確かめる")
    p.add_argument("--write", action="store_true", help="（配布する側）指紋の一覧を作り直す")
    a = p.parse_args(argv)
    if a.write:
        from bridge import __version__

        path = integrity.ROOT / integrity.MANIFEST
        path.write_text(json.dumps(integrity.build(version=__version__), ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
        print(f"{integrity.MANIFEST} を作り直しました（{__version__}）")
        return 0
    result = integrity.check()
    print(integrity.summary(result))
    if integrity.same(result):
        return 0
    print("\n元に戻すには: README の「動かなくなったとき」を見てください"
          "（git で取った場合は、このフォルダの 1 つ上で  git checkout -- copilot-bridge ）")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

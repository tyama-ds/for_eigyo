"""テスト用のサーバーを立てる（ブラウザのテスト・手元での確認用）。
一時フォルダに写したアプリ＋模擬の生成AI＋過去ログの記事 8 件。実際のデータ・生成AI・ネットワークは使わない。

    python tests/serve.py [--port 0] [--no-llm]

起動すると 1 行目に「READY <URL> <模擬の生成AIの URL>」を出す。Enter か Ctrl+C で止める。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import support  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true", help="生成AIを未設定にする")
    args = ap.parse_args()
    env = support.Env(llm=not args.no_llm)
    print(f"READY {env.url} {env.mock.base_url if env.mock else '-'}", flush=True)
    try:
        sys.stdin.readline()
    except KeyboardInterrupt:
        pass
    finally:
        env.close()


if __name__ == "__main__":
    main()

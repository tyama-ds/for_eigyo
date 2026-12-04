"""続きの会話で指示が少しだけ変わったとき、変わった部分だけを伝える文を作る。

実機での様子: 呼び出し元（agent-workbench）の指示は約 2 万 5 千字あり、作業が進むたびに 1 行だけ変わる
（担当の一覧、使える操作の一覧など）。そのたびに指示の全文を送り直していたので、1 回のやり取りが 2〜3 通の
長い投稿になり、Copilot の会話が同じ指示の繰り返しで埋まって、前の話が引き継がれなくなっていた。

ここでは、前の指示と今の指示を行ごとに比べ、変わった行だけを伝える。行が JSON なら、その中の変わった項目
だけにする（操作の一覧なら「外れた操作・加わった操作・変わった操作」、設定なら「変わった項目」）。
変わった分が多いとき（全体の半分を超える等）は None を返し、呼び出し側はこれまでどおり全文を送る。
"""

from __future__ import annotations

import difflib
import json

HEADER = ("【指示の一部が変わりました】これまでに伝えた指示のうち、次の部分だけが変わりました。"
          "ここに書いていない部分は、前に伝えたままです。これまでの会話はそのまま続いています。")
FOOTER = "【指示の変更 ここまで】"
HEADER_EN = ("[Part of the instructions changed] Only the parts below changed. Everything not listed here stays "
             "as it was given before. The conversation so far continues.")
FOOTER_EN = "[End of changed instructions]"

WORDS = {
    "ja": {"line": "次の書き出しの行", "items": "の、次の項目が変わりました", "now": "今", "was": "前", "gone": "なくなりました",
           "removed_line": "なくなった行", "added_line": "加わった行", "old_line": "変わる前の行", "new_line": "変わった後の行",
           "list": "の一覧が変わりました", "out": "一覧から外れたもの", "in": "一覧に加わったもの", "changed": "内容が変わったもの"},
    "en": {"line": "The line that begins", "items": ": these items changed", "now": "now", "was": "was", "gone": "removed",
           "removed_line": "Line removed", "added_line": "Line added", "old_line": "Line before", "new_line": "Line now",
           "list": ": this list changed", "out": "No longer in the list", "in": "Added to the list", "changed": "Changed"},
}

HEAD_CHARS = 80        # どの行かを示すために出す、行の書き出しの長さ
OLD_CHARS = 120        # 「前の値」として出す長さ（長ければ省く。今の値は省かない）
MAX_RATIO = 0.5        # 変わった分の文が、今の指示のこの割合を超えたら、全文を送る
MIN_FULL_CHARS = 1500  # 指示がこれより短いなら、比べずに全文を送る（短いものは全文の方が分かりやすい）


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _parsed(line: str):
    text = line.strip()
    if not text or text[0] not in "{[":
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


def _head(line: str) -> str:
    text = line.strip()
    return text[:HEAD_CHARS] + ("…" if len(text) > HEAD_CHARS else "")


def _short(value) -> str:
    text = value if isinstance(value, str) and not value.startswith(("{", "[")) else _json(value)
    return text if len(text) <= OLD_CHARS else text[:OLD_CHARS] + "…"


def _named(value) -> dict | None:
    """名前つきの項目の一覧（[{"name": ...}, ...]）なら、名前 → 項目。そうでなければ None。"""
    if not isinstance(value, list) or not value:
        return None
    out = {}
    for item in value:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str) or name in out:
            return None
        out[name] = item
    return out


def _object_changes(old: dict, new: dict, prefix: str, words: dict, depth: int = 0) -> list[str]:
    lines = []
    for key in list(new) + [k for k in old if k not in new]:
        name = f"{prefix}{key}"
        if key not in new:
            lines.append(f"  - {name}: {words['gone']}（{words['was']}: {_short(old[key])}）")
        elif key not in old:
            lines.append(f"  - {name}: {words['now']} {_json(new[key])}")
        elif old[key] != new[key]:
            if isinstance(old[key], dict) and isinstance(new[key], dict) and depth < 3:
                lines += _object_changes(old[key], new[key], name + ".", words, depth + 1)
            else:
                lines.append(f"  - {name}: {words['now']} {_json(new[key])}（{words['was']}: {_short(old[key])}）")
    return lines


def _line_change(old: str, new: str, words: dict) -> str:
    a, b = _parsed(old), _parsed(new)
    if isinstance(a, dict) and isinstance(b, dict):
        return f"{words['line']}「{_head(new)}」{words['items']}:\n" + "\n".join(_object_changes(a, b, "", words))
    before, after = _named(a), _named(b)
    if before is not None and after is not None:
        parts = [f"{words['line']}「{_head(new)}」{words['list']}:"]
        gone = [name for name in before if name not in after]
        if gone:
            parts.append(f"  - {words['out']}: " + ", ".join(gone))
        parts += [f"  - {words['in']}: {_json(after[name])}" for name in after if name not in before]
        parts += [f"  - {words['changed']}: {_json(after[name])}" for name in after
                  if name in before and before[name] != after[name]]
        return "\n".join(parts)
    return f"{words['old_line']}: {_short(old)}\n{words['new_line']}: {new}"


def changes(old: str, new: str, lang: str = "ja") -> str | None:
    """前の指示 old と今の指示 new の違いを伝える文。全文を送った方がよいとき（違いが多い・短い）は None。"""
    if not old or not new or old == new or len(new) < MIN_FULL_CHARS:
        return None
    words = WORDS["en" if lang == "en" else "ja"]
    a, b = old.split("\n"), new.split("\n")
    items = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        olds, news = a[i1:i2], b[j1:j2]
        if tag == "replace" and len(olds) == len(news):
            items += [_line_change(o, n, words) for o, n in zip(olds, news)]
            continue
        items += [f"{words['removed_line']}: {_short(o)}" for o in olds if o.strip()]
        items += [f"{words['added_line']}: {n}" for n in news if n.strip()]
    if not items:
        return None   # 空行だけの違い: 伝えるものが無い（呼び出し側は全文を送る）
    en = lang == "en"
    text = (HEADER_EN if en else HEADER) + "\n" + "\n".join(items) + "\n" + (FOOTER_EN if en else FOOTER)
    if len(text) > len(new) * MAX_RATIO:
        return None
    return text

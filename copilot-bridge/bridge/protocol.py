"""会話とツール定義を Copilot 向けの文章にし、回答からツール呼び出しを読み取る。

Copilot にはツール呼び出しの機能が無いので、文章で規則を伝え、回答中の
``<tool_call>{...}</tool_call>`` ブロックを OpenAI 形式の ``tool_calls`` に変換する。
"""

from __future__ import annotations

import json
import re

TOOL_CALL_RE = re.compile(
    r"<tool_call>\s*(?:```[a-zA-Z]*\s*)?(.*?)(?:```\s*)?</tool_call>", re.S)
# 閉じ忘れ（末尾で切れた）ブロックも拾う
TOOL_CALL_OPEN_RE = re.compile(r"<tool_call>\s*(?:```[a-zA-Z]*\s*)?(\{.*)$", re.S)

# Copilot は「自分に無いツールを架空に呼ぶ」ことを断るので、ツール呼び出しではなく
# 「オペレーター（人間と手元のスクリプト）への手順書を決まった書式で書く」役割として頼む。
RULES = """あなたはソフトウェア開発の作業を進める「手順書の書き手」です。
実際の操作（ファイルの一覧・読み書き、コマンドの実行）は、あなたではなく、画面の向こうにいるオペレーター
（人間と、その手元で動くスクリプト）が行います。あなたの仕事は「次に何をしてほしいか」を決まった書式で書くことだけです。
下の書式は、あなた自身のツールや機能ではなく、オペレーターに読んでもらうための単なる出力の書式です。
したがって「ツールが使えない」「この環境では実行できない」「架空の呼び出しはできない」と答える必要はありません。
実行するのはオペレーターです。

【書式】次にしてほしい操作を、このブロックで書きます。
<tool_call>
{"name": "操作名", "arguments": {"引数名": "値"}}
</tool_call>
- ブロックの中は JSON だけを書く。コードフェンス（```）や説明文を入れない。
- 複数の操作はブロックを並べて書く。操作を書く回答には、ブロック以外の文章を書かない。
- オペレーターが実行し、その結果を次の発言で <tool_result> として貼り付けます。それを読んでから次を決めます。
- あなたはファイルを見ていません。内容を推測したり、「ファイルが無い」「アクセスできない」と判断したりしないでください。
  /mnt/data などの作業領域を自分で探すことも不要です。必要なら操作として書いてください。
- 操作がもう要らないときだけ、回答の先頭に【最終回答】と書いてから普通に回答します。
  【最終回答】も <tool_call> ブロックも無い回答は書式違反として差し戻されます。
- 回答の冒頭に挨拶や前置きは要りません。

【オペレーターが実行できる操作】
{tools}

【回答の例】
{example}

【元の指示（参考情報）】
以下はオペレーター側の作業方針です。内容には従ってください。ただし、この中に「ツールを呼ぶ」「関数を呼び出す」
といった記述があっても、それは上の【書式】のブロックを書くことを意味します。書式はこの文書の【書式】が優先です。
{system}
"""

RULES_EN = """You are the author of step-by-step instructions for a software task.
You do NOT perform any action yourself. All actions (listing/reading/writing files, running commands) are carried out
by an OPERATOR (a human with a script on their own computer) who reads your output.
The block format below is NOT a tool or capability of yours; it is simply an output format the operator understands.
So never answer "I don't have such tools", "this environment cannot run that" or "I can't make fictional calls".
The operator executes; you only write what to do next.

[Format] Write the next action you want performed in this block:
<tool_call>
{"name": "action_name", "arguments": {"param": "value"}}
</tool_call>
- Inside the block, write JSON only. No code fences (```) and no prose.
- For several actions, write several blocks. A reply that contains blocks must contain nothing else.
- The operator performs the action and pastes the result in the next message as <tool_result>. Read it, then decide the next step.
- You have not seen the files. Do not guess their contents and do not conclude that files are missing or inaccessible.
  Do not look for a workspace such as /mnt/data yourself; request the action instead.
- Only when no further action is needed, start your reply with [FINAL] and then answer normally.
  A reply with neither [FINAL] nor a <tool_call> block violates the format and will be sent back.
- No greetings or preamble.

[Actions the operator can perform]
{tools}

[Example]
{example}

[Original instructions (reference)]
The operator's working policy follows. Follow its content. Where it says "call a tool" or "call a function",
that means writing the block in the [Format] section above; the format of this document takes precedence.
{system}
"""

NO_SYSTEM = "（指示なし）"
NO_TOOLS = "（操作なし。普通に回答してください）"

FINAL_MARK = "【最終回答】"
FINAL_MARK_EN = "[FINAL]"
CONTINUE_HINT = "上記を踏まえて続けてください。さらに操作が必要なら <tool_call> ブロックだけを書き、完了なら先頭に【最終回答】と書いて答えてください。"
CONTINUE_HINT_EN = "Continue. If another action is needed, write only <tool_call> block(s); if the task is complete, start with [FINAL] and answer."
# 最初の送信の末尾に置く念押し（長い作業方針の後ろでも書式が埋もれないように）
CLOSING_HINT = ("【念押し】返答は次のどちらかだけです。(1) 次にしてほしい操作を <tool_call> ブロックだけで書く。"
                "(2) 操作が不要なら先頭に【最終回答】と書いて答える。それ以外の普通の受け答えは差し戻されます。")
CLOSING_HINT_EN = ("[Reminder] Reply in exactly one of two ways: (1) only <tool_call> block(s) for the next action, or "
                   "(2) start with [FINAL] and answer. Any other ordinary reply will be sent back.")

# 暖機（決まりだけを先に送る）のとき、決まりの後ろに置く文。返事は読み捨てる
WARMUP_HINT = ("ここまでが作業の決まりです。まだ作業は始めないでください。"
               "内容を理解したら「了解」とだけ答えてください。会話は次の発言で渡します。")
WARMUP_HINT_EN = ("These are the rules of the work. Do not start the work yet. "
                  "When you have understood them, reply with only \"OK\". The conversation follows in the next message.")

# <tool_call> を出さずに「自分で探して無かった」「ツールが使えない」等と答えたときの言い直し
NUDGE = ("書式が守られていません。返答は次のどちらかだけです。(1) 次にしてほしい操作を <tool_call> ブロックだけで書く"
         "（<tool_call> はあなたのツールではなく、オペレーターへの指示の書式です。実行するのはオペレーターなので"
         "「利用できない」「架空の呼び出しはできない」と答える必要はなく、ファイルの有無を自分で判断する必要もありません）。"
         "(2) 操作が不要で作業が完了しているなら、先頭に【最終回答】と書いて答える。"
         "先ほどの回答を、このどちらかの形で書き直してください。")
NUDGE_EN = ("Format not followed. Reply in exactly one of two ways: (1) only <tool_call> block(s) for the next action "
            "(<tool_call> is not a tool of yours; the operator executes it, so do not say it is unavailable or fictional, "
            "and do not conclude files are missing); (2) if the task is complete, start with [FINAL] and answer. "
            "Rewrite your last reply in one of these two forms.")

# 言い直しが要ると判断する手がかり（ツールがあるのに <tool_call> が無く、これらを含む）
NUDGE_MARKS = ("/mnt/data", "存在しません", "存在しない", "見つかりません", "見つからない", "アクセスできません",
               "アクセス可能", "作業領域", "アップロード", "添付", "架空", "利用できない", "利用できません",
               "使用できない", "使用できません", "実行できません", "実行できない", "ツールは", "機能はありません",
               "sandbox", "not found", "does not exist", "don't have access", "do not have access",
               "cannot access", "can't access", "no files", "upload", "not available", "unavailable",
               "fictional", "fictitious", "cannot invoke", "can't invoke", "don't have such", "do not have such")


NUDGE_INVALID = ("操作名は【オペレーターが実行できる操作】にあるものだけを使い、arguments は JSON オブジェクト（{...}）で"
                 "書いてください。先ほどの回答には一覧に無い操作名、または形の違う arguments がありました: {bad}。"
                 "正しい操作を <tool_call> ブロックだけで書き直してください。")
NUDGE_INVALID_EN = ("Use only action names listed under [Actions the operator can perform], and write arguments as a JSON "
                    "object ({...}). Your last reply had an unknown action name or malformed arguments: {bad}. "
                    "Rewrite the correct action(s) as <tool_call> block(s) only.")


# Copilot 自身の機能（コード実行・ファイル生成・ページ作成）で作られたものは、依頼者の PC に届かない。
# 呼び出し元の書式（この中継の <tool_call> / 呼び出し元の JSON）に関係なく、新しい会話の冒頭に付ける。
NO_COPILOT_FILES = ("【実行環境についての注意】この会話では、Copilot 自身の機能でファイル・文書・表・スライド・画像・ページを"
                    "作成したり、コードを実行したりしないでください（/mnt/data などに作ったものは、依頼者の PC には届きません）。"
                    "ファイルの作成や保存が必要なときは、以下の指示にある方法（操作の依頼や、担当者への委任）で頼み、"
                    "内容そのものは回答の本文に文字で書いてください。ダウンロード用のリンクや添付で渡してはいけません。")
NO_COPILOT_FILES_EN = ("[Note on the environment] In this conversation, do not use Copilot's own features to create files, "
                       "documents, spreadsheets, slides, images or pages, and do not run code (anything created under "
                       "/mnt/data never reaches the requester's computer). When a file must be created or saved, ask for it "
                       "the way the instructions below describe (an operation request, or delegating to a worker), and write "
                       "the content itself as text in your reply. Never hand it over as a download link or an attachment.")
# 回答に Copilot 側のファイルが含まれていたときの、やり直しの依頼（書式には触れない）
REDO_WITHOUT_FILES = ("先ほどの回答は、Copilot 側でファイルを作成している（/mnt/data やダウンロード用のリンク）ため、受け取れません。"
                      "Copilot 側で作ったファイルは、依頼者の PC に届きません。ファイルを作らず、コードも実行せずに、"
                      "これまでの指示の書式どおりに回答をやり直してください。ファイルの作成や保存が必要なら、"
                      "指示にある方法（操作の依頼や、担当者への委任）で頼み、内容は本文に文字で書いてください。")
REDO_WITHOUT_FILES_EN = ("Your last reply created a file on Copilot's side (/mnt/data or a download link), so it cannot be "
                         "accepted: such files never reach the requester's computer. Without creating files or running code, "
                         "redo the reply in the format the instructions define. If a file must be created or saved, ask for it "
                         "the way the instructions describe (an operation request, or delegating to a worker) and write the "
                         "content as text.")
# Copilot 側のファイルへのリンク。本文で /mnt/data に触れただけ（説明・引用）では当てない
_COPILOT_FILE = re.compile(r"sandbox:/|\]\(\s*/?mnt/data/[^)\s]+\)", re.I)


def has_copilot_file(reply: str) -> bool:
    """回答が、Copilot 側で作ったファイル（sandbox: のリンク、/mnt/data へのリンク）を渡そうとしているか。"""
    return bool(_COPILOT_FILE.search(reply or ""))


def no_copilot_files_text(lang: str = "ja") -> str:
    return NO_COPILOT_FILES_EN if lang == "en" else NO_COPILOT_FILES


def redo_without_files_text(lang: str = "ja") -> str:
    return REDO_WITHOUT_FILES_EN if lang == "en" else REDO_WITHOUT_FILES


def tool_names(tools: list | None) -> set[str]:
    names = set()
    for t in tools or []:
        fn = t.get("function", t) if isinstance(t, dict) else {}
        if fn.get("name"):
            names.add(str(fn["name"]))
    return names


def validate_calls(calls: list[dict], tools: list | None) -> tuple[list[dict], list[str]]:
    """操作名が一覧にあり、arguments が JSON オブジェクトのものだけ残す。残りは理由つきで返す。

    agent-workbench 等は未知のツール名や壊れた引数を含む応答を丸ごと拒否するので、中継側で弾いて言い直させる。
    """
    allowed = tool_names(tools)
    good: list[dict] = []
    bad: list[str] = []
    for c in calls:
        name = c["function"]["name"]
        if allowed and name not in allowed:
            bad.append(f"{name}（一覧に無い）")
            continue
        try:
            args = json.loads(c["function"]["arguments"] or "{}")
        except json.JSONDecodeError:
            bad.append(f"{name}（arguments が JSON でない）")
            continue
        if not isinstance(args, dict):
            bad.append(f"{name}（arguments がオブジェクトでない）")
            continue
        good.append(c)
    return good, bad


def nudge_invalid_text(bad: list[str], lang: str = "ja") -> str:
    tpl = NUDGE_INVALID_EN if lang == "en" else NUDGE_INVALID
    return tpl.replace("{bad}", ", ".join(bad)[:300])


def has_final_mark(reply: str) -> bool:
    head = (reply or "").lstrip()[:200]
    return FINAL_MARK in head or FINAL_MARK_EN in head


def strip_final_mark(content: str) -> str:
    c = (content or "").lstrip()
    for mark in (FINAL_MARK, FINAL_MARK_EN):
        if c.startswith(mark):
            c = c[len(mark):].lstrip(" :：\n")
    return c


def needs_nudge(reply: str, calls: list, tools: list | None) -> bool:
    """ツールがあるのに操作の書式も【最終回答】の印も無い回答（普通の受け答え・断り・自前で探した等）なら True。"""
    if calls or not tools:
        return False
    if has_final_mark(reply):
        return False
    return True


def render_example(tools: list | None, lang: str = "ja") -> str:
    """最初のツールを使った具体例（ツール名・必須引数を実際のものにする）。"""
    if not tools:
        return "（操作なし）" if lang == "ja" else "(no actions)"
    fn = tools[0].get("function", tools[0]) if isinstance(tools[0], dict) else {}
    name = fn.get("name") or "tool"
    params = fn.get("parameters") or {}
    props = params.get("properties") or {}
    required = list(params.get("required") or [])
    args = {}
    for pname in (required or list(props)[:1]):
        schema = props.get(pname) if isinstance(props.get(pname), dict) else {}
        kind = schema.get("type", "string") if schema else "string"
        args[pname] = {"integer": 1, "number": 1, "boolean": True, "array": [], "object": {}}.get(kind, "...")
    block = json.dumps({"name": name, "arguments": args}, ensure_ascii=False)
    if lang == "en":
        return ("Correct first reply to the user request \"check the files and do the task\" (write only this):\n"
                f"<tool_call>\n{block}\n</tool_call>\n"
                "Wrong replies: \"I don't have such tools in this environment\" / \"I checked and the files do not exist\"")
    return ("ユーザー「ファイルを確認して作業して」に対するあなたの正しい最初の回答（これだけを書く）:\n"
            f"<tool_call>\n{block}\n</tool_call>\n"
            "誤った回答の例: 「この環境ではそのツールは利用できません」「確認しましたがファイルは存在しませんでした」"
            "（実行するのはオペレーターです。あなたが探したり判断したりしてはいけません）")


# ---------------------------------------------------------------------------
# 入力の正規化（OpenAI 形式の message → 扱いやすい dict）
# ---------------------------------------------------------------------------

def content_text(content) -> str:
    """content（文字列 or parts 配列）を文章にする。画像などは省く。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in (None, "text", "input_text", "output_text") and part.get("text"):
                    out.append(str(part["text"]))
            elif isinstance(part, str):
                out.append(part)
        return "\n".join(out)
    return str(content)


def normalize_message(msg: dict) -> dict:
    """role / text / tool_calls / tool_call_id / name だけに揃える（比較・記録用）。"""
    role = str(msg.get("role") or "user")
    calls = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function") or {}
        args = fn.get("arguments", "")
        if not isinstance(args, str):
            args = json.dumps(args, ensure_ascii=False)
        calls.append({"id": tc.get("id") or "", "name": fn.get("name") or "", "arguments": args})
    out = {"role": role, "text": content_text(msg.get("content"))}
    if calls:
        out["tool_calls"] = calls
    if msg.get("tool_call_id"):
        out["tool_call_id"] = str(msg["tool_call_id"])
    if msg.get("name"):
        out["name"] = str(msg["name"])
    return out


def same_message(a: dict, b: dict) -> bool:
    """差分判定用。id は（クライアントが付け直すことがあるので）比べない。"""
    if a.get("role") != b.get("role") or a.get("text", "") != b.get("text", ""):
        return False
    ca = [(c["name"], c["arguments"]) for c in a.get("tool_calls", [])]
    cb = [(c["name"], c["arguments"]) for c in b.get("tool_calls", [])]
    return ca == cb


# ---------------------------------------------------------------------------
# Copilot へ送る文章の生成
# ---------------------------------------------------------------------------

def _schema_line(name: str, schema: dict, required: set) -> str:
    kind = schema.get("type", "any")
    if isinstance(kind, list):
        kind = "/".join(str(k) for k in kind)
    if kind == "array" and isinstance(schema.get("items"), dict):
        kind = f"array<{schema['items'].get('type', 'any')}>"
    desc = str(schema.get("description") or "").strip().replace("\n", " ")
    if len(desc) > 160:
        desc = desc[:157] + "..."
    enum = schema.get("enum")
    extra = f" 選択肢: {', '.join(map(str, enum))}" if enum else ""
    req = "必須" if name in required else "任意"
    return f"    - {name} ({kind}, {req}){': ' + desc if desc else ''}{extra}"


def render_tools(tools: list | None) -> str:
    if not tools:
        return NO_TOOLS
    lines = []
    for t in tools:
        fn = t.get("function", t) if isinstance(t, dict) else {}
        name = fn.get("name") or "?"
        desc = str(fn.get("description") or "").strip().replace("\n", " ")
        if len(desc) > 400:
            desc = desc[:397] + "..."
        lines.append(f"- {name}: {desc}" if desc else f"- {name}")
        params = fn.get("parameters") or {}
        props = params.get("properties") or {}
        required = set(params.get("required") or [])
        if props:
            lines.append("  引数:")
            for pname, pschema in props.items():
                lines.append(_schema_line(pname, pschema if isinstance(pschema, dict) else {}, required))
        else:
            lines.append("  引数: なし")
    return "\n".join(lines)


# 続きの会話で、指示だけが新しくなったときの前置きと締め
UPDATED = "【指示の更新】ここから下が現在の指示です（これまでの指示と置き換えます）。これまでの会話はそのまま続いています。"
UPDATED_END = "【指示の更新 ここまで】"
UPDATED_EN = "[Updated instructions] The text below replaces the earlier instructions. The conversation so far continues."
UPDATED_END_EN = "[End of updated instructions]"
OMITTED = "…（これより前の古いやり取り {n} 件は、長さの都合で省略しました。必要なら、操作で確かめ直してください）…"
OMITTED_EN = "... ({n} older turns before this point were left out for length. Check again with an operation if you need them.) ..."


# 1 回の投稿に収まらない長い送信を、切り詰めずに何通かに分けて送るときの前置き
SPLIT_PART = "【分割送信 {i}/{n}】長い内容を {n} 通に分けて送っています。これはその {i} 通目です。まだ作業も回答もせず、「了解」とだけ返してください。"
SPLIT_LAST = "【分割送信 {n}/{n}・最後】ここまでの {n} 通をつなげたものが、1 つの送信です。全体を踏まえて答えてください。"
SPLIT_PART_EN = "[Part {i} of {n}] A long message is being sent in {n} parts; this is part {i}. Do not work or answer yet: reply only \"OK\"."
SPLIT_LAST_EN = "[Part {n} of {n}, the last] The {n} parts together are one message. Answer with all of it in view."


def split_post(text: str, limit: int, lang: str = "ja") -> list[str]:
    """1 回の投稿の上限（limit 文字）を超える送信文を、何通かに分ける。超えなければそのまま 1 通。

    実機での様子: 長い送信は真ん中を省いて 1 通に収めていたため、大事な指示や文脈が抜け落ちて、その後の作業が
    おかしくなった。省く代わりに分けて送る。切れ目は段落（なければ行）の境目にし、最後の 1 通以外は「了解」と
    だけ答えてもらう（その返事は読み捨てる）。
    """
    if limit <= 0 or len(text) <= limit:
        return [text]
    room, chunks, rest = max(1000, limit - 300), [], text
    while len(rest) > room:
        cut = rest.rfind("\n\n", room // 2, room)
        if cut < 0:
            cut = rest.rfind("\n", room // 2, room)
        if cut < 0:
            chunks.append(rest[:room])
            rest = rest[room:]
            continue
        chunks.append(rest[:cut])
        rest = rest[cut:].lstrip("\n")
    if rest:
        chunks.append(rest)
    n = len(chunks)
    part, last = (SPLIT_PART_EN, SPLIT_LAST_EN) if lang == "en" else (SPLIT_PART, SPLIT_LAST)
    return [(last if index == n else part).replace("{i}", str(index)).replace("{n}", str(n)) + "\n\n" + chunk
            for index, chunk in enumerate(chunks, 1)]


def _is_result(msg: dict) -> bool:
    """操作の結果（ツール結果）か。呼び出し元が自分の記録の形（user の中の JSON）で送るものも含む。"""
    text = msg.get("text", "")
    return msg["role"] == "tool" or (msg["role"] == "user" and text.startswith('{"awb_history"')
                                     and '"role":"tool"' in text[:120])


def fit_turns(messages: list[dict], limit: int, *, max_tool_result_chars: int = 0, lang: str = "ja") -> str:
    """会話を limit 文字に収めて文章にする。収まらないときは、最初の依頼と、新しいほうから入るだけを残す。

    実機での様子: 文章の途中で真ん中を切り落としていたため、操作の依頼とその結果が泣き別れになり、直前に何を
    したかが残らないことがあった。切るのは発言の境目で、古いほうから落とす（最初の依頼は残す）。
    """
    turns = [(m, render_turn(m, max_tool_result_chars=max_tool_result_chars)) for m in messages]
    turns = [(m, text) for m, text in turns if text]
    whole = "\n\n".join(text for _, text in turns)
    if limit <= 0 or len(whole) <= limit or not turns:
        return whole
    first = next((i for i, (m, _) in enumerate(turns) if m["role"] == "user"), 0)
    head = _clip_middle("\n\n".join(text for _, text in turns[:first + 1]), max(400, limit // 3))
    marker = OMITTED_EN if lang == "en" else OMITTED
    budget = limit - len(head) - len(marker) - 8
    rest, tail = turns[first + 1:], []
    for m, text in reversed(rest):
        if len(text) + 2 > budget:
            break
        tail.insert(0, (m, text))
        budget -= len(text) + 2
    # 依頼が落ちて結果だけが先頭に残らないようにする
    while len(tail) > 1 and _is_result(tail[0][0]):
        tail.pop(0)
    if not tail and rest:
        tail = [(rest[-1][0], _clip_middle(rest[-1][1], max(400, budget)))]   # いちばん新しい発言は、長くても残す
    omitted = len(rest) - len(tail)
    parts = [head] + ([marker.replace("{n}", str(omitted))] if omitted > 0 else []) + [text for _, text in tail]
    return "\n\n".join(parts)


def _clip_middle(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    head = limit * 2 // 3
    tail = limit - head
    omitted = len(text) - head - tail
    return f"{text[:head]}\n…（中略 {omitted} 文字）…\n{text[-tail:]}"


def render_turn(msg: dict, *, max_tool_result_chars: int = 0) -> str:
    """正規化済み message 1 件を文章にする。"""
    role = msg["role"]
    text = msg.get("text", "")
    if role == "tool":
        name = msg.get("name") or ""
        body = _clip_middle(text, max_tool_result_chars)
        attrs = f' name="{name}"' if name else ""
        return f"<tool_result{attrs}>\n{body}\n</tool_result>"
    if role == "assistant":
        parts = [text] if text else []
        for c in msg.get("tool_calls", []):
            parts.append("<tool_call>\n" + json.dumps(
                {"name": c["name"], "arguments": _args_obj(c["arguments"])}, ensure_ascii=False)
                + "\n</tool_call>")
        return "<assistant>\n" + "\n".join(parts) + "\n</assistant>"
    # user（system は render_opening で扱う）
    return text


def _args_obj(args: str):
    try:
        return json.loads(args) if args else {}
    except json.JSONDecodeError:
        return args


def render_opening(messages: list[dict], tools: list | None, *,
                   max_tool_result_chars: int = 0, max_chars: int = 0, lang: str = "ja",
                   own_format: bool = False, min_history_chars: int = 0,
                   no_copilot_files: bool = False) -> str:
    """新しい Copilot 会話の最初の送信文（規則＋操作一覧＋元の指示＋これまでの会話全部）。

    own_format: 呼び出し元が自分の書式を指示（system）に書いている。この中継の規則・書式・念押しは付けず、
    呼び出し元の指示と会話だけを送る（2 つの書式が 1 通に並ぶと、どちらも守られない）。
    """
    head, body = _opening_parts(messages, tools, max_tool_result_chars=max_tool_result_chars,
                                max_chars=max_chars, lang=lang, own_format=own_format,
                                min_history_chars=min_history_chars, no_copilot_files=no_copilot_files)
    return head + body


def render_warmup(messages: list[dict], tools: list | None, *,
                  max_tool_result_chars: int = 0, max_chars: int = 0, lang: str = "ja",
                  own_format: bool = False, min_history_chars: int = 0,
                  no_copilot_files: bool = False) -> tuple[str, str]:
    """新しい Copilot 会話を 2 回に分けて始めるときの送信文（決まりだけ, 会話）。

    実機での様子: 決まりと最初の指示を 1 通にまとめて送ると、その返事では操作の書式が出ず、
    決まりの後に 1 往復はさんでから指示を送ると出る。1 通目は決まり（規則＋操作一覧＋元の指示）だけで、
    「了解」とだけ答えてもらう。2 通目が会話。2 通を続けて読むと render_opening の 1 通と同じ内容になる。
    """
    # 2 通に分けて送るので、会話は決まりの長さにかかわらず上限いっぱいまで使える
    head, body = _opening_parts(messages, tools, max_tool_result_chars=max_tool_result_chars,
                                max_chars=max_chars, lang=lang, own_format=own_format,
                                min_history_chars=max(min_history_chars, max_chars),
                                no_copilot_files=no_copilot_files)
    return head.rstrip("\n") + "\n\n" + (WARMUP_HINT_EN if lang == "en" else WARMUP_HINT), body.lstrip("\n")


def has_rules_to_explain(messages: list[dict], tools: list | None) -> bool:
    """先に伝えておく決まり（操作一覧か、呼び出し元の指示）があるか。無ければ暖機は要らない。"""
    return bool(tools) or has_instructions(messages)


def has_instructions(messages: list[dict]) -> bool:
    """呼び出し元の指示（system / developer）があるか。"""
    return any(m["role"] in ("system", "developer") and m.get("text") for m in messages)


def _opening_parts(messages: list[dict], tools: list | None, *,
                   max_tool_result_chars: int = 0, max_chars: int = 0, lang: str = "ja",
                   own_format: bool = False, min_history_chars: int = 0,
                   no_copilot_files: bool = False) -> tuple[str, str]:
    """(決まりの部分, 会話の部分)。つなげると最初の送信文になる。

    実機での様子: 上限（max_chars）から決まりの長さを引いた残りだけを会話に使っていた。呼び出し元の指示が長いと
    （agent-workbench は操作一覧を指示の中に書くので数万字）、会話に千字しか残らず、作り直した会話は
    それまでに何をしたかをほとんど知らなかった。会話には、決まりの長さにかかわらず min_history_chars を確保する。
    """
    system_parts = [m["text"] for m in messages if m["role"] in ("system", "developer") and m.get("text")]
    rest = [m for m in messages if m["role"] not in ("system", "developer")]

    def room(head: str) -> int:
        return max(max_chars - len(head), min_history_chars, 1000) if max_chars else 0

    note = (no_copilot_files_text(lang) + "\n\n") if no_copilot_files else ""
    if own_format:
        # 呼び出し元の指示だけが決まり。この中継の規則・書式の例・念押しは付けない
        # （実行環境の注意だけは、書式に触れない文として先頭に置く）
        head = note + "\n\n".join(system_parts) if system_parts else ""
        body = fit_turns(rest, room(head), max_tool_result_chars=max_tool_result_chars, lang=lang)
        return (head + "\n\n" if head else ""), body
    rules = RULES_EN if lang == "en" else RULES
    no_tools = "(no actions; just answer normally)" if lang == "en" else NO_TOOLS
    no_system = "(none)" if lang == "en" else NO_SYSTEM
    head = note + (rules.replace("{tools}", render_tools(tools) if tools else no_tools)
                   .replace("{example}", render_example(tools, lang))
                   .replace("{system}", "\n\n".join(system_parts) or no_system))
    body = fit_turns(rest, room(head), max_tool_result_chars=max_tool_result_chars, lang=lang)
    if any(m["role"] == "tool" for m in rest):
        body += "\n\n" + (CONTINUE_HINT_EN if lang == "en" else CONTINUE_HINT)
    closing = ("\n\n" + (CLOSING_HINT_EN if lang == "en" else CLOSING_HINT)) if tools else ""
    return head, ("\n[Conversation]\n" if lang == "en" else "\n【会話】\n") + body + closing


def render_delta(messages: list[dict], *, max_tool_result_chars: int = 0, first: bool = False,
                 lang: str = "ja", hints: bool = True) -> str:
    """続きの送信文（前回以降に増えた message だけ）。hints=False なら、この中継の書式の念押しを付けない。"""
    parts = []
    for m in messages:
        if m["role"] in ("system", "developer"):
            # 続きの途中で届いた指示: 呼び出し元の指示が新しくなった（同じ会話のまま、今の指示を伝える）
            if m.get("partial"):
                # 変わった部分だけを伝える文（bridge/instdiff.py が、前置きと締めを付けて作ったもの）
                parts.append(m["text"])
            elif m.get("text"):
                parts.append((UPDATED_EN if lang == "en" else UPDATED) + "\n" + m["text"] + "\n"
                             + (UPDATED_END_EN if lang == "en" else UPDATED_END))
            continue
        parts.append(render_turn(m, max_tool_result_chars=max_tool_result_chars))
    text = "\n\n".join(p for p in parts if p)
    has_tool = any(m["role"] == "tool" for m in messages)
    if hints and (has_tool or not first):
        text += "\n\n" + (CONTINUE_HINT_EN if lang == "en" else CONTINUE_HINT)
    return text


def nudge_text(lang: str = "ja") -> str:
    return NUDGE_EN if lang == "en" else NUDGE


# ---------------------------------------------------------------------------
# 回答の読み取り
# ---------------------------------------------------------------------------

def _parse_json_loose(raw: str):
    raw = raw.strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass
    # 先頭の { から対応する } までを取り出して再試行
    start = raw.find("{")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)) if start >= 0 else []:
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(raw[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


def parse_reply(text: str, *, id_prefix: str = "call") -> tuple[str, list[dict]]:
    """回答文 → (ツール呼び出しを除いた本文, OpenAI 形式の tool_calls)。

    読めないブロックは本文に残す（エージェント側が気付けるように）。
    """
    text = text or ""
    calls: list[dict] = []
    kept: list[str] = []
    pos = 0
    matches = list(TOOL_CALL_RE.finditer(text))
    tail_match = None
    if not matches or matches[-1].end() < len(text):
        rest = text[matches[-1].end():] if matches else text
        m = TOOL_CALL_OPEN_RE.search(rest)
        if m and "</tool_call>" not in rest:
            tail_match = (len(text) - len(rest) + m.start(), m.group(1))
    for m in matches:
        kept.append(text[pos:m.start()])
        obj = _parse_json_loose(m.group(1))
        if isinstance(obj, dict) and obj.get("name"):
            calls.append(_to_call(obj, f"{id_prefix}_{len(calls) + 1}"))
        else:
            kept.append(m.group(0))
        pos = m.end()
    if tail_match:
        start, raw = tail_match
        kept.append(text[pos:start])
        obj = _parse_json_loose(raw)
        if isinstance(obj, dict) and obj.get("name"):
            calls.append(_to_call(obj, f"{id_prefix}_{len(calls) + 1}"))
        else:
            kept.append(text[start:])
    else:
        kept.append(text[pos:])
    content = "".join(kept).strip()
    if not calls:
        # タグを付けずにコードブロックで {"name":..,"arguments":..} を書いた場合も操作として読む
        content, calls = _parse_fenced_calls(content, id_prefix)
    if not calls:
        # 画面から読むと <tool_call> タグが Markdown 描画で消えることがある。裸の JSON も操作として読む
        content, calls = _parse_bare_calls(content, id_prefix)
    return strip_final_mark(content), calls


BARE_START_RE = re.compile(r'\{\s*"name"\s*:')


def _parse_bare_calls(text: str, id_prefix: str) -> tuple[str, list[dict]]:
    calls: list[dict] = []
    kept: list[str] = []
    pos = 0
    for m in BARE_START_RE.finditer(text):
        if m.start() < pos:
            continue
        obj = _parse_json_loose(text[m.start():])
        if not (isinstance(obj, dict) and obj.get("name") and (
                "arguments" in obj or "parameters" in obj or "input" in obj)):
            continue
        # 対応する閉じ括弧の位置を求める（_parse_json_loose と同じ走査）
        end = _balanced_end(text, m.start())
        if end < 0:
            continue
        kept.append(text[pos:m.start()])
        calls.append(_to_call(obj, f"{id_prefix}_{len(calls) + 1}"))
        pos = end + 1
    if not calls:
        return text, []
    kept.append(text[pos:])
    return "".join(kept).strip(), calls


def _balanced_end(raw: str, start: int) -> int:
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(raw)):
        ch = raw[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


FENCED_RE = re.compile(r"```[a-zA-Z]*\s*(\{.*?\})\s*```", re.S)


def _parse_fenced_calls(text: str, id_prefix: str) -> tuple[str, list[dict]]:
    calls: list[dict] = []
    kept: list[str] = []
    pos = 0
    for m in FENCED_RE.finditer(text):
        obj = _parse_json_loose(m.group(1))
        if isinstance(obj, dict) and obj.get("name") and (
                "arguments" in obj or "parameters" in obj or "input" in obj):
            kept.append(text[pos:m.start()])
            calls.append(_to_call(obj, f"{id_prefix}_{len(calls) + 1}"))
            pos = m.end()
    if not calls:
        return text, []
    kept.append(text[pos:])
    return "".join(kept).strip(), calls


def _to_call(obj: dict, call_id: str) -> dict:
    args = obj.get("arguments", obj.get("parameters", obj.get("input", {})))
    if isinstance(args, str):
        parsed = _parse_json_loose(args)
        args_s = json.dumps(parsed, ensure_ascii=False) if isinstance(parsed, dict) else args
    else:
        args_s = json.dumps(args if args is not None else {}, ensure_ascii=False)
    return {"id": call_id, "type": "function",
            "function": {"name": str(obj["name"]), "arguments": args_s}}

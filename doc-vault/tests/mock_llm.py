"""テスト用のモック LLM サーバー（OpenAI 互換 /chat/completions・/embeddings、ストリーミング対応）。

プロンプト中の [TASK:...] タグを見て決定論的な応答を返す。実 LLM なしで
取り込み（グラフ抽出・要約）→ 相談（ルーター・根拠チェック・回答）を通しで検証できる。
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KNOWN_ENTITIES = [
    ("青嶺製作所", "組織"), ("SkyEdge S-2", "製品"), ("北浜電機", "組織"), ("柏木周平", "人物"),
    ("早瀬凛", "人物"), ("むつみ食品機械", "組織"), ("AirFeed", "技術"), ("仙台工場", "場所"),
    ("品質保証部", "組織"), ("ISO 9001", "規格・法令"), ("熱処理炉", "設備"),
    ("SX-77", "製品"),           # 社外秘の文書にしか出ない型番（検索語の見張りのテスト）
]
WEB_TITLES = ("概要", "品質")     # 計画で「社内＋Web」にする観点（Web 検索を入れたとき）
EMBED_DIM = 48
REQUESTS: list[dict] = []          # テストから送信内容を検査するための記録
FACT_NUMS = [True]                 # 調査の執筆で、文の終わりに事実の番号 {F3} を付けるか（False: 付けない LLM）
NEAR = [False]                     # 事実の抜き出しで、一字だけ言い換えた引用・数字を変えた引用を混ぜる（近い引用）
DELAY = [0.0]                      # 調査の呼び出しごとに待つ秒数（点検: 遅い LLM）
BROKEN_EVERY = [0]                 # 事実の抜き出しの N 回に 1 回、JSON の無い答えを返す（点検: 形の崩れ）
THINK_TOKENS = [0]                 # 推論モデル: 調査の JSON の前にこのトークン数（1 字 = 1 トークン）だけ考える。
                                   # 思考は reasoning_content で送り、max_tokens を超えたら finish_reason=length で切る
THINK_FROM = [0]                   # 考える仕事の何回目（0 から）から考えるか（最初の何回かは読める推論モデル）
_THOUGHT = [0]
THINK_TASKS = ["research_"]         # 考える仕事（[TASK:...] の頭。既定は調査のすべて。research_extract なら抜き出しだけ）
THINK_CHAT = [0]                   # 推論モデル: 相談の判定・根拠チェック（JSON 以外の短い呼び出し）の前に考えるトークン数
DOWN_TASKS = [""]                  # この仕事（[TASK:...] の頭）の呼び出しに HTTP 503 を返す（LLM が止まっている）
_EXTRACTS = [0]
TASK_DELAY: dict[str, float] = {}  # 仕事（[TASK:...] の頭）ごとに待つ秒数（v0.27.0: 見込み・時間の上限・同時に読むのテスト）
THINK_STOPPABLE = [True]           # 思考を止める指定（/no_think・think: false・enable_thinking: false・reasoning_effort）で
                                   # 考えるのをやめる（False: DeepSeek-R1 のように止められない）
REJECT_THINK = [""]                # この項目（think / reasoning_effort / chat_template_kwargs）を受け付けず HTTP 400 を返す
INFLIGHT = [0, 0]                  # [いま同時に処理している数, これまでの最大]
_INFLIGHT_LOCK = threading.Lock()


def think_stopped(body: dict, last_text: str) -> bool:
    """思考を止める指定が付いているか（LLM の種類ごとの止め方のどれか）。"""
    if not THINK_STOPPABLE[0]:
        return False
    ctk = body.get("chat_template_kwargs") or {}
    return ("/no_think" in last_text or body.get("think") is False or ctk.get("enable_thinking") is False
            or body.get("reasoning_effort") in ("low", "none", "minimal"))


def embed_vector(text: str) -> list[float]:
    vec = [0.0] * EMBED_DIM
    text = text.lower()
    for i in range(len(text) - 1):
        vec[sum(ord(c) for c in text[i:i + 2]) % EMBED_DIM] += 1.0
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


def respond(prompt: str) -> str:
    m = re.search(r"\[TASK:([a-z0-9_]+)\]", prompt)
    task = m.group(1) if m else ""
    if task.startswith("research_") and DELAY[0]:
        time.sleep(DELAY[0])
    for head, sec in TASK_DELAY.items():
        if task.startswith(head):
            time.sleep(sec)
            break
    if task.startswith("research_extract") and BROKEN_EVERY[0]:
        _EXTRACTS[0] += 1
        if _EXTRACTS[0] % BROKEN_EVERY[0] == 0:
            return "すみません、うまくまとめられませんでした。もう一度お願いします。"
    if task == "graph_extract":
        body = prompt.split("# テキスト", 1)[-1]
        found = [(n, t) for n, t in KNOWN_ENTITIES if n in body]
        ents = [{"name": n, "type": t, "description": f"{n}に関する記述。"} for n, t in found]
        rels = [{"source": found[i][0], "target": found[i + 1][0],
                 "description": f"{found[i][0]}は{found[i + 1][0]}と関係する", "strength": 7}
                for i in range(len(found) - 1)]
        return "```json\n" + json.dumps({"entities": ents, "relations": rels,
                                         "keywords": ["品質", "製造"]}, ensure_ascii=False) + "\n```"
    if task == "graph_extract_fast":               # 高速モード: 説明なし・配列の形
        body = prompt.split("# テキスト", 1)[-1]
        found = [(n, t) for n, t in KNOWN_ENTITIES if n in body]
        return json.dumps({"entities": [[n, t] for n, t in found],
                           "relations": [[found[i][0], found[i + 1][0]] for i in range(len(found) - 1)],
                           "keywords": ["品質"]}, ensure_ascii=False)
    if task == "community_summary":
        return json.dumps({"title": "製造と品質のまとまり", "summary": "製品・工場・品質保証の関係をまとめたテーマ。"},
                          ensure_ascii=False)
    if task == "doc_summary":
        title = re.search(r"文書「(.+?)」", prompt)
        body = prompt.split("# 本文", 1)[-1]
        ents = [n for n, _ in KNOWN_ENTITIES if n in body]
        return json.dumps({"summary": f"{title.group(1) if title else '文書'}の要約。"
                                      f"{'・'.join(ents)}について述べる。",
                           "keywords": ents[:6] or ["製品", "品質"]}, ensure_ascii=False)
    if task == "doc_part_summary":
        return "部分の要約です。"
    if task == "route":
        q = prompt.split("# 最新の質問", 1)[-1].strip()
        if re.match(r"^(こんにちは|ありがとう)", q):
            return json.dumps({"retrieval": False, "type": "chat", "standalone": q,
                               "keywords": [], "entities": []}, ensure_ascii=False)
        typ = "summary" if "要約" in q or "全体" in q else "relation" if "関係" in q else "fact"
        ents = [n for n, _ in KNOWN_ENTITIES if n in q]
        return json.dumps({"retrieval": True, "type": typ, "standalone": q,
                           "keywords": ents or [q[:10]], "entities": ents}, ensure_ascii=False)
    if task == "decide":
        return decide(prompt)
    if task == "decide_choice":
        return decide_choice(prompt)
    if task == "lazy_relevance":
        return lazy_relevance(prompt)
    if task == "zlearn_grade":
        return zlearn_grade(prompt)
    if task == "zlearn_question":
        return zlearn_question(prompt)
    if task == "research_plan":
        return research_plan(prompt)
    if task == "research_extract":
        return research_extract(prompt)
    if task == "research_plan_compare":
        return research_plan_compare(prompt)
    if task == "research_plan_timeline":
        return research_plan_timeline(prompt)
    if task == "research_extract_compare":
        return research_extract_compare(prompt)
    if task == "research_extract_timeline":
        return research_extract_timeline(prompt)
    if task in ("research_section", "research_target"):
        return research_section(prompt)
    if task == "research_period":
        return research_period(prompt)
    if task in ("research_summary", "research_compare_summary", "research_timeline_summary"):
        return research_summary(prompt)
    if task == "research_rewrite":
        return research_rewrite(prompt)
    if task == "grade":
        return json.dumps({"sufficient": True, "missing": "", "query": ""})
    if task == "rerank":
        return json.dumps({"ranking": [2, 1, 3]})
    if "# 参考資料" in prompt:
        return "<think>資料を確認中</think>資料によると、SkyEdge S-2 は青嶺製作所の主力製品です [S1]。"
    return "接続OK"


def _grams(text: str) -> set[str]:
    text = text.lower()
    out = set(re.findall(r"[a-z0-9][a-z0-9\-]+", text))
    for run in re.findall(r"[぀-ヿ㐀-鿿]+", text):
        out.update(run[i:i + 2] for i in range(len(run) - 1))
    return out


LAZY_CALLS: list[int] = []         # LazyGraphRAG の関連の確認 1 回ごとの段落数（テストで上限を確かめる）


def lazy_relevance(prompt: str) -> str:
    """LazyGraphRAG の関連の確認: 質問と段落の文字バイグラムの重なりで 0〜3 点。役立つ文は重なりの多い文。

    段落の本文に「無関係」を含むと 0 点（資料から外れることを確かめる）。"""
    q = prompt.split("# 質問", 1)[-1].split("# 段落", 1)[0]
    qg = _grams(q)
    body = prompt.split("# 段落", 1)[-1].split("# 出力", 1)[0]
    parts = re.findall(r"^\[(\d+)\] （文書「[^」]*」[^）]*）(.*?)(?=^\[\d+\] （文書「|\Z)", body, re.S | re.M)
    LAZY_CALLS.append(len(parts))
    out = []
    for num, text in parts:
        hit = len(qg & _grams(text)) / max(1, len(qg))
        score = 0 if "無関係" in text else 3 if hit >= 0.5 else 2 if hit >= 0.3 else 1 if hit >= 0.15 else 0
        sents = [x for x in re.split(r"(?<=[。！？])", text.strip()) if x.strip()]
        best = max(sents, key=lambda x: len(qg & _grams(x)), default="")
        out.append({"i": int(num), "score": score, "sentences": [best.strip()] if score else []})
    return json.dumps({"results": out}, ensure_ascii=False)


ZLEARN_CALLS: list[str] = []       # GraphRAG Zero の効き目の評価の呼び出し（grade / question）


def zlearn_grade(prompt: str) -> str:
    """教師の採点（RAG Orchestrator の学習と同じ指示文）: 質問と段落の文字バイグラムの重なりで 0〜3 点。

    段落の本文に「無関係」を含むと 0 点。"""
    ZLEARN_CALLS.append("grade")
    q = prompt.split("# 質問", 1)[-1].split("# 段落", 1)[0]
    qg = _grams(q)
    body = prompt.split("# 段落", 1)[-1].split("# 出力", 1)[0]
    parts = re.split(r"^\[(\d+)\] ", body, flags=re.M)
    out = []
    for k in range(1, len(parts) - 1, 2):
        text = parts[k + 1]
        hit = len(qg & _grams(text)) / max(1, len(qg))
        score = 0 if "無関係" in text else 3 if hit >= 0.5 else 2 if hit >= 0.3 else 1 if hit >= 0.15 else 0
        out.append({"i": int(parts[k]), "score": score})
    return json.dumps({"results": out}, ensure_ascii=False)


def zlearn_question(prompt: str) -> str:
    """段落から質問を作る: 段落に出てくる既知の語について尋ねる（無ければ段落の先頭の語）。"""
    ZLEARN_CALLS.append("question")
    body = prompt.split("# 段落", 1)[-1].split("# 出力", 1)[0].strip()
    names = [n for n, _ in KNOWN_ENTITIES if n in body]
    head = re.sub(r"\s+", "", body)[:12]
    q = f"{names[0]}の{head}について教えてください" if names else f"{head}について教えてください"
    return json.dumps({"question": q}, ensure_ascii=False)


RESEARCH_CALLS: list[str] = []     # 調査の呼び出し（タスク名）の記録（テストで上限を確かめる）
FAKE_QUOTE = "この文は段落にありません（作り話の引用）。"
PLAN_TITLES = ["概要", "経緯", "関係者", "品質", "決定事項", "課題", "数値", "今後"]


def research_plan(prompt: str) -> str:
    """調査の計画: 依頼の観点の数だけ、テーマの対象（既知のエンティティ）と節の見出しから観点を作る。"""
    RESEARCH_CALLS.append("plan")
    theme = re.search(r"テーマ: (.*)", prompt).group(1).strip()
    n = int(re.search(r"観点は (\d+) 個", prompt).group(1))
    ents = [e for e, _ in KNOWN_ENTITIES if e in theme] or [theme[:10]]
    aspects = [{"title": t, "question": f"{ents[0]}の{t}は？", "keywords": ents[:2] + [t]} for t in PLAN_TITLES[:n]]
    if '"web_queries"' in prompt:                   # Web 検索を入れたとき: 一部の観点を「社内＋Web」に
        for a in aspects:
            a["web"] = a["title"] in WEB_TITLES
            a["web_queries"] = [f"{ents[0]} {a['title']}"] if a["web"] else []
    return json.dumps({"title": f"{ents[0]}の調査", "aspects": aspects}, ensure_ascii=False)


def research_extract(prompt: str) -> str:
    """事実の抜き出し: 段落ごとに観点と重なりの最も大きい文を事実・引用にする。毎回 1 件、段落に無い引用を混ぜる
    （引用の確認で捨てられることを確かめる）。追加の検索の結果でなければ、次の検索文を返す。"""
    RESEARCH_CALLS.append("extract")
    q = prompt.split("# 観点（質問）", 1)[-1].split("# 段落", 1)[0].split("# これまでに", 1)[0]
    qg = _grams(q)
    body = prompt.split("# 段落", 1)[-1].split("# 出力", 1)[0]
    parts = re.findall(r"^\[(\d+)\] （文書「[^」]*」[^）]*）(.*?)(?=^\[\d+\] （文書「|\Z)", body, re.S | re.M)
    facts = []
    for num, text in parts:
        if "無関係" in text:
            continue
        sents = [x.strip() for x in re.split(r"(?<=[。！？])|\n", text)
                 if len(x.strip()) >= 8 and ("。" in x or ":" in x)]          # 見出しだけの行は事実にしない
        if not sents:
            continue
        best = max(sents, key=lambda x: len(qg & _grams(x)))
        if len(qg & _grams(best)) / max(1, len(qg)) >= 0.1:
            facts.append({"i": int(num), "claim": best, "quote": best})
    if parts:
        facts.append({"i": 1, "claim": "作り話の事実", "quote": FAKE_QUOTE})
    if NEAR[0]:
        facts += near_facts(parts)
    follow = "（追加の検索の結果です）" in prompt
    return json.dumps({"facts": facts, "missing": "" if follow else "詳しい経緯",
                       "query": "" if follow else q.strip().splitlines()[0][:30] + " 経緯"}, ensure_ascii=False)


def near_facts(parts) -> list[dict]:
    """近い引用: 段落の長い文の語尾を言い換えた引用（「た。」→「ました。」。使う）と、文の数字を 1 つ変えた引用（落とす）。"""
    out = []
    for num, text in parts:
        sents = [x.strip() for x in re.split(r"(?<=[。！？])|\n", text)
                 if len(x.strip()) >= 24 and x.strip().endswith("。") and not re.match(r"[）)(（#\-・|]", x.strip())]
        plain = [x for x in sents if not re.search(r"\d|な[いくかし]|ませ|ず|未|不|無|非", x)]
        plain.sort(key=lambda x: not x.endswith("た。"))
        if plain and not any(f["claim"].startswith("近い:") for f in out):
            x = plain[0]
            q = x[:-2] + "ました。" if x.endswith("た。") else x[:-1] + "とのこと。"     # 語尾だけの言い換え
            out.append({"i": int(num), "claim": "近い:" + x[:20], "quote": q})
        nums = [x for x in sents if re.search(r"\d", x)]
        if nums and not any(f["claim"].startswith("数字:") for f in out):
            x = nums[0]
            d = re.search(r"\d", x)
            out.append({"i": int(num), "claim": "数字:" + x[:20],
                        "quote": x[:d.start()] + str((int(d.group()) + 1) % 10) + x[d.end():]})
    return out


COMPARE_ITEMS = ["給電方式", "通信距離", "保証期間", "不具合"]
FAKE_VALUE = "999 円"             # 引用に無い数値（値の確認で捨てられることを確かめる）


def _passages(prompt: str) -> list[tuple[str, str, str]]:
    body = prompt.split("# 段落", 1)[-1].split("# 出力", 1)[0]
    return re.findall(r"^\[(\d+)\] （文書「([^」]*)」[^）]*）(.*?)(?=^\[\d+\] （文書「|\Z)", body, re.S | re.M)


def _bullets(prompt: str, head: str) -> list[str]:
    block = prompt.split(head, 1)[-1].split("\n#", 1)[0]
    return [x[2:].strip() for x in block.splitlines() if x.startswith("- ")]


def research_plan_compare(prompt: str) -> str:
    """比較表の計画: テーマの「A と B の比較」から対象、項目は決まったもの。Web を入れたときは最初の対象を「社内＋Web」に。"""
    RESEARCH_CALLS.append("plan")
    theme = re.search(r"テーマ: (.*)", prompt).group(1).strip()
    head = re.sub(r"(の|を)?(比較|違い|比べ).*$", "", theme)
    names = [x.strip() for x in re.split(r"と|、|vs|VS", head) if x.strip()]
    targets = [{"name": n} for n in names[:5]]
    if '"web_queries"' in prompt and targets:
        targets[0].update(web=True, web_queries=[f"{targets[0]['name']} 仕様"])
    return json.dumps({"title": f"{'と'.join(names[:2])}の比較", "targets": targets, "items": COMPARE_ITEMS},
                      ensure_ascii=False)


def research_plan_timeline(prompt: str) -> str:
    """時系列の計画: 年表の対象はテーマの既知のエンティティ。出来事の種類は 不具合・対策・予定。"""
    RESEARCH_CALLS.append("plan")
    theme = re.search(r"テーマ: (.*)", prompt).group(1).strip()
    n = int(re.search(r"events は (\d+) 個まで", prompt).group(1))
    subject = next((e for e, _ in KNOWN_ENTITIES if e in theme), theme[:20])
    kinds = [("不具合", "の不具合はいつ起きたか？"), ("対策", "の対策はいつ行われたか？"), ("予定", "の今後の予定はいつか？")]
    events = [{"title": t, "question": subject + q, "keywords": [subject, t]} for t, q in kinds[:n]]
    return json.dumps({"title": f"{subject}の経緯", "subject": subject, "from": "", "to": "", "events": events},
                      ensure_ascii=False)


def research_extract_compare(prompt: str) -> str:
    """比較表の抜き出し: 行ごとに、対象（行・文書の題名・段落のどこかに出る名前）と項目の語を探し、項目の語の後の
    「は」「:」「|」に続く文字を値にする。毎回 1 件、引用に無い数値の値を混ぜる。"""
    RESEARCH_CALLS.append("extract")
    targets = _bullets(prompt, "# 比べる対象（表の列）")
    items = _bullets(prompt, "# 比べる項目（表の行）")
    facts = []
    for num, title, text in _passages(prompt):
        for line in [x.strip() for x in re.split(r"\n|(?<=。)", text) if x.strip()]:
            tgt = next((t for t in targets if t in line), None) or next((t for t in targets if t in title), None) \
                or next((t for t in targets if t in text), None)
            if not tgt:
                continue
            for it in items:
                m = re.search(re.escape(it) + r"\s*(?:は|:|：|\||｜)\s*(.+?)(?:。|$|\s\|\s|\s/\s)", line)
                if m and m.group(1).strip() and m.group(1).strip() not in ("件数", "値", "工場", "対応", "製品"):   # 表の見出し行
                    facts.append({"i": int(num), "target": tgt, "item": it, "value": m.group(1).strip()[:20],
                                  "quote": line})
    if facts:
        facts.append(dict(facts[0], value=FAKE_VALUE))
    return json.dumps({"facts": facts}, ensure_ascii=False)


_DATE = re.compile(r"\d{4}\s*年\s*\d{1,2}\s*月(?:\s*\d{1,2}\s*日)?|\d{4}-\d{2}(?:-\d{2})?|\d{1,2}\s*月(?:\s*\d{1,2}(?:〜\d{1,2})?\s*日|末)?|\d{4}\s*年")


def research_extract_timeline(prompt: str) -> str:
    """年表の抜き出し: 日付を含む文を、その日付・出来事・引用にする（1 段落 4 件まで）。"""
    RESEARCH_CALLS.append("extract")
    facts = []
    for num, title, text in _passages(prompt):
        n = 0
        for sent in [x.strip() for x in re.split(r"(?<=。)|\n", text) if len(x.strip()) >= 8]:
            m = _DATE.search(sent)
            if m and n < 4:
                facts.append({"i": int(num), "date": m.group(0), "event": sent.lstrip("-・ "), "quote": sent.lstrip("-・ ")})
                n += 1
    return json.dumps({"facts": facts, "missing": "", "query": ""}, ensure_ascii=False)


def _fnum(num: str) -> str:
    """文の終わりに付ける事実の番号（FACT_NUMS が偽なら付けない）。"""
    return f"{{F{num}}}" if num and FACT_NUMS[0] else ""


def research_period(prompt: str) -> str:
    """時期の流れ: 出来事の先頭 2 件を、出典番号（と出来事の番号）つきの文にする。"""
    RESEARCH_CALLS.append("section")
    events = prompt.split("# この時期の出来事", 1)[-1].split("# 書き方", 1)[0]
    rows = re.findall(r"^- (?:F(\d+) )?(.+?): (.*?)。((?:\[[SW]\d+\])+)", events, re.M)
    return "\n".join(f"{d}、{t}。{refs}{_fnum(n)}" for n, d, t, refs in rows[:2]) \
        or "この時期の出来事は資料からは分かりませんでした。"


def research_section(prompt: str) -> str:
    """節の執筆: 事実の先頭 3 件を、出典番号（と事実の番号）つきの文にする。"""
    RESEARCH_CALLS.append("section")
    rows = re.findall(r"^- (?:F(\d+) )?\[([SW]\d+)\] (.*?)（引用:", prompt, re.M)
    pick = [x for x in rows if x[1][0] == "S"][:2] + [x for x in rows if x[1][0] == "W"][:2]
    out = []
    conflict = "〔食い違い〕" in prompt and "節「品質」" in prompt      # 「品質」の節: 最初の外部の文に食い違いの印
    for num, ref, claim in (pick or rows)[:4]:
        mark = "〔食い違い〕" if conflict and ref[0] == "W" else ""
        conflict = conflict and not mark
        out.append(f"{mark}{claim.rstrip('。')}。[{ref}]{_fnum(num)}")
    return "\n".join(out) or "資料からは分かりませんでした。"


def research_summary(prompt: str) -> str:
    """要旨: 各節の最初の文（出典つき。事実の番号もそのまま）を並べる。"""
    RESEARCH_CALLS.append("summary")
    firsts = re.findall(r"^## .*\n(.*?(?:\[[SW]\d+\])+(?:\{F\d+\})*)", prompt, re.M)
    if not FACT_NUMS[0]:
        firsts = [re.sub(r"\{F\d+\}", "", x) for x in firsts]
    return "\n".join(firsts[:3]) or "要旨です。"


def research_rewrite(prompt: str) -> str:
    """節の書き直し: 材料の出典つきの行から 2 文（指示に「短く」があれば 1 文）。「書き直し:」で始める。"""
    RESEARCH_CALLS.append("rewrite")
    instruction = prompt.split("# 指示", 1)[-1].split("# いまの本文", 1)[0]
    material = prompt.split("# 使える材料", 1)[-1].split("# 書き方", 1)[0]
    rows = [(f"{{F{n}}}" if n else "", ref, claim)
            for n, ref, claim in re.findall(r"^- (?:F(\d+) )?\[([SW]\d+)\] (.*?)（引用:", material, re.M)] \
        or [(f"{{F{m.group(1)}}}" if m.group(1) else m.group(4), m.group(3), m.group(2))
            for m in re.finditer(r"^(?:- )?(?:F(\d+) )?(.*?)\[([SW]\d+)\](?:\[[SW]\d+\])*((?:\{F\d+\})*)",
                                 material, re.M)]
    n = 1 if "短く" in instruction else 2
    return "\n".join(f"書き直し: {claim.strip().rstrip('。')}。[{ref}]{f if FACT_NUMS[0] else ''}"
                     for f, ref, claim in rows[:n]) or "書き直せません。"


def decide(prompt: str) -> str:
    """DecisionRAG の採点: 質問と候補の文字バイグラムの重なりで 0〜9。"""
    q = prompt.split("# 質問", 1)[-1].split("# 候補", 1)[0]
    qg = _grams(q)
    lines = re.findall(r"^\[(\d+)\] (.*)$", prompt.split("# 候補", 1)[-1], re.MULTILINE)
    out = []
    for num, desc in lines:
        hit = len(qg & _grams(desc)) / max(1, len(qg))
        out.append(f"{num}={min(9, round(hit * 14))}")
    return "\n".join(out)


def decide_choice(prompt: str) -> str:
    """選択式: 質問との重なりが最も大きい候補の記号を1文字。"""
    q = prompt.split("# 質問", 1)[-1].split("# 候補", 1)[0]
    qg = _grams(q)
    lines = re.findall(r"^([A-T])\. (.*)$", prompt.split("# 候補", 1)[-1], re.MULTILINE)
    best = max(lines, key=lambda t: len(qg & _grams(t[1])))[0] if lines else "A"
    return best


def choice_logprobs(letter: str) -> list[dict]:
    import math
    other = "B" if letter == "A" else "A"
    return [{"token": letter, "logprob": math.log(0.8),
             "top_logprobs": [{"token": letter, "logprob": math.log(0.8)},
                              {"token": other, "logprob": math.log(0.2)}]}]


def decide_logprobs(text: str) -> list[dict]:
    """採点の出力をトークン列にし、数字のトークンに上位候補の確率を付ける。"""
    import math
    toks = []
    for line in text.splitlines():
        num, digit = line.split("=")
        d = int(digit)
        alt = d - 1 if d > 0 else 1
        toks.append({"token": num, "logprob": -0.01, "top_logprobs": []})
        toks.append({"token": "=", "logprob": -0.01, "top_logprobs": []})
        toks.append({"token": digit, "logprob": math.log(0.7),
                     "top_logprobs": [{"token": digit, "logprob": math.log(0.7)},
                                      {"token": str(alt), "logprob": math.log(0.3)}]})
        toks.append({"token": "\n", "logprob": -0.01, "top_logprobs": []})
    return toks


def jev_answer(body: dict) -> dict:
    """OpenRouter Decisions API（Jev）のモック: noul は重なりの割合、choice はその正規化。"""
    state = body.get("state") or {}
    qg = _grams(str(state.get("query", "")))
    cands = dict(re.findall(r"^(\d+)\. (.*)$", str(state.get("candidates", "")), re.MULTILINE))

    def rel(text):
        return min(1.0, len(qg & _grams(text)) / max(1, len(qg)) * 1.6)
    answers = {}
    for name, q in (body.get("questions") or {}).items():
        if q.get("type") == "noul":
            answers[name] = {"type": "noul", "noul": round(rel(cands.get(name.lstrip("c"), "")), 3)}
        elif q.get("type") == "choice":
            raw = {k: rel(v) + 0.01 for k, v in (q.get("criteria") or {}).items()}
            total = sum(raw.values()) or 1.0
            probs = {k: v / total for k, v in raw.items()}
            best = max(probs, key=probs.get)
            answers[name] = {"type": "choice", "choice": best, "confidence": probs[best],
                             "probabilities": probs}
    return {"answers": answers, "usage": {"cost": 0.0001}}


def openai_decision_answer(body: dict) -> dict:
    """OpenAI / Azure OpenAI の Decisions API のモック（応答の形は公式 SDK の Decision 型に合わせる）。

    predicate は質問と候補の文字の重なりの割合、choice はその正規化。候補の本文に REFUSE を含むと
    その候補の判定は refusal（回答拒否）になる。
    """
    text = str(body.get("input", ""))
    m = re.search(r"Query:\n(.*?)\n\nCandidates:\n(.*)$", text, re.S)
    qg = _grams(m.group(1) if m else "")
    cands = dict(re.findall(r"^(\d+)\. (.*)$", m.group(2) if m else "", re.MULTILINE))

    def rel(t):
        return min(1.0, len(qg & _grams(t)) / max(1, len(qg)) * 1.6)
    answers = []
    for q in body.get("questions") or []:
        name = q.get("name")
        if q.get("type") == "predicate":
            cand = cands.get(str(name or "").lstrip("c"), "")
            if "REFUSE" in cand:
                answers.append({"type": "refusal", "name": name})
            else:
                answers.append({"type": "predicate", "name": name, "probability": round(rel(cand), 3)})
        elif q.get("type") == "choice":
            raw = [(c["value"], rel(str(c.get("description", ""))) + 0.01) for c in q.get("choices") or []]
            total = sum(v for _, v in raw) or 1.0
            probs = [{"value": v, "probability": p / total} for v, p in raw]
            best = max(probs, key=lambda x: x["probability"])
            answers.append({"type": "choice", "name": name, "choice": best["value"],
                            "confidence": best["probability"], "probabilities": probs})
    n = len(text)
    return {"answers": answers, "model": body.get("model", ""),
            "usage": {"input_tokens": n, "input_tokens_details": {"cache_write_tokens": 0, "cached_tokens": 0},
                      "output_tokens": 0, "output_tokens_details": {"reasoning_tokens": 0},
                      "total_tokens": n}}


class MockLLMHandler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        REQUESTS.append({"path": self.path, "body": body,
                         "auth": self.headers.get("Authorization"), "api_key": self.headers.get("api-key")})
        if self.path.endswith("/chat/completions"):
            prompt = "\n".join(str(m.get("content", "")) for m in body.get("messages", [])
                               if m.get("role") == "user")
            last = [m for m in body.get("messages", []) if m.get("role") == "user"]
            if DOWN_TASKS[0] and f"[TASK:{DOWN_TASKS[0]}" in (str(last[-1].get("content", "")) if last else ""):
                self.send_error(503, "model is loading")
                return
            if REJECT_THINK[0] and REJECT_THINK[0] in body:
                self.send_error(400, f"Unrecognized request argument supplied: {REJECT_THINK[0]}")
                return
            with _INFLIGHT_LOCK:
                INFLIGHT[0] += 1
                INFLIGHT[1] = max(INFLIGHT[1], INFLIGHT[0])
            try:
                text = respond(str(last[-1].get("content", "")) if last else prompt)
            finally:
                with _INFLIGHT_LOCK:
                    INFLIGHT[0] -= 1
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                pieces = [("content", text[i:i + 7]) for i in range(0, len(text), 7)]
                last_text = str(last[-1].get("content", "")) if last else ""
                think = bool(THINK_TOKENS[0]) and f"[TASK:{THINK_TASKS[0]}" in last_text \
                    and not think_stopped(body, last_text)
                if think:
                    _THOUGHT[0] += 1
                    think = _THOUGHT[0] > THINK_FROM[0]
                if think:
                    thought = "".join(f"手順{i}: 段落{i * 7 % 101}の語と問い{i % 13}の関係を確かめる。\n"
                                      for i in range(THINK_TOKENS[0] // 20 + 1))[:THINK_TOKENS[0]]
                    pieces = [("reasoning_content", thought[i:i + 40]) for i in range(0, len(thought), 40)] + pieces
                limit, used, finish = int(body.get("max_tokens") or 4096), 0, "stop"
                try:
                    for key, piece in pieces:
                        if used + len(piece) > limit:
                            finish = "length"
                            break
                        used += len(piece)
                        chunk = {"choices": [{"delta": {key: piece}}]}
                        self.wfile.write(f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode())
                    end = {"choices": [{"delta": {}, "finish_reason": finish}]}
                    self.wfile.write(f"data: {json.dumps(end)}\n\n".encode() + b"data: [DONE]\n\n")
                except ConnectionError:            # JSON が閉じた所で受け手が切った
                    pass
                return
            choice = {"message": {"role": "assistant", "content": text}}
            last_text = last[-1].get("content", "") if last else ""
            if THINK_CHAT[0] and re.search(r"\[TASK:(route|grade)\]", str(last_text)):
                limit = int(body.get("max_tokens") or 4096)
                thought = "".join(f"手順{i}: 問いの語{i % 11}と履歴{i % 7}を見比べる。\n"
                                  for i in range(THINK_CHAT[0] // 15 + 1))[:THINK_CHAT[0]]
                if len(thought) >= limit:          # 思考だけで上限に達した: 答えは空
                    choice = {"message": {"role": "assistant", "content": "", "reasoning_content": thought[:limit]},
                              "finish_reason": "length"}
                else:
                    choice = {"message": {"role": "assistant", "content": text, "reasoning_content": thought},
                              "finish_reason": "stop"}
            if body.get("logprobs") and "[TASK:decide]" in last_text:
                choice["logprobs"] = {"content": decide_logprobs(text)}
            elif body.get("logprobs") and "[TASK:decide_choice]" in last_text:
                choice["logprobs"] = {"content": choice_logprobs(text)}
            out = {"choices": [choice]}
        elif self.path.split("?", 1)[0].endswith("/decisions"):
            out = openai_decision_answer(body) if "input" in body else jev_answer(body)
        elif self.path.endswith("/embeddings"):
            texts = body.get("input")
            texts = [texts] if isinstance(texts, str) else texts
            out = {"data": [{"index": i, "embedding": embed_vector(t)} for i, t in enumerate(texts)]}
        else:
            self.send_error(404)
            return
        data = json.dumps(out, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, fmt, *args):
        pass


def start_mock_llm() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockLLMHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}/v1"

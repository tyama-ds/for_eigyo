"""LazyGraphRAG（Microsoft Research, 2024）の質問時の検索。

本家 GraphRAG は取り込み時に LLM でエンティティ・関係を抽出し、コミュニティを要約しておくため、
取り込みの費用（LLM の呼び出し）が大きい。LazyGraphRAG は取り込み時には LLM を使わず、
質問が来てから、関係のありそうなところだけを LLM で確かめる。

取り込み（indexer）: 語の共起グラフ（terms.py。名詞句の共起グラフの軽量版）だけを作る。LLM 0 回

質問時（search）:
  1. クエリの拡張: 質問の語をグラフの語（概念）に当て、近い概念を検索語に足す（LLM なし）
  2. 段落の順位: 全文（BM25）・埋め込み・概念グラフの PageRank を RRF で 1 つの順位にする（rag 側）
  3. テーマの順位: コミュニティ（概念のまとまり）を、中の上位の段落の順位で並べる（best-first）
  4. 関連の確認: 上のテーマから順に、まだ確かめていない上位の段落を LLM に「質問に役立つか」を
     確かめさせ、役立つ文を抜き出させる（1 回の呼び出しで BATCH 段落ずつ。テーマを横に広く見る）
  5. 深く調べる: 役立つ段落の無いテーマが PATIENCE 個続いたら、役立つ段落があったテーマを
     小さなまとまり（下の階層）に分けて、その中の段落を調べる（iterative deepening）
  6. 確かめる段落の数が上限（relevance test budget）に達したら止める
  7. 役立つと判定した段落を、点数の順に回答の資料にする。役立たないと判定した段落は資料から外す

LLM の呼び出し回数は「上限 ÷ BATCH」回まで（既定 24 段落 → 4 回）。LLM が使えないときは、
確かめずにテーマの順に上位の段落を選ぶ（LLM 0 回）。
"""
from __future__ import annotations

import math
from collections import defaultdict

from . import graph
from .llm import LLMError

BATCH = 6            # 1 回の呼び出しで確かめる段落の数
PER_THEME = 3        # 1 つのテーマから 1 度に確かめる段落の数（テーマの中の上位から）
PATIENCE = 2         # 役立つ段落の無いテーマがこの数だけ続いたら、深く調べる
MAX_DEPTH = 3        # 深く調べる回数の上限
CANDIDATES = 150     # 順位を付ける段落の数
RELEVANT = 2         # この点数以上を「役立つ」とする（3=直接答えている・2=答えの一部）
DEFAULT_BUDGET = 24
OTHER_THEME = "（概念の無い段落）"

RELEVANCE_PROMPT = """[TASK:lazy_relevance]
次の質問に答えるのに、各段落が役立つかを判定してください。

# 質問
{question}

# 段落
{passages}

# 出力
次の JSON だけを出力してください。段落ごとに 1 件、番号の順に。
{{"results": [{{"i": 1, "score": 0, "sentences": ["質問に関係する文を段落からそのまま抜き出す（最大 2 つ。無ければ空）"]}}]}}
score: 3 = 質問に直接答えている / 2 = 答えの一部・強く関係する / 1 = 少し関係する / 0 = 関係しない"""

SYSTEM = "指示された JSON だけを出力してください。"


def calls_for(budget: int) -> int:
    """確かめる段落の上限から、LLM の呼び出し回数の上限。"""
    return max(1, math.ceil(max(1, int(budget)) / BATCH))


def expansion(g: graph.KnowledgeGraph, seeds: dict[str, float], rank: dict[str, float],
              *, n_seed: int = 4, n_near: int = 4) -> list[str]:
    """クエリの拡張に足す概念の名前（質問に当たった概念と、グラフで近い概念）。"""
    out = [g.entities[k]["name"] for k in list(seeds)[:n_seed] if k in g.entities]
    near = [k for k, _ in sorted(rank.items(), key=lambda t: (-t[1], t[0]))
            if k in g.entities and k not in seeds][:n_near]
    out += [g.entities[k]["name"] for k in near]
    return out


# ---------------------------------------------------------------- テーマ（コミュニティ）

def _split(g: graph.KnowledgeGraph, members: list[str], *, keep: int = 2) -> list[list[str]]:
    """テーマを小さなまとまりに分ける（各概念の強いつながり keep 本だけを残してラベル伝播）。分かれなければ []。"""
    mset = set(members)
    sub: dict[str, dict[str, float]] = {m: {} for m in members}
    for m in sorted(members):
        nbrs = sorted(((w, n) for n, w in g.adj.get(m, {}).items() if n in mset), key=lambda t: (-t[0], t[1]))
        for w, n in nbrs[:keep]:
            sub[m][n] = w
            sub[n][m] = w
    labels = graph.label_propagation(sorted(members), sub)
    groups: dict[int, list[str]] = defaultdict(list)
    for m in sorted(members):
        groups[labels[m]].append(m)
    out = sorted(groups.values(), key=lambda x: (-len(x), x[0]))
    return out if len(out) > 1 else []


class _Themes:
    """候補の段落を、概念のまとまり（テーマ）に振り分ける。"""

    def __init__(self, g: graph.KnowledgeGraph, chunks: list[dict]):
        self.g = g
        self.chunks = chunks
        self.pos = {c["id"]: i for i, c in enumerate(chunks)}
        self.has_graph = bool(g.entities)

    def _unit(self, uid: str, members: list[str] | None, cids: list[str], level: int, title: str) -> dict:
        cids = sorted(set(cids), key=lambda c: self.pos[c])
        score = sum(1.0 / (10 + self.pos[c]) for c in cids[:3])       # 中の上位 3 段落の順位で並べる
        return {"id": uid, "members": members, "chunks": cids, "level": level, "title": title, "score": score}

    def _title(self, members: list[str], cids: list[str]) -> str:
        count: dict[str, int] = defaultdict(int)
        mset = set(members)
        for c in cids:
            for k in self.g.chunk_entities.get(c, ()):
                if k in mset:
                    count[k] += 1
        top = sorted(members, key=lambda k: (-count.get(k, 0), -len(self.g.adj.get(k, {})), k))[:3]
        return "・".join(self.g.entities[k]["name"] for k in top)[:60]

    def top_level(self) -> list[dict]:
        units: list[dict] = []
        if self.has_graph:
            unit_of: dict[str, int] = {}
            coms = self.g.communities()
            for i, c in enumerate(coms):
                for m in c["members"]:
                    unit_of[m] = i
            cids_of: dict[int, list[str]] = defaultdict(list)
            loose = []
            for ch in self.chunks:
                hit = {unit_of[k] for k in self.g.chunk_entities.get(ch["id"], ()) if k in unit_of}
                for i in hit:
                    cids_of[i].append(ch["id"])
                if not hit:
                    loose.append(ch["id"])
            for i, cids in cids_of.items():
                members = coms[i]["members"]
                units.append(self._unit(coms[i]["id"], members, cids, 0, self._title(members, cids)))
            if loose:
                units.append(self._unit("other", None, loose, 0, OTHER_THEME))
        else:                                   # グラフが無い文書: 文書を 1 つのテーマとして扱う
            by_doc: dict[str, list[str]] = defaultdict(list)
            titles = {}
            for ch in self.chunks:
                by_doc[ch["doc_id"]].append(ch["id"])
                titles[ch["doc_id"]] = ch.get("doc_title") or ch["doc_id"]
            for d, cids in by_doc.items():
                units.append(self._unit(f"doc:{d}", None, cids, 0, f"文書「{titles[d][:40]}」"))
        return sorted(units, key=lambda u: (-u["score"], u["id"]))

    def deeper(self, unit: dict) -> list[dict]:
        """テーマを下の階層に分ける。分けられなければ、同じテーマの残りの段落を調べる。"""
        if unit["members"]:
            parts = _split(self.g, unit["members"])
            out = []
            for j, members in enumerate(parts, 1):
                mset = set(members)
                cids = [c for c in unit["chunks"] if self.g.chunk_entities.get(c, set()) & mset]
                if cids:
                    out.append(self._unit(f"{unit['id']}.{j}", members, cids, unit["level"] + 1,
                                          self._title(members, cids)))
            if out:
                return out
        return [dict(unit, level=unit["level"] + 1)]


# ---------------------------------------------------------------- 関連の確認

def _passages(chunks: list[dict], limit: int = 600) -> str:
    return "\n\n".join(f"[{i}] （文書「{c['doc_title']}」{c.get('locator') or ''}）{c['text'][:limit]}"
                       for i, c in enumerate(chunks, 1))


def _assess(ctx, question: str, chunks: list[dict]) -> dict[str, dict] | None:
    """LLM に段落ごとの点数と役立つ文を書かせる。{chunk_id: {score, sentences}}。使える LLM が無ければ None。"""
    sens = "internal" if ctx.touched or any(c["sensitivity"] != "public" for c in chunks) else "public"
    prof = ctx.profile("helper", sens)
    if not prof:
        return None
    data, info = ctx.llm.chat_json(prof, RELEVANCE_PROMPT.format(question=question, passages=_passages(chunks)),
                                   sensitivity=sens, system=SYSTEM, max_tokens=2048, purpose="grade")
    rows = data.get("results") if isinstance(data, dict) else data
    out: dict[str, dict] = {}
    if not isinstance(rows, list):
        reason = (info or {}).get("reason") if isinstance(info, dict) else ""
        raise ValueError(reason or "関連の確認の結果（JSON）を読み取れませんでした")
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("i", n)) - 1
            score = max(0, min(3, int(round(float(row.get("score", 0))))))
        except (TypeError, ValueError):
            continue
        if 0 <= i < len(chunks) and chunks[i]["id"] not in out:
            body = chunks[i]["text"]
            raw = row.get("sentences")
            raw = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
            sents = [str(s).strip().strip("「」\"'")[:200] for s in raw][:2]
            out[chunks[i]["id"]] = {"score": score, "sentences": [s for s in sents if s],
                                    "quoted": [s for s in sents if s and s[:40] in body]}
    return out


def search(ctx, question: str, chunks: list[dict], g: graph.KnowledgeGraph, *, budget: int, k: int) -> dict:
    """LazyGraphRAG の探索。chunks は候補の段落（順位の順）。

    返り値: ranked [(chunk_id, 点数)]・irrelevant（役立たないと判定した段落）・notes（段落ごとのテーマ・点数・文）・
    themes（調べたテーマ）・tested・relevant・calls・depth・llm（LLM で確かめたか）・error
    """
    budget = max(1, int(budget))
    themes = _Themes(g, chunks)
    by_id = {c["id"]: c for c in chunks}
    res = {"ranked": [], "irrelevant": set(), "notes": {}, "themes": [], "tested": 0, "relevant": 0,
           "calls": 0, "depth": 0, "llm": True, "error": None, "budget": budget,
           "theme_count": 0, "graph": themes.has_graph}
    queue = themes.top_level()
    res["theme_count"] = len(queue)
    if not queue:
        return res
    tested: dict[str, dict] = {}
    theme_of: dict[str, dict] = {}
    seen_theme: dict[str, dict] = {}
    found: list[dict] = []                 # この階層で役立つ段落があったテーマ（見つけた順）
    misses = 0
    left = budget

    def log_theme(u: dict, n_tested: int, n_rel: int) -> None:
        t = seen_theme.get(u["id"])
        if t is None:
            t = seen_theme[u["id"]] = {"title": u["title"], "level": u["level"], "tested": 0, "relevant": 0}
            res["themes"].append(t)
        t["tested"] += n_tested
        t["relevant"] += n_rel

    while left > 0:
        if not queue:
            if not found or res["depth"] >= MAX_DEPTH:
                break
            nxt = [s for u in found for s in themes.deeper(u)]
            nxt = [u for u in nxt if any(c not in tested for c in u["chunks"])]
            found = []
            if not nxt:
                break
            res["depth"] += 1
            queue = sorted(nxt, key=lambda u: (-u["score"], u["id"]))
            misses = 0
            continue
        group, picks = [], []
        while queue and len(picks) < min(BATCH, left):
            u = queue.pop(0)
            room = min(BATCH, left) - len(picks)
            cands = [c for c in u["chunks"] if c not in tested and c not in picks][:min(PER_THEME, room)]
            if cands:
                group.append((u, cands))
                picks.extend(cands)
        if not picks:
            continue
        left -= len(picks)
        try:
            got = _assess(ctx, question, [by_id[c] for c in picks])
        except LLMError as e:
            res["error"] = f"関連の確認に失敗（テーマの順で選びました）: {e}"
            got = None
            left = 0
        except ValueError as e:
            res["calls"] += 1
            res["error"] = f"関連の確認の結果を読めなかった呼び出しがありました: {e}"
            got = {}
        if got is None:
            res["llm"] = res["llm"] and res["calls"] > 0
            for u, cands in group:
                log_theme(u, 0, 0)
            # 残りは確かめずに、テーマの順に上位の段落を取る
            for u in [u for u, _ in group] + queue:
                for c in u["chunks"][:PER_THEME]:
                    if c not in tested:
                        tested[c] = {"score": None, "sentences": [], "quoted": []}
                        theme_of[c] = u
            queue = []
            break
        res["calls"] += 1
        for u, cands in group:
            n_rel = 0
            for c in cands:
                r = got.get(c)
                tested[c] = r or {"score": None, "sentences": [], "quoted": []}
                theme_of.setdefault(c, u)
                if r is not None:
                    res["tested"] += 1
                    if r["score"] >= RELEVANT:
                        n_rel += 1
            log_theme(u, sum(1 for c in cands if got.get(c) is not None), n_rel)
            if n_rel:
                found.append(u)
                misses = 0
            else:
                misses += 1
        if misses >= PATIENCE and found:
            queue = []                     # この階層は打ち切り、役立つテーマを深く調べる

    if not res["calls"]:
        res["llm"] = False
    ranked = []
    for c, r in tested.items():
        u = theme_of.get(c)
        res["notes"][c] = {"theme": u["title"] if u else "", "level": u["level"] if u else 0,
                           "score": r["score"], "sentences": r["quoted"] or r["sentences"]}
        if r["score"] == 0:
            res["irrelevant"].add(c)
            continue
        ranked.append((c, r["score"]))
    res["relevant"] = sum(1 for _, s in ranked if s is not None and s >= RELEVANT)
    pos = themes.pos
    order = {u_id: i for i, u_id in enumerate(seen_theme)}
    ranked.sort(key=lambda t: (-(t[1] if t[1] is not None else 1.5),
                               order.get((theme_of.get(t[0]) or {}).get("id"), 99), pos[t[0]]))
    res["ranked"] = [(c, float(s) if s is not None else 0.0) for c, s in ranked[:max(k, 1)]]
    return res

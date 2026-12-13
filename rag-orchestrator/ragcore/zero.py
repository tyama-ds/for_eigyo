"""GraphRAG Zero の部品（LLM を使わない処理）。

起案書「GraphRAG Zero（LLM を使わずに作るナレッジグラフ検索）」の試作。LazyGraphRAG が LLM に任せている
「段落の関連の確認」と「コミュニティの要約」を、グラフの統計と本文の抜き出しに置き換える。

  - relation_label    : 同じ文の「A は B を〜する」の型から、関係の種類（述語）を規則で拾う
  - cooccurrence_graph: 文単位の共起の回数と NPMI（正規化した自己相互情報量）で線の強さを決める
  - extractive_summary: コミュニティの中心語を多く含む文を、重なりを避けて（MMR）数文選ぶ
  - personalized_pagerank: 質問の語から近い語までグラフを広げる
  - relevance_score   : 質問の語の含有率・グラフで広げた語の重み・字句の近さを足し合わせた段落の点数

どれも標準ライブラリだけで動き、LLM も埋め込みも呼ばない。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict

# ---------------------------------------------------------------- 文と語

_SENT_RE = re.compile(r"[^。！？!?\n]+[。！？!?]?")


def norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "")


_BLOCK_START = re.compile(r"^\s*(?:#{1,6}\s|[-*+・]\s?|\d+[.)．]\s|\|)")
_MARKER = re.compile(r"^\s*(?:#{1,6}\s+|[-*+・]\s*|\d+[.)．]\s+)")
_CJK_END = re.compile(r"[一-鿿々ぁ-ゖァ-ヺー、，「」『』（）]$")


def _join_lines(text: str) -> str:
    """文の途中の改行（日本語の折り返し）をつなぐ。箇条書き・表の行と空行は区切りのまま、見出しは外す。"""
    out: list[str] = []
    for line in text.splitlines():
        if re.match(r"^\s*#{1,6}\s", line):          # 見出しは文として扱わない（要約に混ざるため）
            out.append("")
            continue
        if (out and line.strip() and out[-1].strip() and not _BLOCK_START.match(line)
                and not re.search(r"[。！？!?]\s*$", out[-1]) and not out[-1].lstrip().startswith(("#", "|"))):
            sep = "" if _CJK_END.search(out[-1].rstrip()) else " "
            out[-1] = out[-1].rstrip() + sep + line.strip()
        else:
            out.append(line)
    return "\n".join(out)


def sentences(text: str) -> list[str]:
    """本文を文に分ける（NFKC 正規化・折り返しをつなぐ・見出しや箇条書きの記号を外す・空白を詰める）。"""
    out = []
    for m in _SENT_RE.finditer(_join_lines(norm(text))):
        sent = " ".join(_MARKER.sub("", m.group(0)).split())
        if len(sent) >= 2:
            out.append(sent)
    return out


def contains(sentence_low: str, name: str) -> bool:
    return norm(name).casefold() in sentence_low


# ---------------------------------------------------------------- 関係の種類（規則）

# A の後の助詞（主題・主語）と、B の後の助詞（目的語・相手）
_SUBJ_RE = re.compile(r"^\s*(?:は|が|も|では|とは)")
# 「で」は「である・です・でした」の「で」（言い切り）を除く
_OBJ_RE = re.compile(r"^\s*(を|に|と|へ|から|より|で(?![あすしはも]))(?!は)")
# 述語の言い切りを辞書形にそろえる（長いものから）
_ENDINGS = [
    ("していました", "する"), ("しています", "する"), ("しており", "する"), ("している", "する"),
    ("していた", "する"), ("しました", "する"), ("します", "する"), ("した", "する"), ("して", "する"),
    ("されている", "される"), ("されました", "される"), ("されます", "される"), ("された", "される"),
    ("行っている", "行う"), ("行っており", "行う"), ("行った", "行う"), ("行います", "行う"),
    ("担当した", "担当する"),
]
_COPULA_RE = re.compile(r"(である|です|だ|でした|であった)$")
_PRED_CHARS = re.compile(r"^[一-鿿々ァ-ヺーぁ-ゖA-Za-z0-9・]+$")
MAX_LABEL = 14


def _predicate(span: str) -> str:
    span = span.strip(" 。.!?！？")
    if not span or _COPULA_RE.search(span):
        return ""                                   # 「A は B の主力製品である」のような言い切りは関係名にしない
    for end, base in _ENDINGS:
        if span.endswith(end):
            span = span[: -len(end)] + base
            break
    if len(span) < 2 or len(span) > MAX_LABEL or not _PRED_CHARS.match(span):
        return ""
    return span


def relation_label(sentence: str, a: str, b: str) -> tuple[str, str, str] | None:
    """文から (起点, 終点, 関係名) を規則で推定する。推定できなければ None。

    「A は/が … B を/に/と … 述語。」の型で、A が先・B が後に出てくるときだけ拾う。
    述語は B の助詞の後から読点・句点までの語（例: 「開発している」→「開発する」）。
    """
    s = norm(sentence)
    low = s.casefold()
    ia, ib = low.find(norm(a).casefold()), low.find(norm(b).casefold())
    if ia < 0 or ib < 0 or ia == ib:
        return None
    if ia > ib:
        a, b, ia, ib = b, a, ib, ia
    if not _SUBJ_RE.match(s[ia + len(norm(a)):]):
        return None
    tail = s[ib + len(norm(b)):]
    m = _OBJ_RE.match(tail)
    if not m:
        return None
    rest = tail[m.end():]
    span = re.split(r"[、,。．.!?！？]", rest, maxsplit=1)[0]
    label = _predicate(span)
    return (a, b, label) if label else None


# ---------------------------------------------------------------- 共起グラフ

def npmi(n_ab: int, n_a: int, n_b: int, total: int) -> float:
    """正規化した自己相互情報量（-1〜1）。偶然より多く一緒に出るほど 1 に近い。"""
    if not (n_ab and n_a and n_b and total):
        return -1.0
    p_ab, p_a, p_b = n_ab / total, n_a / total, n_b / total
    if p_ab >= 1.0:
        return 1.0
    return max(-1.0, min(1.0, math.log(p_ab / (p_a * p_b)) / -math.log(p_ab)))


def edge_weight(n_ab: int, score: float) -> float:
    """線の重み（コミュニティ検出・PageRank 用）: 共起の回数 × NPMI に応じた係数（0.25〜1）。"""
    return n_ab * (0.25 + 0.75 * max(0.0, score))


def edge_strength(n_ab: int, score: float) -> int:
    """表示用の強さ（1〜10）。"""
    return max(1, min(10, round(2 + 2 * math.log2(1 + n_ab) + 4 * max(0.0, score))))


def cooccurrence_graph(sentence_terms: list[set[str]], *, min_npmi: float = 0.0,
                       min_count: int = 2) -> dict[tuple[str, str], dict]:
    """文ごとの語の集合 → {(a, b): {count, npmi, weight, strength}}（a < b）。

    NPMI が min_npmi 以下の組は、min_count 回以上一緒に出たときだけ残す
    （どこにでも出る一般的な語どうしの線を弱めつつ、繰り返し一緒に出る組は落とさない）。
    """
    total = len(sentence_terms)
    n_term: Counter = Counter()
    n_pair: Counter = Counter()
    for terms in sentence_terms:
        n_term.update(terms)
        names = sorted(terms)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                n_pair[(a, b)] += 1
    edges = {}
    for (a, b), n in n_pair.items():
        score = npmi(n, n_term[a], n_term[b], total)
        if score <= min_npmi and n < min_count:
            continue
        edges[(a, b)] = {"count": n, "npmi": round(score, 4),
                         "weight": round(edge_weight(n, score), 4),
                         "strength": edge_strength(n, score)}
    return edges


def weighted_degree(edges: dict[tuple[str, str], float]) -> dict[str, float]:
    deg: dict[str, float] = defaultdict(float)
    for (a, b), w in edges.items():
        deg[a] += w
        deg[b] += w
    return dict(deg)


# ---------------------------------------------------------------- 抜き出し型の要約

def extractive_summary(candidates: list[str], members: dict[str, float], names: dict[str, str],
                       *, max_sentences: int = 3, max_chars: int = 400) -> list[str]:
    """コミュニティの要約の代わりにする本文の文を選ぶ（LLM を使わない）。

    candidates: 候補の文。members: コミュニティの語の key → 中心性（重み付き次数）。names: key → 表記。
    文の点数 = 文に出てくる語の中心性の和 × (出てくる語の種類の数) ÷ (1 + 文字数/120)。
    点数の高い順に選び、すでに選んだ文と語の重なり（Jaccard）が 0.6 以上の文は飛ばす（MMR の簡易版）。
    """
    if not candidates or not members:
        return []
    top = max(members.values()) or 1.0
    scored = []
    seen = set()
    for sent in candidates:
        if sent in seen:
            continue
        seen.add(sent)
        low = sent.casefold()
        hit = {k for k in members if contains(low, names[k])}
        if not hit:
            continue
        score = sum(members[k] / top for k in hit) * len(hit) / (1 + len(sent) / 120)
        scored.append((score, sent, hit))
    scored.sort(key=lambda t: (-t[0], len(t[1]), t[1]))
    picked: list[tuple[str, set[str]]] = []
    length = 0
    for _, sent, hit in scored:
        if len(picked) >= max_sentences:
            break
        if any(len(hit & h) / len(hit | h) >= 0.6 for _, h in picked):
            continue
        if picked and length + len(sent) > max_chars:
            continue
        picked.append((sent, hit))
        length += len(sent)
    return [s if len(s) <= max_chars else s[:max_chars - 1] + "…" for s, _ in picked]


# ---------------------------------------------------------------- グラフを広げる

def personalized_pagerank(adj: dict[str, dict[str, float]], seeds: dict[str, float], *,
                          damping: float = 0.85, iterations: int = 30) -> dict[str, float]:
    """質問の語（seeds）から始める Personalized PageRank。戻り値は合計 1 の重み。"""
    total = sum(w for k, w in seeds.items() if k in adj or w > 0)
    if not seeds or total <= 0:
        return {}
    restart = {k: w / total for k, w in seeds.items()}
    out_sum = {n: sum(nb.values()) for n, nb in adj.items()}
    rank = dict(restart)
    for _ in range(iterations):
        nxt: dict[str, float] = defaultdict(float)
        for k, v in restart.items():
            nxt[k] += (1 - damping) * v
        dangling = 0.0
        for n, r in rank.items():
            nbs = adj.get(n)
            if not nbs or not out_sum.get(n):
                dangling += r
                continue
            share = damping * r / out_sum[n]
            for m, w in nbs.items():
                nxt[m] += share * w
        for k, v in restart.items():            # 行き止まりの重みは質問の語へ戻す
            nxt[k] += damping * dangling * v
        rank = dict(nxt)
    return rank


# ---------------------------------------------------------------- 段落の関連の点数

RELEVANCE_WEIGHTS = {"coverage": 0.45, "graph": 0.35, "lexical": 0.20}


def relevance_score(coverage: float, graph: float, lexical: float) -> float:
    """LLM の代わりに段落の関連を確かめる点数（0〜1）。

    coverage: 質問の語のうち段落に出てくる割合 / graph: グラフで広げた語の重み（候補の中の最大で割る）/
    lexical: 字句の近さ（BM25 または埋め込みの類似度。候補の中の最大で割る）。
    """
    w = RELEVANCE_WEIGHTS
    return round(w["coverage"] * coverage + w["graph"] * graph + w["lexical"] * lexical, 4)

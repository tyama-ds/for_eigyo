"""GraphRAG Zero の中核（グラフの作成・段落の関連の手がかりと点数・学習した重みの読み込み）。

RAG Orchestrator（ragcore/zerocore.py）と Doc Vault（docvault/zerocore.py）で**同じ内容**にする
（両方の tests で一致を確かめる）。RAG Orchestrator で学習した重み（GraphRAG-Zlearning）を Doc Vault で
そのまま使えるよう、手がかり（coverage・graph・lexical）の計算をここに集め、ほかのモジュールに頼らない
（使うのは、両方で同じ内容の terms.py と zero.py だけ）。

  build(chunks)                → グラフ（語・関係・コミュニティと抜き出し要約）。LLM 0 回
  plan(index, question, ...)   → 候補の段落・手がかり・点数・残す段落。LLM 0 回
  fixed_scorer() / weights_scorer(doc) → 段落の関連の点数の付け方（Zero の固定の重み / 学習した重み）
  validate_weights(doc)        → 学習した重みの JSON を確かめる（手がかりの版が違えば読み込まない）
  grade_prompt / grade_rows / decision_metrics → 教師の採点の指示文・応答の読み方・指標
                                 （学習と Doc Vault の効き目の評価で同じ基準にする）

チャンクは {"id", "doc_id", "doc_title", "text"} の辞書。
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict

from .terms import extract_terms, find_terms
from .zero import (contains, cooccurrence_graph, extractive_summary, norm,
                   personalized_pagerank, relation_label, relevance_score, sentences, weighted_degree)

TERMS_PER_CHUNK = 20          # 1 チャンクから取る語の上限（多いほど細かいが、一般的な語も混ざる）
SUMMARY_SENTENCES = 3         # 抜き出し要約の文の数
SUMMARY_MEMBERS = 8           # 抜き出し要約で中心語として使う語の数（重み付き次数の上位）
SEED_PARTIAL_WEIGHT = 0.5     # 質問の語を含む長い語（「SkyEdge」→「SkyEdge S-2」）の重み
SEED_PARTIAL_LIMIT = 10
CANDIDATES = 24               # 関連を確かめる段落の数（LazyGraphRAG の既定の上限 24 と同じ）
RELEVANCE_MIN = 0.30          # これ未満の段落は資料から外す
KEEP_MIN = 2                  # 基準を満たす段落が少なくても、点数のある上位はこの数まで残す
KEEP_MAX = 8                  # 回答に渡す段落の上限
EXPANDED_SHOWN = 8            # 検索の流れに出す「広げた語」の数
DESC_MERGE_LIMIT = 600

# ---------------------------------------------------------------- 学習した重み（GraphRAG-Zlearning）

FORMAT = "graphrag-zlearning-weights"
FORMAT_VERSION = 1
FEATURES = ("coverage", "graph", "lexical")
FEATURE_VERSION = "zero-v1"          # 手がかりの作り方の版（変えたら古い重みは読み込まない）

# Zero の固定の重み（0.45・0.35・0.20 の和が 0.30 以上）と同じ判定になるロジスティックの重み。
# σ(10 × (点数 − 0.30)) ≥ 0.5 ⇔ 点数 ≥ 0.30。学習の出発点で、正則化はここへ引き寄せる
PRIOR = {"weights": {"coverage": 4.5, "graph": 3.5, "lexical": 2.0}, "bias": -3.0, "threshold": 0.5}


def sigmoid(z: float) -> float:
    if z >= 0:
        return 1.0 / (1.0 + math.exp(-z))
    e = math.exp(z)
    return e / (1.0 + e)


def predict(model: dict, feats: dict) -> float:
    """手がかり → 役立つ確率（0〜1）。"""
    w = model["weights"]
    return sigmoid(model["bias"] + sum(w[f] * float(feats.get(f, 0.0)) for f in FEATURES))


def validate_weights(doc) -> dict:
    """読み込んだ JSON を確かめて、正規化した形で返す。おかしければ ValueError（理由は日本語）。"""
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("GraphRAG-Zlearning の重みファイルではありません")
    if doc.get("version") != FORMAT_VERSION:
        raise ValueError(f"重みファイルの版（{doc.get('version')}）に対応していません")
    if doc.get("feature_version") != FEATURE_VERSION:
        raise ValueError(f"手がかりの版が違います（ファイル: {doc.get('feature_version')} / このアプリ: {FEATURE_VERSION}）")
    w = doc.get("weights")
    if not isinstance(w, dict) or set(w) != set(FEATURES):
        raise ValueError(f"重みの項目が違います（必要: {', '.join(FEATURES)}）")
    try:
        weights = {f: float(w[f]) for f in FEATURES}
        bias = float(doc.get("bias"))
        threshold = float(doc.get("threshold"))
    except (TypeError, ValueError) as e:
        raise ValueError("重み・bias・threshold は数値で書いてください") from e
    if not all(math.isfinite(v) and abs(v) <= 100 for v in [*weights.values(), bias]):
        raise ValueError("重みの値が大きすぎます（±100 以内）")
    if not 0.0 < threshold < 1.0:
        raise ValueError("threshold は 0 と 1 の間で書いてください")
    out = dict(doc)
    out.update(weights=weights, bias=bias, threshold=threshold)
    return out


def fixed_scorer() -> dict:
    """Zero の固定の重み: {"score": 手がかり→点数, "threshold": 基準, "label": 画面の説明}。"""
    return {"score": lambda f: relevance_score(f["coverage"], f["graph"], f["lexical"]),
            "threshold": RELEVANCE_MIN, "label": "固定の重み"}


def weights_scorer(doc: dict | None, *, before: str = "学習前（Zero と同じ判定）") -> dict:
    """学習した重み（validate_weights 済み）の点数の付け方。doc が None なら学習前（Zero と同じ判定）。"""
    if doc is None:
        return {"score": lambda f: predict(PRIOR, f), "threshold": PRIOR["threshold"], "label": before}
    teacher = (doc.get("teacher") or {}).get("model") or "教師"
    date = (doc.get("trained") or {}).get("date", "")
    return {"score": lambda f: predict(doc, f), "threshold": doc["threshold"],
            "label": f"学習した重み（{teacher}・{date}）"}


# ---------------------------------------------------------------- 教師の採点と評価の指標
# RAG Orchestrator の学習（zlearn.py）と Doc Vault の効き目の評価（zeroeval.py）で同じ基準にする。
# 指示文を変えたら PROMPT_VERSION を上げる（採点の尺度が変わるので、前の採点・評価とは比べない）

PROMPT_VERSION = "zlearn-grade-v1"
PASSAGE_CHARS = 700           # 採点で見せる段落の長さ
GRADE_BATCH = 6               # 1 回の採点で見せる段落の数（LazyGraphRAG と同じ）
RELEVANT = 2.0                # 採点（平均）がこれ以上なら「役立つ」
GRADE_SYSTEM = "指示された JSON だけを出力してください。"
GRADE_PROMPT = """[TASK:zlearn_grade]
次の質問に答えるのに、各段落が役立つかを 0〜3 点で採点してください。
質問の語が出てくるだけで答えが書かれていない段落は 1 点以下にしてください。

# 質問
{question}

# 段落
{passages}

# 出力
次の JSON だけを出力してください。段落ごとに 1 件、番号の順に。
{{"results": [{{"i": 1, "score": 0}}]}}
score: 3 = 質問に直接答えている / 2 = 答えの一部が書いてある / 1 = 話題は同じだが答えは書いていない / 0 = 関係しない"""

QUESTION_PROMPT = """[TASK:zlearn_question]
次の段落を読んで、この段落に答えが書かれている質問を 1 つ作ってください。
社内の人が実際に尋ねそうな言い方にし、段落の文をそのまま写さないでください。

# 段落
{text}

# 出力
次の JSON だけを出力してください。
{{"question": "質問"}}"""


def grade_prompt(question: str, texts: list[str]) -> str:
    """教師に段落を採点させる指示文（段落は番号つき・PASSAGE_CHARS 字まで）。"""
    passages = "\n\n".join(f"[{i + 1}] {t[:PASSAGE_CHARS]}" for i, t in enumerate(texts))
    return GRADE_PROMPT.format(question=question, passages=passages)


def question_prompt(text: str) -> str:
    return QUESTION_PROMPT.format(text=text[:1200])


def grade_rows(data, n: int) -> dict[int, int]:
    """採点の応答（JSON を読んだもの）→ {段落番号(0 始まり): 0〜3 点}。"""
    rows = data.get("results") if isinstance(data, dict) else data
    out: dict[int, int] = {}
    if not isinstance(rows, list):
        return out
    for k, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            continue
        try:
            i = int(row.get("i", k)) - 1
            score = max(0, min(3, int(round(float(row.get("score", 0))))))
        except (TypeError, ValueError):
            continue
        if 0 <= i < n and i not in out:
            out[i] = score
    return out


def f_beta(tp: float, fp: float, fn: float, beta: float = 2.0) -> float:
    """F値（β=2 は取りこぼしを重く見る）。"""
    if tp <= 0:
        return 0.0
    p = tp / (tp + fp)
    r = tp / (tp + fn)
    b2 = beta * beta
    return (1 + b2) * p * r / (b2 * p + r)


def decision_metrics(rows) -> dict:
    """(残したか, 役立つか[, 重み]) の組 → 指標。誤除去率 = 役立つ段落のうち外した割合。

    重みは抽選で選んだ段落を、選ばなかった段落の分まで数えるときに使う（省けば 1）。
    """
    tp = fp = fn = tn = 0
    for row in rows:
        k, r = row[0], row[1]
        w = row[2] if len(row) > 2 else 1
        if k and r:
            tp += w
        elif k:
            fp += w
        elif r:
            fn += w
        else:
            tn += w
    rel = tp + fn
    total = tp + fp + fn + tn

    def n(v):
        return v if isinstance(v, int) else round(v, 1)

    return {"pairs": len(rows), "relevant": n(rel), "kept": n(tp + fp),
            "precision": round(tp / (tp + fp), 3) if tp + fp else None,
            "recall": round(tp / rel, 3) if rel else None,
            "f2": round(f_beta(tp, fp, fn), 3),
            "wrongly_removed": round(fn / rel, 3) if rel else None,
            "accuracy": round((tp + tn) / total, 3) if total else None}


# ---------------------------------------------------------------- 文字列・検索の部品（ほかに頼らない）

_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[぀-ヿ㐀-鿿豈-﫿]+")


def tokenize(text: str) -> list[str]:
    """英数字の単語 + CJK バイグラム。"""
    text = text.lower()
    tokens = _WORD_RE.findall(text)
    for run in _CJK_RE.findall(text):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


class BM25:
    """純 Python の BM25（Okapi）。"""

    def __init__(self, docs_tokens: list[list[str]], *, k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.doc_tf = [Counter(toks) for toks in docs_tokens]
        self.doc_len = [len(toks) for toks in docs_tokens]
        self.avgdl = (sum(self.doc_len) / len(self.doc_len)) if self.doc_len else 0.0
        self.df: Counter = Counter()
        for tf in self.doc_tf:
            self.df.update(tf.keys())
        self.n_docs = len(docs_tokens)
        # 語 → それを含む文書（質問の語を含む文書だけを数える）
        self.postings: dict[str, list[int]] = defaultdict(list)
        for i, tf in enumerate(self.doc_tf):
            for tok in tf:
                self.postings[tok].append(i)

    def scores(self, query: str) -> list[float]:
        out = [0.0] * self.n_docs
        for tok in set(tokenize(query)):
            df = self.df.get(tok)
            if not df:
                continue
            idf = math.log(1 + (self.n_docs - df + 0.5) / (df + 0.5))
            for i in self.postings[tok]:
                f = self.doc_tf[i][tok]
                denom = f + self.k1 * (1 - self.b + self.b * self.doc_len[i] / (self.avgdl or 1))
                out[i] += idf * f * (self.k1 + 1) / denom
        return out

    def top_k(self, query: str, k: int = 6) -> list[tuple[int, float]]:
        scores = self.scores(query)
        order = sorted(range(len(scores)), key=lambda i: (-scores[i], i))
        return [(i, scores[i]) for i in order[:k] if scores[i] > 0]


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def rrf_fuse(rankings: list[list[int]], *, k: int = 60) -> list[int]:
    """Reciprocal Rank Fusion。rankings は各検索の位置のリスト（順位順）。"""
    score: dict[int, float] = {}
    for ranking in rankings:
        for rank, doc_id in enumerate(ranking):
            score[doc_id] = score.get(doc_id, 0.0) + 1.0 / (k + rank + 1)
    return sorted(score, key=lambda d: (-score[d], d))


_CORP_RE = re.compile(
    r"^(?:株式会社|有限会社|合同会社|合資会社|\(株\)|㈱|\(有\))"
    r"|(?:株式会社|有限会社|合同会社|合資会社|\(株\)|㈱|\(有\)"
    r"|inc\.?|corp\.?|co\.,?\s*ltd\.?|ltd\.?|k\.k\.)$")


def norm_key(name: str) -> str:
    """語の照合キー。NFKC 正規化 + 空白除去 + 法人格の接頭接尾を除去。"""
    base = "".join(unicodedata.normalize("NFKC", str(name)).split()).casefold()
    s = base
    prev = None
    while prev != s:                      # 前後両方に付く場合があるため安定するまで
        prev = s
        s = _CORP_RE.sub("", s).strip("・,、。.-　 ")
    return s or base


def label_propagation(nodes: list[str], edges: dict[tuple[str, str], float],
                      *, max_iter: int = 20) -> dict[str, int]:
    """決定論的なラベル伝播法によるコミュニティ検出（ノードはソート順に走査し、タイは最小ラベル）。"""
    node_set = set(nodes)
    adj: dict[str, dict[str, float]] = defaultdict(dict)
    for (a, b), w in edges.items():
        if a == b or a not in node_set or b not in node_set:
            continue
        adj[a][b] = adj[a].get(b, 0.0) + w
        adj[b][a] = adj[b].get(a, 0.0) + w
    ordered = sorted(nodes)
    labels = {n: i for i, n in enumerate(ordered)}
    for _ in range(max_iter):
        changed = False
        for n in ordered:
            if not adj[n]:
                continue
            weight_by_label: dict[int, float] = defaultdict(float)
            for m, w in adj[n].items():
                weight_by_label[labels[m]] += w
            best = min(lbl for lbl, w in weight_by_label.items()
                       if w == max(weight_by_label.values()))
            if best != labels[n]:
                labels[n] = best
                changed = True
        if not changed:
            break
    return labels


def merge_entities(raw: list[dict]) -> dict[str, dict]:
    """チャンクごとの語を、照合キーでまとめる（表記・種別は最も多いもの）。"""
    merged: dict[str, dict] = {}
    names: dict[str, Counter] = defaultdict(Counter)
    types: dict[str, Counter] = defaultdict(Counter)
    for ent in raw:
        key = norm_key(ent["name"])
        names[key][ent["name"]] += 1
        types[key][ent["type"]] += 1
        cur = merged.setdefault(key, {"key": key, "name": ent["name"], "type": "",
                                      "descriptions": [], "chunks": [], "degree": 0})
        if ent["description"] and ent["description"] not in cur["descriptions"]:
            cur["descriptions"].append(ent["description"])
        if ent["chunk"] not in cur["chunks"]:
            cur["chunks"].append(ent["chunk"])
    for key, ent in merged.items():
        ent["name"] = names[key].most_common(1)[0][0]
        ent["type"] = types[key].most_common(1)[0][0]
        ent["description"] = " / ".join(ent["descriptions"][:4])[:DESC_MERGE_LIMIT]
        del ent["descriptions"]
    return merged


def auto_summary(com: dict, entities: dict[str, dict]) -> None:
    """抜き出し要約が作れないコミュニティの説明: 関係の多い語から順に、名前・種別・説明を並べる。"""
    ents = sorted((entities[k] for k in com["entity_keys"]),
                  key=lambda e: (-e.get("degree", 0), e["key"]))
    com["title"] = "・".join(e["name"] for e in ents[:3])[:80]
    com["summary"] = " / ".join(
        f"{e['name']}（{e['type']}）: {e['description']}" if e["description"]
        else f"{e['name']}（{e['type']}）"
        for e in ents[:5])[:1000]
    com["summary_source"] = "auto"


# ---------------------------------------------------------------- グラフの作成（LLM 0 回）

def build(chunks: list[dict], progress=None) -> dict:
    """チャンク → グラフ。戻り値は chunks・entities・relations・communities・warnings・stats。

    progress(割合, 文) があれば途中経過を知らせる。語が 1 つも無ければ ValueError。
    """
    def tell(frac: float, msg: str) -> None:
        if progress:
            progress(frac, msg)

    if not chunks:
        raise ValueError("コーパスが空です")
    # 1. 語の抽出と、文ごとの語の集合
    raw_entities: list[dict] = []
    sentence_sets: list[set[str]] = []
    records: list[tuple[str, str, dict[str, str]]] = []     # (チャンク id, 文, {key: 表記})
    for i, chunk in enumerate(chunks):
        if i % 20 == 0:
            tell(0.05 + 0.4 * i / len(chunks), f"語の抽出（LLM なし） {i + 1}/{len(chunks)}")
        data = extract_terms(chunk["text"], max_entities=TERMS_PER_CHUNK, max_relations=0)
        names = [e["name"] for e in data["entities"]]
        for e in data["entities"]:
            raw_entities.append(dict(e, chunk=chunk["id"]))
        for sent in sentences(chunk["text"]):
            low = sent.casefold()
            found = {norm_key(n): n for n in names if contains(low, n)}
            # 長い語に含まれる短い語（「SkyEdge S-2」の中の「SkyEdge」）は、その文では数えない
            found = {k: n for k, n in found.items()
                     if not any(n != m and norm(n).casefold() in norm(m).casefold()
                                for m in found.values())}
            sentence_sets.append(set(found))
            if found:
                records.append((chunk["id"], sent, found))
    entities = merge_entities(raw_entities)
    if not entities:
        raise ValueError("語が1件も見つかりませんでした（本文に漢字・カタカナ・英数字の語がありません）")

    # 2. 共起グラフ（文単位・NPMI）
    tell(0.5, "共起グラフ（NPMI）")
    edges = {pair: e for pair, e in cooccurrence_graph(sentence_sets).items()
             if pair[0] in entities and pair[1] in entities}

    # 3. 関係の種類（規則）と説明（両方を含む最も短い文）
    tell(0.6, "関係の種類の推定（規則）")
    pair_sents: dict[tuple[str, str], list[tuple[str, str, dict]]] = defaultdict(list)
    for cid, sent, found in records:
        keys = sorted(found)
        for x, a in enumerate(keys):
            for b in keys[x + 1:]:
                if (a, b) in edges and len(pair_sents[(a, b)]) < 6:
                    pair_sents[(a, b)].append((cid, sent, found))
    relations = []
    labeled = 0
    for (a, b), e in sorted(edges.items()):
        sents = pair_sents.get((a, b)) or []
        votes: dict[tuple[str, str, str], int] = defaultdict(int)
        for _, sent, found in sents:
            got = relation_label(sent, found[a], found[b])
            if got:
                src = a if norm(got[0]).casefold() == norm(found[a]).casefold() else b
                votes[(src, b if src == a else a, got[2])] += 1
        source, target, label = (a, b, "")
        if votes:
            (source, target, label), _ = max(votes.items(), key=lambda kv: (kv[1], -len(kv[0][2])))
            labeled += 1
        example = min((s for _, s, _ in sents), key=len, default="")
        example = example if len(example) <= 120 else example[:119] + "…"
        desc = f"「{label}」（規則で推定） {example}" if label else example
        relations.append({"source": source, "target": target, "label": label,
                          "description": desc.strip(), "strength": e["strength"],
                          "weight": e["weight"], "count": e["count"], "npmi": e["npmi"],
                          "chunks": sorted({cid for cid, _, _ in sents})})
    for r in relations:
        entities[r["source"]]["degree"] += 1
        entities[r["target"]]["degree"] += 1
    weights = {pair: e["weight"] for pair, e in edges.items()}
    centrality = weighted_degree(weights)
    for key, ent in entities.items():
        ent["centrality"] = round(centrality.get(key, 0.0), 4)

    # 4. コミュニティ検出
    tell(0.7, "コミュニティ検出")
    keys = sorted(entities)
    labels = label_propagation(keys, weights)
    groups: dict[int, list[str]] = defaultdict(list)
    for key in keys:
        groups[labels.get(key, -1)].append(key)

    # 5. 抜き出し型のコミュニティ要約
    tell(0.75, "抜き出し型のコミュニティ要約")
    by_member: dict[str, list[str]] = defaultdict(list)
    for _, sent, found in records:
        for k in found:
            if len(by_member[k]) < 40:
                by_member[k].append(sent)
    # 語の説明は、見出しを除いた本文でその語が最初に出てくる文（terms.py の説明は見出しの行も拾うため）
    for key, ent in entities.items():
        first = by_member.get(key)
        if first:
            ent["description"] = first[0] if len(first[0]) <= 80 else first[0][:79] + "…"
    communities = []
    extractive = 0
    for i, members in enumerate(sorted(groups.values(), key=lambda m: (-len(m), m[0]))):
        com = {"id": f"C{i + 1}", "entity_keys": members, "size": len(members),
               "title": "", "summary": "", "summary_source": ""}
        central = sorted(members, key=lambda k: (-centrality.get(k, 0.0), k))[:SUMMARY_MEMBERS]
        if len(members) >= 2:
            cands = [s for k in central for s in by_member.get(k, [])]
            picked = extractive_summary(
                cands, {k: centrality.get(k, 0.0) or 0.1 for k in central},
                {k: entities[k]["name"] for k in central}, max_sentences=SUMMARY_SENTENCES)
            if picked:
                com["title"] = "・".join(entities[k]["name"] for k in central[:3])[:80]
                com["summary"] = " ".join(picked)
                com["summary_source"] = "extractive"
                extractive += 1
        if not com["summary"]:
            auto_summary(com, entities)
        communities.append(com)

    warnings = []
    if not relations:
        warnings.append("関係が1件もできませんでした（同じ文に一緒に出てくる語がありません）")
    entity_list = [entities[k] for k in keys]
    return {"chunks": chunks, "entities": entity_list, "relations": relations, "communities": communities,
            "warnings": warnings,
            "stats": {"extract_mode": "zero", "feature_version": FEATURE_VERSION, "chunks": len(chunks),
                      "sentences": len(sentence_sets), "entities": len(entity_list),
                      "relations": len(relations), "labeled_relations": labeled,
                      "communities": len(communities), "extractive_summaries": extractive}}


# ---------------------------------------------------------------- 検索（LLM 0 回）

# 質問時に作り直すと重いもの（隣接リスト・BM25）を、直前のグラフの分だけ覚えておく
_cache: dict[int, tuple[dict, dict]] = {}


def graph_of(index: dict) -> dict:
    """隣接リスト・語の辞書・語の BM25・段落の BM25（直前に使ったグラフならキャッシュを使う）。"""
    cached = _cache.get(id(index))
    if cached is not None and cached[0] is index:
        return cached[1]
    adj: dict[str, dict[str, float]] = defaultdict(dict)
    for r in index.get("relations") or []:
        w = float(r.get("weight") or 0.0)
        if w <= 0:
            continue
        adj[r["source"]][r["target"]] = w
        adj[r["target"]][r["source"]] = w
    by_key = {e["key"]: e for e in index["entities"]}
    ent_bm25 = BM25([tokenize(f"{e['name']} {e['description']}") for e in index["entities"]])
    chunk_bm25 = BM25([tokenize(c["text"]) for c in index["chunks"]])
    position = {c["id"]: i for i, c in enumerate(index["chunks"])}
    out = {"adj": dict(adj), "by_key": by_key, "ent_bm25": ent_bm25, "chunk_bm25": chunk_bm25,
           "position": position}
    _cache.clear()
    _cache[id(index)] = (index, out)
    return out


def seeds_of(index: dict, question: str, graph: dict) -> tuple[dict[str, float], set[str], str]:
    """質問の語 → ({key: 重み}, 質問にそのまま出てくる語の key, 選び方)。

    選び方: name（語の表記が質問に出てくる）/ bm25（出てこないので語と説明への BM25）/ none。
    """
    entities = index["entities"]
    qlow = norm(question).casefold()
    direct = {e["key"] for e in entities
              if len(e["name"]) >= 2 and norm(e["name"]).casefold() in qlow}
    terms = [t for t in find_terms(question) if len(t) >= 2]
    direct |= {norm_key(t) for t in terms if norm_key(t) in graph["by_key"]}
    # 長い語に含まれる短い語は、長い語が質問にあれば外す（「SkyEdge S-2」の「SkyEdge」）
    direct = {k for k in direct
              if not any(k != m and k in m for m in direct)}
    seeds = {k: 1.0 for k in direct}
    partial = []
    for t in terms:
        low = norm(t).casefold()
        partial += [e for e in entities
                    if e["key"] not in seeds and low in norm(e["name"]).casefold()]
    for e in sorted(partial, key=lambda e: (-e.get("centrality", 0.0), e["key"]))[:SEED_PARTIAL_LIMIT]:
        seeds.setdefault(e["key"], SEED_PARTIAL_WEIGHT)
    if seeds:
        return seeds, direct, "name"
    hits = graph["ent_bm25"].top_k(question, k=5)
    if hits:
        return {entities[i]["key"]: 1.0 / r for r, (i, _) in enumerate(hits, 1)}, set(), "bm25"
    return {}, set(), "none"


def plan(index: dict, question: str, scorer: dict | None = None, *,
         query_vec: list[float] | None = None, chunk_vecs: list[list[float]] | None = None,
         allowed: set[int] | None = None) -> dict:
    """検索から関連の確認まで（LLM は呼ばない）。

    query_vec・chunk_vecs があれば、字句の近さに埋め込みの近さを加える。allowed（段落の位置の集合）が
    あれば、その段落だけを候補にする（Doc Vault の相談先の絞り込み）。
    戻り値の candidates は候補の段落ごとの手がかりと点数（GraphRAG-Zlearning の学習で使う）。
    """
    scorer = scorer or fixed_scorer()
    threshold = scorer["threshold"]
    graph = graph_of(index)
    by_key = graph["by_key"]
    chunks = index["chunks"]
    position = graph["position"]
    ok = (lambda i: True) if allowed is None else (lambda i: i in allowed)
    seeds, direct, how = seeds_of(index, question, graph)
    ppr = personalized_pagerank(graph["adj"], seeds) if seeds else {}

    # 段落ごとのグラフの点数（段落に出てくる語の PageRank の和）
    gscore: dict[int, float] = defaultdict(float)
    for key, w in ppr.items():
        for cid in (by_key[key].get("chunks") or []) if key in by_key else []:
            i = position.get(cid)
            if i is not None and ok(i):
                gscore[i] += w
    bm = graph["chunk_bm25"].scores(question)
    rankings = [sorted(gscore, key=lambda i: (-gscore[i], i))[:CANDIDATES],
                [i for i in sorted(range(len(chunks)), key=lambda i: (-bm[i], i))
                 if bm[i] > 0 and ok(i)][:CANDIDATES]]
    cos: dict[int, float] = {}
    if query_vec and chunk_vecs:
        scored = sorted(((i, cosine(query_vec, v)) for i, v in enumerate(chunk_vecs) if ok(i)),
                        key=lambda t: (-t[1], t[0]))[:CANDIDATES]
        cos = {i: s for i, s in scored if s > 0}
        rankings.append(list(cos))
    fused = rrf_fuse([r for r in rankings if r])[:CANDIDATES]

    # 関連の確認（LLM の代わりに点数で）
    qtok = set(tokenize(question))
    gmax = max((gscore.get(i, 0.0) for i in fused), default=0.0) or 1.0
    bmax = max((bm[i] for i in fused), default=0.0) or 1.0
    cmax = max((cos.get(i, 0.0) for i in fused), default=0.0) or 1.0
    seed_total = sum(seeds.values())
    checked = []
    for rank, i in enumerate(fused, 1):
        cid = chunks[i]["id"]
        if seeds:
            coverage = sum(w for k, w in seeds.items()
                           if cid in (by_key.get(k, {}).get("chunks") or [])) / seed_total
        else:
            coverage = len(qtok & set(tokenize(chunks[i]["text"]))) / max(1, len(qtok))
        lexical = bm[i] / bmax
        if cos:
            lexical = (lexical + cos.get(i, 0.0) / cmax) / 2
        feats = {"coverage": round(min(1.0, coverage), 4), "graph": round(gscore.get(i, 0.0) / gmax, 4),
                 "lexical": round(lexical, 4)}
        score = round(scorer["score"](feats), 4)
        checked.append({"pos": i, "rank": rank, "score": score, "feats": feats})
    checked.sort(key=lambda c: (-c["score"], c["rank"]))
    kept = [c for c in checked if c["score"] >= threshold][:KEEP_MAX]
    if len(kept) < KEEP_MIN:
        kept = [c for c in checked if c["score"] > 0][:KEEP_MIN]
    kept_pos = {c["pos"] for c in kept}
    removed = [c for c in checked if c["pos"] not in kept_pos and c["score"] < threshold]

    def shown(k: str) -> bool:
        if k in seeds or k not in by_key:
            return False
        return allowed is None or any(ok(position.get(cid, -1)) for cid in by_key[k].get("chunks") or [])

    expanded = [by_key[k]["name"] for k in sorted(ppr, key=lambda k: (-ppr[k], k)) if shown(k)][:EXPANDED_SHOWN]
    return {"seeds": seeds, "direct": direct, "how": how, "ppr": ppr, "expanded": expanded,
            "checked": len(checked), "candidates": checked, "kept": kept, "removed": len(removed),
            "removed_pos": [c["pos"] for c in removed],
            "threshold": threshold, "scorer": scorer["label"],
            # ほかの検索では上位（RRF で 6 位以内）だったが、点数が基準未満で外した段落
            "removed_high": sum(1 for c in removed if c["rank"] <= 6),
            "embed": bool(cos)}


def plan_detail(index: dict, p: dict) -> dict:
    """画面に出す検索の流れ（質問の語・広げた語・確かめた段落の数など）。"""
    by_key = graph_of(index)["by_key"]
    return {"how": p["how"],
            "seeds": [by_key[k]["name"] for k in sorted(p["seeds"], key=lambda k: -p["seeds"][k])
                      if k in by_key][:6],
            "expanded": p["expanded"], "checked": p["checked"],
            "kept": len(p["kept"]), "removed": p["removed"],
            "removed_high": p["removed_high"], "relevance_min": p["threshold"],
            "scorer": p["scorer"], "embed": p["embed"]}


def rank_communities(index: dict, question: str, p: dict, limit: int = 3) -> list[dict]:
    """要約の質問で材料にするコミュニティ（質問から広げた語の重みの和、無ければ BM25 の順）。"""
    coms = [c for c in index["communities"] if c["summary"] and c["size"] >= 2]
    if not coms:
        return []
    if p["ppr"]:
        score = [sum(p["ppr"].get(k, 0.0) for k in c["entity_keys"]) for c in coms]
    else:
        score = BM25([tokenize(f"{c['title']} {c['summary']}") for c in coms]).scores(question)
    order = sorted(range(len(coms)), key=lambda i: (-score[i], i))
    return [coms[i] for i in order if score[i] > 0][:limit]

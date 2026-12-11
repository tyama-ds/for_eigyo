"""GraphRAG Zero（試作）: 取り込みと検索で LLM を一度も呼ばない GraphRAG。

起案書「GraphRAG Zero（LLM を使わずに作るナレッジグラフ検索）」の試作。LLM を呼ぶのは回答を書く 1 回だけで、
LLM が未設定なら関連の高い文を抜き出して答える（0 回）。部品は ragcore/zero.py。

取り込み（LLM 0 回）:
  1. チャンク分割と語の抽出（ragcore/terms.py。漢字・カタカナの連なりと英数字の型番）
  2. 文単位の共起の回数と NPMI で線の重みを決める（一般的な語どうしの線を弱める）
  3. 「A は B を〜する」の型から関係の種類を規則で推定する（拾えないときは共起のまま）
  4. コミュニティ検出（GraphRAG と同じラベル伝播法）
  5. 抜き出し型のコミュニティ要約（中心語を多く含む文を重なりを避けて数文）
  6. チャンクの埋め込み（埋め込みが設定されているときだけ）

質問（LLM 0 回 + 回答 1 回）:
  1. 質問の語をグラフで探し、Personalized PageRank で近い語まで広げる
  2. 全文（BM25）・グラフ・埋め込み（あれば）の順位を RRF でまとめ、段落の候補を選ぶ
  3. 段落ごとに「質問の語の含有率・広げた語の重み・字句の近さ」で点数を付け、基準未満は外す
     （LazyGraphRAG が LLM で行う関連の確認の代わり）
  4. 要約の質問（global）では、質問に近いコミュニティの抜き出し要約も材料にする
  5. 回答を LLM で 1 回だけ書く（LLM が無ければ抜き出し型の回答）
"""
from __future__ import annotations

import time
from collections import defaultdict

from ..llm import LLMError
from ..terms import extract_terms, find_terms
from ..textutil import BM25, rrf_fuse, tokenize, top_k_cosine
from ..zero import (RELEVANCE_WEIGHTS, contains, cooccurrence_graph, extractive_summary, norm,
                    personalized_pagerank, relation_label, relevance_score, sentences,
                    weighted_degree)
from .base import ANSWER_SYSTEM, Engine, EngineContext, build_chunks, chunk_citation
from .bm25 import bm25_for
from .graphrag import GraphRAGEngine, _norm_key, label_propagation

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
COMMUNITIES_IN_ANSWER = 3     # 要約の質問で材料にするコミュニティの数
EXTRACTIVE_SENTENCES = 4      # LLM なしの回答で並べる文の数

ZERO_ANSWER_PROMPT = """[TASK:zero_answer]
以下の資料を根拠に質問へ回答してください。根拠にした資料は文末に [S1] のように番号で、
テーマの要約を使ったときは [C1] のようにテーマの ID で示してください。

# テーマの要約（本文からの抜き出し）
{communities}

# 資料
{passages}

# 質問
{question}

# 回答
"""

# 質問時に作り直すと重いもの（隣接リスト・BM25）を、直前のインデックスの分だけ覚えておく
_cache: dict[int, tuple[dict, dict]] = {}


def _graph_of(index: dict) -> dict:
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
    out = {"adj": dict(adj), "by_key": by_key, "ent_bm25": ent_bm25}
    _cache.clear()
    _cache[id(index)] = (index, out)
    return out


class GraphRAGZeroEngine(Engine):
    id = "graphrag-zero"
    name = "GraphRAG Zero（組み込み・試作）"
    kind = "builtin"
    experimental = True
    description = (
        "取り込みと検索で LLM を一度も呼ばない GraphRAG。語の共起（NPMI で重み付け）・規則で推定した関係の種類・"
        "抜き出し型のコミュニティ要約を作り、質問時は段落の関連を LLM ではなく点数で確かめる。"
        "LLM は回答の 1 回だけ（未設定なら抜き出し型の回答）"
    )
    requires_chat = False
    requires_embed = False

    def info(self, cfg: dict) -> dict:
        out = super().info(cfg)
        out["zero"] = {"candidates": CANDIDATES, "relevance_min": RELEVANCE_MIN,
                       "keep_max": KEEP_MAX, "weights": dict(RELEVANCE_WEIGHTS)}
        return out

    # ------------------------------------------------------------ 関連の点数（派生エンジンが差し替える）
    def scorer(self) -> dict:
        """段落の関連の点数の付け方: {"score": 手がかり→点数, "threshold": 基準, "label": 画面の説明}。

        手がかり（feats）は coverage（質問の語の含有率）・graph（広げた語の重み）・lexical（字句の近さ）。
        GraphRAG-Zlearning は、ここを強い LLM の採点から学んだ重みに差し替える。
        """
        return {"score": lambda f: relevance_score(f["coverage"], f["graph"], f["lexical"]),
                "threshold": RELEVANCE_MIN, "label": "固定の重み"}

    def base_scorer(self) -> dict:
        """Zero の固定の重み（GraphRAG-Zlearning の学習で、教師に回す段落を選ぶときの基準）。"""
        return GraphRAGZeroEngine.scorer(self)

    # ------------------------------------------------------------ ingest
    def ingest(self, corpus: list[dict], ctx: EngineContext) -> dict:
        started = time.time()
        calls_before = ctx.llm.stats.get("chat_calls", 0)
        chunks = build_chunks(corpus)
        if not chunks:
            raise ValueError("コーパスが空です")

        # 1. 語の抽出と、文ごとの語の集合
        raw_entities: list[dict] = []
        sentence_sets: list[set[str]] = []
        records: list[tuple[str, str, dict[str, str]]] = []     # (チャンク id, 文, {key: 表記})
        for i, chunk in enumerate(chunks):
            if i % 20 == 0:
                ctx.progress(0.05 + 0.4 * i / len(chunks), f"語の抽出（LLM なし） {i + 1}/{len(chunks)}")
            data = extract_terms(chunk["text"], max_entities=TERMS_PER_CHUNK, max_relations=0)
            names = [e["name"] for e in data["entities"]]
            for e in data["entities"]:
                raw_entities.append(dict(e, chunk=chunk["id"]))
            for sent in sentences(chunk["text"]):
                low = sent.casefold()
                found = {_norm_key(n): n for n in names if contains(low, n)}
                # 長い語に含まれる短い語（「SkyEdge S-2」の中の「SkyEdge」）は、その文では数えない
                found = {k: n for k, n in found.items()
                         if not any(n != m and norm(n).casefold() in norm(m).casefold()
                                    for m in found.values())}
                sentence_sets.append(set(found))
                if found:
                    records.append((chunk["id"], sent, found))
        entities = GraphRAGEngine._merge_entities(raw_entities)
        if not entities:
            raise ValueError("語が1件も見つかりませんでした（本文に漢字・カタカナ・英数字の語がありません）")

        # 2. 共起グラフ（文単位・NPMI）
        ctx.progress(0.5, "共起グラフ（NPMI）")
        edges = {pair: e for pair, e in cooccurrence_graph(sentence_sets).items()
                 if pair[0] in entities and pair[1] in entities}

        # 3. 関係の種類（規則）と説明（両方を含む最も短い文）
        ctx.progress(0.6, "関係の種類の推定（規則）")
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
        ctx.progress(0.7, "コミュニティ検出")
        keys = sorted(entities)
        labels = label_propagation(keys, weights)
        groups: dict[int, list[str]] = defaultdict(list)
        for key in keys:
            groups[labels.get(key, -1)].append(key)

        # 5. 抜き出し型のコミュニティ要約
        ctx.progress(0.75, "抜き出し型のコミュニティ要約")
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
                GraphRAGEngine._auto_summary(com, entities)
            communities.append(com)

        # 6. 埋め込み（任意。チャンクだけ）
        chunk_vecs = None
        embed_calls = 0
        if ctx.embed_ok:
            try:
                ctx.progress(0.9, "埋め込み計算")
                chunk_vecs = ctx.llm.embed([c["text"][:2000] for c in chunks])
                embed_calls = 1
            except LLMError as e:
                ctx.log(f"埋め込みをスキップしました: {e}")

        llm_calls = ctx.llm.stats.get("chat_calls", 0) - calls_before
        seconds = round(time.time() - started, 2)
        ctx.log(f"構築: LLM 呼び出し {llm_calls} 回・{seconds} 秒（語 {len(entities)}・関係 {len(relations)}"
                f"（種類を推定 {labeled}）・コミュニティ {len(communities)}（抜き出し要約 {extractive}））")
        warnings = []
        if not relations:
            warnings.append("関係が1件もできませんでした（同じ文に一緒に出てくる語がありません）")
        ctx.progress(1.0, "完了")
        entity_list = [entities[k] for k in keys]
        return {
            "engine": self.id, "built_at": time.time(), "chunks": chunks,
            "entities": entity_list, "relations": relations, "communities": communities,
            "chunk_vecs": chunk_vecs, "warnings": warnings,
            "stats": {"extract_mode": "zero", "llm_calls": llm_calls, "embed_calls": embed_calls,
                      "seconds": seconds, "chunks": len(chunks), "sentences": len(sentence_sets),
                      "entities": len(entity_list), "relations": len(relations),
                      "labeled_relations": labeled, "communities": len(communities),
                      "extractive_summaries": extractive, "has_embeddings": chunk_vecs is not None},
        }

    # ------------------------------------------------------------ 検索
    @staticmethod
    def _seeds(index: dict, question: str, graph: dict) -> tuple[dict[str, float], set[str], str]:
        """質問の語 → ({key: 重み}, 質問にそのまま出てくる語の key, 選び方)。

        選び方: name（語の表記が質問に出てくる）/ bm25（出てこないので語と説明への BM25）/ none。
        """
        entities = index["entities"]
        qlow = norm(question).casefold()
        direct = {e["key"] for e in entities
                  if len(e["name"]) >= 2 and norm(e["name"]).casefold() in qlow}
        terms = [t for t in find_terms(question) if len(t) >= 2]
        direct |= {_norm_key(t) for t in terms if _norm_key(t) in graph["by_key"]}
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

    def _plan(self, index: dict, question: str, ctx: EngineContext, scorer: dict | None = None) -> dict:
        """検索から関連の確認まで（LLM は呼ばない）。

        戻り値の candidates は候補の段落ごとの手がかりと点数（GraphRAG-Zlearning の学習で使う）。
        """
        scorer = scorer or self.scorer()
        threshold = scorer["threshold"]
        graph = _graph_of(index)
        by_key = graph["by_key"]
        chunks = index["chunks"]
        position = {c["id"]: i for i, c in enumerate(chunks)}
        seeds, direct, how = self._seeds(index, question, graph)
        ppr = personalized_pagerank(graph["adj"], seeds) if seeds else {}

        # 段落ごとのグラフの点数（段落に出てくる語の PageRank の和）
        gscore: dict[int, float] = defaultdict(float)
        for key, w in ppr.items():
            for cid in (by_key[key].get("chunks") or []) if key in by_key else []:
                if cid in position:
                    gscore[position[cid]] += w
        bm = bm25_for(index).scores(question)
        rankings = [sorted(gscore, key=lambda i: (-gscore[i], i))[:CANDIDATES],
                    [i for i in sorted(range(len(chunks)), key=lambda i: (-bm[i], i)) if bm[i] > 0][:CANDIDATES]]
        cos: dict[int, float] = {}
        if index.get("chunk_vecs") and ctx.embed_ok:
            try:
                hits = top_k_cosine(ctx.query_vec(question), index["chunk_vecs"], k=CANDIDATES)
                cos = {i: s for i, s in hits if s > 0}
                rankings.append(list(cos))
            except LLMError as e:
                ctx.log(f"質問の埋め込みに失敗したため、埋め込みを使わずに探します: {e}")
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
        expanded = [by_key[k]["name"] for k in sorted(ppr, key=lambda k: (-ppr[k], k))
                    if k not in seeds and k in by_key][:EXPANDED_SHOWN]
        return {"seeds": seeds, "direct": direct, "how": how, "ppr": ppr, "expanded": expanded,
                "checked": len(checked), "candidates": checked, "kept": kept, "removed": len(removed),
                "threshold": threshold, "scorer": scorer["label"],
                # ほかの検索では上位（RRF で 6 位以内）だったが、点数が基準未満で外した段落
                "removed_high": sum(1 for c in removed if c["rank"] <= 6),
                "embed": bool(cos)}

    def retrieve(self, index: dict, question: str, ctx: EngineContext, k: int = 6,
                 *, detail: dict | None = None) -> list[tuple[str, float]]:
        """関連を確かめて残した段落（点数の順に最大 k 件）。LLM は呼ばない。"""
        plan = self._plan(index, question, ctx)
        if detail is not None:
            detail.update(self._plan_detail(index, plan))
        chunks = index["chunks"]
        return [(chunks[c["pos"]]["id"], c["score"]) for c in plan["kept"][:k]]

    @staticmethod
    def _plan_detail(index: dict, plan: dict) -> dict:
        by_key = {e["key"]: e for e in index["entities"]}
        return {"how": plan["how"],
                "seeds": [by_key[k]["name"] for k in sorted(plan["seeds"], key=lambda k: -plan["seeds"][k])
                          if k in by_key][:6],
                "expanded": plan["expanded"], "checked": plan["checked"],
                "kept": len(plan["kept"]), "removed": plan["removed"],
                "removed_high": plan["removed_high"], "relevance_min": plan["threshold"],
                "scorer": plan["scorer"], "embed": plan["embed"]}

    def _rank_communities(self, index: dict, question: str, plan: dict) -> list[dict]:
        """要約の質問で材料にするコミュニティ（質問から広げた語の重みの和、無ければ BM25 の順）。"""
        coms = [c for c in index["communities"] if c["summary"] and c["size"] >= 2]
        if not coms:
            return []
        if plan["ppr"]:
            score = [sum(plan["ppr"].get(k, 0.0) for k in c["entity_keys"]) for c in coms]
        else:
            score = BM25([tokenize(f"{c['title']} {c['summary']}") for c in coms]).scores(question)
        order = sorted(range(len(coms)), key=lambda i: (-score[i], i))
        return [coms[i] for i in order if score[i] > 0][:COMMUNITIES_IN_ANSWER]

    # ------------------------------------------------------------ query
    def query(self, index: dict, question: str, mode: str, ctx: EngineContext) -> dict:
        calls_before = ctx.llm.stats.get("chat_calls", 0)
        ctx.progress(0.1, "質問の語をグラフで広げる")
        plan = self._plan(index, question, ctx)
        if mode not in ("global", "local"):
            mode = "local" if plan["direct"] else "global"
        chunks = index["chunks"]
        passages = [chunks[c["pos"]] for c in plan["kept"]]
        coms = self._rank_communities(index, question, plan) if mode == "global" else []
        detail = self._plan_detail(index, plan)
        ctx.log(f"質問の語: {'・'.join(detail['seeds']) or 'なし'}（{plan['how']}）"
                f" → グラフで広げた語: {'・'.join(plan['expanded'][:5]) or 'なし'}")
        ctx.log(f"段落 {plan['checked']} 件の関連を点数で確認（{plan['scorer']}・基準 {plan['threshold']}・LLM 0 回）"
                f" → {len(passages)} 件を採用、{plan['removed']} 件を外した"
                f"（うちほかの検索では上位 {plan['removed_high']} 件）")

        ctx.progress(0.6, "回答生成")
        think = ""
        if ctx.chat_ok:
            com_lines = "\n".join(f"[{c['id']}] {c['title']}: {c['summary']}" for c in coms) or "（なし）"
            blocks = "\n\n".join(f"[S{i + 1}] （{c['doc_title']}）\n{c['text'][:1500]}"
                                 for i, c in enumerate(passages)) or "（なし）"
            answer, think = ctx.llm.chat(
                ZERO_ANSWER_PROMPT.format(communities=com_lines[:2500], passages=blocks[:9000],
                                          question=question),
                system=ANSWER_SYSTEM, temperature=0.0, want_think=True)
            mode_used = mode
        else:
            answer = self._extractive_answer(index, question, plan, passages, coms)
            mode_used = f"{mode}(LLM なし)"

        score_of = {chunks[c["pos"]]["id"]: c["score"] for c in plan["kept"]}
        citations = ([{"type": "community", "ref": c["id"], "title": c["title"],
                       "snippet": c["summary"][:200]} for c in coms]
                     + [chunk_citation(c, score_of[c["id"]]) for c in passages])
        detail.update(communities=len(coms), extract_mode="zero",
                      llm_calls=ctx.llm.stats.get("chat_calls", 0) - calls_before)
        return {"answer": answer, "think": think, "mode": mode_used, "citations": citations,
                "stats": detail}

    @staticmethod
    def _extractive_answer(index: dict, question: str, plan: dict, passages: list[dict],
                           coms: list[dict]) -> str:
        """LLM なしの回答: 残した段落から、質問の語と広げた語を多く含む文を出典付きで並べる。"""
        if not passages and not coms:
            return "関連する箇所が見つかりませんでした。"
        by_key = {e["key"]: e for e in index["entities"]}
        names = {k: by_key[k]["name"] for k in plan["ppr"] if k in by_key}
        weight = {k: plan["ppr"][k] + (1.0 if k in plan["seeds"] else 0.0) for k in names}
        qtok = set(tokenize(question))
        scored = []
        for i, chunk in enumerate(passages):
            for sent in sentences(chunk["text"]):
                low = sent.casefold()
                s = sum(w for k, w in weight.items() if contains(low, names[k]))
                s += 0.2 * len(qtok & set(tokenize(sent))) / max(1, len(qtok))
                if s > 0:
                    scored.append((s / (1 + len(sent) / 200), i, sent))
        scored.sort(key=lambda t: (-t[0], t[1]))
        lines = ["（LLM なし: 関連を確かめた段落から、質問に近い文を抜き出しています）", ""]
        for c in coms[:2]:
            lines.append(f"- テーマ [{c['id']}] {c['title']}: {c['summary'][:200]}")
        seen = set()
        for _, i, sent in scored:
            if len(seen) >= EXTRACTIVE_SENTENCES:
                break
            if sent in seen:
                continue
            seen.add(sent)
            lines.append(f"- {sent} [S{i + 1}]")
        if not seen and passages:
            lines.append(f"- {passages[0]['text'][:300]} [S1]")
        return "\n".join(lines)

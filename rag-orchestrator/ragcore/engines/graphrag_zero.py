"""GraphRAG Zero（試作）: 取り込みと検索で LLM を一度も呼ばない GraphRAG。

起案書「GraphRAG Zero（LLM を使わずに作るナレッジグラフ検索）」の試作。LLM を呼ぶのは回答を書く 1 回だけで、
LLM が未設定なら関連の高い文を抜き出して答える（0 回）。部品は ragcore/zero.py、グラフの作成と
段落の関連の手がかり・点数は ragcore/zerocore.py（Doc Vault と同じ内容。学習した重みを持ち運べるように）。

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

from .. import zerocore
from ..llm import LLMError
from ..zero import RELEVANCE_WEIGHTS, contains, sentences
from ..zerocore import CANDIDATES, KEEP_MAX, RELEVANCE_MIN, tokenize
from .base import ANSWER_SYSTEM, Engine, EngineContext, build_chunks, chunk_citation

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
        return zerocore.fixed_scorer()

    def base_scorer(self) -> dict:
        """Zero の固定の重み（GraphRAG-Zlearning の学習で、教師に回す段落を選ぶときの基準）。"""
        return GraphRAGZeroEngine.scorer(self)

    # ------------------------------------------------------------ ingest
    def ingest(self, corpus: list[dict], ctx: EngineContext) -> dict:
        started = time.time()
        calls_before = ctx.llm.stats.get("chat_calls", 0)
        chunks = build_chunks(corpus)
        index = zerocore.build(chunks, progress=ctx.progress)

        # 埋め込み（任意。チャンクだけ）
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
        st = index["stats"]
        ctx.log(f"構築: LLM 呼び出し {llm_calls} 回・{seconds} 秒（語 {st['entities']}・関係 {st['relations']}"
                f"（種類を推定 {st['labeled_relations']}）・コミュニティ {st['communities']}"
                f"（抜き出し要約 {st['extractive_summaries']}））")
        ctx.progress(1.0, "完了")
        st.update(llm_calls=llm_calls, embed_calls=embed_calls, seconds=seconds,
                  has_embeddings=chunk_vecs is not None)
        return dict(index, engine=self.id, built_at=time.time(), chunk_vecs=chunk_vecs)

    # ------------------------------------------------------------ 検索
    def _plan(self, index: dict, question: str, ctx: EngineContext, scorer: dict | None = None) -> dict:
        """検索から関連の確認まで（LLM は呼ばない。中身は zerocore.plan）。

        戻り値の candidates は候補の段落ごとの手がかりと点数（GraphRAG-Zlearning の学習で使う）。
        """
        qvec = None
        if index.get("chunk_vecs") and ctx.embed_ok:
            try:
                qvec = ctx.query_vec(question)
            except LLMError as e:
                ctx.log(f"質問の埋め込みに失敗したため、埋め込みを使わずに探します: {e}")
        return zerocore.plan(index, question, scorer or self.scorer(),
                             query_vec=qvec, chunk_vecs=index.get("chunk_vecs") if qvec else None)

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
        return zerocore.plan_detail(index, plan)

    def _rank_communities(self, index: dict, question: str, plan: dict) -> list[dict]:
        return zerocore.rank_communities(index, question, plan, COMMUNITIES_IN_ANSWER)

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

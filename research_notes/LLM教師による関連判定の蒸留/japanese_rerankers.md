# Small Japanese-capable rerankers (cross-encoders) and distilling them from LLM teacher labels on a local CPU setup

> Research note, 2026-12-09. **Access limits:** in this session, direct fetches of huggingface.co, secon.dev, arxiv.org, sbert.net, zenn.dev and socket.dev failed (DNS blocked by the session network policy). github.com worked. So figures from Hugging Face model cards, the hotchpotch blog and the Zenn article come from **search-engine summaries of those primary pages**, not from reading them in full. Where that matters, it is flagged. The JQaRA repository table and the sentence-transformers / huggingface-skills docs were read directly from GitHub.

## Q1. Which small rerankers handle Japanese well (size, license, JQaRA / JaCWIR / MIRACL scores, context length)?

### Takeaway
For Japanese, the Japanese-specific ModernBERT-based rerankers are far ahead of the multilingual ones:
- **Best accuracy:** cl-nagoya **ruri-v3-reranker-310m** (Apache-2.0, 8k context) scores JQaRA nDCG@10 **86.9**.
- **Best size/speed trade-off:** hotchpotch's **japanese-reranker v2** series (tiny / xsmall / small / base, built on ruri-v3 / ModernBERT-ja 30m–130m). **xsmall-v2** keeps JQaRA ≈ **0.74** with only 10 layers × hidden 256.
- **Multilingual models are weaker on Japanese:** bge-reranker-v2-m3 (568M) gets only ≈0.67 on JQaRA, and mMiniLM ≈0.56.
- **License trap:** jina-reranker-v2 is CC-BY-NC (non-commercial), so it is effectively unusable for in-house commercial use.

### Cited Findings

**JQaRA official leaderboard (test split; nDCG@10 is the main metric, MRR@10 for reference)**

Read directly from the GitHub README — [JQaRA](https://github.com/hotchpotch/JQaRA).

| Model | nDCG@10 | MRR@10 |
|---|---|---|
| japanese-reranker-cross-encoder-xsmall-v1 | 0.6136 | 0.8402 |
| japanese-reranker-cross-encoder-small-v1 | 0.6247 | 0.8599 |
| japanese-reranker-cross-encoder-base-v1 | 0.6711 | 0.8809 |
| japanese-reranker-cross-encoder-large-v1 | 0.7100 | 0.8983 |
| japanese-bge-reranker-v2-m3-v1 | 0.6918 | 0.8996 |
| bge-reranker-v2-m3 | 0.6730 | 0.8909 |
| shioriha-large-reranker | 0.5775 | 0.8300 |
| bge-reranker-base | 0.2445 | 0.4378 |
| bge-reranker-large | 0.4718 | 0.7108 |
| cross-encoder-mmarco-mMiniLMv2-L12-H384-v1 | 0.5588 | 0.8107 |
| ruri-reranker-small | 0.6453 | 0.8637 |
| ruri-reranker-base | 0.7429 | 0.9113 |
| ruri-reranker-large | 0.7712 | 0.9098 |

Baselines in the same table:
- BM25: 0.458
- Best dense model, ruri-large: 0.6287
- JaColBERTv2.5: 0.642
- japanese-splade-base-v1: 0.6441

Even the smallest cross-encoder (xsmall-v1, 0.6136) beats BM25 by a wide margin. The table does not yet include the v2 series or ruri-v3-reranker.

**hotchpotch japanese-reranker v2 series**

Source: summaries of the Hugging Face model cards — [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2), [tiny-v2 README](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2/blob/main/README.md), [base-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-base-v2).

| Model | Layers × hidden | JQaRA | JaCWIR | MIRACL | JSQuAD | avg | Speed (card's benchmark) |
|---|---|---|---|---|---|---|---|
| tiny-v2 | 3 × 256 | 0.6455 | 0.9287 | 0.7201 | 0.9608 | 0.8138 | GPU 2.1 s / MPS 82 s / CPU 702 s |
| xsmall-v2 | 10 × 256 | 0.7403 | 0.9409 | 0.8206 | 0.9776 | 0.8699 | GPU 6.5 s |
| small-v2 | — | 0.7633 | — | — | — | 0.8856 | GPU 15.2 s |
| base-v2 | — | — | — | — | — | 0.8930 | — |

Details from the cards and related pages:
- **Training data:** the main dataset is `hotchpotch/japanese-reranker-v2-hard-negatives`.
- **Usage:** works with sentence-transformers `CrossEncoder` and with transformers v4.48+.
- **CPU/ARM deployment:** ONNX and quantized versions are provided "for faster CPU / ARM use".
- **Speed benchmark conditions** (number of pairs, CPU model) were not available in the summaries.

Base models — two sources describe them differently:
- One summary lists ruri-v3-pt-30m (tiny / xsmall), ruri-v3-pt-70m (small) and ruri-v3-pt-130m (base).
- The cards' metadata lists sbintuitions/modernbert-ja-30m (xsmall-v2) and modernbert-ja-130m (base-v2).
- Sources: [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2), [base-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-base-v2).
- These likely don't conflict: ruri-v3-pt is a contrastively pre-trained version of ModernBERT-ja (see Inferences).

Release blog:
- The xsmall-v2 commit history links to the secon.dev post "とても小さく速く実用的な日本語リランカー japanese-reranker-tiny,xsmall v2 を公開" ("Releasing japanese-reranker-tiny and xsmall v2: very small, fast, practical Japanese rerankers"), dated 2025-05-08 — [commit](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2/commit/75e886280a58f62eea11a290cc22c92fcd0a0d19).
- The blog body itself could not be fetched.

**cl-nagoya ruri-v3-reranker-310m**

- **Size and architecture:** 315M parameters (236M excluding embeddings), ModernBERT-Ja base, max **8,192 tokens**, **Apache-2.0**, loadable with sentence-transformers `CrossEncoder` — [ruri-v3-reranker-310m HF](https://huggingface.co/cl-nagoya/ruri-v3-reranker-310m).
- **Scores:** JQaRA nDCG@10 **86.9**, JaCWIR MAP@10 **95.4**, MIRACL Recall@30 **97.3** — [HF card](https://huggingface.co/cl-nagoya/ruri-v3-reranker-310m); the same numbers appear in the Japanese NLP journal paper — [J-STAGE 自然言語処理 33(2)](https://www.jstage.jst.go.jp/article/jnlp/33/2/33_591/_pdf).
- **Author's announcement:** JQaRA rose from the previous SOTA of 77.1 (ruri-reranker-large) to 86.9 — [author on X](https://x.com/hpp_ricecake/status/1911801046311326033) (posted around April 2025).
- **Independent number:** the hotchpotch v2 cards' comparison table lists ruri-v3-reranker-310m at JQaRA 0.8688 / JaCWIR 0.9506 — [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2) (via search summary).

**cl-nagoya ruri-reranker v1 (small / base / large)**

- **Scores:**
  - Ruri-Reranker base (111M non-embedding params): JQaRA 74.3 / JaCWIR 93.5 / MIRACL 95.6.
  - Ruri-Reranker large (337M): JQaRA 77.1 / JaCWIR 94.1 / MIRACL 96.1.
  - Sources: [Ruri paper arXiv:2409.07737](https://arxiv.org/pdf/2409.07737), [ruri-reranker-base HF](https://huggingface.co/cl-nagoya/ruri-reranker-base).
- **Comparison values on the same card:**
  - bge-reranker-v2-m3 (568M / 303M non-embedding): JQaRA 67.3 / JaCWIR 93.4 / MIRACL 94.9.
  - japanese-bge-reranker-v2-m3-v1: 69.2 / 93.7 / 94.7.
  - Source: [ruri-reranker-base HF](https://huggingface.co/cl-nagoya/ruri-reranker-base).

**Multilingual models**

- **BAAI bge-reranker-v2-m3:** 568M parameters, Apache-2.0, XLM-RoBERTa (BGE-M3) base — [HF](https://huggingface.co/BAAI/bge-reranker-v2-m3), [mixpeek](https://mixpeek.com/models/bge-reranker-v2-m3.md).
- **jina-reranker-v2-base-multilingual:** 278M parameters, 100+ languages, **CC-BY-NC-4.0 (non-commercial)** — [Jina AI](https://jina.ai/models/jina-reranker-v2-base-multilingual/).
- **Qwen3-Reranker-0.6B:**
  - 0.6B parameters, 32k context, 100+ languages — [HF](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B), [Qwen3 Embedding paper](https://arxiv.org/pdf/2506.05176).
  - Apache-2.0 — [Kaggle](https://www.kaggle.com/models/qwen-lm/qwen-3-reranker).
  - It is a decoder (LLM) reranker that scores relevance from the yes/no token probability — [HF](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B).
- **gte-multilingual-reranker-base:** listed at 0.3B in the comparison table of the Qwen3-Reranker card — [HF](https://huggingface.co/Qwen/Qwen3-Reranker-0.6B). License not confirmed.
- **mxbai-rerank-base-v2:** 494M parameters, Qwen2 architecture, Apache-2.0 — [dev.co (aggregator)](https://dev.co/ai/llms/mxbai-rerank-base-v2). Not checked against the primary source.
- **mmarco-mMiniLMv2-L12-H384:** the multilingual MiniLM scores only 0.5588 on JQaRA — [JQaRA](https://github.com/hotchpotch/JQaRA).

### Inferences
- **For about 24 candidates on a CPU**, japanese-reranker-xsmall-v2 is the first choice:
  - JQaRA 0.74 ≈ ruri-reranker-base (0.743) and above japanese-reranker-cross-encoder-large-v1 (0.71).
  - It has only 10 layers × hidden 256.
- **Teacher and accuracy upper bound:** use ruri-v3-reranker-310m. It is also a strong candidate as the teacher when distilling from LLM labels in a two-stage setup.
- **Fine-tuning base:** prefer the hotchpotch v2 or ruri-v3 family (ModernBERT-ja), both with commercially usable licenses.
  - Bases on the multilingual XLM-R family (bge-m3) are large and weaker on Japanese.
  - **Caveat:** hotchpotch v2 is **assumed** to be Apache-2.0, as ruri-v3 is. Its license field was not confirmed in this research — check the model card.
- **ruri-v3-pt-30m vs ModernBERT-ja-30m:** the two descriptions most likely refer to the same lineage (ruri-v3-pt is contrastive pre-training on top of ModernBERT-ja). Not verified.
- **Excluded models:**
  - ms-marco-MiniLM-L-6-v2 (English): not suited to Japanese. No Japanese score found; the multilingual mMiniLM's 0.5588 suggests the English version would be even lower.
  - jina-v2: non-commercial license.
- **Qwen3-Reranker-0.6B:** a decoder model of about 0.6B parameters, so on CPU it is likely several times slower than xsmall-v2 (not measured).

### Gaps
- No primary source was found for Japanese benchmark scores (JQaRA / JaCWIR) of Qwen3-Reranker-0.6B, gte-multilingual-reranker-base, mxbai-rerank-v2 or jina-reranker-v2. They are not in the JQaRA repo table either.
- Parameter counts, licenses and per-benchmark scores for japanese-reranker-small-v2 / base-v2 were only partly available (Hugging Face could not be fetched).
- Hidden size, layer count and parameter count for the v1 cross-encoders (xsmall / small / base / large) were not available.
- Whether a newer Japanese reranker has appeared after mid-2025 (e.g. a ruri-v3-reranker smaller than 310m, or a hotchpotch v3) was not confirmed.

## Q2. CPU inference cost: latency for ~24 (question, paragraph) pairs, ONNX / quantization, memory

### Takeaway
There are almost no published numbers measuring a Japanese small reranker under exactly the "24 pairs on CPU" condition. The useful points are:
- **xsmall-v2 on a Ryzen 5 5600G:** the reranking step's p95 dropped from 7.98 s to 0.88 s. Most of that gain came from **tuning the batch size (32 → 2)**, not from ONNX conversion. ONNX alone gave only about 1.4× on model inference.
- **Model size matters by orders of magnitude** (tiny < xsmall < small).
- **Best approach:** measure on the target PC itself.

### Cited Findings
- **The Zenn measurement** (Hindsight's reranker = hotchpotch/japanese-reranker-xsmall-v2, Ryzen 5 5600G, no GPU) — [Zenn: Hindsight の reranker を GPU なし CPU で 9倍速くする](https://zenn.dev/valda68k/articles/hindsight-reranker-9x-cpu-ja) (body not fetched; via search summary):
  - Reranking-phase p95 went from 7.98 s to 0.88 s.
  - Lowering the batch size from 32 to 2 alone gave 7.98 s → 3.12 s.
  - ONNX conversion plus a tokenizer fix gave 3.12 s → 0.88 s.
  - ONNX alone gave about 1.4× on model inference.
  - The score interpretation (e.g. whether sigmoid is applied) must match the existing implementation.
- **Card speed figures (tiny-v2):** GPU 2.1 s / MPS 82 s / CPU 702 s. The workload size behind these is unknown — [tiny-v2 README](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2/blob/main/README.md).
- **Relative GPU speed:** xsmall-v2 6.5 s vs small-v2 15.2 s on the same GPU benchmark, about 2.3× — [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2).
- **ONNX / quantized files:** the v2 series ships ONNX and quantized models for CPU / ARM. No speed numbers are given for them — [tiny-v2 README](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2/blob/main/README.md).
- **ONNX Runtime INT8 PTQ elsewhere (not a reranker):** on MobileNetV2 / Raspberry Pi 4, 56.66 ms → 25.70 ms. Reference only, since it is a different kind of model — [Zenn INT8 PTQ](https://zenn.dev/ux_xu/articles/ort-int8-ptq-cnn).
- **Larger general-purpose reranker:** one general benchmark (environment unknown) reports rerank latency of about 527 ms for bge-reranker-v2-m3 and about 176 ms for bge-reranker-base — [aimultiple](https://aimultiple.com/rerankers).

### Inferences
- **24 pairs is a small, fixed workload.** The Zenn case suggests the dominant costs on CPU are:
  - padding waste from large batches (padding to the longest sequence in each batch);
  - thread contention;
  - tokenizer overhead.
- **Practical tuning order:**
  1. small batch sizes (1–4);
  2. `max_length` matched to paragraph length (e.g. 256–512);
  3. ONNX Runtime;
  4. INT8 dynamic quantization (re-check accuracy).
- **Expected latency (estimate, not measured):** with xsmall-v2, 24 pairs probably fit within a few hundred ms to 1 s on a typical office CPU. The Zenn p95 of 0.88 s includes the whole reranking phase with an unknown number of candidates, so it cannot be compared directly.
- **Memory (estimate):** the fp32 weights alone are roughly the parameter count × 4 bytes:
  - ~30M-class (xsmall): about 120 MB.
  - 310M (ruri-v3-reranker): about 1.2 GB.
  - 568M (bge-reranker-v2-m3): about 2.3 GB.
  - INT8 cuts these to about a quarter.
  - Calculation only; there is no source for the actual files.

### Gaps
- No direct measurements were found for CPU latency or memory on 24 pairs × ~300 tokens, ONNX INT8 accuracy loss, or actual file sizes.
- Zenn article details unavailable (body not fetched): candidate count, `max_length`, whether quantization was applied.
- No CPU measurements were found for Qwen3-Reranker-0.6B.

## Q3. How to fine-tune / distill a cross-encoder on LLM teacher grades (0–3)

### Takeaway
sentence-transformers v4+ (`CrossEncoderTrainer`) can handle every LLM-grade format directly.
- **Simplest:** normalize the 0–3 grades to 0 / ⅓ / ⅔ / 1 and train with **BinaryCrossEntropyLoss (soft labels)**, or regress to `teacher_score` with **MSELoss**.
- **Next step up:** use **MarginMSELoss** (score difference between a positive and a negative) or listwise losses on the ~24 candidates per question (**LambdaLoss / ListNet**).
- **Per a 2026 controlled study:** the **quality of hard negatives** matters as much as, or more than, the choice of loss.

### Cited Findings

**Losses and label formats** — [huggingface/skills losses_cross_encoder.md](https://github.com/huggingface/skills/blob/main/skills/train-sentence-transformers/references/losses_cross_encoder.md)

- **`BinaryCrossEntropyLoss`:**
  - Format `(query, passage, label)`; the label can be 0/1 **or a continuous score in [0, 1]**.
  - Graded labels such as 0.0 / 0.5 / 1.0 are allowed.
  - Listed as the default.
  - With hard negatives, set `pos_weight` = number of negatives per positive.
- **Distillation losses:**
  - `MSELoss` uses `(query, passage, teacher_score)` and regresses the student's score to the teacher's.
  - `MarginMSELoss` uses `(query, pos, neg, teacher(q,pos) − teacher(q,neg))` and is described as "often better than plain MSE".
  - Both require `activation_fn=nn.Identity()`.
- **Listwise losses:**
  - Format: one row per query, `(query, [docs], [scores])`.
  - `LambdaLoss` is called the "strongest default" (an nDCG surrogate). Other options: `ListNetLoss` (cross-entropy against the teacher distribution), `ListMLELoss`, `PListMLELoss`, `ADRMSELoss` (from Rank-DistiLLM).
  - `RankNetLoss` is pairwise and poor for lists longer than about 20.
- **Pitfall:** for every loss other than BCE / CE, use `CrossEncoder(..., num_labels=1, activation_fn=nn.Identity())`. With the default Sigmoid, one case saw eval nDCG drop from about 0.59 to about 0.14 while the training loss looked healthy.
- **LLM-distillation comparison:** on Rank-DistiLLM's LLM-distillation setup, RankNet beat ADRMSE by about 0.002 nDCG@10, and LambdaLoss beat both.

**Official training guide** — [sentence-transformers docs/cross_encoder/training_overview.md](https://github.com/UKPLab/sentence-transformers/blob/master/docs/cross_encoder/training_overview.md)

- Use `num_labels=1` for reranking, and load the model in fp32 for training.
- "CrossEncoder models overfit rather quickly": use an evaluator with `load_best_model_at_end` and `metric_for_best_model`.
- Hard negatives:
  - `mine_hard_negatives` (an embedding model plus `range_min` / `range_max` / margin / `max_score`) turns a dataset into labeled pairs or n-tuples.
  - Training only on strong hard negatives can hurt performance on easier tasks, so mix in random negatives.
- Evaluators: `CrossEncoderRerankingEvaluator` (query + positive + negative lists), `CrossEncoderCorrelationEvaluator` (pairs with scores), `CrossEncoderClassificationEvaluator`, `CrossEncoderNanoBEIREvaluator`.
- Example scale: 100,000 GooAQ pairs (1,000 held out for evaluation). NDCG@10 rose from 59.12 to 71.35. However, "Base" is the first-stage embedding ranking, not an untuned cross-encoder, so this is not the gain from fine-tuning alone.

**Research on losses**

- **Building Better Encoder-only Cross-Encoders** (arXiv:2603.03010, 2026), 162 training runs — [arXiv 2603.03010](https://arxiv.org/abs/2603.03010):
  - Pairwise **MarginMSE** and listwise **InfoNCE** consistently outperformed other objectives, including more complex **listwise LLM distillation**, on every backbone.
  - With the negative-sampling pool matched, even a simple pairwise Hinge loss matched listwise LLM distillation (and beat it out of domain).
- **Listwise KL distillation** (minimizing KL between score distributions) has been reported to beat margin-based losses — cited in [arXiv 2505.19274](https://arxiv.org/pdf/2505.19274) (in the cross-encoder → bi-encoder setting).
- **Format caveat:** when an LLM outputs only a ranking, standard distillation losses (which need scores) cannot be used as-is; the ranking must first be converted into scores — [dissertation, d-nb.info](https://d-nb.info/1414737696/34).
  - In this project, the LLM outputs 0–3 **grades**, so MSE / BCE / MarginMSE / listwise losses can all be used directly.

**hotchpotch v2 training**

- The training data is `hotchpotch/japanese-reranker-v2-hard-negatives` — [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2).
- The loss and whether teacher distillation was used could not be confirmed from the blog (not fetched).

### Inferences
- **Recommended recipe** (inferred from the sources):
  1. **Pick the base model.** Fine-tune from japanese-reranker-xsmall-v2 (or small-v2), not from a raw BERT. It is already a reranker, so it should need less data.
  2. **Build the data.** For each question, take the ~24 candidates the LLM graded 0–3 as a list. This naturally includes hard negatives: candidates the first-stage retrieval ranked highly but the LLM graded 0–1.
  3. **Choose the loss, step by step:**
     - (a) BCE with soft labels (grade / 3). Easy to implement and close to the existing BERT-regression tool.
     - (b) `LambdaLoss` or `ListNetLoss` on per-question lists of 24 candidates.
     - (c) `MarginMSELoss` on pairs of graded candidates.
     - Compare them on a held-out validation set by nDCG@10.
  4. **Mix in teacher scores.** Also score the same candidates with ruri-v3-reranker-310m, and blend those scores with the LLM grades for MSE / MarginMSE. This is two-stage distillation; it gives continuous scores that ease the coarseness of 0–3 grades.
- **Reusing the existing BERT-on-CSV tool:**
  - It effectively matches "pointwise MSE / regression" or "BCE with soft labels".
  - Feeding it CSV rows of (question, paragraph, grade) should be enough to train a cross-encoder, as long as the input is fed as a sentence pair.
  - Listwise / MarginMSE require the sentence-transformers `CrossEncoderTrainer`.
- **How many training pairs:** no primary source gives a minimum.
  - The official example uses 100k pairs.
  - Because cross-encoders overfit quickly, a domain-adaptation fine-tune starting from an already-trained reranker is probably realistic with **thousands to tens of thousands of pairs** (hundreds to ~1,000 questions × 24 candidates).
  - Always use early stopping on validation nDCG. (Inference, not verified.)

### Gaps
- No Japanese experiment was found that reports how accuracy depends on the number of LLM-grade training pairs.
- The hotchpotch blog's training details could not be obtained: loss, epochs, number of examples, whether a teacher model was used.
- No paper was found that directly compares BCE soft labels vs MSE vs MarginMSE with 0–3 graded LLM labels.

## Q4. Domain adaptation for rerankers without human labels (GPL, synthetic queries, continued training)

### Takeaway
GPL (Generative Pseudo Labeling) is a method for adapting **dense retrievers** to a domain:
- generate synthetic queries;
- mine hard negatives;
- distill the teacher cross-encoder's score differences into the retriever with MarginMSE.

It has an established track record for retrievers, but **no quantitative example of applying it to a reranker or to Japanese was found**. In this project, the LLM itself is the teacher, so the setup is effectively "GPL with the cross-encoder teacher replaced by an LLM". Synthetic questions can be generated by the LLM from in-house paragraphs.

### Cited Findings
- **GPL:** uses a cross-encoder as teacher and distills it into a dense retriever with MarginMSE on hard negatives. It is described as a strong unsupervised domain-adaptation method — [Remining Hard Negatives for GPL, arXiv 2501.14434](https://arxiv.org/html/2501.14434v1).
- **Survey:** a literature review on domain adaptation of multilingual semantic search exists — [arXiv 2402.02932](https://arxiv.org/pdf/2402.02932). Its contents were not reviewed in detail.
- **Synthetic data plus listwise distillation** was reported to improve dense retrieval — [arXiv 2505.19274](https://arxiv.org/pdf/2505.19274). This is a bi-encoder study; its applicability to rerankers is unverified.

### Inferences
- **Practical workflow** (inferred from the sources):
  1. Have the LLM generate 1–3 questions per paragraph from the in-house documents (synthetic queries).
  2. Use BM25 or the existing first-stage retrieval to get ~24 candidates.
  3. Have the LLM grade them 0–3.
  4. Train the reranker as in Q3 (optionally mixing in scores from ruri-v3-reranker-310m).
- **Mix in general-purpose data:** to avoid forgetting, mix in a small amount of the original data (e.g. a subset of `japanese-reranker-v2-hard-negatives`). This matches the official guide's warning that "hard negatives only can hurt performance on easy tasks" — [ST training overview](https://github.com/UKPLab/sentence-transformers/blob/master/docs/cross_encoder/training_overview.md).

### Gaps
- No quantitative gains were found for GPL applied to rerankers, or for Japanese / domain-specific data (the GPL paper's primary text could not be fetched).
- No Japanese-language report was found on domain adaptation of rerankers by continued training.

## Q5. Portability (model file sizes, moving fine-tuned weights between PCs)

### Takeaway
A fine-tuned cross-encoder can be shipped as a single folder:
- created with `CrossEncoder.save_pretrained()` / `model.save()`: config, tokenizer and safetensors weights;
- loaded on another PC from the local path with `CrossEncoder(path)`, working fully offline.

Size estimates: about 100–150 MB for an xsmall-class model in fp32, and about 1/4 of that after ONNX INT8 (estimated from parameter counts).

### Cited Findings
- **Loading:** the v2 series loads with sentence-transformers `CrossEncoder` and transformers ≥ 4.48 (ModernBERT support) — [xsmall-v2 HF](https://huggingface.co/hotchpotch/japanese-reranker-xsmall-v2).
- **Deployment format:** ONNX and quantized versions are distributed in the same repository — [tiny-v2 README](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2/blob/main/README.md).
- **Parameter counts:** ruri-v3-reranker-310m is 315M; bge-reranker-v2-m3 is 568M — [ruri-v3-reranker HF](https://huggingface.co/cl-nagoya/ruri-v3-reranker-310m), [ruri-reranker-base HF](https://huggingface.co/cl-nagoya/ruri-reranker-base).

### Inferences
- **Version requirements:** ModernBERT-based models (hotchpotch v2, ruri-v3) need transformers ≥ 4.48 at runtime. Pin library versions when moving between PCs.
- **ONNX after fine-tuning:** if you fine-tune, you must convert to ONNX and quantize yourself afterwards (e.g. with optimum). Validate the scores — including the sigmoid treatment the Zenn article mentions — on a small test set.
- **Shipping:**
  - The weights are derived from confidential data. Ship them via in-house storage, never the HF Hub.
  - Verify the copy with a hash (e.g. SHA-256).
  - Record the base model's license (Apache-2.0 for ruri-v3; hotchpotch v2 still needs checking) alongside the weights.

### Gaps
- Actual file sizes of each model (safetensors / ONNX / quantized ONNX) could not be confirmed (Hugging Face blocked).

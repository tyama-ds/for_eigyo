# 生徒モデルの大きさと LLM／大型教師からの蒸留（ランキング・リランキング・関連度判定を中心に）

調査日: 2026-12-10。
アクセス状況（調査の冒頭、当初の指示に従って一度だけ接続を確認した。その後、代替ホストやミラーを使った回避は行っていない）: arxiv.org・ar5iv・export.arxiv.org・alphaxiv・api.semanticscholar.org・aclanthology.org・openreview.net・proceedings.mlr.press・ojs.aaai.org・huggingface.co・dblp.org・distantreader.org は、このセッションのネットワーク設定で遮断されていた（curl はプロキシの 403、WebFetch は DNS 解決失敗）。github.com は接続できたが、対象リポジトリ（castorini/rank_llm、unicamp-dl/InRanker、hotchpotch 系など）の API／README 取得は「このセッションでは GitHub アクセスが有効でない」として拒否された。**本文中の数値はすべて WebSearch の検索結果要約（スニペット）から得たもので、原典 PDF・表を直接は確認できていない。** 特に「(snippet)」と付けたものは、検索ツールが原典の表を引用したと述べているものの、自分で表を見ていない。リンクは原典を指す。

## (1) 生徒の大きさと蒸留後の品質（スケーリング曲線）：リランカーでの実測

### Takeaway
同じ教師・同じ手順で生徒の大きさだけを変えた報告は少ないが、手に入るどの系列でも、小さい側では伸びが急で、中くらい（数千万〜数億パラメータ）で頭打ちになる。目安は、MS MARCO の英語 MiniLM 系で 6 層（約 22M）、LiT5-Distill で 770M。hotchpotch 日本語 v2 系では、tiny→xsmall の伸びが最も大きく、small→base はわずかしか伸びない。一方、分野外（ゼロショット・未知ドメイン）では、大きいほど効果がはっきり残る。

### Cited Findings
- **sentence-transformers の MS MARCO cross-encoder（v2、蒸留で学習した系列）**：TREC DL19 nDCG@10／MS MARCO dev MRR@10／V100 での docs/sec は次のとおり。TinyBERT-L-2-v2 が 69.84／32.56／9000。MiniLM-L-2-v2 が 71.01／34.85／4100、L-4-v2 が 73.04／37.70／2500、L-6-v2 が 74.30／39.01／1800、L-12-v2 が 74.31／39.02／960。L6→L12 では精度がほぼ同じで、速度は半分になる（snippet）— [SBERT MS MARCO Cross-Encoders](https://sbert.net/docs/pretrained-models/ce-msmarco.html); [HF model card ms-marco-MiniLM-L-6-v2](https://huggingface.co/cross-encoder/ms-marco-MiniLM-L-6-v2)
- **LiT5-Distill（RankGPT を教師にした listwise 蒸留、FiD 型 T5）**：SPLADE++ ED の上位 100 件を並べ替えたときの nDCG@10（DL19／DL20）は、base 220M が 0.748／0.749、large 770M が 0.772／0.763、XL 3B が 0.771／0.768。large と XL はほぼ同じで、770M で飽和している（snippet、原論文 Table 1）— [Tamber et al., "Scaling Down, LiTting Up" arXiv:2312.16098](https://arxiv.org/pdf/2312.16098)。別の評価（2025年）では base が DL19 72.46／DL20 67.91 と低く出ており、設定によって数値が変わる — [arXiv:2508.16757](https://arxiv.org/pdf/2508.16757)。RankZephyr を教師にした後継版は ECIR 2025 — [Tamber & Lin ECIR2025](https://cs.uwaterloo.ca/~jimmylin/publications/Tamber_Lin_ECIR2025.pdf)
- **RankGPT の permutation distillation（Sun et al., EMNLP 2023）**：§7.2 で、DeBERTa 生徒の大きさを 70M〜435M、学習クエリ数を 500〜10K の範囲で変え、蒸留と教師あり学習を比べている（Figure 4）。著者によると「データを増やすより、パラメータを増やすほうがランキング性能が上がる」。435M の生徒は、BEIR 平均で monoT5-3B を nDCG 1.67 上回った（平均 53.03）。Figure 4 の個々の数値は取得できなかった — [Sun et al. arXiv:2304.09542](https://arxiv.org/abs/2304.09542); [ACL Anthology 2023.emnlp-main.923](https://aclanthology.org/2023.emnlp-main.923)
- **InRanker（monoT5-3B 教師 → monoT5-60M／220M 生徒）**：教師の soft label（MS MARCO と、LLM が生成した合成クエリ）を使った 2 段階の蒸留で、教師より 50 倍・13 倍小さい 60M／220M の生徒がどちらも改善した。BEIR の値は図でしか示されておらず、数値は取得できていない — [Laitz et al. arXiv:2401.06910](https://arxiv.org/abs/2401.06910); [HF InRanker-base card](https://huggingface.co/unicamp-dl/InRanker-base)
- **"No Parameter Left Behind"（Rosa et al. 2022）**：MS MARCO で学習した MiniLM-L6（蒸留モデル）と monoT5-60M／220M／3B を BEIR の 18 データセットで比べた。大きくしても学習ドメイン内の改善は小さいが、未知ドメインでは大きく改善した。3B は 12/18 で SOTA だった。第三者の要約によると、BEIR 平均は monoT5-3B が 0.5321、monoT5-base が 0.4780。MS MARCO 上の MRR@10 は MiniLM 0.3901、monoT5-3B 0.3810 で MiniLM が上だが、FiQA では MiniLM が約 16 ポイント低い（いずれも二次情報、未確認）— [Rosa et al. arXiv:2206.02873](https://arxiv.org/abs/2206.02873); [alphaXiv overview](https://www.alphaxiv.org/overview/2206.02873)
- **RankT5（教師あり、蒸留ではない）**：MRR@10 は Base→Large→3B と大きいほど上がる。ゼロショット（FEVER／Climate-FEVER／SciFact の平均）は Base 約 0.516、Large 約 0.524、3B 約 0.551（snippet）。後続論文の表では、BEIR 平均が 220M で 49.7、3B で 52.5 — [Zhuang et al. arXiv:2210.10634](https://arxiv.org/pdf/2210.10634); [arXiv:2509.07485](https://arxiv.org/pdf/2509.07485)
- **hotchpotch japanese-reranker v2 系列**（JQaRA／JaCWIR／MIRACL／JSQuAD の平均）：
  - tiny-v2（3 層、hidden 256、backbone は ruri-v3-pt-30m）が 0.8138
  - xsmall-v2（10 層、hidden 256、同じく 30m）が 0.8699
  - small-v2（13 層、hidden 384、70m）が 0.8856
  - base-v2（19 層、hidden 512、130m）が 0.8930
  - HF collection 上のパラメータ数は 29.4M／36.8M／70.2M／約 0.1B
  - 個別スコアは、tiny が JQaRA 0.6455、JaCWIR 0.9287、MIRACL 0.7201、JSQuAD 0.9608。base が 0.7845、0.9603、0.8425、0.9845（snippet）

  出典: [HF japanese-reranker-tiny-v2](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2); [HF collection](https://huggingface.co/collections/hotchpotch/japanese-reranker)
- **cl-nagoya ruri-v3-reranker-310m**：パラメータ数は 315M（埋め込みを除くと 236M）。JQaRA nDCG@10 86.9、JaCWIR MAP@10 95.4、MIRACL Recall@30 97.3。hotchpotch とは指標が異なり、平均も示されていないので直接は比べられない。ただし JQaRA では hotchpotch base-v2 の 78.5 を大きく上回る（snippet）— [HF ruri-v3-reranker-310m](https://huggingface.co/cl-nagoya/ruri-v3-reranker-310m)
- **Rank-DistiLLM（Schlatt et al.）**：LLM のランキングを cross-encoder に蒸留した。hard negative の取り方と深いランキングを工夫すると、LLM と同等の効果を保ったまま最大 173 倍速く、24 倍メモリ効率がよくなる。listwise 損失は pairwise 損失より良くならなかった。生徒の大きさを変えた表は取得できなかった — [Schlatt et al. arXiv:2405.07920](https://arxiv.org/abs/2405.07920)
- **Hofstätter et al.（Margin-MSE、cross-architecture KD）**：BERT-cat 教師から TK、ColBERT、PreTT、BERT-dot の 4 種類の効率型アーキテクチャに蒸留し、どれも有意に改善した。ColBERT と PreTT は教師との差がほぼ無くなり、BERT-dot と TK も差が縮んだ。DistilBERT（6 層）版 ColBERT の MS MARCO dev MRR@10 は約 .375（BM25 は .194）。ただしこれは生徒の「大きさ」の系列ではなく「アーキテクチャ」の比較 — [arXiv:2010.02666](https://arxiv.org/abs/2010.02666); [HF colbert-distilbert-margin_mse-T2-msmarco](https://huggingface.co/sebastian-hofstaetter/colbert-distilbert-margin_mse-T2-msmarco/raw/main/README.md)

### Inferences
- どの系列も凹型の曲線になる。英語の MiniLM cross-encoder では L2→L4 で +2.0、L4→L6 で +1.3、L6→L12 で +0.01（DL19 nDCG@10）。hotchpotch v2 では tiny→xsmall で +0.056、xsmall→small で +0.016、small→base で +0.007。LiT5 では 220M→770M で +0.02、770M→3B で ±0。ドメイン内の再順位付けは、数千万パラメータ級の事前学習済み cross-encoder でほぼ飽和すると考えられる。
- hotchpotch の tiny と xsmall は同じ ruri-v3-pt-30m 系の backbone で、総パラメータの差は約 7M（29.4M と 36.8M）しかないのに、平均で 0.056 も差がある。総パラメータの多くは語彙の埋め込みが占めていると考えられ（推測。ruri-v3 の語彙サイズと hidden 256 からの概算で、未確認）、**埋め込みを除いた Transformer 層（深さ）の量**が効いている可能性が高い。「事前学習済みの（言語を知っている）パラメータの量が鍵」という仮説を、より正確に言い換える根拠になる。Turc et al. の「事前学習済みの生徒は幅より深さを活かす」という報告（後述）とも整合する。
- Rosa et al. と RankT5 の結果から、社内文書のような**分野外のデータ**では、ドメイン内の評価で見えるより大きいモデルの利点が残りやすいと考えられる。GraphRAG Zero の評価は、社内のテストセットで行う必要がある。
- 少数の線形重みや類義語辞書は、上の曲線の「事前学習済みパラメータ 0」の端にあたる。そこからは、tiny 級（数百万〜3000万）の事前学習済み cross-encoder に移るだけで最大の改善が得られると見込まれる（推測）。

### Gaps
- InRanker（60M／220M）、Rank-DistiLLM、RankGPT §7.2 の Figure 4 の具体的な数値は、arxiv と HF に接続できず取得できなかった。
- 同じ LLM 教師から 30M〜300M の日本語生徒を複数作って比べた学習曲線は見つからなかった。hotchpotch の公開値は、教師ラベルの作り方が同じかどうかを含めて、蒸留の条件が揃っているか確認できていない。
- ListT5、FIRST、RankZephyr の 7B 未満の系列、setwise、多言語 IR の蒸留論文については、今回の検索範囲（約 20 回）では大きさの系列を確認できなかった。

## (2) 教師と生徒の容量の差（capacity gap）

### Takeaway
教師を大きく・強くするほど生徒が良くなるのは、ある所までである。容量の差が大きすぎると、強い教師からの生徒のほうがかえって悪くなる（Mirzadeh 2020、Cho & Hariharan 2019、Zhang et al. ACL 2025、Busbridge et al. ICML 2025）。また生徒に十分な容量があっても、教師の予測を再現できる度合い（fidelity）は低いままになりやすい（Stanton 2021）。ただし、今回の LLM 教師 → 関連度ラベルの蒸留は「出力ラベルを学習データにする」形式で、logit を合わせる KD ではない。この形式では、RankGPT 蒸留のように生徒が教師を上回る例もある。

### Cited Findings
- Mirzadeh et al.「Improved Knowledge Distillation via Teacher Assistant」（AAAI-20）：パラメータが多く精度も高い教師から蒸留した生徒が、小さい教師から蒸留した生徒より悪くなる場合があることを実験で示した。対策として、中間の大きさのモデル（teacher assistant）を挟む TAKD を提案した。段数は 3 段程度まで増やすほど良く、1 段でも効果がある（二次要約）— [arXiv:1902.03393](https://arxiv.org/abs/1902.03393v2); [AAAI](https://ojs.aaai.org/index.php/AAAI/article/view/5963)
- Cho & Hariharan 2019「On the Efficacy of Knowledge Distillation」：生徒の容量が小さすぎて教師を真似できないと KD は失敗する。対策として教師の学習を早めに止める（early-stopped teacher）。原論文は今回取得できず、二次情報のみ — [Mirzadeh et al. 経由](https://ar5iv.labs.arxiv.org/html/1902.03393)
- Zhang et al.「Towards the Law of Capacity Gap in Distilling Language Models」（ACL 2025）：大きい教師ほど生徒が弱くなる「curse of capacity gap」を扱った。最適な教師の大きさは、生徒の大きさにほぼ比例して増える。当てはめた直線の傾きは α=2.498、切片は β=-11.498、R²=0.9957 で、**最適な教師は生徒の約 2.5 倍**という目安になる。3B 未満の言語モデル事前学習での結果 — [ACL Anthology 2025.acl-long.1097](https://aclanthology.org/2025.acl-long.1097); [arXiv:2311.07052](https://arxiv.org/abs/2311.07052v3)
- Busbridge et al.「Distillation Scaling Laws」（ICML 2025、Apple）：
  - 教師の交差エントロピーが低いほど生徒も良くなるが、それは capacity gap に達するまでで、その先では強い教師がかえって弱い生徒を生む（U 字型）。
  - capacity gap は単なる大きさの差ではなく、学習能力（仮説空間と最適化のしやすさ）の差である。
  - 生徒の交差エントロピーを、教師の大きさ・学習トークン数、生徒の大きさ、蒸留トークン数から予測する法則を、143M〜12.6B のモデルで当てはめた（誤差は約 1% 以内）。
  - 教師がすでにある場合や、生徒を何体も作る場合は、蒸留が教師あり学習を上回る。ただしそれは、生徒の大きさに応じて決まる計算量までに限られる。

  出典: [arXiv:2502.08606](https://arxiv.org/abs/2502.08606); [PMLR v267](https://proceedings.mlr.press/v267/busbridge25a.html); [Apple ML Research](https://machinelearning.apple.com/research/distillation-scaling-laws)
- Stanton et al.「Does Knowledge Distillation Really Work?」（NeurIPS 2021）：蒸留は汎化を改善するが、生徒の予測分布は教師と大きく違ったままになりやすい。**生徒が教師を完全に真似できる容量を持っていても**そうなる。原因は主に最適化の難しさにある。データを増やしても一致率は最高 85% 程度にとどまり、教師との一致を高めても生徒の精度が上がるとは限らない — [arXiv:2106.05945](https://arxiv.org/abs/2106.05945v2); [poster](https://izmailovpavel.github.io/files/gnosis/poster.pdf)
- ランキングで生徒が教師を上回った例：RankGPT（ChatGPT の順位）で蒸留した 435M の DeBERTa は BEIR 平均 53.03 で、MS MARCO で教師ありに学習した monoT5-3B を上回った — [arXiv:2304.09542](https://arxiv.org/abs/2304.09542)

### Inferences
- capacity gap の研究の多くは、logit や分布を合わせる KD や、言語モデルの事前学習を対象にしている。GraphRAG Zero は、LLM の 0〜3 の段階評価を擬似ラベルにする「hard/soft なラベル蒸留」なので、教師が大きすぎて悪化する現象はそのままは当てはまらない可能性がある。むしろ、教師ラベルのノイズや一貫性、生徒が表現できる関数の範囲のほうが効きそうだ（推測）。
- それでも Stanton の結果から、30M 級の生徒が LLM の判定を高い一致率で再現するとは期待しにくい。評価は「教師との一致率」ではなく、「人が付けた正解ラベル、または最終的な検索品質」で見るべきである。
- 生徒が非常に小さい場合（線形重みや辞書）と LLM 教師の差は桁違いに大きい。TAKD の考え方を借りて、「LLM → 中型の cross-encoder（例: ruri-v3-reranker-310m）→ tiny」の 2 段で蒸留する手が考えられる（推測、リランカーでの検証例は今回見つけていない）。

### Gaps
- ランキング・リランキングで、教師の大きさを変えて生徒の性能を測った系統的な研究（たとえば教師を 7B／70B／GPT-4 級で変え、生徒を固定する）は見つけられなかった。
- Cho & Hariharan の原文は取得できていない。

## (3) 事前学習済みの生徒と、ゼロから学習した生徒

### Takeaway
同じ大きさなら、事前学習済みの生徒のほうが蒸留ではるかに良くなる、というのは確立した結果である（Turc et al. 2019 の 24 サイズの実験）。小さいモデルほど事前学習の恩恵が大きく、「パラメータの数そのものより、事前学習済み（言語を知っている）パラメータの量が鍵」という仮説を強く支持する。

### Cited Findings
- Turc et al.「Well-Read Students Learn Better: On the Importance of Pre-training Compact Models」（2019）：
  - 4 つの NLP タスクと、24 サイズの Transformer 生徒（4M〜110M）で実験した。
  - 生徒を MLM で事前学習してから、タスク用に蒸留し、必要に応じて fine-tuning する「Pre-trained Distillation」が、より複雑な手法と同等かそれ以上の性能を出した。
  - Amazon Book Reviews の感情分類では、事前学習によって、許容できるモデル縮小率と速度向上が 3.1x/1.25x から 31x/16x に広がった。
  - 事前学習済みの生徒は、幅より深さをよく活かす。
  - 初版のタイトルは「The Impact of Student Initialization on Knowledge Distillation」

  出典: [arXiv:1908.08962](https://arxiv.org/abs/1908.08962v1); [ar5iv](https://ar5iv.labs.arxiv.org/html/1908.08962)
- RankGPT の蒸留と教師あり学習の比較：同じ DeBERTa-large を MS MARCO で直接教師あり学習したモデルは、ChatGPT のランキングから蒸留した生徒より大きく劣った。教師あり学習は大きさやデータ量に対して不安定で、著者は MS MARCO のラベルのノイズが原因だと見ている — [arXiv:2304.09542](https://arxiv.org/abs/2304.09542); [TR Labs review](https://medium.com/tr-labs-ml-engineering-blog/paper-review-are-llms-good-at-search-1d8724527132)
- 日本語リランカーでの事例：hotchpotch v2 は ruri-v3-pt（ModernBERT 系の日本語事前学習モデル、30m／70m／130m）を backbone にしている。tiny-v2（約 29M、3 層）でも平均 0.8138 に達する — [HF japanese-reranker-tiny-v2](https://huggingface.co/hotchpotch/japanese-reranker-tiny-v2)

### Inferences
- 線形重みや類義語辞書は、言語の知識を外部の固定資源（辞書）として持つか、まったく持たない生徒にあたる。Turc の結果から類推すると、同じ教師ラベル数でも、事前学習済みの 30M cross-encoder とは大きな差がつくと考えられる。
- 仮説の言い方は、「事前学習済みの Transformer 層の量（特に深さ）」とするとより正確になる。根拠は (1) の hotchpotch tiny と xsmall の比較と、Turc の「深さが効く」という報告。
- ゼロから学習した小さなモデルを使う理由は、推論コストが極めて小さい場合（CPU、ミリ秒単位）に限られるだろう。MiniLM-L2 や TinyBERT-L2 級の事前学習済みモデルでも、V100 で毎秒 4000〜9000 文書を処理できる（(1) 参照）。

### Gaps
- ランキング／リランキングで、同じ大きさの事前学習済みモデルとゼロから学習したモデルを、同じ LLM 教師で比べた直接の実験は見つからなかった。Turc の 24 サイズの実験の具体的な数値（表）も取得できていない。

## (4) 教師ラベルの必要数と生徒の大きさ（ラベル効率）

### Takeaway
LLM 教師のラベルで蒸留する場合、必要なラベル数は意外に少ない。ランキングでは約 1K クエリ（×20 候補）で monoT5-3B を超え、5 種類程度の大きさで比べた場合には、データを増やすより生徒を大きくするほうが効くと報告されている（RankGPT §7.2）。分類・推論でも、理由付きで蒸留した 770M の T5 が、データの 80% で 540B の PaLM を上回った（Distilling step-by-step）。生徒の大きさ別に「必要なラベル数」を示したきれいな曲線は、ランキングではまだ確認できていない。

### Cited Findings
- RankGPT（Sun et al. 2023）：教師ラベルは、MS MARCO から取った 10K クエリそれぞれについて BM25 の上位 20 件を ChatGPT に並べ替えさせたもの。10K の ChatGPT 生成データで学習した生徒は、400K の人手ラベルで学習した monoT5 を BEIR で上回った。学習クエリが 1K しかなくても、蒸留した DeBERTa はすでに monoT5-3B を上回る。大きさ 70M〜435M、データ 500〜10K の範囲では、パラメータを増やすほうがデータを増やすより効いた。Figure 4 の数値は未取得 — [arXiv:2304.09542](https://arxiv.org/abs/2304.09542); [ACL Anthology](https://aclanthology.org/2023.emnlp-main.923)
- Hsieh et al.「Distilling Step-by-Step!」（Findings of ACL 2023）：
  - 生徒は T5 の 220M／770M／11B。
  - 770M の T5 は、ANLI の学習データの 80% で、few-shot の PaLM 540B を上回った。同じモデルを普通に fine-tuning すると、データを 100% 使っても PaLM に届かなかった。
  - PaLM を上回った最小の生徒は、e-SNLI では 220M（2000 倍以上小さい）、ANLI と SVAMP では 770M、CQA では 11B。
  - Google の blog では、データ量の削減を ANLI 75%、CQA 25%、SVAMP 20% としている。ANLI の 75% と「80% のデータ」は、同じ結果を別の言い方で表したもので、別々の削減ではない点に注意（検索要約による解釈）。

  出典: [arXiv:2305.02301](https://arxiv.org/abs/2305.02301); [Google Research blog](https://research.google/blog/distilling-step-by-step-outperforming-larger-language-models-with-less-training-data-and-smaller-model-sizes/)
- Busbridge et al.：蒸留トークン数が生徒の性能を決める変数の一つになっている。教師がすでにある場合、蒸留が教師あり学習を上回るのは、生徒の大きさに応じて決まる計算量（≒ データ量）までに限られる — [arXiv:2502.08606](https://arxiv.org/abs/2502.08606)
- InRanker：追加のユーザークエリも人手ラベルも使わず、LLM が生成した合成クエリと教師の soft label で、60M／220M の生徒を改善した。必要なクエリ数の曲線は未取得 — [arXiv:2401.06910](https://arxiv.org/abs/2401.06910)
- Rank-DistiLLM：ラベル数そのものより、サンプルの取り方（hard negative、候補の深さ）が教師との差を埋める鍵だった — [arXiv:2405.07920](https://arxiv.org/abs/2405.07920)

### Inferences
- GraphRAG Zero への目安（推測）：事前学習済みの日本語 cross-encoder（30M〜130M）なら、クエリ 1K 前後 × 候補 20 件程度、つまり 2 万件ほどの LLM 段階評価で、実用的な精度の大半に届く可能性が高い。それ以上は、ラベルを増やすより生徒を 1 段大きくする（tiny→xsmall／small）ほうが効きやすい（RankGPT §7.2 の傾向から）。
- 一方、線形重み（自由度が数個〜数十）は少ないラベルで飽和し、それ以上ラベルを増やしても上限は低いままになるだろう。類義語辞書（数千項目）は、項目ごとに根拠が要るので、ラベル効率は悪いと予想される（推測、直接の文献なし）。
- 0〜3 の段階評価は、順位ラベルより情報量が多い。Hsieh 流に LLM の判定理由も保存しておけば、将来生成系の生徒を使うときに、ラベル効率を上げる余地が残る（推測）。

### Gaps
- 生徒の大きさごとに、必要な教師ラベル数（学習曲線）を数値で示したリランキングの論文は、本文が取得できず確認できなかった。RankGPT の Figure 4 がもっとも近い候補なので、原典で値を確認する必要がある。
- 0〜3 の段階評価（pointwise の graded label）を蒸留した場合の、データ量の曲線についての文献は見つからなかった。

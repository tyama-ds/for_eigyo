# LLM の関連判定を小さなランカー／スコアモデルへ蒸留する手法（調査ノート）

調査日: 2026-12-09。対象: GraphRAG Zero の段落関連判定（手作業の重み付き線形スコア、しきい値 0.30）を、LLM 教師（LazyGraphRAG 型の relevance test、0〜3 段階、1 回の呼び出しで 6 段落）で学習する生徒に置き換える構想。

**調査環境の制約（重要）**: このセッションでは arxiv.org と huggingface.co への直接アクセスが遮断されていた（DNS 解決不可）。そのため本文 PDF の表を直接読めず、数値は検索エンジンが返した論文ページの抜粋・要約から取っている。各論文の URL は一次資料（arXiv 等）を示すが、表の数値は報告書に使う前に原文での確認を推奨する。確認できなかった数値は「Gaps」に回した。

## 1. Pointwise / Pairwise / Listwise 蒸留の違いと、0〜3 段階・少数クエリでの向き不向き

### Takeaway
LLM ランキングの蒸留では、listwise 損失が pairwise 損失より明確に良いという証拠は弱く（Rank-DistiLLM v1 は「listwise は pairwise に対して利点なし」と報告）、効いたのはサンプリングとランキングの深さだった。pairwise 教師から pointwise 生徒への蒸留は、全ペアの約 2% で全ペア使用時と同等になる。線形/ロジスティックの生徒には、段階ラベルを確率（0〜1）に変換した pointwise BCE を基本に、同じクエリ内の段落ペアで pairwise（RankNet 型）損失を補助的に足す構成が、データ量・実装量の両面で現実的と考えられる（推論）。

### Cited Findings
- **Margin-MSE（Hofstätter et al., 2020/2021）**: 生徒に教師スコアの絶対値ではなく「関連段落と非関連段落のスコア差（マージン）」を合わせさせる損失。モデル構造ごとにスコアの尺度が大きく異なるため、マージンが教師と同じであれば生徒のスコア範囲は自由でよい、という考え方。教師は BERT-CAT 3 モデルのアンサンブル（スコア平均）。著者は他の蒸留損失と比べて Margin-MSE が最も有効と報告 — [arXiv:2010.02666](https://arxiv.org/abs/2010.02666)
- Margin-MSE の数値例（MS MARCO dev、書籍 "Pretrained Transformers for Text Ranking" が再掲した表）: DistilBERT-dot は蒸留なしで MRR@10 0.299、アンサンブル教師の Margin-MSE で 0.323。Recall@1k は 0.930 → 0.957 — [Lin, Nogueira, Yates, arXiv:2010.06467](https://arxiv.org/pdf/2010.06467)
- **RankGPT の蒸留（Sun et al., EMNLP 2023）**: ChatGPT が出した順位（permutation）を RankNet 型の pairwise 損失で小モデルへ蒸留。MS MARCO の学習クエリ 10K 件 × BM25 上位 20 候補を使用。440M（版によって 435M と表記）の DeBERTa 生徒が BEIR 平均 nDCG@10 53.03 で、教師あり monoT5（3B）を上回る（差は版により +1.53 / +1.67）。生徒は TREC と BEIR の両方で教師の ChatGPT も上回り、著者は ChatGPT の順位出力の不安定さが原因と説明 — [arXiv:2304.09542](https://arxiv.org/abs/2304.09542), [ACL Anthology 2023.emnlp-main.923](https://aclanthology.org/2023.emnlp-main.923), [Leiden リポジトリ版](https://scholarlypublications.universiteitleiden.nl/access/item%3A3677291/view)
- **Rank-DistiLLM（Schlatt et al., 2024; ECIR 2025）**: LLM が並べた段落リストからクロスエンコーダーを蒸留。第一段に BM25 と ColBERTv2 を使い、上位 100 件を対象にした。v1 の要旨は「LLM 蒸留では listwise 損失は pairwise 損失に対して利点がない」と述べ、改善はサンプリング手法とランキングの深さから来たとする。後の版は nDCG に動機づけられた listwise 損失 ADR-MSE（Approx Discounted Rank MSE: 実順位と近似順位の二乗誤差に対数割引をかけ、上位を重視）を提案。蒸留したクロスエンコーダーは LLM と同等の効果で、最大 173 倍速く、24 倍メモリ効率がよいと報告。データセットは Zenodo、コードは GitHub で公開 — [arXiv:2405.07920](https://arxiv.org/abs/2405.07920), [v1 HTML](https://arxiv.org/html/2405.07920v1)
- 2026 年の再現研究が Rank-DistiLLM の蒸留を再実装し、Margin-MSE 蒸留と統制条件で比較している（結論の詳細は未確認） — [arXiv:2603.03010](https://arxiv.org/pdf/2603.03010)
- **Pairwise Ranking Distillation（PRD, Wu et al., 2025）**: pairwise（PRP）教師のラベルで安価な pointwise 生徒を学習し、提供時の全ペア比較コストを避ける。教師ラベルを付けるペアを約 2% に減らしても全ペア使用と同等の性能。ランキングを考慮したサンプリングでも 2% 未満で最適性能に達する — [arXiv:2507.04820](https://arxiv.org/abs/2507.04820)
- **Instruction Distillation（Sun et al., 2023）**: 同じ LLM で、複雑な指示の pairwise 方式で並べた結果を、簡単な指示の pointwise 方式へ蒸留。効率は 10〜100 倍に向上し、素の pointwise 関連度生成より nDCG@10 が約 40% 改善（TREC ベンチマーク平均、Figure 1）。monoT5 などの教師あり手法を上回り、ゼロショットの最先端手法と同等 — [arXiv:2311.01555](https://arxiv.org/abs/2311.01555)

### Inferences
- 教師ラベルが 0〜3 の段階値（pointwise）で来る今回の構成では、ラベルの形が pointwise 損失と最も自然に合う。0〜3 を 0/0.33/0.67/1.0 などの目標確率に直し、ロジスティック回帰を BCE（soft target）で学習すれば、出力をそのまま「関連確率」として現行のしきい値運用（0.30）に置き換えられる。
- 「関連/非関連の判定（しきい値）」が目的なので、順位だけを合わせる pairwise/listwise 損失単独ではスコアの絶対値（しきい値の意味）が定まらない。Margin-MSE の「スコア範囲は自由」という性質は順位付けには利点だが、しきい値判定には欠点になる。pairwise 項を使うなら pointwise BCE と併用し、しきい値は検証データで決め直すのが安全。
- RankGPT 蒸留は 10K クエリ、Rank-DistiLLM は上位 100 件の深いランキングを使っている。社内システムでクエリが数百件規模なら、ニューラル生徒の listwise 学習はデータ不足になりやすい。一方、特徴量 3 個程度の線形モデルなら、パラメータ数が少ないので数百クエリ × 数段落の pointwise ラベルでも十分に推定できる見込みが高い（パラメータ数とサンプル数の一般論からの推論で、直接の実証は見つけていない）。
- PRD の「2% のペアで十分」という結果は、教師の呼び出し回数を抑える設計（全段落を判定させず、境界付近の段落を優先して判定させる）の根拠になる。

### Gaps
- ListNet / ListMLE / listwise KL を、段階ラベル（0〜3）かつ少数クエリの条件で pointwise BCE と比較した一次資料は見つけられなかった。
- RankNet・ListNet の原論文は今回確認していない（arXiv への直接アクセス不可）。
- Rank-DistiLLM の損失ごとの nDCG@10 の表、および 2026 年再現研究（arXiv:2603.03010）の結論は原文を読めず未確認。

## 2. LLM リランカー教師（RankGPT・RankVicuna・RankZephyr・FIRST・PRP・Setwise）と小モデルへの蒸留

### Takeaway
RankGPT（GPT-3.5/4 の listwise 順位）を出発点に、RankVicuna・RankZephyr は 7B のオープンモデルへ順位出力を蒸留し、TREC DL19/20 で nDCG@10 が 0.70〜0.74 台に達した。さらにクロスエンコーダー（数億パラメータ）への蒸留でも教師並みの効果が報告されている（RankGPT→DeBERTa 440M、Rank-DistiLLM）。ただし、どれもニューラルの生徒で、特徴量ベースの線形生徒へ蒸留した例ではない。

### Cited Findings
- **RankGPT**（Sun et al., EMNLP 2023）: ChatGPT/GPT-4 にスライディングウィンドウで候補リストの順位（permutation）を出力させる listwise プロンプト。蒸留結果は前節のとおり（440M 生徒が BEIR 平均 53.03 で monoT5-3B を上回る）。コード: github.com/sunnweiwei/RankGPT — [arXiv:2304.09542](https://arxiv.org/abs/2304.09542)
- **RankVicuna**（Pradeep et al., 2023）: GPT-3.5（RankGPT-3.5）を教師に、7B Vicuna へ listwise 順位出力を蒸留。教師と比べて DL20 では上回り、DL19 ではやや下回る — [arXiv:2309.15088](https://arxiv.org/abs/2309.15088)
- **RankZephyr**（Pradeep et al., 2023）: RankVicuna を大きく上回るオープンな listwise リランカー。BM25 上位 100 件の再順位付けで、最良構成は DL19 nDCG@10 0.7420 / DL20 0.7086（Table 7 の抜粋）。アブレーションで RankGPT-3.5 と RankGPT-4 を教師として比較 — [arXiv:2312.02724](https://arxiv.org/abs/2312.02724)
- **FIRST**（Reddy et al., 2024）: listwise リランカーが順位を全部生成せず、最初の 1 トークン（先頭の識別子）のロジットだけで並べる。著者は、大幅に少ない学習データで BEIR において RankZephyr を上回ると報告 — [arXiv:2406.15657](https://arxiv.org/abs/2406.15657)
- FIRST の再現研究（Chen et al., 2024; SIGIR 2025）: 言語モデル目的だけで学習した RankZephyr も先頭トークンのロジットだけで並べ替えられると報告。Table 2 の nDCG@10 には、DL19/DL20 で 0.7369/0.7370、0.7760/0.8140、RankVicuna 0.7302/0.7103 などの値がある（モデルと条件の対応は抜粋からは確定できない） — [arXiv:2411.05508](https://arxiv.org/abs/2411.05508), [ACM 版](https://dl.acm.org/doi/pdf/10.1145/3726302.3730287)
- **PRP: Pairwise Ranking Prompting**（Qin et al., 2023; NAACL Findings 2024）: 2 段落のどちらがより関連するかを LLM に問う方式。FLAN-UL2（20B）のスライディング 10 パスで DL19 nDCG@10 72.65、DL20 70.46。DL19 では GPT-4 系に次ぐ 2 位で、InstructGPT（175B）を 10% 以上上回る。初期順位（BM25）を逆順にすると DL19 は 64.84 に下がり、入力順に敏感。全ペア方式は O(n²)、ヒープソートは O(n log n)、スライディングは O(n) — [arXiv:2306.17563](https://arxiv.org/abs/2306.17563), [ACL Anthology](https://aclanthology.org/2024.findings-naacl.97/), [2025 年の比較研究](https://arxiv.org/html/2508.16757v1)
- **TWOLAR**（Baldelli et al., 2024）: LLM をリランカーとして使い、合成クエリ（文の切り出しや専用モデルで生成）に注釈を付けて小さなリランカーへ二段階で蒸留。TREC-DL と BEIR で、はるかに大きなモデルに匹敵すると報告 — [arXiv:2403.17759](https://arxiv.org/abs/2403.17759)
- **InRanker**（Laitz et al., 2024）: monoT5-3B を小さな monoT5（InRanker-small は 220M）へ、教師の soft label で二段階蒸留（既存の教師ありデータ → LLM が生成した合成クエリ）。soft label を使うので、二値ラベルを作るためのしきい値を決める必要がない — [arXiv:2401.06910](https://arxiv.org/abs/2401.06910), [モデルカード](https://huggingface.co/unicamp-dl/InRanker-base)
- Rank-DistiLLM は InRanker と TWOLAR を、「LLM から蒸留したクロスエンコーダーは人手ラベルで学習したものを上回るが、教師には届かない」という先行例として挙げ、自身はその差を埋めたと主張 — [arXiv:2405.07920](https://arxiv.org/abs/2405.07920)
- RankLLM（castorini）は RankVicuna・RankZephyr・FIRST などをまとめた Python パッケージ（2025 年の論文あり） — [arXiv:2505.19284](https://arxiv.org/abs/2505.19284)

### Inferences
- これらの研究の「生徒」は最小でも 2 億パラメータ級のニューラルモデルで、GPU 推論が前提になっている。GraphRAG Zero の「標準ライブラリだけで動く」要件を満たすのは、線形/ロジスティック生徒（特徴量 3 個＋α）だけ。クロスエンコーダーは別の実行環境（onnxruntime 等）を要する代替案という位置づけになる。
- 社内教師（0〜3 段階、6 段落ずつ）は形式としては pointwise〜小さな listwise の中間。RankGPT の知見（教師の順位出力は不安定で、生徒が教師を上回ることもある）から、同じ段落を別の組み合わせ・順序で 2 回判定させて平均するとラベルの雑音を減らせる可能性がある。
- 6 段落を 1 回で判定させる設計では、PRP の結果が示すとおり提示順の影響を受けうる。順序をシャッフルして判定させる運用が望ましい。

### Gaps
- RankGPT 蒸留で、生徒の規模・クエリ数を変えたときの学習曲線（何クエリで頭打ちになるか）は抜粋からは確認できなかった。
- Setwise プロンプティング（Zhuang et al., 2023, arXiv:2310.09497）の数値は検索で取得できなかった。
- FIRST の BEIR 上の具体的な nDCG@10 値と学習データ量は未確認。
- 日本語コーパスで LLM リランカーを蒸留した一次資料は今回の範囲では見つけていない。

## 3. Soft label・教師のトークン確率と hard label：どちらがよく伝わるか

### Takeaway
LLM が出す段階ラベルの各トークンの尤度を集めて「期待関連度」にすると、二値（Yes/No）よりランキング性能が上がる（Beyond Yes and No, NAACL 2024）。蒸留の分野でも InRanker・Margin-MSE・RankGPT 蒸留など、教師の連続スコアや順位を使う手法が主流で、soft label の利点は広く前提にされている。ただし、尤度から作ったスコアは順位付けには良くても、確率として較正（calibration）されている保証はない。

### Cited Findings
- **Beyond Yes and No**（Zhuang et al., Google, NAACL 2024）: pointwise LLM ランカーは通常 "Yes"/"No" の尤度だけを使う。そこに "Highly Relevant"・"Somewhat Relevant"・"Not Relevant" のような中間ラベルや 0〜4 の段階評価を加え、各ラベルの尤度を集約してランキングスコアにした。BEIR の 8 データセットでランキング性能が有意に向上。改善は「多くのサンプルで推定が精密になる」ことだけによるものではなく、1 つのラベルの対数尤度だけでも同程度の改善が得られた — [arXiv:2310.14122](https://arxiv.org/abs/2310.14122), [ACL Anthology 2024.naacl-short.31](https://aclanthology.org/2024.naacl-short.31)
- その追試・拡張（2026 年）: 許可したラベル集合で尤度を正規化して期待関連度を定義。「ランキング性能が高いことは、関連度の較正が良いことを必ずしも意味しない」と限界の節で述べる — [arXiv:2611.11480](https://arxiv.org/pdf/2611.11480)
- InRanker は教師（monoT5-3B）の soft logits で学習し、二値化のしきい値選びを避けた — [arXiv:2401.06910](https://arxiv.org/abs/2401.06910)
- Margin-MSE は教師スコアの差を連続値として伝える（hard label では表現できない「どれくらい差があるか」の情報） — [arXiv:2010.02666](https://arxiv.org/abs/2010.02666)
- Model compression / 知識蒸留の系譜: 生徒の損失は 2 つのモデルのロジットを合わせることと等価、という整理がある — [Bucilă et al. 2006 PDF](https://cs.cornell.edu/~caruana/compression.kdd06.pdf), [Wikipedia: Knowledge distillation](https://en.wikipedia.org/wiki/Knowledge_distillation)
- LURE-RAG（2026）は生成器 LLM の出力確率から各文書の「有用度（utility）」を計算し、それを LambdaMART の教師信号にしている（確率由来の連続ラベルを木モデルへ渡す例） — [arXiv:2601.19535](https://arxiv.org/pdf/2601.19535)

### Inferences
- 教師 API が対数確率（logprobs）を返すなら、"0"〜"3" の各トークン確率 p_k から期待値 E = Σ k·p_k / 3 を作り、ロジスティック回帰の soft target にするのが最も情報量が多い。返さない場合（Claude API など logprobs のないモデル）は、温度を上げた複数回判定の平均や、段落の並べ替えを変えた再判定の平均で近似できる。
- 生徒の出力を「関連確率」としてしきい値判定に使うなら、学習後に検証データでしきい値を選び直す（あるいは Platt scaling で較正し直す）工程を入れるべき。上の 2026 年の追試が示すとおり、尤度由来スコアの順位の良さは較正の良さを保証しない。

### Gaps
- 「同じ教師・同じ生徒で soft label と hard label を直接比べた」IR 分野の定量比較（例: hard 0〜3 での BCE と期待値 soft target の差）は一次資料で確認できなかった。
- Claude など、logprobs を返さない API での代替（自己申告の確信度、複数サンプル）の有効性を比べた研究は見つけていない。

## 4. LLM による関連判定の品質（人手との一致、プロンプト設計、バイアス）

### Takeaway
Bing の Thomas et al.（SIGIR 2024）は、プロンプトを丁寧に設計した GPT-4 が人手ラベラー並みに正確で、群衆作業者より良いことを示した（TREC Robust04 の二値化で Cohen's κ 約 0.64 と二次資料が引用）。ただし言い換えるだけで一致度が予測不能に変わる。UMBRELA はその公開再現で、TREC DL 2019〜2023 でシステム順位の相関が高い（Kendall τ > 0.87、別 LLM での追試）。一方、LLM は質問語が含まれるだけの非関連段落を関連と判定しやすい（Alaofi et al.）。これは「質問語の被覆率」を特徴量に持つ GraphRAG Zero にとって特に重要な弱点。

### Cited Findings
- **Thomas, Spielman, Craswell, Mitra（Microsoft/Bing; arXiv 2023, SIGIR 2024）**: 実際の検索者の丁寧なフィードバックを正解にして、それに一致する LLM とプロンプトを選んだ。LLM ラベラーは人手ラベラーと同等に正確で、最良システムや難しいクエリを見つける用途でも同等に役立つ。訓練の浅い群衆ラベラーが最も悪い。性能はプロンプトの要素によって変わるが、単純な言い換えでも予測できない形で変わる。社内版 GPT-4 を使用 — [arXiv:2309.10621](https://arxiv.org/abs/2309.10621), [Microsoft Research](https://www.microsoft.com/en-us/research/publication/large-language-models-can-accurately-predict-searcher-preferences/), [ACM DL](https://dl.acm.org/doi/pdf/10.1145/3626772.3657707)
- 同論文の TREC Robust04 実験: 主プロンプト "-DNA-" はトピックの description・narrative・aspects（局面）を含む。TREC 評価者に対する二値ラベルの Cohen's κ を、層化抽出した 3000 文書で測定。Robust では topicality（主題適合）と trustworthiness（信頼性）の両方を尋ねた。言い換えたプロンプト間の κ のばらつきを図示（Figure 4） — [arXiv:2309.10621v1](https://arxiv.org/pdf/2309.10621v1), [ACM DL](https://dl.acm.org/doi/pdf/10.1145/3626772.3657707)
- κ の値: 後続研究は「Thomas et al. は R04 で κ 0.64（二値）を達成」と引用し、別の二次資料は「タスクにより 0.20〜0.64」としている。いずれも二次引用で、原文の表では未確認 — [arXiv:2501.14296](https://arxiv.org/pdf/2501.14296), [arXiv:2604.04140](https://arxiv.org/html/2604.04140v1)
- **UMBRELA**（Upadhyay et al., Waterloo/castorini, 2024）: Thomas et al. の Bing 関連判定器の公開再現（元の研究はソフトウェアを公開していなかった）。GPT-4o とゼロショットの DNA プロンプトを使い、TREC DL 2019〜2023 で、LLM 判定から得たシステム順位が強い多段検索システムの順位と高い相関を示した。コード: github.com/castorini/umbrela — [arXiv:2406.06519](https://arxiv.org/abs/2406.06519)
- UMBRELA を他の LLM で追試した研究（2025）: 全データセットで Kendall τ が 0.8728 を上回り、人の専門評価者に近い一致と報告 — [arXiv:2507.09483](https://arxiv.org/abs/2507.09483)
- TREC 2024 RAG Track（NIST）では UMBRELA を使って、完全手作業と LLM を交えた評価を比較した。NIST 評価者は UMBRELA より厳しい関連基準を使っていた（LLM 判定は甘め） — [NIST 文書](https://tsapps.nist.gov/publication/get_pdf.cfm?pub_id=959054)
- **バイアス（Alaofi et al., 2024; ACM 誌版 "On the Use of LLMs for Relevance Labelling"）**: 多くの LLM が、明らかに非関連でも質問語を含む段落を関連と判定しやすい（偽陽性）。人手との一致度だけではこの失敗が見えないため、だまされやすさのテストを併用すべきと提案 — [arXiv:2501.17969](https://arxiv.org/abs/2501.17969), [ACM DL](https://dl.acm.org/doi/10.1145/3788872), [ADM+S 解説](https://www.admscentre.org.au/research-reveals-potential-bias-in-large-language-models-text-relevance-assessments/)
- 関連して、LLM 判定は非関連段落を過大評価しやすい（overrating）とする研究、および多言語・キーワード注入攻撃で LLM 判定が揺らぐとする研究（2026） — [arXiv:2602.17170](https://arxiv.org/html/2602.17170v3), [arXiv:2607.10080](https://arxiv.org/pdf/2607.10080)
- LLM リランカーは新しそうに見える段落を優遇する（recency bias）という報告 — [arXiv:2509.11353](https://arxiv.org/abs/2509.11353)
- 多段 LLM パイプラインが GPT-4o 単体より関連判定で良いとする報告（2025） — [arXiv:2501.14296](https://arxiv.org/pdf/2501.14296)
- **LazyGraphRAG の relevance test**（Microsoft Research ブログ, 2024 年 11 月、2025 年 6 月更新）: 軽量 LLM による文レベルの関連判定を、上位のテキストチャンクにランク順・コミュニティ単位の幅優先で適用。品質とコストは主に「relevance test の予算」1 つで調整し、100・500・1,500 回で評価。500 回・上位 LLM で全比較条件に勝ち、コストは C2 条件の約 4%。評価は AP ニュース 5,590 記事、合成クエリ 100 件 — [Microsoft Research Blog](https://www.microsoft.com/en-us/research/blog/lazygraphrag/)

### Inferences
- GraphRAG Zero の特徴量の 1 つは「質問語の被覆率」。Alaofi et al. のとおり LLM 教師が「質問語を含む＝関連」に偏るなら、生徒はその偏りを学習して被覆率の重みを過大にする恐れがある。対策として、(a) 質問語を含むが答えにならない段落を意図的に混ぜた検証セットを人手で少数作り、教師と生徒の両方をそこで確認する、(b) プロンプトに「語が一致するだけでは関連としない」旨を明記する、の 2 点が有効と考えられる。
- Thomas et al. の「言い換えでも一致度が予測不能に変わる」という結果から、プロンプトは一度固定したらバージョン管理し、変更時は少数の人手ラベル（数十〜100 段落程度）で κ を測り直す運用が望ましい。
- 0〜3 の 4 段階を学習に使う場合でも、品質確認は「2 以上を関連」とした二値の κ で行うと、Thomas et al. や後続研究の数値と比べやすい。
- UMBRELA の DNA プロンプト（description・narrative・aspects）は 0〜3 段階の公開プロンプトとして参考にでき、日本語へ翻訳して使う出発点になる（UMBRELA が 0〜3 段階であることは TREC DL の慣習からの推論で、今回の抜粋では確認していない）。

### Gaps
- Thomas et al. の κ の原表（プロンプト別・段階別）は原文を読めず、0.64 は二次資料の値。
- UMBRELA 自体の Cohen's κ（段階/二値）の数値は今回の検索では得られなかった。
- Clarke & Dietz などの「LLM は人手評価を置き換えられない」系の批判論文は今回の検索で取得できず、未確認。
- 日本語の関連判定で LLM と人手の一致度を測った研究は見つけていない。

## 5. 非ニューラル／特徴量ベースのモデルへの蒸留（Model compression、勾配ブースティング、ロジスティック回帰）と IR での利用

### Takeaway
「大きなモデルが付けた疑似ラベルで小さく速いモデルを学習する」こと自体は Bucilă, Caruana, Niculescu-Mizil（KDD 2006）の model compression が原型で、生徒の種類は問わない。IR では、LLM 由来の信号で LambdaMART（勾配ブースティング木）を学習する例（LURE-RAG, 2026）がある。一方、LLM の関連判定をロジスティック回帰などの線形モデルへ蒸留して効果を測った一次資料は見つからなかった。とはいえ、学習ランキング（LTR）は段階ラベルと手作り特徴量から LambdaMART 等を学習する確立した枠組みで、その「段階ラベル」を LLM に作らせるのは自然な拡張である。

### Cited Findings
- **Model compression（Bucilă, Caruana, Niculescu-Mizil, KDD 2006, pp. 535–541）**: 大きなアンサンブルの関数を、速くて小さなモデルで近似する。アンサンブルがラベルを付けた大量の疑似データで生徒を学習。疑似データは元の点を組み合わせて摂動させる MUNGE 法で作る（Naive Bayes の密度推定による生成は劣った）。生徒のニューラルネットは、アンサンブルと同等の性能で 1000 倍小さく速いと報告 — [論文 PDF](https://cs.cornell.edu/~caruana/compression.kdd06.pdf), [書誌](https://bibtex.github.io/KDD-2006-BucilaCN.html)
- **LURE-RAG（2026）**: 生成器 LLM の出力確率から文書ごとの有用度を計算し、それを教師に LambdaMART を学習する軽量リランカー。効率・拡張性・解釈しやすさから LambdaMART を選んだと説明 — [arXiv:2601.19535](https://arxiv.org/pdf/2601.19535)
- LambdaMART は LambdaRank の勾配と勾配ブースティング木を組み合わせたもの。XGBoost の LTR は既定の目的関数が rank:ndcg で、段階ラベルを使う — [XGBoost ドキュメント](https://xgboost.readthedocs.io/en/latest/tutorials/learning_to_rank.html)
- Elasticsearch の LTR は、段階ラベルの judgment list と特徴量から勾配ブースティングで順位モデルを学習する仕組みとして提供されている — [Elastic Search Labs](https://www.elastic.co/search-labs/blog/elasticsearch-learning-to-rank-introduction)
- 木モデルとニューラル LTR の効率・効果を比べた研究（2023） — [arXiv:2305.08680](https://arxiv.org/pdf/2305.08680)
- Thomas et al. は Bing で LLM ラベルを大規模に使っていることを背景にした研究（LLM ラベルの用途に評価とランカー学習が含まれるかは抜粋で未確認） — [arXiv:2309.10621](https://arxiv.org/abs/2309.10621)

### Inferences
- 今回の生徒（特徴量 3 個の線形/ロジスティック）にとって、蒸留は実質「LLM ラベルを使った LTR / 分類の重み推定」になる。必要なもの: (段落ごとの特徴量ベクトル, 教師ラベル 0〜3) の組。標準ライブラリだけで、勾配降下法によるロジスティック回帰（BCE、soft target 対応）を数十行で実装でき、重みとバイアスは JSON で持ち運べる。
- 線形モデルは容量が小さいので、教師の判断のうち「3 特徴量の線形結合で表せる部分」しか写せない。蒸留後の生徒と教師の一致度（κ、または AUC）が頭打ちになったら、それは特徴量の限界を示す。その場合は (a) 特徴量の交互作用項・対数変換の追加、(b) 小さな木モデル（深さ 2〜3 の決定木を数本。標準ライブラリでも実装可能で JSON に書き出せる）、(c) クロスエンコーダー、の順に容量を上げるのが妥当。
- Model compression の「教師が付けた疑似データを大量に作る」発想は、教師呼び出しの予算が限られる今回では逆向きに効く。線形生徒はパラメータが少ないので大量データは不要で、むしろ判定境界付近（現行スコアが 0.30 前後）の段落を優先して教師に判定させる能動学習的なサンプリング（PRD の少数ペアでの結果と同じ考え方）が効率的と考えられる。
- 線形生徒の評価は、ランキング指標（nDCG@10）と判定指標（しきい値での適合率・再現率、教師との κ）の両方で行い、現行の手作業の重みとの比較を基準線にする。

### Gaps
- LLM の関連判定をロジスティック回帰・線形モデルへ蒸留し、手作業の重みと比べた一次資料は見つからなかった。
- LLM ラベルで学習した LambdaMART と人手ラベルで学習したものを直接比べた研究（効果の差、必要ラベル数）は今回の検索では確認できなかった。
- 「LLMs for Information Retrieval: A Survey」（Zhu et al., arXiv:2308.07107）など総説の該当章は、arXiv へのアクセス不可のため確認していない。

# 小規模データでの特徴量ベース Learning-to-Rank／関連分類（純 Python 前提）：モデル選択・特徴量・しきい値・評価・コーパス間移植

調査日: 2026-12-09。調査環境の制約: arxiv.org / scikit-learn.org / proceedings.mlr.press / umass.edu はネットワークで遮断されていたため、BEIR・Yahoo! LTR Challenge 概要・Metzler & Croft の本文は直接読めていない（検索結果の要約と一次資料の書誌で代替）。Burges MSR-TR-2010-82 は PDF 本文、scikit-learn の calibration ドキュメントは GitHub 上の原稿（calibration.rst）、RankLib は公式 Wiki を直接確認した。

対象システム（前提）: 現行スコア = 0.45×質問語の含有率 + 0.35×PPR 重み（正規化）+ 0.20×BM25／埋め込み類似（正規化）、しきい値 0.30・最大 8 段落。教師 LLM の 0–3 段階評価を、質問数十〜数百 × 候補約 24 段落で集める。

---

## (a) データ量（質問 数十〜数百）に合うモデル／損失：ロジスティック回帰（ソフトラベル）、順序回帰、RankNet／ペアワイズロジスティック、LambdaMART、座標上昇法

### Takeaway
この規模では「少数の特徴量の線形モデル」を、ペアワイズロジスティック損失（RankNet 型、教師の段階差をソフトな目標確率として使える）または座標上昇法（nDCG を直接最大化、RankLib 方式）で学ぶのが最も現実的で、どちらも標準ライブラリだけで数十行で書ける。LambdaMART（木のブースティング）は大規模 Web 検索での実績は大きいが、学習データと異なる分布では木が不安定になるという報告があり、コーパス間で JSON の重みを持ち回る用途には不向き。

### Cited Findings
- RankNet の損失: 2 文書のスコア差をシグモイドで「i が j より上位である確率」 P_ij = 1/(1+e^{−σ(s_i−s_j)}) に写し、目標確率 P̄_ij との交差エントロピー C = −P̄ log P − (1−P̄) log(1−P) を最小化する。Burges は「目標確率は決定的でなくてよく、例えば複数の判定者にペアを見せて推定した P̄_ij でもよい」と明記している。つまり教師 LLM の段階差や揺らぎから作ったソフトな目標をそのまま使える — [Burges, MSR-TR-2010-82 (2010)](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)
- 同報告: スコアが同じでもラベルが違うペアのコストは log 2 になるので、モデルにはマージンが組み込まれている。誤順序のペアではコストが漸近的に線形、正しい順序では 0 に近づく（ヒンジ損失に近い性質）— [Burges 2010](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)
- LambdaRank: RankNet の勾配 λ_ij に、2 文書の順位を入れ替えたときの |ΔNDCG| を掛けると「とても良い結果になる」ことが実験で示されている。LambdaMART はこの λ を MART（勾配ブースティング木）で学ぶもの — [Burges 2010](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)
- LambdaMART のアンサンブルは 2010 年 Yahoo! Learning To Rank Challenge の Track 1 で優勝した — [Burges 2010](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)。Track 1 の評価指標は ERR だった — [Yahoo! LTR Challenge Overview, Chapelle & Chang, PMLR 14 (2011)](https://proceedings.mlr.press/v14/chapelle11a.html)（検索結果の要約による）
- 2 つのランカーの最適な線形結合: α·s1 + (1−α)·s2 で α を 0〜1 に動かしても、nDCG（どの IR 指標でも同じ）が変わる点は有限個しかない。その変化点を追えば、最適な α を効率よく厳密に求められる。最適性の保証はないが、「既存モデルのスコアを入力とした線形 LambdaRank を学習する方法も通常は同程度に良く、多モデルへの拡張も容易」— [Burges 2010 §7.1](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)
- RankLib の手法: MART, RankNet, RankBoost, AdaRank, Coordinate Ascent, LambdaMART, ListNet, Random Forests。Coordinate Ascent のパラメータは、ランダム再始動回数 `-r`（既定 5）、各次元の探索反復 `-i`（既定 25）、許容差 `-tolerance`（既定 0.001）、正則化 `-reg`（既定はなし）。学習時に最適化する指標 `-metric2t`（NDCG@k, ERR@k, MAP, P@k など。既定は ERR@10）は「リストワイズ手法（AdaRank, Coordinate Ascent, LambdaMART）にだけ効く」— [RankLib How to use (Lemur Project wiki)](https://sourceforge.net/p/lemur/wiki/RankLib%20How%20to%20use/)
- Metzler & Croft「Linear feature-based models for information retrieval」(Information Retrieval 10:257–274, 2007): スコアを特徴量の重み付き和とする線形モデル。単純な bag-of-words 特徴量だけでも当時の最先端の検索モデルを上回り、語の近接（proximity）特徴量を加えるとさらに良くなった。パラメータの推定には座標上昇法を使う（リストワイズの線形モデル）— [Springer 書誌](https://link.springer.com/doi/10.1007/s10791-006-9019-z)、[検索要約（Van Dang & Croft による言及を含む）](https://maroo.cs.umass.edu/pub/web/getpdf.php?id=594)。座標上昇法は局所探索なので大域最適は保証されない（同要約）
- 少数クエリでの学習データ設計: 一定の範囲までは「クエリを多く・1 クエリあたりの判定を浅く」した学習集合のほうが、「クエリを少なく・判定を深く」した集合より費用対効果が高い — [Yilmaz & Robertson, SIGIR 2009 (2 ページ論文)](https://ir.webis.de/anthology/2009.sigirconf_conference-2009.98)。BERT 再ランカーでは逆の傾向やほぼ同等という報告もある — [Iturra-Bocaz ら, ICTIR 2025 / arXiv 2506.23191](https://arxiv.org/html/2506.23191v1)、[Waterloo（Lin ら）](https://cs.uwaterloo.ca/~jimmylin/publications/978-3-030-72240-1_11.pdf)
- 特徴量のスケール: 木ベースのランキングモデルは特徴量のスケールに鈍感だが、ニューラル（＝勾配法で学ぶ微分可能な）ランキングモデルはスケールの違いや偏った分布に影響を受ける。特徴量変換（log1p など）で性能が大きく上がる — [Qin ら, ICLR 2021「Are Neural Rankers still Outperformed by GBDT?」](https://research.google/pubs/are-neural-rankers-still-outperformed-by-gradient-boosted-decision-trees/)、[Bendersky ら, SIGIR 2020「Feature Transformation for Neural Ranking Models」](https://research.google/pubs/pub49171/)

### Inferences
- 推奨構成（この規模・純 Python 向け）:
  1. **第一候補: 線形ペアワイズロジスティック（RankNet の線形版）+ L2 正則化。** 同じ質問内で教師の評価が異なる段落のペアを作る（24 候補なら最大 276 ペア/質問、100 質問で約 2 万ペア）。目標確率は P̄_ij = sigmoid(k·(g_i − g_j)) のように段階差から作るソフトラベルにでき、Burges が明示している拡張に当たる。ミニバッチなしの SGD やバッチ勾配でも、特徴量 10 個前後なら一瞬で終わる。|ΔNDCG| を重みに掛ければ LambdaRank 型（線形 LambdaRank）になる。
  2. **第二候補: 座標上昇法で nDCG@8 または「保持/除去の F_β」を直接最大化（RankLib 方式）。** 重みは非負・和 1 に正規化でき、現行の 0.45/0.35/0.20 形式の JSON と同じ形で出力できる。ランダム再始動（5 回程度）と許容差 0.001 は RankLib の既定値に倣えばよい。目的関数は微分可能でなくてよいので、しきい値も同時に探索できる。
  3. **補助: ソフトラベルのロジスティック回帰（point-wise）。** 目標を g/3 ∈ [0,1] にした交差エントロピー。出力がそのまま確率に近い形になるため、しきい値の解釈が楽になる。ただし質問ごとに難しさ（関連段落の数）が違うので、ランキング性能はペアワイズに劣りやすい（一般論）。
  4. **順序回帰（累積ロジット、0|1|2|3 に 3 本の切片）** は「教師の 0–3 をそのまま予測したい」「Cohen の κ で一致度を測りたい」場合に向く。重み + 3 つの切片なので JSON にも収まる。
- LambdaMART は、特徴量が 10 個前後・質問数が数十〜数百だと木が過学習しやすい（下の (e) のとおり分布外では不安定）。純 Python で実装するには回帰木の実装が必要になり、出力も「重み」ではなく木の集合になるので JSON での持ち回りや説明が難しい。費用に見合わない可能性が高い。
- 過学習対策: 特徴量の数を少なく保つ（10 以下）。L2 正則化か RankLib の `-reg` 相当。現行の重みを初期値または事前分布として使い（‖w − w_現行‖² で罰する）、データが少ないうちは現行から大きく離れないようにする。
- 正規化: 線形モデルは特徴量のスケールに敏感（GBDT とは違う）。質問内で min-max 正規化（LETOR の QueryLevelNorm と同じ考え方）するか、log1p で歪みを抑えること。

### Gaps
- 「何クエリあれば線形 LTR が飽和するか」を数値で示した研究は、本文を確認できなかった（Yilmaz & Robertson 2009 の具体的なクエリ数・判定深さは未確認）。
- Yahoo! LTR Challenge 概要論文にある線形ベースラインと木の差は、PDF を取得できず未確認。
- 順序回帰（累積ロジット）を LTR に使ったときの小規模データでの比較結果を示す一次資料は見つけられなかった。
- Liu『Learning to Rank for Information Retrieval』(2009/2011) の本文は確認できていない。

---

## (b) 語彙・グラフの関連度に効く追加特徴量（近接、IDF 重み付き被覆率、BM25 の変種、クエリ語の密度、否定、長さ正規化、PageRank/グラフ）

### Takeaway
古典的に最も裏付けがあるのは「質問語ペア間の最小距離（MinDist）」型の近接特徴量で、Span 型より一貫して効く。線形特徴量モデルに近接特徴量を足すと bag-of-words 単体より良くなる（Metzler & Croft）。それ以外の候補（IDF 重み付き被覆率、BM25 の飽和、長さ）は、LETOR のような標準特徴量セットの構成要素として広く使われている。

### Cited Findings
- Tao & Zhai (SIGIR 2007, pp.295–302) は 5 つの近接指標を比較した。Span 型（Span, MinCover）と距離集約型（MinDist, AveDist, MaxDist）で、KL ダイバージェンスと BM25 に加えて TREC 5 データセットで評価した。**MinDist（質問語ペア間の最小距離）が全データセットで最良**だった。大域的な Span 型は正規化しても改善しないか悪化した。改善は長い文書のコレクションで大きかった — [書誌 (SIGIR 2007, DOI 10.1145/1277741.1277794)](https://bibtex.github.io/SIGIR-2007-TaoZ.html)、[論文要約（二次資料）](https://liner.com/review/exploration-proximity-measures-in-information-retrieval)
- 後続研究（SIGIR 2008 の bigram 言語モデル）は、性能が良いという理由で Tao の MinDist を近接成分に採用した — [SIGIR 2008 論文](https://download.hrz.tu-darmstadt.de/pub/FB20/Dekanat/Publikationen/UKP/2008_-_SIGIR_-_Exploiting_Proximity_Feature_in_Bigram_Language_Model_for_Information_Retrieval.pdf)（検索結果の要約による）
- 線形特徴量モデルに近接特徴量（語の順序つき/順序なしの窓での一致）を加えると、bag-of-words だけのモデルを上回る — [Metzler & Croft 2007](https://link.springer.com/doi/10.1007/s10791-006-9019-z)
- LETOR の特徴量セットは MQ2007/MQ2008 で 46 次元、MSLR-WEB10K/30K で 136 次元。いずれも、本文・タイトルなどのフィールドごとの TF・IDF・BM25・言語モデル系の特徴量や、PageRank のようなリンク特徴量を含む — [LETOR 4.0](https://www.microsoft.com/en-us/research/project/letor-learning-rank-information-retrieval/letor-4-0/)、[Qin & Liu, arXiv:1306.2597](https://arxiv.org/pdf/1306.2597)（次元数は検索結果の要約による。特徴量の内訳は一般的な知識であり、本文で再確認していない）
- 特徴量の分布が偏っていると、勾配法で学ぶモデルでは log1p などの変換が大きく効く — [Qin ら ICLR 2021](https://research.google/pubs/are-neural-rankers-still-outperformed-by-gradient-boosted-decision-trees/)、[Bendersky ら SIGIR 2020](https://research.google/pubs/pub49171/)

### Inferences
- GraphRAG Zero 向けの特徴量候補（どれも段落と質問語の集合から標準ライブラリで計算できる。優先度順）:
  1. **IDF 重み付き被覆率** Σ_{t∈Q∩P} idf(t) / Σ_{t∈Q} idf(t)。現行の「質問語の含有率」は一般語と固有語を同じ重みで数えているため、置き換えまたは追加の候補として最有力。
  2. **MinDist 近接**: 段落内で、異なる質問語の出現位置の最小距離（文字または形態素単位）。Tao & Zhai に倣い exp(−MinDist/τ) や log(α + exp(−MinDist)) のように有界化する。日本語では形態素位置か文字位置で計算する。
  3. **同一文内の共起数**（質問語のペアが同じ文に入っている数）。近接の粗い代替として計算が安い。
  4. **BM25 の生値ではなく、質問内で正規化した値**（後述）と、k1 による飽和（tf/(tf+k1·…)）。段落長の正規化 b を 0〜0.75 で振ったものを別の特徴量にしてもよい。
  5. **段落長**（log 文字数）。短すぎる見出しだけの段落や、長すぎる段落を罰する。
  6. **グラフ特徴量**: 現行の PPR 重みに加え、「拡張語のうち段落に含まれる最大 PPR」と「PPR 合計」を分ける。展開ホップ数 1 と 2 を分けて数える。質問語由来の語と拡張語由来の語の比率。
  7. **位置**: 段落が文書内で何番目か、見出しとの一致（フィールド BM25 の代わり）。
  8. **否定の手がかり**（「〜ではない」「〜を除く」「対象外」）。研究の裏付けは見つけられなかったので、教師データで重みが 0 付近になるかを確認する実験的な特徴量とする。
- 特徴量を増やすほど、少数クエリでは過学習のリスクが上がる。10 個前後に抑え、グループ化した交差検証（(d) を参照）で 1 個ずつ足し引き（ablation）して残すかどうかを決めるのが安全。

### Gaps
- 日本語（形態素解析なし・文字 n-gram）での近接特徴量の効果を示す一次資料は見つけられなかった。
- 「否定の手がかり」を関連度特徴量に使って効果を示した IR の一次資料は見つけられなかった。
- PPR やエンティティリンクに基づくグラフ特徴量を LTR に入れたときの寄与を定量的に示した文献は、今回の調査範囲では確認できなかった（グラフ系 RAG の研究は別の担当範囲の可能性が高い）。

---

## (c) 保持/除去のしきい値の選び方と、スコアの確率への較正（Platt, isotonic）

### Takeaway
スコアを確率に較正してあれば、F1 を最大にするしきい値は「最適 F1 の半分」になる（Lipton ら 2014）。したがって「固定 0.30」より、教師データ上で F_β（再現率重視なら β>1）や「適合率 ≥ X の下で再現率を最大」を直接探索するほうが筋がよい。数百〜千件規模なら、較正は isotonic ではなく Platt（シグモイド）を使うべき。

### Cited Findings
- 出力がよく較正された条件付き確率なら、F1 を最大にする最適しきい値は最適 F1 値のちょうど半分になる。分類器がまったく情報を持たない場合は、全件を陽性とするのが最適 — [Lipton, Elkan & Naryanaswamy, ECML PKDD 2014「Optimal Thresholding of Classifiers to Maximize F1 Measure」](https://link.springer.com/10.1007/978-3-662-44851-9_15)、[arXiv:1402.1892](https://arxiv.org/pdf/1402.1892)、[PMC 版](https://pmc.ncbi.nlm.nih.gov/articles/PMC4442797)
- scikit-learn の較正ドキュメント（calibration.rst）:
  - 「較正器は、分類器の学習に使ったデータとは独立なデータで学習するのが理想」。学習データ上の出力を使うと較正器が偏る — [scikit-learn calibration.rst](https://raw.githubusercontent.com/scikit-learn/scikit-learn/main/doc/modules/calibration.rst)
  - sigmoid（Platt）は A, B の 2 パラメータを最尤推定する。「一般に、この方法はサンプル数が小さいときや、未較正のモデルが自信不足で高スコア側・低スコア側の誤差が似ているときに最も効果的」。不均衡な問題では等分散の仮定が崩れることがある — 同上
  - isotonic はより一般的な単調写像だが「特に小さいデータセットで過学習しやすい」。「十分なデータ（約 1000 サンプル超）があれば sigmoid と同等以上」 — 同上
  - isotonic は予測確率に同点を作るため AUC などのランキング指標が変わりうる。順位を厳密に保ちたいなら、狭義単調な sigmoid を使う — 同上
  - `CalibratedClassifierCV` の `ensemble=True`（既定）は分割ごとに分類器と較正器を作って平均し、`ensemble=False` は交差検証で「偏りのない」予測を作って較正器を 1 つだけ学習する — 同上

### Inferences
- 手順の提案:
  1. 学習したスコア s(q,p) を、**グループ化交差検証の外れ値予測（out-of-fold）** で集める。
  2. 教師の評価 ≥ 2（または ≥ 1。業務の定義に合わせて「有用」の境界を決める）を陽性として Platt 較正 p = 1/(1+exp(A·s+B)) を当てる。パラメータは 2 個だけなので JSON に入れて持ち回れる。データ数は 100 質問×24 ≈ 2400 件だが、質問ごとに相関があるので実効サンプル数はもっと少ない。isotonic は避けるのが無難。
  3. しきい値は、out-of-fold 予測の上で次のいずれかを探索する（候補点はスコアの実測値だけでよい）。
     - **F_β 最大化**: 「有用な段落を誤って除去する」害が大きいなら β = 2 など、再現率を重視する。
     - **制約つき最適化**: 「適合率 ≥ 0.6 の下で再現率を最大」、または逆に「除去した段落のうち有用だったものの割合 ≤ 5%」の下で除去数を最大にする（業務要件に直結しやすい）。
     - **コスト考慮**: 較正済み確率なら、誤除去コスト C_FN と誤保持コスト C_FP から p* = C_FP/(C_FP + C_FN) で決める（標準的な意思決定理論の帰結。今回の調査では一次資料を確認していない）。
  4. 「最大 8 段落」の上限は別の制約として残す（しきい値と top-k の併用）。質問ごとに関連段落の数が違うので、確率しきい値 + 上限のほうが固定 top-k より合理的。
- Lipton らの結果は、較正しても「しきい値 0.5」が F1 最適にはならないことを意味する。F1 が 0.6 程度なら最適しきい値は 0.3 前後になる。現行の 0.30 は、偶然この範囲にあるのかもしれない（推測）。
- 較正の写像（A, B）は単調なので、順位（nDCG）は変えない。コーパスを移したときは、順位付けの重みはそのまま使い、**A, B（＝しきい値）だけを移行先の少量データで再推定する**、という分担が取れる（(e) を参照）。

### Gaps
- 質問ごとにしきい値を変える（クエリ依存しきい値）手法、例えば「ランキングのどこで読むのをやめるか」の研究（Arampatzis ら）は、時間の都合で一次資料を確認できなかった。
- Platt (1999) の原論文や、Niculescu-Mizil & Caruana (2005) の比較は、scikit-learn ドキュメントの参照を通じてしか確認していない。

---

## (d) 評価方法：nDCG@k, recall@k, MRR、誤除去率、教師との一致（accuracy, κ, Kendall τ/Spearman）、質問単位でグループ化した交差検証、少数クエリでの有意差検定

### Takeaway
評価は「質問単位で分けた k-fold 交差検証」で行い、同じ質問の段落を学習側と評価側に分けてはならない。指標はランキング（nDCG@8 を段階評価のまま）と、保持/除去の判定（誤除去率・再現率・F_β）の 2 系統を併用する。現行の重みとの比較は、質問単位の対応ありの randomization 検定（または t 検定・bootstrap）で行い、Wilcoxon や符号検定は使わない。

### Cited Findings
- RankLib は `-kcv <k>` で k 分割交差検証ができ、`-tvs` で各分割の学習データの一部を検証用に取り分けられる。既定では分割が順番に切られるので、FeatureManager の `-shuffle` で先にシャッフルするよう勧めている。RankLib のデータ形式は質問 ID（qid）つきなので、分割は質問単位になる — [RankLib How to use](https://sourceforge.net/p/lemur/wiki/RankLib%20How%20to%20use/)
- RankLib の評価指標: NDCG@k, DCG@k, ERR@k, MAP, P@k, RR@k。`-gmax`（最大の関連度ラベル、既定 4）で ERR が変わる — [RankLib How to use](https://sourceforge.net/p/lemur/wiki/RankLib%20How%20to%20use/)
- 有意差検定: Smucker, Allan & Carterette (CIKM 2007) は TREC の ad hoc ランの MAP 差について、対応ありの t 検定、Wilcoxon 符号順位検定、符号検定、shifted bootstrap、randomization の 5 つを比べた。t・bootstrap・randomization はおおむね一致したが、Wilcoxon と符号検定は検出力が低く、誤検出も起こしうるので「平均の比較には使うのをやめるべき」とした。適用できる場合は randomization 検定を推奨 — [Smucker ら 2007 (PDF)](https://ciir-publications.cs.umass.edu/pub/web/getpdf.php?id=744)、[書誌](https://bibtex.github.io/CIKM-2007-SmuckerAC.html)
- 続編 (SIGIR 2009) は、トピック 50 件の TREC 実験では randomization・t・bootstrap の間に実用上の差はほとんどないとした — [Smucker ら 2009](https://uwaterloo.ca/data-systems-group/node/4913)、[PDF](https://ciir-publications.cs.umass.edu/pub/web/getpdf.php?id=885)。シミュレーションで第 I・II・III 種の過誤を調べた後続研究もある — [Urbano, Lima & Hanjalic, SIGIR 2019 / arXiv:1905.11096](https://arxiv.org/pdf/1905.11096v2.pdf)
- トピック数の設計: TREC の典型は約 50 トピックで、トピック数は予算や勘で決められがち。Sakai は、有意水準 α・検出力 1−β・検出したい最小の差と、過去のスコア行列から推定した分散からトピック数を決める方法を提案した。指標によって分散が大きく違うので、必要なトピック数も大きく違う — [Sakai, Information Retrieval Journal (2016)](https://link.springer.com/article/10.1007/s10791-015-9273-z)、[ICTIR 2016 チュートリアル](https://www.slideshare.net/slideshow/ictir2016tutorial-65845256/65845256)。2006–2015 年の SIGIR/TOIS 論文の多くは、有意差検定をしていないか p 値や検定統計量を報告していない（同資料群の要約）

### Inferences
- 推奨の評価セット（純 Python で全部書ける）:
  - **ランキング**: nDCG@8（利得は 2^g − 1 か g。教師の 0–3 をそのまま使う）、Recall@8（g ≥ 2 の段落のうち上位 8 件に入った割合）、MRR（最初の g ≥ 2 の順位）。
  - **保持/除去の判定**（しきい値 + 上限 8 を適用した後）: 
    - **誤除去率** = 除去された段落のうち g ≥ 2 だった割合（＝除去側の適合率の裏返し。業務上最重要）。
    - 有用段落の再現率（g ≥ 2 のうち保持されたもの）、保持側の適合率、F_β。
    - 質問ごとの「有用段落が 1 つも残らなかった質問の割合」（失敗の質問率）。
  - **教師との一致**: 4 段階の予測をするなら重み付き Cohen の κ（順序なので二次重み）。スコアと評価の相関は、質問ごとに Kendall τ_b（同順位が多いので b 版）を計算して平均する。全体をまとめて相関を取ると質問間の難易度差が混ざって過大評価になる。
- **交差検証**: 質問単位の 5 分割（質問数が 50 未満なら leave-one-query-out も可）。しきい値・正則化の強さ・較正パラメータは、各分割の学習側の中だけで決める（入れ子にする）。そうしないと楽観的な値になる。最終的に JSON に書き出すモデルは全データで学習し直す。
- **比較**: 「現行重み」対「学習重み」を、質問ごとの nDCG@8 の差について randomization 検定（片側か両側。1 万回の符号反転で十分）で検定する。質問数が数十だと検出力が低いので、効果量（平均差）と bootstrap の 95% 信頼区間を併記する。
- 教師 LLM 自体の判定のぶれ（同じペアを 2 回採点したときの一致度）を先に測り、学生モデルの κ がその上限を超えることはありえない、という目安にする（推論）。

### Gaps
- Järvelin & Kekäläinen (2002) の nDCG 原論文は今回本文を確認していない（定義は広く知られているが、引用は二次的）。
- 「LLM 教師と小型の学生モデルの一致度」を κ で報告した、検索の文脈の一次資料は今回の範囲で確認していない（別の担当の範囲の可能性）。
- 質問数 30〜100 程度で nDCG@k の差をどの程度検出できるかの具体的な数値（Sakai の方法による必要トピック数の例）は、本文を確認できず未記載。

---

## (e) 学習した重みのコーパス間の移植性（BEIR のゼロショットの知見、LTR のドメイン適応、少量データでの微調整、データ統合か重みの平均か）

### Takeaway
「学習データと違う分布」でもっとも頑健なのは単純なモデルで、BEIR では BM25 が強いベースラインであり続け、学習済みの密ベクトル検索はゼロショットでしばしば BM25 に負けた。Web 検索ランキングのドメイン適応（Gao ら 2009）でも、テスト分布が学習と大きく異なる場合は「背景モデルとドメイン内モデルの単純な補間」が最良で、ブースティング木は不安定だった。したがって「質問内で正規化した少数の特徴量 + 線形の重み + 移行先での補間・しきい値の再較正」が移植の方針として妥当。

### Cited Findings
- BEIR（Thakur ら、NeurIPS 2021 Datasets & Benchmarks。初版 17 データセット、後の版で 18）: 「BM25 は頑健なベースラインで、再ランキング型と late interaction 型のモデルが平均で最良のゼロショット性能を出すが、計算コストは高い」。密ベクトルや疎ベクトルの埋め込み手法は、BM25 のような従来の語彙モデルを大きく下回ることがある。全データセットで一貫して良い性能を出すのは難しい — [BEIR arXiv:2104.08663](https://arxiv.org/abs/2104.08663)、[NeurIPS 2021 ページ](https://neurips.cc/virtual/2021/poster/29903)（arxiv.org はこの環境で遮断されていたため、検索結果に出たアブストラクトの文言による）
- Gao, Wu, Burges, Svore ら (EMNLP 2009)「Model Adaptation via Model Interpolation and Boosting for Web Search Ranking」: ドメイン内モデルと背景モデルを補間する方法と、ブースティングによる誤差駆動学習を比べた。**補間は単純だが、テストデータが学習データと大きく異なる「開いた」テストセットすべてで最良**だった。ブースティング木は閉じたテストセットでは最良だったが、開いたテストセットでは木の不安定さのために大きく劣化した。正則化や浅い木で頑健にしようとしたが効果は限られた — [ACL Anthology D09-1053](https://aclanthology.org/D09-1053/)、[MSR ページ](https://www.microsoft.com/en-us/research/?p=157671)（検索結果の要約による）
- Yahoo! LTR Challenge には転移学習の Track 2（小さい Set 2 に大きい Set 1 を活用する）があり、YetiRank が優勝した。初期化した GBRT（大きいデータで学習したモデルから始める）の論文もある — [PMLR vol.14 目次](https://proceedings.mlr.press/v14)（検索結果の要約による。本文の数値は未確認）
- LETOR 3.0 では、報告されているすべてのアルゴリズムが「QueryLevelNorm」版（質問単位で正規化した特徴量）を使っており、利用者にも同じ版を使うよう勧めている — [LETOR 3.0](https://www.microsoft.com/en-us/research/project/letor-learning-rank-information-retrieval/letor-3-0/)、[LETOR 4.0](https://www.microsoft.com/en-us/research/project/letor-learning-rank-information-retrieval/letor-4-0/)
- 2 つのランカーの線形結合は、混合係数 α の 1 次元探索で厳密に最適化できる（Burges §7.1）— [Burges 2010](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/MSR-TR-2010-82.pdf)

### Inferences
- **質問内正規化は、移植性の前提条件。** BM25 の生値や PPR の生の重みはコーパスの大きさ・語彙・グラフの密度で尺度が変わる。質問内の min-max（または z-score、rank/percentile）にしておけば、重みの意味（「この質問の候補の中で相対的にどれだけ強いか」）がコーパスをまたいでも保たれる。LETOR が QueryLevelNorm を標準にしているのも同じ理由。ただし質問内 min-max には、「どの候補も弱い質問」でも最上位が 1 になるという副作用がある。保持/除去の判定には、正規化前の絶対量（例: 被覆率そのもの、IDF 重み付き被覆率）を少なくとも 1 つ残しておくのが望ましい（推論）。
- **JSON の構成案**: `{"version", "features": [名前, 正規化方法], "weights", "bias", "calibration": {"A","B"}, "threshold", "max_keep": 8, "trained_on": {コーパス ID, 質問数, 日付}, "cv_metrics": {...}}`。順位付けの重みと、しきい値・較正パラメータを分けて持つことで、移行先では後者だけを再推定できる。
- **移行先での適応（データ量別）**:
  - 移行先の教師データが 0 件: 重みをそのまま使う。質問内正規化しているので順位は概ね保たれるが、しきい値は保守的（誤除去が少ない側）に下げる。
  - 移行先に数十件: Gao らに倣い、**w = λ·w_元 + (1−λ)·w_移行先** の補間をする。λ は移行先データの交差検証で 1 次元探索する（Burges §7.1 の手法がそのまま使える）。または w_元 を事前分布にした L2 正則化（‖w − w_元‖²）で再学習する。
  - 複数のコーパスにデータがある: **学習データを統合し、コーパス ID で層別したグループ交差検証で評価**するほうが、コーパス別モデルの重みを平均するより一般に素直（推論）。コーパスごとの質問数に大きな差があるなら、質問単位の重みを付けて均す。線形モデルなら、コーパス別に学習した重みの平均と、統合学習の結果は似ることが多い（推論、一次資料未確認）。
- 木モデル（LambdaMART）は Gao らの結果から、分布が変わったときに崩れやすいと考えられる。移植したいなら線形を選ぶのが安全。
- 移植の評価: 「コーパス A で学習 → コーパス B で評価」を、B の中での交差検証（B の分布内での上限）と並べて報告すると、移植による損失の大きさが分かる（BEIR と同じ考え方）。

### Gaps
- BEIR の表の数値（例: どのデータセットで BM25 が密ベクトルに勝ったか）は、arxiv.org が遮断されていて確認できなかった。
- LTR の重み（特に線形の重み）をコーパス間で移したときの性能低下を定量的に測った、小規模データ向けの一次資料は見つけられなかった。
- Yahoo! LTR Challenge Track 2（転移学習）の具体的な改善幅と教訓は、本文を取得できず未確認。
- 「データ統合 vs 重みの平均（model soup 的なもの）」を線形ランカーで直接比べた研究は見つけられなかった。

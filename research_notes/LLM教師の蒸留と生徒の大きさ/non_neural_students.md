# LLM の判定を非ニューラル生徒（線形・ロジスティック・木・LTR）や静的な辞書へ蒸留した先行例

調査日: 2026-12-10。
**取得の制約**: このセッションでは arxiv.org、aclanthology.org、ncbi.nlm.nih.gov、machinelearning.apple.com、dropbox.tech、elastic.co、anlp.jp、sujitpal.blogspot.com、genai-ecommerce.github.io を開けなかった（名前解決できない）。本文を開けたのは github.com だけ。
そのため、多くの数値は **検索エンジンの要約から取ったもの** で、本文では確かめていない。該当する箇所には「(未検証: 検索要約)」と書いた。
迂回目的のミラー（ar5iv、alphaxiv、第三者の転載サイトなど）は使っていない。

前回の調査（`research_notes/LLM教師による関連判定の蒸留/`）で見つかったのは、LURE-RAG（2026、LLM 由来の有用度で LambdaMART を学習）と Bucilă ら 2006（model compression）だけだった。
今回は **「ほぼ空白」というのは言い過ぎ** という結論になった。LLM の判定で勾配ブースティング木（GBDT）や LambdaMART のランカーを学習する例は、2023〜2026 年に産業界で複数ある（Bing、Dropbox Dash、Apple App Store、Walmart、Elsevier の発表事例）。
一方で、**少数の手作り特徴量を持つ線形モデルに LLM の段階判定を蒸留し、教師にどこまで近づけたかを数値で示した一次資料は、今回も見つからなかった**。この空白は実在するとみてよい。

---

## 問1: LLM の関連判定（UMBRELA 型・RankGPT 型・疑似ラベル）で古典的な LTR（線形、RankSVM、LambdaMART、座標上昇法）を学習した論文・産業報告

### 要点
LLM の判定を大量に作り、それで本番のランカー（GBDT 系のことが多い）を学習する方式は、大手の検索で 2023 年ごろから実際に使われている。代表例は Bing、Dropbox Dash、Apple App Store、Walmart。
ただし、どの報告も「LLM のラベルを足したら本番指標が上がった」という形で、生徒が教師（LLM）にどこまで近づいたかは示していない。モデルの種類や特徴量の詳細も、公開範囲ではほとんど分からない。
線形・RankSVM・座標上昇法を生徒にした例は見つからなかった。

### 根拠
- **Bing / Microsoft（Thomas, Spielman, Craswell, Mitra, SIGIR 2024。プレプリントは 2023 年 9 月）**: 実際の検索者のフィードバックと最もよく一致するモデルとプロンプトを選び、それで大規模にラベルを付ける。高品質な「gold」ラベルで比べると、LLM のラベルは外部委託の作業者より正確で費用はわずかだった。さらに「これらのラベルで、目に見えて良いランカーを学習できた（train notably better rankers）」と書いている。Bing での大規模な関連ラベル付けの経験に基づく報告。ランカーの種類、ラベル数、改善幅は要約からは分からない (未検証: 検索要約) — [Microsoft Research 論文ページ](https://www.microsoft.com/en-us/research/publication/large-language-models-can-accurately-predict-searcher-preferences/)、[arXiv:2309.10621](https://arxiv.org/abs/2309.10621)
  - 同じ論文の注意点: LLM の性能はプロンプトの特徴で変わるだけでなく、単純な言い換えでも予測できない形で変わる (未検証: 検索要約) — [arXiv:2309.10621](https://arxiv.org/abs/2309.10621)
- **Dropbox Dash（2026-02-26 の技術ブログ）**: Dash のランキングモデルは「XGBoost などの機械学習で学習しており、手調整のルールではない」。少量の高品質な人手ラベルで LLM 判定器を較正し、その LLM が数十万〜数百万件のラベルを作る（人手の約 100 倍に増やす）。LLM は「より効率的なランキングモデルを教える」役で、クエリ時には呼ばない。判定は 1〜5 の段階で、人手との一致は平均二乗誤差で測る（完全一致で 0、最大の不一致で 16）。LLM の判定とユーザー行動が食い違う例（LLM が低く付けた文書をユーザーがクリックした等）を重点的に確認する。ランカーの改善幅は要約からは分からない (未検証: 検索要約) — [Dropbox tech blog](https://dropbox.tech/machine-learning/llm-human-labeling-improving-search-relevance-dropbox-dash)、[InfoQ 2026-03 の記事](https://www.infoq.com/news/2026/03/dropbox-scaling-human-judgement)
  - 同じチームの続報: 判定器のプロンプトを DSPy で最適化した記事がある（本文は未取得）— [Dropbox tech blog (DSPy)](https://dropbox.tech/machine-learning/optimizing-dropbox-dash-relevance-judge-with-dspy)
  - 二次資料のまとめには「ブログは『such as XGBoost』と書いているので、本番は別の GBDT 実装かもしれない」という注記がある (未検証)。
- **Apple App Store（Christakopoulou ら, arXiv:2602.23234, 2026 年 2 月）**: 人手の関連判定で 3B パラメータの LLM を微調整し、それで数百万件の「テキスト関連度」ラベルを作った。そのラベルで本番ランカーの学習データを補うと、行動上の関連度（クリック・ダウンロード）とテキスト上の関連度の両方でオフライン NDCG が上がり、パレート前線が外側へ動いた。全世界の A/B テストでは転換率が統計的に有意に +0.24% 上がり、効果は末尾クエリ（tail query）で最大だった。本番ランカーの種類（GBDT かどうか）は要約からは分からない (未検証: 検索要約) — [arXiv:2602.23234](https://arxiv.org/pdf/2602.23234)、[9to5Mac 2026-03-06](https://9to5mac.com/2026/03/06/apple-ran-a-test-on-the-app-store-to-see-if-ai-could-improve-search-result-rankings/)、[再現リポジトリの README](https://github.com/samiha-khan/search-relevance-judgments)
  - 検索要約の 1 つはこの論文を「Dropbox の論文」としていたが誤り。著者は Apple（Christakopoulou、Suchter ら）。
- **Apple 論文の小規模な再現（GitHub の個人プロジェクト。本文を確認済み）**: NFCorpus（BEIR。323 クエリ、3,633 文書、人手判定 12,334 件、段階は 0/1/2）で、**LightGBM の小さなリランカー** を学習した。特徴量は BM25 スコア、語の重なり、長さなどの字句特徴。判定器は Qwen2.5-1.5B-Instruct のゼロショット。
  - 人手判定 300 組との一致は Cohen の κ = 0.037、完全一致率 39.3% で、ほぼ偶然の水準。
  - 人手ラベルだけで学習した場合（A）と、LLM ラベルを足した場合（B）の NDCG@10 は次のとおり（評価対象は 55 クエリ）。

    | 区分 | A（人手のみ） | B（人手 + LLM） |
    |---|---|---|
    | 全体 | 0.4967 | 0.4684 |
    | 頭部クエリ | 0.5254 | 0.4911 |
    | 末尾クエリ | 0.4327 | 0.4178 |

    **弱い判定器のラベルを足すと、すべての区分で悪化した**。BM25 単独との比較は載っていない — [samiha-khan/search-relevance-judgments](https://github.com/samiha-khan/search-relevance-judgments)
- **Walmart（「Towards More Relevant Product Search Ranking Via Large Language Models: An Empirical Study」, arXiv:2409.17460, CIKM 2024 GenAIECommerce ワークショップ）**: 関連度を「内容の関連度」と「行動（エンゲージメント）の関連度」に分け、LLM で内容関連度の **ラベルと特徴量** を作る。特徴量の生成には、実行時の遅延のため小さいモデルを使う。LTR は Walmart.com の検索ログで学習し、損失は NDCG を最適化するリストワイズ型。LLM の出力にいくつかのシグモイド変換をかけて、関連度スコアを両極に寄せてからラベルにする。オンラインでは、内容関連度を上げてもエンゲージメントは落ちなかった（中立）。NDCG の改善幅とモデルの種類（GBDT かどうか）は要約からは分からない (未検証: 検索要約) — [arXiv:2409.17460](https://arxiv.org/abs/2409.17460)
- **Elsevier Health / Sujit Pal（PyData Global 2023 の発表とブログ）**: 未調整の検索エンジン（Elasticsearch）の結果を、LLM が作った判定で学習した LTR モデルで並べ替えた。「適合率（precision）がほぼ 20% 向上」した。比べたモデルは点単位の回帰、RankNet、LambdaRank、LambdaMART（XGBoost）。特徴量は、クエリ特徴（トークン数など）、文書特徴、クエリと文書の組の特徴（フィールドごとの語の頻度統計など）。スライドには 4 モデルのスコア 8.12 / 8.38 / 7.92 / 7.58 が並ぶが、指標名が書かれていない。ラベル数は不明 (未検証: 検索要約) — [PyData Global 2023 講演ページ](https://global2023.pydata.org/cfp/talk/ESEDTM)、[スライド](https://www.slideshare.net/sujitpal/building-learning-to-rank-ltr-search-reranking-models-using-large-language-models-llm)、[ブログ 2023-12-03](https://sujitpal.blogspot.com/2023/12/building-learning-to-rank-models-with.html)
  - **LLM の判定 → 手作り特徴量の LTR（線形の回帰を含む）→ 未調整の BM25 と比較、という本件にいちばん近い公開事例**。ただし小規模な実演で、査読は受けていない。
- **LURE-RAG（2026）**: 生成器 LLM の出力確率から文書ごとの有用度を計算し、それを教師にして LambdaMART を学習する軽量リランカー（前回の調査で確認済み）— [arXiv:2601.19535](https://arxiv.org/pdf/2601.19535)
- **Purpura ら（2022）「Learning to Rank from Relevance Judgments Distributions」**: 関連判定の「分布」（合成したものを含む）で LTR を学習する方法を、ニューラルと GBM の両方に適用した。いくつかのテストコレクションで LambdaMART などの強いベースラインを上回ったとされる。LLM のラベルではないが、**段階判定を確率分布（ソフトラベル）として木モデルに渡す** 前例 (未検証: 検索要約) — [arXiv:2202.06337](https://arxiv.org/pdf/2202.06337)
- 隣接する例（生徒がニューラルのもの）:
  - Walmart の EC 検索関連度の知識蒸留（WWW 2025 Companion）— [ACM DL](https://dl.acm.org/doi/10.1145/3701716.3715242)
  - EC の多タスクランキング: 人手の監査済みラベルで GPT-4o-mini を微調整し、1 億件超のクエリと商品の組にラベルを付けた。人手ラベルとの 3 クラス一致率は 89% (未検証: 検索要約) — [arXiv:2605.27704](https://arxiv.org/pdf/2605.27704)
  - Zepto の技術ブログ: LLM 教師のスコア分布を生徒が近似する — [Zepto blog](https://blog.zeptonow.com/building-a-lightning-fast-search-relevance-ranker-9319943a3880)
  - Alibaba の事前ランキング（Generative Pseudo-Labeling）— [arXiv:2602.20995](https://arxiv.org/html/2602.20995)
- **評価用として**: TREC DL の SynDL、穴埋め判定、UMBRELA 系などの研究は、LLM 判定を **評価** に使ったもので、LTR の学習データにはしていない。LLM 判定はシステムの順位をかなり保つが、絶対スコアは高めに出る（GPT-4 の判定では MAP で β=0.069、NDCG で β=0.207 高い）。「LLM 判定で LambdaMART を学習した」研究は、この検索では見つからなかった (未検証: 検索要約) — [SynDL](https://bhaskar-mitra.github.io/files/3701716.3715311.pdf)、[Towards Understanding Bias in Synthetic Data for Evaluation](https://arxiv.org/html/2506.10301v1)

### 推論
- 「LLM の判定 → GBDT や LambdaMART などの特徴量ベースのランカー」は、もはや空白ではない。Bing・Dropbox・Apple・Walmart が本番で使い、効果が出たと報告している。GraphRAG Zero の方式（強い LLM を教師に、クエリ時は特徴量モデルだけ）は、産業界の主流と同じ構図である。
- ただし産業界の例は、特徴量が数百、ラベルが数百万件の規模である。GraphRAG Zero（特徴量 3〜10、質問は数十〜数百）とは規模が数桁違うので、改善幅はそのまま当てはめられない。
- Dropbox の手順（少量の人手ラベルで LLM 判定器を較正し、人手との一致を確かめてから量産する）と、再現リポジトリの失敗（κ≈0 の判定器ではラベルを足すほど悪化）を合わせると、**「教師の判定が人手とどれだけ一致するかを先に確かめる」ことが成否を分ける** といえる。GraphRAG Zero でも、数十件程度の人手判定で LLM 教師の一致度を確認してから重みを学習すべきである。
- Walmart がシグモイドで LLM の出力を両極に寄せている点は、0〜3 の段階ラベルを損失にどう渡すか（ソフトラベル、閾値）を考えるときの参考になる。

### 空白
- 線形・ロジスティック回帰・RankSVM・座標上昇法を生徒にして LLM の関連判定を蒸留し、教師との一致率や nDCG の比を報告した査読付き論文は見つからなかった。Sujit Pal の実演は線形の回帰を含むが、数値の詳細を本文で確かめられていない。
- Apple・Walmart・Bing のランカーの種類と特徴量、LLM ラベルの件数と改善幅（オフライン NDCG の数値）は、arxiv.org などに届かず本文で確かめられなかった。
- 「LLM 判定で学習した生徒」と「LLM 判定器そのもの」の性能を同じテストで比べた（教師との差を示した）産業報告は見つからなかった。

---

## 問2: 一般の機械学習で、LLM のラベルや知識を小さい・線形・解釈しやすいモデルへ移した例と、教師との差

### 要点
LLM でラベルを付ける・データを作る・弱教師にする方式は確立している（Wang ら 2021、ZeroGen 2022、Language Models in the Loop 2022、Aug-imodels 2023）。
ただし生徒はたいてい小さいニューラル（RoBERTa、LSTM、DistilBERT）である。線形の生徒で目立つのは Aug-imodels で、これは LLM の **ラベル** ではなく、学習時だけ LLM の **埋め込みや語句の言い換え** を使う方式。
「線形の生徒が LLM 教師の何 % まで届くか」を体系的に示した資料は見つからなかった。

### 根拠
- **Wang, Liu, Xu, Zhu, Zeng（Microsoft）「Want To Reduce Labeling Cost? GPT-3 Can Help」（Findings of EMNLP 2021）**: GPT-3 をラベル付け役にすると、人手ラベルと同じ性能に達するまでの費用を 50〜96% 減らせた。平均で人手より 10 倍以上安く、同じ予算で多くのデータにラベルを付けられる。n-shot の 1 件あたりの費用は「トークン数 × 4×10⁻⁵ × (n+1)」（2021 年の料金）。GPT-3 の疑似ラベルと人手ラベルを組み合わせると、予算が限られる場合にさらに性能が上がった。生徒の詳細（線形が含まれるか）は要約からは分からない (未検証: 検索要約) — [ACL Anthology 2021.findings-emnlp.354](https://aclanthology.org/2021.findings-emnlp.354)、[Microsoft Research](https://www.microsoft.com/en-us/research/?p=772213)
- **ZeroGen（Ye ら, EMNLP 2022, pp. 11653–11669）**: 事前学習済み言語モデル（例: GPT2-XL）で人手なしにデータセットを作り、それで「小さなタスクモデル（例: LSTM）」を学習する。生徒のパラメータは教師より数桁少ない。対象は分類・質問応答・自然言語推論。数値は要約からは分からない (未検証: 検索要約) — [ACL Anthology 2022.emnlp-main.801](https://aclanthology.org/2022.emnlp-main.801)
- **Language Models in the Loop（Smith, Fries, Hancock, Bach。arXiv 2022 年 5 月、ACM/IMS Journal of Data Science）**: 専門家の知識を複数の自然言語プロンプトにし、それを「プロンプト型ラベル付け関数（PLF）」として Snorkel などの弱教師パイプラインに入れる。ラベルモデルが投票を集約して確率ラベルを作り、それで最終の分類器を学習する。WRENCH ベンチマークでは、ゼロショットより誤りが平均 19.5% 減った。手作りルールで学習した分類器と同等以上の精度になった。T0++ ではゼロショット比 39.5% の改善という二次資料の数字もある (未検証: 検索要約) — [JDS PDF](https://jds.acm.org/files/JDS_Issue2_Paper3.pdf)、[arXiv:2205.02318](https://arxiv.org/abs/2205.02318)
  - 後継の **Alfred（Yu & Bach, 2023）** は、プロンプト型の弱教師をプログラムとして組める最初のシステムとうたっている (未検証: 検索要約) — [arXiv:2305.18623](https://arxiv.org/pdf/2305.18623v1.pdf)
- **Aug-imodels（Singh, Askari, Caruana, Gao, Nature Communications 2023）**: LLM は **学習時だけ** 使い、推論時には使わない。そのため予測は透明で速く、LLM を推論時に呼ぶより 1000 倍以上速く、メモリも少ないとされる。
  - **Aug-Linear**（旧名 Aug-GAM）: n-gram ごとに LLM の埋め込みを使って係数を決める線形モデル。推論時は「n-gram ごとに係数が 1 つある普通の線形モデル」として読める。
  - **Aug-Tree**: LLM が生成した語句の言い換え（キーフレーズの拡張）を分割条件に使う決定木。
  - 複数のテキスト分類データで、どちらも拡張しない解釈可能モデルを上回った。Aug-Linear は、約 1 万分の 1 のパラメータで 6B の GPT-J を上回ることがある。データセットごとの数値は確かめられなかった (未検証: 検索要約)。
  - Cornell の Caruana は Bucilă ら 2006 の共著者でもある。
  - 出典: [Nature Communications PDF](https://www.nature.com/articles/s41467-023-43713-1.pdf)、[コード microsoft/aug-models](https://github.com/microsoft/aug-models)（README に数値はない。augdistill / auggam / augtree などのモジュールがある）
- **Logistic Regression makes small LLMs strong and explainable "tens-of-shot" classifiers（2024）**: 小さい LLM の埋め込みにロジスティック回帰を載せると、数十件程度のラベルで GPT-4 と同等以上になりうる。ただし生徒の入力は埋め込み (未検証: 検索要約) — [arXiv:2408.03414](https://arxiv.org/pdf/2408.03414)
- **TF-IDF + ロジスティック回帰と LLM の比較**:
  - 医学論文のラベル付けでは、LLM は TF-IDF のロジスティック回帰に近づくが、微調整したモデルには明らかに劣った (未検証: 検索要約) — [arXiv:2407.04466](https://arxiv.org/pdf/2407.04466)
  - LLM が生成した特徴量を進化させる手法では、ゼロショット LLM が最も正確だったのは、カテゴリの意味が自明な 1 タスクだけだった (未検証: 検索要約) — [arXiv:2610.03951](https://arxiv.org/html/2610.03951)
- **Bucilă, Caruana, Niculescu-Mizil（KDD 2006）**: 大きなアンサンブルがラベルを付けた大量の疑似データ（MUNGE 法で作る）で小さな生徒を学習する（前回の調査で確認済み）— [論文 PDF](https://cs.cornell.edu/~caruana/compression.kdd06.pdf)

### 推論
- 一般の機械学習では、「LLM でラベルを作り、安い生徒を学習し、推論時は LLM なし」が標準的な手法になっている。生徒が線形の場合は、Aug-imodels のように **LLM の知識を特徴量側（語句の埋め込み・言い換え）に入れる** のが効く、というのが最も強い証拠である。これは GraphRAG Zero の「LLM で同義語辞書を作る＋線形の重みを学ぶ」という 2 段構えと同じ発想だ。
- 線形の生徒と教師の差は、タスクが字句の手がかりで決まるかどうかに大きく左右される。カテゴリが自明なら差は小さく、意味の推論が要るなら大きい。段落の関連判定は後者に近いので、特徴量 3〜10 個の線形モデルが教師の順位をどこまで再現できるかは、**自前で測るしかない**。

### 空白
- Wang ら 2021、ZeroGen の数表（生徒の精度と教師のゼロショット精度の差）は、本文を取得できず確かめられなかった。
- 「LLM のラベル → ロジスティック回帰（特徴量 10 個程度）」で教師との一致率を示した例は見つからなかった。

---

## 問3: LLM の知識を静的な字句資源（同義語辞書、語の重み、クエリ拡張表、索引時の文書拡張）へ移した例

### 要点
「LLM（またはニューラルモデル）を索引時やオフラインで動かし、結果を辞書・展開語・語の重みとして保存し、クエリ時はモデルを使わない」方式には多くの前例がある。
- 文書拡張: doc2query、Doc2Query--、Doc2Query++。DeepImpact、TILDE、SPLADE も同じ系統。
- オフラインのクエリ拡張キャッシュ: Whatnot の事例。
- LLM による同義語辞書の生成: Elastic のデモ、言語処理学会 2024 の EC 研究、特許シソーラス。

ただし、辞書の効果を関連判定で測り、LLM をクエリ時に使う方式と比べた資料は少ない。

### 根拠
- **Doc2Query--（Gospodinov, MacAvaney, Macdonald, ECIR 2023, pp. 414–422）**: 文書ごとに生成したクエリのうち、関連度モデルで「元の文書との関連が最も低いもの」を捨ててから索引に足す。生成されたクエリには存在しない内容（幻覚）が混じり、検索に役立たないため。MS MARCO で Doc2Query の検索効果を最大 16% 上げ、クエリの平均実行時間を 23% 短くし、索引を 33% 小さくした。16% がどの指標かは要約からは分からない。コード、索引、絞り込みのスコアは公開されている (未検証: 検索要約) — [ECIR 2023 (Webis IR Anthology)](https://ir.webis.de/anthology/2023.ecir_conference-20232.31)、[Glasgow eprints](https://eprints.gla.ac.uk/287683)
- **Doc2Query++（arXiv:2510.09557, 2025 年後半）**: LLM が話題を網羅するキーワードを選び、BM25 で索引する前に文書へ付け足す。クエリ時に LLM は不要。BEIR の一部での平均 nDCG@10 は 0.35314。語の重みは学習せず、BM25 の語頻度による重み付けをそのまま使う (未検証: 検索要約) — [arXiv:2510.09557](https://arxiv.org/html/2510.09557)
- **BEIR（NeurIPS 2021）**: docT5query の文書拡張は関連キーワードを文書に足し、BEIR で強かった。語の重みを学習する DeepCT や SPARTA は振るわなかった (未検証: 検索要約) — [BEIR 論文 PDF](https://datasets-benchmarks-proceedings.neurips.cc/paper/2021/file/65b9eea6e1cc6bb9f0cd2a47751a186f-Paper-round2.pdf)
- **Whatnot（EC。技術ブログの二次まとめ）**: LLM によるクエリの誤り訂正と拡張をバッチで実行し、結果をキャッシュに保存して本番の検索が参照する。クエリごとのモデル遅延を避けるための設計で、クエリの傾向が比較的安定しているから成り立つと述べている (未検証: ZenML による二次まとめ) — [ZenML LLMOps Database](https://www.zenml.io/llmops-database/enhancing-e-commerce-search-with-gpt-based-query-expansion)
- **eBay（2019、LLM 以前）**: セッション内のクエリの組、在庫、分類体系からオフラインで同義語の書き換え辞書を作り、分類器で候補を絞ってから実行時に引く。オフライン辞書方式の参照アーキテクチャ — [SIGIR eCom 2019](https://sigir-ecom.github.io/ecom2019/ecom19Papers/paper20.pdf)
- **Elastic Search Labs（日本語版あり）**: LLM で同義語を生成し、Elasticsearch の Synonyms API に自動で登録するデモ（EC 商品が題材）。同義語方式はベクトル検索より速く安くなりうると説明している。評価の数値はない (未検証: 検索要約) — [Elastic Search Labs（日本語）](https://www.elastic.co/search-labs/jp/blog/elasticsearch-synonyms-automate)
- **言語処理学会 2024 P2-16（EC サイト）**: 検索ログでユーザーの行動が似ているクエリ同士の単語の組を候補にし、LLM で言語的に関連の強いものに絞って、クエリ拡張用の辞書を作る。実際の EC ログを使ったシミュレーションで検索指標が改善したとされる。論文名、数値、クエリ時に LLM を使うかは確かめられなかった (未検証: 検索要約) — [NLP2024 P2-16 PDF](https://www.anlp.jp/proceedings/annual_meeting/2024/pdf_dir/P2-16.pdf)
- **日本語の関連研究**:
  - 兵庫県立大学（IDR ユーザフォーラム 2023）: 食品レビュー検索で、LLM が生成した同義フレーズをクエリ拡張に使い、キーワード一致で漏れるレビューを拾う (未検証: 検索要約) — [IDR-UF2023 S03](https://www.nii.ac.jp/dsc/idr/userforum/startup/IDR-UF2023_S03.pdf)
  - 言語処理学会 2026 P1-8 も検索結果に出たが、内容は確かめられなかった — [NLP2026 P1-8](https://www.anlp.jp/proceedings/annual_meeting/2026/pdf_dir/P1-8.pdf)
- **特許の多言語シソーラス（CEUR, 2025 年ごろ）**: LLM が予測した語の関係をグラフにまとめ、自動で更新できる多言語シソーラスを作る (未検証: 検索要約) — [CEUR-WS Vol-4062 paper9](https://ceur-ws.org/Vol-4062/paper9.pdf)
- **BM25 や BM25F のパラメータ・フィールド重み**: 関連判定に対して k1、b、フィールド重みをグリッドサーチや LTR で決める方法は確立している（Svore & Burges。BM25F は K フィールドで 2K+1 個のパラメータ）。ただし **LLM の判定で BM25 のパラメータを調整した例は見つからなかった** — [Svore & Burges, MSR 技術報告](https://www.microsoft.com/en-us/research/wp-content/uploads/2016/02/LearningBM25MSRTechReport.pdf)
- **クエリ時に LLM を使う拡張の費用（参考）**: Sadeghi & Lin（SIGIR-AP 2026）は、LLM によるクエリ拡張の再現性、移植性、費用を調べている。本文は未取得 — [Waterloo PDF](https://cs.uwaterloo.ca/~jimmylin/publications/Sadeghi_Lin_SIGIR-AP2026b.pdf)

### 推論
- 「教師モデルの知識を索引時やオフラインで固め、クエリ時は字句の照合だけ」という方式は、doc2query の系譜（2019〜2025）と EC の同義語辞書・キャッシュで十分に実績がある。GraphRAG Zero で LLM が作る同義語・言い換え辞書（小さな JSON）を持つのは、この系譜に沿っている。
- Doc2Query-- の教訓は「生成した拡張語を **関連度で絞り込む** と、効果が上がり、索引も小さくなる」こと。辞書を作るときも、LLM が出した候補をそのまま全部入れず、教師の段落判定で効果のあった候補だけを残す（または重みを付ける）のがよい。言語処理学会 2024 の EC 研究の「ログ由来の候補を LLM で絞る」も同じ考え方である。
- BM25 のパラメータやフィールド重みを LLM の判定で調整した例が見当たらないのは、技術的に難しいからではなく、報告する価値が小さいと見られているからだろう。LLM の判定を人手判定の代わりに使えるなら、従来の調整法がそのまま使える。

### 空白
- LLM で作った同義語辞書が、クエリ時に LLM を使う拡張（query2doc、HyDE など）と比べて、何 % の効果を残せるかを示した比較は見つからなかった。
- 日本語の社内検索で、LLM が作った同義語辞書を導入した事例（効果の数値つき）は見つからなかった。言語処理学会の論文は本文を取得できなかった。

---

## 問4: 特徴量ベースの線形モデルは、教師のランキング品質をどこまで取り込めるか（一致率・nDCG の比）、効いた特徴量は何か

### 要点
**直接の証拠は見つからなかった**。いちばん近い間接的な証拠は 2 つある。
- 正の側: Sujit Pal の実演。LLM の判定で学習した LTR で、未調整の BM25 に比べ適合率がほぼ 20% 上がった。
- 負の側: Apple 論文の再現。弱い判定器（κ=0.037）のラベルを足した LightGBM では、NDCG@10 が 0.497 から 0.468 に下がった。

どちらも教師そのものの nDCG は報告していないので、「教師の何 % まで届いたか」は分からない。古典的な LTR の文献（Metzler & Croft 2007 など。前回の調査）は、少数の字句特徴量の線形モデルが強いことを示しているが、教師は人手判定である。

### 根拠
- Sujit Pal: LLM の判定で学習した LTR が、未調整のエンジンの結果を並べ替えて適合率をほぼ 20% 上げた。特徴量はフィールドごとの語の頻度統計など、LETOR 型の字句特徴 (未検証: 検索要約) — [PyData Global 2023 講演ページ](https://global2023.pydata.org/cfp/talk/ESEDTM)
- 再現リポジトリ: 字句特徴（BM25、語の重なり、長さ）の LightGBM で、弱い LLM ラベルを足すと NDCG@10 は 0.4967 → 0.4684（頭部 0.5254 → 0.4911、末尾 0.4327 → 0.4178）— [samiha-khan/search-relevance-judgments](https://github.com/samiha-khan/search-relevance-judgments)
- Apple: 3B の微調整済み判定器のラベルで、本番ランカーのオフライン NDCG とオンライン転換率（+0.24%）が上がった。末尾クエリで効果が大きかった (未検証: 検索要約) — [arXiv:2602.23234](https://arxiv.org/pdf/2602.23234)
- Aug-Linear: 約 1 万分の 1 のパラメータの線形モデルが GPT-J（6B）を上回るタスクがあった。ただし LLM の知識は特徴量（埋め込み）に入っており、ラベルからの蒸留ではない (未検証: 検索要約) — [Nature Communications PDF](https://www.nature.com/articles/s41467-023-43713-1.pdf)
- 評価の文献から分かる上限の目安: TREC 2021 DL では、人手判定でシステムの組の 72%（MAP）または 74%（NDCG@10）が区別できた。GPT-3.5 の判定では 65% または 69% だった。教師の判定自体が人手とずれていて、それが生徒の上限になる (未検証: 検索要約) — [Perspectives on LLMs for Relevance Judgment](https://www.cs.unh.edu/~dietz/appendix/perspectives-on-large-language-models-for-relevance.pdf)

### 推論
- 「線形の生徒が教師の nDCG の何 % に届くか」は、文献からは見積もれない。GraphRAG Zero では、同じ評価用の質問集合で次の 3 つの nDCG を並べ、(2) ÷ (3) を「取り込み率」として報告するのが妥当である。
  1. 手調整の重み
  2. 教師の判定で学習した重み
  3. 教師（LLM）の判定そのものを並べ替えに使った場合（上限）

  公開例がないので、この数値自体が新しい貢献になりうる。
- 産業界の例が示しているのは、「教師の質（人手との一致）が十分なら、特徴量ベースの生徒でも本番指標が上がる。質が低いとかえって悪化する」ということ。数十件の人手判定で教師の κ を確かめる手順は省かないほうがよい。
- どの特徴量が効いたかについて、LLM ラベルの文脈で示した資料はなかった。古典的な LTR では、BM25 などの字句一致と、語の近接・フィールドごとの統計が強いことが知られている（前回の調査の Metzler & Croft）。GraphRAG Zero の「質問語の被覆率」「PPR で広げた語の重み」「BM25 または埋め込みの類似度」は、これに沿った構成である。

### 空白
- 教師（LLM）と、特徴量ベースの線形または LTR の生徒を、同じテストで並べて nDCG の比や順位相関を出した資料は見つからなかった。この空白は **実在する** とみてよい（ただし arxiv.org などの本文を見られなかったので、論文の表の中に埋もれている可能性はある）。
- 特徴量ごとの寄与（ablation や係数）を、LLM ラベルで学習したランカーについて報告した資料は見つからなかった。

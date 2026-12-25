# Tensorium — Transformer / BERT / SentenceBERT で表データを回帰・分類する GUI スタジオ

CSV / XLSX を放り込むだけで、**Transformer 系ニューラルネットによる回帰・分類**を
ブラウザの 6 ステップで実行できるローカル Web アプリ。

```bash
python tensorium/server.py            # http://127.0.0.1:8740
python tensorium/server.py --port 9300 --open
```

- サーバは **標準ライブラリのみ**（pip install 不要）。**127.0.0.1 のみ**に bind し外部公開しない
- 学習には **PyTorch**（＋ BERT 系を使うなら **transformers** / **sentence-transformers**）が必要。
  無くても データ確認・ベースライン・環境診断 は動く
- モデルは Hugging Face Hub からダウンロード、または **ローカルフォルダを指定**（オフライン環境可）
- [App Portal](../launcher/) にも登録済み（カード「Tensorium」）

<p align="center">
  <img src="../launcher/previews/tensorium-1.jpg" width="49%" alt="データ読み込み">
  <img src="../launcher/previews/tensorium-2.jpg" width="49%" alt="学習中の損失曲線">
</p>

## 6 ステップ

| ステップ | できること |
|---|---|
| **1. データ** | CSV / TSV / XLSX をドラッグ＆ドロップ（UTF-8 / Shift_JIS 自動判別、XLSX はシート切替可、300MB まで）。列ごとに **数値 / カテゴリ / テキスト / 日時 / ID** を自動判定し、分布のミニチャートとともに表示。各列の **ロール**（目的変数・テキスト・数値・カテゴリ・使わない）をその場で変更 |
| **2. タスク設定** | 目的変数と **回帰 / 分類** の切替（自動判定つき）、学習 / 検証 / テストの分割比率・乱数シード・層化分割、目的変数の分布チャート、行数の警告 |
| **3. モデル選択** | 7 つの **モデルファミリー**（下表）から選び、事前学習モデルはカタログ（日本語 / 多言語 / 英語）またはモデル ID / ローカルパスを指定。ハイパーパラメータは基本 / 詳細の 2 段階フォーム。学習ステップ数の見積り表示 |
| **4. 学習** | 進捗バー・ETA・ステップ損失 / エポック損失 / 検証指標の **リアルタイム曲線**・ログ。**早期終了**でベストエポックの重みを保存。いつでも中止。学習率や Dropout を決めにくいときは **自動チューニング**（下記）に任せられる |
| **5. 評価** | 検証 / テストの指標タイル（回帰: RMSE / MAE / R² / MAPE / Pearson r、分類: Accuracy / F1 / Precision / Recall / Log loss / ROC-AUC）、**実測 vs 予測の散布図**・残差分布、**混同行列**・クラス別指標、誤差の大きい例（元ファイルの行番号つき） |
| **6. 予測** | 学習済みモデルを **新しい CSV / XLSX に一括適用**して CSV ダウンロード（実測列があれば精度も表示）、または 1 件を **手入力**して予測（分類はクラス確率バー） |

さらに **データ拡張（LLM 知識蒸留）**（下記）、**学習履歴・比較**（全実行の一覧・名前編集・削除・代表指標の比較チャート）と
**環境・設定**（ライブラリ / GPU の診断、インストールコマンド、プロキシ・HF ミラー・オフライン・キャッシュ先・デバイス）。

## データ拡張 — LLM 知識蒸留で偏りを均衡化する

目的変数が偏っている（少数クラスが極端に少ない）と、モデルは多数クラスばかり予測しがちになります。
サイドバーの **データ拡張（LLM 蒸留）** タブでは、教師 LLM に元データの傾向を学ばせて少数グループの
合成データを生成し、検証してから **学習データにのみ** 追加できます（検証 / テストには一切混ぜないので、
評価は実データだけで行われます）。

1. **現在の分布**: クラス（回帰なら目的変数の分位ビン）ごとの件数、最大 / 最小比、均衡度（正規化エントロピー）
2. **生成計画**: 生成件数を 100 / 200 / 500 / 1000 / 2000 またはカスタムで選び、配分方式
   （**均衡化** = 不足分に比例、**均等**、**グループ別指定**）を選ぶと、「実データ + 合成データ」の
   積み上げチャートと均衡度の変化（例: 54% → 94%）が即座に更新される
3. **元データの学習**: グループごとに実例（few-shot）・数値列の範囲と平均・カテゴリの分布・
   文字数・特徴的な語をプロファイルし、プロンプトに埋め込む。素材にするのは **学習側になる行だけ**
   （タスク設定と同じ分割・シードを再現し、検証 / テスト行は教師 LLM にも内蔵生成にも見せない）
4. **教師 LLM による生成**: OpenAI 互換 API（OpenAI / Azure 互換 / Ollama / LM Studio / vLLM）または
   Anthropic Messages API に JSON で行を生成させる。並列数・1 回の件数・temperature・追加指示を指定可
5. **検証（蒸留の裏取り）**: 列の妥当性と数値範囲、実データ / 生成済みとの近似重複の除去、
   **教師 LLM の再ラベリング**（一致した行のみ採用）、**学習済み生徒モデルの予測照合**（不一致は除外 / フラグ）
6. **学習へ**: 「学習データに含める」を ON にしてモデル選択へ進むと、学習データにだけ合成行が追加される。
   評価画面と履歴には「⚗ 合成 N 行を学習に使用」と表示され、拡張前後の精度を比較できる。
   合成のみ / 拡張後の CSV もダウンロード可

LLM が使えない環境でも **内蔵生成**（実データの文の組み替えと統計からのサンプリング。LLM なし）で
一連の流れを確認できます。LLM の接続設定（プロバイダ・Base URL・モデル・API キー）はタブ内で保存し、
「接続テスト」で疎通を確認できます。API キーは `tensorium.config.json`（パーミッション 0600）に保存され、
画面には返しません。Base URL は http / https のみ、リダイレクトは追わず、ループバック / プライベート
アドレス宛て（Ollama 等）はプロキシを通しません。API はブラウザからのクロスサイト要求を拒否します
（Host はローカル、Origin は同一オリジン、JSON は `application/json` のみ）。

合成データは生成時のデータセットと設定（目的変数・タスク・説明変数のロール）に紐づき、データを差し替えたり
ロールを変えたりすると学習には使われません（再生成が必要）。生成中に LLM が連続して失敗した場合は
採用済みの行を保持したまま打ち切り、結果に注意として表示します。

## 自動チューニング — 学習率・Dropout・学習の止めどきを自動で決める

ステップ 3 で **「自動チューニングで学習する」** を ON にして開始すると、設定を変えながら学習を繰り返し、
**検証指標が最も良かったモデルを 1 つだけ**残す。学習率や Dropout を手で合わせる必要はなく、
学習の止めどきは早期終了が試行ごとに決める。

### 進め方

1. **試行 1 はフォームの設定そのまま**。これが比較の基準になる
2. 続く数回（全体の約 1/3、4〜10 回）は、範囲の中から**ランダム**に選んで広く見る
3. その後は **TPE**（Tree-structured Parzen Estimator）で選ぶ。これまでの試行を成績の良い組とそれ以外に分け、
   「良い組によく出て、それ以外にはあまり出ない値」を次に試す
4. **エポック数は上限**として使い、各試行は**早期終了**で自分で止まる（早期終了を 0 にしていても、検証指標が 3 エポック改善しなければ終了）。
   エポック数は多めに入れておけばよい
5. 見込みの薄い試行は**途中で打ち切る**。上限の 1/4 を過ぎたエポックから、ほかの試行の同じエポックでの中央値を
   はっきり（検証指標のばらつきの目安の半分より大きく）下回ったら、その試行をやめて次へ進む
6. 完了した試行のうち検証指標が最良のモデルだけを保存し、試行の記録をその実行に残す。**テストデータは探索に使わない**

予算は **試行回数**（8 / 15 / 30 / 50）と、任意の **時間の上限** で決める。実行中の **「ここまでの最良で確定」** は、
その時点の最良モデルを残して終える（まだ 1 つも完了していなければ、いまの試行をそのエポックで切り上げて保存する）。
**「中止」** は何も残さない。

### 調整する項目

効きやすい項目だけを既定で動かす（試行回数が少なくても探索が散らばらないように）。チップで増減でき、
選ばなかった項目はフォームの値のまま。フォームの値が範囲の外にあれば、その値まで範囲を広げる。

| ファミリー | 既定で調整する項目（範囲） | 追加で選べる項目 |
|---|---|---|
| BERT 系ファインチューニング | 学習率 1e-5〜1e-4（対数）、Dropout 0〜0.3、プーリング | バッチサイズ、ヘッド、ウォームアップ、Weight decay、クラス重み / 損失関数 |
| 文埋め込み + MLP | 学習率 1e-4〜1e-2（対数）、Dropout 0〜0.5、ヘッドの形、Weight decay 1e-6〜1e-2（対数） | バッチサイズ、ウォームアップ、クラス重み / 損失関数 |
| Transformer（ゼロから） | 学習率 1e-4〜3e-3（対数）、Dropout 0〜0.4、d_model 32〜256、層数 1〜4 | ヘッド数、FF 次元、バッチサイズ、プーリング ほか |
| Looped Transformer | 学習率、Dropout、d_model、ループ回数 2〜8 | コアの層数、入力注入、ヘッド数 ほか |
| Looped × 事前学習モデル | 学習率 1e-5〜1e-4（対数）、Dropout 0〜0.3、ループ回数の下限 | 層の構成、バッチサイズ ほか |
| FT-Transformer（表形式） | 学習率 1e-4〜3e-3（対数）、Dropout 0〜0.4、d_token 32〜128、層数 1〜4、Weight decay | ヘッド数、バッチサイズ ほか |

エポック数・早期終了・乱数シード・最大トークン長は探索しない（シードを探索すると「運の良いシード」を選ぶだけになる）。
d_model / d_token はヘッド数で割り切れる組み合わせだけを試す。文埋め込み + MLP は埋め込みを最初の試行で 1 回だけ計算し、
以降の試行で使い回す（埋め込みはヘッドの設定に依らない）。

### 結果の見かた

評価画面の「自動チューニングの結果」に、全試行の表（成績順）、試行ごとの検証指標、項目の値と検証指標の関係を出す。
あわせて次を表示する。

- **元の設定（試行 1）との比較**。差が検証指標のばらつきの目安に収まるときは「はっきりした改善とは言えません」と書く
- **選んだモデルのテスト指標**と、元の設定のテスト指標（試行ごとのテスト指標は出さない。テストを見て選び直すと、
  テストの値も当てにならなくなる）
- 検証データが 100 行未満のときの注意、最良との差がばらつきの範囲に収まる試行の数
- 最良の値が**探索範囲の端**にあるとき、最良の試行が**エポック数の上限**まで改善し続けたときの注意

「この設定をフォームに反映」で、最良の設定をステップ 3 のフォームに入れられる（CPU では、同じ設定で学習し直すと同じ結果になる）。

### 注意

- 設定は**検証データの指標**で選ぶ。たくさん試した中の最良なので、検証指標は実力より良く出る。モデルの実力は
  **テストデータ**の指標で確かめる。テストの値を見て探索を何度もやり直すと、同じ理由でテストの値も甘くなる
- データが少ないと、試行ごとの差の多くは偶然で決まる。サンプルの中古車データ（検証 78 行）で FT-Transformer を
  15 試行した例では、検証 RMSE 47.3 → 44.7 と下がったが、その差はばらつきの目安（±3.6）の内側だった
  （テスト RMSE は 32.6 → 30.7）
- 時間は「試行回数 × 1 回の学習時間」より短くなる（途中打ち切りと早期終了のため）が、BERT 系を CPU で回すと長くかかる。
  試行回数を 8 にするか、時間の上限を付ける
- 完了した試行ごとにモデルを一度保存してから、最良でなければ消す。保存先にはモデル 2 つぶんの空きが要る
- 学習が発散した試行（損失が NaN など）や、メモリ不足で失敗した試行は「失敗」として飛ばす。3 回続けて失敗したら
  探索をやめ、それまでの最良を残す
- 探索は 1 本ずつ順に実行する（並列には回さない）。乱数シードと分割は全試行で同じ

実装は `tcore/tuning.py`（標準ライブラリのみ）。探索の進め方は Optuna / hyperopt の TPE と
median stopping rule（Golovin+ 2017, Google Vizier）を参考にした。

## モデルファミリー

| ファミリー | 中身 | 向いている場面 | 追加ライブラリ |
|---|---|---|---|
| **Transformer ファインチューニング** | BERT / RoBERTa / DeBERTa / E5 などの事前学習モデル全体を微調整。`[CLS]` または平均プーリング → ヘッド。数値・カテゴリ列は **融合ヘッド**で結合 | 精度最優先。GPU がある | torch, transformers |
| **SentenceBERT 埋め込み + MLP** | 文埋め込みを一度だけ計算（凍結）し、その上に MLP を学習。sentence-transformers が無ければ transformers の平均プーリングで代替 | **CPU でも速い**、少データでも安定。まず試すならこれ | torch, transformers（sentence-transformers 任意） |
| **Transformer をゼロから学習** | 学習データから文字 / 単語トークナイザを作り、小さな Pre-LN Transformer エンコーダを学習 | **ダウンロード不要・完全オフライン**。専門用語・記号中心のテキスト | torch |
| **Looped Transformer** | prelude → 重み共有の再帰コアを r 回ループ → coda。学習時はループ回数をランダム化し、推論時にループ回数を変えられる（下記） | 少ないパラメータで深い計算が要る問題。ループ回数で精度と速度を調整したい | torch |
| **Looped × 事前学習モデル** | 東北大 BERT などの事前学習済みエンコーダの層を prelude → 再帰コア（r 回ループ）→ coda に組み替えて微調整。全層を残して深くする構成と、層を減らして軽くする構成がある（下記） | 事前学習の知識を使いつつ、ループ回数で深さを調整したい。BERT を軽くしたい | torch, transformers |
| **FT-Transformer（表形式）** | 各列を 1 トークンに埋め込み、自己注意で列間の相互作用を学習（Gorishniy et al. 2021 の方式） | テキストが無い / 数値・カテゴリ中心 | torch |
| **ベースライン** | 平均値 / 最頻値を常に予測 | 他モデルの指標を解釈する物差し | なし |

どのファミリーでも、テキスト列は複数指定可（`列名: 値` の形で連結）、数値列は標準化＋欠損補完、
カテゴリ列は埋め込み（未知値は UNK）で扱う。回帰の目的変数は標準化して学習し、指標は元スケールで計算する。

### 事前学習モデルのカタログ（抜粋）

| 言語 | モデル | 備考 |
|---|---|---|
| 日本語 | `tohoku-nlp/bert-base-japanese-v3` | 定番。`pip install fugashi unidic-lite` |
| 日本語 | `cl-nagoya/ruri-v3-30m` / `ruri-v3-130m` | 軽量〜高精度の文埋め込み |
| 日本語 | `ku-nlp/deberta-v2-base-japanese` | 高精度。`pip install sentencepiece` |
| 多言語 | `intfloat/multilingual-e5-small` / `base` / `large` | 追加ライブラリ不要。日本語も可 |
| 多言語 | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` | 軽量な SentenceBERT |
| 多言語 | `FacebookAI/xlm-roberta-base` / `microsoft/mdeberta-v3-base` | ファインチューニング向け |
| 英語 | `google-bert/bert-base-uncased` / `FacebookAI/roberta-base` / `microsoft/deberta-v3-base` | |
| 英語 | `sentence-transformers/all-MiniLM-L6-v2` / `all-mpnet-base-v2` | |

カタログ外でも Hugging Face のモデル ID、または `save_pretrained` 済みフォルダのパスを入力すれば
`AutoModel` / `AutoTokenizer` で読み込む。

## Looped Transformer（再帰深さ・重み共有）

### 調査のまとめ

Looped Transformer（looped / recurrent-depth / weight-tied transformer）は、**1 組の層を何度も繰り返し適用する**
ことで、パラメータ数を増やさずに計算の「深さ」を稼ぐアーキテクチャです。

- **系譜**: Universal Transformer（Dehghani+ 2018、ACT による適応的な反復）と ALBERT（Lan+ 2019、層間の重み共有）が源流。
  Giannou+ 2023「Looped Transformers as Programmable Computers」でループ構造がプログラム実行を模倣できることが示され、
  Yang+ 2024 では in-context learning のアルゴリズム学習に有利であることが示された。
- **深さ ≈ 推論**: Saunshi+（ICLR 2025「Reasoning with Latent Thoughts」）は、k 層を L 回ループした
  (k, L)-looped モデルが、加算・p-hop・数学の合成タスクで kL 層の非ループモデルにほぼ匹敵し、k 層モデルを大きく上回ると報告。
  「多くの推論問題は深さを要するがパラメータは要さない」という見方で、ループが潜在的な思考（latent thoughts）を生む。
- **Test-time compute のスケール**: Geiping+（NeurIPS 2025「Scaling up Test-Time Compute with Latent Reasoning:
  A Recurrent Depth Approach」）は prelude / recurrent block / coda の構成で 3.5B パラメータのモデルを学習し、
  推論時にループ回数を増やすだけで 50B 相当の性能まで伸びることを示した。学習時にループ回数をランダムにサンプルし、
  末尾の数回だけ逆伝播する（truncated backprop）のが要点。Chain-of-Thought と違い専用データが不要で、
  言葉にしにくい推論も潜在空間で行える。
- **2025〜2026 の展開**: Ouro（ループ言語モデルの大規模事前学習・適応的終了ゲート）、Mixture-of-Recursions
  （トークンごとに再帰回数を変える）、DeepLoop / Hyperloop（深さのスケーリング）、FlashLoop（ループの高速化）、
  RecurTrace（ループ時メモリ）、「Loop, Think, & Generalize」（推論時のループ増加で多段推論の深さ外挿）など。
  一方で「Right Direction, Wrong Step」のように有限ステップでの失敗の幾何学的分析や、latent CoT 構造の解釈が
  限定的とする報告もあり、万能ではない。

表データの回帰・分類でも、テキストの多段的な読み取りや列間の相互作用の反復推論に相当する部分でループが効く可能性が
あり、**パラメータを増やさずに精度を試せる**こと、**推論時に計算量（ループ回数）を選べる**ことが実用上の利点です。

### Tensorium での実装

モデル選択の **Looped Transformer** ファミリー（テキスト列向け）と、**FT-Transformer** の「ループ回数」
（表形式向け・2 以上で Looped 化）で使えます。

- 構成: `prelude`（通常の層）→ `core`（1 組の重みを共有、`loops` 回適用）→ `coda`。毎ループで prelude の出力を
  再帰状態に **入力注入**（concat + 線形、または加算）。再帰状態はゼロまたは学習時のみランダムノイズで初期化
- 学習: ループ回数を `loops_min`〜`loops` から毎ステップ一様にサンプル（ループ回数への頑健性）、
  `backprop_loops` で末尾 k 回だけ勾配を通す truncated backprop（メモリ節約）
- 学習後: 検証データで **ループ回数 1〜max(2×loops, 8) の指標曲線** を計測し、最良のループ回数を推論時の既定に
  自動選択（`loops_eval` で固定も可）。評価画面に「ループ回数と検証指標」のチャートが出る
- 予測: 予測画面でループ回数を変えて推論できる（`/api/predict` の `loops`、一括予測は `X-Loops` ヘッダ）

同梱のレビュー分類（600 行）では d_model 64・コア 1 層・最大 4 ループで検証 F1 ≈ 0.92 となり、
ゼロから学習する通常の 2 層 Transformer（≈ 0.91）と同等以上の精度を約半分のパラメータで得られます
（この規模のタスクではループ 2 回で飽和）。

## Looped × 事前学習モデル（東北大 BERT などの重みをループ構造に載せる）

Looped Transformer に **事前学習済みの重み** を載せるファミリーです。Hugging Face のエンコーダ
（`tohoku-nlp/bert-base-japanese-v3` など）を読み込み、層の並びを次の形に組み替えてファインチューニングします。

```
埋め込み → prelude（先頭 p 層）→ 再帰コア（k 層を 1 組の重みとして r 回ループ）→ coda（末尾 c 層）→ プーリング → ヘッド
```

### 層の構成

| 構成 | 12 層の BERT base の場合 | 特徴 |
|---|---|---|
| **深くする**（既定） | 4 / 4 / 4。全 12 層を残し、中間の 4 層を r 回ループ | **1 ループなら元の BERT と完全に同じ計算**。ループを増やすとパラメータ数はそのままで深さだけ増える（2 ループで実効 16 層）。ループが効くかどうかを、通常の BERT と同じ土俵で確かめられる |
| **軽くする** | 2 / 2 / 2。中間 8 層を 2 層のコアにまとめ、4 回ループして元と同じ深さに | 固有の層が 12 → 6 に減り、Transformer 層のパラメータが半分になる。埋め込みは減らないので、モデル全体では語彙の小さいモデルで 4〜5 割減、語彙の大きい多言語モデルでは 1〜2 割減。精度は元のモデルより下がりやすい |
| **手動** | prelude / コア / coda の層数を指定 | 層数が足りないモデルでは自動で詰める。コアは 2 層以上を推奨 |

層を減らす構成では、コアの重みを事前学習済みの層から作ります。

- **等間隔（stepwise・既定）**: 中間の層から等間隔に k 層を選ぶ（上の例では元の第 6・10 層）
- **平均（average）**: 同じ位置に束ねられる層（第 3・5・7・9 層と第 4・6・8・10 層）の重みを平均する
- **連続（contiguous）/ 末尾側（late）**: 中間の先頭 k 層 / coda の直前の k 層をそのまま使う

### 学習と推論

- 学習時のループ回数は既定で 1〜最大回数から毎ステップ一様にサンプル（`loops_min`。0 で固定）。
  ループ回数の既定（`loops = 0`）は「元の深さ以上になる最小の回数」（層数が割り切れないモデルでは元より少し深くなる）、
  全層を残す構成では 2 回
- 学習後に検証データで **ループ回数ごとの指標** を測り、最良の回数を推論時の既定に選ぶ。評価画面のチャートで
  「1 ループ（深くする構成では元の BERT と同じ構造）と比べてループが効いているか」を確認できる
- 予測画面でループ回数を変えて推論できる（`/api/predict` の `loops`）
- 任意: ゲート付き入力注入（2 回目以降のループの入力に、コアに入る前の状態を g 倍して足す。g は 0 で初期化するので
  学習開始時は注入なしと同じ計算。事前学習済みの重みより高い学習率で学習する）、truncated backprop、
  埋め込み / prelude の凍結
- 保存: `config.json` とトークナイザ、ループ化後の重み（`model.pt`）。予測時は元のモデルをダウンロードし直さない。
  重みは層の組み込み方式に依らない並びで保存するので、学習後に transformers の版を上げても読み込める

### 対応するモデル

層の呼び出しはモデル本来の forward に任せ、層のリストだけを差し替える実装なので、アーキテクチャごとの専用コードは
ほぼありません。差し替え時に検証用の入力（局所注意の窓より長い系列）で **自己検証** を行い、条件を満たさないモデルは
理由を表示して学習を始めません。

1. 全層を 1 ループで通すと元のモデルと同じ出力になる
2. prelude / coda が 1 回ずつ、コアの各層がループ回数ぶん呼ばれる
3. どの層にも、元のモデルと同じ引数（注意マスク・相対位置など）が渡っている

極小のランダム初期化モデルで確認済み（transformers 5.27.1。4.57.6 でも DeBERTa 以外を確認）: BERT / RoBERTa /
XLM-RoBERTa / ELECTRA / DeBERTa（v1・v2・v3 系）/ DistilBERT / MPNet / LUKE / MobileBERT / ConvBERT / RoFormer /
ModernBERT / EuroBERT / NomicBERT / Longformer。
ModernBERT のようにエンコーダが層ごとに引数を切り替えるモデルは、層リストの反復だけを差し替える別方式に
自動で切り替わります。**ALBERT** は元から重み共有（Looped 型）で事前学習されているので、層の分割はせず
ループ回数だけを可変にします（元の層数ぶんループすると元のモデルと同じ出力）。
エンコーダ・デコーダ型（T5 など）、デコーダ型（GPT 系）、XLM / Flaubert、SqueezeBERT、BigBird（入力の長さで注意の方式を
切り替える）は非対応です。自己検証は transformers 同梱のエンコーダを想定したもので、層リストの長さや番号を
独自に使うカスタム実装のエンコーダでは、検出できない違いが残る場合があります。

東北大 BERT のトークナイザには `pip install fugashi unidic-lite` が必要です（Transformer ファインチューニングと同じ）。

### 根拠にした研究と注意

- **Relaxed Recursive Transformers**（Bae+ ICLR 2025）: 事前学習済みモデルを「共有ブロックのループ」に変換する。
  共有ブロックの初期化として Stepwise / Average / Lower を比較し、厳密な重み共有では Stepwise が最良と報告
- **Encode-Think-Decode**（Koishekenov+ 2025）: 層を捨てずに encoder / thinking block / decoder に分け、
  中間ブロックだけを反復する。1 回なら元のモデルと同じ（「深くする」構成の考え方）
- **Retrofitted Recurrence**（McLeish+ 2025）: 事前学習済み LLM を prelude / recurrent block / coda に変換。
  後ろ寄りの層をループブロックに使う選び方（「末尾側」）
- **Subformer**（Reid+ 2021）、**Mixture-of-Recursions**（Bae+ 2025）: 先頭・末尾を固有に残して中間だけ共有する形が安定
- **Transformer Layers as Painters**（Sun+ 2024）: 中間層は順序の入れ替えや並列化に強いが、1 層だけを繰り返すのは
  最も悪い（コア 1 層に注意を出す理由）
- **ALBERT**（Lan+ 2019）: 全層の重み共有で事前学習したモデル

これらは主にデコーダ型 LLM を大量のデータで追加学習した結果で、**BERT 系エンコーダをループ化して分類・回帰に
そのまま微調整した比較は見つかっていません**（文献は検索結果の範囲で確認）。ループ化した層は事前学習時に
繰り返し適用されたことがないため、少量データの微調整だけでは元のモデルに届かない場合があります。
**通常の「Transformer ファインチューニング」と同じデータで比べる**使い方をおすすめします。

### 参考: 実際の重みでの動作確認

Hugging Face Hub に接続できない環境だったため、spaCy 公式パイプライン `ja_core_news_trf` 3.8.0 に含まれる
BERT base（東北大 `bert-base-japanese-char-v2` を spaCy が品詞・係り受け・固有表現で追加学習したもの。12 層・9,076 万
パラメータ）を Hugging Face 形式に戻して使いました（元の spaCy モジュールとの出力差は 1.5e-5 以下）。

- 「深くする」構成（4 / 4 / 4）は 1 ループで元の BERT と出力が一致。「軽くする」構成（2 / 2 / 2、コアは元の第 6・10 層）は
  エンコーダのパラメータが 9,076 万 → 4,823 万
- 同梱のレビュー分類（本文のみ・学習 360 / 検証 120 / テスト 120 行、3 エポック、学習率 3e-5、乱数シード 1 つ）:

  | モデル | パラメータ数 | 検証 F1 (macro) | テスト F1 (macro) |
  |---|---|---|---|
  | 通常のファインチューニング | 9,096 万 | 0.891 | 0.915 |
  | Looped × 事前学習（深くする・学習時 1〜2 ループ） | 9,096 万 | 0.756（2 ループ） | 0.710 |
  | Looped × 事前学習（軽くする・学習時 1〜4 ループ） | 4,843 万 | 0.806（2 ループ） | 0.767 |

  ループ回数ごとの検証 F1 は、深くする構成で 1 回 0.736 / 2 回 0.756 / 3 回 0.750 / 4 回 0.609、軽くする構成で
  1 回 0.704 / 2 回 0.806 / 3 回 0.786 / 4 回 0.772。**この条件ではループ化した方が収束が遅く、どちらの構成も
  通常のファインチューニングを下回りました**（3 エポックではまだ伸びている途中）。シード 1 つ・小さな合成データでの
  結果なので目安ですが、エポック数を増やす、ループ回数を固定する（`loops_min = 0`）などを試しつつ、
  必ず通常のファインチューニングと比べてください。

## セットアップ

```bash
# 1) 学習エンジン（GPU なしの PC）
pip install torch --index-url https://download.pytorch.org/whl/cpu
# 1') NVIDIA GPU あり
pip install torch

# 2) BERT 系 / SentenceBERT / XLSX（openpyxl は任意。無くても内蔵 XLSX リーダーで読める）
pip install transformers sentence-transformers openpyxl

# 3) 使うモデルに応じて
pip install fugashi unidic-lite      # 日本語 BERT（東北大 v3 系）
pip install sentencepiece            # DeBERTa / LUKE / GLuCoSE 等

# 起動
python tensorium/server.py --open
```

「環境・設定」タブに同じコマンドがコピー用に並び、各ライブラリの有無・GPU も表示される。

### 社内プロキシ・オフライン環境

- **プロキシ**: 環境変数 `HTTPS_PROXY` を使う。設定画面で個別の URL 指定や無効化も可能
- **HF ミラー**: 設定の「HF エンドポイント」に社内ミラーの URL
- **完全オフライン**: 別 PC で `AutoModel.from_pretrained(id).save_pretrained("フォルダ")`
  （トークナイザも同様）して持ち込み、モデル ID 欄に **フォルダのパス**を入力。
  設定で「オフライン」を ON にすれば Hub へ一切接続しない
- 「Transformer をゼロから学習」「FT-Transformer」「ベースライン」はダウンロード不要

## サンプルデータ

`sample_data/` に 3 つ同梱（画面の「サンプルデータで試す」から読める。生成スクリプトは `make_samples.py`）。

| ファイル | タスク | 内容 |
|---|---|---|
| `reviews_ja.csv` | 分類 | 商品レビュー本文＋カテゴリ・価格 → 高評価 / 普通 / 低評価（600 行） |
| `used_cars_ja.csv` | 回帰 | 中古車の説明文＋年式・走行距離など → 価格（万円）（520 行） |
| `sales_memo_ja.xlsx` | 分類 | 営業の商談メモ＋提案金額・商談回数 → 受注 / 失注 / 継続（420 行、日付列あり） |

「ゼロから学習」なら CPU で数秒〜数十秒、レビュー分類で検証 F1 ≈ 0.9 程度が出る。

## 保存されるもの

- `tensorium/data/runs/<run_id>/`: `meta.json`（設定・指標・曲線・評価用サンプル）、`preproc.json`（エンコーダ）、
  `arch.json`、重み（`model.pt` / ファインチューニングは `encoder/` に `save_pretrained` + `head.pt`）
- 保存先は環境変数 `TENSORIUM_DATA_DIR` で変更可
- `tensorium.config.json`: 設定（HF トークンを含むためコミット禁止・.gitignore 済み）

## API（フロントエンドが使うもの）

| メソッド | パス | 内容 |
|---|---|---|
| POST | `/api/dataset/upload` | 本文 = ファイル、`X-Filename`（URL エンコード）、任意 `X-Sheet` → 列解析つきサマリ |
| POST | `/api/dataset/sample` / `sheet` / `clear` | サンプル読込 / シート切替 / 破棄 |
| POST | `/api/spec/validate` | 目的変数・ロール・分割の検証と目的変数の分布 |
| GET | `/api/catalog` / `/api/env` / `/api/samples` / `/api/status` | カタログ / 環境診断 / サンプル一覧 / 状態 |
| POST | `/api/train` | `{spec, family, model, hparams, name, use_synthetic}` → `job_id`（同時実行は 1 本） |
| POST | `/api/tune` | `/api/train` の本文 + `tune: {n_trials, time_limit_min, params: [項目], prune}` → 自動チューニングの `job_id` |
| GET | `/api/jobs/<id>?log_from=N` | 進捗・曲線・ログ（ポーリング。自動チューニングは `progress.tuning` に試行の一覧） / POST `/cancel` で中止 / POST `/finish` で「ここまでの最良で確定」 |
| GET | `/api/runs` / `/api/runs/<id>` | 実行一覧 / 詳細（評価データ含む）。POST `/rename` `/delete` |
| POST | `/api/predict` | `{run_id, rows:[{列: 値}], loops?}` → 予測（分類は確率つき。looped モデルはループ回数を指定可） |
| POST | `/api/predict/upload` | 本文 = ファイル、`X-Run-Id` → 全行の予測（目的変数列があれば実測も返す） |
| GET/POST | `/api/settings` | デバイス・プロキシ・HF ミラー・オフライン・教師 LLM の接続設定 |
| POST | `/api/augment/profile` / `plan` | 目的変数グループの分布 / 生成件数・配分方式から合成後の見込みと均衡度 |
| POST | `/api/augment/start` | `{spec, params}` → 生成ジョブ（`/api/jobs/<id>` でポーリング） |
| GET | `/api/augment` / `/api/augment/export?kind=synthetic|all` | 合成データの内容と検証フラグ / CSV |
| POST | `/api/augment/enable` / `clear` | 学習への取り込み ON/OFF / 破棄 |
| POST | `/api/llm/test` | 教師 LLM の疎通確認 |

## テスト

```bash
cd tensorium
python -m unittest discover -s tests -v      # 標準ライブラリのみで API / データ層 / ベースライン（torch があれば全ファミリーも）
python tests_e2e/test_gui_e2e.py --shots out # Playwright で GUI を一周（要 pip install playwright + Chromium）
ruff check tcore server.py tests tests_e2e sample_data
```

CI は `.github/workflows/tensorium.yml`（stdlib のみの `core` と、CPU 版 torch を入れて E2E まで回す `engine` の 2 ジョブ）。

## 構成

```
tensorium/
  server.py            HTTP サーバ + API（標準ライブラリ）
  index.html / style.css / app.js / charts.js   フロントエンド（依存なし、Canvas チャート）
  tcore/
    dataio.py          CSV / XLSX 読み込み（内蔵 XLSX リーダー）、列型推論、統計
    prep.py            ロール検証・サンプル生成・層化分割・エンコーダ
    llm.py             教師 LLM クライアント（OpenAI 互換 / Anthropic、標準ライブラリ）
    augment.py         データ拡張: グループ化・配分・プロファイル・プロンプト・検証・重複除去・蒸留チェック
    metrics.py         回帰 / 分類の指標（純 Python）
    catalog.py         ファミリー・プリセット・ハイパーパラメータのスキーマ・自動チューニングの探索範囲
    tuning.py          自動チューニング: TPE による探索・途中打ち切り・試行の管理（torch 非依存）
    jobs.py / runs.py / config.py / env.py
    engine/
      datasetup.py     ファミリー共通の準備・評価（torch 非依存。合成行は学習にのみ追加）
      baseline.py      ベースライン
      pipeline.py      学習ループ（AdamW + 線形ウォームアップ、早期終了、AMP、中止）
      text.py          HF エンコーダ / ゼロから学習する Transformer とトークナイザ
      looped.py        Looped Transformer（再帰コア・入力注入・ループ回数のランダム化・truncated backprop）
      looped_hf.py     Looped × 事前学習モデル（層リストの差し替え・コアの初期化・自己検証・ALBERT）
      sbert.py         文埋め込み（sentence-transformers または平均プーリング）
      tabular.py       FT-Transformer
      predictor.py     保存済み run の復元と予測
  sample_data/         サンプル CSV / XLSX と生成スクリプト
  tests/ tests_e2e/    unittest（API・データ層・エンジン）と Playwright E2E
```

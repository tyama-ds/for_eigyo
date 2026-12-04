# llmlab — JupyterLab × ローカルLLM コーディング支援

OpenAI 互換エンドポイント（endpoint / api_key / model 名が分かっているローカルLLM）を
**JupyterLab 上で** 使うためのツールキット。コード補完・チャット・各種 RAG を
ひとつのパッケージで賄う。

| # | 機能 | 仕組み | サンプル |
|---|------|--------|----------|
| ① | コード補完 | `%%complete` / `completion_panel()` / 入力中ゴースト補完(同梱 JupyterLab 拡張 `labextension/`) | `01` |
| ② | チャット | `%%llm` マジック / `chat_panel()`（**自前実装・jupyter-ai 不要**） | `01` |
| ③ | RAG（汎用） | `build_rag`：LlamaIndex の素朴なベクトル検索 | `02` |
| ④ | PagedRAG / DocRAG | 標準ベクトル RAG。ページ出典つき・文書単位で問い合わせ | `03` |
| ⑤ | BookRAG（BookRAG-inspired / 軽量版） | 階層Tree(+KG) + エージェント検索（arXiv:2512.03413 に着想。論文の完全再現ではない） | `04` |
| ⑥ | MultiPaperRAG（v2） | 複数論文の横断比較。PDF/Word/Excel、図理解(pics)、エンジン/探索の切替、to_df | `05` |
| ⑦ | TableQA（text-to-pandas） | Excel/CSV への集計・計算・条件抽出を pandas コード生成で解く | `06` |
| ⑧ | DocQA（散文/表の自動振り分け） | 1文書内で 散文→RAG・表→TableQA に自動ルーティング | `07` |
| ⑪ | llmlab Loop（自律ループ） | トリガー→計画→実行→検証→再試行/停止/人間へ。⑨⑦②と協調 | — |
| ⑫ | Copilot Research（M365×擬似GEPA） | 依頼→LocalLLMで目次→章ごとにM365 Copilotでリサーチ→統合。指示を擬似GEPAで進化 | — |

> **接続情報はファイルに保存しない。** すべて **セッション内で入力** する方式
> （`llmlab.configure(...)` / `llmlab.settings_form()`）。
> 補完・チャットは **OpenAI 互換 API だけで自前実装**しており、外部の AI 拡張
> （jupyter-ai 等）には依存しない。

## どれを使う？（早見表）

| やりたいこと | 使うもの |
|--------------|----------|
| セルでコードを書く補助がほしい | ① コード補完 |
| 質問・コード生成を対話で | ② チャット（`%%llm` / `chat_panel`） |
| 表(Excel/CSV)を**集計・計算・条件抽出** | ⑦ `TableQA`（text-to-pandas） |
| **1文書に散文も表もある**（質問で自動に使い分け） | ⑧ `DocQA` |
| 文書をざっと検索したい | ③ `build_rag` |
| 1〜数本の文書を**ページ出典つき**で引く | ④ `PagedRAG` |
| 規程・ハンドブック・論文を**構造・用語の関係まで**踏まえて深掘り | ⑤ `BookRAG` |
| **複数論文を横断**して比較・表の数値比較・図比較 | ⑥ `MultiPaperRAG` |
| **別々に作った索引**（年度フォルダ等）を組み合わせて調べる | ⑨ `MultiRAG` |
| ブラウザの**ワンストップUI**（検索/要約/レポート/数値抽出/グラフ） | ⑩ llmlab Studio（`python -m llmlab.app`） |
| **目標を投げて放置**（計画→実行→検証→再試行 を自動で回す・定期実行・Webhook・人間承認） | ⑪ llmlab Loop（`python -m llmlab.loopsys`） |
| **調査依頼を投げてレポート化**（目次→章ごとに M365 Copilot で調査→統合。指示を擬似GEPAで改良） | ⑫ Copilot Research（`python -m llmlab.copilotresearch`） |

> RAG（③④⑤⑥）は埋め込み API（`/v1/embeddings`）が要る。①②はチャット API だけで動く。
> サーバに埋め込みが無い場合は `configure(embed_provider="local")` でローカル埋め込みも可。

## ノートブック（動かして学ぶ）

| ファイル | 内容 |
|----------|------|
| `notebooks/00_overview.ipynb` | **総合ガイド**（接続設定→各機能を一通り） |
| `notebooks/01_quickstart_chat.ipynb` | 接続設定・コード補完・チャット |
| `notebooks/02_rag.ipynb` | 汎用 RAG（`build_rag`） |
| `notebooks/03_pagedrag.ipynb` | PagedRAG / DocRAG（ページ出典つき） |
| `notebooks/04_bookrag.ipynb` | BookRAG（BookRAG-inspired / 軽量版） |
| `notebooks/05_multipaper.ipynb` | MultiPaperRAG（複数論文の横断比較） |
| `notebooks/06_tableqa.ipynb` | TableQA（表の集計・計算 / text-to-pandas） |
| `notebooks/07_docqa.ipynb` | DocQA（散文=RAG / 表=TableQA の自動振り分け） |
| `notebooks/08_copilot_research.ipynb` | Copilot Research（M365 Copilot × 擬似GEPA・目次→章別リサーチ→統合）の使い方 |

---

## セットアップと起動

```bash
# 1. このプロジェクトへ移動
cd jupyter-local-llm

# 2. 仮想環境を作って依存をインストール（初回だけ）
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e .                    # もしくは: pip install -r requirements.txt

# 3. JupyterLab を起動（ブラウザが開く）
jupyter lab
```

あとはノートブックで接続情報を入力し（下記）、`%%complete` / `completion_panel()` /
`%%llm` / `chat_panel()` を使う。外部拡張のインストールや設定は不要。

### 追加機能の任意依存（必要なときだけ）

基本の `pip install -e .` で①〜⑤の中心機能は動く。次の機能は任意依存:

```bash
pip install -e ".[tables]"           # MultiPaperRAG の表抽出（PDF, pdfplumber）
pip install -e ".[office]"           # Word(.docx)/Excel(.xlsx) の本文・表
pip install -e ".[figures]"          # 図理解 pics=True（pymupdf）＋ 画像対応モデルが必要
pip install -e ".[local-embeddings]" # サーバに /v1/embeddings が無い場合のローカル埋め込み
pip install -e ".[sandbox]"          # TableQA の本格サンドボックス（RestrictedPython）
pip install -e ".[ocr]"              # スキャンPDF の OCR / 版面解析（pymupdf + pytesseract）※要 Tesseract 本体
pip install -e ".[rerank]"           # BookRAG のローカル rerank（CrossEncoder）
pip install pandas                   # Comparison.to_df()
# まとめて:
pip install -e ".[tables,office,figures,local-embeddings,sandbox,ocr,rerank]"
```

**高精度化オプション（任意）**
- **スキャンPDF/版面解析**: `BookRAG().add_book("scan.pdf", ocr="auto", layout="auto")`
  — pymupdf のフォントサイズで見出し階層を判定し、テキストの薄いページは OCR。
  `layout="mineru"` で MinerU(magic_pdf) 導入時はそれを使用。OCR は Tesseract 本体
  （日本語は `jpn` 言語データ）が別途必要。
- **rerank**: `BookRAG(reranker="local")`（CrossEncoder）/ `reranker="endpoint"`（`/v1/rerank`）
  / 既定 `"cosine"`（埋め込み）。検索（Text_Reasoning）の精度が上がる。
- **TableQA サンドボックス**: RestrictedPython 導入時は AST レベルで import・dunder 属性・
  危険構文をコンパイル段階で禁止（未導入時は builtins 最小化 + deny-list にフォールバック）。

> **VLM を使わない場合**: `MultiPaperRAG(pics=False)`（既定）なら VLM も pymupdf も一切
> 呼ばれず、埋め込みベースの検索だけで動く（＝v1 と同じ挙動）。図理解が要るときだけ
> `pics=True` にする。

---

## 使い方

### 接続設定（最初に1回 / セッションごと）

ノートブックの先頭で接続情報を入力する。

```python
import llmlab
llmlab.settings_form()          # フォームで入力（API Key はマスク表示）
```

またはコードで直接:

```python
llmlab.configure(
    base_url="http://localhost:8000/v1",
    api_key="...",
    model="your-model-name",
    embed_model="your-embedding-model",   # RAG 用（省略時は model を流用）
)
```

### ① コード補完（自前実装・jupyter-ai 不要）

OpenAI 互換 API だけでコードを補完する。関数・マジック・UI の3通り。

```python
# 関数として
from llmlab import code_complete
code_complete("def fib(n):\n")                       # 続きのコードを返す
code_complete("def f(", suffix="):\n    pass")        # fill-in-the-middle（中央補完）
```

```python
%load_ext llmlab.complete
```
```
%%complete
def quicksort(arr):
```
`%%complete` はセルのコードを補完し、**「元コード＋補完」を編集可能な新規セルとして下に挿入**
する（`--no-insert` で挿入なし、`--lang sql` で言語指定）。

```python
import llmlab
llmlab.completion_panel()      # 入力欄＋「補完」ボタンの UI
```

#### 入力中のゴーストテキスト補完（任意・JupyterLab 拡張）

セルに入力している最中に続きを薄い文字で提案し `Tab` で確定する Copilot 風の補完は、
JupyterLab のフロントエンド拡張が必要（純 Python では不可）。同梱の拡張
`labextension/`（`jupyterlab-llmlab-completer`）を**一度ビルド**すれば使える。

```bash
cd labextension
pip install -e .
jupyter labextension develop . --overwrite
jlpm build
```
補完は**アクティブなカーネル経由**で動くため、ノートブックで `llmlab.configure(...)` した
設定をそのまま使う（追加設定不要）。詳細・有効化手順は `labextension/README.md`。

### ② チャット（マジック / パネル）

```python
from llmlab import complete
complete("pandas で CSV を読み込むコードを書いて")     # 単発
```

```python
%load_ext llmlab.chat
```
```
%%llm
この関数をベクトル化して高速化して
```
`%%llm` は会話履歴を保持する。`%%llm --new` でリセット。

```python
import llmlab
llmlab.chat_panel()            # ノートブック内のチャット UI（送信/クリア）
```
→ 詳細は `notebooks/01_quickstart_chat.ipynb`

### ③ RAG

`docs/` に資料を置いて:

```python
engine = llmlab.build_rag("./docs")
print(engine.query("この資料の要点は？"))
```
インデックスは `./storage` に保存され再利用される。`rebuild=True` で作り直し。
→ 詳細は `notebooks/02_rag.ipynb`

### ④ PagedRAG / DocRAG（文書をページ出典つきで）

文書を「**書名・ページ番号つきの出典**」で問い合わせる標準ベクトル RAG。
複数文書を1インデックスで管理し、文書単位の絞り込みもできる。

```python
rag = llmlab.PagedRAG()           # DocRAG は別名
rag.add_book("./docs/営業マニュアル.pdf", title="営業マニュアル")  # 1冊ずつ
# rag.add_books("./docs")                                        # まとめて

print(rag.ask("返品の手順は？"))                  # 回答＋ページ出典を表示
print(rag.ask("料金体系は？", title="営業マニュアル"))  # 特定文書だけに絞る
rag.books()                                        # 取り込み済み一覧
```

- 出典は `Answer.sources`（`title` / `page` / `score` / `snippet`）で構造化取得も可能
- インデックスは `./storage/books` に永続化。全消去は `rag.reset()`
→ 詳細は `notebooks/03_pagedrag.ipynb`

### ⑤ BookRAG（BookRAG-inspired / 軽量版・arXiv:2512.03413 に着想）

論文 *BookRAG: A Hierarchical Structure-aware Index-based Approach for RAG on Complex Documents*
の手法を OpenAI 互換エンドポイント上で再現した実装。**構造の濃い長尺文書**（ハンドブック・規程・論文）向け。

```python
book = llmlab.BookRAG()
book.add_book("./docs/handbook.pdf", title="Handbook")  # BookIndex を構築
book.info()                                              # ノード/エンティティ/関係数

ans = book.ask("How does X differ from Y?")
print(ans)              # 回答 + 分類/プラン + 根拠ノード（書名・ページ・G/Tスコア）

book.tree()             # 構築された木を ASCII アートで確認（構造のデバッグに）
# Handbook
# ├─ [S1] 第1章 概要 p.1
# │   ├─ (Text#2 p.1, 812字) 本章では…
# │   └─ (Tbl#5 p.3) モデル | 精度 | 速度
# └─ [S1] 第2章 手順 p.4
book.tree(show_entities=True)   # ノードごとの紐づきエンティティ数も表示
```

**仕組み**:
- **BookIndex `B=(T,G,M)`** … 文書から論理階層の **木 T**（Section/Text/Table/Image）を抽出し、
  各ノードから **KG G**（エンティティ＋関係）を構築。**GT-Link M** がエンティティをノードへ対応付ける。
  名寄せは論文の **Gradient-based Entity Resolution（Algorithm 1）** を実装（しきい値 `g=0.6`）。
- **エージェント検索** … クエリを **single-hop / multi-hop / global** に分類し、Operator
  （Extract・Decompose・Select_by_Entity/Section・Filter_*・Graph_Reasoning(PageRank×GT-Link)・
  Text_Reasoning・**Skyline_Ranker**・Map/Reduce）を組み合わせて実行。

**速度（取り込みは LLM 抽出が走るため重い）— 既定で高速側に振っている**:
- 本文は段落ごとでなく **章単位のチャンク**（`chunk_chars`、既定 1500）→ LLM 呼び出しを大幅削減
- 取り込みノードに **上限**（`max_nodes`、既定 300。超過は警告して打ち切り）
- 名寄せの LLM 判定は **既定 OFF**（`er_use_llm=False`）。見出し判定も既定ヒューリスティック
- **進捗バー**（tqdm）で「解析→見出し→木→抽出→名寄せ→保存」の各フェーズを表示
- 精度を上げたいとき: `BookRAG(er_use_llm=True)` / `add_book(use_llm_sections=True, max_nodes=...)`

```python
book = llmlab.BookRAG(chunk_chars=1500, max_nodes=300, er_use_llm=False)
# max_workers は既定 None = 自動セーフモード（対象50ノード以下: 最大2並列 / 超: 1並列）。
# int を明示すると **その値がそのまま使われる**（旧版は50ノード超で1並列へ強制していた）。
# 3以上はローカルLLMサーバの同時処理耐性に注意（例: 強いサーバなら max_workers=8）。
book = llmlab.BookRAG(chunk_chars=1500, max_nodes=300, max_workers=8, er_use_llm=False)
```

**対応ファイル形式**:
- **.md / .markdown（最良）** — 見出しから階層を正確に構築
- **.pdf** — テキスト層をヒューリスティックで解析（スキャンPDFは不可）
- **.docx（良好）** — 見出しスタイル(Heading n)から階層を復元、表は Table ノードに（要 `python-docx`）
- **.pptx / .xlsx（一応可・低精度）** — 取り込み時に警告を表示。階層/散文が無いため木・知識グラフの
  精度が落ちる。推奨: PowerPoint→検索は PagedRAG、Excel→計算は TableQA・検索は PagedRAG・混在は DocQA
  （要 `python-pptx` / `openpyxl`）
- .txt 等 — 段落を本文として取り込み

**論文との差分と“論文最接近”プリセット**:
既定は速度優先の簡略構成（見出しヒューリスティック・コサインER・VLMなし）。
オプションを全て有効にすると論文構成にほぼ一致する:

```python
book = llmlab.BookRAG(
    er_use_llm=True,        # Algorithm 1 の LLM 名寄せ判定
    reranker="endpoint",    # Rerank model R（ER と Text_Reasoning 両方に使用）
    vlm=True,               # 図を VLM が読解して Image ノード化（画像対応モデルが必要）
    # vlm_model="your-vision-model",   # 通常のローカルLLMのみなら vlm=False のまま
)
book.add_book("paper.pdf", use_llm_sections=True, layout="mineru", ocr="auto")
```
- 表は v_table エンティティ + ヘッダを ContainedIn で構造化（論文 4.3.1）
- Section Filtering は確定済み上位節をバッチ間で持ち回り（論文 4.2.2）
- global 集計は件数が多いとき Map（バッチ分析）→ Reduce（論文 5.3）
- 残る差分: 版面解析の既定は MinerU でなく pymupdf（`layout="mineru"` で切替可）

> **③/④ と ⑤ の使い分け**: 雑多な文書を手早く検索 → ③ `build_rag`。文書をページ出典つきで
> 引く → ④ `PagedRAG`。**階層・表・横断参照が重要な複雑文書で精度を取りに行く** → ⑤ `BookRAG`。
> BookRAG は取り込みが重いので、速度優先なら ③④ で十分なことも多い。
→ 詳細は `notebooks/04_bookrag.ipynb`

### ⑥ MultiPaperRAG（v2 / 複数論文の横断比較）

複数の論文を **「広く探す → 論文ごとに深掘り → 突き合わせて比較」** で横断比較する
オーケストレーション層。**PDF / Word(.docx) / Excel(.xlsx)** を入力でき、図理解・
エンジン/探索の切替・DataFrame 出力に対応。

```python
mp = llmlab.MultiPaperRAG(
    deep_engine="paged",       # "paged"(速い) / "book"(BookRAGで構造的に深掘り)
    locate_strategy="search",  # "search"(横断検索) / "summary"(要約でLLM選別) / "all"(全件)
    pics=False,                # True で PDF ページ画像を VLM に渡し図・グラフを理解
    vlm_model=None,            # pics=True 時の画像対応モデル名（省略時は model）
)
mp.add_papers("./papers")                          # PDF/Word/Excel をまとめて取り込み

cmp = mp.compare("提案手法の精度を論文間で比較して")    # 探す→深掘り→比較
print(cmp)
cmp.to_df()                                          # 論文ごとの結果を pandas DataFrame に

print(mp.compare_table("ImageNet accuracy"))         # 表の数値を横断で比較表に
print(mp.compare_figures("各論文のグラフの傾向を比較")) # pics=True 時、図の説明を横断比較
```

**切替の要点**
- `deep_engine`: 深掘りを ④PagedRAG（既定・速い）か ⑤BookRAG（構造・関係まで踏まえる・重い）で
  - `deep_engine="book"` のとき、⑤の高速化（チャンク化・max_nodes・er_use_llm=False・進捗バー・
    タイムアウト）を**そのまま継承**。取り込みは `add_paper` 時に構築（初回 compare で突然重くならない）。
    調整は `MultiPaperRAG(deep_engine="book", book_kwargs={"chunk_chars":2000,"max_nodes":150})`
- `locate_strategy`: 候補論文の選び方（横断検索／要約でLLM選別／全件）
- `pics=True`: PDF を画像化して VLM が図を読む（`compare`/`compare_figures` で活用）

**文書間検索の多様化（v0.5.1〜）**: `locate_strategy="search"` は「全チャンクから top-k を
取る」方式だと1文書のチャンクが上位を独占して候補が偏っていた。現在は **doc_id 単位で候補を
集約**する（広めに `candidate_chunk_k` チャンクを取得 → 文書ごとに group by → 文書スコア=最大
または上位平均 → 上位 N 文書）。`chunks_per_doc`（文書ごとに使うチャンク数）で調整できる。
各文書には安定な `doc_id`（絶対パス由来。同名ファイルでも衝突せず、title に関係なく再取り込みは
冪等）が付き、`storage/multipaper/documents/{doc_id}.json` に中身（チャンク）が保存され個別確認
できる。低レベルAPI: `PagedRAG.rank_documents(q, candidate_chunk_k=, top_n=, chunks_per_doc=)` /
`PagedRAG.query(q, doc_id=...)` / `PagedRAG.document(doc_id)`。

**必要な任意依存（未導入なら該当機能のみスキップ＋案内）**
- 表抽出: `pip install pdfplumber`（PDF）、`python-docx`（Word）、`openpyxl`（Excel）
- Word/Excel 本文: `pip install "llama-index-readers-file" docx2txt openpyxl pandas`
- 図理解(pics): `pip install pymupdf` ＋ 画像入力対応モデル
- `to_df()`: `pip install pandas`
- まとめて: `pip install -e ".[tables,office,figures]"`

**v2 の割り切り**: 図理解はページ全体を VLM に渡す方式（領域検出なし）。複雑な結合セルの表は
不完全な場合あり。`deep_engine="book"` は論文ごとに BookIndex を構築するため初回が重い。
→ 詳細は `notebooks/05_multipaper.ipynb`

### ⑦ TableQA（text-to-pandas / 表の集計・計算）

RAG（検索）が苦手な **集計・計算・条件抽出** を、pandas コードを LLM に生成させて解く。
Excel / CSV / DataFrame を扱える（要 `pip install -e ".[office]"`）。

```python
tq = llmlab.TableQA("売上.xlsx")          # CSV / DataFrame / {name: DataFrame} も可
ans = tq.ask("東京支店の4月の売上合計は？")
print(ans)            # 回答（自然言語）＋ 生成コード ＋ 実行結果
ans.result            # 計算結果そのもの（数値/DataFrame）
tq.code("解約率が5%を超える月は？")   # 生成される pandas コードだけ確認
```

**RAG と組み合わせる（検索 → 計算）**:
```python
# 1) どのシート/表が関係するかは PagedRAG 等で当たりをつけ、
# 2) 該当ファイルを TableQA に渡して集計する、という2段が実用的
tq = llmlab.TableQA("売上.xlsx", sheet="2024")
print(tq.ask("四半期ごとの売上平均を出して"))
```

- **使い分け**: 「特定の値・行を探す」→ RAG（PagedRAG）。「合計/平均/件数/条件抽出などの計算」→ TableQA。
- **安全性**: LLM 生成コードを実行するため、`import`/`os`/`__` 等の危険トークンを含むコードは拒否し、
  builtins を最小化した名前空間で実行する（完全なサンドボックスではない。信頼できるローカル環境向け）。
→ 詳細は `notebooks/06_tableqa.ipynb`

### ⑧ DocQA（1文書内で 散文=RAG / 表=TableQA を自動振り分け）

同じファイルの中で、**本文（散文）は PagedRAG**、**表は抽出して TableQA** に回す。
`ask()` が質問を分類し、計算・集計・条件抽出 → 表(TableQA)、説明・検索 → 本文(RAG) に
自動ルーティングする。

```python
doc = llmlab.DocQA("report.pdf")     # PDF / Excel / Word / CSV
print(doc.ask("この資料の要点を3つ"))      # → 本文RAG
print(doc.ask("売上の合計と平均は？"))       # → 表TableQA
print(doc.ask("四半期の推移", route="table"))  # route="rag"/"table" で強制も可
doc.table_names()                           # 抽出された表の一覧
```

- 表抽出: PDF=pdfplumber / Excel=各シート / Word=python-docx / CSV
- ルーティング: LLM 分類＋計算語ヒューリスティック。表が無い質問は自動で RAG にフォールバック
- 依存: `pip install -e ".[tables,office]"`（表抽出）＋ 本文RAG は埋め込みAPI が必要
→ 詳細は `notebooks/07_docqa.ipynb`

### ⑨ MultiRAG — 別々に作った索引を横断して調べる

PagedRAG / BookRAG の索引はフォルダ単位で自己完結しているので、
別プロセス・別日に作ったものを後から組み合わせられる
（例: 2014年フォルダの索引 + 2015年フォルダの索引）。

```python
ws = llmlab.MultiRAG(["./storage/2014", "./storage/2015"])  # 種類は自動判別
print(ws.ask("売上高の推移は？"))       # 索引ごとに調べて突き合わせ（横断QA）
print(ws.summarize())                   # 横断要約
print(ws.report("年度比較レポート"))     # Markdown レポート生成
ex = ws.extract("各年の売上高と利益")    # 数値抽出 → ex.to_df() で DataFrame
llmlab.MultiRAG.discover("./storage")   # フォルダ内の索引を自動検出
```

- 各索引はそれぞれの方式（paged=ベクトル検索 / book=エージェント検索）で調べ、
  結果を LLM が突き合わせて最終出力を作る（索引名を明示して回答）
- 回答には「── リファレンス（該当箇所） ──」として元ファイルの**絶対パス**と
  ページを表示（v0.3.1 以降に取り込んだ索引）
- **注意**: 索引ごとに順番に調べるため、処理時間はほぼ索引数に比例して長くなる
  （選択が3個以上、または book 索引を含むときは警告を表示）
- 組み合わせる索引は**同じ埋め込みモデル**で作られている必要がある

よく使う索引フォルダは**ピン留め**できる（`~/.llmlab/pins.json` に永続化。
接続情報と違い秘匿情報ではないため、再起動後も残る）:

```python
llmlab.pin_index("./storage/2014")      # ピン留め（Studio では📌ボタン）
llmlab.pinned_indexes()                 # ピン一覧（消えたフォルダは kind="missing"）
ws = llmlab.MultiRAG.pinned()           # ピン留めした索引だけで横断
llmlab.unpin_index("./storage/2014")    # 外す
```

### ⑩ llmlab Studio — ブラウザのワンストップUI

検索/QA・要約・レポート生成・数値抽出・グラフ作成を1画面で行う
ローカルWebアプリ（追加インストール不要・標準ライブラリのみ）。

```bash
python -m llmlab.app                 # http://127.0.0.1:8765
python -m llmlab.app --port 9000 --root ./storage
```

ノートブックからは `llmlab.launch_app()` でバックグラウンド起動。

- 索引フォルダを自動検出し、✓ で検索対象を選ぶ（増やすと時間がかかる旨を警告表示）
- **＋ 索引を作成**: 文書フォルダのパスと索引名を入れて「作成開始」するだけで
  フォルダ→索引化（PAGED/BOOK 選択、進捗バー付き。既存索引名なら追記）。
  Python からは `llmlab.build_index("./docs/2016", "./storage/2016")`
- **📌 ピン留め**: よく使う索引を先頭に固定（再起動後も残る。root 外のピンも表示）
- **🕘 履歴**: 過去の質問をクリックすると質問・アクション・索引の選択まで復元
- **プリセット質問**: 「要点を3行で」「主要な数値を抽出」等をワンクリック入力
- 進捗はプログレスバー + **経過秒数**でリアルタイム表示。Ctrl+Enter で実行
- 数値抽出は 表ビュー + CSV 保存 + 棒/折れ線グラフ（SVG、凡例・ツールチップ付き）
- 結果の下に 📎リファレンス（元ファイルの絶対パスリンク + パスコピー）
- 前回の root・選択・質問はブラウザに記憶され、次回開いたとき復元される
- 接続設定に**接続テスト**ボタン（/v1/models を叩いて疎通と利用可能モデルを確認）
- 接続情報（APIキー等）は UI から入力し**プロセスメモリのみ**に保持(ファイル保存なし)。
  127.0.0.1 のみに bind し外部公開しない
- **文書管理ビュー（ヘッダの「文書管理」）**: ⑬ IndexManager を GUI から操作する。
  文書追加（index_mode 選択。**パスにフォルダを指定すると一括取り込み** — 1ファイル=
  1文書で個別 doc_id、失敗は続行して集計）・文書一覧（doc_id/モード/状態/chunks/graph）・
  詳細（JSON/チャンク/セクション）・再構築・削除に加え、**回答生成 / 要約 / チャンク検索**
  の3アクション（`対象文書数`/`文書内チャンク`/`最大チャンク`/`BookRAG(graph)を使う`）。
  「要約してください」のような依頼文にも応え、一覧の ✓ で対象文書を絞れる。
  graph 未作成の文書に BookRAG 検索を要求しても落とさず通常RAGにフォールバックし、
  その旨を各文書に表示する。**コレクション/タグのチップ**で検索範囲を絞り込み
  （フォルダ取り込みでコレクション+自動タグが付く。サブフォルダ再帰も選択可）、
  グラフ構築は**負荷プリセット（安全/標準/高速）**と**層別ステータス**
  （検索/構造/グラフ）表示つき。グラフだけ失敗した文書は「文書は利用可能
  （グラフのみ失敗）」と表示され、**「グラフ再開」**でチェックポイントから
  続きだけ再実行できる。進捗には**残り時間の予測**（フェーズごとの実測レート）
  が出る。

### ⑬ IndexManager — index_mode で速度と精度を選ぶ文書間RAG（ローカルLLM実用重視）

文書投入時の LLM 処理量を **index_mode** で選ぶ。既定は高速な `fast`。BookRAG Full 相当の
`graph`（Entity/Relation 抽出）は**明示時だけ**動く高コスト拡張。`graph` 未作成でも
`fast`/`hierarchy` の検索は動く。

| index_mode | 何を作るか | 速度 | 推奨用途 |
|---|---|---|---|
| `fast`（既定） | doc_id + チャンク + 埋め込み | 速い | 通常の文書間RAG。まずこれ |
| `hierarchy` | 見出し/セクション階層 + チャンク（抽出なし） | 中 | 構造の濃い規程・ハンドブック |
| `graph` | 上記 + Entity/Relation 抽出（BookRAG Full 相当） | 低速 | 用語の関係まで辿りたいときだけ |

```python
im = llmlab.IndexManager()                       # 既定 ./storage/index
im.add_document("./docs/2024規程.pdf")            # fast（既定・高速）
im.add_document("./docs/規程.pdf", index_mode="graph")   # 明示時だけ重い抽出
r = im.add_folder("./docs/2024")                  # フォルダ一括（1ファイル=1文書、失敗は続行）
im.add_folder("./docs/2024", recursive=True,      # サブフォルダも（フォルダ名は自動タグ）
              collection_name="2024規程集", tags=["規程"])
im.collections(); im.all_tags()                   # コレクション/タグの一覧
im.documents()                                    # doc_id 単位の一覧（title/status/mode…）
im.document(doc_id)                               # メタ + status + チャンク + 木の要約
res = im.search("退職金は？", document_top_n=8, chunk_top_k_per_doc=4)
res = im.search("退職金は？", collection_ids=[r["collection_id"]])  # 範囲を限定
res = im.search("退職金は？", doc_ids=[id1, id2, id3])  # 明示選択＝全件対象（切り捨てない）
for h in res: print(h.title, h.doc_id, h.score, len(h.chunks))
print(im.ask("退職金の計算方法は？"))              # 回答を生成（要約・比較などの依頼文もOK）
print(im.summarize())                              # 文書ごとに要約 → 統合要約
print(im.summarize("リスク面を中心に", tags=["規程"]))  # 観点・対象の指定
im.rebuild(doc_id, index_mode="hierarchy")        # 作り直し（force 相当）
im.build_graph_only(doc_id)                       # graph 層だけ再構築（チェックポイント再開）
im.delete(doc_id)
```

- **doc_id は内容ハッシュ**。title/ファイル名は識別子にしない（同名・版違い・別ファイルを区別）。
- 文書ごとに JSON を個別保存: `storage/index/{docs,chunks,status}/{doc_id}.json` と
  `bookindex/{doc_id}/`（hierarchy/graph のとき）。確認・再構築・削除ができる。
- **キャッシュ/差分更新**: 同じ doc_id・同じ content_hash・同じモードで ready なら再抽出せず
  `skipped`。作り直しは `force=True`（GUI では「再構築」）。
- **status**: `pending`/`running`/`ready`/`failed`/`skipped`。失敗は握りつぶさず
  `status/{doc_id}.json` の `error` と GUI に表示。
- **検索の構造**: 範囲確定（collection=OR/タグ=AND/doc_id）→ 文書候補選定（top-N）→
  各文書内で **ベクトル候補と独立字句候補を union** →
  正規化スコアで再ランク → 文書ごとの上限 → 全体のコンテキスト予算。
  字句候補は英数トークン（規程番号・金額・型番）の完全一致 + 日本語文字2-gram で、
  ベクトル上位候補の外にある完全一致も救済する（設定:
  `vector_candidate_k_per_doc`/`lexical_candidate_k_per_doc`/`context_budget`）。
  `use_graph=True` は graph 索引がある文書のみ BookRAG 検索、無ければ通常RAGへ
  フォールバック（生成回答は `graph_answer` として根拠と分離）。
- **文書の所在（membership）と内容を分離**: 同一内容が複数フォルダにあっても
  doc_id は1つで、所在は memberships.json に記録される。一方のフォルダの
  ファイルだけを改訂しても、他フォルダに残る旧文書の索引は消えない。
- **取り込みはバッチ処理**: 埋め込み・ベクトル挿入は `ingest_batch_size`（既定32）
  件ずつ。数十MB文書でも全チャンクを一括処理しない。途中失敗は再実行時に
  掃除され二重登録しない。
- **回答生成は階層 Map-Reduce**: 文書ごとの部分回答（answered/no_info/failed を
  記録）→ 6件グループで中間統合 → 最終統合。50/100文書でも巨大プロンプトを
  作らず、どの文書も黙って落ちない。
- **ナレッジグラフの可視化**: 文書詳細の「グラフ表示」タブ（外部CDN不使用の
  SVG。検索/種別フィルタ/1〜2ホップ/上限50-200/ノード選択で根拠表示）と
  `GET /api/docs/graph-data`。安全モードで一部ノードのみ抽出した場合は
  **部分グラフ**（カバレッジ%）と明示される。
- **doc_ids は明示選択**: 指定した文書は `document_top_n` に関係なく**全件**が対象
  （重複だけ除去）。top-N は未指定時の自動選定にのみ効く。チャンクには安定
  `section_id`（見出しパスのハッシュ）と `chunk_id` が付き出典を追跡できる。
- **回答生成の予算管理**: 対象文書が多いときは文書ごとに部分回答してから統合する
  Map-Reduce（どの文書も黙って落とさない）。単一プロンプト時も文字数予算を
  文書ごとに均等配分。
- **グラフ構築の安全化**: 既定は自動セーフモード並列・100ノード上限・抽出出力 1600〜2200 トークン。
  Entity 抽出は 15 ノードごとに `graph_progress.json` へ途中保存され（atomic replace）、
  失敗後の再実行では完了済みノードを再抽出しない（`build_graph_only(doc_id)`）。
  グラフの失敗は `graph_status`/`graph_error` に分離記録され、文書の検索は生き続ける。

### ⑪ llmlab Loop — 自律ループシステム（既存機能と協調するエージェントループ）

「目標」を投げると、**プランナが次の一手を決め → ツールを実行し → 検証器が合否を判定し、
合格するまで自動で回り続ける**ローカルWebアプリ（追加インストール不要・標準ライブラリのみ）。
既存機能がそのままツールとして協調する: `rag_search`（⑨ MultiRAG）・`table_calc`（⑦ TableQA）・
`llm`（② チャットLLM）・`memory_write`（長期記憶）。

```bash
python -m llmlab.loopsys             # http://127.0.0.1:8766
python -m llmlab.loopsys --port 9100 --root ./storage
```

ノートブックからは `llmlab.launch_loop()` でバックグラウンド起動。

```mermaid
flowchart TD
    A[トリガー\nユーザー入力・スケジュール・Webhook] --> B[オーケストレータ]
    B --> C[状態ストア\n短期状態・長期記憶・実行履歴]
    B --> D[プランナ/ルータ]
    D --> E[実行器\nLLM・ツール・サブエージェント]
    E --> F[外部システム\n索引DB・Excel/CSV・LLM API]
    F --> G[結果]
    E --> G
    G --> H[検証器\nガードレール・LLM判定・人間承認]
    H -->|合格| I[停止・成果物確定]
    H -->|再試行| B
    H -->|人間へ| J[エスカレーション]
    J --> B
    C --> B
    G --> C
```

- **トリガー3種**: UI からの実行 / **スケジュール**（n分ごとの定期実行）/ **Webhook**
  （`POST /api/webhook` — CI・監視・別アプリから起動。UI に curl 例つき）
- **パイプラインの可視化**: 上図と同じ構成のノードが実行に合わせて点灯し、
  再試行・エスカレーションの流れがそのまま見える
- **RAGモード（検索特化ループ / CRAG・Self-RAG 型）**: クエリ書き換え→横断検索→関連性グレード→
  （不足なら書き換えへ戻る）→出典つき生成 の固定フロー。検証器は出典チェック（[番号] 引用必須）+
  忠実性判定（根拠への裏付け）。UI に「RAG インナーループ」の進行が表示される
- **検証モード3種**: 自動（ガードレール + LLM判定）/ ガードレールのみ（空・長さ・禁止語）/
  **人間承認（HITL）** — 合格後に UI で承認・差し戻し（コメントはプランナへ渡る）
- **再試行とエスカレーション**: 差し戻し理由を次の計画へフィードバック。
  連続で失敗すると人間へエスカレーションし、指示を受けて再開
- **状態ストア**: 長期記憶（`~/.llmlab/loop/memory.json`）は次回以降の実行に自動で注入され、
  実行履歴（`runs.json`）は UI から再実行できる
- **デモ実行**: LLM 未接続でも台本でループ全体（再試行→承認→確定）を体験できる
- Studio と同じ方針: 標準ライブラリのみ・127.0.0.1 のみ・接続情報はプロセスメモリのみ・SSE で
  リアルタイム配信。詳細は `LOOP_SYSTEM.md`

---

### ⑫ Copilot Research — M365 Copilot × 擬似GEPA リサーチ

**調査依頼を投げると、LocalLLM が目次（章立て）を設計し、各章を M365 Copilot の
リサーチエージェント（Researcher）経由で調べ、1 本のレポートに統合する**ローカル Web アプリ
（追加インストール不要・標準ライブラリのみ）。章に投げる「リサーチ指示」は **擬似GEPA
（Reflective Prompt Evolution + Pareto 選択）** で反復改良する。

```bash
python -m llmlab.copilotresearch          # http://127.0.0.1:8767
python -m llmlab.copilotresearch --port 9200
```

ノートブックからは `llmlab.launch_copilot_research()` でバックグラウンド起動。

```mermaid
flowchart TD
    A[調査依頼] --> B[目次設計\nLocalLLM]
    B --> C{擬似GEPA ループ}
    C --> D[章リサーチ\nM365 Copilot Researcher]
    D --> E[採点\nLLM 審査<br/>網羅/具体/出典/適合]
    E --> F[内省・指示進化\nReflective mutation]
    F --> G[Pareto 選択\n章ベクトルで非劣な親]
    G --> C
    C -->|予算到達| H[勝ち指示で全章を確定リサーチ]
    H --> I[統合レポート\nLocalLLM]
```

- **擬似GEPA**: 最適化対象は「各章プロンプトに共通で差し込むリサーチ指示文」。章を
  minibatch で評価して章ごとのスコア・ベクトルを取り、弱い章のトレース＋審査フィードバックを
  LLM に内省させて指示を変異、章ベクトル上の **Pareto フロンティア**から次の親を選ぶ
  （全体最良でなくても、ある章で最良の候補は生き残る＝多様性を保つ）。UI に候補の系譜・
  Pareto バッジ・スコア推移曲線が出る。
- **M365 Copilot コネクタ 4 種**（差し替え可能・`m365copilot.py`）:
  - `bridge`（**既定・確実**）: 各章のプロンプトを画面に出す → 人が M365 Copilot に貼り、
    回答を貼り戻す（自動化/APIが塞がれた社内環境でも動く）
  - `selenium`: Edge で M365 Copilot のリサーチツールを操作する（`src/llmlab/m365_edge.py`）。
    同じリポジトリの **copilot-bridge（実機で作業完遂まで確認済み）が実機で踏んだ不具合への対処**を
    取り込んでいる（下の「実機で動かなかった原因と修正（v0.10.0）」）。入口は Copilot のチャット画面
    （`chat_url`、既定 `https://m365.cloud.microsoft/chat/?auth=2`）で、**「リサーチツール」と書かれた項目を
    表示名で探して押し**、その後アプリ画面の案内で人が 1 回だけ確認して「準備完了」を押す。残り
    （送信→「長い, 5 ページ以上」→go ahead→完了待ち→回答の読み取り）は自動。章は**同じチャットで続けて**
    調べる（前の章の文脈も引き継ぐ）。
    設定: `agent_select`（`assist`=自動で押してから確認〈既定〉/ `manual`=自分で選ぶ / `auto`=自動のみ）、
    `entry`（`chat`〈既定〉/ `office`=原文スクリプトの office.com → メニュー → 絶対 XPath）、`chat_url`、
    `session_mode`（`same_chat`〈既定〉/ `per_chapter`）、`researcher_url`（任意。リサーチツールを開いた
    状態の URL を直接開く）、`driver_path`（既定 `C:\Driver\edgedriver_win32\msedgedriver.exe`。無い・版が
    合わないときは Selenium Manager で取り直す）、`total_timeout_sec`（既定なし。画面の「中止」で止まる）。
    セレクタ/XPath は `m365_user_script.py` 上部の定数を直接編集。**失敗時はブラウザを開いたまま**にし、
    画面の写真・状態・記録を `~/.llmlab/copilot_debug/<日時>/` に保存する（エラー文に保存先が出る）。
    **🩺 実機診断**（GUI のボタン / `SeleniumConnector(...).diagnose()`）で、起動 → チャット画面 → 入力欄 →
    短い送受信 → リサーチツールの項目 のどこで止まるかを確かめられる。`pip install "llmlab[selenium]"`
    （selenium + pyperclip）。**Researcher は 1 章数分〜十数分**かかるので擬似GEPA の予算は 0〜1 推奨
  - `graph`: 任意の HTTP エンドポイント（Microsoft Graph / 社内 Copilot プロキシ）へ Bearer POST。
    プロンプト/回答の JSON パスは設定可能
  - `demo`: モック（指示が濃いほど回答も濃くなり、擬似GEPA の改善が見える）
- **便利機能**: 目次の**人手編集**（生成→確認・追加/削除してから実行）／コネクタ**接続テスト**／
  各章の**出典・採点の可視化**／**Markdown レポートのコピー & ダウンロード**／
  **実行履歴**（レポート全文つき・クリックで再表示、`~/.llmlab/copilot/runs.json`）
- **並行実行**: 複数のリサーチを同時に走らせても各 run は独立（候補IDも run ごとに採番）。
  ただし `selenium` を同時に使う場合だけは run ごとに別 `user_data_dir` を指定すること
  （Chrome は 1 プロファイルを同時に開けないため）。demo / bridge / graph は同時実行可
- **デモ実行**: LLM も M365 も未接続で 目次→擬似GEPA→統合 を一通り体験できる
- Studio / Loop と同じ方針: 標準ライブラリのみ・127.0.0.1 のみ・接続情報はプロセスメモリのみ・
  SSE でリアルタイム配信

#### 実機で動かなかった原因と修正（v0.10.0）

v0.9.3 は実機で動かなかった。実機を直接見られないため、同じリポジトリの copilot-bridge が実機
（Windows + Edge + M365 Copilot）で踏んだ不具合の記録と照らし合わせ、当てはまるものをすべて直した。

| # | 実機で起きること（copilot-bridge の記録） | v0.9.3 の動き | v0.10.0 |
|---|---|---|---|
| 1 | JS の `navigator.clipboard.readText` は自動操作中に権限待ちで戻らない／スレッドから tkinter を呼ぶと固まる | pyperclip が無いと JS → tkinter の順に試す（リサーチはスレッドで動く）→ **回答のコピー後に固まる** | pyperclip → 画面の文字（DOM）の 2 段。tkinter はメインスレッドのときだけ |
| 2 | コピー直後のクリップボードに前の文字が残る | そのまま読む（前の章の本文を返しうる） | 空にしてから押し、新しい文字を待つ。利用者の文字は戻す |
| 3 | `send_keys` で日本語が `?` に化ける・長文が遅い | 章の指示を `send_keys` で送る | `execCommand('insertText')` → 貼り付け → `send_keys` の順。入ったか確かめる |
| 4 | 入力欄が iframe の中・id が変わる | 最上位の文書で id だけを探す | 全タブ × 最上位と iframe × 既定の id → 代わりのセレクタ → 入力欄らしい要素 |
| 5 | 「エージェント一覧の 1 番目」の絶対 XPath が別のエージェントを開く | office.com のメニューを XPath で押し、人の確認で補う | copilot-bridge の入口（チャット画面）で**「リサーチツール」を表示名で探して押す**。選択状態も確かめる |
| 6 | Edge の自動更新で msedgedriver と版がずれる | 起動失敗の例外だけ | 版を表示してずれを警告。起動に失敗したら Selenium Manager で取り直す |
| 7 | ■ の見逃し・再読み込みの後に完了を検出できない | ■ の出現→消失だけ（上限なしなら永久に待つ） | ■ の消失、または新しいコピーボタンが増えて ■ が無い、で完了。1 分ごとに経過を表示・中止できる |
| 8 | 接続切れ（not connected to DevTools） | 例外の文だけ | 切れたと分かる文にし、次の章は Edge を開き直す |
| 9 | どこで止まったか分からない | 例外の文だけ | 段階名・画面の状態（サインイン画面か等）を文にし、画面の写真と記録を保存 |

確かめ方: `tests_e2e/test_copilot_edge_mock.py` が、模擬 Copilot 画面（エージェント一覧の 1 番目は
アナリスト・iframe の中の入力欄・id の違う入力欄・長さの選択肢・go ahead・■）を**本物のブラウザ**で通す
（msedgedriver が無い環境でも動くよう、Playwright の Chromium を Selenium と同じ呼び方で操作する）。
実際の M365 テナントでの確認はまだ。うまく動かないときは GUI の **🩺 実機診断** を押し、✕ の付いた段階の
説明と `~/.llmlab/copilot_debug/` の記録（画面の写真・page.json・log.txt）を見る。

---

## トラブルシューティング

### フォーム/パネルが表示されず `VBox(...)` というテキストだけ出る

ipywidgets が**描画できない環境**で実行しています。よくある原因と対処:

```python
import llmlab
llmlab.doctor()      # 環境を診断（カーネル種別・依存・原因と対処を表示）
```

- **ブラウザのノートブックで実行していない**（ターミナル IPython / `jupyter console` /
  nbconvert 実行など）→ `jupyter lab` をブラウザで開き、そのノートブックのセルで実行する。
- **ipywidgets がカーネルと別環境**（version 不一致・未インストール）→ `pip install -e .` した
  環境で `jupyter lab` を起動し、**カーネルを再起動**する。
- **フォーム無しで設定したい** → ウィジェット非対応環境では `settings_form()` は自動で
  テキスト入力に切り替わる。明示するなら `llmlab.settings_form(text=True)`、
  またはコードで `llmlab.configure(base_url=..., api_key=..., model=...)`。
- 補完・チャットは `%%complete` / `%%llm` / `code_complete()` / `complete()` のように
  **ウィジェット無しでも全機能が使える**。

### BookRAG のグラフで大半のノードが「空」になっていた（v0.9.1 以前で構築）

v0.9.2 で「抽出出力の切り詰めが空と誤分類される」問題を修正した。旧バージョンで
構築した索引は「空」がチェックポイントに完了として記録され再抽出されないため、
保存先の `storage/bookindex` と `graph_progress.json` を削除してから作り直すこと。

---

## このアプリを別リポジトリへ切り出す

`for_eigyo` 内のサブプロジェクトとして作ってあり、`jupyter-local-llm/` 配下だけで
完全自己完結している。新しいリポジトリへ独立させるには:

```bash
# 履歴ごと切り出す場合
git subtree split --prefix=jupyter-local-llm -b llmlab-only
# 別リポジトリを作って push
# git push <new-repo-url> llmlab-only:main

# 履歴不要ならフォルダをコピーするだけでも動く
```

---

## 構成

```
jupyter-local-llm/
├── pyproject.toml / requirements.txt
├── src/llmlab/
│   ├── config.py      # 接続設定（configure・settings_form）
│   ├── client.py      # OpenAI 互換クライアントの薄いラッパー
│   ├── chat.py        # Chat クラス / %%llm マジック / chat_panel
│   ├── complete.py    # コード補完（code_complete / %%complete / completion_panel / inline_complete）
│   ├── rag.py         # build_rag（LlamaIndex 汎用 RAG）
│   ├── pagedrag.py    # PagedRAG / DocRAG（標準ベクトル RAG・ページ出典つき）
│   ├── bookindex.py   # BookIndex 構築（Tree+KG+GT-Link / Gradient ER）
│   ├── bookrag.py     # BookRAG（BookRAG-inspired 軽量版・エージェント検索）
│   ├── multipaper.py  # MultiPaperRAG（複数論文の横断比較・表比較・図理解）
│   ├── tableqa.py     # TableQA（text-to-pandas / 表の集計・計算）
│   └── docqa.py       # DocQA（1文書を 散文=RAG / 表=TableQA に自動振り分け）
├── notebooks/         # 動かしながら学べるサンプル
├── labextension/      # 入力中ゴースト補完の JupyterLab 拡張（要ビルド）
└── docs/              # RAG に取り込む文書を置く（中身は git 管理外）
```

---

## 更新履歴（バージョン）

現在のバージョンはコードでは `llmlab.__version__`、Copilot Research では GUI ヘッダの
バッジ / `GET /api/status` の `version` / 起動時のコンソール表示で確認できる。

| バージョン | 内容 |
|-----------|------|
| **0.10.0** | Copilot Research の selenium を**実機向けに作り直し**（`m365_edge.py`）— copilot-bridge が実機で踏んだ不具合への対処を取り込む: クリップボード読み取りで固まらない（JS・スレッドからの tkinter を使わず DOM で読む）・前の章の文字を読まない・日本語の入力方式（execCommand → 貼り付け → send_keys）・iframe 内／id の違う入力欄・チャット画面で「リサーチツール」を表示名で探して押す・版ずれの警告と Selenium Manager での取り直し・■ を見逃しても完了を検出・中止・失敗時に画面の写真と記録を保存。GUI に **🩺 実機診断**（どの段階で止まるか）を追加し、**デザインを刷新**（ライト／ダーク・ステッパー・操作待ちカード）。模擬 Copilot 画面 × 本物のブラウザの試験を追加 |
| 0.9.3 | Copilot Research の selenium を**半自動化** — リサーチツールの選択だけアプリ画面で人が確認/代行（`agent_select`: assist/manual/auto、別タブで開いても自動で切替、`researcher_url` で直接オープン）、章は同じチャットで継続（各章で新しく出た長さ/コピーボタンだけを押す・長さの選択肢が出ない章は状況に応じて go ahead）。セレクタを `m365_user_script.py` 上部の定数に集約。Selenium の進捗を画面に表示。章別リサーチ欄が前の章を消してしまう表示不具合と、接続テストの結果が長いとボタンの文字が縦に折り返す表示不具合を修正 |
| **0.9.1** | 再監査修正 — 文書改訂のトランザクション化（新版失敗でも旧版・所在・検索が生存）・キャッシュヒット時の所在移動・タグ/membershipの整合（残存行から再計算・set_tags同期）・コレクション文書数をユニークdoc_idで集計・rebuildの所属維持・取り込みの真のストリーム化（read_text全量読込の廃止・JSONL→最終JSONストリーム生成・force失敗後の索引復旧）・Entity埋め込み128件バッチ・英数トークンの完全一致（部分文字列一致の廃止）・200文書打ち切り撤廃・グラフGUIのwindowリスナーリーク修正（pointer capture）・E2E動的ポート/skip・ruff実測クリーン（E501含む） |
| 0.9.0 | 監査修正＋ナレッジグラフ可視化 — 共有文書の改訂で他フォルダの索引を消さない（所在=membership 分離）・単一ファイルのタグ保存・スコープ AND/OR 統一（collection=OR/タグ=AND）・取り込みのバッチ化（ingest_batch_size・中途失敗の掃除・巨大テキストのセグメント読込）・グラフのカバレッジ記録（部分グラフ表示）・Map-Reduce の階層化（予算管理・50/100文書対応・文書別状態の追跡）・真のハイブリッド検索（独立字句候補との union・日本語2-gram・完全一致の救済）・ETA の phase_id 分離（フォルダ/Map 処理でも機能）・**ナレッジグラフ可視化**（graph-data API + 文書詳細のタブ + 外部依存なし SVG グラフ + 根拠の追跡ID） |
| 0.8.0 | RAG 大型改善 — doc_ids 明示選択の切り捨て廃止（選択全件が対象）・コレクション/タグ（フォルダ=コレクション・自動タグ・再帰取り込み・検索スコープ）・検索を「範囲限定→文書候補→文書内候補→ハイブリッド再ランク→予算付き文脈」へ再設計（安定 section_id・Map-Reduce 回答）・グラフ構築の安全化（1並列既定・ノード上限・チェックポイント再開・層別ステータスで失敗分離）・進捗に残り時間予測（ETA）・Studio GUI 対応（チップ/プリセット/グラフ再開/ETA） |
| 0.7.3 | selenium を**ユーザースクリプト原文の直接実行**方式へ（`m365_user_script.py` を同梱。セレクタ変更はファイル直編集・失敗時はブラウザを開いたままにして目視デバッグ可能・same_chat モードは撤去） |
| 0.7.2 | selenium に `session_mode` を追加 — **same_chat（既定）: 同一チャットで章を継続**（文脈維持・ログインは初回のみ・増えた最後のコピーを押す・「長い」が出た時だけ go ahead）/ per_chapter: 原文どおり使い切り |
| 0.7.1 | selenium コネクタを**ユーザー実証済みスクリプトの忠実移植**へ全面差し替え（Edge 固定・章ごとにブラウザ使い切り・セッション管理/独自待機ロジックを全廃。追加はクリップボード読取・エラー結果化・改行1行化のみ） |
| 0.7.0 | Copilot Research の selenium コネクタを **参照スクリプト完全準拠**に再実装（Edge 素起動・find_element 直呼び・send_keys 一発送信・停止ボタンの出現→消滅で完了検知・応答コピー→クリップボード取得）。多エージェント監査で確認された 11 件を修正（セッション死亡復帰・失敗を再試行・キャンセル即応・章の一意ID化 など）。GUI にバージョン表示を追加 |
| 0.6.1 | RAG 監査で確定した 10 指摘の修正（XSS/移行dedup/モード降格/logレース ほか） |
| 0.6.0 | RAG に index_mode（fast/hierarchy/graph）+ doc_id 中心の文書レジストリ + GUI を追加 |
| 0.5.0 | ⑫ Copilot Research 追加 — M365 Copilot（Researcher）×擬似GEPA で 目次→章別リサーチ→統合。コネクタ4種（demo/bridge/selenium/graph）・使い方ノート `08` |
| 0.4.0 | ⑪ llmlab Loop 追加 — 自律ループ（計画→実行→検証→再試行/人間承認）・RAGモード・定期実行/Webhook |

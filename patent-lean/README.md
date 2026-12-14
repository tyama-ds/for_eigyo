# Patent Lean

Lean 4（定理証明支援系）で書いた、特許分析のコマンドラインツールです。
検索式・請求項・明細書全文・特許一覧の 4 つを分析し、Patent Atlas の書き出し（プロジェクト JSON・判定 CSV）をそのまま入力にできます。

Lean を使う理由は、判定の論理を **証明つき** で持てることです。
「式 A に当たる特許は必ず式 B にも当たる」「独立項を充足しない対象は従属項も充足しない」といった結論は、
例をいくつか試した結果ではなく、Lean が検査した定理にもとづいて出します（`lake build` が通る＝証明が通っている）。

画面はありません。Patent Atlas 本体は変更せず、書き出したファイルを読むだけです。

## できること

| コマンド | 内容 |
|----------|------|
| `query check <式>` | 検索式の点検。どの特許にも当たらない式（矛盾）、外しても結果が変わらない条件を見つける |
| `query compare <式A> <式B>` | 2 つの式の関係（同値・A が狭い・A が広い・包含関係なし）を判定し、食い違う特許の例を示す |
| `query atlas <project.json>` | Patent Atlas の保存式を点検・採点し、版どうしの関係（狭くなった・広くなった）を示す |
| `claims parse <請求項>` | 請求項の引用関係（多項従属を含む）、構成要件、「前記」の先行詞を点検する |
| `claims check <請求項> --against <対象>...` | クレームチャート。対象の文章が各構成要件を含むかを照合し、請求項ごとの充足を集計する |
| `claims screen <請求項> --data <一覧>` | 特許一覧（タイトル＋要約）から、請求項に近い文献を順に並べる |
| `spec <明細書>` | 明細書全文の分析。請求項の語が本文にあるか、符号の食い違い、記載項目、課題と効果の対応、頻出語 |
| `stats <一覧>` | 件数の集計。公開年・出願人・IPC ごとの件数と、判定（必要／不要）の内訳 |

## 準備

1. Lean 4 を入れます。公式の手順（<https://lean-lang.org/install/>）で elan を入れると、
   このフォルダの `lean-toolchain` に書いた版（v4.30.0）が自動で使われます。外部ライブラリは使いません。
2. ビルドします。初回は数分かかります。

```bash
cd patent-lean
lake build
```

3. 動かします。`lake exe patent-lean` の後ろにコマンドを書きます（ビルド済みの実行ファイルは `.lake/build/bin/patent-lean`）。

```bash
lake exe patent-lean query atlas examples/patent-atlas-project.json
```

社内プロキシの内側で elan を使う場合は、シェルの `HTTPS_PROXY` を設定してください。
Windows のコンソールで日本語が乱れるときは、`--out 結果.txt` でファイルに書き出すか、`chcp 65001` を実行してください。

## Patent Atlas と連携する

1. Patent Atlas の「プロジェクトを書き出す」で `patent-atlas-project.json` を保存します（判定 CSV の `patent-labels.csv` でも可）。
2. 保存式を点検します。

```bash
lake exe patent-lean query atlas patent-atlas-project.json
```

```text
━━ 保存式 v3（改善案）━━
式
  TEXT="固体電解質" AND TEXT="電池" AND (IPC="H01M10/0562" OR F-TERM="5H029AJ06") AND (TEXT="接触抵抗" OR TEXT="接合層") AND NOT TEXT="密着性"

点検
  ✓ 矛盾はありません。
  ✓ 外しても結果が変わらない条件はありません。

取り込み済みの特許での採点
  一致 12 / 72 件
  必要の捕捉 8 / 16（50.0%）　不要の混入 0 / 18（0.0%）

前の式 v2 との関係
結論　v3 は v2 より狭い式です。v3 に当たる特許は必ず v2 にも当たります。
根拠　定理 implies_sound / hits_subset
```

3. 同じファイルを集計や先行文献スクリーニングにも使えます。

```bash
lake exe patent-lean stats patent-atlas-project.json --top 5
lake exe patent-lean claims screen examples/claims.txt --data patent-atlas-project.json
```

採点（必要の捕捉・不要の混入）は Patent Atlas の「現在の式の採点」と同じ規則で数えます
（語はタイトル＋要約の部分一致、IPC はサブクラスとメイングループが下位を含む）。
同梱のサンプルでは Patent Atlas の採点と件数が一致することを確かめています。

## 検索式の書き方

```text
(TEXT="全固体電池" OR TEXT="固体電解質") AND IPC="H01M10/0562" NOT TEXT="液系"
```

- 条件は `項目="値"`。項目は `TEXT`・`IPC`・`FI`・`F-TERM`・`CPC`。項目を省くと `TEXT` として読みます。
- `AND`・`OR`・`NOT` と括弧が使えます。`A NOT B` は「A のうち B を除く」です。Patent Atlas の式の表記はそのまま読めます。
- 引用符がシェルで扱いにくいときは、式をファイルに書いて `@ファイル名` で渡します。

```bash
lake exe patent-lean query check '全固体電池 AND 固体電解質 NOT 電池'
```

```text
点検
  ✗ この式はどの特許にも当たりません（条件が矛盾しています）。
    TEXT="全固体電池" を求めながら TEXT="電池" を除いています。TEXT="全固体電池" を含む文は必ず TEXT="電池" も含みます。
```

判定では、条件どうしの次の関係を前提として使い、結果に「前提」として表示します。

- 語：`全固体電池` を含む文は `電池` も含む（一方がもう一方を含む語）
- 分類：`H01M10/0562` が付いた特許は `H01M` や `H01M10/00` の検索にも当たる（F ターム は前方一致）

## 請求項と明細書

入力は UTF-8 のテキストです。`【請求項１】…` の形（J-PlatPat などからコピーした文章）か、行頭に「請求項1」と書いた文章を読みます。
明細書全文を渡した場合は、その中の請求項を使います。

```bash
lake exe patent-lean claims parse examples/claims.txt
lake exe patent-lean claims check examples/claims.txt --against examples/prior-art-1.txt examples/prior-art-2.txt
lake exe patent-lean spec examples/spec.txt
```

```text
━━ 対象：examples/prior-art-2.txt ━━
請求項1　○ 非充足（自分の構成要件 3 / 4）
  ✓ 1-1  正極活物質層を有する正極と、
  ✓ 1-2  負極活物質層を有する負極と、
  ✓ 1-3  前記正極と前記負極との間に配置された固体電解質層と、
  ✗ 1-4  前記固体電解質層は硫化物固体電解質を含む、全固体電池　見つからない語：硫化物固体電解質
請求項3　○ 非充足（自分の構成要件 1 / 1）
  引用する請求項1、2 のどれも充足しないため、この請求項も充足しません（定理 not_judge_child）。
```

- 「請求項1又は2に記載の…」のような多項従属は、引用先ごとの択一として読みます
  （自分の構成要件をすべて備え、引用する請求項のどれか 1 つを充足すれば充足）。
- 構成要件は「〜と、」「〜を備え、」「〜であって、」や改行で区切ります。区切りを直したいときは
  `claims parse --json` の出力を編集し、その `.json` を `claims check` に渡します。
- 照合は、構成要件から取り出した語（漢字・カタカナの連なり）が対象の文章にあるかを見ます。
  `--threshold 80` のように、語の何％が見つかれば「あり」とするかを変えられます。

`spec` は次を点検します（`examples/spec.txt` には、例としてわざと不備を入れてあります）。

```text
■ 請求項の語と明細書本文（サポートの一次チェック）
  ✗ ニオブ酸リチウム（請求項4）
  ✗ 被覆層（請求項4）
■ 請求項の形式
  △ 請求項4：「前記被覆層」の先行詞が見当たりません。
■ 符号
  △ 同じ符号に別の名称　符号 12：正極活物質層（2回）のほかに 正極合材層（1回）
  △ 符号の説明だけにある　60 外装体（本文に出てきません）
  △ 符号の説明に無い　40 接合層（本文に4回）
```

## 証明している定理

| 定理 | 内容 | ファイル |
|------|------|----------|
| `decide_valid_sound` | 「常に真」と判定した式は、どんな特許に対しても真 | `PatentLean/Logic.lean` |
| `decide_counter_sound` | 「反例あり」と返した割り当てでは、式は実際に偽 | 同上 |
| `implies_sound` | 「A ならば B」と判定したら、前提を満たすどの特許でも、A に当たれば B にも当たる | 同上 |
| `equiv_sound` | 「同値」と判定したら、当たる特許は一致する | 同上 |
| `hits_subset` | A ⇒ B なら、どんな特許の集まりでも A のヒットは B のヒットに含まれる | 同上 |
| `judgeAll_eq_expand` | 請求項の判定手続きの答えは、従属関係をすべて展開してオールエレメントルールを当てた結果と一致する | `PatentLean/Claims.lean` |
| `judge_parent` | 従属項を充足する対象は、引用する請求項のどれかを充足する | 同上 |
| `not_judge_child` | 引用する請求項をどれも充足しない対象は、従属項も充足しない | 同上 |
| `novel_child` | 引用する請求項がどの文献にも開示されていなければ、従属項も開示されていない | 同上 |
| `judge_mono` | 対象の特徴が増えても、充足していた請求項は充足のまま | 同上 |

証明の対象は「論理」の部分です。次は証明の対象ではなく、字面にもとづく目安です。

- 語が文章に含まれるかどうかの照合、構成要件への区切り、語の取り出し（形態素解析は使いません）
- 条件どうしの前提（語の包含、分類の上位・下位）が実際の検索サービスでも成り立つこと
- 数値範囲（「0.5μm以上5μm以下」など）の比較は行いません

結果は人が原文で確かめる候補です。法的な判断（新規性・進歩性・侵害・記載要件）や、検索サービスでの実際のヒットを保証するものではありません。

## 入力の仕様

- 文字コードは UTF-8（BOM 可）。Shift-JIS の CSV は UTF-8 で保存し直してください。
- CSV の見出しは日本語・英語の一般的な名前を認識します（公報番号・発明の名称・要約・出願人・IPC・FI・Fターム・公開日・判定 など）。
  判定は `keep`／`exclude`、「必要」／「不要」を読みます。
- Patent Atlas のプロジェクト JSON は `patents` と `queries` を読みます。保存式は `boolean_tree` があればそれを、
  無ければキーワード（AND）・分類（OR）・追加語（OR）・除外語（NOT）から組み立てます。
- IPC の版注記 `[2019.01]` は無視します。IPCPUB 形式（`G06F0016000000`）は未対応です。

## 構成

```text
patent-lean/
  lakefile.toml / lean-toolchain   ビルド設定（外部ライブラリなし）
  Main.lean                        コマンドの入口
  Tests.lean                       テスト（lake test）
  PatentLean/
    Logic.lean      検索式の論理と証明
    Query.lean      検索式の読み取り・表示・点検
    Claims.lean     請求項の論理と証明
    ClaimText.lean  請求項の文章の読み取り・クレームチャート
    Doc.lean        公報テキストを見出しと段落に分ける
    Spec.lean       明細書全文の分析
    Data.lean       CSV・Patent Atlas JSON の読み込み、特許と条件の照合
    Stats.lean      集計
    Render.lean     結果の表示
    Text.lean       文字の正規化・語の取り出し
  examples/         サンプル（すべて架空のデータ。DEMO-* は実在の公報番号ではありません）
```

## テスト

```bash
lake test
```

検索式の関係・点検、請求項の引用関係と充足、全文分析、CSV・JSON の読み込み、集計を確認します（60 件）。
CI（`.github/workflows/patent-lean.yml`）では Linux と Windows でビルド（＝定理の検査）とテストを実行します。

# Copilot Bridge

Microsoft 365 Copilot のチャット画面を **OpenAI 互換 API** に見せかける中継サーバ。
Codex CLI や Claude Code などのエージェント CLI の接続先をここに向けると、
Copilot を裏側のモデルとしてエージェントが動く。[orrery](https://github.com/gyroid-eth/orrery)
のようなハーネスで複数エージェント（サブエージェント）を動かすため、Edge の
ウインドウを複数開いて会話を並列に扱う。

```
orrery ─ tmux ─ Codex CLI / Claude Code        (WSL2)
                    │ OpenAI 形式 /v1/chat/completions
                    ▼
        Copilot Bridge  http://localhost:8800   (Windows)
          ├ session  : 要求が「どの会話の続きか」を見分け、差分だけ送る
          ├ protocol : ツール定義を文章にし、回答の <tool_call> を tool_calls に変換
          ├ pool     : ウインドウの割り当て・順番待ち・クリップボードの排他
          └ edge     : Selenium で Edge の Copilot を操作（ウインドウごとに別プロファイル）
```

**状態: 実機（Windows + Edge + M365 Copilot）で擬似エージェントの作業完遂を確認済み。** 次は Codex CLI の接続。

実機での実測（2026-10-16）: API 1 往復 OK、文脈の継続 OK、3 ウインドウ並列で取り違えなし、
`probe.py toolcall` は 4 往復・5 回の操作（一覧→読む×3→書く）を言い直しなしで出し、作業を完遂（1 往復 9〜17 秒）。

## 使い方

```bat
pip install selenium pyperclip
start.bat                      :: 既定: Edge 2 ウインドウ, http://127.0.0.1:8800
python server.py --backend fake  :: ブラウザ無しで API の動きだけ見る
```

設定は `config.json`（`config.example.json` を写す）、環境変数 `COPILOT_BRIDGE_*`、引数の順に上書き。
主な項目: `windows`（同時ウインドウ数）、`driver_path`（msedgedriver）、`chat_url`、`selectors`（UI 改定時に直す）。

起動時に `Chrome instance exited` で落ちる場合は、社内ポリシーでプロファイルの場所が固定されている可能性が高い。
既定（`profile_mode: auto`）では専用プロファイル → プロファイル指定なし → 素の起動の順に自動で試す
（`--profile-mode temp` / `bare` で固定もできる）。

初回起動では各ウインドウが自分のプロファイルで Edge を開く。社内 SSO が通れば自動でログインする。
通らなければ `login_timeout_sec`（既定 5 分）の間に手でログインする（2 回目以降は不要）。

### 動作確認（1 回質問する）

```bat
python tools\ask.py 自己紹介を一行で
python tools\ask.py --status
```

PowerShell の `Invoke-RestMethod -Body '…'` は日本語を ISO-8859-1 で送るため、Copilot 側に `????` と届く。
PowerShell から送るなら UTF-8 のバイト列にする:

```powershell
$json = '{"model":"copilot","messages":[{"role":"user","content":"自己紹介を一行で"}]}'
Invoke-RestMethod http://127.0.0.1:8800/v1/chat/completions -Method Post -ContentType "application/json; charset=utf-8" -Body ([System.Text.Encoding]::UTF8.GetBytes($json)) | ConvertTo-Json -Depth 5
```

サーバのコンソールには `[s1] 受信: '自己紹介を一行で'` のように届いた文字が出るので、化けていればここで分かる。

### agent-workbench から使う

[agent-workbench](https://github.com/tyama-ds/agent-workbench)（PM と作業者のチームでファイル・Office・Web を扱う
エージェント作業アプリ）の「Local / OpenAI 互換」プロファイルに、この bridge を指定できる。

| 設定 | 値 |
|---|---|
| 接続方式 | Local / OpenAI 互換（`/chat/completions`） |
| API ベース URL | `http://127.0.0.1:8800/v1` |
| モデル名 | `copilot` |
| API タイムアウト（`request_timeout_seconds`） | **900〜1800**（Copilot は 1 往復 10〜60 秒。言い直しや再起動を含めると数分かかる） |
| Local 同時リクエスト数 | bridge の `windows` と同じ（超えた分は bridge 側で順番待ち） |
| bridge の `windows` | **Copilot を使う担当の人数以上**が目安（PM ＋ 作業者 ＋ レビュー担当）。足りないと、担当が交代するたびに会話を開き直す（下の「会話を続ける仕組み」） |
| 再試行 | 既定のまま（bridge は失敗を HTTP 503 で返し、workbench は 429/503 を再試行する） |

bridge が workbench の検証規則に合わせていること:

- 非ストリーミング応答、`finish_reason` は `stop` / `tool_calls` のみ、`refusal` は返さない
- `tool_calls` の `id` は応答内で一意、`arguments` は JSON オブジェクトの文字列
- **一覧に無い操作名・壊れた `arguments` は workbench が応答ごと拒否する**ので、bridge は言い直させ、残れば弾く。
  正しい操作が 1 つも無ければ 503（再試行可能）で返す
- 会話の見分け: workbench の通常の Local プロファイルは、保存した assistant メッセージを原文のまま送り返すので、先頭一致で続きが分かる
  （Copilot Agent は自分の記録の形で送り返す。下の「呼び出し元が自分の書式を持つとき」を参照）。
  要約（auto_compact）で履歴が書き換わると bridge は新しい Copilot 会話を作って全履歴を送り直す
- 要求ヘッダ `X-Conversation-Id`（または `X-Session-Id`）があれば、指紋の推測ではなくその ID で会話を結びつける
  （workbench 側で `<作業ID>/<エージェント>` を付けてくれると確実）

送る量の目安: workbench の作業方針は最大 16,000 字、ファイル・Office のツール 14 件は本文化して約 3,300 字。
最初の送信は 20,000 字前後になる（模擬画面では 2 万字を通したが、実際の Copilot の上限は `probe.py long --chars 25000` で確認する）。
ツール結果は `max_tool_result_chars`（既定 40,000）で中央を省略する（この中継の書式を使う呼び出し元だけ。agent-workbench の Copilot Agent は自分の記録の形で送るので、ここでは省略しない）。`patch_text` の `find` は原文と一致する必要が
あるので、長いファイルを扱うときは上限を上げるか、`search_text` で範囲を絞る依頼にする。

### 書式を守らせる仕組み（普通の受け答えに戻ってしまうとき）

長い作業方針（workbench 等）の後ろに書式が埋もれると、Copilot は普通の文章で答えてしまう。そこで:

- 書式ルールを冒頭に置き、作業方針は「参考情報（ツールの呼び方は【書式】が優先）」として続け、**末尾にも念押し**を置く
- 操作が不要なときは回答の先頭に **`【最終回答】`**（英語版は `[FINAL]`）と書かせる。印も `<tool_call>` も無い回答は書式違反として
  言い直させる（`nudge_retries`、既定 2 回）。印は API の応答からは取り除く

### 会話を続ける仕組み（毎回新しい会話にならないように）

実機で、agent-workbench から使うと作業がループした。原因は 3 つあった。

1. **指示が変わるたびに別の会話になっていた**: 続きかどうかは「前回送った列が、今回の先頭と一致するか」で
   判定する。agent-workbench の指示（system）は作業の途中で変わる（計画の前後、使える操作の一覧）うえ、
   毎回数字が変わる予算のメモまで指示に入っていたので、毎回「別の会話」になっていた（メモは
   agent-workbench 0.1.1.dev104 で送らなくなった）。
   → 会話 ID（`X-Conversation-Id`）が同じで、指示より後の会話が続きになっていれば、**同じ Copilot 会話のまま**
   「【指示の更新】…【指示の更新 ここまで】」として今の指示を送り、その後に増えた分を送る。
2. **作り直すときに履歴がほとんど残らなかった**: 上限（`max_resend_chars`）から指示の長さを引いた残りだけを
   会話に使っていた。agent-workbench は操作一覧を指示の中に書くので指示が数万字あり、会話は千字に切られていた。
   → 会話には、指示の長さにかかわらず `min_history_chars`（既定 30,000）を確保する。収まらないときは、
   文章の途中ではなく発言の単位で古いほうから省き、最初の依頼と新しいほうのやり取りを残す。
3. **長い送信を切り詰めていた**: → 1 回の投稿が `max_message_chars`（既定 20,000）を超えるときは、切らずに
   何通かに分けて送る。最後の 1 通以外は「【分割送信 i/n】…「了解」とだけ返してください」と頼み、その返事は
   読み捨てる。最後の 1 通に「【分割送信 n/n・最後】…全体を踏まえて答えてください」と付ける。
   もっと長く通る環境なら `max_message_chars` を上げると往復が減る（`probe.py long --chars 40000` などで確かめる）。

**ウインドウの数と担当の数**: 1 つのウインドウは 1 つの Copilot 会話を持ち、会話（担当）はウインドウに貼り付く。
担当がウインドウより多いと、使っていないウインドウを取り上げて別の担当に回す。取り上げられた担当が戻ってきた
ときは、Copilot 側に残っている**元の会話を開き直して**続きを送る（`restore_chats`、既定で有効）。開き直すには、
Copilot の画面が会話ごとのアドレスを持っていて、そのアドレスで前の回答が表示される必要がある。開けなければ
新しい会話を作って履歴を送り直す。会話を削除する設定（`delete_chat_on_close`）のときは使わない。
開き直しが効くかどうかは実機で未確認なので、**`windows` を、Copilot を使う担当の人数以上にする**のが確実。

**作業が終わったら Copilot 側の会話を削除する**: 呼び出し元が `POST /v1/conversations/close`
（本文 `{"prefix": "<作業 ID>/", "keep": ["残す会話 ID", ...]}`）を送ると、会話 ID がその prefix で始まる会話を閉じ、
Copilot 側の会話を画面操作で削除する（ウインドウに開いていない会話は、開き直してから削除する）。
agent-workbench（0.1.1.dev104 以降）は、作業が終わった・止めたときにこれを送る。エラーで終わった作業は、
原因を調べられるように送らない。削除には会話一覧のセレクタ（`selectors.chat_item` / `chat_menu_button` /
`delete_menu_item` / `confirm_delete`）が合っている必要がある（`python tools\probe.py cleanup` で確かめる）。
合っていなければ削除できず、応答の `not_deleted` に理由が入る（この中継の中の記録は片づく）。
`delete_chats_on_request: false` にすると、頼まれても Copilot 側は削除しない。

なぜ会話を作り直したか・指示を更新したか・開き直したかは、コンソールと `logs/sessions/*.md` に出る
（「新規（理由）」「続き（指示を更新）」「続き」）。

### 暖機（決まりだけを先に送る）

新しい Copilot 会話の最初の 1 通に、決まり（規則・操作一覧・元の指示）と最初の指示をまとめて送ると、その返事では
操作の書式が出ないことがある。決まりの後に 1 往復はさんでから指示を送ると出る。そこで、暖機を有効にすると:

- 1 通目は決まりだけを送り、「了解」とだけ答えてもらう。この返事は読み捨てる（操作として読まず、API の応答にも入れない）
- 2 通目に会話（最初の指示と、これまでの履歴）を送る。API の応答は 2 通目への返事
- 会話を作り直すたび（履歴の書き換え・ブラウザの再起動・モデルの切り替え）に、もう一度行う
- 先に伝える決まりが無い要求（操作一覧も system の指示も無い）では行わない

設定 `warmup`（`config.json`、環境変数 `COPILOT_BRIDGE_WARMUP`、引数 `--warmup`）:

| 値 | 動き |
|---|---|
| `client`（既定） | 呼び出し元が要求ヘッダ `X-Bridge-Warmup: 1` を付けた要求だけ |
| `always` | 決まりのある要求すべて |
| `off` | しない |

agent-workbench（0.1.1.dev92 以降）の Copilot Agent は、このヘッダを自分で付ける。通常の Local プロファイルとして
つなぐ場合や Codex CLI などでは、`"warmup": "always"` にする。新しい会話ごとに Copilot との往復が 1 回増える。

### 呼び出し元が自分の書式を持つとき（この中継の書式を付けない）

呼び出し元が、操作一覧を `tools` ではなく指示（system）の中に書き、返事の形も自分で決めていることがある
（agent-workbench の Copilot Agent は「JSON を 1 つだけ返す」決まりを system に書き、`tools` は空で送る）。
この中継の規則（`<tool_call>` の書式、【最終回答】の印、「操作なし。普通に回答してください」、「書式はこの文書が優先」）を
その前に付けると、2 つの書式が 1 通に並び、どちらも守られない。そこで、呼び出し元が頼んだ要求では:

- 送るのは、呼び出し元の指示（system）と会話だけ。規則・書式の例・念押しは付けない。続きの発言にも念押しを付けない
- 回答はそのまま返す。操作として読まない（`tool_calls` にしない）・印を取らない・言い直させない
- 会話 ID（`X-Conversation-Id`）が同じで、直前の回答より前がすべて一致していれば、直前の回答が原文と違っていても
  **同じ Copilot 会話の続き**として扱う。呼び出し元は回答を自分の記録（呼び出し ID つき）に直して送り返すので、
  原文との一致を求めると毎回「別の会話」になり、毎ターン新しい会話を作って全履歴を送り直すことになる。
  続きの発言では、呼び出し元が記録した直前の回答（ID の対応が分かるように）と、その後に増えた分を送る

設定 `own_format`（`config.json`、環境変数 `COPILOT_BRIDGE_OWN_FORMAT`、引数 `--own-format`）:

| 値 | 動き |
|---|---|
| `client`（既定） | 呼び出し元が要求ヘッダ `X-Bridge-Format: own` を付けた、`tools` が無く指示（system）のある要求だけ |
| `off` | いつもこの中継の書式を付ける（これまでの動き） |

agent-workbench（0.1.1.dev92 以降）の Copilot Agent は、このヘッダを自分で付ける。

### モデルの切り替え（GPT / Claude など）

Copilot の画面にモデル選択があれば、API の `model` 名で切り替えられる。`config.json` に表示名の対応を書く:

```json
"models": {"opus": "Opus5.5", "sonnet": "Sonnet5.5", "sonnet5": "Sonnet5", "gpt": "GPT-6",
           "gpt-6.1": "GPT-6.1 Sol", "gpt-quick": "GPT-5.6 Sol Quick", "gpt-think": "GPT-5.6 Sol Think Deeper"}
```

右側は Copilot 画面の表示名そのまま（実機で確認した名前）。`/v1/models` に左側の名前が並び、呼び出し元
（workbench のプロファイルの「モデル名」）で選ぶ。会話を新しく作るときに画面で切り替える。
実機の DOM: ボタンは `aria-label="<今のモデル>、モデル セレクター"`、選択肢は `div[role=menuitem]`。
ボタンの aria-label から今のモデルを読み、すでに目的のモデルなら何もしない。項目は完全一致 → 部分一致の順に探す
（`Sonnet5` と `Sonnet5.5` を取り違えない）。切り替えに失敗しても今のモデルで続ける。

### モデルが詰まったときの自動切り替え

Copilot 側のモデルが返事をしなくなることがある（例: Claude 系で止まり、GPT に変えると返る）。bridge は次を
「モデルが詰まった」とみなし、別のモデルに切り替えて会話を作り直し、同じ要求をやり直す:

- 送信後 `start_timeout_sec`（既定 90 秒）たっても生成が始まらない
- `reply_timeout_sec`（既定 600 秒）以内に回答が終わらない
- 回答が空、または制限・障害の文言（`error_phrases`）を含む

```json
"models": {"gpt": "GPT-5", "opus": "Claude Opus"},
"model_fallbacks": ["opus", "gpt"],
"model_cooldown_sec": 600
```

要求されたモデル → `model_fallbacks` の順に試す。詰まったモデルは `model_cooldown_sec` のあいだ使わず、その間の
要求は最初から次のモデルへ回す（毎回 90 秒待たされない）。冷却を挟んでも `model_exhaust_after`（既定 2）回
詰まり続けたら「その日の枠を使い切った」とみなし、**日付が変わる（ローカル 0 時）かサーバを再起動するまで**
切り替えたままにする。正常に返事が返れば詰まり回数はリセット。状況は `/status` の `cooldown`（残り秒）と `stalls` に出る。
全候補が詰まったら 503 を返す（呼び出し元の再試行に任せる）。

### Codex CLI から使う（`~/.codex/config.toml`）

```toml
model = "copilot"
model_provider = "copilot-bridge"

[model_providers.copilot-bridge]
name = "Copilot Bridge"
base_url = "http://localhost:8800/v1"
wire_api = "chat"
```

WSL2 から Windows 側のサーバに届くかはネットワーク設定による（mirrored モードなら `localhost`、
そうでなければ Windows 側の IP と `host = "0.0.0.0"` が必要）。Codex の版によって
`wire_api` の扱いや Responses API 必須かが変わるので要確認。

### API

| メソッド | パス | 内容 |
|---|---|---|
| POST | `/v1/chat/completions` | `messages` / `tools` / `stream` を受け付ける。回答は出そろってから返す（`stream` は最後にまとめて流す） |
| GET | `/v1/models` | `copilot` 1 件 |
| GET | `/status` | ウインドウと会話の状態 |
| GET | `/health` | 生存確認 |

### 稼働中に Windows で作業してよいか

キーボード・マウスは WebDriver 経由でブラウザに直接送るので奪わない（前面に出す必要もない）。
ただし **回答の読み取りはコピーボタン → Windows のクリップボード** を使う（`read_mode: clipboard`、既定）。
回答 1 件につき数秒、クリップボードが使われる（利用者のクリップボードの文字列は退避して戻す）。
その間にコピー＆ペーストをすると取り違えることがある。完全に無関係にするには `read_mode: "dom"`
（`selectors.response` が実機で正しいことが前提。`probe.py followup` で `read_mode: dom` にして確認できる）。

### 画面なし（headless）で動かす

`headless: true`（または `--headless`）で Edge を画面なしで動かせる。コピーボタンがクリップボードに届かないことが
あるため `read_mode: dom` と組み合わせる（headless で `clipboard` のままなら自動で `auto` にする）。
SSO の Cookie は専用プロファイルに残るので、初回だけ画面ありで起動してログインを済ませておくと確実。
`start.bat` の既定は画面あり。例: `python server.py --headless --read-mode dom`

### 会話の記録と Copilot 側の履歴の掃除

中継を通した会話は Copilot の履歴に大量に残る。そこで:

- **手元に全文を残す**: 既定で `logs/YYYYMMDD.jsonl`（全往復）と `logs/sessions/<日時>_<会話>.md`（会話ごとの全文）に保存する（`log_dir`）。
- **要約する**: `python tools\summarize.py logs\sessions` で未要約の記録を Copilot に要約させ `*.summary.md` に保存。
  `--delete-after` で元の記録を削除。
- **Copilot 側の会話を削除する**: `delete_chat_on_close: true` にすると、使い終えた会話（次の会話に移るとき・終了時）を
  画面操作で削除する。削除メニューのセレクタ（`selectors.chat_menu_button` / `delete_menu_item` / `confirm_delete`）は
  未確認なので、まず `python tools\probe.py cleanup` で削除できるか確かめ、だめなら画面のボタンの文言に合わせて直す。

## 仕組み

- **会話の見分け**: 要求は毎回「会話の全部」で届き ID が無い。system + 最初の user 発言の指紋で候補を絞り、
  前回送った message 列が今回の先頭と一致する会話を「続き」とみなし、増えた分（ツール結果・次の発言）だけを送る。
  一致しなければ新しい Copilot 会話を開き、規則・ツール・全履歴を送り直す。
  会話 ID（`X-Conversation-Id`）が付いた要求は、その ID で結びつけ、指示だけが変わったときは同じ会話を続ける
  （上の「会話を続ける仕組み」）。
- **ツール呼び出し**: Copilot にはツールの機能が無いので、最初の送信で規則を伝え、
  回答中の `<tool_call>{"name": ..., "arguments": {...}}</tool_call>` を読み取って `tool_calls` にする。
  ブロックが無ければ最終回答（`finish_reason: stop`）。
- **並列**: 会話 1 つにウインドウ 1 つを貼り付ける。空きが無ければ一番長く使われていない会話から取り上げ、
  その会話が戻ってきたら作り直す。クリップボードはパソコン全体で 1 つなので、
  コピー操作だけ全ウインドウ横断の排他にする（入力はクリップボードを使わず CDP の `Input.insertText`）。

## 実機での試験（プロジェクトの成否を決める）

Windows + Edge + msedgedriver で、順に実行する。

```bat
python tools\probe.py login --windows 2   :: SSO が通りウインドウが並ぶか
python tools\probe.py long --chars 20000  :: 長文を 1 回で送れるか・所要秒
python tools\probe.py followup            :: 同じ会話の続きで文脈が保たれるか
python tools\probe.py toolcall --turns 8  :: <tool_call> の形式を何往復守れるか
python tools\probe.py parallel --windows 3:: 複数ウインドウ同時で取り違え・遅れ・制限が無いか
```

確認したい点: 文字数の上限、1 往復の秒数、形式が崩れる頻度、同時実行の上限（アカウント単位の利用制限）、
`selectors.response`（コピーが使えないときの本文の読み取り先）の正しいセレクタ。

## テスト

```
python -m unittest discover -s tests -v              :: ブラウザ不要（fake 裏方）。CI で実行
python -m unittest discover -s tests_browser -v      :: 模擬 Copilot 画面 × 実ブラウザで edge.py の操作を通す（Copilot 不要）
```

`tests_browser/` は既定で Edge（msedgedriver）を使う。Chrome で動かすときは
`COPILOT_BRIDGE_TEST_BROWSER=chrome`（任意で `COPILOT_BRIDGE_TEST_BINARY` / `COPILOT_BRIDGE_TEST_DRIVER` / `COPILOT_BRIDGE_TEST_HEADLESS=1`）。
Linux + Chromium（画面なし）での実測: 起動 1.8 秒、2 万字の送信→回答 8 秒、2 ウインドウ同時で取り違えなし。

## 既知の課題

- エージェント CLI の長いシステムプロンプトと多数のツール定義がそのまま届く。文字数の上限に当たる場合は、
  何通かに分けて送る（`max_message_chars`）。作り直すときの全体の上限は `max_resend_chars`。
- 1 往復に 10〜60 秒かかる。1 つの作業に数十往復 → 数十分かかる前提。
- 社内ルール（Copilot 画面の自動操作、コードの送信）の確認。
- Copilot の利用制限はアカウント単位。ウインドウを増やしても上限は増えない。

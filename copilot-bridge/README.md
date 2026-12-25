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

**0.1.8 は既定で Edge のウインドウを 2 つ開き、会話が増えても自動でウインドウを増やしません。**
2 件の作業を交互に進めるには、作業ごとに固定した `X-Conversation-Id` を付けます。同じ担当が続けられる間は、
[Copilot のホーム](https://copilot.cloud.microsoft/home) を開き直さず、元のタブに新しい発言だけを送ります。
既存の設定ファイルに旧配布例の URL（`https://m365.cloud.microsoft/chat/?auth=2`）や入力欄の ID だけが
残っていても、読み込み時にそれぞれ新しい既定値を使います。ファイル自体は書き換えません。
独自の URL やセレクタはそのまま使います。旧 URL を明示的に使う場合は `--chat-url` または
`COPILOT_BRIDGE_CHAT_URL` で指定してください。

実機での実測（2026-10-16）: API 1 往復 OK、文脈の継続 OK、3 ウインドウ並列で取り違えなし、
`probe.py toolcall` は 4 往復・5 回の操作（一覧→読む×3→書く）を言い直しなしで出し、作業を完遂（1 往復 9〜17 秒）。

## 使い方

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
start.bat --windows 1
```

最初は 1 ウインドウで起動し、**Bridge が開いた Edge** にサインインします。普段の Chrome や Edge の
ログイン状態は引き継ぎません。コンソールに `http://127.0.0.1:8800/v1` が表示されたら接続できます。
次回は `start.bat` をダブルクリックできます（既定は 2 ウインドウ）。仮想環境があれば自動で使います。
実際の Copilot に接続するブラウザは Edge のみです。ブラウザなしで API を試す場合は
`start.bat --backend fake` を使います。模擬画面のテスト用に設定した Chrome は通常のサーバーでは使いません。

旧版からの更新時も `.venv\Scripts\python.exe -m pip install -r requirements.txt` を実行してください。
古い Selenium は EdgeDriver の旧配布先を参照するため、4.35 以上が必要です。
既定では `C:\Driver\edgedriver_win32\msedgedriver.exe` があれば使い、無ければ Selenium Manager で取得します。
自動取得を利用できない環境では、Edge と版番号の先頭 3 項目が一致する
[EdgeDriver](https://developer.microsoft.com/microsoft-edge/tools/webdriver/) を用意し、`driver_path` で指定してください。

設定は `config.json`（`config.example.json` を写す）、環境変数 `COPILOT_BRIDGE_*`、引数の順に上書き。
起動するウインドウ数は `windows`（既定 2）、自動で増やす場合の合計上限は `max_windows`（既定 0）で指定します。
旧版の `config.json` に `"max_windows": 6` が残っていれば、引き続き 6 つまで増えます。
2 つに固定するには `"windows": 2`、`"max_windows": 0` にして再起動します。
接続先は `chat_url`、EdgeDriver のパスは `driver_path`、画面の識別子は `selectors` で変更できます。

起動時に `Chrome instance exited` で落ちる場合は、社内ポリシーでプロファイルの場所が固定されている可能性が高い。
既定（`profile_mode: auto`）では専用プロファイル → プロファイル指定なし → 素の起動の順に自動で試す
（`--profile-mode temp` / `bare` で固定もできる）。

初回起動では各ウインドウが自分のプロファイルで Edge を開く。社内 SSO が通れば自動でログインする。
通らなければ `login_timeout_sec`（既定 5 分）の間に手でログインする。一時プロファイルでは再起動時にもサインインが必要になる。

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
| Local 同時リクエスト数 | 既定では Bridge の `windows` と同じ数にする。超えた分は Bridge 側で順番を待つ |
| Bridge の `windows` / `max_windows` | 既定は `2` / `0`。PM と作業者を 1 人ずつ動かす場合は、各担当が 1 つのウインドウを継続して使える |
| 再試行 | `error.code` を確認する。本人確認（403）、送信状況や会話の確認が必要な場合（422）、利用上限（429）では自動再試行を止める |

bridge が workbench の検証規則に合わせていること:

- 非ストリーミング応答、`finish_reason` は `stop` / `tool_calls` のみ、`refusal` は返さない
- `tool_calls` の `id` は応答内で一意、`arguments` は JSON オブジェクトの文字列
- **一覧に無い操作名・壊れた `arguments` は workbench が応答ごと拒否する**ので、bridge は言い直させ、残れば弾く。
  正しい操作が 1 つも無ければ HTTP 503 を返す。再試行前に Copilot の回答を確認する
- 作業ごとに `X-Conversation-Id`（または `X-Session-Id`）を付ける。例として PM 用に `job-42/pm`、作業者用に
  `job-42/w1` を使う。履歴を要約する場合も同じ ID を使う。新しい作業には別の ID を発行する。

送る量の目安: workbench の作業方針は最大 16,000 字、ファイル・Office のツール 14 件は本文化して約 3,300 字。
最初の送信は 20,000 字前後になる（模擬画面では 2 万字を通したが、実際の Copilot の上限は `probe.py long --chars 25000` で確認する）。
ツール結果は `max_tool_result_chars`（既定 40,000）で中央を省略する（この中継の書式を使う呼び出し元だけ。agent-workbench の Copilot Agent は自分の記録の形で送るので、ここでは省略しない）。`patch_text` の `find` は原文と一致する必要が
あるので、長いファイルを扱うときは上限を上げるか、`search_text` で範囲を絞る依頼にする。

### 書式を守らせる仕組み（普通の受け答えに戻ってしまうとき）

長い作業方針（workbench 等）の後ろに書式が埋もれると、Copilot は普通の文章で答えてしまう。そこで:

- 書式ルールを冒頭に置き、作業方針は「参考情報（ツールの呼び方は【書式】が優先）」として続け、**末尾にも念押し**を置く
- 操作が不要なときは回答の先頭に **`【最終回答】`**（英語版は `[FINAL]`）と書かせる。印も `<tool_call>` も無い回答は書式違反として
  言い直させる（`nudge_retries`、既定 2 回）。印は API の応答からは取り除く

### 会話を続ける仕組み

#### 2 つの会話を交互に進める

`POST /v1/chat/completions` で作業ごとに **同じ会話 ID** を付けます。次の例では、3 通目と 4 通目は
最新の質問だけを `messages` に入れています。`model`、書式、`tools` の定義（引数のスキーマを含む）は各会話で維持します。

| 順番 | `X-Conversation-Id` | `Idempotency-Key` | `messages` |
|---|---|---|---|
| 1 | `job-42/pm` | `pm-1` | `[{"role":"user","content":"日程案を作って"}]` |
| 2 | `job-42/w1` | `w1-1` | `[{"role":"user","content":"必要な資料を挙げて"}]` |
| 3 | `job-42/pm` | `pm-2` | `[{"role":"user","content":"初日を月曜日にして"}]` |
| 4 | `job-42/w1` | `w1-2` | `[{"role":"user","content":"その中で最優先の資料は？"}]` |

- 会話 ID とモデル・書式・ツール定義が同じなら、Bridge は前回までの履歴を保持します。
  全履歴や直前の回答を含む短い履歴が届いた場合、重なる部分に続く新しい発言だけを送ります。
  要約などで重なりを確認できない場合は、最後の `user` 発言か、末尾に連続する `tool` の結果をまとめて送ります。
  更新した指示があれば、それも伝えます。モデル・書式・ツール定義が変わると新しい会話を始めます。
- 同じ会話 ID の要求は順番に処理します。別の会話とは、入力から送信までの操作やコピーの順番を調整しながら、
  回答の生成を並行して待ちます。起動時のホームが空なら、最初の質問にもそのタブを使えます。
- ウインドウの割り当てが変わった場合は、保存済みの会話 URL と前の回答を確認できたときだけ続きを送ります。
  URL がない、復元できない、`restore_chats` が無効、または `delete_chat_on_close` が有効な場合は、
  会話 ID のある継続要求を `conversation_unavailable` で止めます。新しい会話の作成や全履歴の再送は行いません。
  （例外: 送信結果の確認待ちが `pending_hold_sec` を過ぎた会話は、新しい会話に履歴を送り直して続けます。「送信状況とモデルの切り替え」を参照）
- 会話 ID のない要求では、指示と最初の質問から候補を探し、前回までの履歴が一致する場合に続きを送ります。
  履歴が一致しない場合や、担当が変わり元の会話を復元できない場合は、新しい会話を作って届いた履歴を送ります。
- 会話 ID と Copilot の会話の対応はプロセスのメモリに保持します。サーバーの再起動、明示的な会話の終了、
  保持件数の超過で記録が消えた後は、同じ ID でも初回の要求として扱います。記録用のログからは自動復元しません。

#### 同じ要求を二重に送らないために

- 会話 ID を固定し、**発言ごとに別の `Idempotency-Key`** を指定します。同じ発言の通信をやり直すときだけ、
  元と同じキー、リクエスト本文、暖機・書式の指定を使います。同じ会話で同じキーに別の内容を渡すと
  `idempotency_conflict` になります。`Idempotency-Key` だけを付けても会話は指定できません。
  その場合は作業間で重複しない値を指定します。
- 会話 ID だけを付けた場合、配信方法（`stream`）を除く本文と暖機・書式の指定が同じ要求を再試行とみなします。
  処理中なら先の要求が終わるまで待ち、完了済みなら保存した回答かエラーを返します。
  同じ文を次の発言としてもう一度送りたい場合は、新しい `Idempotency-Key` を使います。
- 会話 ID も `Idempotency-Key` もない要求で、完了済みの回答を共有することはありません。
  同じ要求を処理中なら `duplicate_in_progress` を返します。送信状況が不明な場合や本人確認中などは、直後の同じ要求も止めます。
- 重複判定の記録は **1 プロセスで最大 128 件**（処理中を含む）です。完了後は最長 120 秒間保持し、
  上限に達したときは期限の近い完了済みの記録から外します。各プロセスの再起動や会話終了でも記録は消えるため、
  送信状況が不明なときは再送の前に Copilot の履歴と入力欄を確認してください。

#### 本人確認やタイムアウトの後に続ける

会話 ID 付きで送信操作を行った後に回答を確認できなかった場合、Bridge はそのタブを元の会話用に確保します。
`GET /status` では会話に `pending: true`、担当に `reserved: true` が表示されます。
この状態は完了結果の 120 秒の期限とは別に保持します。ほかの作業は空いている担当で続きます。

1. 元のタブで本人確認を完了し、質問の投稿と回答を確認します。すでに投稿されている質問は送信し直さないでください。
2. 回答が届いたら同じ会話 ID・同じ要求で問い合わせます。`Idempotency-Key` を付けていた場合はそれも同じ値を使います。
   Bridge は元の質問と一致する新しい回答を確認します。画面の更新、再入力、再送は行いません。
3. 投稿との対応を確認できない場合や、分割送信の途中で切断された場合は `submission_uncertain` を返します。
   その作業を終了する場合は `POST /v1/conversations/close` で担当を解放できます。
   未確認の会話は Copilot 側に残します。処理中の会話は `kept` 件数に含めて閉じずに残します。

#### ウインドウ数と長い会話

`max_windows` を `windows` より大きく指定したときだけ、自動で合計 `max_windows` 個まで増やせます。
増設したウインドウでは初回サインインが必要になることがあります。増設できない場合は、最も長く使っていない
空きウインドウを別の会話に割り当てます。全員が処理中なら空きを待ちます。

最初に送る履歴が長いときは、`max_resend_chars` の範囲で指示と履歴を組み立てます。長い指示があるときも
会話用に `min_history_chars`（既定 30,000 字）を確保し、収まらなければ最初の依頼と直近の発言を優先します。
1 回の投稿が `max_message_chars`（既定 20,000 字）を超えると、複数回に分けて送ります。
途中の返事は読み捨て、最後の返事を API の回答として返します。

**指示が少し変わっただけなら、変わった部分だけを送る**（0.1.2 から）: 呼び出し元（agent-workbench）の指示は
約 2 万 5 千字あり、作業が進むたびに 1 行だけ変わる（担当の一覧、使える操作の一覧）。0.1.1 では、そのたびに指示の
全文を 2 通に分けて送り直していたので、Copilot の会話が同じ指示の繰り返しで埋まり、前の話が引き継がれにくく
なっていた。今は、前の指示と行ごとに比べ、変わった行だけを「【指示の一部が変わりました】…」として送る。行が JSON
なら、変わった項目だけ（操作の一覧なら「外れたもの・加わったもの・変わったもの」）。実測: 25,548 字の指示で担当が
1 人増えたとき、送るのは 256 字。違いが多いとき（今の指示の半分を超える）は、これまでどおり全文を送る。
`"instruction_updates": "full"` で、いつも全文にできる。

**作業が終わったら Copilot 側の会話を削除する**: 呼び出し元が `POST /v1/conversations/close`
（本文 `{"prefix": "<作業 ID>/", "keep": ["残す会話 ID", ...]}`）を送ると、会話 ID がその prefix で始まる会話を閉じ、
Copilot 側の会話を画面操作で削除する（ウインドウに開いていない会話は、開き直してから削除する）。
agent-workbench（0.1.1.dev104 以降）は、作業が終わった・止めたときにこれを送る。エラーで終わった作業は、
原因を調べられるように送らない。削除には会話一覧のセレクタ（`selectors.chat_item` / `chat_menu_button` /
`delete_menu_item` / `confirm_delete`）が合っている必要がある（`python tools\probe.py cleanup` で確かめる）。
合っていなければ削除できず、応答の `not_deleted` に理由が入る（この中継の中の記録は片づく）。
会話一覧には、同じアカウントの会話が全部並ぶ（人が自分で使っている会話も含む）。そこで、**行が「いま開いている
会話」だと確かめられたときだけ削除する**（行やその中に `aria-current` / `aria-selected="true"` がある、または行の
リンク先が今のアドレスと同じ）。確かめられない行は消さない（0.1.1 までは「無ければ先頭の行」を対象にしていた）。
`delete_chats_on_request: false` にすると、頼まれても Copilot 側は削除しない。

なぜ会話を作り直したか・指示を更新したか・開き直したかは、コンソールと `logs/sessions/*.md` に出る
（「新規（理由）」「続き（指示を更新）」「続き」）。

### 暖機（決まりだけを先に送る）

新しい Copilot 会話の最初の 1 通に、決まり（規則・操作一覧・元の指示）と最初の指示をまとめて送ると、その返事では
操作の書式が出ないことがある。決まりの後に 1 往復はさんでから指示を送ると出る。そこで、暖機を有効にすると:

- 1 通目は決まりだけを送り、「了解」とだけ答えてもらう。この返事は読み捨てる（操作として読まず、API の応答にも入れない）
- 2 通目に会話（最初の指示と、これまでの履歴）を送る。API の応答は 2 通目への返事
- 新規の会話を開始するときに行う。同じ会話の継続や、保存済みの URL からの復元では繰り返さない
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
独自の書式で履歴を短縮するときも、毎回 `X-Bridge-Format: own` と空でない `system` または
`developer` の指示を残し、`tools` は空にします。途中で書式が変わると、新しい会話が始まります。

### 独自の書式の訂正と回答の診断（0.1.8 以降）

同じ会話 ID で、直前の回答だけを履歴から外して訂正依頼に置き換えたときは、
訂正依頼だけを送ります。訂正後の操作 ID と複数の結果もすべて次の送信に含めます。
中継側で JSON を補正したり、元の質問を送り直したりしません。

独自の書式で `X-Bridge-Diagnostics: 1` を付けると、応答の `bridge_diagnostics` と
有効な会話ログに、読み取り方法（`source`）、読み取り時（`read`）と返却時（`response`）の
UTF-8 の SHA-256、文字数、バックスラッシュの個数を記録します。コピー取得時に同じ回答の
画面表示も読めれば `clipboard` と `dom` を比較できます。差があっても原因までは特定できません。
診断項目に本文は含みませんが、従来の会話ログには設定に応じて本文が残ります。
診断のためだけにコピーを実行したり、回答の再取得を要求したりはしません。

### Copilot 側でファイルを作らせない（0.1.9 以降）

Copilot は、自分の機能（コード実行・ファイル生成・ページ作成）でファイルを作って「ダウンロード」のリンクで渡すことがある。
そのファイルは Copilot のチャット上にしか無く、依頼者の PC には届かない。そこで既定（`forbid_copilot_files: true`）では:

- 新しい会話の冒頭に「Copilot 自身の機能でファイルを作らない・コードを実行しない。必要なら指示にある方法
  （操作の依頼・担当者への委任）で頼み、内容は本文に文字で書く」という注意を付ける。呼び出し元の書式には触れない文なので、
  自分の書式を持つ呼び出し元（`X-Bridge-Format: own`。agent-workbench の Copilot Agent）にも付ける
- 回答に Copilot 側のファイルへのリンク（`sandbox:/mnt/data/…`、`/mnt/data/…` へのリンク）があれば、同じ会話で
  「ファイルを作らずにやり直して」と頼み、その回答を返す（`file_redo_retries` 回まで、既定 1）。本文で `/mnt/data` に
  触れただけ・「担当者が summary.docx を作成した」という報告は対象にしない

リンクの形を取らないファイル（画面にだけカードが出る種類）は、文字からは検出できない。その場合は冒頭の注意だけが効く。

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

### 送信状況とモデルの切り替え

**送信操作の後に成否が分からなくなっても、同じ Copilot 会話に同じ質問を送り直すことはしません。**
生成開始の待ち時間は `start_timeout_sec`（既定 90 秒）、回答の待ち時間は `reply_timeout_sec`（既定 600 秒）です。

送信したのに回答が来ない（生成が始まらない・終わらない）ときは、次の順に動きます（0.1.10 以降）。

1. **その場で、新しい Copilot 会話に履歴を送り直す**（`stall_retries`、既定 1 回）。`model_fallbacks` があれば
   次のモデルに切り替えて送る。回答は呼び出し元にまだ返していないので、操作が二重に実行されることはない。
   分割送信・暖機の途中で切れたときは対象外
2. それでも駄目なら `submission_uncertain`（422）を返し、その会話は**確認待ち**になる。ウインドウは
   `pending_hold_sec`（既定 120 秒）のあいだ確保され、同じ要求の再試行で、遅れて届いた回答を回収できる
3. 確認待ちが `pending_hold_sec` を過ぎたら、そのウインドウはほかの会話が使える。確認待ちだった会話の次の要求は、
   新しい Copilot 会話に履歴を送り直して続ける

0.1.9 までは確認待ちに期限が無く、ウインドウの数だけ会話が詰まると、以後の要求がすべて
`conversation_unavailable`（「すべての担当が送信結果の確認待ちです」）になり、再起動するまで戻らなかった。
以前の動作に戻すには `"pending_hold_sec": 0, "stall_retries": 0`。

モデルの候補は次のように設定します。

```json
"models": {"gpt": "GPT-5", "opus": "Claude Opus"},
"model_fallbacks": ["opus", "gpt"],
"model_cooldown_sec": 600
```

要求されたモデル → `model_fallbacks` の順に試す。詰まったモデルは `model_cooldown_sec` のあいだ使わず、その間の
要求は最初から次のモデルへ回す（毎回 90 秒待たされない）。冷却を挟んでも `model_exhaust_after`（既定 2）回
詰まり続けたら「その日の枠を使い切った」とみなし、**日付が変わる（ローカル 0 時）かサーバを再起動するまで**
切り替えたままにする。画面に**利用上限の表示**が出たときは、回数を待たずにその日は外し、次のモデルで送り直す
（切り替え先が無ければ `usage_limit`（429）を返す）。正常に返事が返れば詰まり回数はリセット。
状況は `/status` の `cooldown`（残り秒）と `stalls` に出る。

**呼び出し元の待ち時間に注意**: やり直しを含めると、1 つの要求に `start_timeout_sec` × 2（既定 180 秒）以上かかる
ことがある。呼び出し元の API タイムアウトがそれより短いと、呼び出し元が先に切断して作業が止まる
（agent-workbench はローカル LLM の「API timeout」を Copilot にも使う。既定 180 秒 → 600〜900 秒を勧める）。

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
| GET | `/v1/models` | 既定モデルと設定したモデル名の一覧 |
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
- 削除は、どの設定でも「いま開いている会話」だと確かめられた行だけが対象（確かめられなければ消さない）。

## 画面が変わったときの自動検出と診断

起動時に入力欄、モデル選択、生成停止、回答のコピー、回答本文を調べます。診断のための質問送信やボタン操作は
行いません。コンソールの「画面診断」か、`python tools\ask.py --status` の `windows[].ui` で結果を確認できます。
生成停止は生成中、コピーと本文は回答後に初めて確認できるため、新しい会話での `pending` は正常です。

| 表示 | 意味 |
|---|---|
| `configured` | 設定のセレクタと現在の画面の両方から用途を確認できた |
| `discovered` | 設定が合わず、役割やラベル、周辺の要素から見つけた |
| `learned` | 前に正常動作した識別子が使え、現在の画面でも用途を確認できた |
| `pending` | この段階ではまだ確認できない |
| `missing` / `unavailable` | 対象が見つからない、または調査できなかった |
| `ambiguous` / `unsafe_editor` | 候補を一つに絞れない、または入力先の確認に失敗した |
| `usage_limit` | Copilot に1日のチャット利用上限が表示された。再確認時刻があれば `windows[].ui.retry_at` に表示 |
| `security_check_required` | 本人確認の画面が表示されている。Edge で確認を完了し、会話の状態を確認する |

**利用上限**　Copilot の画面に上限の案内が出ていれば、入力を始めずに停止します。入力中に表示された場合は
送信を止めます。送信後に回答の代わりに表示された場合も、Bridge は別のモデルへの切り替えや再送をしません。
API は HTTP 429 と `error.code = usage_limit` を返します。再確認時刻は画面の案内をそのまま使います。
この時刻は解除を保証するものではありません。上限中も Bridge は稼働し、重複判定で止まらない次の要求で画面を再確認します。
入力欄より案内が遅れて表示されるため、Copilot での起動時は最大10秒、新しい会話を開くときは最大4秒、
案内を追加で待ちます。同じ会話の続きではこの待ち時間はありません。

**自動再探索**　入力欄のラベルや識別子、同じフォームの送信ボタンを調べます。回答用のコピーと、
自分の発言・コード・リンクなどのコピーを区別します。生成停止とコピーの両方を検出できないときは、
新しい回答本文に完了を示す属性があり、本文が安定した場合に限って読み取ります。削除操作は自動学習の対象外です。

**自動学習**　新しい回答を正常に読み取れた後に、識別子が取得できた部品の CSS を接続先ごとに
`%LOCALAPPDATA%\copilot-bridge\profiles\selectors.json` へ保存します。モデル選択は切り替え後の表示名を
確認してから保存します。`profile_dir` 指定時はその配下に保存します。保存できる識別子がなければ毎回探します。
このファイルには質問・回答・認証情報・会話 URL を保存しません。既存の会話ログ設定（`log_dir`）は別です。
学習は既定で有効です。`config.json` で `"selector_learning": false` にすると保存と参照を停止できます。
初期化するときは、Bridge を止めてから `selectors.json` だけを別の名前に変更してください。

**誤送信防止**　チャット用と判定できる入力先が一つに絞れないとき、下書きが残っているとき、
前回と違う会話を開いているときは入力を中止します。送信直前にもタブ、URL、入力欄、フォーカス、
入力内容を再確認します。確認に失敗した場合は `unsafe_editor` を返し、別の入力欄で送信をやり直しません。
入力後に停止した場合は、未送信の文字が残っていないか確認してください。

Copilot の Lexical 入力欄では、複数行の本文をプレーンテキストの貼り付けイベントで渡します。
この処理では Windows のクリップボードを使いません。送信前に段落を読み戻し、Copilot が段落末に
付けた非表示の専用マーカーだけを比較から除外します。本文の欠落や空行の違いがあれば送信を止めます。
同じ入力欄の枠またはフォーム内に専用の送信ボタンがあれば、そのボタンを使います。候補が複数あるときや、
ボタンが無効なときは送信しません。該当するボタンがない画面では従来どおり Enter を使います。

**セキュリティ チェック**　本人確認が実際に表示されている間は HTTP 403 と `error.code = security_check_required` を返し、
自動で再送しません。Edge で確認を完了してから、すでに回答が届いていないか、未送信の文が残っていないかを
確かめてください。非表示になったダイアログは判定から除外します。

## 動かなくなったとき

### プログラムが配布版のままかを確かめる

別の人や AI がこのフォルダのプログラムを書き換えた後に動かなくなったら、まず次を実行する（見るだけで、何も書き換えない）。

```
python tools\verify.py
```

- 「配布版（0.1.7）のままです」と出れば、プログラムは変わっていない
- 書き換えられた・無い・増えた・文法が壊れたファイルがあれば、名前が出る（改行だけの違いは数えない）
- 中継の起動時にも同じ確認をして、違いがあればコンソールに「注意: このフォルダのプログラムは、配布版と違います」と出す
  （`GET /status` の `program` にも入る）。プログラムを読み込めないほど壊れているときは、違うファイルを挙げて終わる

**元に戻す**（`config.json`・`logs`・プロファイルは消えない）:

- git で取った場合（for_eigyo フォルダで実行）。書き換えた内容を取っておきたいときは、先に 1 行目を実行する
  ```
  git stash push -u -m "書き換えた内容の控え" -- copilot-bridge
  git checkout -- copilot-bridge
  git pull
  ```
- zip で取った場合: 新しい zip を展開し、`copilot-bridge` フォルダを入れ替える（`config.json` だけ元のフォルダから写す）

配布する側は、プログラムを変えたら `python tools\verify.py --write` で指紋の一覧（`bridge/manifest.json`）を作り直す
（作り直していないと `tests/test_integrity.py` が落ちる）。

### API のエラーを確認する

入力欄（`selectors.editor`）の既定は、旧 ID `#m365-chat-editor-target-element` と、編集可能で
`aria-label` に「Copilot」を含む `role="textbox"` の両方に対応しています。見つからないとき、中継は **いまの画面が何か** を
調べて、原因ごとに違う文を出す。呼び出し元（agent-workbench）には、理由を表す短い語（`error.code`）で伝える。

| 理由の語 | いまの画面 | すること |
|---|---|---|
| `sign_in_required` | サインイン画面 | 開いている Edge のウインドウ（文に `w0` / `w1` と出る）でサインインする。ウインドウごとに専用のプロファイルなので、**ウインドウごとに 1 回ずつ**必要。ウインドウが増えた直後は、増えたウインドウが未サインイン |
| `not_chat_page` | Copilot のチャット画面ではない | Edge のウインドウを確かめる。アドレスが違うなら `config.json` の `chat_url` を直す |
| `unsafe_editor` | 入力先・内容を確認できない | 入力欄の重複、下書き、別の会話への移動、検索欄やダイアログを確認する |
| `security_check_required` | Copilot で本人確認が必要 | 専用 Edge で確認を完了し、送信状況を確認する。自動再試行は避ける |
| `usage_limit` | Copilot の1日のチャット利用上限 | 再確認時刻があればその時刻以降に画面を確認する。入力中に停止した場合は未送信の下書きも確認する |
| `ambiguous_control` | 停止ボタンの候補が複数ある | 生成が完了したか、画面で確認する |
| `conversation_unavailable`（422） | 元の会話を復元できない | 会話 ID、元の会話 URL、`restore_chats`、`delete_chat_on_close` を確認する |
| `submission_uncertain`（422） | 送信後の状態が不明（新しい会話でのやり直しも駄目だった） | 少し待って同じ要求を送り直す（遅れた回答を回収するか、`pending_hold_sec` の後は新しい会話で続く） |
| `reply_unconfirmed`（422） | 回答の生成完了を確認できない | Copilot 側の回答の状態と `windows[].ui` を確認する |
| `duplicate_in_progress`（422） | 同じ匿名要求を処理中 | 先の要求の完了を待つ |
| `idempotency_conflict`（422） | 同じ要求キーで内容が変わった | 同じ発言の再試行なら元の内容に戻し、新しい発言なら別のキーを付ける |
| `dedupe_busy`（422） | 重複判定用の 128 件がすべて処理中 | 同時要求数を減らし、進行中の要求が終わるまで待つ |
| `editor_missing` | チャット画面だが入力欄が無い | 文に「入力できそうな要素: `div#…[role=textbox]`」と出ていれば、Copilot の画面の作りが変わっている。`config.json` の `selectors.editor` にその要素（例: `#要素の id`）を書く。「案内（ダイアログ）が出ています」なら、ウインドウでその案内を閉じる |
| `edge_start_failed` | Edge を起動できない | `driver_path`（msedgedriver）と Edge の版、同じプロファイルを使う Edge が開いていないかを確かめる |
| `no_free_window` | 空きウインドウが無い | 同時要求数を減らす。必要に応じて `windows` や `max_windows` を見直す |

- 設定の入力欄（`selectors.editor`）と学習済みの候補を最初に確認します。5 秒待っても見つからなければ、
  `editor_fallbacks` と `editor_guess` を使って代替候補を探します。メイン画面に加え、許可した iframe と開いた
  Shadow DOM も調べます。検索欄、メニュー、ダイアログ、コードエディター、フィードバック欄などは除外します。
  `"editor_fallbacks": []` と `"editor_guess": false` を両方指定すると、設定の入力欄だけを調べます。
- `https://copilot.cloud.microsoft` と `https://m365.cloud.microsoft` の `/home`・`/chat`・`/chat/…` の間の
  転送に対応します。サインイン画面や無関係なタブには入力しません。
- 入力前に接続が切れたときは復旧を 1 回試みます。会話 ID のある継続要求では元の会話を確認できたときだけ続けます。
- **起動時にウインドウの 1 つが使えなくても、中継は終了しない**（0.1.1 までは中継ごと終了していた）。使えなかった
  ウインドウは、最初に使うときにもう一度起動を試み、だめならその要求に理由を返す
- 文に出すアドレスは「ホスト名/パス」まで（サインイン画面のアドレスは `?` 以降にアカウント名などを含むため）。
  画面の本文は読まない（題名・入力できそうな要素の id と役割・案内の見出しだけ）

## 仕組み

- **会話の見分け**　会話 ID があればその ID を使い、省略された履歴を補います。
  ID がなければ、指示と最初のユーザー発言の指紋で候補を絞り、前回までの履歴と照合します。
- **ツール呼び出し**: Copilot にはツールの機能が無いので、最初の送信で規則を伝え、
  回答中の `<tool_call>{"name": ..., "arguments": {...}}</tool_call>` を読み取って `tool_calls` にする。
  ブロックが無ければ最終回答（`finish_reason: stop`）。
- **並列処理**　Edge のタブと会話 URL を確認し、同じプロセス内での入力・送信やコピー操作を順番に行います。
  ある会話で回答の生成を待つ間は、別の会話の送信を進められます。

## 実機での試験（プロジェクトの成否を決める）

Windows + Edge + msedgedriver で、順に実行する。
仮想環境を使う場合は、下の `python` を `.venv\Scripts\python.exe` に読み替える。
`probe.py` はサーバと別のプロファイルで起動するため、ここでのサインインはサーバに引き継がれない。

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

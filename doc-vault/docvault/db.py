"""永続化（SQLite + 原本ファイル）。

data/ 以下:
  docvault.sqlite3  … 文書メタデータ・チャンク・ベクトル・グラフ・会話・フォルダ・読み込み結果
  files/<id>.<ext>  … アップロードされた原本（ビューア・ダウンロード用）

読み込み結果（readings）: LLM で作る要約・グラフと、埋め込みは「どの LLM（モデル）で作ったか」ごとに
1件として保持し、文書ごとに使うものを1つ選ぶ（active）。LLM を替えて読み込み直しても前の結果は消えない。
グラフの言及（entity_mentions / relation_mentions）は reading_id で読み込み結果に属し、
graph_chunks にチャンクごとの抽出の記録（成功・失敗・理由・秒数）を残す（中断後に続きから再開できる）。

共有運用を見据えて documents / chats に owner・visibility 列を持つ（現状は "local" 固定）。
接続はスレッドごとに持ち、書き込みはロックで直列化する（WAL）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA_DIR = BASE / "data"

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  filename TEXT NOT NULL,
  ext TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  sha256 TEXT NOT NULL,
  folder TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '[]',
  sensitivity TEXT NOT NULL DEFAULT 'internal',
  owner TEXT NOT NULL DEFAULT 'local',
  visibility TEXT NOT NULL DEFAULT 'private',
  status TEXT NOT NULL DEFAULT 'queued',
  stage TEXT NOT NULL DEFAULT '',
  progress REAL NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '',
  warnings TEXT NOT NULL DEFAULT '[]',
  flags TEXT NOT NULL DEFAULT '{}',
  pages INTEGER,
  chars INTEGER NOT NULL DEFAULT 0,
  summary TEXT NOT NULL DEFAULT '',
  keywords TEXT NOT NULL DEFAULT '[]',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_docs_folder ON documents(folder);
CREATE INDEX IF NOT EXISTS idx_docs_sha ON documents(sha256);

CREATE TABLE IF NOT EXISTS chunks (
  id TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL,
  ord INTEGER NOT NULL,
  locator TEXT NOT NULL DEFAULT '',
  heading TEXT NOT NULL DEFAULT '',
  page INTEGER,
  text TEXT NOT NULL,
  keywords TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(doc_id, ord);

CREATE TABLE IF NOT EXISTS vectors (
  chunk_id TEXT NOT NULL,
  space TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  vec BLOB NOT NULL,
  PRIMARY KEY (chunk_id, space)
);
CREATE INDEX IF NOT EXISTS idx_vectors_doc ON vectors(doc_id);

CREATE TABLE IF NOT EXISTS entity_mentions (
  entity_key TEXT NOT NULL,
  name TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT '',
  description TEXT NOT NULL DEFAULT '',
  doc_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  reading_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_em_key ON entity_mentions(entity_key);
CREATE INDEX IF NOT EXISTS idx_em_doc ON entity_mentions(doc_id);
CREATE INDEX IF NOT EXISTS idx_em_chunk ON entity_mentions(chunk_id);

CREATE TABLE IF NOT EXISTS relation_mentions (
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  strength INTEGER NOT NULL DEFAULT 5,
  doc_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  reading_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rm_doc ON relation_mentions(doc_id);
CREATE INDEX IF NOT EXISTS idx_rm_pair ON relation_mentions(source, target);

CREATE TABLE IF NOT EXISTS community_cache (
  signature TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  summary TEXT NOT NULL,
  sensitivity TEXT NOT NULL,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS chats (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  owner TEXT NOT NULL DEFAULT 'local',
  mode TEXT NOT NULL DEFAULT 'auto',
  strategy TEXT NOT NULL DEFAULT 'auto',
  decision_beam INTEGER NOT NULL DEFAULT 0,
  methods TEXT NOT NULL DEFAULT '[]',
  scope TEXT NOT NULL DEFAULT '{}',
  touched_internal INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  meta TEXT NOT NULL DEFAULT '{}',
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_chat ON messages(chat_id, created_at);

CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);

CREATE TABLE IF NOT EXISTS folders (
  path TEXT PRIMARY KEY,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS readings (
  id TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL,
  stage TEXT NOT NULL,
  llm_key TEXT NOT NULL,
  label TEXT NOT NULL,
  profile TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
  model TEXT NOT NULL DEFAULT '',
  endpoint TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'running',
  active INTEGER NOT NULL DEFAULT 0,
  data TEXT NOT NULL DEFAULT '{}',
  warnings TEXT NOT NULL DEFAULT '[]',
  seconds REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_readings_doc ON readings(doc_id, stage);

CREATE TABLE IF NOT EXISTS graph_chunks (
  reading_id TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  status TEXT NOT NULL,
  keywords TEXT NOT NULL DEFAULT '[]',
  entities INTEGER NOT NULL DEFAULT 0,
  relations INTEGER NOT NULL DEFAULT 0,
  finish TEXT NOT NULL DEFAULT '',
  reason TEXT NOT NULL DEFAULT '',
  attempts INTEGER NOT NULL DEFAULT 1,
  seconds REAL NOT NULL DEFAULT 0,
  at REAL NOT NULL,
  PRIMARY KEY (reading_id, chunk_id)
);
CREATE INDEX IF NOT EXISTS idx_gc_doc ON graph_chunks(doc_id);

-- エンティティ辞書とグラフ画面での手直し（entitydict.py。グラフを組み立てるときに当てる）
CREATE TABLE IF NOT EXISTS entity_dict (
  key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT '',
  aliases TEXT NOT NULL DEFAULT '[]',
  description TEXT NOT NULL DEFAULT '',
  match INTEGER NOT NULL DEFAULT 1,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS entity_excludes (
  key TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS entity_relations (
  source TEXT NOT NULL,
  target TEXT NOT NULL,
  source_name TEXT NOT NULL,
  target_name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  strength INTEGER NOT NULL DEFAULT 7,
  hidden INTEGER NOT NULL DEFAULT 0,
  updated_at REAL NOT NULL,
  PRIMARY KEY (source, target)
);
-- 種別の一覧（空なら標準の種別）と、名前を変えた・まとめた種別の付け替え（抽出済みの種別に当てる）
CREATE TABLE IF NOT EXISTS entity_types (
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL DEFAULT '',
  ord INTEGER NOT NULL DEFAULT 0,
  emoji TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS entity_type_map (
  src TEXT PRIMARY KEY,
  dst TEXT NOT NULL
);

-- 調査（research.py）: 依頼・計画（観点）・状態・報告書。集めた事実と、進み具合の記録
CREATE TABLE IF NOT EXISTS research (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL DEFAULT '',
  theme TEXT NOT NULL,
  purpose TEXT NOT NULL DEFAULT '',
  scope TEXT NOT NULL DEFAULT '{}',
  form TEXT NOT NULL DEFAULT 'overview',
  depth TEXT NOT NULL DEFAULT 'standard',
  mode TEXT NOT NULL DEFAULT 'auto',
  status TEXT NOT NULL DEFAULT 'planning',
  plan TEXT NOT NULL DEFAULT '{}',
  budget INTEGER NOT NULL DEFAULT 0,
  calls INTEGER NOT NULL DEFAULT 0,
  profile TEXT NOT NULL DEFAULT '',
  sensitivity TEXT NOT NULL DEFAULT 'internal',
  report TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '{}',
  origin TEXT NOT NULL DEFAULT '{}',
  external TEXT NOT NULL DEFAULT '{}',
  job TEXT NOT NULL DEFAULT '{}',
  pause TEXT NOT NULL DEFAULT '{}',
  version INTEGER NOT NULL DEFAULT 0,
  sources TEXT NOT NULL DEFAULT '[]',
  stats TEXT NOT NULL DEFAULT '{}',
  warnings TEXT NOT NULL DEFAULT '[]',
  error TEXT NOT NULL DEFAULT '',
  auto_start INTEGER NOT NULL DEFAULT 0,
  owner TEXT NOT NULL DEFAULT 'local',
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL,
  queued_at REAL,
  started_at REAL,
  finished_at REAL
);
CREATE TABLE IF NOT EXISTS research_facts (
  id TEXT PRIMARY KEY,
  research_id TEXT NOT NULL,
  aspect TEXT NOT NULL,
  claim TEXT NOT NULL,
  quote TEXT NOT NULL DEFAULT '',
  chunk_id TEXT NOT NULL,
  doc_id TEXT NOT NULL,
  score REAL NOT NULL DEFAULT 0,
  round INTEGER NOT NULL DEFAULT 0,
  verified INTEGER NOT NULL DEFAULT 1,
  why TEXT NOT NULL DEFAULT '{}',
  origin TEXT NOT NULL DEFAULT 'vault',
  data TEXT NOT NULL DEFAULT '{}',
  version INTEGER NOT NULL DEFAULT 1,
  excluded INTEGER NOT NULL DEFAULT 0,
  checked_by TEXT NOT NULL DEFAULT '',
  checked_at REAL NOT NULL DEFAULT 0,
  wrong INTEGER NOT NULL DEFAULT 0,
  wrong_by TEXT NOT NULL DEFAULT '',
  wrong_at REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rf_research ON research_facts(research_id, aspect);
-- 事実の台帳（v0.20.0）: 同じ文書の同じ引用を 1 つの事実とみなし（鍵 = research_facts.ledger）、人の確かめの印を
-- 調査をまたいで持つ。誤り（誰・いつ・どの調査で・その調査の主張）・人が確かめた（誰・いつ・どの調査で）・
-- 元の文書が変わった（差し替わった文書の本文に引用が無い）
CREATE TABLE IF NOT EXISTS fact_marks (
  key TEXT PRIMARY KEY,
  doc_id TEXT NOT NULL DEFAULT '',
  wrong INTEGER NOT NULL DEFAULT 0,
  wrong_by TEXT NOT NULL DEFAULT '',
  wrong_at REAL NOT NULL DEFAULT 0,
  wrong_from TEXT NOT NULL DEFAULT '',
  wrong_claim TEXT NOT NULL DEFAULT '',
  checked_by TEXT NOT NULL DEFAULT '',
  checked_at REAL NOT NULL DEFAULT 0,
  checked_from TEXT NOT NULL DEFAULT '',
  changed_at REAL NOT NULL DEFAULT 0,
  changed_doc TEXT NOT NULL DEFAULT '',
  changed_title TEXT NOT NULL DEFAULT '',
  updated_at REAL NOT NULL DEFAULT 0
);
-- 「この調査では誤りではない」: ほかの調査で付いた誤りの印を、この調査だけ切り離す
CREATE TABLE IF NOT EXISTS fact_skips (
  key TEXT NOT NULL,
  research_id TEXT NOT NULL,
  skip_by TEXT NOT NULL DEFAULT '',
  skip_at REAL NOT NULL DEFAULT 0,
  PRIMARY KEY (key, research_id)
);
-- 報告書の版（v0.16.0）: 版ごとに、範囲の文書（id と中身の sha256）・節・出典・統計と、前の版からの変わった点
CREATE TABLE IF NOT EXISTS research_versions (
  research_id TEXT NOT NULL,
  n INTEGER NOT NULL,
  docs TEXT NOT NULL DEFAULT '{}',
  body TEXT NOT NULL DEFAULT '{}',
  sources TEXT NOT NULL DEFAULT '[]',
  stats TEXT NOT NULL DEFAULT '{}',
  report TEXT NOT NULL DEFAULT '',
  changes TEXT NOT NULL DEFAULT '{}',
  calls INTEGER NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  PRIMARY KEY (research_id, n)
);
CREATE TABLE IF NOT EXISTS research_log (
  research_id TEXT NOT NULL,
  at REAL NOT NULL,
  stage TEXT NOT NULL,
  text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rl_research ON research_log(research_id, at);
-- 外部の事実（v0.14.0・websearch.py）: 外部資料フォルダに保存した Web のページ・依頼で渡したファイル
CREATE TABLE IF NOT EXISTS external_docs (
  doc_id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'web',
  url TEXT NOT NULL DEFAULT '',
  final_url TEXT NOT NULL DEFAULT '',
  title TEXT NOT NULL DEFAULT '',
  site TEXT NOT NULL DEFAULT '',
  site_type TEXT NOT NULL DEFAULT 'other',
  published TEXT NOT NULL DEFAULT '',
  fetched_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ext_url ON external_docs(url);
-- 調査が外へ送ったもの（検索語・URL）と、送らなかった検索語（社外秘の語を含む）
CREATE TABLE IF NOT EXISTS research_sent (
  research_id TEXT NOT NULL,
  at REAL NOT NULL,
  kind TEXT NOT NULL,
  aspect TEXT NOT NULL DEFAULT '',
  value TEXT NOT NULL,
  engine TEXT NOT NULL DEFAULT '',
  ok INTEGER NOT NULL DEFAULT 1,
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_rs_research ON research_sent(research_id, at);
-- 調査のひな形（v0.17.0・research_auto.py）: 形・計画（観点・比較の項目・年表の出来事の種類）・範囲（フォルダ名だけ）・
-- 深さ・Web の設定と、空欄（［顧客］のように、使うときに入れる言葉）。builtin は最初から入れておくもの
CREATE TABLE IF NOT EXISTS research_templates (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  form TEXT NOT NULL DEFAULT 'overview',
  theme TEXT NOT NULL DEFAULT '',
  purpose TEXT NOT NULL DEFAULT '',
  plan TEXT NOT NULL DEFAULT '{}',
  scope TEXT NOT NULL DEFAULT '{}',
  depth TEXT NOT NULL DEFAULT 'standard',
  mode TEXT NOT NULL DEFAULT 'auto',
  web INTEGER NOT NULL DEFAULT 0,
  blanks TEXT NOT NULL DEFAULT '[]',
  builtin TEXT NOT NULL DEFAULT '',
  used_at REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- 報告書の自動の更新（v0.17.0）: 間隔（毎日・毎週の曜日・毎月の日）と時刻、次の予定、前回の結果と記録、
-- Web を検索し直すか、更新のたびに Word（比較表は Excel も）を置くフォルダ
CREATE TABLE IF NOT EXISTS research_schedules (
  research_id TEXT PRIMARY KEY,
  every TEXT NOT NULL DEFAULT 'weekly',
  weekday INTEGER NOT NULL DEFAULT 0,
  day INTEGER NOT NULL DEFAULT 1,
  time TEXT NOT NULL DEFAULT '08:00',
  web INTEGER NOT NULL DEFAULT 0,
  export TEXT NOT NULL DEFAULT '{}',
  next_at REAL NOT NULL,
  last TEXT NOT NULL DEFAULT '{}',
  history TEXT NOT NULL DEFAULT '[]',
  waiting_since REAL NOT NULL DEFAULT 0,
  created_at REAL NOT NULL,
  updated_at REAL NOT NULL
);
-- 自動の更新が使った LLM の回数（日ごと。その日の上限を超える分は翌日に回す）
CREATE TABLE IF NOT EXISTS research_auto_usage (
  day TEXT PRIMARY KEY,
  calls INTEGER NOT NULL DEFAULT 0
);
-- 調査が LLM を呼んだ記録（v0.19.0）: 何の仕事か・かかった秒数（枠の待ちを除く）・読み直し（待てば通るエラーの
-- やり直し）・送った字数と返った字数・形（'' 崩れなし / salvaged 途中まで取り出した / cut 上限で切れた /
-- unreadable JSON が読めない / error 呼べなかった）。v0.27.0: LLM（プロファイル:モデル）・思考の字数・上限を広げたか
CREATE TABLE IF NOT EXISTS research_calls (
  research_id TEXT NOT NULL,
  at REAL NOT NULL,
  task TEXT NOT NULL DEFAULT '',
  seconds REAL NOT NULL DEFAULT 0,
  retries INTEGER NOT NULL DEFAULT 0,
  sent INTEGER NOT NULL DEFAULT 0,
  got INTEGER NOT NULL DEFAULT 0,
  shape TEXT NOT NULL DEFAULT '',
  note TEXT NOT NULL DEFAULT '',
  llm TEXT NOT NULL DEFAULT '',
  think INTEGER NOT NULL DEFAULT 0,
  grown INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_rc_research ON research_calls(research_id, at);
-- 調査で LLM が読めた段落（v0.24.0）: 止まったあとの［続きから］で、読めた段落は読み直さない。
-- round は読んだ回（0 = 最初の検索・1〜 = 追加の検索）。段落の本文は持たず、中身のハッシュだけ残す
CREATE TABLE IF NOT EXISTS research_reads (
  research_id TEXT NOT NULL,
  aspect TEXT NOT NULL,
  chunk_id TEXT NOT NULL,
  chunk_hash TEXT NOT NULL DEFAULT '',
  round INTEGER NOT NULL DEFAULT 0,
  model TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  PRIMARY KEY (research_id, aspect, chunk_id)
);
-- 読んだ段落の使い回し（v0.26.0・research_reuse.py）: 同じ段落（中身のハッシュ）を同じ問い（qkey: テーマと観点の問い。
-- 比較表は対象と項目の組、時系列は対象と期間）・同じ LLM（プロファイルとモデル）で読んだ結果。段落の本文は持たず、
-- LLM が返した事実（rows: 主張・引用・値や日付）・まだ分からないこと・検索語だけを残す。文書を消したら消す
CREATE TABLE IF NOT EXISTS research_memo (
  qkey TEXT NOT NULL,
  chunk_hash TEXT NOT NULL,
  llm TEXT NOT NULL,
  form TEXT NOT NULL DEFAULT 'overview',
  question TEXT NOT NULL DEFAULT '',
  rows TEXT NOT NULL DEFAULT '[]',
  missing TEXT NOT NULL DEFAULT '',
  query TEXT NOT NULL DEFAULT '',
  doc_id TEXT NOT NULL DEFAULT '',
  research_id TEXT NOT NULL DEFAULT '',
  at REAL NOT NULL,
  PRIMARY KEY (qkey, llm, chunk_hash)
);
CREATE INDEX IF NOT EXISTS idx_memo_doc ON research_memo(doc_id);
-- 実際の LLM の点検（v0.19.0・research_check.py）: フォルダとひな形で浅い調査を流し、数字とおすすめを残す
CREATE TABLE IF NOT EXISTS research_selftests (
  id TEXT PRIMARY KEY,
  folder TEXT NOT NULL DEFAULT '',
  templates TEXT NOT NULL DEFAULT '[]',
  research_ids TEXT NOT NULL DEFAULT '[]',
  llm TEXT NOT NULL DEFAULT '{}',
  result TEXT NOT NULL DEFAULT '{}',
  applied TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'running',
  created_at REAL NOT NULL,
  finished_at REAL NOT NULL DEFAULT 0
);
"""

_local = threading.local()
_write_lock = threading.RLock()
_revision = 0             # 検索インデックスの再構築判定用（プロセス内）
_rev_lock = threading.Lock()


def set_data_dir(path: Path) -> None:
    """データ保存先を変更する（--data-dir / テスト用）。既存接続は閉じる。"""
    global DATA_DIR
    DATA_DIR = Path(path)
    close()


def files_dir() -> Path:
    d = DATA_DIR / "files"
    d.mkdir(parents=True, exist_ok=True)
    return d


def conn() -> sqlite3.Connection:
    c = getattr(_local, "conn", None)
    path = str(DATA_DIR / "docvault.sqlite3")
    if c is None or getattr(_local, "path", None) != path:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(path, timeout=30, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        c.execute("PRAGMA foreign_keys=OFF")
        with _write_lock:
            c.executescript(SCHEMA)
            _migrate(c)
        _local.conn, _local.path = c, path
    return c


def _migrate(c: sqlite3.Connection) -> None:
    """古い DB に後から追加した列を足す。"""
    cols = {r[1] for r in c.execute("PRAGMA table_info(chats)")}
    if "strategy" not in cols:
        c.execute("ALTER TABLE chats ADD COLUMN strategy TEXT NOT NULL DEFAULT 'auto'")
    if "decision_beam" not in cols:      # 0 = 設定の値に従う
        c.execute("ALTER TABLE chats ADD COLUMN decision_beam INTEGER NOT NULL DEFAULT 0")
    if "methods" not in cols:            # 検索方式「選んで使う」の組み合わせ
        c.execute("ALTER TABLE chats ADD COLUMN methods TEXT NOT NULL DEFAULT '[]'")
    for table in ("entity_mentions", "relation_mentions"):
        if "reading_id" not in {r[1] for r in c.execute(f"PRAGMA table_info({table})")}:
            c.execute(f"ALTER TABLE {table} ADD COLUMN reading_id TEXT NOT NULL DEFAULT ''")
    if "emoji" not in {r[1] for r in c.execute("PRAGMA table_info(entity_types)")}:   # 種別の絵文字（グラフ表示）
        c.execute("ALTER TABLE entity_types ADD COLUMN emoji TEXT NOT NULL DEFAULT ''")
    rcols = {r[1] for r in c.execute("PRAGMA table_info(research)")}
    if "body" not in rcols:
        # v0.13.0: 報告書を節の並び（body）で持つ。移す前に、報告書のある DB の控えを取る（元の Markdown も残す）
        if c.execute("SELECT 1 FROM research WHERE report != '' LIMIT 1").fetchone():
            backup = DATA_DIR / "docvault-before-v0.13.sqlite3"
            if not backup.exists():
                try:
                    c.execute("VACUUM INTO ?", (str(backup),))
                except sqlite3.Error:
                    pass
        c.execute("ALTER TABLE research ADD COLUMN body TEXT NOT NULL DEFAULT '{}'")
    if "origin" not in rcols:            # 相談から始めた調査なら、その相談
        c.execute("ALTER TABLE research ADD COLUMN origin TEXT NOT NULL DEFAULT '{}'")
    if "external" not in rcols:          # v0.14.0: 依頼で渡した URL・ファイル
        c.execute("ALTER TABLE research ADD COLUMN external TEXT NOT NULL DEFAULT '{}'")
    if "job" not in rcols:               # v0.15.0: 調べ直し・追調査（終わった調査で一部の観点だけ調べる）
        c.execute("ALTER TABLE research ADD COLUMN job TEXT NOT NULL DEFAULT '{}'")
    if "version" not in rcols:           # v0.16.0: 報告書の版（0 = まだ版が無い。報告書を開いたときに第 1 版にする）
        c.execute("ALTER TABLE research ADD COLUMN version INTEGER NOT NULL DEFAULT 0")
    if "pause" not in rcols:             # v0.24.0: 止まった理由と直し方（LLM の失敗が続いたとき）
        c.execute("ALTER TABLE research ADD COLUMN pause TEXT NOT NULL DEFAULT '{}'")
    fcols = {r[1] for r in c.execute("PRAGMA table_info(research_facts)")}
    if "origin" not in fcols:            # vault / web
        c.execute("ALTER TABLE research_facts ADD COLUMN origin TEXT NOT NULL DEFAULT 'vault'")
    if "data" not in fcols:              # v0.15.0: 形ごとの中身（比較表: 対象・項目・値、時系列: 日付）
        c.execute("ALTER TABLE research_facts ADD COLUMN data TEXT NOT NULL DEFAULT '{}'")
    if "version" not in fcols:           # v0.16.0: 事実を見つけた版
        c.execute("ALTER TABLE research_facts ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
    if "excluded" not in fcols:          # v0.16.0: 元の文書が範囲から無くなり、人が節から外した事実
        c.execute("ALTER TABLE research_facts ADD COLUMN excluded INTEGER NOT NULL DEFAULT 0")
    for col, decl in (("checked_by", "TEXT NOT NULL DEFAULT ''"), ("checked_at", "REAL NOT NULL DEFAULT 0"),
                      ("wrong", "INTEGER NOT NULL DEFAULT 0"), ("wrong_by", "TEXT NOT NULL DEFAULT ''"),
                      ("wrong_at", "REAL NOT NULL DEFAULT 0")):
        if col not in fcols:             # v0.18.0: 人の確かめ（落ちた事実を使う人と日時・誤りの印）
            c.execute(f"ALTER TABLE research_facts ADD COLUMN {col} {decl}")
    if "ledger" not in fcols:            # v0.20.0: 事実の台帳の鍵（文書と正規化した引用から作る。起動時に埋める）
        c.execute("ALTER TABLE research_facts ADD COLUMN ledger TEXT NOT NULL DEFAULT ''")
    ccols = {r[1] for r in c.execute("PRAGMA table_info(research_calls)")}
    for col, decl in (("llm", "TEXT NOT NULL DEFAULT ''"),       # v0.27.0: LLM（プロファイル:モデル。見込みを LLM ごとに出す）
                      ("think", "INTEGER NOT NULL DEFAULT 0"),    # 思考の字数（計画・抜き出しの JSON の呼び出し）
                      ("grown", "INTEGER NOT NULL DEFAULT 0")):   # 思考で上限に達して上限を広げた
        if col not in ccols:
            c.execute(f"ALTER TABLE research_calls ADD COLUMN {col} {decl}")
    c.execute("CREATE INDEX IF NOT EXISTS idx_rc_llm ON research_calls(llm, at)")
    scols = {r[1] for r in c.execute("PRAGMA table_info(research_schedules)")}
    if "time_limit" not in scols:        # v0.27.0: 自動の更新の時間の上限（分。0 は上限なし）
        c.execute("ALTER TABLE research_schedules ADD COLUMN time_limit REAL NOT NULL DEFAULT 0")
    c.execute("CREATE INDEX IF NOT EXISTS idx_rf_ledger ON research_facts(ledger)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_em_reading ON entity_mentions(reading_id)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_rm_reading ON relation_mentions(reading_id)")
    if not c.execute("SELECT 1 FROM meta WHERE key='readings_v1'").fetchone():
        _migrate_readings(c)
        c.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('readings_v1','1')")
    c.commit()


def _migrate_readings(c: sqlite3.Connection) -> None:
    """読み込み結果の導入前に作った要約・グラフ・埋め込みを「以前の取り込み」として登録する。"""
    t = time.time()
    for d in c.execute("SELECT id,summary,keywords,flags,updated_at FROM documents").fetchall():
        try:
            flags = json.loads(d["flags"] or "{}")
        except ValueError:
            flags = {}
        prof = flags.get("graph") if flags.get("graph") in ("local", "cloud") else "local"
        where = "ローカル" if prof == "local" else "クラウド"
        if c.execute("SELECT 1 FROM entity_mentions WHERE doc_id=? AND reading_id='' LIMIT 1",
                     (d["id"],)).fetchone():
            rid = "r" + uuid.uuid4().hex[:12]
            c.execute("INSERT INTO readings(id,doc_id,stage,llm_key,label,profile,mode,status,active,data,"
                      "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      (rid, d["id"], "graph", f"legacy|{prof}", f"以前の取り込み（{where} LLM・モデル名の記録なし）",
                       prof, "standard", "done", 1, "{}", d["updated_at"] or t, t))
            c.execute("UPDATE entity_mentions SET reading_id=? WHERE doc_id=? AND reading_id=''", (rid, d["id"]))
            c.execute("UPDATE relation_mentions SET reading_id=? WHERE doc_id=? AND reading_id=''", (rid, d["id"]))
        if (d["summary"] or "").strip():
            prof = flags.get("summary") if flags.get("summary") in ("local", "cloud") else "local"
            where = "ローカル" if prof == "local" else "クラウド"
            try:
                kws = json.loads(d["keywords"] or "[]")
            except ValueError:
                kws = []
            c.execute("INSERT INTO readings(id,doc_id,stage,llm_key,label,profile,status,active,data,"
                      "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                      ("r" + uuid.uuid4().hex[:12], d["id"], "summary", f"legacy|{prof}",
                       f"以前の取り込み（{where} LLM・モデル名の記録なし）", prof, "done", 1,
                       json.dumps({"summary": d["summary"], "keywords": kws}, ensure_ascii=False),
                       d["updated_at"] or t, t))
        for r in c.execute("SELECT DISTINCT space FROM vectors WHERE doc_id=?", (d["id"],)).fetchall():
            prof, _, model = r["space"].partition(":")
            c.execute("INSERT INTO readings(id,doc_id,stage,llm_key,label,profile,model,status,active,data,"
                      "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                      ("r" + uuid.uuid4().hex[:12], d["id"], "embed", r["space"],
                       f"{model or '不明'}（{'ローカル' if prof == 'local' else 'クラウド'}）", prof, model,
                       "done", 1, json.dumps({"space": r["space"]}), d["updated_at"] or t, t))


def close() -> None:
    c = getattr(_local, "conn", None)
    if c is not None:
        c.close()
    _local.conn = None


def bump_revision() -> int:
    global _revision
    with _rev_lock:
        _revision += 1
        return _revision


def revision() -> int:
    return _revision


def write(sql: str, params=()) -> None:
    with _write_lock:
        c = conn()
        c.execute(sql, params)
        c.commit()


def write_many(statements: list[tuple[str, tuple]]) -> None:
    """複数の書き込みを1トランザクションで。"""
    with _write_lock:
        c = conn()
        try:
            for sql, params in statements:
                c.execute(sql, params)
            c.commit()
        except Exception:
            c.rollback()
            raise


def executemany(sql: str, rows: list[tuple]) -> None:
    with _write_lock:
        c = conn()
        c.executemany(sql, rows)
        c.commit()


def query(sql: str, params=()) -> list[sqlite3.Row]:
    return conn().execute(sql, params).fetchall()


def one(sql: str, params=()):
    return conn().execute(sql, params).fetchone()


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


def now() -> float:
    return time.time()


# ---------------------------------------------------------------- 文書

DOC_JSON_FIELDS = ("tags", "warnings", "flags", "keywords")


def doc_dict(row) -> dict:
    d = dict(row)
    for key in DOC_JSON_FIELDS:
        try:
            d[key] = json.loads(d.get(key) or ("{}" if key == "flags" else "[]"))
        except ValueError:
            d[key] = {} if key == "flags" else []
    return d


def get_doc(doc_id: str) -> dict | None:
    row = one("SELECT * FROM documents WHERE id=?", (doc_id,))
    return doc_dict(row) if row else None


def list_docs() -> list[dict]:
    return [doc_dict(r) for r in query("SELECT * FROM documents ORDER BY updated_at DESC")]


def update_doc(doc_id: str, **fields) -> None:
    if not fields:
        return
    for key in DOC_JSON_FIELDS:
        if key in fields and not isinstance(fields[key], str):
            fields[key] = json.dumps(fields[key], ensure_ascii=False)
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    write(f"UPDATE documents SET {cols} WHERE id=?", (*fields.values(), doc_id))


def delete_doc_data(doc_id: str, *, keep_doc: bool = False) -> None:
    """文書に紐づく派生データ（チャンク・ベクトル・グラフ・読み込み結果）を消す。keep_doc=False なら本体も。"""
    stmts = [("DELETE FROM chunks WHERE doc_id=?", (doc_id,)),
             ("DELETE FROM vectors WHERE doc_id=?", (doc_id,)),
             ("DELETE FROM entity_mentions WHERE doc_id=?", (doc_id,)),
             ("DELETE FROM relation_mentions WHERE doc_id=?", (doc_id,)),
             ("DELETE FROM graph_chunks WHERE doc_id=?", (doc_id,)),
             ("DELETE FROM readings WHERE doc_id=?", (doc_id,))]
    if not keep_doc:
        stmts.append(("DELETE FROM documents WHERE id=?", (doc_id,)))
        stmts.append(("DELETE FROM external_docs WHERE doc_id=?", (doc_id,)))
        from . import research_reuse          # 読みの記録（v0.26.0）: 差し替えた新しい版にある段落の分は残す
        research_reuse.forget_doc(doc_id)
    write_many(stmts)
    bump_revision()


def doc_chunks(doc_id: str) -> list[dict]:
    rows = query("SELECT * FROM chunks WHERE doc_id=? ORDER BY ord", (doc_id,))
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["keywords"] = json.loads(d["keywords"] or "[]")
        except ValueError:
            d["keywords"] = []
        out.append(d)
    return out


# ---------------------------------------------------------------- 会話

def create_chat(title: str = "", mode: str = "auto", scope: dict | None = None,
                strategy: str = "auto", methods: list[str] | None = None) -> dict:
    cid = new_id("c")
    t = now()
    write("INSERT INTO chats(id,title,mode,strategy,methods,scope,created_at,updated_at) "
          "VALUES(?,?,?,?,?,?,?,?)",
          (cid, title or "新しい相談", mode, strategy, json.dumps(methods or []),
           json.dumps(scope or {}, ensure_ascii=False), t, t))
    return get_chat(cid)


def chat_dict(row) -> dict:
    d = dict(row)
    try:
        d["scope"] = json.loads(d.get("scope") or "{}")
    except ValueError:
        d["scope"] = {}
    try:
        d["methods"] = json.loads(d.get("methods") or "[]")
    except ValueError:
        d["methods"] = []
    d["touched_internal"] = bool(d.get("touched_internal"))
    return d


def get_chat(chat_id: str) -> dict | None:
    row = one("SELECT * FROM chats WHERE id=?", (chat_id,))
    return chat_dict(row) if row else None


def list_chats() -> list[dict]:
    return [chat_dict(r) for r in query("SELECT * FROM chats ORDER BY updated_at DESC LIMIT 200")]


def update_chat(chat_id: str, **fields) -> None:
    if "scope" in fields and not isinstance(fields["scope"], str):
        fields["scope"] = json.dumps(fields["scope"], ensure_ascii=False)
    if "methods" in fields and not isinstance(fields["methods"], str):
        fields["methods"] = json.dumps(fields["methods"])
    if "touched_internal" in fields:
        fields["touched_internal"] = int(bool(fields["touched_internal"]))
    fields["updated_at"] = now()
    cols = ", ".join(f"{k}=?" for k in fields)
    write(f"UPDATE chats SET {cols} WHERE id=?", (*fields.values(), chat_id))


def delete_chat(chat_id: str) -> None:
    write_many([("DELETE FROM messages WHERE chat_id=?", (chat_id,)),
                ("DELETE FROM chats WHERE id=?", (chat_id,))])


def add_message(chat_id: str, role: str, content: str, meta: dict | None = None) -> dict:
    mid = new_id("m")
    t = now()
    write("INSERT INTO messages(id,chat_id,role,content,meta,created_at) VALUES(?,?,?,?,?,?)",
          (mid, chat_id, role, content, json.dumps(meta or {}, ensure_ascii=False), t))
    write("UPDATE chats SET updated_at=? WHERE id=?", (t, chat_id))
    return {"id": mid, "chat_id": chat_id, "role": role, "content": content,
            "meta": meta or {}, "created_at": t}


def chat_messages(chat_id: str) -> list[dict]:
    out = []
    for r in query("SELECT * FROM messages WHERE chat_id=? ORDER BY created_at, rowid", (chat_id,)):
        d = dict(r)
        try:
            d["meta"] = json.loads(d["meta"] or "{}")
        except ValueError:
            d["meta"] = {}
        out.append(d)
    return out

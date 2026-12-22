/* Doc Vault — フロントエンド（依存なしの素の JS） */
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const state = {
  docs: [], folders: [], tags: [], supported: [], status: null, config: null,
  chats: [], chat: null, messages: [], sending: false, pendingScope: {},
  folderFilter: "", tagFilter: "", viewerDoc: null, selected: new Set(), collapsed: new Set(),
};
const ROUTE_LABEL = { fact: "事実の確認", relation: "関係・経緯", summary: "要約・全体像",
  compare: "比較", chat: "雑談・一般" };
const STATUS_LABEL = { queued: "待機中", processing: "処理中", ready: "検索可", error: "エラー" };
const MODE_LABEL = { standard: "標準", fast: "高速", terms: "語の共起（LLM なし）" };
const READING_STATUS = { running: "処理中", done: "完了", partial: "一部", paused: "一時停止", error: "中止" };
const STAGE_NAME = { graph: "ナレッジグラフ", summary: "文書要約", embed: "埋め込み" };

// ---------------------------------------------------------------- utils

async function api(path, body) {
  const opt = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  };
  const res = await fetch(path, opt);
  let data = {};
  try { data = await res.json(); } catch (e) { data = { error: `HTTP ${res.status}` }; }
  if (!res.ok && !data.error) data.error = `HTTP ${res.status}`;
  return data;
}

const JUDGE_LABEL = { llm: "LLM", jev: "Jev", openrouter: "Jev（OpenRouter）", openai: "OpenAI",
  azure: "Azure OpenAI" };
const JUDGE_PROVIDERS = ["openai", "azure", "openrouter"];

function esc(s) {
  return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

/* 長い名前（文書名・フォルダ名など）: 画面では「…」で切り、切れているときだけ、マウスを載せると正式名称を吹き出しで出す。
   - nm(名前): 1 行に収まらない分を CSS で「…」にする <span class="nm" data-full="名前">
   - clip(名前, 字数): 字数で切る（選択肢・ボタンなど CSS で切れない所）。切った要素には data-full に正式名称を入れる
   吹き出しは [data-full] の要素で、実際に切れているときだけ出る。吹き出しに収まらないほど長い名前は吹き出しの中でも 6 行で切る */
function clip(s, n) {
  const a = [...String(s ?? "")];
  return a.length > n ? a.slice(0, n - 1).join("") + "…" : a.join("");
}

function nm(name, shown = name, cls = "") {
  return `<span class="nm${cls ? ` ${cls}` : ""}" data-full="${esc(name)}">${esc(shown)}</span>`;
}

const nameTip = (() => {
  let tip = null, cur = null, over = null;
  const isCut = (el) => el instanceof SVGElement
    || el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1
    || !el.textContent.includes(el.dataset.full);
  let byFocus = false;
  function hide() {
    if (tip) tip.hidden = true;
    cur = null;
    byFocus = false;
  }
  const reset = () => { hide(); over = null; };     // スクロール・クリックで消す（名前の上で動かせばまた出る）
  function show(el) {
    const full = el.dataset.full;
    if (!full || !el.isConnected || !isCut(el)) return;
    if (!tip) {
      tip = document.createElement("div");
      tip.className = "name-tip"; tip.id = "name-tip"; tip.setAttribute("role", "tooltip");
      tip.innerHTML = '<span class="txt"></span>';
      document.body.appendChild(tip);
    }
    cur = el;
    tip.firstChild.textContent = full;
    tip.hidden = false;
    const r = el.getBoundingClientRect(), t = tip.getBoundingClientRect();
    const above = r.top - t.height - 10 >= 4;
    const left = Math.max(8, Math.min(r.left, innerWidth - t.width - 8));
    tip.style.left = `${left}px`;
    tip.style.top = `${above ? r.top - t.height - 8 : Math.min(r.bottom + 8, innerHeight - t.height - 4)}px`;
    tip.classList.toggle("below", !above);
    tip.style.setProperty("--ax", `${Math.max(12, Math.min(t.width - 12, r.left + Math.min(r.width / 2, 24) - left))}px`);
  }
  const onMove = (ev) => {
    const el = ev.target.closest ? ev.target.closest("[data-full]") : null;
    if (el === over) return;
    over = el;
    hide();
    if (el) show(el);
  };
  document.addEventListener("mouseover", onMove);
  document.addEventListener("mousemove", onMove, { passive: true });
  document.addEventListener("mouseout", (ev) => { if (!ev.relatedTarget) reset(); });
  document.addEventListener("focusin", (ev) => {     // キーボードで移ったときも出す
    const t = ev.target;
    if (!t.matches || !t.matches(":focus-visible")) return;
    const el = t.closest("[data-full]") || (t.closest("label, button, [tabindex]") || t).querySelector("[data-full]");
    if (!el) return;
    hide();
    show(el);
    byFocus = cur === el;
  });
  document.addEventListener("focusout", () => { if (byFocus) hide(); });
  document.addEventListener("scroll", reset, true);
  document.addEventListener("pointerdown", reset, true);
  document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") reset(); });
  return { hide: reset };
})();

// 説明の i（v0.27.1）: いつも出さなくてよい長い説明は、i を押したときだけ出す。
// 開いた説明はキーで覚え、画面を描き直しても開いたままにする（ページを開き直すと閉じる）。
// 静的な HTML: <button type="button" class="info-btn" data-info="KEY"></button> と <p class="hint info-body" id="info-KEY" hidden>…</p>
// 動的な HTML: infoBtn("KEY") と infoBody("KEY", html)
const infoOpen = new Set();
function infoBtn(key, label = "説明") {
  const open = infoOpen.has(key);
  return `<button type="button" class="info-btn" data-info="${esc(key)}" aria-controls="info-${esc(key)}" aria-expanded="${open}"`
    + ` aria-label="${esc(label)}" title="${esc(label)}を${open ? "閉じる" : "見る"}">i</button>`;
}
function infoBody(key, html, tag = "p", cls = "") {
  return `<${tag} class="hint info-body${cls ? ` ${cls}` : ""}" id="info-${esc(key)}"${infoOpen.has(key) ? "" : " hidden"}>${html}</${tag}>`;
}
function infoInit(root = document) {
  for (const b of root.querySelectorAll(".info-btn:not([aria-controls])")) {
    const key = b.dataset.info, label = b.dataset.label || "説明";
    const open = infoOpen.has(key);
    b.type = "button";
    b.textContent = "i";
    b.setAttribute("aria-controls", `info-${key}`);
    b.setAttribute("aria-expanded", String(open));
    b.setAttribute("aria-label", label);
    b.title = `${label}を${open ? "閉じる" : "見る"}`;
    const body = document.getElementById(`info-${key}`);
    if (body) body.hidden = !open;
  }
}
function infoToggle(key, open) {
  const body = document.getElementById(`info-${key}`);
  if (open === undefined) open = body ? body.hidden : !infoOpen.has(key);
  if (open) infoOpen.add(key); else infoOpen.delete(key);
  if (body) body.hidden = !open;
  for (const b of document.querySelectorAll(`.info-btn[data-info="${CSS.escape(key)}"]`)) {
    b.setAttribute("aria-expanded", String(open));
    b.title = `${b.getAttribute("aria-label") || "説明"}を${open ? "閉じる" : "見る"}`;
  }
}
// 先に受け取って、カードを押すと直す・行を押すと開くなど、外側の動きを起こさない
document.addEventListener("click", (ev) => {
  const b = ev.target.closest ? ev.target.closest(".info-btn") : null;
  if (!b) return;
  ev.preventDefault();
  ev.stopPropagation();
  infoToggle(b.dataset.info);
}, true);
infoInit();

function fmtDate(t) {
  if (!t) return "";
  const d = new Date(t * 1000);
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function fmtSize(n) {
  if (n > 1048576) return `${(n / 1048576).toFixed(1)}MB`;
  if (n > 1024) return `${Math.round(n / 1024)}KB`;
  return `${n}B`;
}

function fmtScore(v) {
  if (v === undefined || v === null || v === "") return "";
  const n = Number(v);
  if (!isFinite(n)) return esc(v);
  return Math.abs(n) >= 10 ? n.toFixed(1) : Math.abs(n) >= 0.1 ? n.toFixed(3) : n.toPrecision(3);
}

function sensBadge(s) {
  return s === "public" ? '<span class="badge public">公開</span>'
    : '<span class="badge internal">社外秘</span>';
}

function store(key, value) {           // 表示の好み（フォルダの開閉）だけを保存。使えなくても動く
  try { if (value === undefined) return JSON.parse(localStorage.getItem(key) || "null"); localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* 保存できない環境 */ }
  return null;
}

let toastTimer = null;
/* 右下の知らせ。opts.label を渡すと操作のボタン（「元に戻す」「開く」）を付ける */
function toast(msg, opts = {}) {
  let el = $("#toast");
  if (!el) {
    el = document.createElement("div"); el.id = "toast"; el.className = "toast";
    el.setAttribute("role", "status"); el.setAttribute("aria-live", "polite");
    document.body.appendChild(el);
  }
  el.textContent = "";
  const span = document.createElement("span");
  span.textContent = msg;
  el.appendChild(span);
  if (opts.label) {
    const b = document.createElement("button");
    b.type = "button"; b.className = "toast-act"; b.textContent = opts.label;
    b.addEventListener("click", () => { el.classList.remove("show"); if (opts.onClick) opts.onClick(); });
    el.appendChild(b);
  }
  el.classList.toggle("has-act", !!opts.label);
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), opts.ms || (opts.label ? 8000 : 3200));
}

/* 安全な Markdown 風レンダリング（入力は必ずエスケープしてから整形） */
function renderMd(text) {
  const lines = esc(text || "").split("\n");
  const out = [];
  let list = null, inCode = false, table = [];
  const flushList = () => { if (list) { out.push(`</${list}>`); list = null; } };
  const flushTable = () => {
    if (!table.length) return;
    const rows = table.filter((r) => !/^\|?\s*:?-{2,}/.test(r));
    out.push("<table>" + rows.map((r, i) => "<tr>" + r.replace(/^\||\|$/g, "").split("|")
      .map((c) => i === 0 ? `<th>${c.trim()}</th>` : `<td>${c.trim()}</td>`).join("") + "</tr>").join("") + "</table>");
    table = [];
  };
  for (const line of lines) {
    if (line.trim().startsWith("```")) {
      flushList(); flushTable();
      out.push(inCode ? "</pre>" : "<pre>");
      inCode = !inCode;
      continue;
    }
    if (inCode) { out.push(line + "\n"); continue; }
    if (/^\s*\|.*\|\s*$/.test(line)) { flushList(); table.push(line.trim()); continue; }
    flushTable();
    const h = line.match(/^(#{1,4})\s+(.*)/);
    if (h) { flushList(); out.push(`<h${h[1].length <= 2 ? 3 : 4}>${h[2]}</h${h[1].length <= 2 ? 3 : 4}>`); continue; }
    const ul = line.match(/^\s*[-*・●]\s+(.*)/);
    const ol = line.match(/^\s*\d+[.)．]\s+(.*)/);
    if (ul || ol) {
      const kind = ul ? "ul" : "ol";
      if (list !== kind) { flushList(); out.push(`<${kind}>`); list = kind; }
      out.push(`<li>${(ul || ol)[1]}</li>`);
      continue;
    }
    flushList();
    if (line.trim()) out.push(`<p>${line}</p>`);
  }
  flushList(); flushTable();
  if (inCode) out.push("</pre>");
  return out.join("")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\[((?:S|D|C|W)\d+)\]/g, (m, ref) => `<span class="cite${ref[0] === "W" ? " web" : ""}" data-ref="${ref}" tabindex="0"`
      + `${ref[0] === "W" ? ' title="外部（Web のページ・渡した資料）"' : ""}>${ref}</span>`);
}

// ---------------------------------------------------------------- tabs / status

function showTab(name) {
  $$(".tab").forEach((b) => {
    const on = b.dataset.tab === name;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
    b.tabIndex = on ? 0 : -1;
  });
  $$(".panel").forEach((p) => p.classList.toggle("hidden", p.id !== `tab-${name}`));
  if (name === "docs") loadDocs();
  if (name === "graph") loadGraph();
  if (name === "settings") loadSettings();
  if (name === "chat") refreshChatHead();
  if (name === "research") loadResearch();
}
$$(".tab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
{ // 幅が狭いとヘッダーが 2 段になるので、相談と調査の画面の高さをヘッダーに合わせる
  const bar = $(".topbar");
  const setH = () => document.documentElement.style.setProperty("--topbar-h", `${bar.offsetHeight}px`);
  setH();
  if (window.ResizeObserver) new ResizeObserver(setH).observe(bar);
}
$("#tabs").addEventListener("keydown", (e) => {   // ←→・Home・End でタブを移る
  const tabs = $$(".tab"), i = tabs.indexOf(document.activeElement);
  if (i < 0) return;
  const j = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
  if (j === undefined) return;
  e.preventDefault();
  const t = tabs[(j + tabs.length) % tabs.length];
  t.focus();
  showTab(t.dataset.tab);
});

async function pollStatus() {
  const st = await api("/api/status");
  if (st.error) return;
  state.status = st;
  rsWatchStatus(st.research);
  if (st.version) $("#brand-ver").textContent = `v${st.version}`;
  const prof = (n, label) => {
    const p = st.profiles[n];
    const cls = p.chat ? "ok" : "ng";
    return `<span title="${esc(p.provider)} / ${esc(p.model || "未設定")}${p.embed ? "・埋め込みあり" : ""}">`
      + `<span class="dot ${cls}"></span>${label}${p.chat ? "" : "（未設定）"}</span>`;
  };
  const busy = st.indexer.busy ?? ((st.indexer.current ? 1 : 0) + st.indexer.pending.length);
  const lw = st.indexer.later_waiting || {};
  const running = (st.indexer.running || []).filter((r) => r.stage !== "extract").length;
  const busyTitle = busy ? `抽出待ち ${st.indexer.extract_waiting ?? 0} 件・同時に処理中 ${running} 件・順番待ち: 埋め込み ${lw.embed ?? 0} / `
    + `要約 ${lw.summary ?? 0} / グラフ抽出 ${lw.graph ?? 0}（抽出が済んだ文書は検索・相談に使えます）` : "";
  $("#conn-status").innerHTML = prof("local", "ローカル") + prof("cloud", "クラウド")
    + `<span title="${esc(busyTitle)}"><span class="dot ${busy ? "busy" : "ok"}"></span>`
    + `${busy ? `取り込み中 ${busy} 件` : `文書 ${st.docs} 件`}</span>`;
  if (busy && !$("#tab-docs").classList.contains("hidden")) loadDocs(true);
  if (state._wasBusy && !busy) { loadDocs(true); renderExamples(); }
  state._wasBusy = !!busy;
}

// ---------------------------------------------------------------- 相談先（相談の範囲）

function scopeFolders(scope) {
  const f = [...((scope && scope.folders) || [])];
  if (scope && scope.folder) f.push(scope.folder);
  return [...new Set(f.filter(Boolean))];
}

function inScope(d, scope) {
  const fs = scopeFolders(scope), ids = (scope && scope.doc_ids) || [];
  if (fs.length || ids.length) {
    if (!(ids.includes(d.id) || fs.some((f) => d.folder === f || d.folder.startsWith(f + "/")))) return false;
  }
  const tags = (scope && scope.tags) || [];
  return !tags.length || tags.some((t) => (d.tags || []).includes(t));
}

function describeScope(scope) {
  const fs = scopeFolders(scope), ids = (scope && scope.doc_ids) || [];
  const parts = [], full = [];
  if (fs.length) {
    parts.push("📁 " + fs.slice(0, 3).join("、") + (fs.length > 3 ? ` ほか ${fs.length - 3}` : ""));
    full.push("📁 " + fs.join("、"));
  }
  if (ids.length) {
    const names = ids.map((id) => (state.docs.find((d) => d.id === id) || {}).title || "（削除された文書）");
    parts.push("📄 " + names.slice(0, 2).map((n) => clip(n, 20)).join("、") + (names.length > 2 ? ` ほか ${names.length - 2}` : ""));
    full.push("📄 " + names.join("、"));
  }
  const hits = state.docs.filter((d) => inScope(d, scope));
  return { label: parts.join(" ＋ ") || "📚 すべての文書", full: full.join(" ＋ ") || "📚 すべての文書", docs: hits.length, hits,
    internal: hits.filter((d) => d.sensitivity !== "public").length,
    public: hits.filter((d) => d.sensitivity === "public").length, all: !parts.length };
}

function currentScope() { return state.chat ? (state.chat.scope || {}) : (state.pendingScope || {}); }

function graphSummary(hits) {
  const counts = {};
  for (const d of hits) {
    const g = (d.readings || {}).graph;
    const key = g ? (MODE_LABEL[g.mode || "standard"] || g.mode) : "グラフなし";
    counts[key] = (counts[key] || 0) + 1;
  }
  return Object.entries(counts).sort((a, b) => b[1] - a[1]).map(([k, n]) => `${k} ${n}`).join("・");
}

const STRATEGY_NOTE = {
  auto: "自動: 事実・比較 → 🌲DecisionRAG＋🔎ハイブリッド ／ 関係 → 🕸GraphRAG＋🔎ハイブリッド ／ 要約 → 📑文書要約＋🧩コミュニティ要約",
  fast: "速さ優先: 🔤全文＋🔎埋め込み＋🕸GraphRAG を毎回使い、LLM は回答の 1 回だけ（ルーター・根拠チェックを省く）",
  custom: "選んで使う: 「使う RAG」でチェックした方式を、質問の種類にかかわらず毎回使う",
  decision: "DecisionRAG のみ: 検索器を使わず、フォルダ→文書→節→段落を判定モデルでたどる",
  classic: "従来型: 🔎全文（BM25）＋埋め込み＋🕸GraphRAG（関係の質問）を RRF で統合（DecisionRAG なし）",
};
// 設定タブの「GraphRAG の方式」が LazyGraphRAG のとき
const STRATEGY_NOTE_LAZY = {
  auto: "自動: 事実・比較 → 🌲DecisionRAG＋🔎ハイブリッド ／ 関係 → 🦥LazyGraphRAG＋🔎ハイブリッド ／ 要約 → 📑文書要約＋🦥LazyGraphRAG",
  classic: "従来型: 🔎全文（BM25）＋埋め込み＋🦥LazyGraphRAG（関係・要約の質問）を RRF で統合（DecisionRAG なし）",
};
function strategyNote(strategy) {
  const lazy = (ragCatalog() || {}).graph_method === "lazy";
  return (lazy && STRATEGY_NOTE_LAZY[strategy]) || STRATEGY_NOTE[strategy] || "";
}
// 自動・従来型で、方式を使う質問の種類
const AUTO_WHEN = { decision: "事実・比較の質問", graph: "関係・比較・要約の質問か、固有の対象を含む質問",
  summary: "要約の質問", community: "要約の質問（文書 4 件以上）", multi: "比較の質問", lazy: "関係・要約の質問",
  bm25: "毎回", vector: "毎回（埋め込みモデルがあれば）", router: "毎回", crag: "事実・関係・比較の質問", rerank: "毎回" };
const METHOD_ICON2 = { bm25: "🔤", vector: "🔎", graph: "🕸", lazy: "🦥", zero: "🧮", decision: "🌲", summary: "📑", community: "🧩",
  multi: "🔀", router: "🧭", crag: "↻", rerank: "⇅" };

function ragCatalog() { return (state.config && state.config.rag_methods) || null; }

function effectiveMethods(strategy, chat) {
  const cat = ragCatalog();
  if (!cat) return [];
  if (strategy === "custom") {
    const m = (chat && chat.methods && chat.methods.length) ? chat.methods
      : ((state.config.rag && state.config.rag.custom_methods) || []);
    return cat.order.filter((x) => m.includes(x));
  }
  return (cat.strategies[strategy] || cat.strategies.auto).methods;
}

function estimate(methods, dynamic) {
  // 1 問あたりの LLM 呼び出しの目安。自動・従来型は質問の種類で使う方式が変わるので、
  // DecisionRAG（事実・比較）とコミュニティ要約（要約）は同じ質問では重ならないものとして最大を数える
  const cat = ragCatalog();
  const rag = (state.config && state.config.rag) || {};
  const budget = (cat ? cat.decision_budget : 8) + (rag.decision_choice === false ? 0 : 1);
  const parts = ["回答 1"];
  let total = 1, embed = 0;
  const cost = {};
  for (const m of cat ? cat.order : []) {
    if (!methods.includes(m)) continue;
    const info = cat.methods[m];
    const n = info.llm === "budget" ? budget : info.llm === "lazy" ? (cat.lazy_calls || 4) : Number(info.llm) || 0;
    cost[m] = n;
    if (n) parts.push(`${info.label} ${["decision", "community", "lazy"].includes(m) ? "最大 " : ""}${n}`);
    if (info.embed === 1) embed += 1;
  }
  if (dynamic) {
    const c = (m) => cost[m] || 0;
    total += c("router") + c("rerank") + Math.max(c("decision") + c("crag"), c("lazy") + c("crag"), c("community"), c("crag"));
  } else {
    total += Object.values(cost).reduce((a, b) => a + b, 0);
  }
  return { total, embed, parts };
}

function costText(m, info, cat) {
  if (info.llm === "budget") return `LLM 最大 ${cat.decision_budget + 1} 回`;
  if (info.llm === "lazy") return `LLM 最大 ${cat.lazy_calls} 回（${cat.lazy_budget} 段落まで確認）`;
  if (info.llm) return m === "community" ? "LLM 最大 5 回（初回）" : `LLM ${info.llm} 回`;
  if (info.embed === 1) return "埋め込み 1 回";
  if (info.embed === "targets") return "埋め込み（対象ごと）";
  return "LLM 0 回";
}

function renderRagPanel() {
  const cat = ragCatalog();
  const box = $("#rag-list");
  if (!cat || !box) return;
  const strategy = $("#chat-strategy").value;
  const dynamic = cat.strategies[strategy] ? cat.strategies[strategy].dynamic : false;
  const methods = effectiveMethods(strategy, state.chat);
  const row = (m) => {
    const info = cat.methods[m];
    const on = methods.includes(m);
    return `<label class="rag-item ${on ? "on" : ""} ${dynamic ? "locked" : ""}" title="${esc(info.desc)}">
      <input type="checkbox" data-method="${m}" ${on ? "checked" : ""} ${dynamic ? "disabled" : ""}>
      <span class="rag-name">${METHOD_ICON2[m] || ""} ${esc(info.label)}</span>
      <span class="rag-cost ${info.llm ? "llm" : ""}">${esc(costText(m, info, cat))}</span>
      <span class="rag-desc">${esc(info.desc)}${dynamic && on ? `<span class="rag-when">自動で使うとき: ${esc(AUTO_WHEN[m] || "")}</span>` : ""}</span></label>`;
  };
  const lockNote = dynamic ? `<div class="rag-lock">「${esc((cat.strategies[strategy] || {}).label || "")}」は質問の種類で方式を使い分けます（下の表示は使うことがある方式）。
      自分で選ぶには <button class="btn small" id="rag-to-custom">選んで使うに切り替える</button></div>` : "";
  box.innerHTML = `${lockNote}<div class="rag-group-title">${dynamic ? "検索の方式（質問の種類で使い分け、RRF で統合）" : "検索の方式（選んだものを毎回使い、RRF で統合）"}</div>${cat.retrievers.map(row).join("")}
    <div class="rag-group-title">補助の LLM 処理</div>${cat.helpers.map(row).join("")}`;
  const est = estimate(methods, dynamic);
  $("#rag-est").textContent = `1 問の LLM 呼び出し: ${dynamic ? "質問の種類により最大 " : ""}${est.total} 回（${est.parts.join("・")}）`
    + (est.embed ? `・埋め込み ${est.embed} 回` : "");
  const labels = methods.filter((m) => cat.retrievers.includes(m)).map((m) => cat.methods[m].label);
  $("#rag-summary").textContent = `${(cat.strategies[strategy] || {}).label || strategy}: ${labels.join("＋") || "（なし）"}`
    + `　LLM ${dynamic ? "最大 " : ""}${est.total} 回`;
  $("#rag-presets").innerHTML = [["fast", "速さ優先"], ["hybrid", "全文＋埋め込みだけ"], ["graph", "GraphRAG 重視"],
    ["lazy", "LazyGraphRAG 重視"], ["all", "全部"]]
    .map(([k, l]) => `<button class="btn small" data-preset="${k}">${l}</button>`).join("");
  const toCustom = $("#rag-to-custom");
  if (toCustom) toCustom.addEventListener("click", () => { $("#chat-strategy").value = "custom"; updateChat({ strategy: "custom" }); });
  $$("#rag-list [data-method]").forEach((el) => el.addEventListener("change", () => {
    const cur = new Set(effectiveMethods($("#chat-strategy").value, state.chat));
    if (el.checked) cur.add(el.dataset.method); else cur.delete(el.dataset.method);
    setMethods([...cur]);
  }));
  $$("#rag-presets [data-preset]").forEach((el) => el.addEventListener("click", () => {
    const k = el.dataset.preset;
    if (k === "fast") { updateChat({ strategy: "fast" }); return; }
    setMethods({ hybrid: ["bm25", "vector"], graph: ["bm25", "vector", "graph", "crag"],
      lazy: ["bm25", "vector", "lazy"], all: cat.order.slice() }[k]);
  }));
}

function setMethods(methods) {
  const cat = ragCatalog();
  if (cat && !methods.some((m) => cat.retrievers.includes(m))) {
    $("#chat-hint").textContent = "検索の方式を 1 つ以上選んでください（全文・埋め込み・GraphRAG など）";
    renderRagPanel();
    return;
  }
  $("#chat-hint").textContent = "";
  updateChat({ strategy: "custom", methods });
}

$("#rag-default").addEventListener("click", async () => {
  const strategy = $("#chat-strategy").value;
  const rag = { default_strategy: strategy };
  if (strategy === "custom") rag.custom_methods = effectiveMethods("custom", state.chat);
  state.config = await api("/api/config", { rag });
  toast(`新しい相談の既定を「${(ragCatalog().strategies[strategy] || {}).label || strategy}」にしました`);
  renderRagPanel();
});

function refreshChatHead(flash) {
  const c = state.chat;
  const scope = currentScope();
  const info = describeScope(scope);
  $("#chat-title").value = c ? c.title : "";
  $("#chat-mode").value = c ? c.mode : ((state.config && state.config.policy && state.config.policy.chat_mode) || "auto");
  $("#chat-strategy").value = c ? (c.strategy || "auto")
    : ((state.config && state.config.rag && state.config.rag.default_strategy) || "auto");
  $("#chat-beam").value = c && c.decision_beam ? c.decision_beam : "";
  const defBeam = state.config && state.config.rag ? state.config.rag.decision_beam : 4;
  $("#chat-beam").placeholder = `既定 ${defBeam}`;
  $("#chat-beam-box").classList.toggle("hidden", $("#chat-strategy").value === "classic");
  $("#scope-label").textContent = info.label;
  $("#scope-label").dataset.full = info.full;
  const cloud = $("#chat-mode").value === "cloud";
  $("#scope-count").textContent = `${info.docs} 文書（社外秘 ${info.internal}・公開 ${info.public}）`
    + (cloud ? ` → クラウドモードのため公開 ${info.public} 文書だけを検索` : "");
  $("#scope-bar").classList.toggle("narrow", !info.all);
  $("#q").placeholder = `${info.label}（${cloud ? info.public : info.docs} 文書）に質問 — Enter で送信、Shift+Enter で改行`;
  const gs = graphSummary(info.hits);
  $("#strategy-note").textContent = strategyNote($("#chat-strategy").value)
    + (gs ? ` ／ この相談先のグラフ: ${gs}` : "");
  renderRagPanel();
  if (flash) {
    const bar = $("#scope-bar");
    bar.classList.remove("flash"); void bar.offsetWidth; bar.classList.add("flash");
  }
}

async function setScope(scope, { asNew = false } = {}) {
  if (asNew || !state.chat) {
    await newChat(scope);
  } else {
    await updateChat({ scope });
    refreshChatHead(true);
  }
}

// 相談先の選択ダイアログ
const scopeDraft = { folders: new Set(), docs: new Set(), target: "chat", onApply: null };
function openScopeModal(target, initial) {
  // 調査の依頼・ひな形で始めるときも同じダイアログで範囲を選ぶ（ひな形は onApply に渡す）
  scopeDraft.target = ["research", "template"].includes(target) ? target : "chat";
  if (target !== "template") scopeDraft.onApply = null;
  const forResearch = scopeDraft.target !== "chat";
  const scope = target === "template" ? initial || {} : forResearch ? rs.scope : currentScope();
  $("#scope-modal").classList.toggle("over", target === "template");
  scopeDraft.folders = new Set(scopeFolders(scope));
  scopeDraft.docs = new Set(scope.doc_ids || []);
  $("#sp-doc-q").value = "";
  renderScopeModal();
  $("#sp-title").textContent = forResearch ? "調べる範囲を選ぶ" : "相談先を選ぶ";
  $("#sp-new").classList.toggle("hidden", forResearch || !(state.chat && state.messages.length));
  $("#sp-apply").textContent = forResearch ? "この範囲で調べる"
    : state.chat && state.messages.length ? "この相談の相談先を変える" : "この相談先にする";
  $("#scope-modal").classList.remove("hidden");
}

function renderScopeModal() {
  $("#sp-folders").innerHTML = state.folders.filter((f) => f.path).map((f) => `
    <label class="scope-item" style="padding-left:${4 + (f.depth - 1) * 16}px">
      <input type="checkbox" data-folder="${esc(f.path)}" ${scopeDraft.folders.has(f.path) ? "checked" : ""}>
      ${nm(f.name, `📁 ${f.name}`, "si-name")} <span class="cnt">${f.count}</span></label>`).join("")
    || '<p class="hint">フォルダはまだありません（文書タブで作れます）。</p>';
  const q = $("#sp-doc-q").value.trim().toLowerCase();
  const docs = state.docs.filter((d) => !q || (d.title + " " + d.folder + " " + d.filename).toLowerCase().includes(q));
  $("#sp-docs").innerHTML = docs.map((d) => `
    <label class="scope-item"><input type="checkbox" data-doc="${d.id}" ${scopeDraft.docs.has(d.id) ? "checked" : ""}>
      ${nm(d.title, `📄 ${d.title}`, "si-name")} ${d.sensitivity === "public" ? "" : '<span class="badge internal">秘</span>'}
      ${nm(d.folder || "（フォルダなし）", undefined, "muted si-folder")}</label>`).join("")
    || '<p class="hint">該当する文書はありません。</p>';
  $$("#sp-folders [data-folder]").forEach((el) => el.addEventListener("change", () => {
    el.checked ? scopeDraft.folders.add(el.dataset.folder) : scopeDraft.folders.delete(el.dataset.folder);
    updateScopePreview();
  }));
  $$("#sp-docs [data-doc]").forEach((el) => el.addEventListener("change", () => {
    el.checked ? scopeDraft.docs.add(el.dataset.doc) : scopeDraft.docs.delete(el.dataset.doc);
    updateScopePreview();
  }));
  updateScopePreview();
}

function draftScope() { return { folders: [...scopeDraft.folders], doc_ids: [...scopeDraft.docs], tags: [] }; }

function updateScopePreview() {
  const info = describeScope(draftScope());
  const list = info.hits.slice(0, 8).map((d) => `<span data-full="${esc(d.title)}">${esc(clip(d.title, 24))}</span>`).join("、");
  $("#sp-preview").innerHTML = `<b data-full="${esc(info.full)}">${esc(info.label)}</b> → ${info.docs} 文書（社外秘 ${info.internal}・公開 ${info.public}）`
    + (info.all ? "" : `<div class="muted">${list}${info.docs > 8 ? ` ほか ${info.docs - 8} 件` : ""}</div>`);
  $$("#sp-docs [data-doc]").forEach((el) => {     // フォルダで入っている文書は印を付ける
    const d = state.docs.find((x) => x.id === el.dataset.doc);
    const viaFolder = d && [...scopeDraft.folders].some((f) => d.folder === f || d.folder.startsWith(f + "/"));
    el.closest(".scope-item").classList.toggle("via-folder", !!viaFolder && !el.checked);
  });
}

$("#scope-change").addEventListener("click", () => openScopeModal("chat"));
$("#sp-doc-q").addEventListener("input", renderScopeModal);
$("#sp-close").addEventListener("click", () => $("#scope-modal").classList.add("hidden"));
$("#sp-all").addEventListener("click", () => { scopeDraft.folders.clear(); scopeDraft.docs.clear(); renderScopeModal(); });
$("#sp-apply").addEventListener("click", async () => {
  $("#scope-modal").classList.add("hidden");
  if (scopeDraft.target === "template") { if (scopeDraft.onApply) scopeDraft.onApply(draftScope()); return; }
  if (scopeDraft.target === "research") { rs.scope = draftScope(); renderResearchRequest(); return; }
  await setScope(draftScope());
});
$("#sp-new").addEventListener("click", async () => {
  $("#scope-modal").classList.add("hidden");
  await setScope(draftScope(), { asNew: true });
});

// ---------------------------------------------------------------- 相談

async function loadChats() {
  const r = await api("/api/chats");
  state.chats = r.chats || [];
  renderChatList();
}

function renderChatList() {
  $("#chat-items").innerHTML = state.chats.map((c) => {
    const info = c.scope_info || describeScope(c.scope || {});
    return `<div class="chat-item ${state.chat && state.chat.id === c.id ? "active" : ""}" data-id="${c.id}">
      <div class="t-wrap"><span class="t" data-full="${esc(c.title || "新しい相談")}">${esc(c.title || "新しい相談")}</span>
        <span class="chat-scope" data-full="相談先: ${esc(info.full || info.label)}（${info.docs} 文書）">${esc(info.label)} ・ ${info.docs}</span></div>
      ${c.touched_internal ? '<span class="badge internal" title="社外秘資料を参照済み">秘</span>' : ""}
      <span class="x" data-del="${c.id}" title="削除">×</span>
    </div>`;
  }).join("") || '<p class="hint">まだ相談はありません。</p>';
  $$("#chat-items .chat-item").forEach((el) => el.addEventListener("click", (ev) => {
    if (ev.target.dataset.del) return;
    openChat(el.dataset.id);
  }));
  $$("#chat-items [data-del]").forEach((el) => el.addEventListener("click", async () => {
    if (!confirm("この相談を削除しますか？")) return;
    await api(`/api/chats/${el.dataset.del}/delete`, {});
    if (state.chat && state.chat.id === el.dataset.del) { state.chat = null; state.messages = []; renderMessages(); refreshChatHead(); }
    loadChats();
  }));
}

async function newChat(scope) {
  const r = await api("/api/chats", { scope: scope || state.pendingScope || {}, mode: $("#chat-mode").value });
  state.chat = r.chat; state.messages = [];
  state.pendingScope = {};
  await loadChats();
  refreshChatHead(true); renderMessages();
  $("#q").focus();
  return r.chat;
}

async function openChat(id) {
  const r = await api(`/api/chats/${id}`);
  if (r.error) return;
  const changed = !state.chat || state.chat.id !== id;
  state.chat = r.chat; state.messages = r.messages;
  renderChatList(); refreshChatHead(changed); renderMessages();
}

async function updateChat(fields) {
  if (!state.chat) await newChat(fields.scope);
  const r = await api(`/api/chats/${state.chat.id}/update`, fields);
  if (r.chat) { state.chat = r.chat; refreshChatHead(); loadChats(); }
}

$("#chat-mode").addEventListener("change", () => {
  if (state.chat) updateChat({ mode: $("#chat-mode").value }); else refreshChatHead();
});
$("#chat-strategy").addEventListener("change", () => {
  const strategy = $("#chat-strategy").value;
  if (strategy === "custom") $("#rag-panel").open = true;
  updateChat({ strategy });
});
$("#chat-beam").addEventListener("change", () => {
  const v = $("#chat-beam").value.trim();
  updateChat({ decision_beam: v ? Math.max(1, Math.min(10, Number(v) || 0)) : 0 });
});
$("#chat-title").addEventListener("change", () => updateChat({ title: $("#chat-title").value }));
$("#chat-new").addEventListener("click", () => {
  // 新しい相談は「すべての文書」から。相談先は空の画面のボタンか「相談先を変える」で選ぶ
  state.chat = null; state.messages = []; state.pendingScope = {};
  renderChatList(); refreshChatHead(true); renderMessages();
  $("#q").focus();
});

function renderExamples() {
  const box = $("#examples");
  if (!box) return;
  const ex = [{ q: "取り込んだ資料の全体像を要約して" }];
  const docs = state.docs.filter((d) => d.status === "ready" && inScope(d, currentScope()));
  if (docs[0]) ex.push({ q: `「${docs[0].title}」の要点は？`, shown: `「${clip(docs[0].title, 24)}」の要点は？` });
  const kws = docs.flatMap((d) => d.keywords || []).filter((k, i, a) => a.indexOf(k) === i);
  if (kws[0]) ex.push({ q: `${kws[0]}について教えて` });
  if (kws[1] && kws[2]) ex.push({ q: `${kws[1]}と${kws[2]}の関係は？` });
  box.innerHTML = state.docs.length
    ? ex.map((e) => `<span class="example" data-q="${esc(e.q)}" data-full="${esc(e.q)}">${esc(e.shown || e.q)}</span>`).join("")
    : '<p>まず「文書」タブで文書を取り込んでください（サンプルも用意しています）。</p>';
  $$("#examples .example").forEach((el) => el.addEventListener("click", () => {
    $("#q").value = el.dataset.q; send();
  }));
  const picks = $("#scope-picks");
  if (!picks) return;
  const scope = currentScope();
  const cur = JSON.stringify({ f: scopeFolders(scope), d: scope.doc_ids || [] });
  const opts = [{ label: "📚 すべての文書", scope: {} }]
    .concat(state.folders.filter((f) => f.depth === 1).map((f) => ({ label: `📁 ${clip(f.name, 22)}（${f.count}）`, full: f.name, scope: { folders: [f.path] } })))
    .concat([...state.docs].sort((a, b) => b.updated_at - a.updated_at).slice(0, 3)
      .map((d) => ({ label: `📄 ${clip(d.title, 22)}`, full: d.title, scope: { doc_ids: [d.id] } })));
  picks.innerHTML = opts.map((o, i) => {
    const on = JSON.stringify({ f: scopeFolders(o.scope), d: o.scope.doc_ids || [] }) === cur;
    return `<button class="pick ${on ? "on" : ""}" data-i="${i}"${o.full ? ` data-full="${esc(o.full)}"` : ""}>${esc(o.label)}</button>`;
  }).join("") + '<button class="pick" data-more="1">その他を選ぶ…</button>';
  $$("#scope-picks .pick").forEach((el) => el.addEventListener("click", () => {
    if (el.dataset.more) { openScopeModal(); return; }
    const o = opts[Number(el.dataset.i)];
    if (state.chat) setScope(o.scope); else { state.pendingScope = o.scope; refreshChatHead(true); renderExamples(); }
  }));
}

function renderMessages() {
  const box = $("#messages");
  if (!state.messages.length) {
    box.innerHTML = "";
    box.appendChild(emptyChat());
    renderExamples();
    return;
  }
  box.innerHTML = state.messages.map(messageHtml).join("");
  bindMessageEvents(box);
  box.scrollTop = box.scrollHeight;
}

function emptyChat() {
  const div = document.createElement("div");
  div.className = "empty-chat"; div.id = "empty-chat";
  div.innerHTML = `<h2>どの文書に聞きますか？</h2>
    <p>相談先を選んでから質問してください。選んだ文書だけを検索して、出典付きで回答します（上の「相談先」にいつでも表示されます）。</p>
    <div class="scope-picks" id="scope-picks"></div>
    <div class="muted top-space">質問の例</div>
    <div class="examples" id="examples"></div>`;
  return div;
}

const METHOD_ICON = { decision: "🌲", hybrid: "🔎", bm25: "🔤", graph: "🕸", lazy: "🦥", zero: "🧮", multi: "🔀", summary: "📑",
  community: "🧩", crag: "↻", rerank: "⇅" };

function methodsHtml(meta) {
  let ms = meta.methods || [];
  if (!ms.length && (meta.via || []).length) ms = meta.via.map((v) => ({ id: "", label: v, detail: v }));   // 以前の回答
  if (!ms.length && !meta.profile) return "";
  const chips = ms.map((m) => `<span class="method m-${esc(m.id)}" title="${esc(m.detail)}">${METHOD_ICON[m.id] || "•"} ${esc(m.label)}`
    + `${m.hits ? `<span class="cnt">${m.hits}</span>` : ""}</span>`);
  const ans = meta.profile ? `<span class="method m-answer" title="回答を書いた LLM">✍ ${esc(meta.answer_model || "")}`
    + `（${meta.profile === "local" ? "ローカル" : "クラウド"}）</span>` : "";
  return `<div class="rag-flow"><span class="flow-k">使った RAG</span>${chips.join('<span class="arrow">＋</span>')}`
    + `${ans ? (chips.length ? '<span class="arrow">→</span>' : "") + ans : ""}</div>`;
}

function messageHtml(m, idx) {
  if (m.role === "user") {
    return `<div class="msg user"><div class="bubble">${esc(m.content)}</div></div>`;
  }
  const meta = m.meta || {};
  const route = meta.route || {};
  const badges = [];
  if (route.scope_label) {
    const n = `（${route.docs_in_scope ?? "-"} 文書）`;
    badges.push(`<span class="badge scope" data-full="相談先: ${esc(route.scope_full || route.scope_label)}${n}">相談先: ${esc(route.scope_label)}${n}</span>`);
  }
  if (route.type) badges.push(`<span class="badge">${ROUTE_LABEL[route.type] || route.type}</span>`);
  if (route.strategy_label) {
    const cat = ragCatalog();
    const sel = (route.selected || []).map((m) => (cat && cat.methods[m] ? cat.methods[m].label : m)).join("・");
    badges.push(`<span class="badge" title="この回答の検索方式${sel ? `（選んでいた方式: ${esc(sel)}）` : ""}">検索方式: ${esc(route.strategy_label)}</span>`);
  }
  if (meta.profile) badges.push(`<span class="badge ${meta.profile}">${meta.profile === "local" ? "ローカル LLM" : "クラウド LLM"}</span>`);
  else if (route.type) badges.push('<span class="badge ng">LLM なし（抜粋）</span>');
  if (route.retrieval) badges.push(meta.sensitivity === "internal"
    ? '<span class="badge internal">社外秘資料を含む</span>' : '<span class="badge public">公開資料のみ</span>');
  if (meta.decision && meta.decision.hits) {
    const j = (meta.decision.judges || []).map((x) => JUDGE_LABEL[x] || x).join("・");
    badges.push(`<span class="badge decision" title="文書の階層を判定モデルでたどって探しました（判定 ${meta.decision.calls} 回）">DecisionRAG${j ? "・" + esc(j) : ""}</span>`);
  }
  if (meta.elapsed) badges.push(`<span class="muted">${meta.elapsed}秒</span>`);
  const sources = sourcesHtml(m, idx);
  const trace = [];
  if (route.standalone && route.standalone !== (state.messages[idx - 1] || {}).content) {
    trace.push(`検索した質問: ${esc(route.standalone)}`);
  }
  if ((route.keywords || []).length) trace.push(`キーワード: ${esc(route.keywords.join("、"))}`);
  if ((meta.via || []).length) trace.push(`検索方法: ${esc(meta.via.join(" → "))}`);
  for (const s of meta.steps || []) trace.push(`${esc(s.t)}秒 ${esc(s.name)}: ${esc(s.detail)}`);
  if (meta.decision && meta.decision.path) {
    const lv = meta.decision.path.filter((p) => p.candidates).map((p) =>
      `${p.level + 1}回目: 候補 ${p.candidates} 件${p.trimmed ? `（判定回数の上限で ${p.trimmed} 件は未判定）` : ""} → `
      + (p.kept.length ? p.kept.map((k) => `${esc(k.title)}（確率 ${k.score}・経路 ${k.path ?? k.score}）`).join("、")
        : "展開なし")
      + (p.backtracked ? `　※前の段の次点へ ${p.backtracked} 本戻った` : ""));
    if (lv.length) trace.push(`DecisionRAG（ビーム幅 ${meta.decision.beam ?? "-"}）の経路: ${lv.join(" ／ ")}`);
    const a = meta.decision.api;
    if (a && a.calls) {
      trace.push(`判定 API（${esc(a.label)}）: ${a.calls} 回${a.cost ? `・$${a.cost}` : ""}`
        + `${a.input_tokens ? `・入力 ${a.input_tokens.toLocaleString()} トークン` : ""}`
        + `${a.refusals ? `・判定を断られた候補 ${a.refusals} 件` : ""}`);
    } else if (meta.decision.jev_cost) trace.push(`Jev の費用: $${meta.decision.jev_cost}`);   // 以前の回答
  }
  if (meta.llm) trace.push(`LLM 呼び出し: ローカル ${meta.llm.calls.local} 回 / クラウド ${meta.llm.calls.cloud} 回`);
  const warns = (meta.warnings || []).map((w) => `<div class="warn-line">⚠ ${esc(w)}</div>`).join("");
  const deep = m.id && route.retrieval ? `<div class="msg-acts"><button class="btn small" type="button" data-deep="${esc(m.id)}"
    title="この質問をテーマに、観点に分けて資料を調べ、出典付きの報告書にします（範囲・モードを引き継ぎます）">🔎 詳しく調べる</button></div>` : "";
  return `<div class="msg assistant" data-idx="${idx}"><div class="bubble">
    <div class="msg-meta">${badges.join("")}</div>
    ${methodsHtml(meta)}
    <div class="answer">${renderMd(m.content)}</div>
    ${warns}
    ${sources}
    ${deep}
    ${trace.length ? `<details class="trace"><summary>検索の流れ</summary>${trace.map((t) => `<div>${t}</div>`).join("")}</details>` : ""}
  </div></div>`;
}

/* 出典カード: 最初はたたんで S1 などの印だけを並べる（印にもマウスを載せると採用の根拠、押すと出典を開く）。
   開いた回答は、次の回答で一覧を描き直しても開いたまま（ページを開き直すと、またたたんだ状態から） */
const sourcesOpen = new Set();

function sourcesHtml(m, idx) {
  const list = (m.meta || {}).sources || [];
  if (!list.length) return "";
  const key = m.id != null ? `m${m.id}` : `i${idx}`;
  const open = sourcesOpen.has(key);
  const cited = list.filter((s) => s.used !== false).length;
  const count = `出典 ${list.length} 件${cited < list.length ? `（引用 ${cited}・引用なし ${list.length - cited}）` : ""}`;
  const chips = list.map((s) => `<button class="source-chip ${s.used === false ? "unused" : ""}" type="button" data-ref="${esc(s.ref)}"`
    + ` aria-label="${esc(s.ref)} ${esc(s.doc_title)}">${esc(s.ref)}</button>`).join("");
  return `<div class="sources-box ${open ? "open" : ""}" data-key="${esc(key)}">
    <div class="sources-head muted">
      <button class="src-toggle" type="button" aria-expanded="${open}" aria-controls="src-${idx}"
        title="出典カードを開く・たたむ"><span class="chev" aria-hidden="true">▸</span>${count}</button>
      <span class="src-chips">${chips}</span>
      <span class="src-hint">マウスを載せると採用の根拠・スコアを表示</span>
      <button class="btn small emap-open" type="button" data-emap="${idx}" title="質問から根拠の文書・箇所を通って回答の文までを図で見る（線をたどるアニメーション）">根拠マップ</button>
    </div>
    <div class="sources" id="src-${idx}">${list.map((s) => sourceHtml(s, idx)).join("")}</div></div>`;
}

function toggleSources(btn) {
  const box = btn.closest(".sources-box");
  const open = !box.classList.contains("open");
  box.classList.toggle("open", open);
  btn.setAttribute("aria-expanded", String(open));
  if (open) sourcesOpen.add(box.dataset.key); else sourcesOpen.delete(box.dataset.key);
}

function sourceHtml(s, idx) {
  if (s.kind === "web") {
    return `<div class="source web ${s.used === false ? "unused" : ""}" data-idx="${idx}" data-ref="${esc(s.ref)}" tabindex="0">
      <div class="src-head"><span class="ref web">${esc(s.ref)}</span>🌐 ${esc(s.doc_title)} <span class="rs-site st-${esc(s.site_type || "other")}">${esc(s.site_type_label || "")}</span>
        <span class="loc">${s.file ? "依頼で渡したファイル" : esc(s.site || "")}${s.fetched ? `・取得 ${esc(s.fetched)}` : ""}</span></div>
      <div class="snip">${esc((s.quotes || [])[0] || s.snippet || "")}</div>
      ${s.url ? `<div class="why-line"><a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer" data-ext-link>${esc(clip(s.url, 90))} ↗</a></div>` : ""}</div>`;
  }
  const icon = s.kind === "community" ? "🧩" : s.kind === "doc" ? "📑" : "📄";
  const w = s.why || {};
  const top = (w.signals || []).filter((x) => !x.sub).map((x) => x.name.replace(/（.*$/, "")).slice(0, 3).join("・");
  return `<div class="source ${s.used === false ? "unused" : ""}" data-idx="${idx}" data-ref="${esc(s.ref)}" tabindex="0">
    <div class="src-head"><span class="ref">${esc(s.ref)}</span>${s.sensitivity === "public" ? "" : '<span class="badge internal">秘</span> '}${icon} ${esc(s.doc_title)} <span class="loc">${esc(s.locator || "")}</span></div>
    <div class="snip">${esc(s.snippet || "")}</div>
    ${top ? `<div class="why-line">${w.fused_rank ? `総合 ${w.fused_rank} 位・` : ""}${esc(top)}${s.used === false ? "・引用なし" : ""}</div>` : ""}</div>`;
}

/* 採用根拠（出典にマウスを載せると、どの検索で何位・スコアいくつかを表示） */
function whyHtml(s) {
  const w = s.why;
  const head = `<div class="why-title"><b>${esc(s.ref)}</b> ${esc(s.doc_title)} <span class="muted">${esc(s.locator || "")}</span></div>`;
  if ((!w || !(w.signals || []).length) && !(w && w.research)) {
    return head + '<div class="muted">この出典には採用根拠の記録がありません（以前の回答）。</div>';
  }
  const rows = (w.signals || []).map((x) => `<tr class="${x.sub ? "sub" : ""}">
      <td>${x.sub ? "└ " : ""}${esc(x.name)}${x.weight && x.weight !== 1 ? `<span class="muted"> ×${x.weight}</span>` : ""}</td>
      <td class="num">${x.rank ? `${x.rank} 位` : ""}</td><td class="num">${fmtScore(x.score)}</td></tr>`
    + (x.note && !x.sub ? `<tr class="note"><td colspan="3">${esc(x.note)}</td></tr>` : "")).join("");
  const lines = [];
  if (w.research) {                    // 調査の報告書の出典: 引用した文（資料の本文そのまま）を先に、観点
    for (const q of (s.quotes || []).slice(0, 2)) lines.push(`<span class="why-quote">「${esc(q)}」</span>`);
    if (!(s.quotes || []).length) for (const f of (w.facts || []).slice(0, 3)) lines.push(`事実: ${esc(f)}`);
    if ((w.aspects || []).length) lines.push(`観点: ${esc(w.aspects.join("、"))}`);
    if (w.followup) lines.push(`追加の検索「${esc(w.followup)}」で見つけた段落`);
    if (w.web) {
      lines.push(`🌐 外部: ${s.file ? "依頼で渡したファイル" : esc(s.site || "")}（${esc(s.site_type_label || "")}）${s.fetched ? `・取得 ${esc(s.fetched)}` : ""}${s.published ? `・公開 ${esc(s.published)}` : ""}`);
      if (s.url) lines.push(`<span class="muted">${esc(clip(s.url, 90))}</span>`);
    }
  } else if (w.position) lines.push(`回答に渡した資料の ${w.position} 番目`);
  if (w.fused_rank) lines.push(`統合スコア（RRF）${fmtScore(w.fused)}・総合 ${w.fused_rank} 位`);
  if (w.rerank) lines.push(`再順位付け（LLM）: ${w.rerank.rank} 位（元 ${w.rerank.before} 位）`);
  if (w.crag) lines.push(`根拠不足の再検索（CRAG）「${esc(w.crag)}」で追加`);
  lines.push(w.research ? (s.used === false ? "報告書の本文では引用していない" : "報告書で引用")
    : s.used === false ? "回答では引用されなかった候補" : "回答で引用");
  const table = rows ? `<table class="why-table"><tr><th>検索</th><th>順位</th><th>スコア</th></tr>${rows}</table>` : "";
  const notes = `<div class="why-lines">${lines.map((l) => `<div>${l}</div>`).join("")}</div>`;
  if (w.web) return head + notes;                     // 外部の出典には検索の順位が無い
  return head + (w.research ? notes + table : table + notes)          // 調査の出典は、引用した文を先に
    + '<div class="why-foot">RRF: 各検索の順位 r から 重み÷(60＋r) を足した値（大きいほど上位）。BM25: 語の一致の強さ。'
    + '類似度: 1 に近いほど意味が近い。経路スコア: DecisionRAG がたどった各段の判定確率の幾何平均。</div>';
}

function sourceOf(el) {
  if (el.closest(".rs-oldver") && rs.ver && rs.ver.data) return (rs.ver.data.sources || []).find((x) => x.ref === el.dataset.ref);
  if (el.closest("#rs-body")) return rs.detail && (rs.detail.research.sources || []).find((x) => x.ref === el.dataset.ref);
  const msgEl = el.closest(".msg");
  const m = msgEl && state.messages[Number(msgEl.dataset.idx)];
  return m && m.meta && (m.meta.sources || []).find((x) => x.ref === el.dataset.ref);
}

function showWhy(el) {
  const s = sourceOf(el);
  if (!s) return;
  const tip = $("#why-tip");
  tip.innerHTML = whyHtml(s);
  tip.classList.remove("hidden");
  const r = el.getBoundingClientRect();
  const tw = tip.offsetWidth, th = tip.offsetHeight;
  let x = Math.min(window.innerWidth - tw - 8, Math.max(8, r.left));
  let y = r.bottom + 6;
  if (y + th > window.innerHeight - 8) y = Math.max(8, r.top - th - 6);
  tip.style.left = `${x}px`; tip.style.top = `${y}px`;
}
function hideWhy() { $("#why-tip").classList.add("hidden"); }

function bindMessageEvents(root) {
  $$(".emap-open", root).forEach((b) => b.addEventListener("click", () => openEvidenceMap(Number(b.dataset.emap))));
  $$("[data-deep]", root).forEach((b) => b.addEventListener("click", () => researchFromChat(b.dataset.deep)));
  $$(".src-toggle", root).forEach((b) => b.addEventListener("click", () => toggleSources(b)));
  $$(".cite, .source, .source-chip", root).forEach((el) => {
    el.addEventListener("click", (ev) => {
      if (ev.target.closest("a[href]")) return;          // 外部の出典の「元のページ」へのリンク
      const s = sourceOf(el);
      hideWhy();
      if (s) openSource(s);
    });
    el.addEventListener("mouseenter", () => showWhy(el));
    el.addEventListener("mouseleave", hideWhy);
    el.addEventListener("focus", () => showWhy(el));
    el.addEventListener("blur", hideWhy);
  });
}

async function send() {
  const question = $("#q").value.trim();
  if (!question || state.sending) return;
  if (!state.chat) await newChat(state.pendingScope);
  state.sending = true;
  $("#send").disabled = true;
  $("#q").value = "";
  $("#chat-hint").textContent = "";
  state.messages.push({ role: "user", content: question });
  const pending = { role: "assistant", content: "", meta: {} };
  state.messages.push(pending);
  renderMessages();
  const box = $("#messages");
  const bubble = box.lastElementChild.querySelector(".bubble");
  const answerEl = bubble.querySelector(".answer");
  const metaEl = bubble.querySelector(".msg-meta");
  metaEl.innerHTML = '<span class="status-line">質問を送信しています…</span>';
  let raw = "";
  let lastRender = 0;
  const handle = (ev) => {
    if (ev.type === "status") {
      metaEl.innerHTML = `<span class="status-line">${esc(ev.text)}</span>`;
    } else if (ev.type === "route") {
      pending.meta.route = ev.route;
    } else if (ev.type === "sources") {
      pending.meta.sources = ev.sources;
    } else if (ev.type === "delta") {
      raw += ev.text;
      const now = Date.now();
      if (now - lastRender > 60) {
        answerEl.innerHTML = renderMd(raw);
        box.scrollTop = box.scrollHeight;
        lastRender = now;
      }
    } else if (ev.type === "done") {
      state.messages[state.messages.length - 1] = ev.message;
    } else if (ev.type === "error") {
      $("#chat-hint").textContent = `エラー: ${ev.message}`;
    }
  };
  try {
    const res = await fetch(`/api/chats/${state.chat.id}/ask`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question }),
    });
    if (!res.ok || !res.body) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.error || `HTTP ${res.status}`);
    }
    const reader = res.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let i;
      while ((i = buf.indexOf("\n\n")) >= 0) {
        const block = buf.slice(0, i); buf = buf.slice(i + 2);
        if (block.startsWith("data: ")) {
          try { handle(JSON.parse(block.slice(6))); } catch (e) { /* 壊れた行は無視 */ }
        }
      }
    }
  } catch (e) {
    $("#chat-hint").textContent = `送信に失敗しました: ${e.message}`;
    if (!raw) state.messages.pop();
  } finally {
    state.sending = false;
    $("#send").disabled = false;
    renderMessages();
    loadChats();
    const r = await api(`/api/chats/${state.chat.id}`);
    if (r.chat) { state.chat = r.chat; refreshChatHead(); }
  }
}

$("#send").addEventListener("click", send);
$("#q").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); send(); }
});

// ---------------------------------------------------------------- 音声入力

const speech = { active: null };

function speechConfig() { return (state.config && state.config.speech) || { engine: "auto" }; }

function browserRecognizer() { return window.SpeechRecognition || window.webkitSpeechRecognition || null; }

function browserOnDevice() {
  // 「端末内だけで認識する」指定（processLocally）に対応したブラウザか。
  // SpeechRecognition.available() は環境によってはタブごと落ちるため呼ばない。言語パックが無ければ
  // 認識の開始時にエラーになるので、そのときに案内する（音声は外部へ送られない）
  const SR = browserRecognizer();
  return !!SR && "processLocally" in SR.prototype;
}

async function pickSpeechEngine() {
  const sp = speechConfig();
  const lang = (sp.language || "ja") === "ja" ? "ja-JP" : sp.language;
  const w = sp.whisper || {};
  const whisperOk = !!w.url && (w.location !== "cloud" || sp.allow_cloud);
  if (sp.engine === "off") return { error: "音声入力は OFF です（設定タブ → 音声入力）" };
  if (sp.engine === "whisper" || (sp.engine === "auto" && whisperOk)) {
    if (!w.url) return { error: "Whisper の接続先が未設定です（設定タブ → 音声入力）" };
    if (!whisperOk) return { error: "Whisper の接続先がクラウドです。「音声をクラウドへ送ってよい」を ON にしてください" };
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      return { error: "このブラウザ・接続ではマイクを使えません（http://127.0.0.1 で開くか、HTTPS が必要です）" };
    }
    return { kind: "whisper", label: `Whisper（${w.location === "cloud" ? "クラウド" : "ローカル"}）`, lang };
  }
  if (!browserRecognizer()) return { error: "このブラウザには音声認識がありません。Whisper を設定するか、Chrome / Edge を使ってください" };
  if (browserOnDevice()) return { kind: "browser", local: true, label: "ブラウザ（端末内）", lang };
  if (!sp.allow_cloud) {
    return { error: "ブラウザの音声認識は音声を Google / Microsoft のサーバへ送ります。使う場合は設定の"
      + "「音声をクラウドへ送ってよい」を ON にするか、社内の Whisper を設定してください" };
  }
  return { kind: "browser", local: false, label: "ブラウザ（クラウドの音声認識）", lang };
}

function insertText(text) {
  const q = $("#q");
  const start = q.selectionStart ?? q.value.length, end = q.selectionEnd ?? q.value.length;
  q.value = q.value.slice(0, start) + text + q.value.slice(end);
  q.selectionStart = q.selectionEnd = start + text.length;
  q.focus();
}

function recUi(on, text, engine) {
  $("#rec-bar").classList.toggle("hidden", !on);
  $("#mic").classList.toggle("recording", on);
  $("#mic").textContent = on ? "■" : "🎤";
  if (text !== undefined) $("#rec-text").textContent = text;
  if (engine !== undefined) $("#rec-engine").textContent = engine;
}

async function startSpeech() {
  const eng = await pickSpeechEngine();
  if (eng.error) { $("#chat-hint").textContent = `🎤 ${eng.error}`; return; }
  $("#chat-hint").textContent = "";
  if (eng.kind === "browser") return startBrowserSpeech(eng);
  return startWhisper(eng);
}

function startBrowserSpeech(eng) {
  const SR = browserRecognizer();
  const rec = new SR();
  rec.lang = eng.lang; rec.interimResults = true; rec.continuous = true;
  if (eng.local) { try { rec.processLocally = true; } catch (e) { /* 古いブラウザ */ } }
  const q = $("#q");
  const base = q.value + (q.value && !q.value.endsWith(" ") ? " " : "");
  let finalText = "";
  rec.onresult = (ev) => {
    let interim = "";
    for (let i = ev.resultIndex; i < ev.results.length; i++) {
      if (ev.results[i].isFinal) finalText += ev.results[i][0].transcript;
      else interim += ev.results[i][0].transcript;
    }
    q.value = base + finalText + interim;
  };
  rec.onerror = (ev) => {
    const local = eng.local && ["language-not-supported", "service-not-allowed", "network", "not-allowed"].includes(ev.error);
    $("#chat-hint").textContent = local && ev.error !== "not-allowed"
      ? `🎤 この PC では端末内の音声認識（${eng.lang}）を使えませんでした（${ev.error}）。Chrome の音声認識の言語パックを入れるか、社内の Whisper を設定してください`
      : `🎤 音声認識のエラー: ${ev.error}${ev.error === "not-allowed" ? "（マイクの使用が許可されていません）" : ""}`;
  };
  rec.onend = () => { speech.active = null; recUi(false); q.value = base + finalText; q.focus(); };
  const started = Date.now();
  const timer = setInterval(() => {
    const s = Math.floor((Date.now() - started) / 1000);
    $("#rec-text").textContent = `聞き取り中 ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}（話し終えたら ■）`;
  }, 500);
  speech.active = { stop: () => { clearInterval(timer); rec.stop(); }, cancel: () => { clearInterval(timer); rec.abort(); q.value = base.trimEnd(); } };
  rec.start();
  recUi(true, "聞き取り中 0:00（話し終えたら ■）", eng.label);
}

async function startWhisper(eng) {
  let stream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (e) {
    $("#chat-hint").textContent = `🎤 マイクを使えません: ${e.message}`;
    return;
  }
  const chunks = [];
  const recorder = new MediaRecorder(stream);
  recorder.ondataavailable = (ev) => { if (ev.data.size) chunks.push(ev.data); };
  const ctx = new (window.AudioContext || window.webkitAudioContext)();
  const src = ctx.createMediaStreamSource(stream);
  const analyser = ctx.createAnalyser();
  analyser.fftSize = 512;
  src.connect(analyser);
  const buf = new Uint8Array(analyser.fftSize);
  const started = Date.now();
  let cancelled = false;
  const timer = setInterval(() => {
    analyser.getByteTimeDomainData(buf);
    let peak = 0;
    for (const v of buf) peak = Math.max(peak, Math.abs(v - 128));
    $("#rec-level").style.width = `${Math.min(100, peak / 1.28)}%`;
    const s = Math.floor((Date.now() - started) / 1000);
    $("#rec-text").textContent = `録音中 ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}（話し終えたら ■）`;
    if (s >= 300) speech.active && speech.active.stop();
  }, 100);
  const finish = async () => {
    clearInterval(timer);
    stream.getTracks().forEach((t) => t.stop());
    speech.active = null;
    if (cancelled) { ctx.close(); recUi(false); return; }
    recUi(true, "文字起こし中…", eng.label);
    try {
      const blob = new Blob(chunks, { type: recorder.mimeType || "audio/webm" });
      const wav = await toWav16k(blob, ctx);
      const res = await fetch(`/api/transcribe?lang=${encodeURIComponent(eng.lang)}`, {
        method: "POST", headers: { "Content-Type": "audio/wav" }, body: wav,
      });
      const r = await res.json();
      if (r.error) throw new Error(r.error);
      if (r.text) insertText(r.text);
      else $("#chat-hint").textContent = "🎤 音声を聞き取れませんでした";
    } catch (e) {
      $("#chat-hint").textContent = `🎤 文字起こしに失敗しました: ${e.message}`;
    } finally {
      ctx.close();
      recUi(false);
    }
  };
  recorder.onstop = finish;
  speech.active = { stop: () => recorder.state !== "inactive" && recorder.stop(),
    cancel: () => { cancelled = true; if (recorder.state !== "inactive") recorder.stop(); } };
  recorder.start(250);
  recUi(true, "録音中 0:00（話し終えたら ■）", eng.label);
}

/* 録音（webm / ogg）→ 16kHz・モノラルの WAV（どの Whisper サーバでも読める形） */
async function toWav16k(blob, ctx) {
  const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
  const rate = 16000;
  const off = new OfflineAudioContext(1, Math.max(1, Math.ceil(decoded.duration * rate)), rate);
  const node = off.createBufferSource();
  node.buffer = decoded;
  node.connect(off.destination);
  node.start();
  const pcm = (await off.startRendering()).getChannelData(0);
  const out = new DataView(new ArrayBuffer(44 + pcm.length * 2));
  const str = (o, s) => { for (let i = 0; i < s.length; i++) out.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); out.setUint32(4, 36 + pcm.length * 2, true); str(8, "WAVE"); str(12, "fmt ");
  out.setUint32(16, 16, true); out.setUint16(20, 1, true); out.setUint16(22, 1, true);
  out.setUint32(24, rate, true); out.setUint32(28, rate * 2, true); out.setUint16(32, 2, true);
  out.setUint16(34, 16, true); str(36, "data"); out.setUint32(40, pcm.length * 2, true);
  for (let i = 0; i < pcm.length; i++) {
    const v = Math.max(-1, Math.min(1, pcm[i]));
    out.setInt16(44 + i * 2, v < 0 ? v * 0x8000 : v * 0x7fff, true);
  }
  return new Blob([out], { type: "audio/wav" });
}

$("#mic").addEventListener("click", () => {
  if (speech.active) speech.active.stop(); else startSpeech();
});

// ---------------------------------------------------------------- 調査
/* 依頼 → 計画の確認 → 調査（バックグラウンド）→ 報告書。サーバーの docvault/research.py が本体。
   使いやすさを優先: テーマ 1 行で始められ、細かい指定はたたんだ 1 行から開く。計画はカードを押して直す。
   調査中はほかの画面へ移ってよく、終わると 4 通り（ブラウザの通知・タブの題名の (1)・一覧の新着の印・右下の知らせ）で
   知らせる。報告書は節ごとに直す・書き直す（LLM 1 回）・写すができ、Word で書き出す。 */
const RS_ACTIVE = ["planning", "queued", "running"];
const RS_STEP = { planning: 1, plan: 1, queued: 2, running: 2, paused: 2, done: 3, stopped: 3, failed: 3 };
const RS_ASPECT_ICON = { waiting: "⏳", running: "🔎", done: "✅", skipped: "⏭", stopped: "⏹", skip: "⏭", paused: "⏸️", timeup: "⏱" };
const RS_PAUSE_SET = {        // 止まった理由から開く設定の欄（v0.24.0）
  "llm.max_tokens": ["max_tokens", "Max Tokens を開く"], "llm.timeout": ["timeout", "Timeout を開く"],
  "research.batch": ["", "1 回に送る段落の数を開く"], llm: ["model", "LLM の設定を開く"] };
const RS_FORM_ICON = { overview: "📝", compare: "📊", timeline: "🕒" };
const RS_FORM_THUMB = {
  overview: '<svg viewBox="0 0 64 40" aria-hidden="true"><rect x="4" y="4" width="30" height="5" rx="2" class="th-a"/><rect x="4" y="13" width="56" height="2.5" rx="1"/><rect x="4" y="18" width="48" height="2.5" rx="1"/><rect x="4" y="25" width="22" height="4" rx="1.5" class="th-a"/><rect x="4" y="32" width="54" height="2.5" rx="1"/></svg>',
  compare: '<svg viewBox="0 0 64 40" aria-hidden="true"><rect x="4" y="4" width="56" height="8" rx="1.5" class="th-a"/><path d="M4 19H60M4 26.5H60M4 34H60M22 12V36M41 12V36" class="th-l"/></svg>',
  timeline: '<svg viewBox="0 0 64 40" aria-hidden="true"><path d="M7 20H58" class="th-l"/><circle cx="12" cy="20" r="3.4" class="th-a"/><circle cx="31" cy="20" r="3.4" class="th-a"/><circle cx="50" cy="20" r="3.4" class="th-a"/><rect x="5" y="27" width="15" height="2.5" rx="1"/><rect x="24" y="10" width="15" height="2.5" rx="1"/><rect x="43" y="27" width="15" height="2.5" rx="1"/></svg>',
};
const RS_SUGGEST = [   // 計画に観点を足すときの候補（{t} はテーマ）
  ["経緯", "{t}の経緯（いつ何があったか）は？"], ["関係者", "{t}に関わる人・組織は？"],
  ["決定事項", "{t}について決まったこと・今後の予定は？"], ["課題", "{t}の課題・問題点は？"],
  ["数値", "{t}に関する数値や実績は？"]];
const RS_REWRITE_HINTS = ["短く", "箇条書きに", "結論を先に", "やさしい言葉で"];
const RS_FORM_BADGE = { overview: "概要", compare: "表", timeline: "年表" };
const RS_FORM_NEXT = {        // 依頼の画面: 形を選んだときに、次の計画の画面で決めることを伝える
  compare: "比べる対象（表の列）と項目（表の行）は、次の「計画の確認」で選べます。テーマに「A と B の比較」のように書くと、対象に入ります。",
  timeline: "年表の対象・期間・拾う出来事の種類は、次の「計画の確認」で選べます。" };
const RS_EMPTY = "資料に記載なし";
const RS_BASE_TITLE = document.title;
const rs = { list: [], depths: [], forms: {}, formHints: {}, defaultDepth: "standard", current: null, detail: null,
  scope: {}, depth: null, form: "overview", formTouched: false, origin: null, prefill: null, detailsOpen: false,
  timer: null, listTimer: null, filter: "all", query: "", view: "report", editKey: null, editMode: "",
  planEdit: null, planTimer: null, menu: null, openAspects: new Set(), pendingDelete: new Map(),
  web: { enabled: false, max_urls: 10, folder: "外部資料" }, extFiles: [], sentOpen: false,
  limits: { targets: [2, 5], items: [3, 8], events: [1, 8] }, eventSuggest: [], genericItems: [],
  add: null, diffOnly: false, flashKeys: [], upd: null, ver: null, chHide: new Set(store("dv-rs-chhide") || []),
  watch: new Set(store("dv-rs-watch") || []), unseen: new Set(store("dv-rs-unseen") || []),
  autoSeen: store("dv-rs-auto") || {}, templates: [], auto: { daily_limit: 60, used_today: 0 },
  ledgerOn: false, pendingTrace: null };

async function loadResearch(keepView) {
  const r = await api("/api/research");
  if (r.error) return;
  rs.list = r.research || [];
  rs.depths = r.depths || [];
  rs.forms = r.forms || {};
  rs.formHints = r.form_hints || {};
  rs.defaultDepth = r.default_depth || "standard";
  rs.web = r.web || rs.web;
  rs.limits = r.form_limits || rs.limits;
  rs.eventSuggest = r.event_suggest || [];
  rs.genericItems = r.generic_items || [];
  rs.templates = r.templates || [];
  rs.auto = r.auto || rs.auto;
  if (!rs.depth) rs.depth = rs.defaultDepth;
  renderResearchList();
  if (!keepView) {
    if (rs.current) await openResearch(rs.current);
    else if (rs.ledgerOn) showLedger();
    else showResearchRequest();
  }
  clearTimeout(rs.listTimer);
  if (rs.list.some((x) => RS_ACTIVE.includes(x.status)) && researchVisible()) {
    rs.listTimer = setTimeout(() => loadResearch(true), 4000);
  }
}

function researchVisible() { return !$("#tab-research").classList.contains("hidden"); }

// ---- 一覧: 探す・絞り込む・新着の印・小さな進み具合の棒・「…」の操作（名前を変える・この依頼を元に新しく・消す）
function rsMatches(x) {
  const q = rs.query.trim().toLowerCase();
  if (q && !`${x.title} ${x.theme}`.toLowerCase().includes(q)) return false;
  if (rs.filter === "active") return RS_ACTIVE.includes(x.status) || ["plan", "paused"].includes(x.status);
  if (rs.filter === "done") return ["done", "stopped"].includes(x.status);
  if (rs.filter === "internal") return x.sensitivity !== "public";
  return true;
}

function renderResearchList() {
  const items = rs.list.filter((x) => !rs.pendingDelete.has(x.id) && rsMatches(x));
  $("#rs-items").innerHTML = items.map((x) => {
    const active = RS_ACTIVE.includes(x.status);
    const job = active && x.job;            // 調べ直し・追調査（報告書はそのまま読める）
    const prog = x.status === "running" && !job ? (x.writing ? "・執筆中" : x.aspects ? ` ${x.aspects_done}/${x.aspects}` : "") : "";
    const upd = job && /^報告書の更新/.test(x.job);
    const label = job ? (x.status === "queued" ? (upd ? "更新待ち" : "調べ直し待ち") : (upd ? "更新中" : "調べ直し中")) : x.status_label;
    const autoNew = rs.unseen.has(x.id) && x.schedule && (x.schedule.last || {}).status === "updated";   // 自動の更新でできた版（未読）
    return `<div class="chat-item rs-item ${rs.current === x.id ? "active" : ""}" data-id="${esc(x.id)}" tabindex="0" role="button">
      <span class="rs-ficon" title="${esc((rs.forms[x.form] || {}).label || "")}" aria-hidden="true">${RS_FORM_ICON[x.form] || "📝"}</span>
      <div class="t-wrap"><span class="t" data-full="${esc(x.title || x.theme)}">${esc(x.title || x.theme)}</span>
        <span class="chat-scope"><span class="rs-fbadge f-${esc(x.form)}" title="報告書の形: ${esc((rs.forms[x.form] || {}).label || "")}">${esc(RS_FORM_BADGE[x.form] || "概要")}</span>
          <span class="rs-st st-${esc(x.status)} ${job ? "st-job" : ""}" ${job ? `title="${esc(x.job)}"` : x.status === "paused" ? `title="${esc((x.job ? `${x.job}: ` : "") + (x.pause || ""))}（開くと直し方と［続きから］があります）"` : ""}>${esc(label)}${prog}</span>
          ${x.origin === "chat" ? '<span title="相談から始めた調査">💬</span>' : ""}${x.version >= 2 ? `<span class="rs-vtag" title="報告書の版">第 ${x.version} 版</span>` : ""}
          ${x.news && !active ? `<span class="rs-news" title="前の版の後に、範囲に増えた文書（開いて「更新する」で次の版を作れます）">新しい文書 ${x.news}</span>` : ""}${rsSchedChip(x)}
          ${autoNew ? '<span class="rs-new-dot rs-upd-dot" title="自動の更新で新しい版ができました（まだ開いていません）">更新あり</span>' : ""}<span>${esc(fmtDate(x.updated_at).slice(5))}</span></span>
        ${active ? `<span class="rs-mini" title="${Math.round((x.progress || 0) * 100)}%"><span style="width:${Math.round((x.progress || 0) * 100)}%"></span></span>` : ""}
        ${x.schedule && (x.schedule.last || {}).late ? `<span class="rs-late" title="予定の時刻に Doc Vault が止まっていたため、次の起動時に 1 回だけ更新しました">⏰ ${esc(RS_LATE)}</span>` : ""}</div>
      ${rs.unseen.has(x.id) && !autoNew ? '<span class="rs-new-dot" title="できたばかりの報告書（まだ開いていません）">新着</span>' : ""}
      ${x.sensitivity === "public" ? "" : '<span class="badge internal" title="社外秘の資料を含む調査">秘</span>'}
      <button class="rs-more-btn" type="button" data-menu="${esc(x.id)}" title="名前を変える・この依頼を元に新しく・消す" aria-label="その他の操作" aria-haspopup="menu">…</button>
    </div>`;
  }).join("") || `<p class="hint">${rs.list.length ? "当てはまる調査はありません。" : "まだ調査はありません。右の欄にテーマを入れて始めます。"}</p>`;
}

$("#rs-items").addEventListener("click", (ev) => {
  const menu = ev.target.closest("[data-menu]");
  if (menu) { ev.stopPropagation(); openRsMenu(menu); return; }
  const item = ev.target.closest(".rs-item");
  if (item && !ev.target.closest("input")) openResearch(item.dataset.id);
});
$("#rs-items").addEventListener("keydown", (ev) => {
  const item = ev.target.closest(".rs-item");
  if (item && ev.target === item && ev.key === "Enter") openResearch(item.dataset.id);
});
$("#rs-search").addEventListener("input", () => { rs.query = $("#rs-search").value; renderResearchList(); });
$("#rs-filter").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-f]");
  if (!b) return;
  rs.filter = b.dataset.f;
  $$("#rs-filter [data-f]").forEach((x) => x.classList.toggle("on", x === b));
  renderResearchList();
});

function openRsMenu(btn) {
  closeRsMenu();
  const id = btn.dataset.menu;
  const x = rs.list.find((y) => y.id === id);
  if (!x) return;
  const active = RS_ACTIVE.includes(x.status);
  const m = document.createElement("div");
  m.className = "rs-menu";
  m.setAttribute("role", "menu");
  const ready = !active && x.version >= 1;
  const why = 'title="報告書ができてから使えます"';
  m.innerHTML = `<button role="menuitem" type="button" data-act="rename">名前を変える</button>
    <button role="menuitem" type="button" data-act="again">この依頼を元に新しく</button>
    <button role="menuitem" type="button" data-act="template" ${x.version >= 1 ? "" : `disabled ${why}`}>🧩 ひな形にする…</button>
    <button role="menuitem" type="button" data-act="schedule" ${ready || x.schedule ? "" : `disabled ${why}`}>⏰ ${x.schedule ? "自動の更新を変える…" : "自動で更新する…"}</button>
    <button role="menuitem" type="button" data-act="delete" class="danger" ${active ? 'disabled title="調査中・順番待ちの調査は消せません（先に中止してください）"' : ""}>消す</button>`;
  document.body.appendChild(m);
  const r = btn.getBoundingClientRect();
  m.style.left = `${Math.max(8, Math.min(window.innerWidth - m.offsetWidth - 8, r.right - m.offsetWidth))}px`;
  m.style.top = `${Math.min(window.innerHeight - m.offsetHeight - 8, r.bottom + 4)}px`;
  rs.menu = m;
  m.querySelector("button:not([disabled])").focus();
  m.addEventListener("click", (ev) => {
    const b = ev.target.closest("[data-act]");
    if (!b || b.disabled) return;
    closeRsMenu();
    if (b.dataset.act === "rename") renameResearchInline(id);
    else if (b.dataset.act === "again") researchAgain(id);
    else if (b.dataset.act === "template") openTplMake(id);
    else if (b.dataset.act === "schedule") openSchedule(id);
    else deleteResearchWithUndo(id);
  });
  m.addEventListener("keydown", (ev) => {
    const bs = $$("button:not([disabled])", m);
    const i = bs.indexOf(document.activeElement);
    if (ev.key === "Escape") { closeRsMenu(); btn.focus(); }
    else if (ev.key === "ArrowDown") { ev.preventDefault(); bs[(i + 1) % bs.length].focus(); }
    else if (ev.key === "ArrowUp") { ev.preventDefault(); bs[(i - 1 + bs.length) % bs.length].focus(); }
  });
}
function closeRsMenu() { if (rs.menu) { rs.menu.remove(); rs.menu = null; } }
document.addEventListener("pointerdown", (ev) => {
  if (rs.menu && !rs.menu.contains(ev.target) && !ev.target.closest("[data-menu]")) closeRsMenu();
  const dd = $("#rs-fmt-menu");
  if (dd && !dd.classList.contains("hidden") && !ev.target.closest(".rs-dd")) rsFmtMenu(false);
});

function renameResearchInline(id) {
  const el = $(`#rs-items .rs-item[data-id="${CSS.escape(id)}"] .t`);
  const x = rs.list.find((y) => y.id === id);
  if (!el || !x) return;
  const input = document.createElement("input");
  input.type = "text"; input.className = "rs-rename"; input.value = x.title || x.theme; input.maxLength = 60;
  input.setAttribute("aria-label", "調査の名前");
  el.replaceWith(input);
  input.focus(); input.select();
  let done = false;
  const finish = async (save) => {
    if (done) return;
    done = true;
    const title = input.value.trim();
    if (save && title && title !== x.title) {
      const r = await api(`/api/research/${id}/rename`, { title });
      if (r.error) toast(r.error);
      else {
        x.title = r.research.title;
        if (rs.detail && rs.detail.research.id === id) { rs.detail.research.title = r.research.title; rs.detail.research.report = r.research.report; renderResearchHead(); }
      }
    }
    renderResearchList();
  };
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); finish(true); }
    if (ev.key === "Escape") { ev.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", () => finish(true));
}

async function researchAgain(id) {
  const d = await api(`/api/research/${id}`);
  if (d.error) { toast(d.error); return; }
  const r = d.research;
  rs.prefill = { theme: r.theme, purpose: r.purpose, scope: r.scope, mode: r.mode, depth: r.depth, again: r.title || r.theme,
    urls: (r.external || {}).urls || [],
    files: (r.materials || []).filter((m) => m.kind === "file" && m.status !== "deleted").map((m) => ({ id: m.doc_id, name: m.title })) };
  showResearchRequest();
}

function deleteResearchWithUndo(id) {           // すぐには消さず、5 秒のあいだ元に戻せる
  const x = rs.list.find((y) => y.id === id);
  if (!x) return;
  const timer = setTimeout(async () => {
    rs.pendingDelete.delete(id);
    const r = await api(`/api/research/${id}/delete`, {});
    if (r.error) toast(r.error);
    loadResearch(true);
  }, 5000);
  rs.pendingDelete.set(id, timer);
  if (rs.current === id) { rs.current = null; showResearchRequest(); }
  renderResearchList();
  toast(`「${clip(x.title || x.theme, 24)}」を消しました`, { label: "元に戻す", ms: 5000, onClick: () => {
    clearTimeout(rs.pendingDelete.get(id)); rs.pendingDelete.delete(id); renderResearchList();
  } });
}
window.addEventListener("pagehide", () => {    // 元に戻せる間に画面を閉じたら、その場で消す
  for (const [id, t] of rs.pendingDelete) {
    clearTimeout(t);
    fetch(`/api/research/${id}/delete`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}", keepalive: true });
  }
});

// ---- 終わったら知らせる: ブラウザの通知（許可があれば）・タブの題名の (1)・一覧の新着の印・右下の知らせ
function rsSave() { store("dv-rs-watch", [...rs.watch]); store("dv-rs-unseen", [...rs.unseen]); }
function rsNotifyReady() { return "Notification" in window && window.isSecureContext; }
function rsAskNotify() {
  if (rsNotifyReady() && Notification.permission === "default") {
    try { Notification.requestPermission().then(() => { if (rs.detail) renderResearchView(); }); } catch (e) { /* 古いブラウザ */ }
  }
}
function rsBadge() {
  const n = rs.unseen.size;
  document.title = (n ? `(${n}) ` : "") + RS_BASE_TITLE;
  const tab = $('.tab[data-tab="research"]');
  if (tab) { tab.classList.toggle("has-new", n > 0); tab.dataset.count = n ? String(n) : ""; }
}
function rsMarkSeen(id) { if (rs.unseen.delete(id)) { rsSave(); rsBadge(); renderResearchList(); } }
function rsOpenFromAnywhere(id) { rs.current = id; showTab("research"); }

function rsWatchStatus(brief) {               // pollStatus（2.5 秒ごと）から
  if (!brief) return;
  let changed = false;
  const auto = brief.auto || {};               // この 1 日の自動の更新（変化があったときだけ知らせる）
  for (const id of brief.active || []) if (!rs.watch.has(id)) { rs.watch.add(id); changed = true; }
  const known = new Set(brief.active || []);
  for (const f of brief.finished || []) {
    known.add(f.id);
    if (!rs.watch.has(f.id)) continue;
    const a = auto[f.id];
    if (a && a.status === "running") continue;                      // 自動の更新の結果を書いている途中: 次の確認で
    rs.watch.delete(f.id); changed = true;
    if (a && a.at >= (f.finished_at || 0) - 120) continue;           // 自動の更新は下でまとめて
    rsAnnounce(f);
  }
  for (const id of [...rs.watch]) if (!known.has(id)) { rs.watch.delete(id); changed = true; }   // 計画待ち・削除
  for (const [id, a] of Object.entries(auto)) {
    if (a.status === "updated" && rs.autoSeen[id] !== a.at) rsAnnounceAuto(id, a);
  }
  const keep = Object.fromEntries(Object.entries(rs.autoSeen).filter(([id]) => auto[id]));
  if (Object.keys(keep).length !== Object.keys(rs.autoSeen).length) { rs.autoSeen = keep; store("dv-rs-auto", keep); }
  if (changed) rsSave();
  rsBadge();
}

function rsAnnounceAuto(id, a) {
  rs.autoSeen[id] = a.at; store("dv-rs-auto", rs.autoSeen);
  const viewing = rs.current === id && researchVisible() && document.visibilityState === "visible";
  if (!viewing) { rs.unseen.add(id); rsSave(); }
  const what = `第 ${a.version} 版・新しい事実 ${a.facts} 件`;
  if (!viewing) toast(`報告書を自動で更新しました: ${clip(a.title, 24)}（${what}）`, { label: "開く", ms: 12000, onClick: () => rsOpenFromAnywhere(id) });
  if (rsNotifyReady() && Notification.permission === "granted" && document.visibilityState !== "visible") {
    try {
      const n = new Notification("Doc Vault: 報告書を自動で更新しました", { body: `${a.title}（${what}）`, tag: `dv-rs-auto-${id}` });
      n.onclick = () => { window.focus(); rsOpenFromAnywhere(id); n.close(); };
    } catch (e) { /* 通知を出せない環境 */ }
  }
  if (researchVisible()) loadResearch(true);
}

function rsAnnounce(f) {
  const viewing = rs.current === f.id && researchVisible() && document.visibilityState === "visible";
  const failed = f.status === "failed", paused = f.status === "paused";
  if (!viewing && !failed && !paused) { rs.unseen.add(f.id); rsSave(); }
  const msg = paused ? `調査「${clip(f.title, 24)}」は止まりました（LLM の失敗が続いたため）`
    : failed ? `調査「${clip(f.title, 24)}」は失敗しました` : `報告書ができました: ${clip(f.title, 28)}`;
  if (!viewing) toast(msg, { label: paused ? "直し方を見る" : "開く", ms: paused ? 20000 : 12000, onClick: () => rsOpenFromAnywhere(f.id) });
  if (rsNotifyReady() && Notification.permission === "granted" && document.visibilityState !== "visible") {
    try {
      const n = new Notification(paused ? "Doc Vault: 調査が止まりました" : failed ? "Doc Vault: 調査が失敗しました" : "Doc Vault: 報告書ができました",
        { body: paused ? `${f.title}（開くと理由と直し方が出ます）` : f.title, tag: `dv-rs-${f.id}` });
      n.onclick = () => { window.focus(); rsOpenFromAnywhere(f.id); n.close(); };
    } catch (e) { /* 通知を出せない環境 */ }
  }
  if (researchVisible()) loadResearch(true);
}

// ---- ひな形（v0.17.0）: 依頼の画面の「ひな形から始める」・空欄だけを入れて計画の確認へ・報告書からひな形を作る
const RS_LATE = "前回の予定に間に合わず、起動時に更新";
const tpl = { mode: "", t: null, rid: "", draft: null, blanks: [], scope: null, busy: false };

function rsTplBlankText(text) {            // ［顧客］を印にして見せる
  return esc(text).replace(/［([^［］]{1,20})］/g, '<span class="tpl-blank">［$1］</span>');
}

function renderTemplateCards() {
  const box = $("#rs-tpls");
  const list = rs.templates.slice(0, 6);
  box.classList.toggle("hidden", !list.length);
  if (!list.length) return;
  box.innerHTML = `<div class="rs-tpl-head"><span class="field-label">ひな形から始める</span>
      <span class="muted">空欄だけ入れると、計画の確認から始めます</span><span class="spacer"></span>
      <button class="link-btn" type="button" data-tpl-manage>ひな形を管理</button></div>
    <div class="rs-tpl-row">${list.map((t) => `<button class="rs-tpl" type="button" data-tpl="${esc(t.id)}"
        title="${esc(t.theme)}（${esc(t.form_label)}・${esc(t.summary)}・範囲 ${esc(t.scope_label)}）">
      <span class="rs-tpl-ic" aria-hidden="true">${RS_FORM_ICON[t.form] || "📝"}</span>
      <span class="rs-tpl-t"><b>${esc(t.name)}</b><span class="rs-tpl-s">${esc(t.form_label)}・${esc(t.summary)}${t.web ? "・🌐" : ""}</span>
        <span class="rs-tpl-b">${t.blanks.length ? t.blanks.map((b) => `［${esc(b.label)}］`).join("") + " を入れる" : "そのまま始める"}</span></span></button>`).join("")}</div>`;
}

$("#rs-tpls").addEventListener("click", (ev) => {
  if (ev.target.closest("[data-tpl-manage]")) { rsOpenTplSettings(); return; }
  const b = ev.target.closest("[data-tpl]");
  if (b) openTplUse(b.dataset.tpl);
});

function rsOpenTplSettings() {
  showTab("settings");
  setTimeout(() => { const el = $("#rc-tpl-label"); if (el) el.scrollIntoView({ block: "center", behavior: "smooth" }); }, 60);
}

function tplOpen() {
  $("#tpl-msg").textContent = "";
  $("#tpl-modal").classList.remove("hidden");
}
function tplClose() { $("#tpl-modal").classList.add("hidden"); tpl.mode = ""; }

function openTplUse(id) {
  const t = rs.templates.find((x) => x.id === id);
  if (!t) return;
  Object.assign(tpl, { mode: "use", t, scope: null, busy: false, values: {} });
  $("#tpl-title").textContent = `ひな形で始める: ${t.name}`;
  $("#tpl-ok").textContent = "計画の確認へ";
  renderTplUse();
  tplOpen();
  setTimeout(() => { const el = $("#tpl-body input"); (el || $("#tpl-ok")).focus(); }, 0);
}

function tplScope() { return tpl.scope || { folders: (tpl.t.scope.folders || []).slice(), doc_ids: [], tags: (tpl.t.scope.tags || []).slice() }; }

function renderTplUse() {
  const t = tpl.t;
  const vals = tpl.values;
  const fill = (s) => esc(s).replace(/［([^［］]{1,20})］/g, (m, k) => vals[k] ? `<b class="tpl-val">${esc(vals[k])}</b>` : `<span class="tpl-blank">［${k}］</span>`);
  const scope = tplScope();
  const have = new Set(state.folders.map((f) => f.path));
  const missing = tpl.scope ? [] : (scope.folders || []).filter((f) => !have.has(f));
  const info = describeScope({ ...scope, folders: (scope.folders || []).filter((f) => have.has(f)) });
  const depth = rs.depths.find((d) => d.id === t.depth) || {};
  const unit = (rs.forms[t.form] || {}).unit || "観点";
  $("#tpl-body").innerHTML = `
    <div class="tpl-theme" aria-live="polite">${fill(t.theme)}</div>
    ${t.blanks.map((b, i) => `<label class="field-label" for="tpl-v${i}">［${esc(b.label)}］</label>
      <input type="text" id="tpl-v${i}" data-blank="${esc(b.label)}" value="${esc(vals[b.label] || "")}" placeholder="${esc(b.hint || `${b.label}を入れる`)}" maxlength="40" autocomplete="off">`).join("")}
    <ul class="tpl-facts">
      <li><span class="rs-sum-k">形</span>${esc(t.form_label)}（${esc(t.summary)}）</li>
      <li><span class="rs-sum-k">${esc(unit)}</span>${t.plan.aspects.map((a) => fill(a.title)).join("・")}</li>
      <li><span class="rs-sum-k">範囲</span><span>${esc(info.label)}（${info.docs} 文書） <button class="link-btn" type="button" id="tpl-scope">変える</button></span></li>
      <li><span class="rs-sum-k">深さ</span>${esc(depth.label || t.depth_label)}${t.web ? `・🌐 社内＋Web の${esc(unit)}あり${rs.web.enabled ? "" : "（Web 検索は切ってあるため社内だけ）"}` : ""}</li>
    </ul>
    ${missing.length ? `<div class="warn-text">ひな形の範囲のフォルダ「${esc(missing.join("」「"))}」がありません。範囲から外します${(scope.folders || []).length === missing.length ? "（すべての文書を調べます）" : ""}。</div>` : ""}
    ${info.internal ? `<div class="hint">🔒 範囲に社外秘の文書が ${info.internal} 件あるため、ローカル LLM だけで調べます。</div>` : ""}
    <p class="hint">次の画面（計画の確認）で${esc(unit)}を直せます。計画を作る LLM は使いません。</p>`;
}

$("#tpl-body").addEventListener("input", (ev) => {
  const el = ev.target.closest("[data-blank]");
  if (!el || tpl.mode !== "use") return;
  tpl.values[el.dataset.blank] = el.value;
  const theme = $("#tpl-body .tpl-theme");                      // 入力中の欄は描き直さない
  const fill = (s) => esc(s).replace(/［([^［］]{1,20})］/g, (m, k) => tpl.values[k] ? `<b class="tpl-val">${esc(tpl.values[k])}</b>` : `<span class="tpl-blank">［${k}］</span>`);
  if (theme) theme.innerHTML = fill(tpl.t.theme);
});
$("#tpl-body").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && !ev.isComposing && ev.target.matches("input[type=text]")) {
    ev.preventDefault();
    if (tpl.mode === "make" && ev.target.id === "tpl-add-text") { tplAddCustom(); return; }
    $("#tpl-ok").click();
  }
});
$("#tpl-body").addEventListener("click", (ev) => {
  if (ev.target.id === "tpl-scope") {
    scopeDraft.onApply = (sc) => { tpl.scope = sc; renderTplUse(); };
    openScopeModal("template", tplScope());
    return;
  }
  const chip = ev.target.closest("[data-cand]");
  if (chip && tpl.mode === "make") {
    const b = tpl.blanks[Number(chip.dataset.cand)];
    b.on = !b.on;
    renderTplMake();
    return;
  }
  const rm = ev.target.closest("[data-rm-blank]");
  if (rm && tpl.mode === "make") { tpl.blanks.splice(Number(rm.dataset.rmBlank), 1); renderTplMake(); return; }
  if (ev.target.id === "tpl-add") tplAddCustom();
});
$("#tpl-cancel").addEventListener("click", tplClose);
$("#tpl-modal").addEventListener("keydown", (ev) => { if (ev.key === "Escape" && $("#scope-modal").classList.contains("hidden")) tplClose(); });

$("#tpl-ok").addEventListener("click", async () => {
  if (tpl.busy) return;
  const msg = $("#tpl-msg");
  if (tpl.mode === "use") {
    const t = tpl.t;
    const values = {};
    for (const b of t.blanks) {
      const v = (tpl.values[b.label] || "").trim();
      if (!v) { msg.textContent = `［${b.label}］を入れてください`; const el = $(`#tpl-body [data-blank="${CSS.escape(b.label)}"]`); if (el) el.focus(); return; }
      values[b.label] = v;
    }
    tpl.busy = true; $("#tpl-ok").disabled = true;
    const body = { values };
    if (tpl.scope) body.scope = tpl.scope;
    const r = await api(`/api/research/templates/${encodeURIComponent(t.id)}/use`, body);
    tpl.busy = false; $("#tpl-ok").disabled = false;
    if (r.error) { msg.textContent = `❌ ${r.error}`; return; }
    tplClose();
    rs.current = r.research.id;
    await loadResearch();
    return;
  }
  if (tpl.mode === "make") {
    const name = $("#tpl-name").value.trim();
    if (!name) { msg.textContent = "ひな形の名前を入れてください"; $("#tpl-name").focus(); return; }
    const blanks = tpl.blanks.filter((b) => b.on).map((b) => ({ text: b.text, label: b.label.trim() }));
    const bad = blanks.find((b) => !b.label);
    if (bad) { msg.textContent = `「${bad.text}」の空欄の名前を入れてください`; return; }
    tpl.busy = true; $("#tpl-ok").disabled = true;
    const r = await api("/api/research/templates", { from: tpl.rid, name, blanks });
    tpl.busy = false; $("#tpl-ok").disabled = false;
    if (r.error) { msg.textContent = `❌ ${r.error}`; return; }
    tplClose();
    rs.templates = r.templates || rs.templates;
    toast(`ひな形「${clip(r.template.name, 24)}」を作りました。依頼の画面の「ひな形から始める」に出ます`, { label: "依頼の画面へ", onClick: () => { rs.current = null; showResearchRequest(); } });
  }
});

async function openTplMake(rid) {
  const r = await api(`/api/research/${encodeURIComponent(rid)}/template`);
  if (r.error) { toast(`❌ ${r.error}`); return; }
  const d = r.draft;
  Object.assign(tpl, { mode: "make", rid, draft: d, busy: false,
    blanks: d.candidates.map((c, i) => ({ ...c, on: d.form !== "overview" || i === 0 })) });
  $("#tpl-title").textContent = "ひな形にする";
  $("#tpl-ok").textContent = "ひな形にする";
  renderTplMake(true);
  tplOpen();
  setTimeout(() => $("#tpl-name").focus(), 0);
}

function tplMadeTheme() {                 // 空欄にした後のテーマ（長い言葉から置き換える。サーバーと同じ）
  let s = tpl.draft.theme;
  const on = tpl.blanks.filter((b) => b.on && b.label.trim()).sort((a, b) => b.text.length - a.text.length);
  for (const b of on) s = s.split(b.text).join(`［${b.label.trim()}］`);
  return s;
}

function renderTplMake(first) {
  const d = tpl.draft;
  const name = first ? d.name : ($("#tpl-name") || {}).value || "";
  const unit = (rs.forms[d.form] || {}).unit || "観点";
  $("#tpl-body").innerHTML = `
    <label class="field-label" for="tpl-name">ひな形の名前</label>
    <input type="text" id="tpl-name" value="${esc(name)}" maxlength="40" autocomplete="off">
    <div class="field-label">空欄にする言葉（使うときに入れ替える名前。顧客名・製品名など）</div>
    <div class="tpl-cands">${tpl.blanks.map((b, i) => `<button type="button" class="tpl-cand ${b.on ? "on" : ""}" data-cand="${i}" aria-pressed="${b.on}">${b.on ? "✓ " : "＋ "}${esc(b.text)}</button>`).join("")
      || '<span class="muted">候補はありません。下の欄でテーマの中の言葉を入れてください。</span>'}</div>
    ${tpl.blanks.some((b) => b.on) ? `<ul class="tpl-blanks">${tpl.blanks.map((b, i) => b.on ? `<li><span class="tpl-from">${esc(b.text)}</span> → ［<input type="text" class="tpl-label" data-label="${i}" value="${esc(b.label)}" maxlength="20" aria-label="「${esc(b.text)}」の空欄の名前">］
        <button class="rs-x" type="button" data-rm-blank="${i}" title="空欄にしない" aria-label="「${esc(b.text)}」を空欄にしない">×</button></li>` : "").join("")}</ul>` : ""}
    <div class="row gap-s wrap tpl-add"><input type="text" id="tpl-add-text" placeholder="ほかの言葉（テーマの中の言葉）" aria-label="空欄にするほかの言葉" maxlength="40">
      <button class="btn small" type="button" id="tpl-add">空欄にする</button></div>
    <div class="field-label">ひな形のテーマ</div>
    <div class="tpl-theme" id="tpl-made">${rsTplBlankText(tplMadeTheme())}</div>
    <ul class="tpl-facts">
      <li><span class="rs-sum-k">入るもの</span>形（${esc(d.form_label)}）・${esc(unit)}の計画（${esc(d.summary)}）・範囲（${d.scope.length ? `📁 ${esc(d.scope.join("、"))}` : "すべての文書"}）・深さ（${esc(d.depth_label)}）${d.web ? "・Web の設定" : ""}</li>
      <li><span class="rs-sum-k">入らないもの</span>文書の中身・集めた事実・報告書の本文${d.dropped_docs ? `・個別に選んだ文書 ${d.dropped_docs} 件（範囲はフォルダだけ）` : ""}</li>
    </ul>`;
}

$("#tpl-body").addEventListener("change", (ev) => {
  const el = ev.target.closest("[data-label]");
  if (!el || tpl.mode !== "make") return;
  tpl.blanks[Number(el.dataset.label)].label = el.value.replace(/[［］\[\]\s]/g, "");
  const made = $("#tpl-made");
  if (made) made.innerHTML = rsTplBlankText(tplMadeTheme());
});

function tplAddCustom() {
  const box = $("#tpl-add-text");
  const text = box.value.trim();
  const msg = $("#tpl-msg");
  if (!text) { box.focus(); return; }
  if (!tpl.draft.theme.includes(text)) { msg.textContent = `「${text}」はテーマにありません（空欄にできるのはテーマの中の言葉です）`; return; }
  msg.textContent = "";
  const old = tpl.blanks.find((b) => b.text === text);
  if (old) old.on = true;
  else tpl.blanks.push({ text, label: tpl.blanks.some((b) => b.label === "対象") ? `言葉${tpl.blanks.length + 1}` : "対象", on: true });
  renderTplMake();
  const last = $$("#tpl-body .tpl-label").pop();
  if (last) { last.focus(); last.select(); }
}

// ---- 自動の更新（v0.17.0）: 毎日・毎週（曜日）・毎月（日）と時刻。Web・置き場。前回の結果と記録
const sc = { rid: "", r: null, every: "weekly", busy: false };
const RS_WD = "月火水木金土日";

function rsWhenShort(ts) {
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}/${d.getDate()}（${RS_WD[(d.getDay() + 6) % 7]}）${d.getHours()}:${String(d.getMinutes()).padStart(2, "0")}`;
}

function rsSchedChip(x) {
  const s = x.schedule;
  if (!s) return "";
  const last = s.last || {};
  const title = `自動の更新: ${s.label}・次は ${s.next_label}` + (last.label ? `・前回 ${last.label}` : "");
  return `<span class="rs-sched" title="${esc(title)}">⏰ ${esc(s.next_label.replace(/（.）/, " "))}</span>`;
}

function scNext(every, wd, day, time) {     // 次の予定（research_auto.next_run と同じ決まり。この PC の時刻）
  const [h, m] = (time || "08:00").split(":").map(Number);
  const now = new Date();
  let c;
  if (every === "daily") {
    c = new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m);
    if (c <= now) c.setDate(c.getDate() + 1);
  } else if (every === "weekly") {
    const add = (wd - ((now.getDay() + 6) % 7) + 7) % 7;
    c = new Date(now.getFullYear(), now.getMonth(), now.getDate() + add, h, m);
    if (c <= now) c.setDate(c.getDate() + 7);
  } else {
    for (let k = 0; k < 14; k++) {
      const y = now.getFullYear(), mo = now.getMonth() + k;
      const last = new Date(y, mo + 1, 0).getDate();
      c = new Date(y, mo, Math.min(day, last), h, m);
      if (c > now) break;
    }
  }
  return c.getTime() / 1000;
}

async function openSchedule(rid) {
  const d = await api(`/api/research/${encodeURIComponent(rid)}`);
  if (d.error) { toast(`❌ ${d.error}`); return; }
  const r = d.research;
  Object.assign(sc, { rid, r, busy: false });
  const s = r.schedule || {};
  sc.every = s.every || "weekly";
  $("#sc-weekday").value = String(s.weekday ?? 0);
  $("#sc-day").innerHTML = Array.from({ length: 31 }, (_, i) => `<option value="${i + 1}">${i + 1} 日${i + 1 >= 29 ? "（無い月は月末）" : ""}</option>`).join("");
  $("#sc-day").value = String(s.day || 1);
  const at = ((state.config || {}).research || {}).auto_time;     // 点検のおすすめ「自動の更新は夜に」で 21:00
  $("#sc-time").value = s.time || (at && at.length === 5 ? at : "08:00");
  $("#sc-web").checked = !!s.web;
  $("#sc-limit").innerHTML = rsLimitOptions(Number(s.time_limit) || 0);   // 時間の上限（v0.27.0）
  $("#sc-export-on").checked = !!(s.export && s.export.dir);
  $("#sc-dir").value = (s.export && s.export.dir) || "";
  $("#sc-confirm-ok").checked = false;
  $("#sc-title").textContent = r.schedule ? "自動の更新を変える" : "自動で更新する";
  $("#sc-lead").textContent = `「${clip(r.title || r.theme, 30)}」を決まった間隔で更新します。範囲に増えた文書だけを調べて次の版を作り、新しい文書が無ければ LLM を使わずに「変化なし」と記録します。`;
  $("#sc-off").classList.toggle("hidden", !r.schedule);
  $("#sc-ok").textContent = r.schedule ? "この予定に変える" : "この予定で自動にする";
  $("#sc-msg").textContent = "";
  renderSchedule();
  $("#sched-modal").classList.remove("hidden");
  setTimeout(() => $(`#sc-every [data-every="${sc.every}"]`).focus(), 0);
}

function renderSchedule() {
  const r = sc.r;
  $$("#sc-every [data-every]").forEach((b) => { const on = b.dataset.every === sc.every; b.classList.toggle("on", on); b.setAttribute("aria-checked", String(on)); b.tabIndex = on ? 0 : -1; });
  $("#sc-weekday").classList.toggle("hidden", sc.every !== "weekly");
  $("#sc-day").classList.toggle("hidden", sc.every !== "monthly");
  const next = scNext(sc.every, Number($("#sc-weekday").value), Number($("#sc-day").value), $("#sc-time").value);
  $("#sc-next").textContent = `次は ${rsWhenShort(next)}`;
  const unit = rsUnit(r);
  const nWeb = (r.plan.aspects || []).filter((a) => !a.skip && a.web).length;
  $("#sc-web").disabled = !rs.web.enabled || !nWeb;
  $("#sc-web-text").innerHTML = !rs.web.enabled ? '🌐 Web も検索し直す <span class="muted">（設定 › 外部の事実（Web）で Web 検索を入れると選べます）</span>'
    : !nWeb ? `🌐 Web も検索し直す <span class="muted">（「社内＋Web」の${esc(unit)}がありません）</span>`
      : `🌐 Web も検索し直す（「社内＋Web」の ${nWeb} ${esc(unit)}。計画で確かめた検索語だけを送り、社外秘の文書にしか出ない語は送りません）`;
  $("#sc-export-what").textContent = r.form === "compare" ? "Word と Excel" : "Word";
  const on = $("#sc-export-on").checked;
  $("#sc-export").classList.toggle("hidden", !on);
  const depth = rs.depths.find((d) => d.id === r.depth) || {};
  const half = Math.floor((depth.calls || 26) / 2);
  const n = (r.plan.aspects || []).filter((a) => !a.skip).length;
  const floor = n + (r.form === "timeline" ? 6 : n + 1);        // 観点ごとに 1 回読む分と執筆（research.auto_allot と同じ）
  const lim = rs.auto.daily_limit;
  $("#sc-notes").innerHTML = [
    floor > half ? `1 回の更新で使う LLM は ${floor} 回まで（深さ「${esc(r.depth_label || depth.label || "")}」の上限の半分は ${half} 回ですが、${esc(unit)}ごとに 1 回読む分と執筆の分は使います）。新しい文書が無ければ 0 回です。`
      : `1 回の更新で使う LLM は ${half} 回まで（深さ「${esc(r.depth_label || depth.label || "")}」の上限の半分）。新しい文書が無ければ 0 回です。`,
    `すべての自動の更新の合計は 1 日 ${lim} 回まで（今日は ${rs.auto.used_today} 回）。超える分は翌日に回します（設定 › 調査）。`,
    "予定の時刻に Doc Vault が止まっていたら、次に起動したときに 1 回だけ更新します。相談の回答中・取り込み中は終わるまで待ちます。",
    "変化があったときだけ、右下の知らせ・調査タブの数・ブラウザの通知（許可があれば）で知らせます。",
  ].map((x) => `<li>${x}</li>`).join("");
  const hist = (r.schedule || {}).history || [];
  $("#sc-hist").innerHTML = hist.length ? `<details class="sc-hist"><summary>これまでの自動の更新（${hist.length} 件）</summary><ul>${hist.map((h) =>
    `<li><span class="sc-st st-${esc(h.status)}">${esc(RS_AUTO_LABEL[h.status] || h.status)}</span> ${esc(rsWhenShort(h.at))}`
    + `${h.status === "updated" ? `・第 ${h.version} 版・新しい事実 ${h.facts} 件` : ""}${h.calls ? `・LLM ${h.calls} 回` : ""}`
    + `${h.late ? `・<span class="rs-late-t">${esc(RS_LATE)}</span>` : ""}${h.note ? ` <span class="muted">${esc(h.note)}</span>` : ""}`
    + `${(h.files || []).length ? ` <span class="muted">置いたファイル: ${esc(h.files.join("、"))}</span>` : ""}${h.export_error ? ` <span class="warn-text">${esc(h.export_error)}</span>` : ""}</li>`).join("")}</ul></details>` : "";
}
const RS_AUTO_LABEL = { running: "更新中", updated: "更新あり", nochange: "変化なし", deferred: "翌日に回した", stopped: "中止", error: "できなかった" };

$("#sc-every").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-every]");
  if (!b) return;
  sc.every = b.dataset.every; renderSchedule(); b.focus();
});
$("#sc-every").addEventListener("keydown", (ev) => {
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(ev.key)) return;
  ev.preventDefault();
  const order = ["daily", "weekly", "monthly"];
  const i = order.indexOf(sc.every) + (["ArrowRight", "ArrowDown"].includes(ev.key) ? 1 : -1);
  sc.every = order[(i + 3) % 3]; renderSchedule();
  $(`#sc-every [data-every="${sc.every}"]`).focus();
});
for (const id of ["#sc-weekday", "#sc-day", "#sc-time", "#sc-export-on"]) $(id).addEventListener("change", renderSchedule);
$("#sc-dir").addEventListener("input", () => { $("#sc-confirm").classList.add("hidden"); $("#sc-confirm-ok").checked = false; });
$("#sc-cancel").addEventListener("click", () => $("#sched-modal").classList.add("hidden"));
$("#sched-modal").addEventListener("keydown", (ev) => { if (ev.key === "Escape") $("#sched-modal").classList.add("hidden"); });

async function scSend(method, body) {
  const res = await fetch(`/api/research/${encodeURIComponent(sc.rid)}/schedule`, { method,
    headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
  let data = {};
  try { data = await res.json(); } catch (e) { data = { error: `HTTP ${res.status}` }; }
  if (!res.ok && !data.error) data.error = `HTTP ${res.status}`;
  return data;
}

$("#sc-ok").addEventListener("click", async () => {
  if (sc.busy) return;
  const on = $("#sc-export-on").checked;
  const dir = $("#sc-dir").value.trim();
  if (on && !dir) { $("#sc-msg").textContent = "置き場のフォルダを入れてください"; $("#sc-dir").focus(); return; }
  const body = { every: sc.every, weekday: Number($("#sc-weekday").value), day: Number($("#sc-day").value),
    time: $("#sc-time").value || "08:00", web: $("#sc-web").checked && !$("#sc-web").disabled,
    time_limit: Number($("#sc-limit").value) || 0,
    export: on ? { dir, confirm: $("#sc-confirm-ok").checked } : {} };
  sc.busy = true; $("#sc-ok").disabled = true;
  const r = await scSend("PUT", body);
  sc.busy = false; $("#sc-ok").disabled = false;
  if (r.need_confirm) {
    $("#sc-confirm-text").textContent = `🔒 ${r.message || r.error}`;
    $("#sc-confirm").classList.remove("hidden");
    $("#sc-msg").textContent = $("#sc-confirm-ok").checked ? "" : "確かめたら、チェックを入れてもう一度押してください";
    $("#sc-confirm-ok").focus();
    return;
  }
  if (r.error) { $("#sc-msg").textContent = `❌ ${r.error}`; return; }
  $("#sched-modal").classList.add("hidden");
  const s = r.research.schedule;
  toast(`⏰ ${s.label} に自動で更新します（次は ${s.next_label}）`);
  await rsAfterSchedule();
});

$("#sc-off").addEventListener("click", async () => {
  const r = await scSend("DELETE");
  if (r.error) { $("#sc-msg").textContent = `❌ ${r.error}`; return; }
  $("#sched-modal").classList.add("hidden");
  toast("自動の更新をやめました（報告書はそのままです）");
  await rsAfterSchedule();
});

async function rsAfterSchedule() {
  await loadResearch(true);
  if (rs.current === sc.rid && rs.detail) await openResearch(sc.rid);
}

// ---- 依頼: テーマ 1 行＋例。形はテーマから選ぶ。範囲・深さ・モード・目的はたたんだ 1 行から開く
function researchProfile(scope, mode) {
  const info = describeScope(scope);
  if (mode === "local") return "local";
  if (mode === "cloud") return "cloud";
  return info.internal ? "local" : "cloud";
}

function showResearchRequest() {
  rs.current = null; rs.detail = null; rs.planEdit = null; rs.editKey = null;
  clearTimeout(rs.timer);
  if (rs.prefill) applyResearchPrefill(rs.prefill);
  rs.prefill = null;
  rsLedgerOff();
  rs.lgHintKey = "";                     // 依頼の画面を開くたびに台帳の数を読み直す
  renderResearchList();
  $("#rs-request").classList.remove("hidden");
  $("#rs-view").classList.add("hidden");
  renderResearchRequest();
  setTimeout(() => $("#rs-theme").focus(), 0);
}

function applyResearchPrefill(p) {
  $("#rs-theme").value = p.theme || "";
  $("#rs-purpose").value = p.purpose || "";
  rs.scope = p.scope || {};
  $("#rs-mode").value = p.mode || "auto";
  if (p.depth) rs.depth = p.depth;
  rs.formTouched = false;
  rs.origin = p.from_chat ? { ...p.from_chat, note: p.note || "" } : p.again ? { again: p.again } : null;
  $("#rs-urls").value = (p.urls || []).join("\n");
  rs.extFiles = p.files || [];
  if ((p.urls || []).length || rs.extFiles.length) rs.detailsOpen = true;
}

// ---- 外部の資料: URL（Web を入れたときだけ）とファイル（「外部資料」フォルダに公開の文書として取り込む）
function rsUrls() {
  return [...new Set($("#rs-urls").value.split(/\s+/).map((x) => x.trim()).filter(Boolean))];
}

function rsHost(url) {
  try { return new URL(url).hostname.replace(/^www\./, ""); } catch (e) { return ""; }
}

function rsExtProblem() {                 // 依頼を送る前に分かる誤り
  const urls = rsUrls();
  if (urls.length && !rs.web.enabled) return "URL を使うには、設定 › 外部の事実（Web）で Web 検索を入れてください";
  if (urls.length > rs.web.max_urls) return `URL は ${rs.web.max_urls} 件までです（いま ${urls.length} 件）`;
  const bad = urls.find((u) => !/^https?:\/\/[^\s/]+/i.test(u));
  if (bad) return `URL は http:// か https:// で始めてください: ${clip(bad, 40)}`;
  if (rs.extFiles.some((f) => f.busy)) return "ファイルを取り込んでいます。終わるまでお待ちください";
  return "";
}

function renderResearchExt() {
  const urls = rsUrls();
  const box = $("#rs-urls");
  box.disabled = !rs.web.enabled && !urls.length;
  box.placeholder = rs.web.enabled ? `ページの URL を 1 行に 1 つ（最大 ${rs.web.max_urls} 件）` : "URL を使うには、設定で Web 検索を入れてください";
  $("#rs-ext-files").innerHTML = rs.extFiles.map((f, i) => `<li class="${f.error ? "bad" : ""}">📄 ${esc(clip(f.name, 50))}
    <span class="muted">${f.busy ? "取り込んでいます…" : f.error ? esc(f.error) : `「${esc(rs.web.folder)}」に取り込みました`}</span>
    <button class="rs-x" type="button" data-rm-file="${i}" title="外す（取り込んだ文書は文書タブに残ります）" aria-label="${esc(f.name)} を外す">×</button></li>`).join("");
  const problem = rsExtProblem();
  const n = urls.length + rs.extFiles.filter((f) => !f.error).length;
  $("#rs-ext-note").innerHTML = problem ? `<span class="warn-text">${esc(problem)}</span>${!rs.web.enabled && urls.length ? ' <button class="link-btn" type="button" data-open-settings>設定を開く</button>' : ""}`
    : rs.web.enabled ? `🌐 Web 検索が入っています。計画の画面で、観点ごとに「社内だけ／社内＋Web」を選べます。外へ送るのは<b>検索語と URL だけ</b>です。${n ? `渡した資料 ${n} 件は、すべての観点で使います。` : ""}`
      : `Web 検索は切ってあります（設定 › 外部の事実（Web））。ファイルは渡せます。${n ? `渡した資料 ${n} 件は、すべての観点で使います。` : ""}`;
}

async function rsUploadFiles(files) {
  for (const file of files) {
    const f = { id: "", name: file.name, busy: true };
    rs.extFiles.push(f);
    renderResearchRequest();
    const qs = new URLSearchParams({ name: file.name, folder: rs.web.folder, sensitivity: "public", tags: "外部" });
    try {
      const res = await fetch(`/api/docs/upload?${qs}`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
      const r = await res.json();
      if (r.error) f.error = r.error;
      else if (r.doc.sensitivity !== "public") f.error = `社外秘の文書「${clip(r.doc.title, 20)}」と同じ内容のため使えません（範囲に入れて調べてください）`;
      else { f.id = r.doc.id; f.name = r.doc.title || file.name; }
    } catch (e) { f.error = e.message; }
    f.busy = false;
    renderResearchRequest();
  }
  loadDocs(); pollStatus();
}

function rsGuessForm(theme) {
  for (const [form, pat] of Object.entries(rs.formHints)) {
    try { if (new RegExp(pat).test(theme)) return form; } catch (e) { /* 式を使えないブラウザ */ }
  }
  return "overview";
}

function rsExamples() {
  const docs = state.docs.filter((d) => d.status === "ready" && inScope(d, rs.scope));
  const kws = docs.flatMap((d) => d.keywords || []).filter((k, i, a) => a.indexOf(k) === i);
  const out = [];
  if (kws[0]) out.push(`${kws[0]}の概要と課題`);
  if (kws[1]) out.push(`${kws[1]}に関わる人・組織と決定事項`);
  if (docs[0]) out.push(`「${clip(docs[0].title, 18)}」の要点と今後の予定`);
  for (const e of ["資料に出てくる主な課題と対策", "主な取引先とのやり取りと決定事項", "品質に関する問題と対応"]) {
    if (out.length < 3) out.push(e);
  }
  return out.slice(0, 3);
}

function renderResearchRequest() {
  const info = describeScope(rs.scope);
  const mode = $("#rs-mode").value;
  const prof = researchProfile(rs.scope, mode);
  const theme = $("#rs-theme").value;
  const o = rs.origin;
  $("#rs-origin").classList.toggle("hidden", !o);
  $("#rs-origin").innerHTML = o ? `${o.chat_id ? `💬 相談「${esc(clip(o.title, 30))}」から。範囲とモードを引き継ぎました。`
    : `↻ 「${esc(clip(o.again, 30))}」の依頼を元にしています。`} <button class="link-btn" id="rs-origin-clear" type="button">外す</button>` : "";
  renderTemplateCards();
  $("#rs-examples").innerHTML = '<span class="muted">例:</span>' + rsExamples().map((e) =>
    `<button class="example" type="button" data-q="${esc(e)}">${esc(e)}</button>`).join("");
  const guess = rsGuessForm(theme);
  if (!rs.formTouched) rs.form = (rs.forms[guess] || {}).ready ? guess : "overview";
  $("#rs-forms").innerHTML = Object.entries(rs.forms).map(([k, f]) => {
    const on = rs.form === k;
    return `<button type="button" role="radio" aria-checked="${on}" class="rs-form ${on ? "on" : ""} ${f.ready ? "" : "soon"}" data-form="${esc(k)}"
      ${f.ready ? "" : `aria-disabled="true" title="${esc(f.since || "次の版")} から使えます"`}>${RS_FORM_THUMB[k] || ""}
      <b>${esc(f.label)}</b><span class="mode-desc">${esc(f.desc)}</span>${f.ready ? "" : `<span class="rs-soon">${esc(f.since || "次の版")} から</span>`}</button>`;
  }).join("");
  const g = rs.forms[guess];
  $("#rs-form-hint").textContent = (theme.trim() && guess !== "overview" && g && !rs.formTouched
    ? (g.ready ? `テーマから「${g.label}」を選びました。` : `テーマからは「${g.label}」が向いていそうです（${g.since || "次の版"} から使えます）。今回は「概要」で作ります。`) : "")
    + (RS_FORM_NEXT[rs.form] || "");
  const depth = rs.depths.find((d) => d.id === rs.depth) || {};
  const modeLabel = { auto: "自動", local: "ローカルのみ", cloud: "クラウド" }[mode] || mode;
  const purpose = $("#rs-purpose").value.trim();
  const tl = Number($("#rs-time-limit").value) || 0;          // 時間の上限（分。v0.27.0）
  const unitReq = (rs.forms[rs.form] || {}).unit || "観点";
  const nExt = rsUrls().length + rs.extFiles.filter((f) => !f.error).length;
  const webMin = rs.web.enabled || nExt ? (depth.web_minutes || {})[prof] || 0 : 0;
  $("#rs-summary").innerHTML = `<span class="rs-sum-i"><span class="rs-sum-k">範囲</span>${esc(clip(info.label, 26))}（${info.docs} 文書）</span>
    <span class="rs-sum-i"><span class="rs-sum-k">深さ</span>${esc(depth.label || "")}${depth.minutes ? `・${rsDepthRough(depth, prof) ? "目安 " : ""}約 ${depth.minutes[prof]}${webMin ? `〜${depth.minutes[prof] + webMin}` : ""} 分` : ""}</span>
    <span class="rs-sum-i"><span class="rs-sum-k">モード</span>${esc(modeLabel)}</span>
    <span class="rs-sum-i"><span class="rs-sum-k">外部</span>${rs.web.enabled ? "Web 検索あり" : "社内だけ"}${nExt ? `・資料 ${nExt} 件` : ""}</span>
    <span class="rs-sum-i"><span class="rs-sum-k">目的</span>${purpose ? esc(clip(purpose, 20)) : "なし"}</span>
    ${$("#rs-reread").checked ? '<span class="rs-sum-i"><span class="rs-sum-k">読み</span>前に読んだ段落も読み直す</span>' : ""}
    ${tl ? `<span class="rs-sum-i"><span class="rs-sum-k">時間</span>上限 ${esc(rsLimitLabel(tl))}</span>` : ""}
    <span class="rs-sum-open">${rs.detailsOpen ? "たたむ ▴" : "変える ▾"}</span>`;
  $("#rs-summary").setAttribute("aria-expanded", String(rs.detailsOpen));
  $("#rs-details").classList.toggle("hidden", !rs.detailsOpen);
  $("#rs-scope-label").textContent = info.label;
  $("#rs-scope-label").dataset.full = info.full;
  $("#rs-scope-count").textContent = `${info.docs} 文書（社外秘 ${info.internal}・公開 ${info.public}）`;
  $("#rs-depths").innerHTML = rs.depths.map((d) => `
    <label class="mode-card ${rs.depth === d.id ? "on" : ""}"><input type="radio" name="rs-depth" value="${esc(d.id)}" ${rs.depth === d.id ? "checked" : ""}>
      <b>${esc(d.label)}</b><span class="mode-speed" title="${esc(rsEstTitle((d.estimate || {})[prof]))}">${rsDepthRough(d, prof) ? "目安 " : ""}約 ${d.minutes[prof]} 分・LLM 最大 ${d.calls} 回</span>
      <span class="mode-desc">観点 ${d.aspects} 個・観点ごとに段落 ${d.chunks} 件${d.followups ? `・追加の検索 ${d.followups} 回` : ""}</span>
      ${tl && d.minutes[prof] > tl ? `<span class="mode-desc rs-limit-warn">⏱ 上限 ${esc(rsLimitLabel(tl))}では、読みきれない${esc(unitReq)}が出そうです</span>` : ""}
      ${rs.web.enabled || nExt ? `<span class="mode-desc rs-web-est">🌐 外部の事実を使うと: 観点ごとにページ ${d.web_pages} 件まで・LLM 最大 +${d.web_calls} 回・約 +${(d.web_minutes || {})[prof]} 分</span>` : ""}</label>`).join("");
  const notes = [];                      // 気を付けることがあるときだけ出す
  if (o && o.note) notes.push(`🔒 ${esc(o.note)}`);
  if (!info.docs) notes.push('<span class="warn-text">範囲に文書がありません。文書タブで取り込むか、範囲を変えてください。</span>');
  else if (mode === "cloud" && info.internal) {
    notes.push(info.public ? `クラウドでは<b>公開文書 ${info.public} 件だけ</b>を調べます（社外秘 ${info.internal} 件は除きます）。`
      : '<span class="warn-text">クラウドモードでは公開文書だけを調べますが、範囲に公開文書がありません。</span>');
  } else if (prof === "local" && info.internal && !(o && o.note)) {
    notes.push(`🔒 範囲に社外秘の文書が ${info.internal} 件あるため、<b>ローカル LLM だけ</b>で調べます。報告書には社外秘の印が付きます。`
      + (rs.web.enabled ? "Web へは検索語と URL だけを送り、社外秘の文書にしか出てこない語は送りません。" : ""));
  }
  $("#rs-note").innerHTML = notes.map((n) => `<div>${n}</div>`).join("");
  $("#rs-note").classList.toggle("hidden", !notes.length);
  renderResearchExt();
  rsLedgerHint(info, mode);
}

// ---- 事実の台帳（v0.20.0）: すべての調査の事実を 1 つに。言葉・フォルダ・文書・印で探す。1 行 = 1 つの事実
const lg = { q: "", folder: "", doc: "", mark: "", research: "", researchLabel: "", scope: null, scopeLabel: "", key: "",
  limit: 50, data: null, open: new Set(), details: {}, timer: null, seq: 0 };
const LG_MARKS = [["", "すべて"], ["wrong", "⚠ 誤り"], ["checked", "✔ 人が確かめた"], ["near", "近い引用"], ["dropped", "落ちた"],
  ["changed", "↺ 元の文書が変わった"]];

function rsLedgerOff() {
  rs.ledgerOn = false;
  $("#rs-ledger").classList.add("hidden");
  $("#rs-lg-open").classList.remove("on");
  $("#rs-lg-open").removeAttribute("aria-current");
}

function showLedger(opts) {               // opts を渡すと絞り込みを入れ直す（無ければ前の絞り込みのまま開き直す）
  if (opts) {
    Object.assign(lg, { q: "", folder: "", doc: "", mark: "", research: "", researchLabel: "", scope: null, scopeLabel: "",
      key: "", open: new Set(), details: {} }, opts);
    if (opts.openKey) { lg.key = opts.openKey; lg.open = new Set([opts.openKey]); }
  }
  clearTimeout(rs.timer);
  rs.current = null; rs.detail = null; rs.trace = null; rs.planEdit = null; rs.editKey = null;
  rsRenderTrace();
  rs.ledgerOn = true;
  $("#rs-request").classList.add("hidden");
  $("#rs-view").classList.add("hidden");
  $("#rs-ledger").classList.remove("hidden");
  $("#rs-lg-open").classList.add("on");
  $("#rs-lg-open").setAttribute("aria-current", "page");
  renderResearchList();
  $("#rs-ledger").innerHTML = `<div class="lg">
    <div class="lg-head"><h2>📒 事実の台帳${infoBtn("lg")}</h2><span class="muted">LLM 0 回</span></div>
    ${infoBody("lg", "すべての調査の事実を 1 つにまとめています。同じ文書の同じ引用は、どの調査で見つけても 1 つの事実です。誤り・人が確かめたの印は台帳の事実に付くので、どの報告書から付けても外しても同じになります。")}
    <div class="lg-filters">
      <input type="search" id="lg-q" value="${esc(lg.q)}" placeholder="言葉で探す（主張・引用・文書名）" title="空白で区切ると、すべての言葉を含む事実" aria-label="言葉で探す">
      <select id="lg-folder" aria-label="フォルダで絞る"><option value="">すべてのフォルダ</option></select>
      <select id="lg-doc" aria-label="文書で絞る"><option value="">すべての文書</option></select>
    </div>
    <div class="lg-marks" id="lg-marks" role="group" aria-label="印で絞る"></div>
    <div class="lg-chips" id="lg-chips"></div>
    <div class="lg-count" id="lg-count" role="status" aria-live="polite"></div>
    <ul class="lg-rows" id="lg-rows"></ul>
    <div class="lg-more" id="lg-more"></div></div>`;
  renderLedgerFilters();
  loadLedger();
}

async function loadLedger(more) {
  const seq = ++lg.seq;
  const off = more && lg.data ? lg.data.facts.length : 0;
  const qs = new URLSearchParams({ limit: lg.limit, offset: off });
  for (const k of ["q", "folder", "doc", "mark", "research", "key"]) if (lg[k]) qs.set(k, lg[k]);
  if (lg.scope) qs.set("scope", JSON.stringify(lg.scope));
  const out = await api(`/api/facts?${qs}`);
  if (seq !== lg.seq || !rs.ledgerOn) return;
  if (out.error) { toast(out.error); return; }
  lg.data = more && lg.data ? { ...out, facts: lg.data.facts.concat(out.facts) } : out;
  renderLedgerFilters();
  renderLedgerRows();
  for (const k of lg.open) if (!lg.details[k]) loadLedgerDetail(k);
}

function renderLedgerFilters() {
  const d = lg.data || { folders: [], docs: [], counts: {}, matched: 0 };
  const fsel = $("#lg-folder"), dsel = $("#lg-doc");
  if (!fsel) return;
  fsel.innerHTML = '<option value="">すべてのフォルダ</option>' + (d.folders || []).map((f) =>
    `<option value="${esc(f)}" ${lg.folder === f ? "selected" : ""}>📁 ${esc(f)}</option>`).join("");
  const docs = (d.docs || []).filter((x) => !lg.folder || x.folder === lg.folder || x.folder.startsWith(`${lg.folder}/`));
  dsel.innerHTML = '<option value="">すべての文書</option>' + docs.map((x) =>
    `<option value="${esc(x.id)}" ${lg.doc === x.id ? "selected" : ""}>📄 ${esc(clip(x.title, 40))}（${x.facts}）</option>`).join("");
  $("#lg-marks").innerHTML = LG_MARKS.map(([k, l]) => `<button type="button" class="lg-mk mk-${k || "all"}${lg.mark === k ? " on" : ""}" data-lgmark="${k}"
    aria-pressed="${lg.mark === k}">${esc(l)} <span class="n">${k ? (d.counts || {})[k] || 0 : d.matched || 0}</span></button>`).join("");
  const chips = [];
  if (lg.key) chips.push(["key", "この事実だけ"]);
  if (lg.research) chips.push(["research", `調査「${clip(lg.researchLabel || "", 24)}」の事実`]);
  if (lg.scope) chips.push(["scope", `依頼の範囲: ${clip(lg.scopeLabel || "", 30)}`]);
  $("#lg-chips").innerHTML = chips.map(([k, l]) => `<span class="lg-chip">${esc(l)}<button type="button" data-lgclear="${k}"
    aria-label="「${esc(l)}」の絞り込みを外す" title="絞り込みを外す">✕</button></span>`).join("");
}

function lgMarksHtml(m) {
  return [m.wrong ? `<span class="rs-f-wrong">⚠ 誤り（${esc(m.wrong.by)}）</span>` : "",
    m.checked ? `<span class="rs-f-chk">✔ 人が確かめた（${esc(m.checked.by)}）</span>` : "",
    m.changed ? '<span class="rs-f-chg">↺ 元の文書が変わった</span>' : "",
    m.near ? '<span class="rs-f-near">近い引用</span>' : "",
    m.dropped ? '<span class="lg-drop">落ちた</span>' : "",
    m.skipped ? `<span class="rs-f-skip">誤りではないとした調査 ${m.skipped}</span>` : ""].filter(Boolean).join(" ");
}

function lgRowHtml(x) {
  const open = lg.open.has(x.key);
  const p = x.doc;
  const place = [p.folder, p.locator && p.locator !== p.title ? p.locator : "", p.page ? `${p.page} ページ` : ""].filter(Boolean).join("・");
  const marks = lgMarksHtml(x.marks);
  return `<li class="lg-row${x.marks.wrong ? " wrong" : ""}${open ? " open" : ""}">
    <button class="lg-main" type="button" data-lgrow="${esc(x.key)}" aria-expanded="${open}">
      <span class="lg-claim">${marks ? `${marks} ` : ""}${esc(x.claim)}</span>
      <q class="lg-quote">${esc(clip(x.quote, 160))}</q>
      <span class="lg-meta"><span class="lg-doc">${x.origin === "web" ? "🌐" : "📄"} ${esc(p.title)}</span>${place ? ` <span class="muted">${esc(place)}</span>` : ""}</span>
      <span class="lg-uses"><span class="muted">使っている報告書 ${x.uses.length}:</span> ${x.uses.slice(0, 4).map((u) => `<span class="lg-use${u.verified ? "" : " off"}${u.wrong ? " wrong" : ""}">「${esc(clip(u.title, 22))}」${u.version ? ` 第 ${u.version} 版` : ""}${u.verified ? "" : u.excluded ? "（外した）" : "（落ちた）"}</span>`).join("")}${x.uses.length > 4 ? ` ほか ${x.uses.length - 4}` : ""}</span>
    </button>
    ${open ? `<div class="lg-detail" id="lg-d-${esc(x.key)}">${lg.details[x.key] ? lgDetailHtml(lg.details[x.key]) : '<p class="hint">読み込んでいます…</p>'}</div>` : ""}</li>`;
}

function renderLedgerRows() {
  const d = lg.data;
  if (!d) return;
  $("#lg-count").textContent = d.all ? `${d.total} 件の事実${d.total !== d.all ? `（台帳の全 ${d.all} 件のうち）` : ""}・${d.researches} 件の調査で使用` : "";
  $("#lg-rows").innerHTML = d.facts.map(lgRowHtml).join("")
    || `<li class="hint">${d.all ? "当てはまる事実はありません。" : "台帳はまだ空です。調査を終えると、見つけた事実がここに入ります。"}</li>`;
  $("#lg-more").innerHTML = d.facts.length < d.total ? `<button class="btn" type="button" id="lg-more-btn">さらに表示（残り ${d.total - d.facts.length} 件）</button>` : "";
}

function lgDetailHtml(f) {
  const m = f.marks, a = (f.place || {}).around || {};
  const lines = [];
  if (m.wrong) lines.push(`<div class="lg-mline wrong">⚠ <b>誤り</b>: ${esc(m.wrong.by)} が ${esc(rsWhen(m.wrong.at))} に、調査「${esc(m.wrong.title)}」で印を付けました。その調査での主張:「${esc(m.wrong.claim)}」。同じ事実を使うすべての調査で、文に印・節に帯が付き、書き直しの材料から外れます。</div>`);
  if (m.checked) lines.push(`<div class="lg-mline chk">✔ <b>人が確かめた</b>: ${esc(m.checked.by)} が ${esc(rsWhen(m.checked.at))} に、調査「${esc(m.checked.title)}」で資料と見比べて使いました。ほかの調査では、落ちていれば［使う］の候補の先頭に出します（自動では使いません）。</div>`);
  if (m.changed) lines.push(`<div class="lg-mline chg">↺ <b>元の文書が変わった</b>: 同じフォルダ・同じ名前の新しい文書「${esc(m.changed.title)}」の本文に、この引用が見つかりません。</div>`);
  const claims = f.claims.length > 1 ? `<div class="lg-claims"><span class="muted">調査ごとの言い方:</span> ${f.claims.map((c) => `「${esc(clip(c, 60))}」`).join(" ")}</div>` : "";
  const sent = (s) => esc(s.text || (s.kind === "table" ? "（表）" : s.kind === "timeline" ? "（年表）" : "（節）"));
  return `${lines.join("")}${claims}
    <div class="lg-q"><div class="rs-tr-k">引用（文書の本文）</div>
      <p>${esc(a.before || "")}${a.hit ? `<mark>${esc(a.hit)}</mark>` : ""}${esc(a.after || "")}</p>
      <button class="btn small" type="button" data-lgdoc="${esc(f.key)}">文書のこの場所を開く</button></div>
    <div class="rs-tr-k">使っている報告書（文を押すと、報告書のその文へ）</div>
    <ul class="lg-ulist">${f.uses.map((u) => `<li><div class="lg-uhead"><b>「${esc(u.title)}」</b>${u.version ? ` 第 ${u.version} 版` : ""}
        ${u.wrong ? '<span class="rs-f-wrong">誤り</span>' : ""}${u.skipped ? `<span class="rs-f-skip">この調査では誤りではない${u.skip ? `（${esc(u.skip.by)}）` : ""}</span>` : ""}${u.adopted ? '<span class="rs-f-chk">人が確かめた</span>' : ""}${!u.verified ? `<span class="lg-drop">${u.excluded ? "外した" : "落ちた"}</span>` : ""}
        <button class="link-btn" type="button" data-lgopen="${esc(u.research_id)}">報告書を開く</button></div>
      ${u.claim !== f.claim ? `<div class="muted">この調査での主張:「${esc(clip(u.claim, 80))}」</div>` : ""}
      ${u.sentences.length ? `<ul class="lg-sents">${u.sentences.map((s) => `<li><button class="lg-sent" type="button" data-lggo="${esc(u.research_id)}" data-sec="${esc(s.key)}"${s.si != null ? ` data-si="${s.si}"` : ""}><span class="lg-sh">${esc(clip(s.heading, 20))}</span>${sent(s)}</button></li>`).join("")}</ul>`
        : `<div class="muted">${u.verified ? "報告書の文では使っていません（重なった事実をほかの節で使った、など）" : "報告書には使っていません"}</div>`}</li>`).join("")}</ul>`;
}

async function loadLedgerDetail(k) {
  const out = await api(`/api/facts/${encodeURIComponent(k)}`);
  if (out.error) { toast(out.error); return; }
  lg.details[k] = out.fact;
  const el = document.getElementById(`lg-d-${k}`);
  if (el) el.innerHTML = lgDetailHtml(out.fact);
}

function rsGoSentence(rid, q) {             // 台帳から報告書の文へ: 開いてから根拠の欄でその文をたどる
  rs.pendingTrace = { rid, q };
  rs.view = "report";
  openResearch(rid);
}

$("#rs-lg-open").addEventListener("click", () => showLedger({}));
$("#rs-ledger").addEventListener("input", (ev) => {
  if (ev.target.id !== "lg-q") return;
  lg.q = ev.target.value;
  clearTimeout(lg.timer);
  lg.timer = setTimeout(() => loadLedger(), 250);
});
$("#rs-ledger").addEventListener("change", (ev) => {
  if (ev.target.id === "lg-folder") { lg.folder = ev.target.value; lg.doc = ""; loadLedger(); }
  else if (ev.target.id === "lg-doc") { lg.doc = ev.target.value; loadLedger(); }
});
$("#rs-ledger").addEventListener("click", (ev) => {
  const mk = ev.target.closest("[data-lgmark]");
  if (mk) { lg.mark = mk.dataset.lgmark; loadLedger(); return; }
  const cl = ev.target.closest("[data-lgclear]");
  if (cl) { lg[cl.dataset.lgclear] = cl.dataset.lgclear === "scope" ? null : ""; loadLedger(); return; }
  if (ev.target.closest("#lg-more-btn")) { loadLedger(true); return; }
  const go = ev.target.closest("[data-lggo]");
  if (go) {
    const q = { key: go.dataset.sec };
    if (go.dataset.si != null) q.si = Number(go.dataset.si);
    rsGoSentence(go.dataset.lggo, q);
    return;
  }
  const op = ev.target.closest("[data-lgopen]");
  if (op) { rs.view = "report"; openResearch(op.dataset.lgopen); return; }
  const doc = ev.target.closest("[data-lgdoc]");
  if (doc) { const f = lg.details[doc.dataset.lgdoc]; if (f) openSource(f.place); return; }
  const row = ev.target.closest("[data-lgrow]");
  if (row) {
    const k = row.dataset.lgrow;
    if (lg.open.has(k)) lg.open.delete(k);
    else { lg.open.add(k); if (!lg.details[k]) loadLedgerDetail(k); }
    renderLedgerRows();
    $(`[data-lgrow="${k}"]`)?.focus();
  }
});

// ---- 事実の台帳（v0.20.0）: 依頼の画面で、範囲の文書にある「ほかの調査で確かめた事実」の数

async function rsLedgerHint(info, mode) {
  const key = JSON.stringify([rs.scope || {}, mode]);
  if (key === rs.lgHintKey) return;
  rs.lgHintKey = key;
  const out = await api("/api/facts/scope", { scope: rs.scope || {}, mode });
  if (key !== rs.lgHintKey) return;
  const el = $("#rs-lg-hint");
  if (out.error || !out.facts) { el.classList.add("hidden"); el.innerHTML = ""; return; }
  const extra = [out.wrong ? `<span class="rs-f-wrong">誤りの印 ${out.wrong} 件</span>` : "",
    out.checked ? `<span class="rs-f-chk">人が確かめた ${out.checked} 件</span>` : "",
    out.changed ? `<span class="rs-f-chg">元の文書が変わった ${out.changed} 件</span>` : ""].filter(Boolean).join(" ");
  el.innerHTML = `📒 この範囲の文書には、ほかの調査で確かめた事実が <b>${out.facts} 件</b>あります（${out.researches} 件の調査）。${extra}
    <button class="btn small" type="button" id="rs-lg-hint-go">台帳で見る</button>
    <span class="muted">誤りの印の付いた事実は、この調査でも使いません。</span>`;
  el.classList.remove("hidden");
  $("#rs-lg-hint-go").onclick = () => showLedger({ scope: rs.scope || {}, scopeLabel: info.label });
}

async function createResearch(autoStart) {
  const theme = $("#rs-theme").value.trim();
  if (!theme) { $("#rs-msg").textContent = "テーマを入れてください"; $("#rs-theme").focus(); return; }
  const problem = rsExtProblem();
  if (problem) { $("#rs-msg").textContent = problem; rs.detailsOpen = true; renderResearchRequest(); return; }
  $("#rs-msg").textContent = "";
  $("#rs-plan").disabled = $("#rs-quick").disabled = true;
  const body = { theme, purpose: $("#rs-purpose").value.trim(), scope: rs.scope, form: rs.form, depth: rs.depth,
    mode: $("#rs-mode").value, auto_start: !!autoStart };
  if ($("#rs-reread").checked) body.reread = true;     // 前に読んだ段落も LLM で読み直す（v0.26.0）
  const tl = Number($("#rs-time-limit").value) || 0;
  if (tl) body.time_limit = tl;                         // 時間の上限（分。v0.27.0）
  const ext = { urls: rsUrls(), doc_ids: rs.extFiles.filter((f) => f.id && !f.error).map((f) => f.id) };
  if (ext.urls.length || ext.doc_ids.length) body.external = ext;
  if (rs.origin && rs.origin.chat_id) body.from_chat = { chat_id: rs.origin.chat_id, message_id: rs.origin.message_id };
  const r = await api("/api/research", body);
  $("#rs-plan").disabled = $("#rs-quick").disabled = false;
  if (r.error) { $("#rs-msg").textContent = `❌ ${r.error}`; return; }
  $("#rs-theme").value = ""; $("#rs-purpose").value = ""; $("#rs-urls").value = ""; $("#rs-reread").checked = false; $("#rs-time-limit").value = "0";
  rs.origin = null; rs.formTouched = false; rs.extFiles = [];
  if (autoStart) rsAskNotify();
  rs.watch.add(r.research.id); rsSave();
  rs.current = r.research.id;
  await loadResearch(true);
  await openResearch(r.research.id);
}

$("#rs-new").addEventListener("click", () => { rs.origin = null; showResearchRequest(); });
$("#rs-plan").addEventListener("click", () => createResearch(false));
$("#rs-quick").addEventListener("click", () => createResearch(true));
$("#rs-mode").addEventListener("change", renderResearchRequest);
$("#rs-purpose").addEventListener("input", renderResearchRequest);
$("#rs-reread").addEventListener("change", renderResearchRequest);
$("#rs-time-limit").addEventListener("change", renderResearchRequest);
$("#rs-scope-change").addEventListener("click", () => openScopeModal("research"));
$("#rs-theme").addEventListener("input", renderResearchRequest);
$("#rs-theme").addEventListener("keydown", (ev) => {
  if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey) && !ev.isComposing) { ev.preventDefault(); createResearch(false); }
});
$("#rs-summary").addEventListener("click", () => { rs.detailsOpen = !rs.detailsOpen; renderResearchRequest(); });
$("#rs-examples").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-q]");
  if (!b) return;
  $("#rs-theme").value = b.dataset.q;
  renderResearchRequest();
  $("#rs-theme").focus();
});
$("#rs-forms").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-form]");
  if (!b) return;
  const f = rs.forms[b.dataset.form] || {};
  if (!f.ready) { toast(`「${f.label}」は ${f.since || "次の版"} から使えます`); return; }
  rs.form = b.dataset.form; rs.formTouched = true;
  renderResearchRequest();
});
$("#rs-depths").addEventListener("change", (ev) => {
  if (ev.target.name === "rs-depth") { rs.depth = ev.target.value; renderResearchRequest(); }
});
$("#rs-origin").addEventListener("click", (ev) => {
  if (ev.target.id === "rs-origin-clear") { rs.origin = null; renderResearchRequest(); }
});
$("#rs-urls").addEventListener("input", renderResearchRequest);
$("#rs-file-pick").addEventListener("click", () => $("#rs-files").click());
$("#rs-files").addEventListener("change", (ev) => {
  const files = [...ev.target.files];
  ev.target.value = "";
  const ok = files.filter((f) => !state.supported.length || state.supported.includes((f.name.match(/\.[^.]+$/) || [""])[0].toLowerCase()));
  if (ok.length < files.length) toast(`未対応の形式のファイル ${files.length - ok.length} 件は渡せません`);
  if (ok.length) rsUploadFiles(ok);
});
$("#rs-ext").addEventListener("click", (ev) => {
  const rm = ev.target.closest("[data-rm-file]");
  if (rm) { rs.extFiles.splice(Number(rm.dataset.rmFile), 1); renderResearchRequest(); return; }
  if (ev.target.closest("[data-open-settings]")) rsOpenWebSettings();
});

function rsOpenWebSettings() {
  showTab("settings");
  setTimeout(() => { $("#web-card").scrollIntoView({ block: "start", behavior: "smooth" }); $("#web-card").classList.add("flash"); }, 150);
  setTimeout(() => $("#web-card").classList.remove("flash"), 2000);
}

// ---- 計画の確認・進み具合・報告書
async function openResearch(id, quiet) {
  const d = await api(`/api/research/${id}`);
  if (d.error) { if (!quiet) toast(d.error); rs.current = null; showResearchRequest(); return; }
  const prev = rs.detail && rs.detail.research.id === id ? rs.detail.research : null;
  const same = !!prev && rs.current === id && prev.status === d.research.status
    && (prev.version || 0) === (d.research.version || 0);       // 版が上がっていたら（別の画面で更新した等）描き直す
  if (rs.current !== id) { rs.view = "report"; rs.editKey = null; rs.planEdit = null; rs.openAspects = new Set(); rs.add = null; rs.diffOnly = false; rs.ver = null; rs.upd = null; rs.trace = null; rs.dropOpen = false; rsRenderTrace(); }
  rs.current = id; rs.detail = d;
  rsLedgerOff();
  $("#rs-request").classList.add("hidden");
  $("#rs-view").classList.remove("hidden");
  const st = d.research.status;
  if (!RS_ACTIVE.includes(st) && st !== "plan") rsMarkSeen(id);
  if (same && st === "plan") renderResearchHead();                // 計画のカードは手元で直している
  else if (same && rsJob(d.research) && $("#rs-view-body")) { renderResearchHead(); renderJobBand(); }   // 調べ直しの途中
  else if (same && !RS_ACTIVE.includes(st) && rs.ver) renderResearchHead();     // 前の版・版の比べを見ている
  else if (same && !RS_ACTIVE.includes(st) && $("#rs-view-body")) rsRefreshReport(prev);
  else {
    if (prev && rsJob(prev) && !RS_ACTIVE.includes(st)) {          // 調べ直し・追調査が終わった: 入れ替わった節に印を付ける
      const job = prev.job;
      rs.ver = null;
      if (rs.jobQuiet === id) toast(`${job.label}を取りやめました（報告書はそのままです）`);
      else if (st === "paused") toast(`${job.label}は止まりました（報告書はそのままです。理由と直し方を上に出しています）`);
      else if (job.kind === "update") {          // 報告書の更新: 書き直した節に印。中止なら前の版のまま
        const v = d.research.version || 0;
        if (v <= (prev.version || 0)) toast(`${job.label}を中止しました（報告書は第 ${prev.version} 版のままです）`);
        else {
          const ch = d.research.changes || {}, c = ch.counts || {};
          rs.flashKeys = [...(ch.renewed || [])];
          rs.chHide.delete(`${id}:${v}`);
          toast(ch.nothing ? `第 ${v} 版: 新しい文書に、この調査に関係する記述はありませんでした`
            : `第 ${v} 版ができました（新しい事実 ${c.facts || 0} 件・書き直した節 ${c.renewed || 0}${c.candidates ? `・足せる事実 ${c.candidates}` : ""}）`);
        }
      } else {
        rs.flashKeys = (rsForm(d.research) === "timeline" ? ["timeline"] : job.kind === "item" ? ["table"] : [...(job.aspects || [])]).concat(["summary"]);
        toast(`${job.label}が終わりました（入れ替わった節に印を付けました）`);
      }
      rs.jobQuiet = null;
    }
    renderResearchView();
  }
  if (!same) renderResearchList();
  clearTimeout(rs.timer);
  const busy = ((d.research.body || {}).sections || []).some((x) => x.busy);
  if ((RS_ACTIVE.includes(st) || busy) && researchVisible()) {
    rs.timer = setTimeout(() => { if (rs.current === id) openResearch(id, true); }, st === "running" ? 2000 : 1500);
  }
  if (rs.pendingTrace && rs.pendingTrace.rid === id) {     // 事実の台帳から: 使っている文へ
    const q = rs.pendingTrace.q;
    rs.pendingTrace = null;
    if (d.research.report && !rsJob(d.research)) rsOpenTrace(q);
  }
  if (!same && !RS_ACTIVE.includes(st)) loadResearch(true);
}

function renderResearchView() {
  const r = rs.detail.research;
  renderResearchHead();
  if (r.status === "planning") {
    $("#rs-body").innerHTML = '<div class="rs-wait">⏳ 観点の計画を作っています（LLM 1 回）…</div>';
  } else if (r.status === "plan") {
    renderPlanEditor();
  } else if ((r.status === "queued" || r.status === "running") && !rsJob(r)) {
    renderResearchProgress();
  } else if (r.status === "paused" && (r.pause || {}).stage === "plan") {
    renderPausedPlan();
  } else if (r.status === "paused" && !(r.job && r.job.label && r.report)) {
    renderResearchProgress();
  } else {
    renderResearchReport();
  }
}

function rsJob(r) {                       // 調べ直し・追調査の途中（報告書はそのまま読める）
  return r && RS_ACTIVE.includes(r.status) && r.job && r.job.label && r.report ? r.job : null;
}

function factPlace(f) {               // 事実の出どころ（箇所が文書名と同じなら文書名だけ）
  return f.locator && f.locator !== f.doc_title ? `${f.doc_title} ${f.locator}` : f.doc_title;
}

function rsElapsed(r) {
  if (!r.started_at) return "";
  const s = Math.max(0, Math.round((r.finished_at || Date.now() / 1000) - r.started_at));
  return s >= 60 ? `${Math.floor(s / 60)} 分 ${s % 60} 秒` : `${s} 秒`;
}

function renderResearchHead() {
  const r = rs.detail.research;
  const step = r.status !== "paused" ? RS_STEP[r.status] ?? 0 : (r.pause || {}).stage === "plan" ? 1 : r.job && r.job.label && r.report ? 3 : 2;
  $("#rs-steps").innerHTML = ["① 依頼", "② 計画の確認", "③ 調査", "④ 報告書"]
    .map((t, i) => `<span class="${i === step ? "on" : i < step ? "past" : ""}">${t}</span>`).join("");
  const info = r.scope_info || {};
  const prof = r.profile ? (r.profile === "local" ? "ローカル LLM" : "クラウド LLM") : "";
  const o = r.origin || {};
  $("#rs-head").innerHTML = `
    <div class="row wrap gap-s"><h2 class="rs-title">${esc(r.title || r.theme)}</h2>
      <span class="rs-st st-${esc(r.status)}">${esc(r.status_label)}${r.queue_position ? `（${r.queue_position} 番目）` : ""}</span>
      ${r.sensitivity === "public" ? sensBadge("public") : '<span class="badge internal" title="社外秘の資料を含みます。書き出したファイル（Word・Excel・PowerPoint・共有用の HTML・Markdown）にも印が入ります">社外秘</span>'}
      ${o.kind === "chat" ? `<button class="link-btn" type="button" data-open-chat="${esc(o.chat_id)}" title="元の相談を開く">💬 相談「${esc(clip(o.title || "", 20))}」から</button>` : ""}
      ${o.kind === "template" ? `<span class="muted" title="ひな形から始めた調査">🧩 ひな形「${esc(clip(o.title || "", 20))}」から</span>` : ""}
      ${(r.versions || []).length >= 2 && r.report ? `<span class="rs-ver"><select id="rs-ver-sel" aria-label="報告書の版（前の版は読むだけ）">${rsVerOptions(r, rs.ver && rs.ver.mode === "old" ? rs.ver.n : r.version)}</select>
        <button class="btn small" type="button" id="rs-ver-diff" title="2 つの版を節ごとに比べる（足した文・消えた文）">版を比べる</button></span>` : ""}</div>
    <div class="rs-meta muted">テーマ: ${esc(r.theme)}${r.purpose ? ` ／ 目的: ${esc(r.purpose)}` : ""}</div>
    <div class="rs-meta muted"><span data-full="${esc(info.full || "")}">範囲: ${esc(info.label || "")}（${info.docs ?? "?"} 文書）</span>・深さ: ${esc(r.depth_label)}・LLM ${r.calls}/${r.budget} 回${prof ? `・${prof}` : ""}${r.started_at ? `・${r.finished_at ? "かかった時間" : "経過"} ${rsElapsed(r)}` : ""}</div>
    ${rsAutoLine(r)}
    ${r.error ? `<div class="warn-text">❌ ${esc(r.error)}</div>` : ""}`;
}

function rsAutoLine(r) {                  // 報告書の頭: 自動の更新の予定・前回の結果（無ければ付けるボタン）
  const s = r.schedule;
  if (!s) {
    return r.report && r.version >= 1 && !RS_ACTIVE.includes(r.status)
      ? `<div class="rs-meta"><button class="link-btn rs-auto-add" type="button" data-sched-open>⏰ 自動で更新する…</button></div>` : "";
  }
  const last = s.last || {};
  const lastText = last.status && last.status !== "running" ? `・前回 ${rsWhenShort(last.at)} ${RS_AUTO_LABEL[last.status] || last.status}`
    + (last.status === "updated" ? `（第 ${last.version} 版）` : "") : last.status === "running" ? "・いま更新中" : "";
  return `<div class="rs-meta rs-auto-line"><span>⏰ 自動の更新: <b>${esc(s.label)}</b>・次は ${esc(s.next_label)}${esc(lastText)}${s.web ? "・🌐 Web も" : ""}${(s.export || {}).dir ? "・置き場あり" : ""}</span>
    ${last.late ? `<span class="rs-late">${esc(RS_LATE)}</span>` : ""}
    <button class="link-btn" type="button" data-sched-open>変える</button></div>`;
}

// ---- 計画の確認: カードを押して直す（Enter で確定・Esc で取り消し）。ドラッグか Alt＋↑↓ で並べ替え。消しても 5 秒は戻せる
function rsCalls(depthId, n, nExt = 0, form = "overview") {  // 上限に当たらないときの呼び出し回数（research.calls_needed と同じ式）
  const d = rs.depths.find((x) => x.id === depthId);
  const writing = form === "timeline" ? 6 : n + 1;          // 時系列は時期の分（5）＋要旨
  return d ? 1 + n * (Math.ceil(d.chunks / 6) + d.followups) + writing + nExt * (d.web_per || 0) : 0;
}

function rsUnit(r) { return r.unit || (rs.forms[r.form] || {}).unit || "観点"; }
function rsLoose(s) {                    // research_forms._loose と同じ（表記の揺れを無視して名前を比べる）
  return String(s || "").normalize("NFKC").replace(/[〜−–—‐]/g, "-").replace(/[\s・、。,.()（）「」『』"'_\-/]/g, "").toLowerCase();
}
function rsValueKey(v) {                 // research_forms.value_key と同じ（1,200 円 と 1200円 を同じ値とみなす）
  return String(v || "").normalize("NFKC").toLowerCase().replace(/(\d),(?=\d{3}(?!\d))/g, "$1").replace(/\s+/g, "")
    .replace(/^[。.、,]+|[。.、,]+$/g, "").replace(/℃/g, "°c").replace(/\d+(?:\.\d+)?/g, (m) => String(Number(m)));
}

function rsHasMaterials(r) {             // 依頼で渡した資料（すべての観点で使う）
  const ext = r.external || {};
  return !!((ext.doc_ids || []).length || ((r.web || {}).enabled && (ext.urls || []).length));
}

function rsExtCount(r, aspects) {         // 外部の事実を調べる観点の数（research.needs_external と同じ）
  const web = (r.web || {}).enabled;
  return aspects.filter((a) => !a.skip && ((web && a.web) || rsHasMaterials(r))).length;
}

function rsMinutes(r, calls) {
  const prof = r.profile || (r.sensitivity === "public" && r.mode !== "local" ? "cloud" : "local");
  const k = r.timing && r.timing.kinds;      // v0.27.0: 記録の中央値があれば、いちばん多い仕事（抜き出し）の中央値
  const sec = k && k.extract && k.extract.sec != null ? Number(k.extract.sec) : (r.seconds_per_call || {})[prof] || 20;
  return Math.max(0, calls) * sec / 60;
}

// ---- 所要時間の見込み（v0.27.0）: research_time.breakdown と同じ式。pc は r.timing（LLM ごと・仕事の種類ごとの 1 回の中央値）
const RS_KINDS = { plan: "計画", extract: "抜き出し", write: "執筆" };
const RS_LIMITS = [0, 10, 30, 60];
function rsSecLabel(s) {
  s = Number(s) || 0;
  if (s < 90) return s > 0 ? `${Math.max(1, Math.round(s))} 秒` : "0 秒";
  if (s < 3600) return `${Math.round(s / 60)} 分`;
  return `${(s / 3600).toFixed(1)} 時間`;
}
function rsLimitLabel(m) {
  m = Number(m) || 0;
  if (m <= 0) return "なし";
  if (m >= 60 && m % 60 === 0) return `${m / 60} 時間`;
  if (m < 1) return `${Math.round(m * 60)} 秒`;
  return `${m} 分`;
}
function rsLimitOptions(cur) {
  const list = RS_LIMITS.includes(cur) || !cur ? RS_LIMITS : RS_LIMITS.concat([cur]);
  return list.map((m) => `<option value="${m}" ${m === (cur || 0) ? "selected" : ""}>${esc(rsLimitLabel(m))}</option>`).join("");
}
function rsDepthRough(d, prof) { return !!(((d || {}).estimate || {})[prof] || {}).rough; }
function rsCountsFor(depthId, n, nExt, form, plan, limit) {   // research.counts_for と同じ
  const d = rs.depths.find((x) => x.id === depthId) || {};
  let ext = n * (Math.ceil((d.chunks || 0) / 6) + (d.followups || 0)) + nExt * (d.web_per || 0);
  const write = form === "timeline" ? 6 : n + 1;
  const p = plan ? 1 : 0;
  if (limit != null) { const over = p + ext + write - Math.max(0, limit); if (over > 0) ext = Math.max(0, ext - over); }
  return { plan: p, extract: ext, write, sections: Math.max(0, write - 1) };
}
function rsBreakdown(pc, counts, o = {}) {
  const form = o.form || "overview", aspects = o.aspects || 0;
  const ln = (pc.parallel || 1) >= 2 ? 2 : 1;
  const saved = Math.max(0, Math.min(o.saved || 0, counts.extract || 0));
  const calls = { plan: Math.max(0, counts.plan || 0), extract: Math.max(0, (counts.extract || 0) - saved), write: Math.max(0, counts.write || 0) };
  const sections = Math.min(calls.write, Math.max(0, counts.sections || 0));
  const parts = [];
  let total = 0;
  for (const [k, label] of Object.entries(RS_KINDS)) {
    const got = ((pc.kinds || {})[k] || {}).sec, n = calls[k], each = got != null && !Number.isNaN(Number(got)) ? Number(got) : 20;
    if (!n) continue;
    let sec = n * each;
    if (ln >= 2 && k === "extract" && form !== "compare" && aspects >= 2) sec /= ln;
    if (ln >= 2 && k === "write" && sections >= 2) sec = (sections / ln + (n - sections)) * each;
    total += sec;
    parts.push({ kind: k, label, calls: n, each });
  }
  total += (o.webSec || 0) / (ln >= 2 && form !== "compare" && aspects >= 2 ? ln : 1);
  const minutes = total > 0 ? Math.max(1, Math.round(total / 60)) : 0;
  const inner = parts.map((x) => `${x.label} ${x.calls} 回 ${x.calls === 1 ? "" : "各 "}${rsSecLabel(x.each)}`).join("・");
  const tail = [];
  if (saved) tail.push(`読み済みで ${saved} 回分を省く`);
  if (ln >= 2 && (aspects >= 2 || sections >= 2)) tail.push(`${ln} つずつ並べて${form === "compare" ? "書く" : "読む"}`);
  const detail = inner ? `（${inner}${tail.length ? `。${tail.join("・")}` : ""}）` : "";
  return { seconds: total, minutes, rough: !!pc.rough, records: pc.records || 0, parts, lanes: ln, saved, detail,
    text: `${pc.rough ? "目安 " : ""}約 ${minutes} 分${detail}` };
}
function rsEstTitle(e) {
  if (!e || !e.text) return "";
  return e.text + (e.rough ? `\nこの LLM で調べた記録がまだ少ないため（${e.records || 0} 回）、点検の中央値か既定の秒数で見積もった目安です。`
    : "\n調査で LLM を呼んだ記録の、仕事の種類（計画・抜き出し・執筆）ごとの中央値で見積もっています。");
}

const RS_PLAN_HINT = {                    // [いつも出す 1 文, i で出す続き]
  overview: ["観点ごとに文書を調べ、報告書の節にします。<b>カードを押すと直せます</b>。",
    "Enter で確定・Esc で取り消し。ドラッグか Alt＋↑↓ で並べ替えます。× で外せます。"],
  compare: ["表の<b>列（比べる対象）</b>と<b>行（比べる項目）</b>を選びます。",
    "名前を押すと直せます（Enter で確定・Esc で取り消し）。× で外し、Alt＋←→ で並べ替えます。対象ごとに資料を調べ、マスを資料の値で埋めます。"],
  timeline: ["年表の<b>対象</b>・<b>期間</b>・<b>拾う出来事の種類</b>を選びます。",
    "種類ごとに資料を調べ、日付は資料の文から読みます（年の無い日付は文書の日付で補い「推定」の印を付けます）。"] };
const RS_ITEM_PICKS = ["価格・費用", "仕様・性能", "納期・時期", "保証・サポート", "実績"];   // 比べる項目の候補（generic_items の後ろに）

function rsForm(r) { return ["compare", "timeline"].includes(r.form) ? r.form : "overview"; }

function renderPlanEditor() {
  const r = rs.detail.research;
  if (!rs.planEdit || rs.planEdit.id !== r.id) {
    const p = r.plan || {};
    rs.planEdit = { id: r.id, form: rsForm(r), aspects: (p.aspects || []).map((a) => ({ ...a })), items: [...(p.items || [])],
      subject: p.subject || "", period: { from: (p.period || {}).from || "", to: (p.period || {}).to || "" },
      editing: null, drag: null, chip: null };
  }
  const form = rs.planEdit.form;
  $("#rs-body").innerHTML = `
    <div class="rs-band" id="rs-plan-band"></div>
    <div class="rs-reuse hidden" id="rs-reuse" role="status"></div>
    <p class="hint rs-plan-hint">${RS_PLAN_HINT[form][0]}${infoBtn(`plan-${form}`, "操作の説明")}</p>
    ${infoBody(`plan-${form}`, RS_PLAN_HINT[form][1])}
    <div class="warn-text rs-plan-msg" id="rs-plan-msg" role="status"></div>
    <div class="rs-plan-ext" id="rs-plan-ext"></div>
    ${form === "overview" ? '<ol class="rs-cards" id="rs-aspects"></ol><div class="rs-add-card" id="rs-add-card"></div>'
      : '<div class="rs-pf" id="rs-pf"></div>'}`;
  renderPlanBand(); renderPlanCards();
}

function rsPlanProblem(pe) {               // 始められない理由（無ければ空）
  const L = rs.limits;
  if (pe.form === "compare") {
    if (pe.aspects.length < L.targets[0]) return `比べる対象をあと ${L.targets[0] - pe.aspects.length} つ入れてください（${L.targets[0]}〜${L.targets[1]} つ）`;
    if (!pe.items.length) return "比べる項目を 1 つ以上入れてください";
    return "";
  }
  if (!pe.aspects.length) return pe.form === "timeline" ? "拾う出来事の種類を 1 つ以上入れてください" : "観点を 1 つ以上入れてください";
  return "";
}

function rsPlanNote(msg) { const el = $("#rs-plan-msg"); if (el) el.textContent = msg; }

function rsBlockedOf(q) { return ((rs.detail.research.guard || {})[q]) || []; }

function renderPlanExt() {                // Web の入り切り・送らない検索語・渡した資料
  const r = rs.detail.research, pe = rs.planEdit;
  const el = $("#rs-plan-ext");
  if (!el) return;
  const web = (r.web || {}).enabled;
  const blocked = web ? pe.aspects.filter((a) => a.web).flatMap((a) => (a.web_queries || []).filter((q) => rsBlockedOf(q).length)) : [];
  const ext = r.external || {};
  const files = (r.materials || []).filter((m) => m.kind === "file");
  const lines = [];
  if (blocked.length) {
    lines.push(`<div class="rs-guard-note" role="alert">⛔ <b>送らない検索語が ${blocked.length} 個あります。</b>社外秘の文書にしか出てこない語を含むため、Web へは送りません。
      カードを押して直すか、社外に出してよい語なら「出してよい」を押してください。</div>`);
  }
  if ((ext.urls || []).length || files.length) {
    const items = (ext.urls || []).map((u) => `<li>🌐 <a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(clip(u.replace(/^https?:\/\//, ""), 60))}</a>${web ? "" : ' <span class="warn-text">Web を切ってあるため取りません</span>'}</li>`)
      .concat(files.map((m) => `<li>📄 ${esc(clip(m.title, 50))}</li>`)).join("");
    lines.push(`<details class="rs-mats"><summary>📎 渡した資料 ${(ext.urls || []).length + files.length} 件（すべての観点で使います）</summary><ul>${items}</ul></details>`);
  }
  const unit = pe.form === "timeline" ? "出来事の種類" : rsUnit(r);
  if (web) lines.push(`<div class="hint">🌐 「社内＋Web」の${unit}は、Web も調べます。${infoBtn("plan-web")}</div>`
    + infoBody("plan-web", `検索語で Web を調べ、ページを${unit}ごとに ${(r.web || {}).pages || 5} 件まで取ります（外へ送るのは検索語と URL だけ）。社内の事実を先に書き、外部の事実で補います。`, "div"));
  el.innerHTML = lines.join("");
}

function renderPlanBand() {
  const r = rs.detail.research, pe = rs.planEdit;
  const n = pe.aspects.length;
  const why = rsPlanProblem(pe);
  const tl = Number((r.plan || {}).time_limit) || 0;
  const unit = pe.form === "timeline" ? "出来事の種類" : rsUnit(r);
  $("#rs-plan-band").innerHTML = `
    <button class="btn primary big" id="rs-start" type="button" ${pe.form === "overview" && !n ? "disabled" : ""} ${why ? 'aria-describedby="rs-why"' : ""}>この計画で調査を始める</button>
    <span class="seg-btns" role="radiogroup" aria-label="深さ">${rs.depths.map((x) => `<button type="button" role="radio" aria-checked="${x.id === r.depth}"
      class="seg ${x.id === r.depth ? "on" : ""}" data-depth="${esc(x.id)}" title="観点ごとに段落 ${x.chunks} 件${x.followups ? `・追加の検索 ${x.followups} 回` : ""}・LLM 最大 ${x.calls} 回">${esc(x.label)}</button>`).join("")}</span>
    <span class="rs-est" id="rs-est"></span>
    <label class="rs-limit" title="この時間で読むのをやめ、残りの${esc(unit)}は読まずに報告書を書きます（執筆の分は先に取り置きます）">⏱ 時間の上限
      <select id="rs-plan-limit">${rsLimitOptions(tl)}</select></label>
    <span class="rs-limit-over hidden" id="rs-limit-over" role="status"></span>
    ${infoBody("plan-est", "", "span", "rs-est-detail")}
    ${why ? `<span class="rs-why" id="rs-why">${esc(why)}</span>` : ""}
    <span class="spacer"></span>
    <button class="btn" id="rs-cancel" type="button">取りやめる</button>`;
  renderPlanEstimate();
  renderPlanExt();
  rsLoadReuse();
  if (pe.form !== "overview") return;
  const used = new Set(pe.aspects.map((a) => a.title));
  $("#rs-add-card").innerHTML = `<button class="btn" id="rs-add" type="button">＋ 観点を足す</button>
    ${RS_SUGGEST.filter(([t]) => !used.has(t)).map(([t]) => `<button class="pick" type="button" data-suggest="${esc(t)}" title="観点「${esc(t)}」を足す">＋ ${esc(t)}</button>`).join("")}`;
}

// 計画の見込み（v0.27.0）: 仕事の種類ごとの回数 × 記録の中央値。読み済みで省ける抜き出しは引く。時間の上限を超えそうなら出す
function rsPlanEstimate() {
  const r = rs.detail.research, pe = rs.planEdit;
  const n = pe.aspects.length;
  const d = rs.depths.find((x) => x.id === r.depth) || {};
  const nExt = rsExtCount(r, pe.aspects);
  const nWeb = (r.web || {}).enabled ? pe.aspects.filter((a) => a.web).length : 0;
  const limit = (d.calls || r.budget) + nExt * (d.web_per || 0);
  const counts = rsCountsFor(r.depth, n, nExt, pe.form, r.status === "planning", limit - r.calls);
  const u = rs.reuse && rs.reuse.id === r.id && !(r.plan || {}).reread ? rs.reuse : null;
  return rsBreakdown(r.timing || { kinds: {}, parallel: 1, rough: true }, counts,
    { saved: u ? u.calls || 0 : 0, form: pe.form, webSec: nWeb * ((r.web || {}).seconds || 10), aspects: n });
}

function renderPlanEstimate() {
  const el = $("#rs-est"), r = rs.detail && rs.detail.research, pe = rs.planEdit;
  if (!el || !r || !pe) return;
  const n = pe.aspects.length;
  const nWeb = (r.web || {}).enabled ? pe.aspects.filter((a) => a.web).length : 0;
  const what = pe.form === "compare" ? `対象 ${n}・項目 ${pe.items.length}` : pe.form === "timeline" ? `出来事 ${n} 種類` : `観点 ${n} 個`;
  const e = rsPlanEstimate();
  el.innerHTML = `${what}${nWeb ? `（うち社内＋Web ${nWeb}）` : ""}・<b>${e.rough ? "目安 " : ""}約 ${e.minutes} 分</b>${e.detail ? infoBtn("plan-est", "見込みの内訳") : ""}`;
  el.title = rsEstTitle(e);
  const ed = $("#info-plan-est");
  if (ed) {
    ed.textContent = e.detail ? `見込みの内訳: ${e.detail.replace(/^（|）$/g, "")}${e.rough ? "。記録が少ないあいだは目安です" : ""}` : "";
    if (!e.detail) ed.hidden = true;
  }
  const tl = Number((r.plan || {}).time_limit) || 0;
  const over = $("#rs-limit-over");
  const isOver = !!tl && e.seconds > tl * 60;
  const unit = pe.form === "timeline" ? "出来事の種類" : rsUnit(r);
  over.classList.toggle("hidden", !isOver);
  over.textContent = isOver ? `⏱ 見込みが上限 ${rsLimitLabel(tl)}を超えます。上限で読むのをやめ、残りの${unit}は読まずに書きます（あとで調べ直せます）` : "";
}

// 読みの使い回し（v0.26.0）: 計画の段階で「読む段落のうち何件は読み済みか」を出す。保存した計画（r.plan）と深さが変わったときだけ聞き直す
async function rsLoadReuse(force) {
  const r = rs.detail && rs.detail.research;
  if (!r || r.status !== "plan" || !$("#rs-reuse")) return;
  const key = JSON.stringify([r.id, r.depth, r.mode, r.plan || {}]);
  if (!force && rs.reuseKey === key) { renderPlanReuse(); return; }
  rs.reuseKey = key;
  const seq = (rs.reuseSeq = (rs.reuseSeq || 0) + 1);
  const out = await api(`/api/research/${r.id}/reuse`);
  if (seq !== rs.reuseSeq) return;
  rs.reuse = out.error ? null : { ...out.reuse, id: r.id };
  renderPlanReuse(); renderPlanEstimate();
}

function renderPlanReuse() {
  const el = $("#rs-reuse"), r = rs.detail && rs.detail.research;
  if (!el || !r) return;
  const u = rs.reuse && rs.reuse.id === r.id ? rs.reuse : null;
  const reread = !!(r.plan || {}).reread;
  el.classList.toggle("hidden", !(u && u.chunks) && !reread);
  if (!(u && u.chunks) && !reread) { el.innerHTML = ""; return; }
  const text = !u || !u.chunks ? "前に読んだ段落も LLM で読み直します。"
    : reread ? `読む段落 ${u.total} 件のうち ${u.chunks} 件は前にも読んでいますが、今回は LLM で読み直します（LLM 約 ${u.calls} 回分多くかかります）。`
    : `読む段落 ${u.total} 件のうち <b>${u.chunks} 件は読み済み</b>（LLM 約 ${u.calls} 回分を省けます）。`;
  el.innerHTML = `<span class="rs-reuse-i" aria-hidden="true">♻️</span><span class="rs-reuse-t">${text}${infoBtn("plan-reuse")}
    ${infoBody("plan-reuse", "同じ問い・同じ形・同じ LLM で前に読んだ段落は、LLM で読み直さずに前の読みを使います（引用は今の本文で確かめ直します）。モデルのつまずきを確かめたいとき・文書の読み方を変えたときは「前に読んだ段落も読み直す」を入れます。", "span")}</span>
    <label class="check rs-reread" title="モデルのつまずきを確かめたいとき・文書の読み方を変えたときなどに入れます"><input type="checkbox" id="rs-plan-reread" ${reread ? "checked" : ""}> 前に読んだ段落も読み直す</label>`;
  $("#rs-plan-reread").onchange = async (ev) => {
    const on = ev.target.checked;
    const out = await api(`/api/research/${r.id}/plan`, { reread: on });
    if (out.error) { toast(out.error); ev.target.checked = !on; return; }
    r.plan = out.research.plan;
    renderPlanReuse(); renderPlanEstimate(); renderResearchHead();
    const box = $("#rs-plan-reread"); if (box) box.focus();
  };
}

function rsCardWeb(a, i) {                // カードの「社内だけ／社内＋Web」と検索語（送らない語には印）
  const seg = `<span class="seg-btns rs-webseg" role="radiogroup" aria-label="観点 ${i + 1} で調べる範囲">
    <button type="button" role="radio" aria-checked="${!a.web}" class="seg ${a.web ? "" : "on"}" data-webset="${i}:0">社内だけ</button>
    <button type="button" role="radio" aria-checked="${!!a.web}" class="seg ${a.web ? "on" : ""}" data-webset="${i}:1">🌐 社内＋Web</button></span>`;
  const qs = a.web ? (a.web_queries || []).map((q) => {
    const bad = rsBlockedOf(q);
    return `<span class="rs-wq ${bad.length ? "blocked" : ""}" title="${bad.length ? "社外秘の文書にしか出てこない語を含むため、送りません" : "Web へ送る検索語"}">${bad.length ? "⛔" : "🔍"} ${esc(q)}</span>`
      + bad.map((t) => `<button class="rs-allow" type="button" data-allow="${esc(t)}" title="「${esc(t)}」を社外に出してよい語にします（設定 › 外部の事実 で外せます）">「${esc(t)}」は出してよい</button>`).join("");
  }).join("") || '<span class="muted">検索語は保存すると作ります</span>' : "";
  return `<div class="rs-card-web">${seg}${qs ? `<span class="rs-wqs">${qs}</span>` : ""}</div>`;
}

function renderPlanCards() {
  const pe = rs.planEdit;
  if (pe.form !== "overview") { renderPlanForm(); return; }
  const web = !!(rs.detail.research.web || {}).enabled;
  const keep = document.activeElement && document.activeElement.closest && document.activeElement.closest("#rs-aspects .rs-card:not(.editing)");
  const keepI = keep ? keep.dataset.i : null;
  $("#rs-aspects").innerHTML = pe.aspects.map((a, i) => (pe.editing === i ? `
    <li class="rs-card editing" data-i="${i}">
      <span class="rs-card-no">${i + 1}</span>
      <div class="rs-card-main">
        <input type="text" class="rs-e-title" value="${esc(a.title)}" placeholder="見出し（報告書の節の名前）" maxlength="40" aria-label="観点 ${i + 1} の見出し">
        <input type="text" class="rs-e-q" value="${esc(a.question)}" placeholder="この観点で答えを探す質問" maxlength="300" aria-label="観点 ${i + 1} の質問">
        <details class="rs-e-more"><summary>詳しく（検索の手がかり）</summary>
          <input type="text" class="rs-e-kw" value="${esc((a.keywords || []).join("、"))}" placeholder="キーワード（、区切り・任意）" aria-label="観点 ${i + 1} のキーワード"></details>
        ${web ? `<div class="rs-e-web"><label class="check"><input type="checkbox" class="rs-e-webon" ${a.web ? "checked" : ""}> 社内＋Web（Web も検索する）</label>
          <label class="field-label">Web へ送る検索語（1 行に 1 つ・3 つまで。空なら見出しと質問から作ります）</label>
          <textarea class="rs-e-wq" rows="2" maxlength="250" aria-label="観点 ${i + 1} の検索語">${esc((a.web_queries || []).join("\n"))}</textarea></div>` : ""}
        <div class="rs-e-acts"><button class="btn small primary" type="button" data-ok>確定</button>
          <button class="btn small" type="button" data-cancel-edit>取り消し</button><span class="muted">Enter で確定・Esc で取り消し</span></div>
      </div></li>` : `
    <li class="rs-card" draggable="true" tabindex="0" data-i="${i}" aria-label="観点 ${i + 1}: ${esc(a.title)}（Enter で直す・Alt＋↑↓ で並べ替え・Delete で消す）">
      <span class="rs-grip" aria-hidden="true" title="ドラッグで並べ替え">⠿</span>
      <span class="rs-card-no">${i + 1}</span>
      <div class="rs-card-main"><div class="rs-card-title">${esc(a.title)}</div><div class="rs-card-q">${esc(a.question)}</div>
        ${(a.keywords || []).length ? `<div class="rs-card-kw">🔑 ${esc(a.keywords.join("、"))}</div>` : ""}
        ${web ? rsCardWeb(a, i) : ""}</div>
      <span class="rs-card-edit" aria-hidden="true">✎ 直す</span>
      <button class="rs-card-x" type="button" data-remove="${i}" title="この観点を消す" aria-label="観点 ${i + 1} を消す">×</button>
    </li>`)).join("");
  if (pe.editing !== null) {
    const card = $(`#rs-aspects .rs-card[data-i="${pe.editing}"]`);
    const input = card && (card.querySelector(".rs-e-title").value ? card.querySelector(".rs-e-q") : card.querySelector(".rs-e-title"));
    if (input) { input.focus(); input.setSelectionRange(input.value.length, input.value.length); }
  } else if (keepI !== null) {
    const card = $(`#rs-aspects .rs-card[data-i="${keepI}"]`);
    if (card) card.focus();
  }
}

// 比較表: 比べる対象（列）と項目（行）をチップで。時系列: 対象・期間・拾う出来事の種類
function rsChipsHtml(set, names, label, o) {
  const pe = rs.planEdit;
  return `<div class="rs-chips" role="list" aria-label="${esc(label)}">${names.map((name, i) => (pe.chip && pe.chip.set === set && pe.chip.i === i
    ? `<span class="rs-chip editing" role="listitem"><input type="text" class="rs-chip-in" value="${esc(name)}" maxlength="${o.max}" aria-label="${esc(label)} ${i + 1} の名前（Enter で確定・Esc で取り消し）"></span>`
    : `<span class="rs-chip" role="listitem" tabindex="0" data-set="${set}" data-i="${i}" title="押すと直せます"
        aria-label="${esc(label)} ${i + 1}: ${esc(name)}（Enter で直す・Delete で外す・Alt＋←→ で並べ替え）"><span class="rs-chip-t">${esc(name)}</span>
        <button class="rs-chip-x" type="button" tabindex="-1" data-chip-x="${set}:${i}" title="外す" aria-label="${esc(name)} を外す">×</button></span>`)).join("")}
    ${names.length < o.limit ? `<input type="text" class="rs-chip-add" data-add="${set}" placeholder="${esc(o.placeholder)}" maxlength="${o.max * 3}" aria-label="${esc(o.placeholder)}">`
      : `<span class="muted rs-chip-full">${o.limit} つまでです</span>`}</div>`;
}

function rsPicksHtml(set, list, have) {
  const used = new Set(have.map(rsLoose));
  const picks = [...new Set(list)].filter((t) => !used.has(rsLoose(t))).slice(0, 7);
  return picks.length ? `<div class="rs-picks"><span class="muted">候補:</span>${picks.map((t) =>
    `<button class="pick" type="button" data-pick="${set}" data-v="${esc(t)}" title="「${esc(t)}」を足す">＋ ${esc(t)}</button>`).join("")}</div>` : "";
}

function rsPreviewTable(names, items) {     // 計画の画面の、空の表（できあがる表の形）
  if (!names.length || !items.length) return '<p class="hint">対象と項目を入れると、ここに表の形が出ます。</p>';
  return `<div class="rs-ctable-wrap"><table class="rs-ctable preview"><thead><tr><th scope="col">項目</th>${names.map((n) => `<th scope="col">${esc(n)}</th>`).join("")}</tr></thead>
    <tbody>${items.map((it) => `<tr><th scope="row">${esc(it)}</th>${names.map(() => '<td class="rs-ph">資料の値 [出典]</td>').join("")}</tr>`).join("")}</tbody></table></div>`;
}

function rsPreviewTimeline(kinds) {        // 計画の画面の、年表の見本
  const k = kinds.length ? kinds : ["出来事"];
  const y = new Date().getFullYear();
  const rows = [[`${y - 1} 年 4 月`, false, k[0], `${y - 1}年4月`], [`${y - 1} 年 6 月 3 日`, true, k[1 % k.length], "6/3"],
    [`${y} 年 1 月`, false, k[2 % k.length], `令和${y - 2018}年1月`]];
  return `<ol class="rs-tl-rows preview" aria-label="年表の見本">${rows.map(([d, inf, kind, orig]) => `<li class="rs-tl-row">
    <span class="rs-tl-date">${esc(d)}${inf ? ' <span class="rs-inf">推定</span>' : ""}</span>
    <div class="rs-tl-text">（${esc(kind)}の出来事）<span class="rs-ph">[出典]</span><div class="rs-tl-orig muted">資料では「${esc(orig)}」</div></div></li>`).join("")}</ol>`;
}

function rsWebRows(pe, unit) {             // 対象・出来事の種類ごとの「社内だけ／社内＋Web」
  return `<div class="rs-pf-row"><div class="rs-pf-label"><b>Web も調べる${unit}</b><span class="muted">社内の資料を先に使い、外部の事実で補います</span></div>
    <ul class="rs-webrows">${pe.aspects.map((a, i) => `<li><span class="rs-webrow-t">${esc(a.title)}</span>${rsCardWeb(a, i)}</li>`).join("")}</ul></div>`;
}

function rsPeriodOk(v) { return !v.trim() || /\d{4}|令和|平成|昭和/.test(v.normalize("NFKC")); }
function rsPeriodMsg() {
  const pe = rs.planEdit, el = $("#rs-period-msg");
  if (!el || !pe) return;
  const bad = [pe.period.from, pe.period.to].filter((v) => !rsPeriodOk(v));
  el.textContent = bad.length ? `「${clip(bad[0], 20)}」を日付として読めません。年を入れてください（例: 2024 年 4 月・令和 6 年）` : "";
}

function rsFocusKey() {                    // 描き直しても、入力中の欄とカーソルを保つ
  const el = document.activeElement, box = $("#rs-pf");
  if (!el || !box || !box.contains(el)) return null;
  if (el.dataset.add) return { sel: `[data-add="${el.dataset.add}"]`, v: el.value, pos: el.selectionStart };
  if (el.id) return { sel: `#${el.id}`, v: el.value, pos: el.selectionStart };
  if (el.classList.contains("rs-chip")) return { sel: `.rs-chip[data-set="${el.dataset.set}"][data-i="${el.dataset.i}"]` };
  if (el.dataset.webset) return { sel: `[data-webset="${el.dataset.webset}"]` };
  return null;
}
function rsFocusRestore(k) {
  const el = k && $(`#rs-pf ${k.sel}`);
  if (!el) return;
  if (k.v !== undefined) { el.value = k.v; try { el.setSelectionRange(k.pos, k.pos); } catch (e) { /* 選べない欄 */ } }
  el.focus();
}

function renderPlanForm() {
  const r = rs.detail.research, pe = rs.planEdit, box = $("#rs-pf");
  if (!box) return;
  const keep = rsFocusKey();
  const L = rs.limits;
  const web = !!(r.web || {}).enabled;
  const names = pe.aspects.map((a) => a.title);
  if (pe.form === "compare") {
    box.innerHTML = `
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>比べる対象</b><span class="muted">表の列・${L.targets[0]}〜${L.targets[1]} つ</span></div>
        ${rsChipsHtml("targets", names, "比べる対象", { max: 40, limit: L.targets[1], placeholder: "＋ 対象を足す（Enter）" })}</div>
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>比べる項目</b><span class="muted">表の行・${L.items[0]}〜${L.items[1]} つが目安</span></div>
        ${rsChipsHtml("items", pe.items, "比べる項目", { max: 30, limit: L.items[1], placeholder: "＋ 項目を足す（Enter・「、」で区切って複数）" })}
        ${pe.items.length < L.items[1] ? rsPicksHtml("items", rs.genericItems.concat(RS_ITEM_PICKS), pe.items) : ""}</div>
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>できあがる表</b>${infoBtn("pf-table")}${infoBody("pf-table", `マスは資料の値で埋めます。資料に無いマスは「${RS_EMPTY}」、資料によって値が違うマスは「食い違い」と印を付けます。`, "span")}</div>
        ${rsPreviewTable(names, pe.items)}</div>
      ${web && names.length ? rsWebRows(pe, "対象") : ""}`;
  } else {
    box.innerHTML = `
      <div class="rs-pf-row">
        <label class="rs-pf-label" for="rs-tl-subject"><b>年表の対象</b><span class="muted">何の年表か（調べる質問に入ります）</span></label>
        <input type="text" id="rs-tl-subject" class="rs-pf-in" value="${esc(pe.subject)}" maxlength="60" placeholder="${esc(clip(r.theme, 40))}"></div>
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>期間</b><span class="muted">空なら資料にある日付すべて</span></div>
        <div class="rs-period"><input type="text" id="rs-tl-from" class="rs-pf-in" value="${esc(pe.period.from)}" maxlength="30" placeholder="始め（例: 2024 年 4 月）" aria-label="期間の始め">
          <span aria-hidden="true">〜</span>
          <input type="text" id="rs-tl-to" class="rs-pf-in" value="${esc(pe.period.to)}" maxlength="30" placeholder="終わり（例: 2026 年）" aria-label="期間の終わり"></div>
        <div class="warn-text rs-period-msg" id="rs-period-msg" role="status"></div></div>
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>拾う出来事</b><span class="muted">種類ごとに資料を調べます・${L.events[0]}〜${L.events[1]} 種類</span></div>
        ${rsChipsHtml("events", names, "拾う出来事", { max: 40, limit: L.events[1], placeholder: "＋ 出来事の種類を足す（Enter）" })}
        ${names.length < L.events[1] ? rsPicksHtml("events", rs.eventSuggest, names) : ""}</div>
      <div class="rs-pf-row">
        <div class="rs-pf-label"><b>できあがる年表</b>${infoBtn("pf-tl")}${infoBody("pf-tl", "日付の順に並べ、1 年を超えるときは四半期ごとにまとめます。資料での書き方も残します。", "span")}</div>
        ${rsPreviewTimeline(names)}</div>
      ${web && names.length ? rsWebRows(pe, "出来事") : ""}`;
    rsPeriodMsg();
  }
  if (pe.chip) {
    const input = $("#rs-pf .rs-chip-in");
    if (input) { input.focus(); input.select(); }
  } else rsFocusRestore(keep);
}

function rsChipList(set) { return set === "items" ? rs.planEdit.items : rs.planEdit.aspects; }
function rsChipNames(set) { return rsChipList(set).map((x) => (set === "items" ? x : x.title)); }
function rsChipLimit(set) { return (rs.limits[set === "items" ? "items" : set === "targets" ? "targets" : "events"] || [0, 8])[1]; }

function rsChipAdd(set, value, quiet) {    // 足せたら true
  const pe = rs.planEdit;
  const v = String(value || "").replace(/\s+/g, " ").trim().slice(0, set === "items" ? 30 : 40);
  if (!v) return false;
  if (rsChipNames(set).some((x) => rsLoose(x) === rsLoose(v))) { rsPlanNote(`「${v}」はもう入っています`); return false; }
  if (rsChipList(set).length >= rsChipLimit(set)) { rsPlanNote(`${rsChipLimit(set)} つまでです`); return false; }
  if (set === "items") pe.items.push(v);
  else pe.aspects.push({ id: "", title: v, question: "", keywords: [], web: false, web_queries: [] });
  rsPlanNote("");
  if (!quiet) { renderPlanBand(); renderPlanForm(); rsPlanSave(); }
  return true;
}

function rsChipAddMany(set, text) {        // 「価格、納期、保証」のように区切って入れても足せる
  const parts = String(text || "").split(/[、,，\n]+/).map((x) => x.trim()).filter(Boolean);
  let n = 0;
  for (const x of parts) if (rsChipAdd(set, x, true)) n += 1;
  if (n) { renderPlanBand(); renderPlanForm(); rsPlanSave(); }
  return n > 0 || !parts.length;
}

function rsChipEdit(set, i) {
  const pe = rs.planEdit;
  if (pe.chip) rsChipCommit();
  pe.chip = { set, i };
  renderPlanForm();
}

function rsChipCommit(cancel) {
  const pe = rs.planEdit;
  if (!pe || !pe.chip) return;
  const { set, i } = pe.chip;
  const input = $("#rs-pf .rs-chip-in");
  const v = input ? input.value.replace(/\s+/g, " ").trim() : "";
  pe.chip = null;
  const old = rsChipNames(set)[i];
  if (!cancel && v && v !== old) {
    if (rsChipNames(set).some((x, k) => k !== i && rsLoose(x) === rsLoose(v))) rsPlanNote(`「${v}」はもう入っています`);
    else if (set === "items") pe.items[i] = v.slice(0, 30);
    else Object.assign(pe.aspects[i], { title: v.slice(0, 40), keywords: [] });   // 質問は保存のときに作り直す
  }
  renderPlanBand(); renderPlanForm();
  if (!cancel && v && v !== old) rsPlanSave();
  const chip = $(`#rs-pf .rs-chip[data-set="${set}"][data-i="${i}"]`);
  if (chip) chip.focus();
}

function rsChipRemove(set, i) {
  const pe = rs.planEdit;
  const list = rsChipList(set);
  const [x] = list.splice(i, 1);
  if (x === undefined) return;
  renderPlanBand(); renderPlanForm(); rsPlanSave();
  const name = set === "items" ? x : x.title;
  const next = $(`#rs-pf .rs-chip[data-set="${set}"][data-i="${Math.min(i, list.length - 1)}"]`) || $(`#rs-pf [data-add="${set}"]`);
  if (next) next.focus();
  toast(`「${clip(name, 20)}」を外しました`, { label: "元に戻す", ms: 5000, onClick: () => {
    if (rs.planEdit !== pe) return;
    list.splice(Math.min(i, list.length), 0, x);
    renderPlanBand(); renderPlanForm(); rsPlanSave();
  } });
}

function rsChipMove(set, i, j) {
  const list = rsChipList(set);
  if (j < 0 || j >= list.length || i === j) return;
  const [x] = list.splice(i, 1);
  list.splice(j, 0, x);
  renderPlanForm(); rsPlanSave();
  const chip = $(`#rs-pf .rs-chip[data-set="${set}"][data-i="${j}"]`);
  if (chip) chip.focus();
}

function rsPlanSave(now) {                // 直すたびに保存する（画面を移っても直した計画が残る）
  clearTimeout(rs.planTimer);
  const pe = rs.planEdit;
  if (!pe) return Promise.resolve(true);
  const run = async () => {
    const list = pe.aspects.filter((a) => (a.question || a.title) && !a._new);
    const pick = ({ id, title, question, keywords, web, web_queries }) => ({ id, title, question, keywords, web: !!web, web_queries: web_queries || [] });
    const body = {};
    if (list.length) body.aspects = list.map(pick);
    if (pe.form === "compare" && pe.items.length) body.items = pe.items;
    if (pe.form === "timeline") Object.assign(body, { subject: pe.subject.trim(), period: { from: pe.period.from.trim(), to: pe.period.to.trim() } });
    if (pe.form === "compare" && body.aspects) body.aspects.forEach((a) => { delete a.question; });   // 質問は対象と項目から作る
    if (!Object.keys(body).length) return false;
    const out = await api(`/api/research/${pe.id}/plan`, body);
    if (out.error) { $("#rs-plan-msg").textContent = `❌ ${out.error}`; return false; }
    $("#rs-plan-msg").textContent = "";
    const r = rs.detail.research;
    const before = JSON.stringify([list.map((a) => a.web_queries || []), r.guard || {}]);
    const got = out.research.plan.aspects || [];
    if (pe.form === "overview") got.forEach((a, k) => { if (list[k]) { list[k].id = a.id; list[k].web_queries = a.web_queries || []; } });
    else {                                  // 比較表・時系列: 名前で合わせる（重なった名前はサーバーで 1 つにする）
      const byName = Object.fromEntries(got.map((a) => [rsLoose(a.title), a]));
      list.forEach((a) => { const g = byName[rsLoose(a.title)]; if (g) Object.assign(a, { id: g.id, question: g.question, keywords: g.keywords || [], web_queries: g.web_queries || [] }); });
    }
    r.plan = out.research.plan;
    Object.assign(r, { guard: out.research.guard || {}, budget: out.research.budget, needed: out.research.needed });
    if (rs.planEdit === pe && pe.editing === null && !pe.chip && before !== JSON.stringify([list.map((a) => a.web_queries || []), r.guard])) {
      renderPlanCards(); renderPlanBand();
    } else rsLoadReuse();
    renderResearchHead();
    return true;
  };
  if (now) return run();
  rs.planTimer = setTimeout(run, 400);
  return Promise.resolve(true);
}

function rsPlanCommit() {
  const pe = rs.planEdit;
  if (!pe || pe.editing === null) return;
  const i = pe.editing;
  const card = $(`#rs-aspects .rs-card[data-i="${i}"]`);
  const a = pe.aspects[i];
  pe.editing = null;
  if (card && a) {
    const title = card.querySelector(".rs-e-title").value.trim();
    const question = card.querySelector(".rs-e-q").value.trim();
    const keywords = card.querySelector(".rs-e-kw").value.split(/[、,，\n]+/).map((x) => x.trim()).filter(Boolean);   // 「SkyEdge S-2」を分けない
    const webOn = card.querySelector(".rs-e-webon");
    const wq = card.querySelector(".rs-e-wq");
    if (!title && !question) { if (a._new) pe.aspects.splice(i, 1); }
    else {
      Object.assign(a, { title: title || question.slice(0, 20), question: question || title, keywords });
      if (webOn) a.web = webOn.checked;
      if (wq) {
        const qs = wq.value.split("\n").map((x) => x.replace(/\s+/g, " ").trim()).filter(Boolean).slice(0, 3);
        a.web_queries = qs;                    // 空にしたら、保存のときに見出しと質問から作る
      }
      delete a._new;
    }
  }
  renderPlanBand(); renderPlanCards(); rsPlanSave();
  const next = $(`#rs-aspects .rs-card[data-i="${i}"]`);
  if (next) next.focus();
}

function rsPlanCancel() {
  const pe = rs.planEdit;
  if (!pe || pe.editing === null) return;
  const i = pe.editing;
  if (pe.aspects[i] && pe.aspects[i]._new) pe.aspects.splice(i, 1);
  pe.editing = null;
  renderPlanBand(); renderPlanCards();
  const card = $(`#rs-aspects .rs-card[data-i="${Math.min(i, pe.aspects.length - 1)}"]`);
  if (card) card.focus();
}

function rsPlanEdit(i) {
  const pe = rs.planEdit;
  if (pe.editing !== null && pe.editing !== i) rsPlanCommit();
  pe.editing = i;
  renderPlanCards();
}

function rsPlanMove(i, j) {
  const pe = rs.planEdit;
  if (j < 0 || j >= pe.aspects.length || i === j) return;
  const [a] = pe.aspects.splice(i, 1);
  pe.aspects.splice(j, 0, a);
  renderPlanCards(); rsPlanSave();
  const card = $(`#rs-aspects .rs-card[data-i="${j}"]`);
  if (card) card.focus();
}

function rsPlanRemove(i) {
  const pe = rs.planEdit;
  const [a] = pe.aspects.splice(i, 1);
  if (!a) return;
  renderPlanBand(); renderPlanCards(); rsPlanSave();
  toast(`観点「${clip(a.title, 20)}」を消しました`, { label: "元に戻す", ms: 5000, onClick: () => {
    if (rs.planEdit !== pe) return;
    pe.aspects.splice(Math.min(i, pe.aspects.length), 0, a);
    renderPlanBand(); renderPlanCards(); rsPlanSave();
  } });
}

function rsPlanAdd(title) {
  const pe = rs.planEdit;
  const theme = clip(rs.detail.research.theme.replace(/\s+/g, " "), 30);
  const s = RS_SUGGEST.find(([t]) => t === title);
  if (s) {
    pe.aspects.push({ id: "", title: s[0], question: s[1].replace("{t}", theme), keywords: [] });
    renderPlanBand(); renderPlanCards(); rsPlanSave();
    const card = $(`#rs-aspects .rs-card[data-i="${pe.aspects.length - 1}"]`);
    if (card) { card.classList.add("flash"); card.scrollIntoView({ block: "nearest" }); }
    return;
  }
  if (pe.editing !== null) rsPlanCommit();
  pe.aspects.push({ id: "", title: "", question: "", keywords: [], _new: true });
  pe.editing = pe.aspects.length - 1;
  renderPlanBand(); renderPlanCards();
}

async function rsAllowTerm(term) {        // 計画の画面から「この語は社外に出してよい」
  if (!confirm(`「${term}」を、社外に出してよい語にしますか？\nこの語を含む検索語を Web へ送るようになります（設定 › 外部の事実（Web）で外せます）。`)) return;
  const out = await api("/api/config", { research: { web: { allow_term: term } } });
  if (out.error) { toast(out.error); return; }
  const r = rs.detail.research;
  const d = await api(`/api/research/${r.id}`);
  if (d.error || rs.detail.research !== r) return;
  r.guard = d.research.guard || {};
  renderPlanCards(); renderPlanBand();
  toast(`「${clip(term, 20)}」を出してよい語にしました`);
}

async function startResearch() {
  const pe = rs.planEdit;
  if (pe && pe.editing !== null) rsPlanCommit();
  if (pe && pe.chip) rsChipCommit();
  if (pe) $$("#rs-pf .rs-chip-add").forEach((el) => { if (el.value.trim() && rsChipAddMany(el.dataset.add, el.value)) el.value = ""; });
  const why = pe ? rsPlanProblem(pe) : "";
  if (why) {
    rsPlanNote(why);
    const set = pe.form === "compare" ? (pe.aspects.length < rs.limits.targets[0] ? "targets" : "items") : "events";
    const input = $(`#rs-pf [data-add="${set}"]`);
    if (input) input.focus();
    return;
  }
  const r = rs.detail.research;
  $("#rs-start").disabled = true;
  if (!(await rsPlanSave(true))) { $("#rs-start").disabled = false; return; }
  const blocked = (r.web || {}).enabled ? (pe ? pe.aspects : []).filter((a) => a.web).flatMap((a) => (a.web_queries || []).filter((q) => rsBlockedOf(q).length)) : [];
  if (blocked.length && !confirm(`送らない検索語が ${blocked.length} 個あります（社外秘の文書にしか出てこない語を含む）。\nこの検索語は送らずに始めますか？`)) {
    $("#rs-start").disabled = false; return;
  }
  const started = await api(`/api/research/${r.id}/start`, {});
  if (started.error) { $("#rs-plan-msg").textContent = `❌ ${started.error}`; $("#rs-start").disabled = false; return; }
  rsAskNotify();
  rs.watch.add(r.id); rsSave();
  rs.planEdit = null;
  await openResearch(r.id);
  loadResearch(true);
}

// ---- 進み具合: 「3/6 観点・残り約 N 分」。観点ごとの事実はたたむ。執筆中は書き上がった節を読める
function rsRemaining(r) {
  const n = (r.plan.aspects || []).filter((a) => !a.skip).length;
  const left = Math.min(r.budget, r.needed || rsCalls(r.depth, n, 0, rsForm(r))) - r.calls;
  const min = Math.round(rsMinutes(r, left));
  return left <= 0 ? "まもなく終わります" : min < 1 ? "残り 1 分足らず" : `残り約 ${min} 分`;
}

function rsFactKey(f) { return f.origin === "web" ? `web:${f.doc_id}` : f.chunk_id; }

function rsDateLabel(d) {                 // research_forms.date_label と同じ
  return d.prec === "day" ? `${d.y} 年 ${d.m} 月 ${d.d} 日` : d.prec === "month" ? `${d.y} 年 ${d.m} 月` : `${d.y} 年`;
}

function rsFactItems(list, title, acts) {
  const srcOf = Object.fromEntries(((rs.detail.research.sources) || []).map((s) => [s.key || s.chunk_id, s.ref]));
  return `<ul class="rs-facts">${list.map((f) => {
    const ref = srcOf[rsFactKey(f)];
    const web = f.origin === "web";
    const d = (f.data || {}).date;
    const tag = d && d.y ? `<span class="rs-f-tag" title="資料から読んだ日付">${esc(rsDateLabel(d))}${d.inferred ? " 推定" : ""}</span> `
      : (f.data || {}).item ? `<span class="rs-f-tag" title="比べる項目">${esc(f.data.item)}</span> ` : "";
    const marks = (f.new ? `<span class="rs-f-new" title="第 ${f.version} 版の更新で見つけた事実">🆕 第 ${f.version} 版</span> ` : "")
      + (f.excluded ? '<span class="rs-f-gone" title="元の文書が範囲から無くなったため、節から外した事実">外した</span> '
        : f.gone ? '<span class="rs-f-gone" title="元の文書が範囲から無くなりました（削除・移動）。報告書の「前回からの変わった点」で節から外せます">元の文書が無い</span> ' : "")
      + (f.superseded ? '<span class="rs-f-sup" title="同じフォルダ・同じ名前の新しい文書が増えました。新しい版の内容も確かめてください">新しい版あり</span> ' : "")
      + rsLedgerTag(f) + rsNearTag(f) + rsReuseTag(f);
    const chk = acts ? rsCheckMarks(f, true) : "";
    return `<li class="${web ? "web" : ""} ${f.excluded ? "excluded" : ""} ${f.wrong ? "wrong" : ""}">${title ? `<span class="rs-f-aspect">${esc(title[f.group || f.aspect] || "")}</span> ` : ""}${web ? '<span class="rs-f-web" title="外部の事実（Web のページ・渡した資料）">🌐 外部</span> ' : ""}${marks}${tag}${esc(f.claim)}
    <div class="muted">「${esc(clip(f.quote, 120))}」— ${esc(web ? `${f.doc_title}${f.site ? `（${f.site}）` : ""}` : factPlace(f))}${ref ? ` <span class="cite${ref[0] === "W" ? " web" : ""}" data-ref="${esc(ref)}" tabindex="0">${esc(ref)}</span>` : ""}</div>${chk ? `<div class="rs-f-chks">${chk}</div>` : ""}</li>`;
  }).join("")}</ul>`;
}

function renderResearchProgress() {
  const { research: r, facts, log } = rs.detail;
  const aspects = r.plan.aspects || [];
  const kept = facts.filter((f) => f.verified);
  const dropped = facts.length - kept.length;
  const done = aspects.filter((a) => ["done", "skipped"].includes(a.status)).length;
  const drafts = (r.body || {}).draft ? r.body.sections || [] : [];
  const writing = r.status === "running" && (drafts.length || (aspects.length && done === aspects.length));
  const form = rsForm(r);
  const unit = form === "timeline" ? "種類" : rsUnit(r);
  const head = r.status === "queued" ? `順番待ち${r.queue_position ? `（${r.queue_position} 番目）` : ""}。前の調査が終わると始まります`
    : writing ? `報告書を書いています（${form === "overview" ? `${drafts.length}/${aspects.length}` : drafts.length} 節）` : `${done}/${aspects.length} ${unit}`;
  const ask = rsNotifyReady() && Notification.permission === "default"
    ? ' <button class="link-btn" type="button" id="rs-allow-notify">ブラウザの通知も受け取る</button>' : "";
  const paused = r.status === "paused";
  const tlog = r.status === "running" ? [...log].reverse().find((x) => x.stage === "時間") : null;   // 時間の上限（v0.27.0）
  const lanes = r.status === "running" ? [...log].reverse().find((x) => x.stage === "同時に読む") : null;
  $("#rs-body").innerHTML = `${paused ? rsPauseCard(r) : `
    <div class="rs-progress">
      <div class="rs-big">${esc(head)}${r.status === "running" ? `<span class="rs-remain">・${esc(rsRemaining(r))}</span>` : ""}</div>
      <div class="rs-bar" title="${Math.round((r.progress || 0) * 100)}%"><span style="width:${Math.round((r.progress || 0) * 100)}%"></span></div>
      ${tlog ? `<div class="rs-limit-run">⏱ ${esc(tlog.text)}</div>` : ""}${lanes ? `<div class="rs-limit-run">⇉ ${esc(lanes.text)}</div>` : ""}
      <div class="rs-keep">ほかの画面へ移っても調査は続きます。終わったらお知らせします。${ask}</div>
      <div class="row wrap gap-s"><button class="btn danger" id="rs-stop" type="button">中止（集めた事実で報告書を作る）</button>
        <span class="muted">事実 ${kept.length} 件${dropped ? `（引用を本文で確かめられず捨てた ${dropped} 件）` : ""}・LLM ${r.calls}/${r.budget} 回</span></div>
    </div>`}
    <div class="rs-asps">${aspects.map((a, i) => {
      const fs = kept.filter((f) => (f.group || f.aspect) === a.id);
      const st0 = a.skip && a.status !== "skipped" ? "skip" : a.status || "waiting";
      const st = st0 === "done" && a.timeup ? "timeup" : st0;
      const nWeb = fs.filter((f) => f.origin === "web").length;
      const label = { timeup: `時間の上限で読みきれなかった${fs.length ? `・事実 ${fs.length} 件` : ""}`, running: "調べています", skip: "飛ばす予定", skipped: "飛ばした", done: `事実 ${fs.length} 件${nWeb ? `（外部 ${nWeb}）` : ""}`, stopped: "中止", waiting: "待ち",
        paused: `止まった・事実 ${fs.length} 件${a.unread ? `・読めなかった段落 ${a.unread}` : ""}` }[st] || st;
      const webLine = a.web && (r.web || {}).enabled ? `<div class="rs-asp-web muted">🌐 社内＋Web${a.web_pages != null ? `・ページ ${a.web_pages} 件` : ""}${a.web_facts != null ? `・外部の事実 ${a.web_facts} 件` : ""}${a.web_note ? `・${esc(a.web_note)}` : ""}</div>` : "";
      const canSkip = !paused && !a.skip && !a.timeup && ["waiting", "running"].includes(a.status || "waiting");
      return `<details class="rs-asp as-${esc(st)}" data-aid="${esc(a.id)}" ${rs.openAspects.has(a.id) ? "open" : ""}>
        <summary><span class="rs-asp-ic" aria-hidden="true">${RS_ASPECT_ICON[st] || "⏳"}</span><span class="rs-asp-no">${i + 1}</span>
          <span class="rs-asp-t">${esc(a.title)}${a.web && (r.web || {}).enabled ? ' <span class="rs-asp-wb" title="社内＋Web">🌐</span>' : ""}</span><span class="muted rs-asp-st">${esc(label)}${a.cut ? "・上限のため段落を減らした" : ""}${st === "running" && fs.length ? `・事実 ${fs.length} 件` : ""}</span>${a.reused ? `<span class="rs-reused" title="同じ問い・同じ形・同じ LLM で前に読んだ段落は、LLM で読み直さずに前の読みを使いました（引用は今の本文で確かめ直しています）">♻ 前に読んだ ${a.reused} 件${a.reused_calls ? `・LLM ${a.reused_calls} 回分` : ""}</span>` : ""}
          ${canSkip ? `<button class="btn small" data-skip="${esc(a.id)}" type="button" title="この${esc(unit)}は調べずに次へ進みます">飛ばす</button>` : ""}</summary>
        <div class="rs-asp-q muted">${esc(a.question)}</div>${webLine}
        ${fs.length ? rsFactItems(fs) : '<p class="hint">まだ事実はありません。</p>'}
      </details>`;
    }).join("")}</div>
    ${drafts.length ? `<h3 class="rs-sub">書き上がった節（下書き。出典の番号は仕上げで振り直します）</h3>
      <div class="answer rs-report rs-draft">${drafts.map((x) => `<h3>${esc(x.heading)}</h3>${rsRender(x.text.replace(/\s?\[[SW]\d+\]/g, ""))}`).join("")}</div>` : ""}
    <details class="rs-more"><summary>経過</summary><div class="rd-log"><table class="log-table">${log.slice(-30).reverse().map((x) => `<tr><td class="nowrap">${esc(fmtDate(x.at).slice(11))}</td>
      <td class="nowrap">${esc(x.stage)}</td><td class="reason">${esc(x.text)}</td></tr>`).join("")}</table></div></details>`;
  bindMessageEvents($("#rs-body"));
}

// ---- 止まった調査（v0.24.0）: LLM の失敗が続いたら止めて、理由・直し方・［続きから］［ここまでで書く］［やめる］を出す
function rsPauseCard(r) {
  const p = r.pause || {};
  const plan = p.stage === "plan";
  const job = r.job && r.job.label ? r.job : null;
  const facts = p.facts ?? 0;
  const unit = rsForm(r) === "timeline" ? "種類" : rsUnit(r);
  const where = plan ? "計画を作る前" : job ? `${job.label}の途中・報告書は第 ${r.version || 1} 版のまま` : `事実 ${facts} 件を集めたところ`;
  const canFinish = plan || job || facts > 0;
  const set = RS_PAUSE_SET[p.setting] || RS_PAUSE_SET.llm;
  const n = p.count || 0;
  const head = plan ? "計画を作る LLM の呼び出しが失敗しました" : `LLM の失敗が ${n} 回続いたので、止めました`;
  const hint = plan ? `［続きから］は計画を作り直します（LLM 1 回）。［決まった${esc(unit)}で計画する］は LLM を使わずに${esc(unit)}を決め、計画の確認から始めます。`
    : `［続きから］は読めなかった段落から読みます（読めた段落と集めた事実はそのまま）。止まる原因になった失敗 ${n} 回の分は、LLM の回数の上限に足します。`
      + (job ? "［ここまでで書く］は、集めた事実でその節を書き直します。" : "［ここまでで書く］は残りを読まずに、集めた事実で報告書を書きます。");
  return `<div class="rs-pause" id="rs-pause" role="alert">
    <div class="rs-pause-h"><b>⏸️ 止まりました（${esc(where)}）</b><span class="muted">${esc(head)}</span></div>
    <div class="rs-pause-why"><span class="rs-pause-k">理由</span><span>${esc(p.reason || "LLM が答えられませんでした")}</span></div>
    <div class="rs-pause-fix"><span class="rs-pause-k">直し方</span><span>${esc(p.fix || "LLM の設定を確かめてください")}
      <button class="link-btn" type="button" data-pause-set="${esc(p.setting || "llm")}">⚙ ${esc(set[1])}</button></span></div>
    <div class="row wrap gap-s">
      <button class="btn primary" type="button" data-pause="continue" title="直してから押します">続きから</button>
      <button class="btn" type="button" data-pause="finish" ${canFinish ? "" : 'disabled title="まだ事実がありません。直してから［続きから］で読むか、［やめる］で終えてください"'}>${plan ? `決まった${esc(unit)}で計画する` : "ここまでで書く"}</button>
      ${job ? "" : '<button class="btn danger" type="button" data-pause="stop" title="報告書を作らずに終えます（集めた事実は残ります）">やめる</button>'}
      <span class="muted">LLM ${r.calls}/${r.budget} 回</span>
    </div>
    <div class="hint">${hint}</div>
  </div>`;
}

function renderPausedPlan() {
  const { research: r, log } = rs.detail;
  $("#rs-body").innerHTML = `${rsPauseCard(r)}
    <details class="rs-more"><summary>経過</summary><div class="rd-log"><table class="log-table">${log.slice(-30).reverse().map((x) => `<tr><td class="nowrap">${esc(fmtDate(x.at).slice(11))}</td>
      <td class="nowrap">${esc(x.stage)}</td><td class="reason">${esc(x.text)}</td></tr>`).join("")}</table></div></details>`;
}

function rsOpenPauseSetting(setting, profile) {     // 直し方の欄へ: 設定を開き、詳細設定を開いて、その欄に印を付ける
  const name = profile === "cloud" ? "cloud" : "local";
  const f = (RS_PAUSE_SET[setting] || RS_PAUSE_SET.llm)[0];
  const id = setting === "research.batch" ? "rc-batch" : `pf-${name}-${f}`;
  showTab("settings");
  let tries = 0;
  const go = () => {                    // 設定は読み込んでから欄を作るので、できるまで待つ
    const el = $(`#${id}`);
    if (!el) { if (++tries < 40) setTimeout(go, 100); return; }
    const adv = el.closest("details");
    if (adv) adv.open = true;
    el.scrollIntoView({ block: "center", behavior: "smooth" });
    el.classList.remove("rs-field-flash"); void el.offsetWidth; el.classList.add("rs-field-flash");
    setTimeout(() => el.classList.remove("rs-field-flash"), 2600);
    try { el.focus({ preventScroll: true }); } catch (e) { /* 古いブラウザ */ }
  };
  setTimeout(go, 80);
}

async function rsPauseAction(r, act, btn) {
  if (act === "stop" && !confirm("止まった調査を、報告書を作らずに終えますか？（集めた事実は残ります）")) return;
  if (btn) btn.disabled = true;
  const out = await api(`/api/research/${r.id}/${act}`, {});
  if (out.error) { toast(out.error); if (btn) btn.disabled = false; return; }
  if (act !== "stop") { rs.watch.add(r.id); rsSave(); }
  toast(act === "continue" ? ((r.pause || {}).stage === "plan" ? "計画を作り直します" : "続きから調べます（読めた段落は読み直しません）")
    : act === "finish" ? ((r.pause || {}).stage === "plan" ? "決まった観点で計画しました。計画を確かめてから始めてください" : "集めた事実で書きます")
    : "報告書を作らずに終えました");
  await openResearch(r.id, true);
  loadResearch(true);
}

// ---- 報告書: 目次（読んでいる節を示す）・報告書／事実／出典の切り替え・節ごとに直す／書き直す／写す・Word で書き出す
function rsRender(text) {
  return renderMd(text || "").replace(/〔出典なし〕/g,
    '<span class="nosrc" title="この文には出典の番号がありません。資料で確かめてください">出典なし</span>')
    .replace(/〔食い違い〕/g, '<span class="conflict" title="資料によって値や日付が食い違います。両方の出典を確かめてください">食い違い</span>')
    .replace(/（推定）/g, ' <span class="rs-inf" title="年が書かれていないため、文書の日付から年を補いました">推定</span>')
    .replace(/資料に記載なし/g, '<span class="rs-empty">資料に記載なし</span>');
}

// 比較表: 節の本文（Markdown の表。人が手直しした表も）を読み、列の頭を固定した横に流せる表にする
function rsParseTable(text) {
  const rows = [];
  for (const line of String(text || "").split("\n")) {
    const t = line.trim();
    if (!t.startsWith("|")) { if (rows.length) break; continue; }
    const cells = t.replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    if (cells.some(Boolean) && cells.every((c) => !c || /^:?-{2,}:?$/.test(c))) continue;
    rows.push(cells);
  }
  return rows;
}

function rsInline(text) { return rsRender(text).replace(/^<p>([\s\S]*)<\/p>$/, "$1"); }

function rsTableRows(text) {              // 行ごとに: 食い違い・空のマス・対象の間で値が違うか
  const [head, ...body] = rsParseTable(text);
  return { head: head || [], rows: body.map((cells) => {
    const vals = cells.slice(1);
    const empty = vals.map((c) => !c || c === RS_EMPTY);
    const conflict = vals.map((c) => c.includes("〔食い違い〕"));
    const keys = new Set(vals.filter((c, i) => !empty[i]).flatMap((c) => c.replace("〔食い違い〕", "").split(/\s*／\s*/)
      .map((v) => rsValueKey(v.replace(/\[[SW]\d+\]/g, ""))).filter(Boolean)));
    return { cells, empty, conflict, diff: conflict.some(Boolean) || keys.size > 1 };
  }) };
}

function rsTableHtml(text, tools) {
  const t = rsTableRows(text);
  if (t.head.length < 2 || !t.rows.length) return `<div class="answer rs-sec-body">${rsRender(text)}</div>`;
  const r = rs.detail.research;
  const idOf = Object.fromEntries((r.plan.aspects || []).map((a) => [rsLoose(a.title), a.id]));
  const busy = RS_ACTIVE.includes(r.status);
  const all = t.rows.map((x, ri) => ({ ...x, ri }));
  const rows = tools && rs.diffOnly ? all.filter((x) => x.diff) : all;
  return `<div class="rs-ctable-wrap" tabindex="0" aria-label="比較表（横に送れます）"><table class="rs-ctable">
    <thead><tr>${t.head.map((h, i) => `<th scope="col">${rsInline(h)}${tools && i && idOf[rsLoose(h)] && !busy
      ? ` <button class="rs-th-re" type="button" data-rerun="${esc(idOf[rsLoose(h)])}" title="「${esc(h)}」を調べ直す" aria-label="「${esc(h)}」を調べ直す">↻</button>` : ""}</th>`).join("")}</tr></thead>
    <tbody>${rows.map((x) => `<tr class="${x.diff ? "diff" : ""}"><th scope="row">${rsInline(x.cells[0] || "")}</th>${t.head.slice(1).map((_, i) =>
      `<td class="${x.conflict[i] ? "c-conflict" : ""} ${x.empty[i] ? "c-empty" : ""}"${x.empty[i] ? "" : ` data-cell="${x.ri},${i + 1}" title="押すと、このマスの根拠をたどれます"`}>${rsInline(x.cells[i + 1] || RS_EMPTY)}</td>`).join("")}</tr>`).join("")
      || `<tr><td colspan="${t.head.length}" class="muted">値の違う行はありません。</td></tr>`}</tbody></table></div>`;
}

// 時系列: 時期の節の出来事（日付・推定・食い違い・資料での書き方）
function rsTlRow(x) {
  const refs = (x.refs || []).map((ref) => `<span class="cite${ref[0] === "W" ? " web" : ""}" data-ref="${esc(ref)}" tabindex="0">${esc(ref)}</span>`).join("");
  const orig = (x.orig || []).filter(Boolean);
  return `<li class="rs-tl-row ${x.conflict ? "conflict" : ""}">
    <span class="rs-tl-date">${esc(x.date)}${x.inferred ? ' <span class="rs-inf" title="年が書かれていないため、文書の日付から年を補いました">推定</span>' : ""}</span>
    <div class="rs-tl-text">${x.conflict ? '<span class="conflict" title="資料によって日付が食い違います。両方の出典を確かめてください">食い違い</span> ' : ""}${esc(x.text)} ${refs}
      ${orig.length ? `<div class="rs-tl-orig muted">資料では「${orig.map(esc).join("」「")}」</div>` : ""}
      ${x.conflict && (x.conflict_with || []).length ? `<div class="rs-tl-cw">ほかの資料では ${x.conflict_with.map(esc).join("・")}</div>` : ""}</div></li>`;
}

// 調べ直し・追調査: 割り当てる回数の目安（research.job_allot と同じ式）
function rsJobCalls(r, ids, kind) {
  const d = rs.depths.find((x) => x.id === r.depth) || {};
  const webOn = !!(r.web || {}).enabled;
  const ext = (a) => (webOn && a.web) || rsHasMaterials(r);
  const as = (r.plan.aspects || []).filter((a) => ids.includes(a.id));
  let per = 0;
  for (const a of as) per += (kind === "item" ? 1 + (d.followups || 0) : r.aspect_calls || 2) + (ext(a) ? (r.web || {}).web_calls || 0 : 0);
  const nActive = (r.plan.aspects || []).filter((a) => !a.skip).length;
  return per + (rsForm(r) === "timeline" ? 6 : (kind === "item" ? nActive : ids.length) + 1);
}

function rsCallsText(r, calls) { return `LLM 最大 ${calls} 回・約 ${Math.max(1, Math.round(rsMinutes(r, calls)))} 分`; }

async function rsRerun(aid) {
  const r = rs.detail.research;
  const a = (r.plan.aspects || []).find((x) => x.id === aid);
  if (!a) return;
  const sec = rsSection(aid);
  const what = rsForm(r) === "timeline" ? "この種類の出来事を集め直し、年表と、出来事の変わった時期の節を組み直します"
    : rsForm(r) === "compare" ? "この対象の値を集め直し、表とこの対象の節・違いの要旨を書き直します" : "この観点の事実を集め直し、この節と要旨を書き直します";
  const lost = sec && (sec.edited || sec.rewritten) ? '<p class="warn-text">※ この節の手直し・書き直しは、新しい文に入れ替わります。</p>' : "";
  const ask = await rsRerunAsk(a, `<p>${esc(what)}（ほかの節と事実はそのまま。手直しした要旨は残します）。</p>
    <p class="muted">${esc(rsCallsText(r, rsJobCalls(r, [aid], "rerun")))}（前に読んだ段落を使えば、そのぶん少なくなります）</p>${lost}`);
  if (!ask) return;
  const out = await api(`/api/research/${r.id}/aspects/${encodeURIComponent(aid)}/rerun`, ask.reread ? { reread: true } : {});
  if (out.error) { toast(out.error); return; }
  rs.watch.add(r.id); rsSave();
  toast(`「${clip(a.title, 20)}」を調べ直しています。報告書はそのまま読めます`);
  await openResearch(r.id, true);
  loadResearch(true);
}

// 調べ直しの確かめ（v0.26.0）: confirm() の代わりに「前に読んだ段落も読み直す」を選べるダイアログ。やめたら null
function rsRerunAsk(a, html) {
  return new Promise((resolve) => {
    const m = $("#rr-modal"), back = document.activeElement;
    $("#rr-title").textContent = `「${clip(a.title, 30)}」を調べ直しますか？`;
    $("#rr-body").innerHTML = html;
    $("#rr-reread").checked = false;
    m.classList.remove("hidden");
    const done = (val) => {
      m.classList.add("hidden");
      $("#rr-ok").onclick = $("#rr-cancel").onclick = m.onkeydown = null;
      if (back && back.focus) back.focus();
      resolve(val);
    };
    $("#rr-ok").onclick = () => done({ reread: $("#rr-reread").checked });
    $("#rr-cancel").onclick = () => done(null);
    m.onkeydown = (ev) => { if (ev.key === "Escape") { ev.preventDefault(); done(null); } };
    setTimeout(() => $("#rr-ok").focus(), 0);
  });
}

function renderJobBand() {                // 調べ直し・追調査の帯（何を・どこまで・残り・中止）
  const el = $("#rs-job");
  if (!el) return;
  const r = rs.detail.research, job = rsJob(r);
  el.classList.toggle("hidden", !job);
  if (!job) { el.innerHTML = ""; return; }
  const ids = new Set(job.aspects || []);
  const as = (r.plan.aspects || []).filter((a) => ids.has(a.id));
  const done = as.filter((a) => ["done", "skipped"].includes(a.status)).length;
  const used = Math.max(0, r.calls - (job.base || 0));
  const left = (job.allot || 0) - used;
  const min = Math.round(rsMinutes(r, left));
  const upd = job.kind === "update";
  const st = r.status === "queued" ? `順番待ち${r.queue_position ? `（${r.queue_position} 番目）` : ""}`
    : done < as.length ? `${upd ? `新しい文書 ${(job.new || []).length} 件を ` : ""}${done}/${as.length} ${rsForm(r) === "timeline" ? "種類" : rsUnit(r)}で調べています` : "節を書き直しています";
  const remain = r.status !== "running" ? "" : left <= 0 ? "・まもなく終わります" : min < 1 ? "・残り 1 分足らず" : `・残り約 ${min} 分`;
  const what = job.kind === "item" ? "表・各対象の節" : rsForm(r) === "timeline" ? "年表・出来事の変わった時期の節" : rsForm(r) === "compare" ? "表・この対象の節" : "この節";
  const after = upd ? `終わると第 ${job.to} 版になり、新しい事実の入る節と要旨が入れ替わります（人が直した節はそのまま。第 ${job.from} 版は残ります）。中止すると第 ${job.from} 版のままです。`
    : `終わると、${what}・要旨が入れ替わります（人が手直しした要旨はそのまま）。`;
  el.innerHTML = `<div class="rs-job-main"><div><b>↻ ${esc(job.label)}</b> <span class="muted">${esc(st + remain)}・LLM ${used}/${job.allot} 回</span></div>
      <div class="rs-bar" title="${Math.round((r.progress || 0) * 100)}%"><span style="width:${Math.round((r.progress || 0) * 100)}%"></span></div>
      <div class="muted">いまの報告書はそのまま読めます。${after}</div></div>
    <button class="btn small danger" type="button" id="rs-job-stop">${r.status === "queued" ? "取りやめる" : "中止"}</button>`;
}

// 追調査: 終わった調査に観点（比較表は対象か項目・時系列は出来事の種類）を足して、その分だけ調べる
const RS_ADD_TEXT = {
  aspect: ["観点を足して追調査", "足す観点の見出し（例: 費用）"], target: ["対象（表の列）を足す", "足す対象の名前（例: 他社の製品名）"],
  item: ["項目（表の行）を足す", "足す項目（例: 価格）"], event: ["出来事の種類を足す", "足す出来事の種類（例: 契約・提携）"] };

function rsAddFull(r, kind) {
  const L = rs.limits, as = r.plan.aspects || [];
  if (kind === "target" && as.filter((a) => !a.skip).length >= L.targets[1]) return `比べる対象は ${L.targets[1]} つまでです`;
  if (kind === "item" && (r.plan.items || []).length >= L.items[1]) return `比べる項目は ${L.items[1]} つまでです`;
  if (kind === "event" && as.length >= L.events[1]) return `拾う出来事の種類は ${L.events[1]} つまでです`;
  if (kind === "aspect" && as.length >= 12) return "観点は 12 個までです";
  return "";
}

function rsAddEst(r, a) {
  if (a.kind === "item") return rsCallsText(r, rsJobCalls(r, (r.plan.aspects || []).filter((x) => !x.skip).map((x) => x.id), "item"));
  const fake = { id: "_new", web: a.web, skip: false };
  return rsCallsText(r, rsJobCalls({ ...r, plan: { ...r.plan, aspects: (r.plan.aspects || []).concat([fake]) } }, ["_new"], "add"));
}

function renderAddPanel() {
  const el = $("#rs-addpanel");
  if (!el) return;
  const r = rs.detail.research, a = rs.add;
  const open = $("#rs-add-open");
  if (open) open.setAttribute("aria-expanded", String(!!a));
  el.classList.toggle("hidden", !a);
  if (!a) { el.innerHTML = ""; return; }
  const form = rsForm(r);
  const web = !!(r.web || {}).enabled;
  const [head, ph] = RS_ADD_TEXT[a.kind];
  const full = rsAddFull(r, a.kind);
  const names = (r.plan.aspects || []).map((x) => x.title);
  const picks = a.kind === "item" ? rsPicksHtml("add", rs.genericItems.concat(RS_ITEM_PICKS), r.plan.items || [])
    : a.kind === "event" ? rsPicksHtml("add", rs.eventSuggest, names)
      : a.kind === "aspect" ? rsPicksHtml("add", RS_SUGGEST.map(([t]) => t), names) : "";
  const seg = form === "compare" ? `<span class="seg-btns" role="radiogroup" aria-label="足すもの">${["target", "item"].map((k) =>
    `<button type="button" role="radio" aria-checked="${a.kind === k}" class="seg ${a.kind === k ? "on" : ""}" data-addkind="${k}">${k === "target" ? "対象（列）" : "項目（行）"}</button>`).join("")}</span>` : "";
  const note = a.kind === "item" ? "すべての対象で、この項目だけを調べます。表と各対象の節・違いの要旨を書き直します。"
    : a.kind === "target" ? "この対象だけを調べ、表に列を足します。" : a.kind === "event" ? "この種類の出来事だけを集め、年表に足します。"
      : "この観点だけを調べ、報告書に節を足します。";
  el.innerHTML = `<div class="rs-addbox">
    <div class="rs-add-head"><b>＋ ${esc(head)}</b>${seg}</div>
    <div class="rs-add-row"><input type="text" id="rs-add-title" value="${esc(a.title)}" maxlength="40" placeholder="${esc(ph)}" aria-label="${esc(ph)}">
      ${a.kind === "aspect" ? `<input type="text" id="rs-add-q" value="${esc(a.question || "")}" maxlength="300" placeholder="答えを探す質問（任意。空なら見出しから作ります）" aria-label="答えを探す質問">` : ""}</div>
    ${picks}
    ${web && a.kind !== "item" ? `<label class="check"><input type="checkbox" id="rs-add-web" ${a.web ? "checked" : ""}> 🌐 社内＋Web（Web も検索する）</label>` : ""}
    <div class="rs-add-acts"><button class="btn primary" type="button" id="rs-add-go" ${full ? "disabled" : ""}>調べる</button>
      <button class="btn" type="button" id="rs-add-cancel">やめる</button>
      <span class="muted" id="rs-add-est">${esc(note)} ${esc(rsAddEst(r, a))}（ほかの節と事実はそのまま）</span></div>
    ${full ? `<div class="warn-text">${esc(full)}</div>` : ""}
    <div class="warn-text" id="rs-add-msg" role="status"></div></div>`;
}

function rsAddOpen() {
  const r = rs.detail.research, form = rsForm(r);
  rs.add = rs.add ? null : { kind: form === "compare" ? "target" : form === "timeline" ? "event" : "aspect", title: "", question: "", web: false };
  renderAddPanel();
  const input = $("#rs-add-title");
  if (input) input.focus(); else if ($("#rs-add-open")) $("#rs-add-open").focus();
}

async function rsAddGo() {
  const r = rs.detail.research, a = rs.add;
  if (!a) return;
  const title = $("#rs-add-title").value.replace(/\s+/g, " ").trim();
  if (!title) { $("#rs-add-msg").textContent = "名前を入れてください"; $("#rs-add-title").focus(); return; }
  const body = a.kind === "item" ? { item: title } : { title, question: (($("#rs-add-q") || {}).value || "").trim(), web: !!(($("#rs-add-web") || {}).checked) };
  $("#rs-add-go").disabled = true;
  const out = await api(`/api/research/${r.id}/aspects`, body);
  if (out.error) { $("#rs-add-msg").textContent = `❌ ${out.error}`; $("#rs-add-go").disabled = false; return; }
  rs.add = null;
  rs.watch.add(r.id); rsSave();
  toast(`「${clip(title, 20)}」を足して調べています。報告書はそのまま読めます`);
  await openResearch(r.id, true);
  loadResearch(true);
}

// ---- 報告書の更新と版（v0.16.0）: 範囲に増えた文書だけを調べて次の版を作る。前回からの変わった点・
//      人が直した節の「足せる事実」・版の切り替え（前の版は読むだけ）と、2 つの版の比べ
function rsRefOf(sources) { return Object.fromEntries((sources || []).map((s) => [s.key || s.chunk_id, s.ref])); }
function rsCiteHtml(ref) { return ref ? ` <span class="cite${ref[0] === "W" ? " web" : ""}" data-ref="${esc(ref)}" tabindex="0">${esc(ref)}</span>` : ""; }
function rsWhen(t) { return t ? fmtDate(t).slice(5).replace("-", "/") : ""; }
function rsVerAt(r, n) { return ((r.versions || []).find((v) => v.n === n) || {}).at || 0; }
function rsFactTag(f) {
  const d = (f.data || {}).date;
  return d && d.y ? `<span class="rs-f-tag">${esc(rsDateLabel(d))}${d.inferred ? " 推定" : ""}</span> `
    : (f.data || {}).item ? `<span class="rs-f-tag">${esc(f.data.item)}</span> ` : "";
}

function renderUpdateBand() {             // 範囲に文書が増えた・無くなった: 「更新する」と、確かめてから始める欄
  const el = $("#rs-update");
  if (!el) return;
  const r = rs.detail.research, n = r.news || {};
  const nNew = (n.new || []).length, nGone = (n.gone || []).length, nWait = (n.waiting || []).length;
  const show = !RS_ACTIVE.includes(r.status) && !rs.ver && (nNew || nGone || nWait);
  el.classList.toggle("hidden", !show);
  if (!show) { el.innerHTML = ""; return; }
  if (!rs.upd || rs.upd.id !== r.id) rs.upd = { id: r.id, open: false, docs: false, web: false, limit: 0 };
  const u = rs.upd, e = n.estimate || {};
  const goneFacts = (n.gone || []).reduce((s, g) => s + (g.facts || 0), 0);
  const what = [nNew ? `範囲の文書が <b>${nNew} 件</b>増えました` : "",
    nGone ? `範囲から無くなった文書が <b>${nGone} 件</b>あります（報告書で事実 ${goneFacts} 件を使っています）` : ""].filter(Boolean).join("。");
  const can = nNew || nGone;
  const wait = nWait ? `取り込み中の文書が ${nWait} 件あります（取り込みが済むと更新に入ります）` : "";
  const calls = u.web ? e.calls_web || e.calls || 0 : e.calls || 0;
  const unit = rsForm(r) === "timeline" ? "出来事の種類" : rsUnit(r);
  const webOn = (r.web || {}).enabled && e.web_aspects > 0;
  const plan = nNew ? `新しい文書 ${nNew} 件を ${e.aspects || 0} つの${unit}で調べます。` : "新しい文書はありません。";
  el.innerHTML = `<div class="rs-upd-main">
      <div class="rs-upd-msg">🆕 ${can ? `前回（第 ${n.version} 版・${esc(rsWhen(n.since))}）の後に、${what}。` : ""}${wait ? `<span class="muted">${esc(wait)}</span>` : ""}</div>
      <div class="rs-upd-btns">${can ? `<button class="btn primary small" type="button" id="rs-upd-open" aria-expanded="${u.open}" aria-controls="rs-upd-panel">更新する</button>` : ""}
        <button class="btn small" type="button" id="rs-upd-docs" aria-expanded="${u.docs}" aria-controls="rs-upd-list">どの文書か</button></div></div>
    ${u.docs ? `<ul class="rs-upd-list" id="rs-upd-list">${(n.new || []).map((d) => {
      const rep = (n.replaced || []).find((x) => x.new === d.id);
      return `<li><span class="rs-upd-ic" aria-hidden="true">📄</span> ${esc(d.title)} <span class="muted">${esc(d.folder || "（フォルダなし）")}・取り込み ${esc(rsWhen(d.created_at))}</span>
        ${d.sensitivity === "public" ? "" : '<span class="badge internal">秘</span>'}${rep ? ` <span class="rs-upd-rep" title="同じフォルダ・同じ名前の文書が前の版にあります。前の版の事実に「新しい版あり」の印を付けます">差し替え（前の版の文書の新しい版）</span>` : ""}</li>`; }).join("")}
      ${(n.gone || []).map((g) => `<li class="gone"><span class="rs-upd-ic" aria-hidden="true">🗑</span> ${esc(g.title)} <span class="muted">範囲から無くなった（削除・移動）・使っている事実 ${g.facts} 件</span></li>`).join("")}
      ${(n.waiting || []).map((d) => `<li class="wait"><span class="rs-upd-ic" aria-hidden="true">⏳</span> ${esc(d.title)} <span class="muted">取り込み中</span></li>`).join("")}</ul>` : ""}
    ${u.open && can ? `<div class="rs-upd-panel" id="rs-upd-panel">
      <div><b>${esc(plan)}</b> <span id="rs-upd-est">${calls ? esc(rsCallsText(r, calls)) : "LLM は使いません"}</span></div>
      ${webOn ? `<label class="check"><input type="checkbox" id="rs-upd-web" ${u.web ? "checked" : ""}> 🌐 Web も検索し直す（「社内＋Web」の ${e.web_aspects} ${esc(unit)}・前に読んだページの段落は読み直しません）</label>` : ""}
      <label class="rs-limit" title="この時間で新しい文書を読むのをやめ、残りの${esc(unit)}は読まずに書きます">⏱ 時間の上限
        <select id="rs-upd-limit">${rsLimitOptions(u.limit || 0)}</select></label>
      <ul class="rs-upd-notes">
        <li>新しい文書に${esc(unit)}の言葉を含む段落が無ければ、その${esc(unit)}では LLM を使いません。</li>
        <li>新しい事実の入る節と要旨だけを書き直します${rsForm(r) === "overview" ? "" : "（表・年表はプログラムで組み直します）"}。<b>人が直した節は書き直さず</b>、入れられる事実を節の下に出します。</li>
        ${nGone ? "<li>範囲から無くなった文書の事実は、印を付けて残します（節から外すかは、終わってから選べます）。</li>" : ""}
        <li>いまの報告書は<b>第 ${n.version} 版</b>として残り、版を切り替えて読めます。更新の間も報告書は読めます。</li></ul>
      <div class="rs-add-acts"><button class="btn primary" type="button" id="rs-upd-go">第 ${(n.version || 1) + 1} 版を作る</button>
        <button class="btn" type="button" id="rs-upd-cancel">やめる</button></div>
      <div class="warn-text" id="rs-upd-msg2" role="status"></div></div>` : ""}`;
}

async function rsUpdateGo() {
  const r = rs.detail.research, u = rs.upd || {};
  const b = $("#rs-upd-go");
  if (b) b.disabled = true;
  const out = await api(`/api/research/${r.id}/update`, { web: !!u.web, ...(u.limit ? { time_limit: u.limit } : {}) });
  if (out.error) { const m = $("#rs-upd-msg2"); if (m) m.textContent = `❌ ${out.error}`; if (b) b.disabled = false; return; }
  rs.upd = null;
  rs.watch.add(r.id); rsSave();
  toast(`第 ${(r.version || 1) + 1} 版を作っています。報告書はそのまま読めます`);
  await openResearch(r.id, true);
  loadResearch(true);
}

function rsChangesHtml(r) {               // 前回からの変わった点（いまの版を作った更新で変わったこと）
  const ch = r.changes;
  if (!ch || !ch.to || ch.to !== r.version) return "";
  const hideKey = `${r.id}:${ch.to}`;
  const head = `前回からの変わった点（第 ${ch.from} 版 → 第 ${ch.to} 版・${rsWhen(rsVerAt(r, ch.to))}）`;
  if (rs.chHide.has(hideKey)) {
    return `<div class="rs-ch rs-ch-min"><button class="link-btn" type="button" id="rs-ch-show" aria-expanded="false">▸ ${esc(head)}</button></div>`;
  }
  const c = ch.counts || {};
  const refOf = rsRefOf(r.sources);
  const secs = Object.fromEntries(((r.body || {}).sections || []).map((x) => [x.key, x]));
  const jump = (key) => secs[key] ? `<a href="#rs-sec-${esc(key)}" class="rs-jump" data-jump="${esc(key)}">${esc(secs[key].heading)}</a>` : "";
  const chips = [[c.docs, "新しい文書"], [c.facts, "新しい事実"], [c.renewed, "書き直した節"], [c.candidates, "足せる事実"],
    [c.cells, "変わったマス"], [c.events, "新しい出来事"], [c.gone, "範囲から無くなった文書"]]
    .filter(([v]) => v).map(([v, l]) => `<span class="rs-ch-chip">${esc(l)} <b>${v}</b></span>`).join("") + `<span class="rs-ch-chip muted">LLM ${ch.calls || 0} 回</span>`;
  const secList = (ch.sections || []).filter((x) => secs[x.key]).map((x) => `<li>${jump(x.key)}
      ${x.renewed ? '<span class="rs-badge nw">書き直した</span>' : ""}
      ${x.new ? `<span class="muted">${x.kind === "table" ? `変わったマス ${x.new}` : x.kind === "timeline" ? `新しい出来事 ${x.new}` : `新しい事実 ${x.new}`}</span>` : ""}
      ${(secs[x.key].candidates || []).length ? `<span class="rs-badge cand" title="手直し済みの節なので書き直していません。節の下で入れるか選べます">足せる事実 ${secs[x.key].candidates.length}</span>` : ""}
      ${secs[x.key].outdated ? '<span class="muted">（手直し済みの要旨なので書き直していません）</span>' : ""}</li>`).join("");
  const facts = (ch.new_facts || []).filter((f) => refOf[f.key]);
  const factList = facts.length ? `<details class="rs-ch-more" ${facts.length <= 6 ? "open" : ""}><summary>新しい事実 ${facts.length} 件</summary><ul class="rs-ch-facts">${facts.slice(0, 60).map((f) =>
    `<li>${f.origin === "web" ? '<span class="rs-f-web">🌐 外部</span> ' : ""}${esc(f.claim)}${rsCiteHtml(refOf[f.key])}${f.section && secs[f.section] ? ` <span class="muted">→ ${jump(f.section)}</span>` : ""}</li>`).join("")}</ul></details>` : "";
  const val = (vs) => (vs || []).length ? vs.map((v) => `${esc(v.value)}${(v.keys || []).map((k) => rsCiteHtml(refOf[k])).join("")}`).join(" ／ ") : `<span class="muted">${RS_EMPTY}</span>`;
  const cells = (ch.cells || []).length ? `<details class="rs-ch-more" open><summary>表で変わったマス ${ch.cells.length} か所</summary>
    <div class="rs-ch-tw"><table class="rs-ch-cells"><thead><tr><th>項目</th><th>対象</th><th>前の版</th><th>この版</th></tr></thead><tbody>${ch.cells.map((x) =>
      `<tr><th>${esc(x.item)}</th><td>${esc(x.target)}</td><td class="before">${val(x.before)}</td><td class="after">${x.conflict ? '<span class="conflict">食い違い</span> ' : ""}${val(x.after)}</td></tr>`).join("")}</tbody></table></div></details>` : "";
  const events = (ch.events || []).length ? `<details class="rs-ch-more" open><summary>年表の新しい出来事 ${ch.events.length} 件</summary><ul class="rs-ch-facts">${ch.events.map((x) =>
    `<li><b>${esc(x.date)}</b>${x.inferred ? ' <span class="rs-inf">推定</span>' : ""}: ${esc(x.text)}${(x.keys || []).map((k) => rsCiteHtml(refOf[k])).join("")}</li>`).join("")}</ul></details>` : "";
  const gone = ch.gone_docs || [];
  const goneFacts = gone.reduce((s, g) => s + (g.facts || 0), 0);
  const goneSecs = [...new Set(gone.flatMap((g) => g.sections || []))];
  const goneHtml = gone.length ? `<div class="rs-ch-gone ${ch.gone_state || "ask"}">
      <div>⚠ 範囲から無くなった文書 ${gone.length} 件（${gone.map((g) => `「${esc(clip(g.title, 30))}」`).join("")}）の事実 ${goneFacts} 件${goneSecs.length ? `を、${goneSecs.map(esc).join("・")} で使っています` : "があります"}。</div>
      ${ch.gone_state === "excluded" ? '<div class="muted">節から外しました（その事実だけで書いた文を除き、表・年表を組み直しました）。</div>'
        : `<div class="rs-add-acts"><button class="btn small" type="button" data-gone="exclude" title="その事実だけで書いた文を除き、表・年表を組み直します（LLM は使いません）">節から外す</button>
          ${ch.gone_state === "kept" ? '<span class="muted">残しています（事実の画面で「元の文書が無い」の印）。</span>' : '<button class="btn small" type="button" data-gone="keep" title="そのまま残します（事実に「元の文書が無い」の印を付けたまま）">残す</button>'}
          <span class="muted">外した事実は事実の画面の「節から外した事実」で見られます。</span></div>`}</div>` : "";
  const rep = (ch.replaced || []).length ? `<div class="rs-ch-rep">↺ 差し替わった文書: ${ch.replaced.map((x) => `「${esc(clip(x.title, 30))}」`).join("")}。前の版の同じ名前の文書から抜き出した事実に「新しい版あり」の印を付けました（事実の画面）。</div>` : "";
  return `<section class="rs-ch" id="rs-changes" aria-label="前回からの変わった点">
    <div class="rs-ch-head"><h3>${esc(head)}</h3><span class="spacer"></span>
      <button class="btn small" type="button" data-diff="${ch.from}:${ch.to}" title="2 つの版を節ごとに比べる">第 ${ch.from} 版と比べる</button>
      <button class="btn small" type="button" id="rs-ch-hide" aria-expanded="true">閉じる</button></div>
    <div class="rs-ch-chips">${chips}</div>
    ${ch.nothing ? `<p class="rs-ch-none">新しい文書 ${c.docs || 0} 件に、この調査に関係する記述はありませんでした${ch.calls ? "" : "（LLM は使っていません）"}。報告書の中身は前の版と同じです。</p>` : ""}
    ${secList ? `<ul class="rs-ch-secs">${secList}</ul>` : ""}
    ${factList}${cells}${events}${goneHtml}${rep}
    ${ch.web ? `<div class="muted">Web も検索し直しました（外部の新しい事実 ${c.web || 0} 件）。</div>` : ""}</section>`;
}

function rsCandsHtml(x) {                 // 人が直した節の「足せる事実」: 入れる・捨てる・事実を入れて書き直す（表は組み直す）
  const r = rs.detail.research;
  const refOf = rsRefOf(r.sources);
  const byId = Object.fromEntries(rs.detail.facts.map((f) => [f.id, f]));
  const list = (x.candidates || []).map((id) => byId[id]).filter(Boolean);
  if (!list.length) return "";
  const table = ["table", "timeline"].includes(x.kind);
  const what = x.kind === "table" ? "表" : x.kind === "timeline" ? "年表" : "節";
  return `<div class="rs-cands" role="group" aria-label="足せる事実">
    <div class="rs-cands-head"><b>🆕 足せる事実 ${list.length} 件</b> <span class="muted">この${what}は手直し済みのため、更新で${table ? "組み直して" : "書き直して"}いません。入れるかを選んでください。</span></div>
    <ul>${list.map((f) => `<li><span class="rs-cand-text">${f.origin === "web" ? '<span class="rs-f-web">🌐 外部</span> ' : ""}${rsFactTag(f)}${esc(f.claim)}${rsCiteHtml(refOf[rsFactKey(f)])}</span>
      <span class="rs-cand-acts">${table ? "" : `<button class="btn small" type="button" data-cand="add" data-fact="${esc(f.id)}" title="節の末尾に箇条書きで足します（出典つき）">入れる</button>`}
        <button class="btn small" type="button" data-cand="drop" data-fact="${esc(f.id)}" title="この事実は節に入れません">捨てる</button></span></li>`).join("")}</ul>
    <div class="rs-cands-acts">${table ? `<button class="btn small" type="button" data-cand="rebuild" title="事実から${what}をプログラムで組み直します（手直しは消えます）">${what}を組み直す</button>
        <span class="muted">組み直すと、この${what}の手直しは消えます（LLM は使いません）。</span>`
      : `<button class="btn small" type="button" data-cand="rewrite" title="足せる事実を入れて、LLM に節を書き直させます（LLM 1 回）">事実を入れて書き直す</button>
        ${infoBtn(`rs-cands-${x.key}`)}${infoBody(`rs-cands-${x.key}`, `入れる: 末尾に箇条書きで足します。書き直す: ${r.sensitivity === "public" ? "" : "ローカル LLM で"}LLM 1 回（調査の回数には数えません・元の文に戻せます）。`, "span")}`}</div></div>`;
}

async function rsCandAction(t) {
  const r = rs.detail.research;
  const key = t.closest(".rs-sec").dataset.key;
  const act = t.dataset.cand;
  if (act === "rebuild" && !confirm("事実から組み直しますか？ この表の手直しは消えます。")) return;
  t.disabled = true;
  const out = await api(`/api/research/${r.id}/sections/${encodeURIComponent(key)}/candidates`, { action: act, fact: t.dataset.fact || "" });
  t.disabled = false;
  if (out.error) { toast(out.error); return; }
  if (act === "rebuild") { await openResearch(r.id, true); toast("組み直しました"); return; }
  if (!rsApply(out)) return;
  rsReplaceSection(rsSection(key));
  if (act === "rewrite") {
    toast("足せる事実を入れて書き直しています…");
    clearTimeout(rs.timer);
    rs.timer = setTimeout(() => { if (rs.current === r.id) openResearch(r.id, true); }, 1200);
  } else toast(act === "add" ? "節の末尾に足しました（戻すで元の文に戻せます）" : "捨てました");
}

async function rsGoneAction(action) {
  const r = rs.detail.research;
  if (action === "exclude" && !confirm("範囲から無くなった文書の事実を、節から外しますか？\nその事実だけで書いた文を除き、表・年表を組み直します（LLM は使いません）。")) return;
  const out = await api(`/api/research/${r.id}/gone`, { action });
  if (out.error) { toast(out.error); return; }
  toast(action === "exclude" ? "節から外しました" : "残しました");
  await openResearch(r.id, true);
}

async function rsOpenVersion(n) {         // 版を切り替える（前の版は読むだけ）
  const r = rs.detail.research;
  rs.editKey = null; rs.add = null;
  if (rs.trace) rsCloseTrace();
  if (!n || n === r.version) { rs.ver = null; renderResearchHead(); renderResearchReport(); return; }
  const out = await api(`/api/research/${r.id}/versions/${n}`);
  if (out.error) { toast(out.error); return; }
  rs.ver = { mode: "old", n, data: out.version };
  rs.view = "report";
  renderResearchHead(); renderResearchReport();
}

async function rsOpenDiff(a, b) {
  const r = rs.detail.research;
  const vs = (r.versions || []).map((v) => v.n);
  if (vs.length < 2) return;
  b = b || r.version; a = a || vs.filter((n) => n < b).pop() || vs[0];
  const out = await api(`/api/research/${r.id}/diff?a=${a}&b=${b}`);
  if (out.error) { toast(out.error); return; }
  rs.ver = { mode: "diff", a, b, data: out, changed: rs.ver && rs.ver.mode === "diff" ? rs.ver.changed : true };
  rs.editKey = null; rs.add = null;
  renderResearchHead(); renderResearchReport();
}

function rsVerOptions(r, sel) {             // 版の選択肢（新しい版から）
  return (r.versions || []).slice().reverse().map((v) =>
    `<option value="${v.n}" ${v.n === sel ? "selected" : ""}>第 ${v.n} 版${v.n === r.version ? "（いま）" : ""}・${esc(rsWhen(v.at))}</option>`).join("");
}

function renderVersionView() {            // 前の版（読むだけ）と、版の比べ
  const r = rs.detail.research, v = rs.ver, id = esc(r.id);
  if (v.mode === "old") {
    const d = v.data, secs = (d.body || {}).sections || [];
    const q = `&version=${d.n}`;
    $("#rs-body").innerHTML = `<div class="rs-band rs-old-band">
        <span>📜 <b>第 ${d.n} 版</b>（${esc(rsWhen(d.at))}）を表示しています。いまの版は第 ${r.version} 版です。前の版は読むだけで、直せません。</span>
        <span class="spacer"></span>
        <a class="btn small" href="/api/research/${id}/export?format=docx${q}" download>Word</a>
        ${rsForm(r) === "compare" ? `<a class="btn small" href="/api/research/${id}/export?format=xlsx${q}" download>Excel</a>` : ""}
        <a class="btn small" href="/api/research/${id}/export?format=html${q}" download data-share="html" data-secret="${r.sensitivity === "public" ? 0 : 1}" title="ブラウザで開くだけで、文から根拠をたどれる 1 つのファイル">共有用の HTML</a>
        ${((d.body || {}).sections || []).length ? `<a class="btn small" href="/api/research/${id}/export?format=pptx${q}" download>PowerPoint</a>` : ""}
        <a class="btn small" href="/api/research/${id}/export?format=md${q}" download>Markdown</a>
        <button class="btn small" type="button" data-diff="${d.n}:${r.version}">いまの版と比べる</button>
        <button class="btn primary small" type="button" id="rs-ver-back">いまの版に戻る</button></div>
      <div class="rs-doc rs-oldver"><div class="rs-secs">${secs.map((x) => `<section class="rs-sec" id="rs-sec-${esc(x.key)}" data-key="${esc(x.key)}">
          <div class="rs-sec-head"><h3>${esc(x.heading)}</h3>${rsTrustHtml(x)}${x.rewritten ? '<span class="rs-badge re">書き直し済み</span>' : x.edited ? '<span class="rs-badge ed">手直し済み</span>' : ""}</div>
          ${rsWrongBand(x, true)}${rsSecBody(x)}</section>`).join("")}
        <section class="rs-sec rs-src-sec"><div class="rs-sec-head"><h3>出典</h3></div>${rsSourceList({ sources: d.sources })}</section></div></div>`;
    bindMessageEvents($("#rs-body"));
    rsTraceMark();
    return;
  }
  const d = v.data;
  const shown = (d.sections || []).filter((x) => !v.changed || x.added || x.removed);
  $("#rs-body").innerHTML = `<div class="rs-band rs-old-band rs-diff-band">
      <b>版を比べる</b> <select id="rs-diff-a" aria-label="前の版">${rsVerOptions(r, d.a)}</select> <span aria-hidden="true">→</span> <select id="rs-diff-b" aria-label="後の版">${rsVerOptions(r, d.b)}</select>
      <label class="check"><input type="checkbox" id="rs-diff-changed" ${v.changed ? "checked" : ""}> 違いのある節だけ（${d.changed}/${(d.sections || []).length} 節）</label>
      <span class="spacer"></span><button class="btn primary small" type="button" id="rs-ver-back">いまの版に戻る</button></div>
    <p class="hint"><span class="rs-d add">＋ 足した文</span> <span class="rs-d del">－ 消えた文</span>${infoBtn("rs-diff", "比べ方の説明")}</p>
    ${infoBody("rs-diff", `文の単位で比べます。出典の番号は第 ${d.b} 版のものです（第 ${d.b} 版に無い出典は「第 ${d.a} 版 S3」のように示します）。番号の振り直しは違いに数えません。`)}
    ${shown.length ? shown.map((x) => `<section class="rs-dsec"><h3>${esc(x.heading)} <span class="muted">${x.only === "a" ? `（第 ${d.b} 版には無い節）` : x.only === "b" ? `（第 ${d.a} 版には無い節）` : ""}${x.added || x.removed ? `＋${x.added} －${x.removed}` : "違いなし"}</span></h3>
      <ul class="rs-dops">${rsDiffOps(x.ops)}</ul></section>`).join("") : `<p class="hint">第 ${d.a} 版と第 ${d.b} 版の本文に違いはありません。</p>`}`;
}

function rsDiffOps(ops) {                 // 同じ文が長く続くところは畳む
  const out = [];
  for (let i = 0; i < ops.length;) {
    if (ops[i].op !== "same") { const o = ops[i++]; out.push(`<li class="rs-d ${o.op}"><span class="rs-d-mark" aria-label="${o.op === "add" ? "足した文" : "消えた文"}">${o.op === "add" ? "＋" : "－"}</span>${esc(o.text)}</li>`); continue; }
    let j = i;
    while (j < ops.length && ops[j].op === "same") j++;
    const run = ops.slice(i, j);
    const keep = run.length > 4 ? [run[0], null, run[run.length - 1]] : run;
    keep.forEach((o) => out.push(o ? `<li class="rs-d same">${esc(o.text)}</li>` : `<li class="rs-d skip muted">… 同じ文 ${run.length - 2} 件 …</li>`));
    i = j;
  }
  return out.join("");
}

function renderResearchReport() {
  const r = rs.detail.research;
  const id = esc(r.id);
  if (rs.ver && r.report && !RS_ACTIVE.includes(r.status)) { renderVersionView(); return; }
  rs.ver = null;
  const nFacts = rs.detail.facts.filter((f) => f.verified && !f.dup).length;
  const nSrc = (r.sources || []).length;
  const form = rsForm(r);
  const busy = RS_ACTIVE.includes(r.status);
  const views = [["report", "報告書"]].concat(form === "compare" ? [["table", "表"]] : form === "timeline" ? [["timeline", "年表"]] : [],
    [["facts", `事実 ${nFacts}`], ["sources", `出典 ${nSrc}`]]);
  if (!views.some(([k]) => k === rs.view)) rs.view = "report";
  const addLabel = { overview: "＋ 観点を足して追調査", compare: "＋ 対象・項目を足して追調査", timeline: "＋ 出来事を足して追調査" }[form];
  if (!r.report) {
    $("#rs-body").innerHTML = `${r.status === "failed" ? `<p class="warn-text">調査に失敗しました。${esc(r.error || "")}</p>` : ""}
      <p class="hint">報告書はありません。</p>`;
    return;
  }
  $("#rs-body").innerHTML = `
    <div class="rs-band rs-report-band">
      <a class="btn primary" href="/api/research/${id}/export?format=docx" download title="見出し・目次・出典の表つきの Word（.docx）">Word で書き出す</a>
      ${form === "compare" ? `<a class="btn" href="/api/research/${id}/export?format=xlsx" download title="シート「比較表」（値と出典・食い違いと空のマスに色）と「出典」の Excel（.xlsx）">Excel で書き出す</a>` : ""}
      <span class="rs-dd"><button class="btn" type="button" id="rs-fmt" aria-haspopup="menu" aria-expanded="false">ほかの形式 ▾</button>
        <span class="rs-dd-menu hidden" id="rs-fmt-menu" role="menu">${rsShareLinks(r, "")}<a role="menuitem" href="/api/research/${id}/export?format=md" download>Markdown（.md）<small>見出しと出典つきの文字だけ</small></a></span></span>
      <button class="btn" type="button" id="rs-to-chat" title="報告書で引用した資料を範囲にして、相談で続けて質問します">💬 この報告書について相談</button>
      <button class="btn" type="button" id="rs-add-open" aria-expanded="false" aria-controls="rs-addpanel" ${busy ? 'disabled title="調べ直しが終わってから足せます"' : r.status === "paused" ? 'disabled title="止まった調べ直しを、［続きから］か［ここまでで書く］で終えてから足せます"' : 'title="終わった調査に足して、その分だけ調べます（ほかの節と事実はそのまま）"'}>${addLabel}</button>
      <span class="spacer"></span>
      <span class="seg-btns" role="tablist" aria-label="表示">${views
        .map(([k, l]) => `<button type="button" role="tab" aria-selected="${rs.view === k}" class="seg ${rs.view === k ? "on" : ""}" data-view="${k}">${esc(l)}</button>`).join("")}</span>
    </div>
    ${r.status === "paused" ? rsPauseCard(r) : ""}
    <div class="rs-update hidden" id="rs-update" role="region" aria-label="報告書の更新"></div>
    <div class="rs-job hidden" id="rs-job" role="status"></div>
    <div class="rs-addpanel hidden" id="rs-addpanel"></div>
    <div class="rs-statline muted" id="rs-statline"></div>
    <div id="rs-lg-band">${rsLedgerBand()}</div>
    ${rsSentHtml()}${rsCallsHtml()}<div id="rs-exp-wrap">${rsExportsHtml()}</div>
    ${(r.warnings || []).length ? `<div class="rs-warn">${r.warnings.map((w) => `<div>⚠ ${esc(w)}</div>`).join("")}</div>` : ""}
    ${rsTimeupHead(r)}
    ${r.status === "failed" ? `<p class="warn-text">調査は途中で失敗しました。集めた事実で作った報告書です。${esc(r.error || "")}</p>` : ""}
    ${r.sensitivity === "public" ? "" : '<div class="rs-secret">【社外秘】この報告書は社外秘の資料を含みます。社外へ出さないでください（書き出した Word・Excel・PowerPoint・共有用の HTML・Markdown にも印が入ります）。</div>'}
    <div id="rs-view-body"></div>`;
  renderJobBand(); renderAddPanel(); renderUpdateBand();
  rsRenderStatline();
  renderRsViewBody();
}

// 時間の上限で読みきれなかった観点（v0.27.0）: 報告書の頭と、その節に出す。節の［この観点を調べ直す］で足せる
const RS_TIMEUP = "時間の上限のため読みきれませんでした";
function rsTimeupHead(r) {
  const as = (r.plan.aspects || []).filter((a) => a.timeup && !a.skip);
  if (!as.length) return "";
  const limit = ((r.body || {}).meta || {}).time_limit || (r.plan || {}).time_limit;
  const unit = rsForm(r) === "timeline" ? "出来事の種類" : rsUnit(r);
  const can = !RS_ACTIVE.includes(r.status) && r.status !== "paused";
  return `<div class="rs-timeup rs-timeup-head" role="note"><span class="rs-timeup-i" aria-hidden="true">⏱</span>
    <span>${RS_TIMEUP}${limit ? `（上限 ${esc(rsLimitLabel(limit))}）` : ""}: ${as.map((a) => `「${esc(a.title)}」`).join("・")}。${can ? infoBtn("timeup-head")
      + infoBody("timeup-head", `調べ直すと、その${esc(unit)}だけを読んで節と要旨を書き直します（時間の上限は付けません）。`, "span") : ""}</span>
    ${can ? `<span class="rs-timeup-btns">${as.map((a) => `<button class="btn small" type="button" data-rerun="${esc(a.id)}">「${esc(clip(a.title, 14))}」を調べ直す</button>`).join("")}</span>` : ""}</div>`;
}
function rsSecTimeup(x, canRerun, unit) {
  const r = rs.detail.research;
  const a = x.aspect ? (r.plan.aspects || []).find((y) => y.id === x.aspect) : null;
  if (!(a ? a.timeup : x.timeup)) return "";
  const n = Math.max(Number((a || {}).facts) || 0, Number(x.facts) || 0);     // 読めた分の事実（ほかの節にまとめた分も数える）
  return `<div class="rs-timeup" role="note"><span class="rs-timeup-i" aria-hidden="true">⏱</span>
    <span>${RS_TIMEUP}。${n ? `読めた段落の事実（${n} 件）だけで書いています。` : `この${esc(unit)}は、段落を読む前に時間になりました。`}</span>
    ${canRerun ? `<button class="btn small" type="button" data-rerun="${esc(x.aspect)}">この${esc(unit)}を調べ直す</button>` : ""}</div>`;
}

function rsLedgerBand() {                 // 事実の台帳（v0.20.0）から伝わった印: 元の文書が変わった・ほかの調査の誤り・確かめ
  const l = rs.detail.research.ledger || {};
  const out = [];
  const ch = l.changed || [];
  if (ch.length) out.push(`<div class="rs-lgb chg" role="note"><b>↺ 元の文書が変わった事実を ${ch.length} 件使っています。</b>
    同じフォルダ・同じ名前の新しい文書の本文に、引用が見つかりません: ${ch.slice(0, 3).map((x) => `「${esc(clip(x.claim, 28))}」（新しい文書「${esc(clip(x.title, 20))}」）`).join("・")}${ch.length > 3 ? ` ほか ${ch.length - 3} 件` : ""}
    <button class="link-btn" type="button" data-lgshow="changed">台帳で見る</button><span class="muted">報告書を更新すると、新しい文書から事実を集め直します。</span></div>`);
  if (l.wrong_elsewhere) out.push(`<div class="rs-lgb wrong" role="note"><b>⚠ ほかの調査で誤りと印の付いた事実を ${l.wrong_elsewhere} 件使っています。</b>
    この報告書の文にも黄色の印と節の帯を付け、書き直しの材料から外します。事実ごとに「この調査では誤りではない」にもできます。
    <button class="link-btn" type="button" data-lgshow="wrong">台帳で見る</button></div>`);
  if (l.checked_elsewhere) out.push(`<div class="rs-lgb chk" role="note">✔ 確かめで落ちた事実のうち ${l.checked_elsewhere} 件は、ほかの調査で人が確かめています（自動では使いません）。
    <button class="link-btn" type="button" data-lgdrop="1">落ちた事実を見る</button></div>`);
  return out.join("");
}

function rsRenderStatline() {
  const r = rs.detail.research;
  const st = r.stats || {};
  const el = $("#rs-statline");
  if (!el) return;
  const lb = $("#rs-lg-band");
  if (lb) lb.innerHTML = rsLedgerBand();
  const overview = rsForm(r) === "overview";       // 時系列の merged は「同じ出来事にまとめた事実」の数
  el.textContent = [overview ? `事実 ${(st.facts ?? 0) - (st.merged || 0)} 件${st.merged ? `（観点の間で重なった ${st.merged} 件は 1 つの節にまとめた）` : ""}` : `事実 ${st.facts ?? 0} 件`,
    `出典 ${st.sources ?? 0} 件（${st.web_sources ? `社内資料 ${(st.sources || 0) - st.web_sources}・外部 ${st.web_sources}` : `${st.docs ?? "?"} 文書`}）`,
    st.dropped ? `引用を確かめられず捨てた事実 ${st.dropped} 件${st.near_shown ? `（うち本文に近い所がある ${st.near_shown} 件）` : ""}` : "",
    st.near_used ? `近い引用で使った事実 ${st.near_used} 件（引用は本文の言葉に差し替え）` : "",
    st.reused ? `前に読んだ段落 ${st.reused} 件は読み直さずに使った（LLM ${st.reused_calls || 0} 回分）` : "",
    st.cells ? `表のマス ${st.cells}（空 ${st.empty_cells || 0}${st.conflict_cells ? `・値の食い違い ${st.conflict_cells}` : ""}）` : "",
    st.events !== undefined ? `出来事 ${st.events} 件（時期 ${st.periods || 0}${st.merged ? `・同じ出来事にまとめた事実 ${st.merged}` : ""}${st.date_conflicts ? `・日付の食い違い ${st.date_conflicts}` : ""}${st.inferred ? `・年を補った日付 ${st.inferred}` : ""}${st.undated ? `・日付の無い事実 ${st.undated}` : ""}）` : "",
    st.conflicts && overview ? `社内と外部の食い違い ${st.conflicts} か所` : "",
    st.unsourced ? `出典なしの文 ${st.unsourced}` : "", st.edited ? `手直しした節 ${st.edited}` : ""].filter(Boolean).join("・");
}

const RS_SENT_KIND = { search: ["🔍", "検索語"], fetch: ["🌐", "ページの URL"], blocked: ["⛔", "送らなかった検索語"], skipped: ["➖", "取らなかった URL"] };

function rsSentHtml() {                   // 外へ送ったもの（検索語・URL）と、送らなかったもの。調査ごとの記録
  const list = rs.detail.sent || [];
  if (!list.length) return "";
  const title = Object.fromEntries((rs.detail.research.plan.aspects || []).map((a) => [a.id, a.title]));
  const n = (k) => list.filter((x) => x.kind === k).length;
  const head = `🌐 外へ送ったもの: 検索語 ${n("search")}・ページの URL ${n("fetch")}${n("blocked") ? `（送らなかった検索語 ${n("blocked")}）` : ""}`;
  return `<details class="rs-more rs-sent" id="rs-sent" ${rs.sentOpen ? "open" : ""}><summary>${esc(head)}</summary>
    <p class="hint">この調査で Web へ送った検索語と、取ったページの URL です。社内文書の本文・引用・事実は送っていません。</p>
    <div class="rd-log"><table class="log-table rs-sent-table"><tr><th>時刻</th><th>種類</th><th>観点</th><th>送ったもの</th><th>結果</th></tr>
    ${list.map((x) => { const [ic, label] = RS_SENT_KIND[x.kind] || ["", x.kind];
      const out = ["blocked", "skipped"].includes(x.kind);
      return `<tr class="${out ? "not-sent" : ""}"><td class="nowrap">${esc(fmtDate(x.at).slice(5, 16))}</td><td class="nowrap">${ic} ${esc(label)}</td>
        <td class="nowrap">${esc(clip(title[x.aspect] || (x.aspect ? "" : "依頼の資料"), 14))}</td>
        <td class="rs-sent-v">${x.kind === "fetch" || x.kind === "skipped" ? `<a href="${esc(x.value)}" target="_blank" rel="noopener noreferrer">${esc(clip(x.value, 80))}</a>` : esc(x.value)}${x.engine ? ` <span class="muted">（${esc(x.engine === "searxng" ? "SearXNG" : "DuckDuckGo")}）</span>` : ""}</td>
        <td class="reason">${out ? "送っていない" : x.ok ? "✅" : "❌"} ${esc(x.note || "")}</td></tr>`; }).join("")}</table></div></details>`;
}

function rsExportsHtml() {                // 書き出した記録（v0.21.0）: 誰が・いつ・どの形式で
  const list = rs.detail.exports || [];
  if (!list.length) return "";
  return `<details class="rs-more rs-exports" id="rs-exports" ${rs.expOpen ? "open" : ""}><summary>📤 書き出した記録: ${list.length} 回（最後 ${esc(fmtDate(list[list.length - 1].at).slice(5, 16))}）</summary>
    <div class="rd-log"><table class="log-table">${list.slice().reverse().map((x) => `<tr><td class="nowrap">${esc(fmtDate(x.at).slice(0, 16))}</td>
      <td class="reason">${esc(x.text)}</td></tr>`).join("")}</table></div></details>`;
}

const RS_SHAPE = { salvaged: "途中まで取り出した", cut: "上限で切れた", unreadable: "JSON が読めない", error: "呼べなかった" };

function rsCallsHtml() {                  // LLM を呼んだ記録（v0.19.0）: 開いたときに読む
  const r = rs.detail.research;
  if (!r.calls) return "";
  return `<details class="rs-more rs-calls" id="rs-calls" ${rs.callsOpen ? "open" : ""}><summary>🤖 LLM を呼んだ記録: ${r.calls} 回</summary>
    <div id="rs-calls-body">${rs.calls && rs.calls.id === r.id ? rsCallsBody(rs.calls.data) : '<p class="hint">読み込んでいます…</p>'}</div></details>`;
}

function rsCallsBody(d) {
  const list = d.calls || [], sm = d.summary || {};
  if (!list.length) return '<p class="hint">この調査の記録はありません（v0.19.0 より前の調査、または記録の前に終わった調査です）。</p>';
  const min = (sec) => (sec >= 90 ? `${Math.round(sec / 60)} 分` : `${Math.round(sec)} 秒`);
  return `<div class="rs-calls-sum">合計 ${min(sm.seconds || 0)}・1 回の中央値 ${sm.median} 秒・最長 ${sm.max} 秒${sm.retries ? `・やり直し ${sm.retries} 回` : ""}${sm.shaped ? `・形の崩れ ${sm.broken_shaped}/${sm.shaped} 回（計画・事実の抜き出し）` : ""}${sm.errors ? `・呼べなかった ${sm.errors} 回` : ""}
      <span class="muted">（${(sm.tasks || []).map((t) => `${esc(t.label)} ${t.n} 回 ${min(t.seconds)}`).join("・")}）</span>${infoBtn("rs-calls")}</div>
    ${infoBody("rs-calls", "仕事ごとの時間と、答えの形が崩れた回数です。秒数は、ほかの仕事が LLM を使い終わるのを待った分を除いています。設定 › 調査 の「実際の LLM で点検する」で、深さごとの時間の見込みとおすすめの設定が分かります。")}
    <div class="rd-log"><table class="log-table rs-calls-table"><tr><th>時刻</th><th>仕事</th><th class="num">秒</th><th class="num">送った字数</th><th class="num">返った字数</th><th>形</th></tr>
    ${list.map((c) => `<tr class="${c.shape ? "bad" : ""}"><td class="nowrap">${esc(fmtDate(c.at).slice(11, 19))}</td><td class="nowrap">${esc(c.label)}</td>
      <td class="num">${Number(c.seconds).toFixed(1)}</td><td class="num">${Number(c.sent).toLocaleString()}</td><td class="num">${Number(c.got).toLocaleString()}</td>
      <td class="reason">${c.shape ? `⚠ ${esc(c.shape_label || RS_SHAPE[c.shape] || c.shape)}` : "✅"}${c.retries ? `・やり直し ${c.retries}` : ""}${c.note ? ` <span class="muted">${esc(clip(c.note, 60))}</span>` : ""}</td></tr>`).join("")}</table></div>`;
}

async function rsLoadCalls() {
  const r = rs.detail.research;
  const out = await api(`/api/research/${r.id}/calls`);
  if (out.error || !rs.detail || rs.detail.research.id !== r.id) return;
  rs.calls = { id: r.id, data: out };
  const box = $("#rs-calls-body");
  if (box) box.innerHTML = rsCallsBody(out);
}

function renderRsViewBody() {
  const r = rs.detail.research;
  const box = $("#rs-view-body");
  const secs = (r.body || {}).sections || [];
  const busy = RS_ACTIVE.includes(r.status);
  const unit = rsForm(r) === "timeline" ? "出来事の種類" : rsUnit(r);
  if (rs.view === "table") {
    const x = secs.find((y) => y.kind === "table");
    const t = x ? rsTableRows(x.text) : { rows: [] };
    const nDiff = t.rows.filter((y) => y.diff).length;
    box.innerHTML = !x ? '<p class="hint">この報告書には表がありません。</p>' : `<div class="rs-tbar">
        <label class="check"><input type="checkbox" id="rs-diff-only" ${rs.diffOnly ? "checked" : ""}> 値の違う行だけ（${nDiff}/${t.rows.length} 行）</label>
        <span class="rs-legend"><span class="rs-lg c-conflict">食い違い</span>資料によって値が違う <span class="rs-lg c-empty">${RS_EMPTY}</span>資料に値が無い</span>
        <span class="spacer"></span>
        <a class="btn small" href="/api/research/${esc(r.id)}/export?format=xlsx" download>Excel で書き出す</a></div>
      ${rsTableHtml(x.text, true)}
      <p class="hint">マスの値は、資料の本文にある引用から取りました。${x.edited ? "この表は手直ししてあります。" : ""}${infoBtn("rs-table")}</p>
      ${infoBody("rs-table", `数字は引用の中にあることを確かめています。番号を押すと元の文書を開きます。${busy ? "" : "列の見出しの ↻ で、その対象だけを調べ直せます。"}`)}`;
  } else if (rs.view === "timeline") {
    const periods = secs.filter((y) => y.kind === "period");
    const kinds = r.plan.aspects || [];
    box.innerHTML = `<div class="rs-tbar">
        <span class="rs-kinds"><span class="muted">拾った出来事:</span>${kinds.map((a) => `<span class="rs-kind">${esc(a.title)}${busy ? ""
          : `<button class="rs-kind-re" type="button" data-rerun="${esc(a.id)}" title="「${esc(a.title)}」の出来事を集め直す" aria-label="「${esc(a.title)}」を調べ直す">↻</button>`}</span>`).join("")}</span>
        <span class="rs-legend"><span class="rs-inf">推定</span>年を補った日付 <span class="conflict">食い違い</span>資料によって日付が違う</span></div>
      ${periods.length ? periods.map((y) => `<section class="rs-tl-p" id="rs-tlp-${esc(y.key)}">
          <h3 class="rs-tl-h">${esc(y.heading)} <span class="muted">出来事 ${(y.rows || []).length} 件</span></h3>
          <ol class="rs-tl-rows">${(y.rows || []).map(rsTlRow).join("")}</ol>
          <details class="rs-tl-flow"><summary>この時期の流れを読む</summary><div class="answer">${rsRender(y.text)}</div></details></section>`).join("")
        : '<p class="hint">日付の分かる出来事は見つかりませんでした。「資料で分からなかったこと」も見てください。</p>'}
      <p class="hint">日付は資料の文から読みました。${infoBtn("rs-tl")}</p>
      ${infoBody("rs-tl", "日付はプログラムで読みました。「資料では」は資料での日付の書き方です。番号を押すと元の文書を開きます。")}`;
  } else if (rs.view === "facts") {
    const aspects = r.plan.aspects || [];
    const kept = rs.detail.facts.filter((f) => f.verified && !f.dup && !f.excluded);
    const dups = rs.detail.facts.filter((f) => f.dup);
    const dropped = rs.detail.facts.filter((f) => !f.verified || f.adopted);
    const excluded = rs.detail.facts.filter((f) => f.verified && f.excluded);
    const nWrong = rs.detail.facts.filter((f) => f.wrong).length;
    const nAdopted = dropped.filter((f) => f.adopted).length;
    const title = Object.fromEntries(aspects.map((a) => [a.id, a.title]));
    const acts = !busy;
    box.innerHTML = `<p class="hint">${esc(unit)}ごとに、資料から抜き出した事実です。${nWrong ? `<b class="rs-f-wrong">誤り ${nWrong} 件</b>` : ""}${infoBtn("rs-facts")}</p>
      ${infoBody("rs-facts", `引用が資料の本文にそのままあることを確かめた分です。番号を押すと元の文書を開きます。${acts ? "誤りと分かった事実は［誤り］を押すと、使った文に黄色の印が付き、書き直しの材料から外します。" : ""}`)}
      ${aspects.map((a) => { const fs = kept.filter((f) => (f.group || f.aspect) === a.id); return `<details class="rs-more" ${fs.length ? "open" : ""}><summary>${esc(a.title)}（${fs.length} 件）${busy ? ""
        : ` <button class="btn small rs-sum-btn" type="button" data-rerun="${esc(a.id)}" title="この${esc(unit)}の事実を集め直す">調べ直す</button>`}</summary>${fs.length ? rsFactItems(fs, null, acts) : `<p class="hint">ありません${rsForm(r) === "overview" ? "（重なった事実はほかの観点の節で使いました）" : ""}。</p>`}</details>`; }).join("")}
      ${dups.length ? `<details class="rs-more"><summary>観点の間で重なった事実 ${dups.length} 件</summary>
        <p class="hint">同じ事実（同じ段落の同じ引用、または同じ主張）が複数の観点で見つかったものです。報告書では、いちばん関係の深い観点の節でだけ使いました。</p>${rsFactItems(dups, title, acts)}</details>` : ""}
      ${excluded.length ? `<details class="rs-more"><summary>節から外した事実 ${excluded.length} 件</summary>
        <p class="hint">元の文書が範囲から無くなったため、報告書の節から外した事実です。</p>${rsFactItems(excluded, title)}</details>` : ""}
      ${dropped.length ? `<details class="rs-more rs-dropped" ${rs.dropOpen ? "open" : ""}><summary>確かめで落ちた事実 ${dropped.length - nAdopted} 件${nAdopted ? `・人が確かめて使う ${nAdopted} 件` : ""}</summary>
        <p class="hint">LLM が示した引用が、資料の本文にそのまま見つからなかった事実です。報告書には使っていません。${infoBtn("rs-dropped")}</p>
        ${infoBody("rs-dropped", "言い換え・写し間違い・作り話のおそれがあります。LLM の引用と資料の本文を見比べ、正しければ［使う］を押すと「人が確かめた」印を付けて、次に節を書き直すときから使います（誰が・いつを残します。取り消せます）。")}
        ${acts ? rsDroppedHtml(dropped, title) : rsFactItems(dropped, title)}</details>` : ""}`;
  } else if (rs.view === "sources") {
    const used = (r.sources || []).filter((s) => s.used);
    const unused = (r.sources || []).filter((s) => !s.used);
    const vault = used.filter((s) => s.kind !== "web"), web = used.filter((s) => s.kind === "web");
    box.innerHTML = `<p class="hint">報告書で引用した資料です。${infoBtn("rs-sources")}</p>
      ${infoBody("rs-sources", `マウスを載せると引用した文、押すと元の文書を開きます${web.length ? "（外部は保存したページ。元のページへのリンクも出します）" : ""}。`)}
      ${web.length ? `<h3 class="rs-sub">社内資料（${vault.length}）</h3>` : ""}
      <div class="sources rs-sources">${vault.map((s) => sourceHtml(s, 0)).join("") || '<p class="hint">ありません。</p>'}</div>
      ${web.length ? `<h3 class="rs-sub">外部（${web.length}）</h3><div class="sources rs-sources">${web.map((s) => sourceHtml(s, 0)).join("")}</div>` : ""}
      ${unused.length ? `<h3 class="rs-sub">事実を抜き出したが本文で引用していない資料（${unused.length}）</h3><div class="sources rs-sources">${unused.map((s) => sourceHtml(s, 0)).join("")}</div>` : ""}`;
  } else if (!secs.length) {                     // 古い形式で節に分けられなかった報告書
    const body = r.report.includes("## 要旨") ? r.report.slice(r.report.indexOf("## 要旨")) : r.report;
    box.innerHTML = `<p class="hint">古い形式の報告書のため、節ごとの手直しはできません。</p><div class="answer rs-report">${rsRender(body)}</div>`;
  } else {
    const wide = window.matchMedia("(min-width: 1100px)").matches;
    box.innerHTML = `${rsChangesHtml(r)}<div class="rs-doc">
      <details class="rs-toc" ${wide ? "open" : ""}><summary>目次</summary><nav aria-label="報告書の目次" id="rs-toc"></nav></details>
      <div class="rs-secs">${secs.map(rsSectionHtml).join("")}
        <section class="rs-sec rs-src-sec" id="rs-sec-sources" data-key="sources"><div class="rs-sec-head"><h3>出典</h3></div>
          ${rsSourceList(r)}
        </section></div></div>`;
    rsRenderToc();
  }
  bindMessageEvents(box);
  rsTrackToc();
  if (rs.flashKeys.length && rs.view === "report") {      // 調べ直しで入れ替わった節
    const els = rs.flashKeys.map((k) => document.getElementById(`rs-sec-${k}`)).filter(Boolean);
    els.forEach((el) => el.classList.add("flash", "rs-renewed"));
    const first = els.find((el) => el.dataset.key !== "summary") || els[0];
    if (first) first.scrollIntoView({ block: "start", behavior: "smooth" });
  }
  rs.flashKeys = [];
  rsTraceMark();
}

function rsSourceList(r) {                // 報告書の末尾の出典: 社内資料と外部（URL・サイト・種類・取得日）に分ける
  const used = (r.sources || []).filter((s) => s.used);
  const vault = used.filter((s) => s.kind !== "web"), web = used.filter((s) => s.kind === "web");
  const vl = `<ul class="rs-src-list">${vault.map((s) => `<li><span class="cite" data-ref="${esc(s.ref)}" tabindex="0">${esc(s.ref)}</span>
    ${s.sensitivity === "public" ? "" : '<span class="badge internal">秘</span> '}${esc(s.doc_title)} <span class="muted">${esc(s.locator && s.locator !== s.doc_title ? s.locator : "")}</span></li>`).join("") || "<li>（なし）</li>"}</ul>`;
  if (!web.length) return vl;
  return `<h4 class="rs-src-h">社内資料</h4>${vl}<h4 class="rs-src-h">外部</h4><ul class="rs-src-list">${web.map((s) => `<li>
    <span class="cite web" data-ref="${esc(s.ref)}" tabindex="0">${esc(s.ref)}</span> ${esc(s.doc_title)}
    <span class="rs-site st-${esc(s.site_type || "other")}">${esc(s.site_type_label || "")}</span>
    <span class="muted">${s.file ? "依頼で渡したファイル" : esc(s.site || "")}${s.fetched ? `・取得 ${esc(s.fetched)}` : ""}${s.published ? `・公開 ${esc(s.published)}` : ""}</span>
    ${s.url ? `<a class="rs-url" href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(clip(s.url.replace(/^https?:\/\//, ""), 70))} ↗</a>` : ""}</li>`).join("")}</ul>`;
}

function rsRenderToc() {
  const nav = $("#rs-toc");
  if (!nav) return;
  const secs = (rs.detail.research.body || {}).sections || [];
  nav.innerHTML = secs.map((x) => `<a href="#rs-sec-${esc(x.key)}" data-key="${esc(x.key)}">${esc(x.heading)}${x.edited || x.rewritten ? ' <span class="rs-toc-ed" title="直した節">✎</span>' : ""}</a>`).join("")
    + '<a href="#rs-sec-sources" data-key="sources">出典</a>';
  rsTocActive();
}

function rsTocActive() {
  const pane = $("#rs-view");
  const nav = $("#rs-toc");
  if (!nav || !pane) return;
  const top = pane.getBoundingClientRect().top + 90;
  let cur = null;
  for (const s of $$(".rs-secs .rs-sec")) { if (s.getBoundingClientRect().top <= top) cur = s.dataset.key; }
  cur = cur || (($(".rs-secs .rs-sec") || {}).dataset || {}).key;
  $$("a", nav).forEach((a) => a.classList.toggle("on", a.dataset.key === cur));
}

let rsTocTicking = false;
function rsTrackToc() {
  const pane = $("#rs-view");
  if (pane.dataset.tocBound) return;
  pane.dataset.tocBound = "1";
  pane.addEventListener("scroll", () => {
    if (rsTocTicking) return;
    rsTocTicking = true;
    requestAnimationFrame(() => { rsTocTicking = false; rsTocActive(); });
  });
}

function rsSectionHtml(x) {
  const r = rs.detail.research;
  const key = esc(x.key);
  const editing = rs.editKey === x.key;
  const renewed = r.changes && r.changes.to === r.version && (r.changes.renewed || []).includes(x.key);
  const badge = (x.rewritten ? `<span class="rs-badge re" title="指示「${esc(x.instruction || "")}」で LLM が書き直した節">書き直し済み</span>`
    : x.edited ? '<span class="rs-badge ed" title="人が手直しした節（〔出典なし〕の印は付けていません）">手直し済み</span>' : "")
    + (renewed && !x.edited && !x.rewritten ? `<span class="rs-badge nw" title="第 ${r.version} 版で、新しい事実を入れて書き直した節">🆕 第 ${r.version} 版で更新</span>` : "");
  const canRewrite = x.kind === "summary" || x.kind === "period" || (x.kind === "aspect" && x.facts > 0);
  const locked = RS_ACTIVE.includes(r.status);              // 調べ直し・追調査の途中
  const canRerun = !locked && x.kind === "aspect" && x.aspect && (r.plan.aspects || []).some((a) => a.id === x.aspect);
  const unit = rsUnit(r);
  const tools = editing || x.busy ? "" : locked ? `<span class="rs-tools">
      <button class="btn small" data-copy="${key}" type="button" title="この節の文と出典をクリップボードに写す">写す</button></span>` : `<span class="rs-tools">
      ${canRerun ? `<button class="btn small" data-rerun="${esc(x.aspect)}" type="button" title="この${esc(unit)}の事実を集め直し、この節と要旨を書き直します">調べ直す</button>` : ""}
      <button class="btn small" data-edit="${key}" type="button" title="この節の文を直す">直す</button>
      ${canRewrite ? `<button class="btn small" data-rewrite="${key}" type="button" title="指示を添えて LLM に書き直させる（LLM 1 回）">書き直す</button>` : ""}
      <button class="btn small" data-copy="${key}" type="button" title="この節の文と出典をクリップボードに写す">写す</button>
      ${x.edited || x.rewritten ? `<button class="btn small" data-revert="${key}" type="button" title="直す前の文に戻す">戻す</button>` : ""}</span>`;
  let body;
  if (editing && rs.editMode === "edit") {
    body = `<textarea class="rs-edit-text" rows="${Math.min(18, Math.max(5, x.text.split("\n").length + 2))}" aria-label="「${esc(x.heading)}」の本文">${esc(x.text)}</textarea>
      <div class="rs-edit-acts"><button class="btn primary small" data-save="${key}" type="button">保存</button>
        <button class="btn small" data-cancel type="button">取り消し</button>
        ${infoBtn("rs-edit")}${infoBody("rs-edit", "出典の番号 [S1]・[W1] を残すと出典として数えます（知らない番号は消します）。Ctrl＋Enter で保存・Esc で取り消し。", "span")}</div>`;
  } else {
    body = (editing ? "" : rsWrongBand(x, locked) + rsSecTimeup(x, canRerun, unit)) + rsSecBody(x);
    if (editing && rs.editMode === "rewrite") {
      body += `<div class="rs-rewrite">
        <input type="text" class="rs-rw-text" placeholder="どう書き直しますか（例: 短く・箇条書きに・結論を先に）" maxlength="300" aria-label="書き直しの指示">
        <div class="rs-rw-hints">${RS_REWRITE_HINTS.map((h) => `<button class="pick" type="button" data-hint="${esc(h)}">${esc(h)}</button>`).join("")}</div>
        <div class="rs-edit-acts"><button class="btn primary small" data-go="${key}" type="button">書き直す</button>
          <button class="btn small" data-cancel type="button">取り消し</button>
          <span class="muted">${r.sensitivity === "public" ? "" : "社外秘を含むためローカル LLM で"}書き直します（LLM 1 回・調査の回数には数えません）。元の文に戻せます。</span></div></div>`;
    }
  }
  if (!editing && !x.busy && !locked && (x.candidates || []).length) body += rsCandsHtml(x);
  if (!editing && !locked && x.outdated && (x.edited || x.rewritten)) body += '<div class="rs-outdated">ⓘ 更新で節が変わりましたが、この要旨は手直し済みのため書き直していません。「書き直す」でいまの節から書き直せます。</div>';
  if (x.busy) body += '<div class="rs-busy" role="status">✍ 書き直しています…（終わると入れ替わります）</div>';
  if (x.error) body += `<div class="warn-text">⚠ ${esc(x.error)}</div>`;
  return `<section class="rs-sec ${x.busy ? "busy" : ""} ${editing ? "editing" : ""}" id="rs-sec-${key}" data-key="${key}">
    <div class="rs-sec-head"><h3>${esc(x.heading)}</h3>${rsTrustHtml(x)}${badge}${tools}</div>${body}</section>`;
}

// ---- 根拠マップ（報告書。v0.18.0）: 文 → 使った事実 → 引用 → 文書の場所。節ごとの確かさ・人の確かめ
const RS_HOW = {
  llm: "執筆のとき LLM が文に付けた事実の番号から出しています。",
  ref: "この文には事実の番号が無いため（手直しした文など）、出典の番号が同じ事実のうち、文とよく重なるものを出しています。",
  none: "この文には出典がありません。資料で確かめてください。",
  cell: "表のマスの値です。対象と項目が合い、マスの出典の番号にある事実を出しています。",
  section: "この節で使った事実です。",
};

function rsSentBody(x) {                   // 文を押せる本文（誤りの事実を使った文は黄色の印）
  const sents = x.sents || [];
  return rsRender(x.marked).replace(/(\d+)/g, (m, i) => {
    const s = sents[Number(i)] || {};
    const tip = s.wrong ? "誤りの印の付いた事実を使っている文です。押すと根拠をたどれます"
      : s.how === "none" ? "出典の無い文です" : "押すと、この文の根拠（事実・引用・文書の場所）をたどれます";
    return `<span class="rs-sent${s.wrong ? " wrong" : ""}${s.checked ? " checked" : ""}" data-si="${i}" tabindex="0" role="button" title="${tip}">`;
  }).replace(//g, "</span>");
}

function rsSecBody(x) {                    // 節の本文（表・文を押せる本文）
  if (x.kind === "table") return rsTableHtml(x.text, false);
  return `<div class="answer rs-sec-body">${x.marked ? rsSentBody(x) : rsRender(x.text)}</div>`;
}

function rsTrustHtml(x) {                  // 節の見出しの横: 出典の数（社内・外部）・食い違い・推定・人の確かめ
  const t = x.trust;
  if (!t) return "";
  const lvl = t.wrong ? "bad" : !t.sources ? "none" : t.conflicts || t.estimates ? "mid" : "ok";
  const parts = [`出典 ${t.sources}${t.external ? `（社内 ${t.internal}・外部 ${t.external}）` : ""}`];
  if (t.conflicts) parts.push(`食い違い ${t.conflicts}`);
  if (t.estimates) parts.push(`推定 ${t.estimates}`);
  if (t.checked) parts.push(`人が確かめた ${t.checked}`);
  if (t.wrong) parts.push(`誤り ${t.wrong}`);
  const tip = `この節の確かさ: ${parts.join("・")}。押すと、この節で使った事実 ${t.facts.length} 件を出します`;
  return `<button class="rs-trust t-${lvl}" type="button" data-trust="${esc(x.key)}" title="${esc(tip)}"><i aria-hidden="true"></i>${esc(parts.join("・"))}</button>`;
}

function rsWrongBand(x, locked) {          // 誤りの事実を使った節の上の帯
  const t = x.trust || {};
  if (!t.wrong || x.busy) return "";
  const prog = ["table", "timeline"].includes(x.kind);
  // ほかの調査で付いた誤りの印（事実の台帳 v0.20.0）: 誰が・どの調査で・いつ
  const lws = (t.wrong_ids || []).map((i) => (((rs.detail.facts || []).find((f) => f.id === i) || {}).ledger || {}).wrong).filter(Boolean);
  const lw = lws[0];
  const other = lw ? `・うち ${lws.length} 件は、ほかの調査「${esc(clip(lw.title, 20))}」で ${esc(lw.by)} が誤りと印（${esc(rsWhen(lw.at))}）` : "";
  return `<div class="rs-wrong-band" role="note"><span>⚠ 誤りの事実を使っています（${t.wrong} 件${other}）</span>
    ${locked ? "" : `<button class="btn small" type="button" data-fixwrong="${esc(x.key)}">${prog ? `この${x.kind === "table" ? "表" : "年表"}を組み直す` : "この節を書き直す"}</button>`}
    <span class="muted">${prog ? `誤りの事実を除いてプログラムで組み直します（LLM 0 回${x.edited ? "。手直しは消えます" : ""}）` : "誤りの事実を除いて書き直します（LLM 1 回）"}</span></div>`;
}

function rsChecker() { return String(store("dv-checker") || "").trim(); }

function rsCheckMarks(f, acts) {          // 事実の印: 人が確かめた（誰・いつ）・誤り（誰・いつ）と、その操作
  const out = [];
  const lg = f.ledger || {};
  const lw = lg.wrong;                     // ほかの調査で付いた誤りの印（事実の台帳 v0.20.0）
  if (f.adopted) out.push(`<span class="rs-f-chk" title="引用を本文で機械的に確かめられなかった事実を、人が資料と見比べて使うことにしました">✔ 人が確かめた（${esc(f.checked_by)}・${esc(rsWhen(f.checked_at))}）</span>`
    + (acts ? ` <button class="link-btn" type="button" data-fadopt="${esc(f.id)}" data-undo="1">取り消す</button>` : ""));
  if (lw && lw.skipped) {
    out.push(`<span class="rs-f-skip" title="ほかの調査「${esc(lw.title)}」で ${esc(lw.by)} が誤りと印を付けた事実ですが、この調査では誤りではないとしました（この調査の材料に使います）">ほかの調査で誤りの印 → この調査では誤りではない（${esc(lw.skip_by || "")}・${esc(rsWhen(lw.skip_at))}）</span>`
      + (acts ? ` <button class="link-btn" type="button" data-fkeep="${esc(f.id)}" data-undo="1">取り消す</button>` : ""));
  } else if (f.wrong) {
    out.push(`<span class="rs-f-wrong" title="人が誤りと印を付けた事実です。執筆・書き直しの材料から外します。印は事実の台帳に付くので、同じ事実を使うほかの調査でも同じ印になります">誤り（${lw ? `ほかの調査「${esc(clip(lw.title, 16))}」で ` : ""}${esc(f.wrong_by)}・${esc(rsWhen(f.wrong_at))}）</span>`);
  }
  if (acts && f.verified && !f.excluded) {
    if (lw && !lw.skipped) {
      out.push(`<button class="rs-f-act" type="button" data-fkeep="${esc(f.id)}" title="この調査では誤りではない: この調査だけ印を外して材料に使います（ほかの調査の印はそのまま）">この調査では誤りではない</button>`);
      out.push(`<button class="rs-f-act on" type="button" data-fwrong="${esc(f.id)}" data-undo="1" title="誤りの印を外します（同じ事実を使うすべての調査で外れます）">誤りを外す（すべての調査で）</button>`);
    } else if (!lw) {
      const all = lg.uses > 1 ? `（同じ事実を使うほかの調査 ${lg.uses - 1} 件${f.wrong ? "でも外れます" : "にも伝わります"}）` : "";
      out.push(`<button class="rs-f-act${f.wrong ? " on" : ""}" type="button" data-fwrong="${esc(f.id)}" data-undo="${f.wrong ? 1 : 0}"
        title="${f.wrong ? `誤りの印を外します${all}` : `この事実は誤り。使った文に黄色の印を付け、材料から外します${all}`}">${f.wrong ? "誤りを外す" : "誤り"}</button>`);
    }
  }
  if (lw) out.push(`<div class="rs-f-orig" title="印を付けた調査での主張と見比べて、この調査でも誤りか確かめてください">「${esc(clip(lw.title, 20))}」での主張: ${esc(clip(lw.claim, 80))}</div>`);
  return out.join(" ");
}

function rsLedgerTag(f) {                  // 事実の台帳の印: 元の文書が変わった・ほかの調査で人が確かめた（落ちた事実）
  const lg = f.ledger || {};
  return (lg.changed ? `<span class="rs-f-chg" title="同じフォルダ・同じ名前の新しい文書「${esc(lg.changed.title)}」の本文に、この引用が見つかりません。報告書を更新すると、新しい文書から事実を集め直します">↺ 元の文書が変わった</span> ` : "")
    + (lg.checked && !f.verified ? `<span class="rs-f-chk other" title="ほかの調査「${esc(lg.checked.title)}」で ${esc(lg.checked.by)} が資料と見比べて確かめた事実です。この調査で使うかは、見比べて［使う］で決めます（自動では使いません）">✔ ほかの調査で ${esc(lg.checked.by)} が確かめた</span> ` : "");
}

// 読みの使い回し（v0.26.0）: 前の調査の読み（同じ問い・同じ形・同じ LLM）を使った事実。{at, research_id, title, model}
function rsReuse(f) { const u = (f.data || {}).reuse; return u && u.at ? u : null; }
function rsReuseText(u) {
  return `${fmtDate(u.at).slice(0, 10)} の調査${u.title ? `「${clip(u.title, 24)}」` : ""}で読んだ（同じ LLM）`;
}
function rsReuseTag(f) {
  const u = rsReuse(f);
  return u ? `<span class="rs-f-reuse" title="${esc(rsReuseText(u))}。この段落は今回 LLM で読み直さず、前の読みを使いました（引用は今の本文で確かめ直しています${u.model ? `・モデル ${esc(u.model)}` : ""}）">♻ 前の読み</span> ` : "";
}

function rsNear(f) {                       // 近い引用（v0.19.0）: {score, llm, span, why, used}
  const n = (f.data || {}).near;
  return n && n.span ? n : null;
}
const RS_NEAR_WHY = { num: "数字が違う", neg: "打ち消しが違う" };
function rsNearTag(f) {                    // 事実の一覧の印: 近い引用で使った・近いが落とした
  const n = rsNear(f);
  if (!n) return "";
  if (n.used || f.adopted) return `<span class="rs-f-near" title="LLM の引用が本文と少し違ったため、本文の言葉に差し替えて使いました。LLM の言葉:「${esc(clip(n.llm, 80))}」">近い引用</span> `;
  return `<span class="rs-f-near near-drop" title="本文に近い所があります（近さ ${n.score.toFixed(2)}${n.why ? `・${RS_NEAR_WHY[n.why] || ""}` : ""}）">近い${n.why ? `・${RS_NEAR_WHY[n.why] || ""}` : ""}</span> `;
}
function rsNearText(o, n) {                // 資料の本文の抜き出しの中で、近い区間に印
  const text = o.text || "";
  const i = n && n.span ? text.indexOf(n.span) : -1;
  if (i < 0) return esc(text || "（本文を読めませんでした）");
  return `${esc(text.slice(0, i))}<mark>${esc(n.span)}</mark>${esc(text.slice(i + n.span.length))}`;
}

function rsDroppedHtml(list, title) {     // 確かめで落ちた事実: LLM の引用と資料の本文を見比べ、正しければ［使う］
  // 近い引用（本文に近い所がある）を先頭に。数字・打ち消しが違うものは、人が拾うことが少ないのでその後
  // ほかの調査で人が確かめた事実（事実の台帳）をいちばん先頭に
  const near = (f) => (f.adopted ? -9 : ((f.ledger || {}).checked ? 10 : 0) + (rsNear(f) ? rsNear(f).score - (rsNear(f).why ? 1 : 0) : -9));
  list = [...list].sort((a, b) => near(b) - near(a));
  return `<div class="rs-who"><label for="rs-checker">確かめる人</label>
      <input type="text" id="rs-checker" maxlength="40" value="${esc(rsChecker())}" placeholder="名前（空ならこの PC のログイン名）" autocomplete="name"></div>
    <ul class="rs-drops">${list.map((f) => {
      const o = f.original || {};
      const n = rsNear(f);
      const lc = !f.adopted && (f.ledger || {}).checked;
      return `<li class="${f.adopted ? "adopted" : ""}${n && !f.adopted ? " near" : ""}${lc ? " other-checked" : ""}">
        ${lc ? `<div class="rs-drop-other">✔ ほかの調査「${esc(clip(lc.title, 24))}」で <b>${esc(lc.by)}</b> が確かめた（${esc(rsWhen(lc.at))}）— 見比べて正しければ［使う］</div>` : ""}
        <div class="rs-drop-claim">${rsLedgerTag({ ...f, ledger: { ...(f.ledger || {}), checked: null } })}${rsNearTag(f)}${title ? `<span class="rs-f-aspect">${esc(title[f.group || f.aspect] || "")}</span> ` : ""}${f.origin === "web" ? '<span class="rs-f-web">🌐 外部</span> ' : ""}${esc(f.claim)}</div>
        <div class="rs-drop-cmp">
          <div><div class="rs-drop-k">LLM の引用</div><q>${esc(n ? n.llm : f.quote)}</q></div>
          <div><div class="rs-drop-k">資料の本文（${n ? "印は近い所。使うと、引用はこの言葉になります" : "いちばん近いところ"}）— <button class="link-btn" type="button" data-fopen="${esc(f.id)}">${esc(clip(f.origin === "web" ? f.doc_title : factPlace(f), 40))}</button></div>
            <p>${o.head ? "…" : ""}${rsNearText(o, n)}${o.tail ? "…" : ""}</p></div>
        </div>
        <div class="rs-drop-acts">${f.adopted ? rsCheckMarks(f, true)
          : `<button class="btn small" type="button" data-fadopt="${esc(f.id)}" title="資料と見比べて正しければ。次に節を書き直すときから使います">使う</button>`}</div></li>`;
    }).join("")}</ul>`;
}

function rsTraceList() {                   // 前の文・次の文へ移るための、報告書の文の並び
  const secs = rs.ver && rs.ver.mode === "old" ? ((rs.ver.data.body || {}).sections || []) : ((rs.detail.research.body || {}).sections || []);
  return secs.flatMap((x) => (x.sents || []).map((s, i) => ({ key: x.key, si: i })));
}

async function rsOpenTrace(q, reveal = true) {   // q: {key, si} 文・{key, cell} 表のマス・{key} 節
  const r = rs.detail.research;
  const ver = rs.ver && rs.ver.mode === "old" ? rs.ver.n : null;
  const qs = new URLSearchParams({ section: q.key });
  if (q.si != null) qs.set("sentence", q.si);
  if (q.cell) qs.set("cell", q.cell);
  if (ver) qs.set("version", ver);
  const out = await api(`/api/research/${r.id}/trace?${qs}`);
  if (out.error) { toast(out.error); return; }
  rs.trace = { ...q, data: out };
  rsRenderTrace();
  if (reveal) rsRevealTraced();
}

function rsRevealTraced() {                 // たどっている文・マスを見える所へ（狭い画面では下の欄に隠れないよう上へ）
  const el = $(".rs-sent.on, .rs-ctable td.on, .rs-trust.on");
  if (el) el.scrollIntoView({ block: matchMedia("(max-width: 1100px)").matches ? "start" : "nearest", behavior: "smooth" });
}

function rsCloseTrace() {
  rs.trace = null;
  rsRenderTrace();
}

function rsTraceMark() {                    // 本文で、いまたどっている文・マス・節に印
  $$(".rs-sent.on, .rs-trust.on, .rs-ctable td.on").forEach((el) => el.classList.remove("on"));
  const t = rs.trace;
  if (!t) return;
  const sec = document.getElementById(`rs-sec-${t.key}`);
  let el = null;
  if (t.si != null && sec) el = sec.querySelector(`.rs-sent[data-si="${t.si}"]`);
  else if (t.cell) el = (sec || document).querySelector(`.rs-ctable td[data-cell="${t.cell}"]`);
  else if (sec) el = sec.querySelector(".rs-trust");
  if (el) el.classList.add("on");
}

function rsRenderTrace() {
  const box = $("#rs-trace");
  const t = rs.trace;
  $("#rs-view").classList.toggle("tracing", !!t);
  rsTraceMark();
  if (!t) { box.classList.add("hidden"); box.innerHTML = ""; return; }
  const d = t.data, s = d.sentence || {}, sec = d.section || {};
  const refs = [...new Set(d.facts.map((f) => f.ref || f.place.doc_id))];
  const color = (f) => EvidenceMap.COLORS[refs.indexOf(f.ref || f.place.doc_id) % EvidenceMap.COLORS.length];
  const list = rsTraceList();
  const pos = t.si != null ? list.findIndex((x) => x.key === t.key && x.si === t.si) : -1;
  const old = rs.ver && rs.ver.mode === "old";
  const head = s.how === "section" ? `節「${esc(sec.heading)}」で使った事実 ${d.facts.length} 件`
    : s.how === "cell" ? `表のマス「${esc(s.label)}」` : `文（節「${esc(sec.heading)}」の ${Number(s.n) + 1} 文目）`;
  const tr = sec.trust || {};
  box.innerHTML = `<div class="rs-tr-head">
      <b>根拠をたどる</b><span class="muted">LLM 0 回</span><span class="spacer"></span>
      ${pos >= 0 ? `<button class="btn small" type="button" data-trgo="${pos - 1}" ${pos <= 0 ? "disabled" : ""} aria-label="前の文">‹</button>
        <button class="btn small" type="button" data-trgo="${pos + 1}" ${pos >= list.length - 1 ? "disabled" : ""} aria-label="次の文">›</button>` : ""}
      <button class="btn small" type="button" id="rs-tr-close" aria-label="根拠の欄を閉じる">閉じる</button></div>
    <div class="rs-tr-scroll">
    <div class="rs-tr-sent"><div class="rs-tr-k">${head}</div>${s.text ? `<div class="rs-tr-st">${rsInline(s.text)}</div>` : ""}
      ${s.how === "section" ? `<div class="rs-tr-st muted">出典 ${tr.sources || 0}（社内 ${tr.internal || 0}・外部 ${tr.external || 0}）・食い違い ${tr.conflicts || 0}・推定 ${tr.estimates || 0}・人が確かめた ${tr.checked || 0}・誤り ${tr.wrong || 0}</div>` : ""}</div>
    <p class="rs-tr-how">${esc(RS_HOW[s.how] || "")}</p>
    ${d.facts.length ? `<ol class="rs-tr-map">${d.facts.map((f, i) => {
      const p = f.place, a = p.around || {};
      const web = f.origin === "web";
      return `<li class="rs-tr-chain${f.wrong ? " wrong" : ""}" style="--c:${color(f)}">
        <div class="rs-tr-node fact"><div class="rs-tr-k">事実${f.ref ? ` <span class="cite${web ? " web" : ""}" data-ref="${esc(f.ref)}">${esc(f.ref)}</span>` : ""}${web ? ' <span class="rs-f-web">🌐 外部</span>' : ""}</div>
          <div class="rs-tr-claim">${rsLedgerTag(f)}${esc(f.claim)}</div>${f.same ? `<div class="rs-tr-same muted">ほかの観点でも同じ事実が ${f.same} 件見つかりました（印はまとめて付きます）</div>` : ""}
          <div class="rs-tr-marks">${rsCheckMarks(f, !old)}</div>
          ${(f.ledger || {}).key ? `<button class="link-btn rs-tr-lg" type="button" data-lgkey="${esc(f.ledger.key)}" title="事実の台帳で、この事実を使っている報告書と印を見る">📒 台帳で見る${f.ledger.uses > 1 ? `（${f.ledger.uses} 件の調査で使用）` : ""}</button>` : ""}</div>
        <div class="rs-tr-edge" aria-hidden="true"><i></i></div>
        <button class="rs-tr-node quote" type="button" data-tropen="${i}" title="押すと、文書のこの場所を開きます">
          <span class="rs-tr-k">引用${a.found ? "" : '<span class="rs-tr-nf">本文にそのままは無い引用</span>'}${rsNear(f) ? ' <span class="rs-f-near">〔近い引用〕</span>' : ""}</span>
          <span class="rs-tr-q">${esc(a.before || "")}${a.hit ? `<mark>${esc(a.hit)}</mark>` : ""}${esc(a.after || "")}</span>
          ${a.found ? "" : `<span class="rs-tr-lq">LLM の引用:「${esc(clip(f.quote, 120))}」</span>`}
          ${rsNear(f) ? `<span class="rs-tr-lq">LLM の言葉:「${esc(clip(rsNear(f).llm, 120))}」— 本文と少し違ったため、本文の言葉に差し替えました（近さ ${rsNear(f).score.toFixed(2)}）</span>` : ""}
          ${rsReuse(f) ? `<span class="rs-tr-reuse">♻️ ${esc(rsReuseText(rsReuse(f)))} — 今回は読み直さず、引用を今の本文で確かめ直しました</span>` : ""}</button>
        <div class="rs-tr-edge" aria-hidden="true"><i></i></div>
        <button class="rs-tr-node place" type="button" data-tropen="${i}" title="押すと、文書を開きます">
          <span class="rs-tr-k">文書の場所</span>
          <span class="rs-tr-doc">${web ? "🌐" : "📄"} ${esc(p.doc_title)}</span>
          <span class="muted rs-tr-loc">${esc([web ? (p.file ? "依頼で渡したファイル" : p.site) : p.folder, p.locator && p.locator !== p.doc_title ? p.locator : "",
            p.page ? `${p.page} ページ` : "", web && p.fetched ? `取得 ${p.fetched}` : ""].filter(Boolean).join("・"))}</span></button></li>`;
    }).join("")}</ol>` : '<p class="hint">この文に結び付いた事実はありません。</p>'}
    ${old ? '<p class="hint">前の版を表示しています。事実の印（誤り・人が確かめた）は、いまの印です。</p>' : ""}</div>`;
  box.classList.remove("hidden");
  bindMessageEvents(box);
}

async function rsCheckFact(fid, kind, undo) {   // 人の確かめ: kind = adopt・wrong・keep（この調査では誤りではない）
  const r = rs.detail.research;
  const out = await api(`/api/research/${r.id}/facts/${encodeURIComponent(fid)}/${kind}`, { undo: !!undo, by: rsChecker() });
  if (out.error) { toast(out.error); return; }
  const f = out.facts.find((x) => x.id === fid) || {};
  rs.detail = { ...rs.detail, research: out.research, facts: out.facts, log: out.log };
  if (rs.ver) { rs.ver = null; renderResearchHead(); }
  renderRsViewBody();
  rsRenderStatline();
  if (rs.trace) {
    const q = { key: rs.trace.key, si: rs.trace.si, cell: rs.trace.cell };
    if (q.si == null) delete q.si;
    if (!q.cell) delete q.cell;
    rsOpenTrace(q, false);
  }
  const others = Math.max(0, ((f.ledger || {}).uses || 1) - 1);
  toast(kind === "adopt" ? (undo ? "使うのを取り消しました" : `「${clip(f.claim || "", 20)}」を使います（${f.checked_by}・次に節を書き直すときから）`)
    : kind === "keep" ? (undo ? "取り消しました。ほかの調査の誤りの印を、この調査にも付けました" : "この調査では誤りではないとしました（ほかの調査の印はそのままです）")
    : undo ? `誤りの印を外しました${others ? `（同じ事実を使うほかの調査 ${others} 件でも外れました）` : ""}`
    : `誤りの印を付けました。使った文に黄色の印が付きます${others ? `（同じ事実を使うほかの調査 ${others} 件にも伝わりました）` : ""}`);
}

async function rsFixWrong(key, btn) {       // 誤りの事実を除いて書き直す（表・年表は組み直す）
  const r = rs.detail.research;
  const x = rsSection(key);
  if (x && ["table", "timeline"].includes(x.kind) && x.edited && !confirm("手直しした表です。組み直すと手直しは消えます。組み直しますか？")) return;
  if (btn) btn.disabled = true;
  const out = await api(`/api/research/${r.id}/sections/${encodeURIComponent(key)}/rewrite`, { wrong: true });
  if (btn) btn.disabled = false;
  if (!rsApply(out)) return;
  const y = rsSection(key);
  if (y) rsReplaceSection(y);
  if (y && y.busy) {
    toast("誤りの事実を除いて書き直しています（LLM 1 回）");
    clearTimeout(rs.timer);
    rs.timer = setTimeout(() => { if (rs.current === r.id) openResearch(r.id, true); }, 1200);
  } else {
    toast("誤りの事実を除いて組み直しました");
  }
}

$("#rs-trace").addEventListener("click", (ev) => {
  const t = rs.trace;
  if (!t) return;
  if (ev.target.closest("#rs-tr-close")) { rsCloseTrace(); return; }
  const go = ev.target.closest("[data-trgo]");
  if (go) { const x = rsTraceList()[Number(go.dataset.trgo)]; if (x) rsOpenTrace(x); return; }
  const op = ev.target.closest("[data-tropen]");
  if (op) {
    const f = t.data.facts[Number(op.dataset.tropen)];
    if (f) openSource({ ...f.place, ref: f.ref });
    return;
  }
  const w = ev.target.closest("[data-fwrong]");
  if (w) { rsCheckFact(w.dataset.fwrong, "wrong", w.dataset.undo === "1"); return; }
  const k = ev.target.closest("[data-fkeep]");
  if (k) { rsCheckFact(k.dataset.fkeep, "keep", k.dataset.undo === "1"); return; }
  const lk = ev.target.closest("[data-lgkey]");
  if (lk) { showLedger({ openKey: lk.dataset.lgkey }); return; }
  const a = ev.target.closest("[data-fadopt]");
  if (a) rsCheckFact(a.dataset.fadopt, "adopt", a.dataset.undo === "1");
});

function rsBodyTraceClick(ev) {            // 報告書の本文から: 文・節の確かさ・表のマス・事実の操作（処理したら true）
  const r = rs.detail && rs.detail.research;
  if (!r) return false;
  const fw = ev.target.closest("[data-fwrong]");
  if (fw) { rsCheckFact(fw.dataset.fwrong, "wrong", fw.dataset.undo === "1"); return true; }
  const fa = ev.target.closest("[data-fadopt]");
  if (fa) { rsCheckFact(fa.dataset.fadopt, "adopt", fa.dataset.undo === "1"); return true; }
  const fk = ev.target.closest("[data-fkeep]");
  if (fk) { rsCheckFact(fk.dataset.fkeep, "keep", fk.dataset.undo === "1"); return true; }
  const ls = ev.target.closest("[data-lgshow]");          // 報告書の帯から、事実の台帳へ（この調査・その印で絞る）
  if (ls) { showLedger({ mark: ls.dataset.lgshow, research: r.id, researchLabel: r.title || r.theme }); return true; }
  const ld = ev.target.closest("[data-lgdrop]");          // 落ちた事実（ほかの調査で人が確かめた分が先頭）
  if (ld) {
    rs.view = "facts"; rs.dropOpen = true;
    $$("#rs-body [data-view]").forEach((b) => { const on = b.dataset.view === "facts"; b.classList.toggle("on", on); b.setAttribute("aria-selected", String(on)); });
    renderRsViewBody();
    $(".rs-dropped")?.scrollIntoView({ block: "start", behavior: "smooth" });
    return true;
  }
  const fo = ev.target.closest("[data-fopen]");
  if (fo) {
    const f = rs.detail.facts.find((y) => y.id === fo.dataset.fopen);
    if (f) openSource({ kind: f.origin === "web" ? "web" : "chunk", doc_id: f.doc_id, chunk_id: f.chunk_id, page: f.page, site: f.site, url: f.url });
    return true;
  }
  const fix = ev.target.closest("[data-fixwrong]");
  if (fix) { rsFixWrong(fix.dataset.fixwrong, fix); return true; }
  const tb = ev.target.closest("[data-trust]");
  if (tb) { rsOpenTrace({ key: tb.dataset.trust }); return true; }
  if (ev.target.closest(".cite, a, button, input, textarea, select")) return false;
  const sent = ev.target.closest(".rs-sent");
  if (sent) {
    const sec = sent.closest(".rs-sec");
    if (sec) { rsOpenTrace({ key: sec.dataset.key, si: Number(sent.dataset.si) }); return true; }
  }
  const cell = ev.target.closest(".rs-ctable td[data-cell]");
  if (cell) {
    const sec = cell.closest(".rs-sec");
    rsOpenTrace({ key: sec ? sec.dataset.key : "table", cell: cell.dataset.cell });
    return true;
  }
  return false;
}

function rsSection(key) { return (((rs.detail || {}).research || {}).body || {}).sections?.find((x) => x.key === key); }

function rsReplaceSection(x) {
  const el = document.getElementById(`rs-sec-${x.key}`);
  if (!el) return null;
  el.insertAdjacentHTML("afterend", rsSectionHtml(x));
  const next = el.nextElementSibling;
  el.remove();
  bindMessageEvents(next);
  rsTraceMark();
  return next;
}

function rsRefreshReport(prev) {          // 書き直しを待つ間: 変わった節だけを描き直す（直している節はそのまま）
  const r = rs.detail.research;
  renderResearchHead();
  const before = Object.fromEntries((((prev || {}).body || {}).sections || []).map((x) => [x.key, x]));
  for (const x of (r.body || {}).sections || []) {
    const p = before[x.key];
    if (p && JSON.stringify(p) === JSON.stringify(x)) continue;
    if (p && p.busy && !x.busy) toast(x.error ? `「${clip(x.heading, 20)}」は書き直せませんでした` : `「${clip(x.heading, 20)}」を書き直しました`);
    if (rs.editKey !== x.key) rsReplaceSection(x);
  }
  rsRenderStatline(); rsRenderToc(); renderUpdateBand();      // 範囲に増えた文書は開き直すたびに確かめる
  rsTraceMark();
}

function rsApply(out) {                    // 節を直した結果（サーバーの最新）を画面に入れる
  if (out.error) { toast(out.error); return false; }
  rs.detail.research = out.research;
  rsRenderStatline(); rsRenderToc();
  return true;
}

async function rsCopy(text) {             // http（社内 LAN）でもクリップボードへ写せるように、古い方法も使う
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch (e) { /* 下の方法で */ }
  const ta = document.createElement("textarea");
  ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
  ta.remove();
  return ok;
}

async function rsSectionAction(ev) {
  const r = rs.detail && rs.detail.research;
  if (!r) return;
  const t = ev.target.closest("[data-edit], [data-rewrite], [data-copy], [data-revert], [data-save], [data-cancel], [data-go], [data-hint]");
  if (!t) return;
  const sec = t.closest(".rs-sec");
  const key = sec ? sec.dataset.key : "";
  const x = rsSection(key);
  if (!x) return;
  if (t.dataset.edit !== undefined || t.dataset.rewrite !== undefined) {
    const was = rs.editKey && rs.editKey !== key ? rsSection(rs.editKey) : null;
    rs.editKey = key; rs.editMode = t.dataset.edit !== undefined ? "edit" : "rewrite";
    if (was) rsReplaceSection(was);
    const el = rsReplaceSection(x);
    const input = el && el.querySelector(".rs-edit-text, .rs-rw-text");
    if (input) { input.focus(); if (input.tagName === "TEXTAREA") input.setSelectionRange(0, 0); }
  } else if (t.dataset.cancel !== undefined) {
    rs.editKey = null; rsReplaceSection(x);
  } else if (t.dataset.hint !== undefined) {
    const input = sec.querySelector(".rs-rw-text");
    input.value = input.value.trim() ? `${input.value.trim()}・${t.dataset.hint}` : t.dataset.hint;
    input.focus();
  } else if (t.dataset.copy !== undefined) {
    const refs = [...new Set((x.text.match(/\[[SW]\d+\]/g) || []).map((m) => m.slice(1, -1)))];
    const srcs = refs.map((ref) => (r.sources || []).find((s) => s.ref === ref)).filter(Boolean)
      .map((s) => s.kind === "web" ? `[${s.ref}] ${s.doc_title}${s.site ? `（${s.site}）` : ""}${s.url ? ` ${s.url}` : ""}${s.fetched ? `（取得 ${s.fetched}）` : ""}`
        : `[${s.ref}] ${s.doc_title}${s.locator && s.locator !== s.doc_title ? ` ${s.locator}` : ""}`);
    const ok = await rsCopy(`${x.heading}\n${x.text}${srcs.length ? `\n\n出典:\n${srcs.join("\n")}` : ""}\n`);
    toast(ok ? `「${clip(x.heading, 20)}」を写しました（出典つき）` : "写せませんでした（文を選んでコピーしてください）");
  } else if (t.dataset.revert !== undefined) {
    if (rsApply(await api(`/api/research/${r.id}/sections/${encodeURIComponent(key)}/revert`, {}))) {
      rsReplaceSection(rsSection(key)); toast("直す前の文に戻しました");
    }
  } else if (t.dataset.save !== undefined) {
    const text = sec.querySelector(".rs-edit-text").value;
    t.disabled = true;
    const out = await api(`/api/research/${r.id}/sections/${encodeURIComponent(key)}`, { text });
    t.disabled = false;
    if (rsApply(out)) { rs.editKey = null; rsReplaceSection(rsSection(key)); toast("手直しを保存しました（戻すで元の文に戻せます）"); }
  } else if (t.dataset.go !== undefined) {
    const instruction = sec.querySelector(".rs-rw-text").value.trim();
    t.disabled = true;
    const out = await api(`/api/research/${r.id}/sections/${encodeURIComponent(key)}/rewrite`, { instruction });
    t.disabled = false;
    if (rsApply(out)) {
      rs.editKey = null; rsReplaceSection(rsSection(key));
      clearTimeout(rs.timer);
      rs.timer = setTimeout(() => { if (rs.current === r.id) openResearch(r.id, true); }, 1200);
    }
  }
}

$("#rs-body").addEventListener("click", async (ev) => {
  const r = rs.detail && rs.detail.research;
  if (!r) return;
  const skip = ev.target.closest("[data-skip]");
  if (skip) {
    ev.preventDefault();
    skip.disabled = true;
    const out = await api(`/api/research/${r.id}/plan`, { skip: skip.dataset.skip });
    if (out.error) toast(out.error);
    openResearch(r.id, true);
    return;
  }
  if (ev.target.closest("#rs-stop")) {
    if (!confirm("調査を中止しますか？ それまでに集めた事実で報告書を作ります。")) return;
    const out = await api(`/api/research/${r.id}/stop`, {});
    if (out.error) toast(out.error);
    openResearch(r.id, true);
    return;
  }
  if (ev.target.closest("#rs-allow-notify")) { rsAskNotify(); return; }
  const pset = ev.target.closest("[data-pause-set]");
  if (pset) { rsOpenPauseSetting(pset.dataset.pauseSet, r.profile); return; }
  const pact = ev.target.closest("[data-pause]");
  if (pact && r.status === "paused") { rsPauseAction(r, pact.dataset.pause, pact); return; }
  // 計画のカード
  const pe = rs.planEdit;
  if (pe && r.status === "plan") {
    const depth = ev.target.closest("[data-depth]");
    if (depth) {
      const out = await api(`/api/research/${r.id}/plan`, { depth: depth.dataset.depth });
      if (out.error) { toast(out.error); return; }
      Object.assign(r, { depth: out.research.depth, budget: out.research.budget });
      renderResearchHead(); renderPlanBand();
      return;
    }
    if (ev.target.closest("#rs-start")) { startResearch(); return; }
    if (ev.target.closest("#rs-cancel")) {
      if (!confirm("この依頼を取りやめますか？")) return;
      await api(`/api/research/${r.id}/stop`, {});
      rs.planEdit = null; openResearch(r.id); loadResearch(true);
      return;
    }
    const ws = ev.target.closest("[data-webset]");
    if (ws) {
      const [i, on] = ws.dataset.webset.split(":").map(Number);
      const a = pe.aspects[i];
      if (!a || !!a.web === !!on) return;
      a.web = !!on;
      renderPlanCards(); renderPlanBand(); rsPlanSave();
      const b = $(`#rs-body [data-webset="${i}:${on}"]`);
      if (b) b.focus();
      return;
    }
    const cx = ev.target.closest("[data-chip-x]");
    if (cx) { const [set, i] = cx.dataset.chipX.split(":"); rsChipRemove(set, Number(i)); return; }
    const pick = ev.target.closest("[data-pick]");
    if (pick) { rsChipAdd(pick.dataset.pick, pick.dataset.v); return; }
    const chip = ev.target.closest(".rs-chip:not(.editing)");
    if (chip) { rsChipEdit(chip.dataset.set, Number(chip.dataset.i)); return; }
    if (ev.target.closest(".rs-chips") && !ev.target.closest("input")) {   // チップの並びの空いたところ → 足す欄へ
      const add = ev.target.closest(".rs-chips").querySelector(".rs-chip-add");
      if (add) add.focus();
      return;
    }
    const allow = ev.target.closest("[data-allow]");
    if (allow) { rsAllowTerm(allow.dataset.allow); return; }
    if (ev.target.closest("[data-open-settings]")) { rsOpenWebSettings(); return; }
    if (ev.target.closest(".rs-mats")) return;
    if (ev.target.closest("#rs-add")) { rsPlanAdd(""); return; }
    const sug = ev.target.closest("[data-suggest]");
    if (sug) { rsPlanAdd(sug.dataset.suggest); return; }
    const rm = ev.target.closest("[data-remove]");
    if (rm) { rsPlanRemove(Number(rm.dataset.remove)); return; }
    if (ev.target.closest("[data-ok]")) { rsPlanCommit(); return; }
    if (ev.target.closest("[data-cancel-edit]")) { rsPlanCancel(); return; }
    const card = ev.target.closest(".rs-card:not(.editing)");
    if (card) { rsPlanEdit(Number(card.dataset.i)); return; }
    return;
  }
  // 報告書
  const view = ev.target.closest("[data-view]");
  if (view) {
    rs.view = view.dataset.view; rs.editKey = null;
    $$("#rs-body [data-view]").forEach((b) => { b.classList.toggle("on", b === view); b.setAttribute("aria-selected", String(b === view)); });
    renderRsViewBody();
    return;
  }
  if (ev.target.closest("#rs-fmt")) { rsFmtMenu(); return; }
  if (ev.target.closest("#rs-to-chat")) { researchToChat(); return; }
  // 報告書の更新と版
  if (ev.target.closest("#rs-upd-open")) { rs.upd.open = !rs.upd.open; renderUpdateBand(); ($("#rs-upd-go") || $("#rs-upd-open")).focus(); return; }
  if (ev.target.closest("#rs-upd-docs")) { rs.upd.docs = !rs.upd.docs; renderUpdateBand(); $("#rs-upd-docs").focus(); return; }
  if (ev.target.closest("#rs-upd-go")) { rsUpdateGo(); return; }
  if (ev.target.closest("#rs-upd-cancel")) { rs.upd.open = false; renderUpdateBand(); $("#rs-upd-open")?.focus(); return; }
  if (ev.target.closest("#rs-ch-hide, #rs-ch-show")) {
    const k = `${r.id}:${(r.changes || {}).to}`;
    if (rs.chHide.has(k)) rs.chHide.delete(k); else rs.chHide.add(k);
    store("dv-rs-chhide", [...rs.chHide].slice(-200));
    renderRsViewBody();
    $("#rs-ch-hide, #rs-ch-show")?.focus();
    return;
  }
  const jump = ev.target.closest("[data-jump]");
  if (jump) {
    ev.preventDefault();
    const sec = document.getElementById(`rs-sec-${jump.dataset.jump}`);
    if (sec) { sec.scrollIntoView({ behavior: "smooth", block: "start" }); sec.classList.remove("flash"); void sec.offsetWidth; sec.classList.add("flash"); }
    return;
  }
  const gone = ev.target.closest("[data-gone]");
  if (gone) { rsGoneAction(gone.dataset.gone); return; }
  const cand = ev.target.closest("[data-cand]");
  if (cand) { rsCandAction(cand); return; }
  const dv = ev.target.closest("[data-diff]");
  if (dv) { const [a, b] = dv.dataset.diff.split(":").map(Number); rsOpenDiff(a, b); return; }
  if (ev.target.closest("#rs-ver-back")) { rsOpenVersion(0); return; }
  const rerun = ev.target.closest("[data-rerun]");
  if (rerun) { ev.preventDefault(); rsRerun(rerun.dataset.rerun); return; }
  if (ev.target.closest("#rs-add-open")) { rsAddOpen(); return; }
  if (ev.target.closest("#rs-add-go")) { rsAddGo(); return; }
  if (ev.target.closest("#rs-add-cancel")) { rs.add = null; renderAddPanel(); $("#rs-add-open")?.focus(); return; }
  const ak = ev.target.closest("[data-addkind]");
  if (ak && rs.add) { rs.add = { ...rs.add, kind: ak.dataset.addkind }; renderAddPanel(); $("#rs-add-title")?.focus(); return; }
  const ap = ev.target.closest('[data-pick="add"]');
  if (ap && rs.add) {
    rs.add.title = ap.dataset.v;
    const s = rs.add.kind === "aspect" && RS_SUGGEST.find(([t]) => t === ap.dataset.v);
    if (s) rs.add.question = s[1].replace("{t}", clip(r.theme.replace(/\s+/g, " "), 30));
    renderAddPanel(); $("#rs-add-title")?.focus();
    return;
  }
  if (ev.target.closest("#rs-job-stop")) {
    const queued = r.status === "queued";
    const upd = (r.job || {}).kind === "update";
    if (!confirm(upd ? (queued ? "報告書の更新を取りやめますか？ 報告書はそのままです。"
      : `報告書の更新を中止しますか？ 報告書は第 ${r.job.from} 版のままにします（ここまでに見つけた事実は消します）。`)
      : queued ? "調べ直しを取りやめますか？ 足した観点・項目は外し、報告書はそのままにします。"
        : "調べ直しを中止しますか？ ここまでに集めた事実で、節を書き直します。")) return;
    if (queued) rs.jobQuiet = r.id;
    const out = await api(`/api/research/${r.id}/stop`, {});
    if (out.error) { toast(out.error); rs.jobQuiet = null; }
    openResearch(r.id, true); loadResearch(true);
    return;
  }
  const toc = ev.target.closest("#rs-toc a");
  if (toc) {
    ev.preventDefault();
    const sec = document.getElementById(`rs-sec-${toc.dataset.key}`);
    if (sec) sec.scrollIntoView({ behavior: "smooth", block: "start" });
    return;
  }
  if (rsBodyTraceClick(ev)) return;
  rsSectionAction(ev);
});
$("#rs-body").addEventListener("input", (ev) => {
  if (ev.target.id === "rs-checker") store("dv-checker", ev.target.value.trim());
});
$("#rs-body").addEventListener("toggle", (ev) => {
  if (ev.target.classList && ev.target.classList.contains("rs-dropped")) rs.dropOpen = ev.target.open;
}, true);

$("#rs-head").addEventListener("click", (ev) => {
  const b = ev.target.closest("[data-open-chat]");
  if (b) { showTab("chat"); openChat(b.dataset.openChat); }
  if (ev.target.closest("#rs-ver-diff")) rsOpenDiff();
  if (ev.target.closest("[data-sched-open]") && rs.detail) openSchedule(rs.detail.research.id);
});
$("#rs-head").addEventListener("change", (ev) => {
  if (ev.target.id === "rs-ver-sel") rsOpenVersion(Number(ev.target.value));
});

$("#rs-body").addEventListener("keydown", (ev) => {
  const r = rs.detail && rs.detail.research;
  if (!r) return;
  if ((ev.key === "Enter" || ev.key === " ") && ev.target.classList.contains("rs-sent")) {     // 文から根拠へ
    ev.preventDefault();
    rsBodyTraceClick(ev);
    return;
  }
  const pe = rs.planEdit;
  if (pe && r.status === "plan") {
    if (ev.target.classList.contains("rs-chip-in")) {
      if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); rsChipCommit(); }
      else if (ev.key === "Escape") { ev.preventDefault(); rsChipCommit(true); }
      return;
    }
    if (ev.target.classList.contains("rs-chip-add")) {
      const set = ev.target.dataset.add;
      if (ev.key === "Enter" && !ev.isComposing) {
        ev.preventDefault();
        if (rsChipAddMany(set, ev.target.value)) { const el = $(`#rs-pf [data-add="${set}"]`); if (el) { el.value = ""; el.focus(); } }
      } else if (ev.key === "Backspace" && !ev.target.value) {
        const chips = $$(`#rs-pf .rs-chip[data-set="${set}"]`);
        if (chips.length) { ev.preventDefault(); chips[chips.length - 1].focus(); }
      }
      return;
    }
    const chipEl = ev.target.classList.contains("rs-chip") ? ev.target : null;
    if (chipEl) {
      const set = chipEl.dataset.set, i = Number(chipEl.dataset.i);
      const dir = ev.key === "ArrowLeft" || ev.key === "ArrowUp" ? -1 : ev.key === "ArrowRight" || ev.key === "ArrowDown" ? 1 : 0;
      if (ev.altKey && dir) { ev.preventDefault(); rsChipMove(set, i, i + dir); }
      else if (ev.key === "Enter" || ev.key === "F2") { ev.preventDefault(); rsChipEdit(set, i); }
      else if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); rsChipRemove(set, i); }
      else if (dir) {
        ev.preventDefault();
        const next = $(`#rs-pf .rs-chip[data-set="${set}"][data-i="${i + dir}"]`) || (dir > 0 ? $(`#rs-pf [data-add="${set}"]`) : null);
        if (next) next.focus();
      }
      return;
    }
    if (ev.target.closest(".rs-card.editing")) {
      if (ev.key === "Enter" && !ev.isComposing && ev.target.tagName === "INPUT") { ev.preventDefault(); rsPlanCommit(); }
      else if (ev.key === "Escape") { ev.preventDefault(); rsPlanCancel(); }
      return;
    }
    const card = ev.target.closest(".rs-card");
    if (!card || ev.target !== card) return;
    const i = Number(card.dataset.i);
    if (ev.altKey && (ev.key === "ArrowUp" || ev.key === "ArrowDown")) { ev.preventDefault(); rsPlanMove(i, i + (ev.key === "ArrowUp" ? -1 : 1)); }
    else if (ev.key === "Enter" || ev.key === "F2") { ev.preventDefault(); rsPlanEdit(i); }
    else if (ev.key === "Delete" || ev.key === "Backspace") { ev.preventDefault(); rsPlanRemove(i); }
    else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      const next = $(`#rs-aspects .rs-card[data-i="${i + (ev.key === "ArrowUp" ? -1 : 1)}"]`);
      if (next) next.focus();
    }
    return;
  }
  if (ev.target.classList.contains("rs-edit-text")) {
    if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) { ev.preventDefault(); ev.target.closest(".rs-sec").querySelector("[data-save]").click(); }
    else if (ev.key === "Escape") { ev.preventDefault(); ev.target.closest(".rs-sec").querySelector("[data-cancel]").click(); }
  } else if (ev.target.classList.contains("rs-rw-text")) {
    if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); ev.target.closest(".rs-sec").querySelector("[data-go]").click(); }
    else if (ev.key === "Escape") { ev.preventDefault(); ev.target.closest(".rs-sec").querySelector("[data-cancel]").click(); }
  } else if (ev.target.id === "rs-add-title" || ev.target.id === "rs-add-q") {
    if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); rsAddGo(); }
    else if (ev.key === "Escape") { ev.preventDefault(); rs.add = null; renderAddPanel(); $("#rs-add-open")?.focus(); }
  } else if (ev.key === "Escape" && !$("#rs-fmt-menu")?.classList.contains("hidden")) rsFmtMenu(false);
});
$("#rs-body").addEventListener("change", async (ev) => {
  if (ev.target.id === "rs-plan-limit") {              // 計画の時間の上限（v0.27.0）
    const r = rs.detail.research, sel = ev.target;
    const out = await api(`/api/research/${r.id}/plan`, { time_limit: Number(sel.value) || 0 });
    if (out.error) { toast(out.error); sel.value = String(Number((r.plan || {}).time_limit) || 0); return; }
    r.plan = out.research.plan;
    renderPlanEstimate();
    return;
  }
  if (ev.target.id === "rs-upd-limit" && rs.upd) { rs.upd.limit = Number(ev.target.value) || 0; return; }
  if (ev.target.id === "rs-diff-only") { rs.diffOnly = ev.target.checked; renderRsViewBody(); $("#rs-diff-only")?.focus(); }
  else if (ev.target.id === "rs-upd-web" && rs.upd) {
    rs.upd.web = ev.target.checked;
    const e = (rs.detail.research.news || {}).estimate || {};
    const calls = rs.upd.web ? e.calls_web || e.calls || 0 : e.calls || 0;
    const el = $("#rs-upd-est");
    if (el) el.textContent = calls ? rsCallsText(rs.detail.research, calls) : "LLM は使いません";
  } else if (ev.target.id === "rs-diff-a" || ev.target.id === "rs-diff-b") {
    rsOpenDiff(Number($("#rs-diff-a").value), Number($("#rs-diff-b").value));
  } else if (ev.target.id === "rs-diff-changed" && rs.ver) {
    rs.ver.changed = ev.target.checked; renderVersionView(); $("#rs-diff-changed")?.focus();
  }
  else if (ev.target.id === "rs-add-web" && rs.add) {
    rs.add.web = ev.target.checked;
    const el = $("#rs-add-est");
    if (el) el.textContent = el.textContent.replace(/LLM 最大[^（]*/, `${rsAddEst(rs.detail.research, rs.add)}`);
  }
});

// 時系列の計画: 対象・期間は打つたびに保存する
$("#rs-body").addEventListener("input", (ev) => {
  if (rs.add && ev.target.id === "rs-add-title") { rs.add.title = ev.target.value; return; }
  if (rs.add && ev.target.id === "rs-add-q") { rs.add.question = ev.target.value; return; }
  const pe = rs.planEdit;
  if (!pe || !rs.detail || rs.detail.research.status !== "plan") return;
  const id = ev.target.id;
  if (id === "rs-tl-subject") { pe.subject = ev.target.value; rsPlanSave(); }
  else if (id === "rs-tl-from" || id === "rs-tl-to") {
    pe.period[id === "rs-tl-from" ? "from" : "to"] = ev.target.value;
    rsPeriodMsg();
    if (rsPeriodOk(ev.target.value)) rsPlanSave();
  }
});

// 計画のカード: 直している途中でほかを押したら確定する。ドラッグで並べ替え
$("#rs-body").addEventListener("focusout", (ev) => {
  if (ev.target.classList && ev.target.classList.contains("rs-chip-in")) {
    const pe = rs.planEdit, chip = pe && pe.chip;
    setTimeout(() => { if (rs.planEdit === pe && pe.chip === chip && chip && !(document.activeElement || {}).classList?.contains("rs-chip-in")) rsChipCommit(); }, 0);
    return;
  }
  const card = ev.target.closest(".rs-card.editing");
  if (!card || !rs.planEdit || (ev.relatedTarget && card.contains(ev.relatedTarget))) return;
  setTimeout(() => { if (rs.planEdit && rs.planEdit.editing === Number(card.dataset.i) && !card.contains(document.activeElement)) rsPlanCommit(); }, 0);
});
$("#rs-body").addEventListener("toggle", (ev) => {
  const d = ev.target;
  if (d.id === "rs-sent") rs.sentOpen = d.open;
  if (d.id === "rs-exports") rs.expOpen = d.open;
  if (d.id === "rs-calls") { rs.callsOpen = d.open; if (d.open) rsLoadCalls(); }
  if (d.classList && d.classList.contains("rs-asp")) { if (d.open) rs.openAspects.add(d.dataset.aid); else rs.openAspects.delete(d.dataset.aid); }
}, true);
$("#rs-body").addEventListener("dragstart", (ev) => {
  const card = ev.target.closest && ev.target.closest(".rs-card:not(.editing)");
  if (!card || !rs.planEdit) return;
  rs.planEdit.drag = Number(card.dataset.i);
  card.classList.add("dragging");
  ev.dataTransfer.effectAllowed = "move";
  try { ev.dataTransfer.setData("text/plain", card.dataset.i); } catch (e) { /* 古いブラウザ */ }
});
$("#rs-body").addEventListener("dragover", (ev) => {
  const card = ev.target.closest && ev.target.closest(".rs-card");
  if (!card || !rs.planEdit || rs.planEdit.drag === null) return;
  ev.preventDefault();
  const r = card.getBoundingClientRect();
  const after = ev.clientY > r.top + r.height / 2;
  $$("#rs-aspects .rs-card").forEach((c) => c.classList.remove("drop-before", "drop-after"));
  card.classList.add(after ? "drop-after" : "drop-before");
});
$("#rs-body").addEventListener("drop", (ev) => {
  const card = ev.target.closest && ev.target.closest(".rs-card");
  const pe = rs.planEdit;
  if (!card || !pe || pe.drag === null) return;
  ev.preventDefault();
  const from = pe.drag;
  let to = Number(card.dataset.i) + (card.classList.contains("drop-after") ? 1 : 0);
  if (from < to) to -= 1;
  pe.drag = null;
  rsPlanMove(from, to);
});
$("#rs-body").addEventListener("dragend", () => {
  if (rs.planEdit) rs.planEdit.drag = null;
  $$("#rs-aspects .rs-card").forEach((c) => c.classList.remove("drop-before", "drop-after", "dragging"));
});

function rsFmtMenu(open) {
  const m = $("#rs-fmt-menu");
  if (!m) return;
  const show = open === undefined ? m.classList.contains("hidden") : open;
  m.classList.toggle("hidden", !show);
  $("#rs-fmt").setAttribute("aria-expanded", String(show));
  if (show) m.querySelector("a").focus();
}

// ---- 根拠つきで渡す（v0.21.0）: 共有用の HTML・PowerPoint。書き出したことは誰が・いつを調査の記録に残す
function rsShareLinks(r, q) {             // 「ほかの形式」の共有用の HTML と PowerPoint
  const id = esc(r.id), secret = r.sensitivity === "public" ? 0 : 1;
  const secs = ((r.body || {}).sections || []).length;
  return `<a role="menuitem" href="/api/research/${id}/export?format=html${q}" download data-share="html" data-secret="${secret}">共有用の HTML（根拠つき）<small>Doc Vault の無い人も、ブラウザで文から根拠をたどれる</small></a>
    ${secs ? `<a role="menuitem" href="/api/research/${id}/export?format=pptx${q}" download>PowerPoint（.pptx）<small>節ごとに 1 枚・文ごとの出典はノートに</small></a>` : ""}`;
}

function rsExportHref(href) {             // 書き出しのリンクに「誰が」を足す（根拠の欄で入れた確かめた人の名前）
  const who = rsChecker();
  const h = href.replace(/[?&]by=[^&]*/, "");
  return who ? `${h}${h.includes("?") ? "&" : "?"}by=${encodeURIComponent(who)}` : h;
}

function rsDownload(href) {
  const a = document.createElement("a");
  a.href = href; a.download = ""; a.hidden = true;
  document.body.appendChild(a); a.click(); a.remove();
}

const share = { href: "", back: null };
async function rsShareOpen(href, back) {   // 社外秘の報告書を共有用の HTML で書き出す前の確かめ
  const m = $("#share-modal");
  const id = (/\/api\/research\/([^/]+)\/export/.exec(href) || [])[1] || "";
  const ver = (/[?&]version=(\d+)/.exec(href) || [])[1] || "";
  share.href = href; share.back = back || null;
  $("#sh-body").innerHTML = '<p class="hint">確かめています…</p>';
  $("#sh-msg").textContent = "";
  $$("#sh-with, #sh-without").forEach((b) => { b.disabled = true; });
  m.classList.remove("hidden");
  $("#sh-cancel").focus();
  const c = await api(`/api/research/${encodeURIComponent(id)}/export/check${ver ? `?version=${ver}` : ""}`);
  if (c.error) { $("#sh-msg").textContent = c.error; return; }
  const who = rsChecker();
  $("#sh-body").innerHTML = `
    <div class="sh-count" role="status">${c.secret_quotes
      ? `社外秘の文書の引用が <b>${c.secret_quotes}</b> 件入ります`
      : "社外秘の報告書です（社外秘の文書の引用は入りません）"}</div>
    <ul class="sh-notes">
      <li>文 ${c.sentences} 件${c.cells ? `・表のマス ${c.cells} 件` : ""}から、事実 ${c.facts} 件の根拠（引用・文書の名前と場所）をたどれます。</li>
      <li>引用には、その前後 200 文字までの本文が付きます。文書そのものは入りません。</li>
      <li>ファイル名・先頭・各節の上に【社外秘】が入ります。社外へ出さないでください。</li>
      <li>「引用を入れない」にすると、社内の文書の引用と前後の本文を入れず、文書の名前と場所だけにします（外部のページの引用は残ります）。</li>
      <li>書き出したことは調査の記録に残ります（${who ? `名前「${esc(who)}」` : "名前は根拠の欄の「確かめた人」で変えられます。いまはこの PC のログイン名"}・日時・引用を入れたか）。</li>
    </ul>${c.versions >= 2 ? `<p class="hint">第 ${c.version} 版を書き出します。</p>` : ""}`;
  $$("#sh-with, #sh-without").forEach((b) => { b.disabled = false; });
  $("#sh-with").focus();
}

function rsShareClose() {
  $("#share-modal").classList.add("hidden");
  (share.back && document.contains(share.back) ? share.back : $("#rs-fmt"))?.focus();
  share.href = ""; share.back = null;
}

function rsShareGo(quotes) {
  const href = share.href.replace(/[?&]quotes=[^&]*/, "") + (quotes ? "" : "&quotes=0");
  rsShareClose();
  rsDownload(rsExportHref(href));
  toast(quotes ? "共有用の HTML を書き出しました（社外秘の引用を含みます）" : "共有用の HTML を書き出しました（社内の引用は入れていません）");
  rsAfterExport();
}

function rsAfterExport() {                 // 書き出しの記録を、開いている調査の記録へ読み直す
  const id = rs.detail?.research?.id;
  if (!id) return;
  setTimeout(async () => {
    if (rs.detail?.research?.id !== id) return;
    const d = await api(`/api/research/${encodeURIComponent(id)}`);
    if (d.error || rs.detail?.research?.id !== id) return;
    rs.detail.log = d.log; rs.detail.exports = d.exports;
    const box = $("#rs-exp-wrap");
    if (box) box.innerHTML = rsExportsHtml();
  }, 1200);
}

document.addEventListener("click", (ev) => {
  const a = ev.target.closest && ev.target.closest('a[href^="/api/research/"][href*="/export?"]');
  if (!a) return;
  rsFmtMenu(false);
  if (a.dataset.share === "html" && a.dataset.secret === "1") {
    ev.preventDefault();
    rsShareOpen(a.getAttribute("href"), a.closest("#rs-fmt-menu") ? $("#rs-fmt") : a);
    return;
  }
  a.setAttribute("href", rsExportHref(a.getAttribute("href")));
  rsAfterExport();
});
$("#sh-with").addEventListener("click", () => rsShareGo(true));
$("#sh-without").addEventListener("click", () => rsShareGo(false));
$("#sh-cancel").addEventListener("click", rsShareClose);
$("#share-modal").addEventListener("keydown", (ev) => { if (ev.key === "Escape") rsShareClose(); });
$("#share-modal").addEventListener("click", (ev) => { if (ev.target.id === "share-modal") rsShareClose(); });

// ---- 相談とのつながり: 相談の回答 →「詳しく調べる」、報告書 →「この報告書について相談」
async function researchFromChat(messageId) {
  if (!state.chat) return;
  const r = await api(`/api/research/prefill?chat=${encodeURIComponent(state.chat.id)}&message=${encodeURIComponent(messageId || "")}`);
  if (r.error) { toast(r.error); return; }
  rs.prefill = r.prefill;
  rs.current = null;
  showTab("research");
}

async function researchToChat() {
  const r = rs.detail.research;
  const out = await api(`/api/research/${r.id}/chat`, {});
  if (out.error) { toast(out.error); return; }
  showTab("chat");
  await loadChats();
  await openChat(out.chat.id);
  toast(`報告書で引用した資料（${out.chat.scope_info ? out.chat.scope_info.docs : ""} 文書）を範囲にした相談を作りました`);
}

// ---------------------------------------------------------------- 出典ビューア

async function openSource(s) {
  if (s.kind === "web") {                  // 保存したページを開き、元のページへのリンクを添える
    await openDoc(s.doc_id, { chunkId: s.chunk_id });
    if (!$("#viewer").classList.contains("hidden")) {
      const ext = $("#viewer-ext");
      ext.innerHTML = `🌐 <b>外部の資料</b> <span class="rs-site st-${esc(s.site_type || "other")}">${esc(s.site_type_label || "")}</span>
        <span class="muted">${s.file ? "依頼で渡したファイル" : esc(s.site || "")}${s.fetched ? `・取得 ${esc(s.fetched)}` : ""}${s.published ? `・公開 ${esc(s.published)}` : ""}</span>
        ${s.url ? `<a href="${esc(s.url)}" target="_blank" rel="noopener noreferrer">元のページを開く ↗</a>` : ""}`;
      ext.classList.remove("hidden");
    }
    return;
  }
  if (s.kind === "community") {
    showViewer(s.doc_title, "コミュニティ要約（複数文書から抽出したテーマ）", null);
    $("#viewer-body").innerHTML = `<div class="doc-summary">${esc(s.snippet)}</div>`;
    return;
  }
  openDoc(s.doc_id, { chunkId: s.chunk_id, page: s.page, summary: s.kind === "doc" });
}

function showViewer(title, meta, doc) {
  $("#viewer").classList.remove("hidden");
  $("#viewer-ext").classList.add("hidden");
  $("#viewer-title").textContent = title;
  $("#viewer-title").dataset.full = title;
  $("#viewer-meta").innerHTML = meta;
  state.viewerDoc = doc;
  $("#viewer-download").classList.toggle("hidden", !doc);
  $("#viewer-ask").classList.toggle("hidden", !doc);
  if (doc) $("#viewer-download").href = `/api/docs/${doc.id}/file?download=1`;
}

async function openDoc(docId, opt = {}) {
  const r = await api(`/api/docs/${docId}/chunks`);
  if (r.error) { alert(r.error); return; }
  const d = r.doc;
  const meta = `${sensBadge(d.sensitivity)} ${nm(d.filename, undefined, "vm-file")} ・ ${nm(d.folder || "（フォルダなし）", `📁 ${d.folder || "（フォルダなし）"}`, "vm-folder")}`
    + (d.pages ? ` ・ ${d.pages}${d.ext === ".pptx" ? "枚" : "ページ"}` : "");
  showViewer(d.title, meta, d);
  const body = $("#viewer-body");
  const isPdf = d.ext === ".pdf";
  const textView = () => {
    const by = (d.flags || {}).summary_label;
    body.innerHTML = (d.summary ? `<div class="doc-summary"><b>要約</b>${by ? `<span class="muted">（${esc(by)} で作成）</span>` : ""}<br>${esc(d.summary)}
        ${(d.keywords || []).length ? `<div class="muted">キーワード: ${esc(d.keywords.join("、"))}</div>` : ""}</div>` : "")
      + r.chunks.map((c) => `<div class="chunk ${c.id === opt.chunkId ? "hl" : ""}" id="ck-${esc(c.id)}">`
        + `<span class="loc">${esc(c.locator)}${c.heading ? " ・ " + esc(c.heading) : ""}</span>${esc(c.text)}</div>`).join("");
    const hl = opt.chunkId && document.getElementById(`ck-${opt.chunkId}`);
    if (hl) hl.scrollIntoView({ block: "center" });
  };
  if (isPdf && !opt.summary) {
    const page = opt.page || 1;
    body.innerHTML = `<div class="row gap-s" style="padding:6px 12px"><button class="btn small" id="v-text">抽出テキストで表示</button>
      <span class="muted">PDF の ${page} ページを表示しています</span></div>
      <iframe src="/api/docs/${d.id}/file#page=${page}" title="PDF"></iframe>`;
    body.querySelector("iframe").style.height = "calc(100% - 40px)";
    $("#v-text").addEventListener("click", textView);
  } else {
    textView();
  }
}

$("#viewer-close").addEventListener("click", () => $("#viewer").classList.add("hidden"));
$("#viewer-ask").addEventListener("click", async () => {
  const d = state.viewerDoc;
  if (!d) return;
  $("#viewer").classList.add("hidden");
  showTab("chat");
  await newChat({ doc_ids: [d.id] });
});
document.addEventListener("keydown", (ev) => {
  if (ev.key === "Escape") {
    if (speech.active) { speech.active.cancel(); return; }
    if (rs.trace && $("#viewer").classList.contains("hidden") && !document.querySelector(".modal:not(.hidden)")) rsCloseTrace();
    $("#viewer").classList.add("hidden"); $("#doc-modal").classList.add("hidden");
    $("#scope-modal").classList.add("hidden"); hideWhy();
    if (!$("#dict-modal").classList.contains("hidden")) closeDict();
    if (!$("#emap-modal").classList.contains("hidden")) closeEvidenceMap();
  }
});

// ---------------------------------------------------------------- 根拠マップ（evidencemap.js）
/* 回答の下の「根拠マップ」で開く。総合（流れ図）で開き、その回答で初めて開いたときだけ 1 回自動でたどる。
   回答の中の S1 などや、総合の文書を押すと、その根拠の「個々」（文書を真ん中にしたマインドマップ）へ */

const emap = { view: null, model: null, key: "all", played: new Set() };

function emapView() {
  if (!emap.view) {
    emap.view = new EvidenceMap.View({
      svg: $("#emap-svg"), steps: $("#emap-steps"), note: $("#emap-note"),
      speed: () => $("#emap-speed").value,
      onSentences: (ids) => $$("#emap-a .sent").forEach((el) => el.classList.toggle("on", ids.includes(el.dataset.id))),
      onPick: (ref) => setEvidenceView(ref, true),
      onPlayState: (on) => { $("#emap-play").textContent = on ? "■ 止める" : "▶ 線をたどる"; },
    });
  }
  return emap.view;
}

function setEvidenceView(key, autoplay) {
  emap.key = key;
  $$("#emap-views [data-v]").forEach((b) => {
    b.classList.toggle("on", b.dataset.v === key);
    b.setAttribute("aria-pressed", String(b.dataset.v === key));
  });
  emapView().show(emap.model, key);
  if (autoplay) emapView().play();
}

function openEvidenceMap(idx) {
  const m = state.messages[idx];
  if (!m || !m.meta) return;
  hideWhy();
  const prev = state.messages.slice(0, idx).reverse().find((x) => x.role === "user");
  const model = EvidenceMap.model(m, prev ? prev.content : "");
  emap.model = model;
  const colorOf = Object.fromEntries(model.sources.map((s) => [s.ref, s.color]));
  $("#emap-q").textContent = model.question || "（質問）";
  $("#emap-a").innerHTML = model.sentences.map((t) => `<span class="sent" data-id="${t.id}">${esc(t.text)}`
    + t.refs.map((r) => (colorOf[r] ? `<button class="emap-cite" type="button" data-ref="${esc(r)}" style="background:${colorOf[r]}" title="この根拠の線をたどる">${esc(r)}</button>` : "")).join("")
    + "</span>").join(" ") || '<span class="muted">（回答の本文なし）</span>';
  $$("#emap-a .emap-cite").forEach((b) => b.addEventListener("click", () => setEvidenceView(b.dataset.ref, true)));
  const tabs = model.used.length ? model.used : model.sources.slice(0, 6);
  $("#emap-views").innerHTML = `<button class="seg" type="button" data-v="all">総合</button>`
    + tabs.map((s) => `<button class="seg" type="button" data-v="${esc(s.ref)}" data-full="${esc(s.title)}"><i style="background:${s.color}"></i>${esc(s.ref)} ${esc(clip(s.title, 24))}</button>`).join("");
  $$("#emap-views [data-v]").forEach((b) => b.addEventListener("click", () => setEvidenceView(b.dataset.v, false)));
  $("#emap-modal").classList.remove("hidden");
  const first = !emap.played.has(m.id);
  emap.played.add(m.id);
  setEvidenceView("all", first);
}

function closeEvidenceMap() {
  if (emap.view) emap.view.stop();
  $("#emap-modal").classList.add("hidden");
}

$("#emap-close").addEventListener("click", closeEvidenceMap);
$("#emap-play").addEventListener("click", () => emapView().play());
$("#emap-reset").addEventListener("click", () => emapView().reset());
$("#emap-speed").addEventListener("change", () => { if (emapView().playing) { emapView().stop(); emapView().play(); } });
window.addEventListener("resize", () => {
  if (!$("#emap-modal").classList.contains("hidden") && emap.model && !emapView().playing) emapView().show(emap.model, emap.key);
});

// ---------------------------------------------------------------- 文書

async function loadDocs(quiet) {
  const r = await api("/api/docs");
  if (r.error) return;
  state.docs = r.docs; state.folders = r.folders; state.tags = r.tags; state.supported = r.supported || [];
  for (const id of [...state.selected]) if (!state.docs.some((d) => d.id === id)) state.selected.delete(id);
  renderFolders(); renderDocTable();
  if (!quiet) refreshChatHead();
}

const DND_DOCS = "application/x-docvault-docs";
const DND_FOLDER = "application/x-docvault-folder";

function folderVisible(f) {
  if (!f.path) return true;
  const parts = f.path.split("/");
  for (let i = 1; i < parts.length; i++) if (state.collapsed.has(parts.slice(0, i).join("/"))) return false;
  return true;
}

function renderFolders() {
  const hasKids = (p) => state.folders.some((f) => f.path.startsWith(p ? p + "/" : "") && f.path !== p && f.path);
  $("#folder-tree").innerHTML = state.folders.filter(folderVisible).map((f) => {
    const kids = hasKids(f.path);
    const open = !state.collapsed.has(f.path);
    return `<div class="folder ${state.folderFilter === f.path ? "active" : ""}" data-path="${esc(f.path)}"
        ${f.path ? 'draggable="true"' : ""} style="padding-left:${6 + f.depth * 14}px"
        title="${f.path ? esc(f.path) + "（" + f.count + " 文書・直下 " + f.direct + "）" : "すべての文書"}">
      <span class="tw">${f.path && kids ? `<span class="toggle" data-toggle="${esc(f.path)}">${open ? "▾" : "▸"}</span>` : '<span class="toggle"></span>'}`
      + `<span class="fname">${f.path ? "📁" : "📚"} ${esc(f.name)}</span></span>
      <span class="cnt">${f.count}</span>
      ${f.path ? `<span class="f-acts"><span data-sub="${esc(f.path)}" title="中にフォルダを作る">＋</span>`
        + `<span data-rename="${esc(f.path)}" title="名前を変える">✎</span><span data-rmf="${esc(f.path)}" title="フォルダを削除（文書は1つ上へ）">🗑</span></span>` : ""}
    </div>`;
  }).join("");
  $$("#folder-tree .folder").forEach((el) => {
    el.addEventListener("click", (ev) => {
      if (ev.target.dataset.toggle) {
        const p = ev.target.dataset.toggle;
        state.collapsed.has(p) ? state.collapsed.delete(p) : state.collapsed.add(p);
        store("docvault.collapsed", [...state.collapsed]);
        renderFolders();
        return;
      }
      if (ev.target.dataset.sub !== undefined) { newFolder(ev.target.dataset.sub); return; }
      if (ev.target.dataset.rename !== undefined) { renameFolder(ev.target.dataset.rename); return; }
      if (ev.target.dataset.rmf !== undefined) { deleteFolder(ev.target.dataset.rmf); return; }
      state.folderFilter = el.dataset.path; renderFolders(); renderDocTable();
      $("#up-folder").value = el.dataset.path;
    });
    bindFolderDrop(el);
    if (el.dataset.path) {
      el.addEventListener("dragstart", (ev) => {
        ev.dataTransfer.setData(DND_FOLDER, el.dataset.path);
        ev.dataTransfer.setData("text/plain", el.dataset.path);
        ev.dataTransfer.effectAllowed = "move";
      });
    }
  });
  $("#tag-list").innerHTML = state.tags.map((t) =>
    `<span class="badge tag ${state.tagFilter === t ? "active" : ""}" data-tag="${esc(t)}">${esc(t)}</span>`).join("")
    || '<span class="muted">なし</span>';
  $$("#tag-list .tag").forEach((el) => el.addEventListener("click", () => {
    state.tagFilter = state.tagFilter === el.dataset.tag ? "" : el.dataset.tag;
    renderFolders(); renderDocTable();
  }));
}

function bindFolderDrop(el) {
  const target = el.dataset.path;
  const accepts = (ev) => {
    const types = [...ev.dataTransfer.types];
    return types.includes(DND_DOCS) || types.includes(DND_FOLDER) || types.includes("Files");
  };
  el.addEventListener("dragover", (ev) => {
    if (!accepts(ev)) return;
    ev.preventDefault();
    ev.dataTransfer.dropEffect = [...ev.dataTransfer.types].includes("Files") ? "copy" : "move";
    el.classList.add("drop-target");
  });
  el.addEventListener("dragleave", () => el.classList.remove("drop-target"));
  el.addEventListener("drop", async (ev) => {
    if (!accepts(ev)) return;
    ev.preventDefault(); ev.stopPropagation();
    el.classList.remove("drop-target");
    const docs = ev.dataTransfer.getData(DND_DOCS);
    const folder = ev.dataTransfer.getData(DND_FOLDER);
    if (docs) {
      const ids = JSON.parse(docs);
      const r = await api("/api/docs/move", { doc_ids: ids, folder: target });
      if (r.error) { alert(r.error); return; }
      toast(`${ids.length} 件を「${target || "フォルダなし"}」へ移動しました`);
      state.selected.clear();
      loadDocs();
    } else if (folder) {
      const name = folder.split("/").pop();
      const to = target ? `${target}/${name}` : name;
      if (to === folder) return;
      const r = await api("/api/folders/rename", { path: folder, to });
      if (r.error) { alert(r.error); return; }
      toast(`フォルダ「${name}」を「${target || "最上位"}」へ移動しました`);
      if (state.folderFilter === folder || state.folderFilter.startsWith(folder + "/")) state.folderFilter = to;
      loadDocs(); loadChats();
    } else if (ev.dataTransfer.files.length) {
      uploadEntries(await filesFromDrop(ev.dataTransfer), target);
    }
  });
}

async function newFolder(parent) {
  const base = parent ?? state.folderFilter;
  const name = prompt(`新しいフォルダの名前${base ? `（「${base}」の中に作ります）` : ""}`);
  if (!name || !name.trim()) return;
  const r = await api("/api/folders", { path: base ? `${base}/${name.trim()}` : name.trim() });
  if (r.error) { alert(r.error); return; }
  state.collapsed.delete(base);
  await loadDocs();
}

async function renameFolder(path) {
  const parts = path.split("/");
  const name = prompt("フォルダの新しい名前（/ で区切ると別の場所へ移動します）", parts[parts.length - 1]);
  if (!name || !name.trim() || name.trim() === parts[parts.length - 1]) return;
  const to = name.includes("/") ? name.trim() : [...parts.slice(0, -1), name.trim()].join("/");
  const r = await api("/api/folders/rename", { path, to });
  if (r.error) { alert(r.error); return; }
  if (state.folderFilter === path || state.folderFilter.startsWith(path + "/")) state.folderFilter = to + state.folderFilter.slice(path.length);
  toast(`「${path}」→「${to}」（相談先も書き換えました）`);
  loadDocs(); loadChats();
}

async function deleteFolder(path) {
  const f = state.folders.find((x) => x.path === path);
  const parent = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  if (!confirm(`フォルダ「${path}」を削除します。\n中の文書 ${f ? f.count : 0} 件とサブフォルダは「${parent || "フォルダなし"}」へ移ります（文書は消えません）。`)) return;
  const r = await api("/api/folders/delete", { path });
  if (r.error) { alert(r.error); return; }
  if (state.folderFilter === path || state.folderFilter.startsWith(path + "/")) state.folderFilter = parent;
  loadDocs(); loadChats();
}
$("#folder-new").addEventListener("click", () => newFolder(state.folderFilter));

function flagHtml(d) {
  const f = d.flags || {};
  const rd = d.readings || {};
  const item = (on, label, title, warn) => `<span class="flag ${on ? "on" : ""} ${warn ? "warn" : ""}" title="${esc(title)}">${label}</span>`;
  const g = rd.graph;
  const gLabel = g ? (g.mode === "fast" ? "グラフ(高速)" : g.mode === "terms" ? "グラフ(語)" : "グラフ") : "グラフ";
  const gWarn = g && g.status !== "done";
  return `<div class="flags">${item(f.bm25, "全文", "全文検索（BM25）")}${item(f.vector, "埋込", f.vector ? `埋め込み: ${f.vector}` : "埋め込みなし")}`
    + `${item(f.graph, gLabel, g ? `ナレッジグラフ: ${g.label}（${READING_STATUS[g.status] || g.status}）` : "グラフなし", gWarn)}`
    + `${item(f.summary, "要約", rd.summary ? `文書要約: ${rd.summary.label}` : "要約なし")}</div>`;
}

function llmLine(d) {
  const rd = d.readings || {};
  const labels = [...new Set([rd.graph && rd.graph.mode !== "terms" && rd.graph.label,
    rd.summary && rd.summary.label].filter(Boolean).map((l) => l.replace(/（.*$/, "")))];
  const active = ["graph", "summary", "embed"].filter((s) => rd[s]).length;
  const more = (rd.count || 0) - active;
  if (!labels.length && !more) return "";
  return `<div class="doc-llm" title="要約・グラフを作った LLM（文書の情報で切り替え・別の LLM で読み込み）">🤖 ${esc(labels.join(" / ") || "LLM なし")}`
    + `${more > 0 ? `<span class="muted"> ・他 ${more} 件の読み込み結果</span>` : ""}</div>`;
}

function visibleDocs() {
  return state.docs.filter((d) =>
    (!state.folderFilter || d.folder === state.folderFilter || d.folder.startsWith(state.folderFilter + "/"))
    && (!state.tagFilter || d.tags.includes(state.tagFilter)));
}

function renderDocTable() {
  const docs = visibleDocs();
  $("#docs-heading").innerHTML = `<span class="nw">文書</span> <span class="muted nw">${docs.length} 件</span>${state.folderFilter ? ` ${nm(state.folderFilter, `・ 📁 ${state.folderFilter}`, "muted dh-folder")}` : ""}`;
  renderBulkBar();
  if (!docs.length) {
    $("#doc-table").innerHTML = '<p class="hint">文書がありません。上の枠にファイルやフォルダをドロップするか、サンプルを読み込んでください。</p>';
    return;
  }
  const allOn = docs.every((d) => state.selected.has(d.id));
  $("#doc-table").innerHTML = `<table class="doc-table"><thead><tr>
      <th class="sel"><input type="checkbox" id="sel-all" ${allOn ? "checked" : ""} title="表示中をすべて選択"></th>
      <th>タイトル</th><th>区分</th><th>状態</th><th class="hide-sm wrap-th"><span class="nw">インデックス・</span><span class="nw">読み込んだ LLM</span></th><th class="hide-sm">更新</th><th></th>
    </tr></thead><tbody>${docs.map((d) => {
      const ext = d.ext.replace(".", "");
      let st = `<span class="badge ${d.status === "ready" ? "ok" : d.status === "error" ? "ng" : "busy"}">${STATUS_LABEL[d.status] || d.status}</span>`;
      if (d.stage) st += `<div class="doc-sub">${esc(d.stage)}</div><div class="progress"><div style="width:${Math.round((d.progress || 0) * 100)}%"></div></div>`;
      if (d.error) st += `<div class="doc-sub" style="color:var(--ng)">${esc(d.error)}</div>`;
      if ((d.warnings || []).length) st += `<div class="doc-sub warn-link" data-edit="${d.id}" title="${esc(d.warnings.join("\n"))}">⚠ 警告 ${d.warnings.length} 件</div>`;
      return `<tr draggable="true" data-row="${d.id}" class="${state.selected.has(d.id) ? "selected" : ""}">
        <td class="sel"><input type="checkbox" data-sel="${d.id}" ${state.selected.has(d.id) ? "checked" : ""}></td>
        <td class="title-cell"><div class="dt-line"><span class="drag-handle" title="フォルダへドラッグして移動">⋮⋮</span><span class="ext ${ext}">${esc(ext.toUpperCase())}</span><span class="doc-title nm" data-open="${d.id}" data-full="${esc(d.title)}">${esc(d.title)}</span></div>
          <div class="doc-sub">${nm(d.folder || "（フォルダなし）", `📁 ${d.folder || "（フォルダなし）"}`, "ds-part")} ・ ${nm(d.filename, undefined, "ds-part")} ・ ${fmtSize(d.size)}${d.pages ? ` ・ ${d.pages}${ext === "pptx" ? "枚" : "p"}` : ""}
          ${(d.tags || []).map((t) => `<span class="badge">${esc(t)}</span>`).join(" ")}</div></td>
        <td>${sensBadge(d.sensitivity)}</td>
        <td>${st}</td>
        <td class="hide-sm">${flagHtml(d)}${llmLine(d)}</td>
        <td class="hide-sm doc-sub nw">${esc(fmtDate(d.updated_at)).replace(" ", "<br>")}</td>
        <td class="actions"><button class="btn small" data-ask="${d.id}">質問</button>
          <button class="btn small" data-edit="${d.id}">情報</button></td>
      </tr>`;
    }).join("")}</tbody></table>`;
  $$("#doc-table [data-open]").forEach((el) => el.addEventListener("click", () => openDoc(el.dataset.open)));
  $$("#doc-table [data-edit]").forEach((el) => el.addEventListener("click", () => editDoc(el.dataset.edit)));
  $$("#doc-table [data-ask]").forEach((el) => el.addEventListener("click", async () => {
    showTab("chat");
    await newChat({ doc_ids: [el.dataset.ask] });
  }));
  $$("#doc-table [data-sel]").forEach((el) => el.addEventListener("change", () => {
    el.checked ? state.selected.add(el.dataset.sel) : state.selected.delete(el.dataset.sel);
    el.closest("tr").classList.toggle("selected", el.checked);
    renderBulkBar();
    $("#sel-all").checked = visibleDocs().every((d) => state.selected.has(d.id));
  }));
  $("#sel-all").addEventListener("change", (ev) => {
    for (const d of docs) ev.target.checked ? state.selected.add(d.id) : state.selected.delete(d.id);
    renderDocTable();
  });
  $$("#doc-table tr[data-row]").forEach((tr) => tr.addEventListener("dragstart", (ev) => {
    const id = tr.dataset.row;
    const ids = state.selected.has(id) ? [...state.selected] : [id];
    ev.dataTransfer.setData(DND_DOCS, JSON.stringify(ids));
    ev.dataTransfer.setData("text/plain", ids.length > 1 ? `${ids.length} 件の文書` : (state.docs.find((d) => d.id === id) || {}).title || "");
    ev.dataTransfer.effectAllowed = "move";
    const ghost = document.createElement("div");
    ghost.className = "drag-ghost";
    ghost.textContent = ids.length > 1 ? `📄 ${ids.length} 件の文書` : `📄 ${(state.docs.find((d) => d.id === id) || {}).title || ""}`;
    document.body.appendChild(ghost);
    ev.dataTransfer.setDragImage(ghost, 10, 10);
    setTimeout(() => ghost.remove(), 0);
    document.body.classList.add("dragging-docs");
  }));
  $$("#doc-table tr[data-row]").forEach((tr) => tr.addEventListener("dragend", () => document.body.classList.remove("dragging-docs")));
}

function folderOptions(selected) {
  return state.folders.map((f) => `<option value="${esc(f.path)}" ${f.path === selected ? "selected" : ""}>`
    + `${f.path ? "　".repeat(f.depth - 1) + "📁 " + esc(f.name) : "（フォルダなし）"}</option>`).join("");
}

function renderBulkBar() {
  const n = state.selected.size;
  const bar = $("#bulk-bar");
  bar.classList.toggle("hidden", !n);
  if (!n) { bar.innerHTML = ""; return; }
  bar.innerHTML = `<b>${n} 件を選択中</b>
    <select id="bulk-folder" class="inline-select"><option value="__">移動先のフォルダ…</option>${folderOptions(null)}</select>
    <button class="btn small" data-bulk="move">移動</button>
    <select id="bulk-sens" class="inline-select"><option value="">区分を変える…</option><option value="internal">社外秘に</option><option value="public">公開に</option></select>
    <button class="btn small" data-bulk="ask">この ${n} 件に質問</button>
    <button class="btn small" data-bulk="reindex">再処理</button>
    <button class="btn small danger" data-bulk="delete">削除</button>
    <button class="btn small" data-bulk="clear">選択を解除</button>`;
  $$("#bulk-bar [data-bulk]").forEach((el) => el.addEventListener("click", () => bulk(el.dataset.bulk)));
  $("#bulk-sens").addEventListener("change", () => { if ($("#bulk-sens").value) bulk("sensitivity"); });
}

async function bulk(action) {
  const ids = [...state.selected];
  if (action === "clear") { state.selected.clear(); renderDocTable(); return; }
  if (action === "ask") { showTab("chat"); await newChat({ doc_ids: ids }); return; }
  const body = { doc_ids: ids, action };
  if (action === "move") {
    const v = $("#bulk-folder").value;
    if (v === "__") { alert("移動先のフォルダを選んでください（左のフォルダへドラッグしても移動できます）"); return; }
    body.folder = v;
  }
  if (action === "sensitivity") body.sensitivity = $("#bulk-sens").value;
  if (action === "delete" && !confirm(`${ids.length} 件の文書を削除しますか？（原本と索引を削除します）`)) return;
  if (action === "reindex" && !confirm(`${ids.length} 件をテキスト抽出から処理し直します。よろしいですか？`)) return;
  const r = await api("/api/docs/bulk", body);
  if (r.error) { alert(r.error); return; }
  if (action === "delete" || action === "move") state.selected.clear();
  toast({ move: `${ids.length} 件を移動しました`, sensitivity: "区分を変えました（埋め込みを作り直します）",
    reindex: "再処理を始めました", delete: `${ids.length} 件を削除しました` }[action]);
  loadDocs(); pollStatus();
}

// アップロード（ファイル・フォルダごと）
async function filesFromDrop(dt) {
  const entries = [...(dt.items || [])].map((it) => it.webkitGetAsEntry && it.webkitGetAsEntry()).filter(Boolean);
  if (!entries.length) return [...dt.files].map((file) => ({ file, rel: "" }));
  const out = [];
  async function walk(entry, prefix) {
    if (entry.isFile) {
      const file = await new Promise((res, rej) => entry.file(res, rej));
      out.push({ file, rel: prefix });
    } else if (entry.isDirectory) {
      const reader = entry.createReader();
      const dir = prefix ? `${prefix}/${entry.name}` : entry.name;
      for (;;) {
        const batch = await new Promise((res, rej) => reader.readEntries(res, rej));
        if (!batch.length) break;
        for (const e of batch) await walk(e, dir);
      }
    }
  }
  for (const e of entries) await walk(e, "");
  return out;
}

async function uploadEntries(entries, baseFolder) {
  const log = $("#upload-log");
  const base = (baseFolder ?? $("#up-folder").value).trim().replace(/^\/+|\/+$/g, "");
  const sens = $("#up-sens").value;
  const tags = $("#up-tags").value.trim();
  const ok = entries.filter(({ file }) => !state.supported.length
    || state.supported.includes((file.name.match(/\.[^.]+$/) || [""])[0].toLowerCase()));
  const skipped = entries.length - ok.length;
  if (skipped) {
    const line = document.createElement("div");
    line.textContent = `ℹ 未対応の形式・隠しファイル ${skipped} 件は取り込みませんでした`;
    log.prepend(line);
  }
  for (const { file, rel } of ok) {
    if (file.name.startsWith(".") || file.name.startsWith("~$")) continue;
    const folder = [base, rel].filter(Boolean).join("/");
    const line = document.createElement("div");
    line.textContent = `⏫ ${folder ? folder + "/" : ""}${file.name} を送信中…`;
    log.prepend(line);
    const qs = new URLSearchParams({ name: file.name, folder, sensitivity: sens, tags });
    try {
      const res = await fetch(`/api/docs/upload?${qs}`, {
        method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file,
      });
      const r = await res.json();
      line.textContent = r.error ? `❌ ${file.name}: ${r.error}`
        : r.created ? `✅ ${folder ? "📁 " + folder + " / " : ""}${file.name}: 登録しました（取り込み処理を開始）`
          : `ℹ ${file.name}: 同じ内容の文書が登録済みです（${r.doc.title}）`;
    } catch (e) {
      line.textContent = `❌ ${file.name}: ${e.message}`;
    }
  }
  loadDocs(); pollStatus();
}

const dz = $("#dropzone");
["dragenter", "dragover"].forEach((t) => dz.addEventListener(t, (ev) => {
  if (![...ev.dataTransfer.types].includes("Files")) return;
  ev.preventDefault(); dz.classList.add("drag");
}));
["dragleave", "drop"].forEach((t) => dz.addEventListener(t, (ev) => { ev.preventDefault(); dz.classList.remove("drag"); }));
dz.addEventListener("drop", async (ev) => {
  if (!ev.dataTransfer.files.length) return;
  uploadEntries(await filesFromDrop(ev.dataTransfer));
});
$("#file-input").addEventListener("change", (ev) => {
  uploadEntries([...ev.target.files].map((file) => ({ file, rel: "" }))); ev.target.value = "";
});
$("#dir-input").addEventListener("change", (ev) => {
  const entries = [...ev.target.files].map((file) => {
    const parts = (file.webkitRelativePath || file.name).split("/");
    return { file, rel: parts.slice(0, -1).join("/") };
  });
  uploadEntries(entries); ev.target.value = "";
});
$("#load-samples").addEventListener("click", async () => {
  const r = await api("/api/samples", {});
  $("#upload-log").innerHTML = (r.docs || []).map((d) =>
    `<div class="dt-line">${d.created ? "✅" : "ℹ"} ${nm(d.title)}${d.created ? "" : "（登録済み）"}</div>`).join("");
  loadDocs(); pollStatus();
});

async function docSearch() {
  const q = $("#doc-search").value.trim();
  if (!q) { $("#search-results").innerHTML = ""; return; }
  $("#search-results").innerHTML = '<p class="hint">検索中…</p>';
  const r = await api("/api/search", { q, folder: state.folderFilter });
  $("#search-results").innerHTML = (r.results || []).map((g) => `<div class="search-hit">
      <div class="dt-line"><span class="doc-title nm" data-open="${g.doc_id}" data-full="${esc(g.title)}">${esc(g.title)}</span> ${sensBadge(g.sensitivity)}</div>
      ${g.hits.map((h) => `<div class="hit" data-open="${g.doc_id}" data-chunk="${esc(h.chunk_id)}" data-page="${h.page || ""}">
        <b>${esc(h.locator)}</b> ${esc(h.snippet)}</div>`).join("")}</div>`).join("")
    + ((r.results || []).length ? "" : '<p class="hint">一致する文書はありません。</p>')
    + `<p class="hint"><a href="#" id="search-clear">検索結果を閉じる</a></p>`;
  $$("#search-results [data-open]").forEach((el) => el.addEventListener("click", (ev) => {
    ev.stopPropagation();
    openDoc(el.dataset.open, { chunkId: el.dataset.chunk, page: Number(el.dataset.page) || null });
  }));
  $("#search-clear").addEventListener("click", (ev) => { ev.preventDefault(); $("#search-results").innerHTML = ""; });
}
$("#doc-search-btn").addEventListener("click", docSearch);
$("#doc-search").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.isComposing) docSearch(); });

// 文書の情報（編集・読み込み結果）
let editing = null;
let readingsTimer = null;
function editDoc(id) {
  const d = state.docs.find((x) => x.id === id);
  if (!d) return;
  editing = d;
  $("#doc-modal-body").innerHTML = `
    <label class="field-label">タイトル</label><input type="text" id="dm-title" value="${esc(d.title)}">
    <div class="two">
      <div><label class="field-label">フォルダ</label><select id="dm-folder">${folderOptions(d.folder)}</select></div>
      <div><label class="field-label">タグ（カンマ区切り）</label><input type="text" id="dm-tags" value="${esc((d.tags || []).join(", "))}"></div>
    </div>
    <label class="field-label">区分</label>
    <select id="dm-sens"><option value="internal">社外秘（ローカル LLM のみで処理）</option>
      <option value="public">公開（クラウド LLM でも処理可）</option></select>
    <div class="muted top-space">${esc(d.filename)} ・ ${fmtSize(d.size)} ・ ${d.chars.toLocaleString()} 文字 ・ 登録 ${fmtDate(d.created_at)}</div>
    ${(d.warnings || []).length ? `<label class="field-label">警告</label>${d.warnings.map((w) => `<div class="warn-line">⚠ ${esc(w)}</div>`).join("")}` : ""}
    ${d.error ? `<div class="warn-line" style="color:var(--ng)">❌ ${esc(d.error)}</div>` : ""}
    <h3 class="sec-title">読み込み結果${infoBtn("dm-readings")}</h3>
    ${infoBody("dm-readings", "要約・グラフ・埋め込みを、どの LLM で作ったか。LLM ごとに残り、使うものを選べます。")}
    <div id="dm-readings"><p class="hint">読み込み中…</p></div>
    <h3 class="sec-title">別の LLM・方式で読み込む${infoBtn("dm-reread")}</h3>
    ${infoBody("dm-reread", "今の結果は残り、読み込み終わると新しい結果に切り替わります（上の一覧で戻せます）。")}
    <div class="read-form">
      <label class="mini">LLM <select id="rd-profile" class="inline-select"></select></label>
      <label class="mini">モデル <input type="text" id="rd-model" class="inline-input" placeholder="空なら設定どおり"></label>
      <label class="mini">グラフの作り方 <select id="rd-mode" class="inline-select">
        <option value="standard">標準</option><option value="fast">高速（説明なし）</option><option value="terms">語の共起（LLM なし）</option></select></label>
      <label class="mini"><input type="checkbox" id="rd-summary" checked> 要約</label>
      <label class="mini"><input type="checkbox" id="rd-graph" checked> グラフ</label>
      <button class="btn small primary" id="rd-run">読み込む</button>
      <span class="hint" id="rd-msg"></span>
    </div>`;
  $("#dm-sens").value = d.sensitivity;
  const prof = $("#rd-profile");
  const st = state.status ? state.status.profiles : {};
  prof.innerHTML = `<option value="local">ローカル（${esc((st.local && st.local.model) || "未設定")}）</option>`
    + (d.sensitivity === "public" ? `<option value="cloud">クラウド（${esc((st.cloud && st.cloud.model) || "未設定")}）</option>` : "");
  const ragCfg = (state.config && state.config.rag) || {};
  $("#rd-mode").value = ragCfg.graph_method === "lazy" ? "terms" : (ragCfg.graph_mode || "standard");
  $("#rd-run").addEventListener("click", readWithLlm);
  $("#doc-modal").classList.remove("hidden");
  loadReadings();
  clearInterval(readingsTimer);
  readingsTimer = setInterval(() => {
    if ($("#doc-modal").classList.contains("hidden")) { clearInterval(readingsTimer); return; }
    const doc = state.docs.find((x) => editing && x.id === editing.id);
    if (doc && (doc.stage || doc.status !== "ready")) loadReadings();
  }, 3000);
}

async function readWithLlm() {
  const stages = [];
  if ($("#rd-summary").checked) stages.push("summary");
  if ($("#rd-graph").checked) stages.push("graph");
  const r = await api(`/api/docs/${editing.id}/read`, {
    profile: $("#rd-profile").value, model: $("#rd-model").value.trim(), graph_mode: $("#rd-mode").value, stages,
  });
  $("#rd-msg").textContent = r.error ? `❌ ${r.error}` : "✅ 読み込みを始めました（文書一覧で進み具合が見えます）";
  if (!r.error) { pollStatus(); setTimeout(() => loadReadings(), 800); }
}

async function loadReadings() {
  if (!editing) return;
  const box = $("#dm-readings");
  const r = await api(`/api/docs/${editing.id}/readings`);
  if (r.error) { box.innerHTML = `<p class="hint">${esc(r.error)}</p>`; return; }
  const embedCur = Object.values(r.embed_spaces || {});
  const groups = ["graph", "summary", "embed"].map((stage) => {
    const items = r.readings.filter((x) => x.stage === stage);
    if (!items.length) return `<div class="rd-group"><div class="rd-stage">${STAGE_NAME[stage]}</div><p class="hint">まだありません</p></div>`;
    return `<div class="rd-group"><div class="rd-stage">${STAGE_NAME[stage]}</div>${items.map((x) => {
      const c = x.chunks || {};
      const total = (x.data && x.data.chunks_total) || 0;
      let stats = "";
      if (stage === "graph") {
        stats = `エンティティ ${x.entities ?? 0}・関係 ${x.relations ?? 0} ・ チャンク ${c.done || 0}/${total || "?"}`
          + `${(c.failed || 0) + (c.error || 0) ? `（失敗 ${(c.failed || 0) + (c.error || 0)}）` : ""}`;
      } else if (stage === "summary") {
        stats = esc(((x.data && x.data.summary) || "").slice(0, 60)) + "…";
      } else {
        stats = `${(x.data && x.data.dims) || "?"} 次元`
          + (embedCur.includes(x.llm_key) ? "" : "・<span class=\"warn-text\">設定中の埋め込みモデルと違うため検索には使いません</span>");
      }
      const canUse = !x.active && stage !== "embed" && ["done", "partial", "paused"].includes(x.status);
      const canResume = stage === "graph" && ["paused", "partial", "error"].includes(x.status);
      const canRetry = stage === "graph" && ((c.failed || 0) + (c.error || 0)) > 0 && x.status !== "running";
      return `<div class="rd-item ${x.active ? "active" : ""}">
        <div class="rd-main"><span class="rd-mark">${x.active ? "● 使用中" : "○"}</span>
          <b>${esc(x.label)}</b> <span class="badge ${x.status === "done" ? "ok" : x.status === "running" ? "busy" : "ng"}">${READING_STATUS[x.status] || x.status}</span>
          ${stage === "graph" && x.mode ? `<span class="badge">${MODE_LABEL[x.mode] || x.mode}</span>` : ""}
          <span class="muted">${fmtDate(x.updated_at)}${x.seconds ? `・${Math.round(x.seconds)} 秒` : ""}</span></div>
        <div class="rd-sub">${stats}</div>
        ${(x.warnings || []).map((w) => `<div class="warn-line">⚠ ${esc(w)}</div>`).join("")}
        <div class="rd-acts">
          ${canUse ? `<button class="btn small" data-act="activate" data-rid="${x.id}">これを使う</button>` : ""}
          ${canResume ? `<button class="btn small" data-act="resume" data-rid="${x.id}">続きから再開</button>` : ""}
          ${canRetry ? `<button class="btn small" data-act="retry" data-rid="${x.id}">失敗したチャンクをやり直す</button>` : ""}
          ${stage === "graph" ? `<button class="btn small" data-act="log" data-rid="${x.id}">チャンクごとの記録</button>` : ""}
          <button class="btn small danger" data-act="delete" data-rid="${x.id}">削除</button>
        </div>
        <div class="rd-log hidden" id="log-${x.id}"></div>
      </div>`;
    }).join("")}</div>`;
  }).join("");
  const open = $$(".rd-log:not(.hidden)", box).map((el) => el.id);
  box.innerHTML = groups;
  $$("[data-act]", box).forEach((el) => el.addEventListener("click", () => readingAction(el.dataset.act, el.dataset.rid)));
  for (const id of open) { const el = document.getElementById(id); if (el) showChunkLog(id.slice(4)); }
}

async function showChunkLog(rid) {
  const el = $(`#log-${rid}`);
  const r = await api(`/api/docs/${editing.id}/readings?log=${rid}`);
  const rows = (r.log || []).map((l) => `<tr class="st-${l.status}"><td>${esc(l.locator || l.chunk_id)}</td>
      <td>${{ done: "✅", failed: "❌", error: "⚠" }[l.status] || ""} ${esc(l.status)}</td>
      <td class="num">${l.entities}</td><td class="num">${l.relations}</td><td class="num">${l.seconds}</td>
      <td class="num">${l.attempts}</td><td class="reason">${esc(l.reason || l.finish || "")}</td></tr>`).join("");
  el.innerHTML = rows ? `<table class="log-table"><tr><th>箇所</th><th>結果</th><th class="num">実体</th><th class="num">関係</th><th class="num">秒</th><th class="num">試行</th><th>理由・終了</th></tr>${rows}</table>`
    : '<p class="hint">まだ記録がありません。</p>';
  el.classList.remove("hidden");
}

async function readingAction(act, rid) {
  if (act === "log") {
    const el = $(`#log-${rid}`);
    if (!el.classList.contains("hidden")) { el.classList.add("hidden"); return; }
    showChunkLog(rid);
    return;
  }
  if (act === "delete" && !confirm("この読み込み結果を削除しますか？（使用中なら、残りの新しい結果に切り替わります）")) return;
  let r;
  if (act === "activate" || act === "delete") {
    r = await api(`/api/docs/${editing.id}/readings/${rid}/${act}`, {});
  } else {
    r = await api(`/api/docs/${editing.id}/reindex`, { reading_id: rid, policy: act === "resume" ? "resume" : "retry_failed" });
  }
  if (r.error) { alert(r.error); return; }
  toast({ activate: "使う読み込み結果を切り替えました", delete: "読み込み結果を削除しました",
    resume: "続きから再開します", retry: "失敗したチャンクをやり直します" }[act]);
  await loadDocs(true);
  loadReadings();
  pollStatus();
}

$("#dm-close").addEventListener("click", () => $("#doc-modal").classList.add("hidden"));
$("#dm-save").addEventListener("click", async () => {
  const r = await api(`/api/docs/${editing.id}/update`, {
    title: $("#dm-title").value, folder: $("#dm-folder").value,
    tags: $("#dm-tags").value.split(/[,、]/).map((t) => t.trim()).filter(Boolean),
    sensitivity: $("#dm-sens").value,
  });
  if (r.error) { alert(r.error); return; }
  $("#doc-modal").classList.add("hidden");
  loadDocs();
});
$("#dm-reindex").addEventListener("click", async () => {
  await api(`/api/docs/${editing.id}/reindex`, {});
  $("#doc-modal").classList.add("hidden");
  loadDocs(); pollStatus();
});
$("#dm-delete").addEventListener("click", async () => {
  if (!confirm(`「${editing.title}」を削除しますか？（原本と索引を削除します）`)) return;
  await api(`/api/docs/${editing.id}/delete`, {});
  $("#doc-modal").classList.add("hidden");
  loadDocs();
});

// ---------------------------------------------------------------- グラフ

let gview = null;
let gdata = null;
function graphView() {
  if (!gview) {
    gview = new GraphView($("#g-canvas"), {
      tooltip: $("#g-tooltip"), height: 620, onSelect: (n) => renderGraphDetail(n),
    });
  }
  return gview;
}

const GRAPH_VIEW_TEXT = {
  entities: { subtitle: "取り込み時に文書から抽出したエンティティと関係", unit: "エンティティ", search: "エンティティを検索（Enter で移動）" },
  folders: { subtitle: "フォルダを丸（大きさ＝エンティティの数）、共通のエンティティを線（太さ＝共通の度合い）にした全体図", unit: "フォルダ", search: "フォルダを検索（Enter で移動）" },
  docs: { subtitle: "文書を丸（大きさ＝エンティティの数・色＝フォルダ）、共通のエンティティを線にした全体図", unit: "文書", search: "文書を検索（Enter で移動）" },
};
const COLOR_NAME = { community: "コミュニティ", type: "種別", folder: "フォルダ" };

function graphViewMode() { return state.graphView || "entities"; }

function syncGraphControls() {
  const view = graphViewMode();
  $$("#g-view [data-view]").forEach((b) => {
    b.classList.toggle("on", b.dataset.view === view);
    b.setAttribute("aria-checked", b.dataset.view === view ? "true" : "false");
  });
  $("#g-subtitle").textContent = GRAPH_VIEW_TEXT[view].subtitle;
  $("#g-search").placeholder = GRAPH_VIEW_TEXT[view].search;
  $("#g-doc").classList.toggle("hidden", view !== "entities");
  const color = $("#g-color");
  if (view !== "entities") { color.value = "folder"; color.disabled = true; } else { color.disabled = false; }
  $("#g-isolated").closest("label").classList.toggle("hidden", view !== "entities");
  $("#g-emoji").closest("label").classList.toggle("hidden", view !== "entities");
}

/* ---- 絵文字モード: エンティティの丸の中に種別の絵文字（絵文字は辞書の「種別」タブで決める・空なら自動） ---- */
function glyphOf(type) {
  return (gdata && gdata.type_glyphs && gdata.type_glyphs[type]) || "🏷️";
}
function emojiMode() { return graphViewMode() === "entities" && $("#g-emoji").checked && !!gdata; }
function applyGlyphs() { graphView().setGlyphs(emojiMode() ? (n) => glyphOf(n.type) : null); }

async function loadGraph() {
  if (!state.docs.length) await loadDocs(true);
  const view = graphViewMode();
  syncGraphControls();
  const fsel = $("#g-folder");
  const fcur = fsel.value;
  fsel.innerHTML = '<option value="">すべてのフォルダ</option>' + state.folders.filter((f) => f.path)
    .map((f) => `<option value="${esc(f.path)}" title="${esc(f.path)}">${"　".repeat(f.depth - 1)}📁 ${esc(clip(f.name, 30))}（${f.count}）</option>`).join("");
  fsel.value = [...fsel.options].some((o) => o.value === fcur) ? fcur : "";
  fsel.title = fsel.value ? `対象フォルダ: ${fsel.value}` : "対象フォルダ（配下を含む）";
  const sel = $("#g-doc");
  const cur = sel.value;
  const folder = fsel.value;
  sel.innerHTML = '<option value="">すべての文書</option>' + state.docs
    .filter((d) => d.flags && d.flags.graph)
    .filter((d) => !folder || d.folder === folder || d.folder.startsWith(folder + "/"))
    .map((d) => `<option value="${d.id}" title="${esc(d.title)}">${esc(clip(d.title, 40))}</option>`).join("");
  sel.value = [...sel.options].some((o) => o.value === cur) ? cur : "";
  sel.title = sel.value ? `対象文書: ${sel.selectedOptions[0].title}` : "対象文書";
  const gv = graphView();
  gv.resize();
  $("#g-hint").textContent = "読み込み中…";
  const qs = new URLSearchParams({ limit: $("#g-limit").value, folder, view, depth: $("#g-depth").value,
    doc: view === "entities" ? sel.value : "" });
  const data = await api(`/api/graph?${qs}`);
  renderGraphDetail(null);
  if (data.error) {
    $("#g-hint").textContent = data.error;
    $("#g-legend").innerHTML = "";
    gv.emptyMessage = data.error.slice(0, 60);
    gdata = null;
    gv.setData({ nodes: [], edges: [], communities: [] });
    return;
  }
  gdata = data;
  gv.emptyMessage = "";
  gv.setColorMode(view === "entities" ? $("#g-color").value : "folder");
  gv.setShowIsolated(view !== "entities" || $("#g-isolated").checked);
  gv.setData(data);
  applyGlyphs();
  updateGraphHint(); renderLegend();
}

function updateGraphHint() {
  if (!gdata) return;
  const st = graphView().stats();
  const view = graphViewMode();
  let note;
  if (view === "entities") {
    note = `エンティティ ${gdata.total_nodes} / 関係 ${gdata.total_edges} ・ 表示 ${st.shown} ノード`;
    if (gdata.truncated) note += "（関係の多い順に上限まで）";
    if (st.isolated && !$("#g-isolated").checked) note += ` ・ 孤立ノード ${st.isolated} 件は非表示`;
    if ($("#g-color").value === "folder") note += " ・ 点線の輪は複数のフォルダに出てくるエンティティ";
    if (emojiMode()) note += " ・ 丸の中の絵文字は種別（辞書の「種別」タブで変えられる）";
    note += "。ホイールで拡大縮小、背景ドラッグで移動、クリックで詳細。";
  } else {
    const unit = GRAPH_VIEW_TEXT[view].unit;
    note = `${unit} ${gdata.total_nodes} ・ 共通のエンティティでつながる組 ${gdata.total_edges}（各${unit}の強い順に 8 本まで表示）`
      + `${gdata.truncated ? `・エンティティの多い順に ${st.shown} 件` : ""}。`
      + (view === "folders" ? "丸をクリックすると共通のエンティティ、「中を見る」でそのフォルダのエンティティのグラフへ。"
        : "丸をクリックすると共通のエンティティ、「この文書のグラフ」でその文書のエンティティへ。");
  }
  $("#g-hint").textContent = note;
}

function renderLegend() {
  const items = graphView().legend();
  const mode = graphViewMode() === "entities" ? $("#g-color").value : "folder";
  const emoji = emojiMode();
  let html = `<div class="muted">凡例（${COLOR_NAME[mode] || mode}・クリックで強調）</div>`
    + items.map((it) => `<div class="legend-row" data-key="${esc(it.key)}">
      <span class="sw" style="background:${it.color}"></span>${emoji && mode === "type" ? `<span class="glyph">${esc(glyphOf(it.key))}</span>` : ""}${nm(it.label, clip(it.label, 30), "lg-name")}<span class="cnt">${it.count}</span></div>`).join("");
  if (emoji && mode !== "type") {
    const counts = new Map();
    for (const n of graphView().nodes) counts.set(n.type, (counts.get(n.type) || 0) + 1);
    html += `<div class="muted top-space">種別（丸の中の絵文字・クリックで強調）</div>`
      + [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 12).map(([t, c]) => `<div class="legend-row" data-tkey="${esc(t)}">
        <span class="glyph">${esc(glyphOf(t))}</span>${nm(String(t), clip(t, 30), "lg-name")}<span class="cnt">${c}</span></div>`).join("");
  }
  $("#g-legend").innerHTML = html;
  $$("#g-legend [data-key]").forEach((el) => el.addEventListener("click", () => {
    if (mode === "community") graphView().highlightCommunity(el.dataset.key);
    else graphView().highlightKey(el.dataset.key);
  }));
  $$("#g-legend [data-tkey]").forEach((el) => el.addEventListener("click", () => graphView().highlightKey(el.dataset.tkey, "type")));
}

function drillInto(view, folder, docId) {
  state.graphView = view;
  if (folder !== undefined) {
    const fsel = $("#g-folder");
    if (![...fsel.options].some((o) => o.value === folder)) {
      fsel.insertAdjacentHTML("beforeend", `<option value="${esc(folder)}">📁 ${esc(folder)}</option>`);
    }
    fsel.value = folder;
  }
  loadGraph().then(() => { if (docId) { $("#g-doc").value = docId; loadGraph(); } });
}

function renderGraphDetail(node) {
  const box = $("#g-detail");
  if (!node) {
    box.innerHTML = graphViewMode() === "entities"
      ? '<p class="hint">ノードをクリックすると、説明・関係・出典文書が表示されます。</p>'
      : `<p class="hint">${GRAPH_VIEW_TEXT[graphViewMode()].unit}をクリックすると、主なエンティティ・中の文書・つながる${GRAPH_VIEW_TEXT[graphViewMode()].unit}（共通のエンティティ）が表示されます。</p>`;
    return;
  }
  const rels = graphView().neighbors(node.id);
  const docs = (node.doc_ids || []).map((id, i) =>
    `<li><a href="#" data-doc="${esc(id)}">${esc((node.docs || [])[i] || id)}</a></li>`).join("");
  if (node.kind === "folder" || node.kind === "doc") {
    const isFolder = node.kind === "folder";
    const unit = isFolder ? "フォルダ" : "文書";
    box.innerHTML = `<div class="detail-title">${isFolder ? "📁" : "📄"} ${esc(node.name)}</div>
      <div class="muted">${isFolder ? `文書 ${node.doc_count} 件 ・ ` : `📁 ${esc(node.folder || "")} ・ `}エンティティ ${node.size} ・ つながる${unit} ${rels.length}</div>
      ${(node.entities || []).length ? `<div class="muted top-space">主なエンティティ</div><div class="ent-chips">${node.entities.map((e) => `<span class="chip">${esc(e)}</span>`).join("")}</div>` : ""}
      ${isFolder && docs ? `<div class="muted top-space">文書${node.doc_count > 8 ? `（${node.doc_count} 件中 8 件）` : ""}</div><ul>${docs}</ul>` : ""}
      <div class="row wrap gap-s top-space">
        ${isFolder ? `<button class="btn small primary" id="g-into">中を見る（エンティティのグラフ）</button>
          <button class="btn small" id="g-sub">中のフォルダの全体図</button>`
          : `<button class="btn small primary" id="g-into">この文書のグラフ</button><button class="btn small" id="g-open">文書を開く</button>`}
        <button class="btn small" id="g-ask">ここに質問</button>
      </div>
      <div class="muted top-space">つながる${unit}（共通のエンティティの多い順）</div>
      ${rels.slice(0, 40).map((r) => `<div class="detail-rel" data-id="${esc(r.node.id)}">↔ <b>${esc(r.node.name)}</b>
        <span class="muted">共通 ${r.edge.shared ?? ""} 件</span><br><span class="muted">${esc((r.edge.description || "").slice(0, 160))}</span></div>`).join("")
        || `<p class="hint">共通のエンティティでつながる${unit}はありません。</p>`}`;
    $$("[data-id]", box).forEach((el) => el.addEventListener("click", () => graphView().focus(el.dataset.id)));
    $$("[data-doc]", box).forEach((el) => el.addEventListener("click", (ev) => { ev.preventDefault(); openDoc(el.dataset.doc); }));
    $("#g-into").addEventListener("click", () => (isFolder ? drillInto("entities", node.key) : drillInto("entities", undefined, node.key)));
    if (isFolder) {
      $("#g-sub").addEventListener("click", () => { $("#g-depth").value = "1"; drillInto("folders", node.key); });
    } else {
      $("#g-open").addEventListener("click", () => openDoc(node.key));
    }
    $("#g-ask").addEventListener("click", async () => {
      showTab("chat");
      await newChat(isFolder ? { folders: [node.key] } : { doc_ids: [node.key] });
      $("#q").focus();
    });
    return;
  }
  const folders = (node.folders || []).length ? `<div class="muted">📁 ${esc(node.folders.slice(0, 4).join("・"))}${node.folders.length > 4 ? ` ほか ${node.folders.length - 4}` : ""}</div>` : "";
  box.innerHTML = `<div class="detail-title">${esc(node.name)}${node.dict ? ' <span class="badge dict" title="エンティティ辞書に登録（名前・種別・別名を決めた）">辞書</span>' : ""}</div>
    <div class="muted">${node.type ? `<span class="glyph">${esc(glyphOf(node.type))}</span>` : ""}${esc(node.type || "")}${node.community ? " ・ " + esc(node.community) : ""} ・ 関係 ${rels.length}</div>
    ${(node.aliases || []).length ? `<div class="muted">別名: ${esc(node.aliases.join("、"))}</div>` : ""}
    ${folders}
    ${node.found ? `<div class="muted" title="辞書の「本文から探す」で、LLM が拾わなかったチャンクにも足した数">本文から検出: ${node.found} か所</div>` : ""}
    <p>${esc(node.description || "（説明なし）")}</p>
    ${docs ? `<div class="muted">出典文書</div><ul>${docs}</ul>` : ""}
    <button class="btn small" id="g-ask">このエンティティについて質問</button>
    <div class="row wrap gap-s top-space">
      <button class="btn small" data-edit="rename" title="名前を変える。ほかのエンティティと同じ名前にすると統合する（元の名前は別名として残る）">名前の変更・統合</button>
      <button class="btn small" data-edit="type">種別を変える</button>
      <button class="btn small" data-edit="relation">関係を追加</button>
      <button class="btn small danger" data-edit="exclude">グラフから外す</button>
    </div>
    <div id="g-edit"></div>
    <div class="muted top-space">関係（強い順）</div>
    ${rels.slice(0, 40).map((r) => `<div class="detail-rel" data-id="${esc(r.node.id)}"><button class="btn small x" data-hide="${esc(r.node.id)}" title="この関係をグラフから外す（エンティティ辞書で取り消せる）">外す</button>→ <b>${esc(r.node.name)}</b>
      ${r.edge.manual ? '<span class="badge dict">手で追加</span>' : ""}<span class="muted">強さ${r.edge.strength ?? ""}</span><br><span class="muted">${esc((r.edge.description || "").slice(0, 120))}</span></div>`).join("")
      || '<p class="hint">関係はありません。</p>'}`;
  $$("[data-id]", box).forEach((el) => el.addEventListener("click", () => graphView().focus(el.dataset.id)));
  $$("[data-doc]", box).forEach((el) => el.addEventListener("click", (ev) => { ev.preventDefault(); openDoc(el.dataset.doc); }));
  $("#g-ask").addEventListener("click", async () => {
    showTab("chat");
    await newChat({ doc_ids: node.doc_ids || [] });
    $("#q").value = `${node.name}について、関係する人・組織・経緯も含めて教えて`;
    $("#q").focus();
  });
  $$("[data-edit]", box).forEach((b) => b.addEventListener("click", () => openGraphEdit(node, b.dataset.edit)));
  $$("[data-hide]", box).forEach((b) => b.addEventListener("click", async (ev) => {
    ev.stopPropagation();
    const other = rels.find((r) => r.node.id === b.dataset.hide);
    const r = await api("/api/entity-dict/relation-hide", { source: node.id, target: b.dataset.hide,
      source_name: node.name, target_name: other ? other.node.name : "" });
    if (r.error) { toast(r.error); return; }
    afterGraphEdit(node.id, `「${node.name}」—「${other ? other.node.name : ""}」の関係を外しました`);
  }));
}

/* ---- グラフの手直し（エンティティ辞書へ書く。グラフを作るときに当てるので読み直しても消えない） ---- */

const CORP_RE = /^(株式会社|有限会社|合同会社|合資会社|一般社団法人|公益財団法人|\(株\)|㈱|\(有\))|(株式会社|有限会社|合同会社|合資会社|\(株\)|㈱|\(有\)|inc\.?|corp\.?|co\.,?ltd\.?|ltd\.?|k\.k\.)$/;
function normName(s) {
  let k = String(s || "").normalize("NFKC").replace(/\s+/g, "").toLowerCase();
  for (let prev = null; prev !== k;) { prev = k; k = k.replace(CORP_RE, ""); }
  return k;
}

function graphNodeByName(name) {
  const k = normName(name);
  if (!k || !gdata) return null;
  return gdata.nodes.find((n) => n.id === k || normName(n.name) === k
    || (n.aliases || []).some((a) => normName(a) === k)) || null;
}

function fillDictLists(types) {
  const nodes = (gdata && gdata.nodes) || [];
  const names = new Set([...nodes.map((n) => n.name), ...((dictState && dictState.entries) || []).map((e) => e.name)]);
  $("#dict-names").innerHTML = [...names].sort().map((n) => `<option value="${esc(n)}">`).join("");
  const ts = new Set([...(types || (dictState && dictState.types) || []), ...nodes.map((n) => n.type).filter(Boolean)]);
  $("#dict-types").innerHTML = [...ts].map((t) => `<option value="${esc(t)}">`).join("");
}

async function afterGraphEdit(focusKey, msg) {
  await loadGraph();
  let shown = !focusKey || graphView().focus(focusKey);
  if (!shown && !$("#g-isolated").checked && gdata && gdata.nodes.some((n) => n.id === focusKey)) {
    $("#g-isolated").checked = true;          // 関係の無いエンティティになったら孤立ノードも表示して見せる
    graphView().setShowIsolated(true);
    shown = graphView().focus(focusKey);
  }
  toast(msg);
  $("#g-hint").textContent = `${msg}。取り消しは「エンティティ辞書」から。`;
}

async function openGraphEdit(node, kind) {
  const box = $("#g-edit");
  if (!dictState) dictState = await api("/api/entity-dict");
  fillDictLists();
  if (kind === "exclude") {
    if (!confirm(`「${node.name}」をグラフから外しますか？\n（相談のグラフ検索にも使わなくなります。エンティティ辞書の「外す語」から消せば元に戻ります）`)) return;
    const r = await api("/api/entity-dict/exclude", { key: node.id, name: node.name });
    if (r.error) { toast(r.error); return; }
    afterGraphEdit(null, `「${node.name}」をグラフから外しました`);
    return;
  }
  const form = {
    rename: { label: "新しい名前（ほかのエンティティの名前にすると統合）", list: "dict-names", value: node.name,
      hint: `元の名前「${node.name}」は別名として残り、文書の言及は新しい名前にまとまります。`, ok: "変更" },
    type: { label: "種別（一覧から選ぶか、自由に入力）", list: "dict-types", value: node.type || "",
      hint: "この種別で色分け・表示します（LLM での読み直しは不要）。", ok: "変更" },
    relation: { label: "つなぐ相手のエンティティ", list: "dict-names", value: "",
      hint: "グラフにまだ無い名前でも登録できます（その名前のエンティティが出てきたらつながります）。", ok: "追加" },
  }[kind];
  box.innerHTML = `<div class="g-edit">
    <label class="field-label">${form.label}</label>
    <input type="text" id="ge-value" list="${form.list}" value="${esc(form.value)}" autocomplete="off">
    ${kind === "relation" ? '<input type="text" id="ge-desc" placeholder="関係の説明（例: 筐体を製造）">' : ""}
    <div class="hint" id="ge-hint">${esc(form.hint)}</div>
    <div class="row gap-s"><button class="btn small primary" id="ge-ok">${form.ok}</button><button class="btn small" id="ge-cancel">やめる</button></div>
  </div>`;
  const input = $("#ge-value");
  input.focus(); input.select();
  if (kind === "rename") {
    input.addEventListener("input", () => {
      const other = graphNodeByName(input.value);
      const merging = other && other.id !== node.id;
      $("#ge-hint").textContent = merging
        ? `「${other.name}」に統合します（関係・出典・別名をまとめ、「${node.name}」は別名になります）。`
        : form.hint;
      $("#ge-ok").textContent = merging ? "統合" : "変更";
    });
  }
  $("#ge-cancel").addEventListener("click", () => { box.innerHTML = ""; });
  const submit = async () => {
    const value = input.value.trim();
    if (!value) { input.focus(); return; }
    let r;
    if (kind === "rename") {
      if (value === node.name) { box.innerHTML = ""; return; }
      r = await api("/api/entity-dict/rename", { key: node.id, name: node.name, to: value });
    } else if (kind === "type") {
      r = await api("/api/entity-dict/type", { key: node.id, name: node.name, type: value });
    } else {
      r = await api("/api/entity-dict/relation", { source: node.name, target: value, description: $("#ge-desc").value });
    }
    if (r.error) { $("#ge-hint").textContent = r.error; return; }
    dictState = r;
    if (kind === "rename") {
      const rn = r.renamed;
      afterGraphEdit(rn.key, rn.merged ? `「${node.name}」を「${rn.name}」に統合しました` : `名前を「${rn.name}」に変えました`);
    } else if (kind === "type") {
      afterGraphEdit(node.id, `「${node.name}」の種別を「${value}」にしました`);
    } else {
      afterGraphEdit(node.id, `「${node.name}」—「${value}」の関係を追加しました`);
    }
  };
  $("#ge-ok").addEventListener("click", submit);
  input.addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.isComposing) submit(); });
}

/* ---- エンティティ辞書のダイアログ ---- */

let dictState = null;
let dictEditing = null;      // 編集中の行の key
let typeEditing = null;      // 編集中の種別の名前
let dictChanged = false;

async function openDict(tab) {
  dictChanged = false;
  $("#dict-modal").classList.remove("hidden");
  $("#dict-msg").textContent = "";
  renderDict(await api("/api/entity-dict"));
  showDictTab(tab || "entries");
}

function closeDict() {
  $("#dict-modal").classList.add("hidden");
  resetDictForm(); resetTypeForm();
  if (dictChanged && !$("#tab-graph").classList.contains("hidden")) loadGraph();
}

function showDictTab(tab) {
  $$("#dict-tabs [data-dtab]").forEach((b) => b.classList.toggle("on", b.dataset.dtab === tab));
  $$("#dict-modal [data-dpane]").forEach((p) => p.classList.toggle("hidden", p.dataset.dpane !== tab));
}

function dictMsg(text, isError) {
  const el = $("#dict-msg");
  el.textContent = text;
  el.style.color = isError ? "var(--ng)" : "";
}

function resetDictForm() {
  dictEditing = null;
  ["#de-name", "#de-type", "#de-aliases", "#de-desc"].forEach((id) => { $(id).value = ""; });
  $("#de-match").checked = true;
  $("#de-save").textContent = "登録";
  $("#de-cancel").classList.add("hidden");
}

function renderDict(data) {
  if (data && !data.error) dictState = data;
  const st = dictState || { entries: [], excludes: [], relations: [], types: [] };
  $("#dict-n-entries").textContent = `(${st.entries.length})`;
  $("#dict-n-excludes").textContent = `(${st.excludes.length})`;
  $("#dict-n-types").textContent = `(${(st.type_list || []).length})`;
  renderTypes(st);
  $("#dict-n-relations").textContent = `(${st.relations.length})`;
  $("#dict-entries").innerHTML = st.entries.map((e) => `<div class="dict-row">
      <div><b>${esc(e.name)}</b> ${e.type ? `<span class="badge">${esc(e.type)}</span>` : ""}
        ${e.match ? "" : '<span class="muted" title="本文の文字列照合はしない（LLM が拾った言及だけをまとめる）">本文からは探さない</span>'}
        ${e.aliases.length ? `<div class="sub">別名: ${esc(e.aliases.join("、"))}</div>` : ""}
        ${e.description ? `<div class="sub">${esc(e.description)}</div>` : ""}</div>
      <div class="ops"><button class="btn small" data-dedit="${esc(e.key)}">編集</button>
        <button class="btn small danger" data-ddel="${esc(e.key)}">削除</button></div></div>`).join("")
    || '<p class="hint">まだ登録がありません。グラフの詳細の「名前の変更・統合」「種別を変える」で直したものもここに入ります。</p>';
  $("#dx-text").value = st.excludes.map((x) => x.name).join("\n");
  $("#dict-relations").innerHTML = st.relations.map((r) => `<div class="dict-row">
      <div>${r.hidden ? '<span class="badge ng">外した</span>' : '<span class="badge dict">手で追加</span>'}
        <b>${esc(r.source_name)}</b> — <b>${esc(r.target_name)}</b>
        ${r.description ? `<div class="sub">${esc(r.description)}</div>` : ""}</div>
      <div class="ops"><button class="btn small" data-rundo="${esc(r.source)}\t${esc(r.target)}">取り消す</button></div></div>`).join("")
    || '<p class="hint">まだありません。グラフの詳細の「関係を追加」や、関係の「外す」もここに入ります。</p>';
  fillDictLists(st.types);
  $$("[data-dedit]", $("#dict-entries")).forEach((b) => b.addEventListener("click", () => {
    const e = st.entries.find((x) => x.key === b.dataset.dedit);
    if (!e) return;
    dictEditing = e.key;
    $("#de-name").value = e.name; $("#de-type").value = e.type; $("#de-aliases").value = e.aliases.join("、");
    $("#de-desc").value = e.description; $("#de-match").checked = e.match;
    $("#de-save").textContent = "保存"; $("#de-cancel").classList.remove("hidden");
    $("#de-name").focus();
  }));
  $$("[data-ddel]", $("#dict-entries")).forEach((b) => b.addEventListener("click", async () => {
    const e = st.entries.find((x) => x.key === b.dataset.ddel);
    if (e && !confirm(`「${e.name}」を辞書から消しますか？（別名でまとめていたエンティティは元に戻ります）`)) return;
    if (await dictCall("delete", { key: b.dataset.ddel })) dictMsg(`「${e ? e.name : ""}」を消しました`);
  }));
  $$("[data-rundo]", $("#dict-relations")).forEach((b) => b.addEventListener("click", async () => {
    const [source, target] = b.dataset.rundo.split("\t");
    if (await dictCall("relation-delete", { source, target })) dictMsg("取り消しました");
  }));
}

/* ---- 種別の一覧（LLM に選ばせる種別。名前の変更・まとめるはすぐ反映、追加・説明は読み直しで効く） ---- */

function renderTypes(st) {
  const list = st.type_list || [];
  const counts = st.type_counts || {};
  const listed = new Set(list.map((t) => t.name));
  const fromOf = {};
  Object.entries(st.type_map || {}).forEach(([src, dst]) => { (fromOf[dst] = fromOf[dst] || []).push(src); });
  const opts = (except) => list.filter((t) => t.name !== except)
    .map((t) => `<option value="${esc(t.name)}">${esc(t.name)}</option>`).join("");
  const row = (name, desc, extra) => {
    const n = counts[name] || 0;
    return `<div class="dict-row" data-type="${esc(name)}">
      <div><span class="glyph" title="グラフの絵文字モードで使う絵文字${extra.auto ? "（名前から自動）" : ""}">${esc(extra.glyph || "")}</span><b>${esc(name)}</b> <span class="muted">エンティティ ${n}</span>${extra.badge || ""}
        ${desc ? `<div class="sub">${esc(desc)}</div>` : ""}
        ${(fromOf[name] || []).length ? `<div class="sub">元の種別: ${esc(fromOf[name].join("、"))}（抽出済みのものもこの種別で表示）</div>` : ""}</div>
      <div class="ops">${extra.ops}</div>
      <div class="dt-merge hidden">この種別のエンティティ（${n} 件）を
        <select>${opts(name)}</select> にまとめて
        <button class="btn small danger" data-tdo="${esc(name)}">${extra.listed ? "一覧から削除" : "まとめる"}</button>
        <button class="btn small" data-tcancel>やめる</button></div>
    </div>`;
  };
  const unknown = Object.keys(counts).filter((t) => !listed.has(t)).sort((a, b) => counts[b] - counts[a]);
  $("#dict-types-list").innerHTML = list.map((t) => row(t.name, t.description, {
    listed: true, glyph: t.glyph, auto: !t.emoji,
    ops: `<button class="btn small" data-tedit="${esc(t.name)}">編集</button>
      <button class="btn small danger" data-tdel="${esc(t.name)}">削除…</button>`,
  })).join("") + (unknown.length ? `<div class="dict-sub-title">一覧に無い種別（LLM が一覧の外から付けたもの・辞書で決めたもの）</div>`
    + unknown.map((t) => row(t, "", {
      listed: false, glyph: (st.type_glyphs || {})[t] || "🏷️", auto: true, badge: ' <span class="badge">一覧に無い</span>',
      ops: `<button class="btn small" data-tadd="${esc(t)}">一覧に足す</button>
        <button class="btn small" data-tdel="${esc(t)}">まとめる…</button>`,
    })).join("") : "");
  $("#dt-note").textContent = st.types_customized ? "種別の一覧を変更しています" : "標準の種別（13 種）を使っています";
  $("#dt-reset").disabled = !st.types_customized;
  const stale = st.stale || { count: 0, docs: [] };
  const box = $("#dt-stale");
  box.classList.toggle("hidden", !stale.count);
  if (stale.count) {
    const names = stale.docs.slice(0, 3).map((d) => clip(d.title, 30)).join("・");
    box.innerHTML = `<span>種別を足す・説明を変える前に LLM で読み込んだ文書が <b>${stale.count}</b> 件あります（${esc(names)}${stale.count > 3 ? " ほか" : ""}）。
      新しい種別で拾わせるには読み直します。</span><button class="btn small primary" id="dt-reread">同じ LLM で読み直す</button>`;
    $("#dt-reread").addEventListener("click", async () => {
      if (!confirm(`${stale.count} 件の文書のグラフを、前と同じ LLM・方式で読み直します。\n文書の量によっては時間がかかります（文書タブで進み具合が分かります）。`)) return;
      const r = await dictCall("reread", {});
      if (r) dictMsg(`${r.reread} 件の読み直しを始めました（文書タブで進み具合が分かります）`);
    });
  }
  const pane = $("#dict-types-list");
  $$("[data-tedit]", pane).forEach((b) => b.addEventListener("click", () => {
    const t = list.find((x) => x.name === b.dataset.tedit);
    if (!t) return;
    typeEditing = t.name;
    $("#dt-name").value = t.name; $("#dt-desc").value = t.description; $("#dt-emoji").value = t.emoji || "";
    $("#dt-emoji").placeholder = `空なら ${t.glyph}`;
    $("#dt-save").textContent = "保存"; $("#dt-cancel").classList.remove("hidden");
    $("#dt-name").focus();
  }));
  $$("[data-tdel]", pane).forEach((b) => b.addEventListener("click", () => {
    const merge = b.closest(".dict-row").querySelector(".dt-merge");
    merge.classList.remove("hidden");
    const sel = merge.querySelector("select");
    const fallback = [...sel.options].find((o) => ["概念", "その他"].includes(o.value));
    if (fallback) sel.value = fallback.value;
  }));
  $$("[data-tcancel]", pane).forEach((b) => b.addEventListener("click", () => b.closest(".dt-merge").classList.add("hidden")));
  $$("[data-tdo]", pane).forEach((b) => b.addEventListener("click", async () => {
    const into = b.closest(".dt-merge").querySelector("select").value;
    const r = await dictCall("type-delete", { name: b.dataset.tdo, into });
    if (r) dictMsg(`種別「${b.dataset.tdo}」を「${into}」にまとめました`);
  }));
  $$("[data-tadd]", pane).forEach((b) => b.addEventListener("click", async () => {
    const r = await dictCall("type-add", { name: b.dataset.tadd });
    if (r) dictMsg(`種別「${b.dataset.tadd}」を一覧に足しました`);
  }));
}

function resetTypeForm() {
  typeEditing = null;
  $("#dt-name").value = ""; $("#dt-desc").value = ""; $("#dt-emoji").value = ""; $("#dt-emoji").placeholder = "例: 🤝";
  $("#dt-save").textContent = "追加"; $("#dt-cancel").classList.add("hidden");
}

async function dictCall(action, body) {
  const r = await api(`/api/entity-dict/${action}`, body);
  if (r.error) { dictMsg(r.error, true); return null; }
  dictChanged = true;
  renderDict(r);
  return r;
}

$("#g-dict").addEventListener("click", () => openDict());
$("#dict-close").addEventListener("click", closeDict);
$$("#dict-tabs [data-dtab]").forEach((b) => b.addEventListener("click", () => showDictTab(b.dataset.dtab)));
$("#de-cancel").addEventListener("click", resetDictForm);
$("#de-save").addEventListener("click", async () => {
  const name = $("#de-name").value.trim();
  if (!name) { $("#de-name").focus(); return; }
  const r = await dictCall("entry", { name, type: $("#de-type").value.trim(), aliases: $("#de-aliases").value,
    description: $("#de-desc").value.trim(), match: $("#de-match").checked, old_key: dictEditing || "" });
  if (r) { dictMsg(`「${r.entry.name}」を${dictEditing ? "保存" : "登録"}しました`); resetDictForm(); }
});
$("#de-bulk-add").addEventListener("click", async () => {
  const r = await dictCall("bulk", { text: $("#de-bulk").value });
  if (!r) return;
  const b = r.bulk;
  dictMsg(`${b.added} 件を登録、${b.updated} 件を更新${b.errors.length ? `。登録できなかった行: ${b.errors.join(" / ")}` : ""}`, b.errors.length > 0);
  if (!b.errors.length) $("#de-bulk").value = "";
});
$("#de-export").addEventListener("click", () => {
  const cell = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const rows = [["名前", "種別", "別名", "説明", "本文から探す"],
    ...((dictState && dictState.entries) || []).map((e) => [e.name, e.type, e.aliases.join("|"), e.description, e.match ? "1" : "0"])];
  const blob = new Blob(["﻿" + rows.map((r) => r.map(cell).join(",")).join("\r\n")], { type: "text/csv" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob); a.download = "entity-dictionary.csv"; a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
});
$("#dt-cancel").addEventListener("click", resetTypeForm);
$("#dt-save").addEventListener("click", async () => {
  const name = $("#dt-name").value.trim();
  if (!name) { $("#dt-name").focus(); return; }
  const editing = typeEditing;
  const body = { name, description: $("#dt-desc").value.trim(), emoji: $("#dt-emoji").value.trim() };
  const r = editing ? await dictCall("type-update", { old: editing, ...body }) : await dictCall("type-add", body);
  if (!r) return;
  dictMsg(editing ? (editing !== r.type.name ? `種別「${editing}」を「${r.type.name}」にしました（抽出済みのものも）` : `種別「${r.type.name}」を保存しました`)
    : `種別「${r.type.name}」を足しました`);
  resetTypeForm();
});
$("#dt-name").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.isComposing) $("#dt-save").click(); });
$("#dt-reset").addEventListener("click", async () => {
  if (!confirm("種別の一覧を標準の 13 種に戻しますか？（名前の変更・まとめも取り消します。辞書でエンティティに決めた種別はそのまま）")) return;
  if (await dictCall("type-reset", {})) dictMsg("標準の種別に戻しました");
});
$("#dx-save").addEventListener("click", async () => {
  if (await dictCall("excludes", { names: $("#dx-text").value.split("\n") })) dictMsg("外す語を保存しました");
});
$("#dr-add").addEventListener("click", async () => {
  const r = await dictCall("relation", { source: $("#dr-a").value, target: $("#dr-b").value, description: $("#dr-desc").value });
  if (r) { dictMsg("関係を追加しました"); ["#dr-a", "#dr-b", "#dr-desc"].forEach((id) => { $(id).value = ""; }); }
});

$$("#g-view [data-view]").forEach((b) => b.addEventListener("click", () => {
  if (graphViewMode() === b.dataset.view) return;
  state.graphView = b.dataset.view;
  loadGraph();
}));
$("#g-reload").addEventListener("click", loadGraph);
$("#g-folder").addEventListener("change", () => { $("#g-doc").value = ""; loadGraph(); });
$("#g-doc").addEventListener("change", loadGraph);
$("#g-depth").addEventListener("change", loadGraph);
$("#g-limit").addEventListener("change", loadGraph);
$("#g-isolated").addEventListener("change", () => {
  graphView().setShowIsolated($("#g-isolated").checked); updateGraphHint(); renderLegend();
});
$("#g-color").addEventListener("change", () => { graphView().setColorMode($("#g-color").value); updateGraphHint(); renderLegend(); });
$("#g-emoji").checked = !!store("dv-graph-emoji");
$("#g-emoji").addEventListener("change", () => {
  store("dv-graph-emoji", $("#g-emoji").checked);
  applyGlyphs(); updateGraphHint(); renderLegend();
});
$("#g-fit").addEventListener("click", () => graphView().fit());
$("#g-zoom-in").addEventListener("click", () => graphView().zoomBy(1.3));
$("#g-zoom-out").addEventListener("click", () => graphView().zoomBy(1 / 1.3));
$("#g-search").addEventListener("keydown", (ev) => {
  if (ev.key !== "Enter" || ev.isComposing) return;
  const hits = graphView().search($("#g-search").value);
  if (hits.length) graphView().focus(hits[0].id);
  if ($("#g-search").value) $("#g-hint").textContent = `「${$("#g-search").value}」に一致: ${hits.length} 件`;
  else updateGraphHint();
});

// ---------------------------------------------------------------- 設定

const PRESETS = {
  local: [
    { label: "Ollama", v: { provider: "openai", base_url: "http://127.0.0.1:11434/v1", embed_provider: "openai", embed_base_url: "" } },
    { label: "LM Studio", v: { provider: "openai", base_url: "http://127.0.0.1:1234/v1", embed_provider: "openai", embed_base_url: "" } },
    { label: "vLLM / llama.cpp", v: { provider: "openai", base_url: "http://127.0.0.1:8000/v1", embed_provider: "openai", embed_base_url: "" } },
    { label: "社内 Azure OpenAI", v: { provider: "azure", base_url: "https://<リソース名>.openai.azure.com", embed_provider: "azure" } },
  ],
  cloud: [
    { label: "Claude", v: { provider: "anthropic", base_url: "", model: "claude-opus-5-5", embed_provider: "openai" } },
    { label: "OpenAI", v: { provider: "openai", base_url: "https://api.openai.com/v1", embed_provider: "openai", embed_base_url: "", embed_model: "text-embedding-3-small" } },
    { label: "Gemini", v: { provider: "openai", base_url: "https://generativelanguage.googleapis.com/v1beta/openai", embed_provider: "openai", embed_base_url: "" } },
    { label: "Azure OpenAI", v: { provider: "azure", base_url: "https://<リソース名>.openai.azure.com", embed_provider: "azure" } },
  ],
};

function profileForm(name, p) {
  const key = (f) => `pf-${name}-${f}`;
  return `
    <div class="presets">${PRESETS[name].map((ps, i) => `<button class="btn small" data-preset="${name}:${i}">${esc(ps.label)}</button>`).join("")}</div>
    <label class="field-label">種類</label>
    <select id="${key("provider")}">
      <option value="openai">OpenAI 互換 API（Ollama / LM Studio / vLLM / OpenAI / Gemini 等）</option>
      <option value="azure">Azure OpenAI</option>
      <option value="anthropic">Anthropic Claude（pip install anthropic）</option>
    </select>
    <label class="field-label">Base URL <span class="muted" data-hint="${name}-base"></span></label>
    <input type="text" id="${key("base_url")}">
    <div class="two">
      <div><label class="field-label">API Key</label><input type="password" id="${key("api_key")}" autocomplete="off"
        placeholder="${p.has_api_key ? "（設定済み。変更時のみ入力）" : "（不要なら空）"}"></div>
      <div><label class="field-label" data-label="${name}-model">モデル</label><input type="text" id="${key("model")}" placeholder="例: qwen3:14b / claude-opus-5-5"></div>
    </div>
    <div class="two">
      <div><label class="field-label">取り込み用モデル（任意）</label><input type="text" id="${key("ingest_model")}" placeholder="空ならモデルと同じ"></div>
      <div data-only="${name}-azure"><label class="field-label">API バージョン（Azure）</label><input type="text" id="${key("api_version")}"></div>
      <div data-only="${name}-anthropic"><label class="field-label">effort（Claude・任意）</label>
        <select id="${key("effort")}"><option value="">既定</option><option>low</option><option>medium</option><option>high</option></select></div>
    </div>
    <h3 class="muted">埋め込み（意味検索）</h3>
    <p class="hint" data-only="${name}-anthropic">Claude には埋め込み API が無いため、OpenAI 互換の埋め込み API を指定するか、空欄のまま（全文検索＋グラフで検索）にします。</p>
    <div class="two">
      <div><label class="field-label">埋め込みモデル</label><input type="text" id="${key("embed_model")}" placeholder="例: bge-m3（日本語に強い） / 空なら使わない"></div>
      <div><label class="field-label">埋め込みの種類</label><select id="${key("embed_provider")}"><option value="openai">OpenAI 互換</option><option value="azure">Azure OpenAI</option></select></div>
    </div>
    <div class="two">
      <div><label class="field-label">埋め込み Base URL（空なら上と同じ）</label><input type="text" id="${key("embed_base_url")}"></div>
      <div><label class="field-label">埋め込み API Key（空なら上と同じ）</label><input type="password" id="${key("embed_api_key")}" autocomplete="off"
        placeholder="${p.has_embed_api_key ? "（設定済み）" : ""}"></div>
    </div>
    <details class="adv"><summary>詳細設定</summary>
      <div class="three">
        <div><label class="field-label" for="${key("max_tokens")}">Max Tokens</label>${infoBtn(`mt-${name}`)}<input type="number" id="${key("max_tokens")}"></div>
        <div><label class="field-label">Context Window</label><input type="number" id="${key("context_window")}"></div>
        <div><label class="field-label" for="${key("timeout")}">Timeout（秒）</label>${infoBtn(`to-${name}`)}<input type="number" id="${key("timeout")}"></div>
      </div>
      ${infoBody(`mt-${name}`, "Max Tokens は JSON を書かせる呼び出し（取り込みの抽出・要約、調査の計画・事実の抜き出し）の上限にも使います。推論モデルが思考だけで上限に達したときは、上限を 2 倍（16,384 と Context Window の残りまで）に広げて 1 回やり直し、そのモデルでは次から広げた上限で始めます。それでも切れるときは Max Tokens と Context Window を増やしてください。")}
      ${infoBody(`to-${name}`, "取り込みでは、タイムアウト・接続断・HTTP 5xx のときに待ち時間を延ばして同じチャンクを最大 3 回やり直します。")}
      <div class="two">
        <div><label class="field-label" for="${key("ingest_parallel")}">同時に送る数（取り込み・調査）</label>${infoBtn(`par-${name}`)}<input type="number" id="${key("ingest_parallel")}" min="1" max="8"></div>
        <div><label class="field-label" for="${key("research_think")}">調査での思考</label>${infoBtn(`think-${name}`)}
          <select id="${key("research_think")}" aria-describedby="info-think-${name}"><option value="">そのまま</option><option value="off">止める</option></select></div>
      </div>
      ${infoBody(`par-${name}`, "要約・グラフ抽出でこの LLM に同時に送る呼び出しの数（1〜8）。1 でも複数の文書のチャンクを交互に送るので、長い文書の後ろで短い文書が待たされません。vLLM や、OLLAMA_NUM_PARALLEL を設定した Ollama など同時に処理できるサーバなら 2〜4 にすると全体が速くなります（順番待ちでタイムアウトが増えたら下げてください）。<b>2 以上なら、調査でも観点を 2 つずつ並べて読み、節を並べて書きます</b>（LLM の回数は変わりません）。")}
      ${infoBody(`think-${name}`, `「止める」にすると、調査の計画・事実の抜き出しの呼び出しだけ、推論モデルの思考を止めます（報告書の執筆では止めません）。このモデルでは: <b>${esc((((state.config || {}).think_methods || {})[name] || {}).label || "保存すると分かります")}</b>。モデルを替えたら、保存すると止め方が変わります。`)}
      <div class="check-line"><label class="check"><input type="checkbox" id="${key("use_proxy")}"> プロキシを使う</label>${infoBtn(`px-${name}`)}</div>
      ${infoBody(`px-${name}`, "OFF なら環境変数のプロキシも無視して直結します。")}
      <label class="field-label">Proxy URL（空なら環境変数 HTTPS_PROXY）</label><input type="text" id="${key("proxy_url")}">
    </details>
    <div class="row gap top-space wrap"><button class="btn" data-test="${name}">接続テスト</button>
      <span class="badge ${p.chat_ready ? "ok" : "ng"}">${p.chat_ready ? "チャット設定済み" : "チャット未設定"}</span>
      <span class="badge ${p.embed_ready ? "ok" : ""}">${p.embed_ready ? "埋め込みあり" : "埋め込みなし"}</span></div>
    <div class="test-result" id="test-${name}"></div>`;
}

const RAG_BOOLS = ["graph", "doc_summary", "router", "corrective", "rerank", "decision", "decision_choice"];
const RAG_NUMS = ["top_k", "chunk_size", "max_graph_chunks", "decision_beam", "decision_budget", "lazy_budget"];
const PROFILE_FIELDS = ["provider", "base_url", "model", "ingest_model", "api_version", "effort", "embed_model",
  "embed_provider", "embed_base_url", "max_tokens", "context_window", "timeout", "ingest_parallel", "research_think", "proxy_url"];
const WHISPER_FIELDS = ["provider", "location", "url", "model", "api_version", "timeout", "proxy_url"];

function syncProviderUi(name) {
  const prov = $(`#pf-${name}-provider`).value;
  $$(`[data-only="${name}-azure"]`).forEach((el) => el.classList.toggle("hidden", prov !== "azure"));
  $$(`[data-only="${name}-anthropic"]`).forEach((el) => el.classList.toggle("hidden", prov !== "anthropic"));
  const hint = { openai: "例: http://127.0.0.1:11434/v1", azure: "例: https://<リソース名>.openai.azure.com",
    anthropic: "空で既定（API キーは環境変数 ANTHROPIC_API_KEY でも可）" }[prov];
  $(`[data-hint="${name}-base"]`).textContent = hint;
  $(`[data-label="${name}-model"]`).textContent = prov === "azure" ? "デプロイ名" : "モデル";
}

function browserSpeechNote() {
  const SR = browserRecognizer();
  if (!SR) return "このブラウザには音声認識がありません（Chrome / Edge で使えます）。Whisper なら他のブラウザでも使えます。";
  return browserOnDevice()
    ? "このブラウザは「端末内だけで認識」を指定できます（音声は外部へ送られません。言語パックが無い PC では開始時にエラーになります）。"
    : "このブラウザの音声認識は、音声を Google / Microsoft のサーバへ送ります（「音声をクラウドへ送ってよい」が必要）。";
}

async function loadSettings() {
  loadZero();
  const cfg = await api("/api/config");
  state.config = cfg;
  for (const name of ["local", "cloud"]) {
    const card = $(`.card[data-profile="${name}"]`);
    $$(".pf", card).forEach((el) => el.remove());
    const div = document.createElement("div");
    div.className = "pf";
    div.innerHTML = profileForm(name, cfg.profiles[name]);
    card.appendChild(div);
    const p = cfg.profiles[name];
    for (const f of PROFILE_FIELDS) { const el = $(`#pf-${name}-${f}`); if (el) el.value = p[f] ?? ""; }
    $(`#pf-${name}-use_proxy`).checked = !!p.use_proxy;
    $(`#pf-${name}-provider`).addEventListener("change", () => syncProviderUi(name));
    syncProviderUi(name);
  }
  $$("[data-preset]").forEach((el) => el.addEventListener("click", () => {
    const [name, i] = el.dataset.preset.split(":");
    const v = PRESETS[name][Number(i)].v;
    for (const [k, val] of Object.entries(v)) { const inp = $(`#pf-${name}-${k}`); if (inp) inp.value = val; }
    syncProviderUi(name);
  }));
  $$("[data-test]").forEach((el) => el.addEventListener("click", async () => {
    const name = el.dataset.test;
    await saveSettings(true);
    $(`#test-${name}`).textContent = "接続テスト中…";
    const r = await api("/api/config/test", { profile: name });
    $(`#test-${name}`).innerHTML = r.error ? `❌ ${esc(r.error)}`
      : `${r.chat.ok ? "✅" : "❌"} チャット: ${esc(r.chat.message)}<br>${r.embed.ok ? "✅" : "➖"} 埋め込み: ${esc(r.embed.message)}`;
  }));
  for (const k of ["default_sensitivity", "public_ingest_profile", "chat_mode"]) $(`#p-${k}`).value = cfg.policy[k];
  for (const k of RAG_BOOLS) $(`#r-${k}`).checked = !!cfg.rag[k];
  for (const k of RAG_NUMS) $(`#r-${k}`).value = cfg.rag[k];
  $("#r-default_strategy").value = cfg.rag.default_strategy || "auto";
  const cat = cfg.rag_methods;
  if (cat) {
    $("#r-default-methods").textContent = "「選んで使う」の既定の組み合わせ: "
      + (cfg.rag.custom_methods || []).map((m) => (cat.methods[m] || {}).label || m).join("・")
      + "（相談画面の「この方式を既定にする」で変えられます）";
  }
  const gm = cfg.rag.graph_mode || "standard";
  $$('#graph-mode-cards input[name="graph_mode"]').forEach((el) => { el.checked = el.value === gm; });
  const gmethod = cfg.rag.graph_method || "graphrag";
  $$('#graph-method-cards input[name="graph_method"]').forEach((el) => { el.checked = el.value === gmethod; });
  syncModeCards();
  $("#r-decision_judge").value = cfg.rag.decision_judge || "llm";
  const da = cfg.decision_api;
  $("#da-provider").value = da.provider;
  $("#da-timeout").value = da.timeout;
  for (const prov of JUDGE_PROVIDERS) {
    const sub = da[prov] || {};
    for (const k of ["endpoint", "model", "proxy_url", "api_version"]) {
      const el = $(`#da-${prov}-${k}`);
      if (el) el.value = sub[k] || "";
    }
    $(`#da-${prov}-use_proxy`).checked = !!sub.use_proxy;
    const allow = $(`#da-${prov}-allow_internal`);
    if (allow) allow.checked = !!sub.allow_internal;
    $(`#da-${prov}-api_key`).value = "";
    $(`#da-${prov}-api_key`).placeholder = sub.has_api_key ? "（設定済み。変更時のみ入力）" : "（未設定）";
  }
  showJudgeProvider();
  $("#da-test-result").textContent = "";
  $("#judge-box").open = cfg.rag.decision_judge === "api";
  const sp = cfg.speech || { whisper: {} };
  $("#sp-engine").value = sp.engine || "auto";
  $("#sp-language").value = sp.language || "ja";
  $("#sp-allow_cloud").checked = !!sp.allow_cloud;
  for (const k of WHISPER_FIELDS) { const el = $(`#sp-w-${k}`); if (el) el.value = sp.whisper[k] ?? ""; }
  $("#sp-w-use_proxy").checked = !!sp.whisper.use_proxy;
  $("#sp-w-api_key").value = "";
  $("#sp-w-api_key").placeholder = sp.whisper.has_api_key ? "（設定済み。変更時のみ入力）" : "（不要なら空）";
  $("#sp-whisper-box").open = sp.engine === "whisper" || !!sp.whisper.url;
  $("#sp-test-result").textContent = "";
  $("#sp-browser-note").textContent = browserSpeechNote();
  $("#up-sens").value = cfg.policy.default_sensitivity;
  const rc = cfg.research || {};
  fillResearchCfg(rc);
  loadTplSettings();
  loadSelftest();
  loadReadsSettings();
  const wc = rc.web || {};
  $("#rw-enabled").checked = !!wc.enabled;
  $("#rw-engine").value = wc.engine || "duckduckgo";
  $("#rw-searxng_url").value = wc.searxng_url || "";
  $("#rw-searxng_direct").checked = wc.searxng_direct !== false;
  $("#rw-use_proxy").checked = wc.use_proxy !== false;
  $("#rw-proxy_url").value = wc.proxy_url || "";
  $("#rw-allow_terms").value = (wc.allow_terms || []).join("\n");
  $("#rw-test-result").textContent = "";
  syncWebUi();
}

// 外部の事実（Web）: 検索の仕組みで入力欄を切り替え、切ってあるときは薄く出す
function webForm() {
  return { enabled: $("#rw-enabled").checked, engine: $("#rw-engine").value, searxng_url: $("#rw-searxng_url").value.trim(),
    searxng_direct: $("#rw-searxng_direct").checked, use_proxy: $("#rw-use_proxy").checked, proxy_url: $("#rw-proxy_url").value.trim(),
    allow_terms: $("#rw-allow_terms").value.split("\n").map((x) => x.trim()).filter(Boolean) };
}
function syncWebUi() {
  const searx = $("#rw-engine").value === "searxng";
  $$('[data-only="rw-searxng"]').forEach((el) => el.classList.toggle("hidden", !searx));
  $("#rw-body").classList.toggle("dim", !$("#rw-enabled").checked);
  $("#rw-proxy_url").disabled = !$("#rw-use_proxy").checked;
}
["rw-enabled", "rw-engine", "rw-use_proxy"].forEach((id) => $(`#${id}`).addEventListener("change", syncWebUi));
async function testWebSearch() {
  const out = $("#rw-test-result");
  const query = $("#rw-test-q").value.trim();
  if (!query) { out.innerHTML = '<span class="warn-text">試す検索語を入れてください</span>'; $("#rw-test-q").focus(); return; }
  const w = webForm();
  if (w.engine === "searxng" && !w.searxng_url) { out.innerHTML = '<span class="warn-text">SearXNG の URL を入れてください</span>'; return; }
  out.textContent = `「${query}」を${w.engine === "searxng" ? " SearXNG " : " DuckDuckGo "}で検索しています…`;
  $("#rw-test").disabled = true;
  const r = await api("/api/research/web/test", { query, web: w });
  $("#rw-test").disabled = false;
  if (r.error || !r.ok) {
    out.innerHTML = `❌ ${esc(r.error || "検索できませんでした")}${r.seconds != null ? `<span class="muted">（${r.seconds} 秒）</span>` : ""}`;
    return;
  }
  out.innerHTML = `✅ ${r.count} 件見つかりました<span class="muted">（${r.seconds} 秒）</span>`
    + (r.results || []).map((x) => `<div class="rw-hit"><a href="${esc(x.url)}" target="_blank" rel="noopener noreferrer">${esc(x.title || x.url)}</a>
      <span class="muted">${esc(rsHost(x.url))}</span></div>`).join("");
}
$("#rw-test").addEventListener("click", testWebSearch);
$("#rw-test-q").addEventListener("keydown", (ev) => { if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); testWebSearch(); } });

function fillResearchCfg(rc) {             // 設定 › 調査 の欄（点検のおすすめを押した後にも使う）
  $("#rc-depth").value = rc.depth || "standard";
  for (const d of ["shallow", "standard", "deep"]) $(`#rc-calls_${d}`).value = rc[`calls_${d}`] ?? "";
  $("#rc-auto_daily_limit").value = rc.auto_daily_limit ?? 60;
  $("#rc-batch").value = String(rc.batch || 6);
  $("#rc-auto_time").value = rc.auto_time || "";
  $("#rc-fact_nums").checked = rc.fact_nums !== false;
  syncResearchNote();
}

// 設定 › 調査 › 実際の LLM で点検する（v0.19.0）: フォルダとひな形を選んで浅い調査を流し、数字とおすすめを見る
const ck = { data: null, timer: null, formFor: "" };
const CK_TPL_ICON = { overview: "📝", compare: "📊", timeline: "🗓" };
async function loadSelftest() {
  clearTimeout(ck.timer);
  const r = await api("/api/research/selftest");
  if (r.error) return;
  ck.data = r;
  renderSelftestForm();
  renderSelftest();
  if ((r.selftests || []).some((x) => x.status === "running") && !$("#tab-settings").classList.contains("hidden")) {
    ck.timer = setTimeout(loadSelftest, 2000);
  }
}
function renderSelftestForm() {
  const d = ck.data;
  const sel = $("#ck-folder"), cur = sel.options.length ? sel.value : null;
  const sig = JSON.stringify([(d.folders || []).map((f) => [f.path, f.count]), (d.templates || []).map((t) => t.key)]);
  if (ck.formFor === sig) return;               // 入れかけの言葉を消さない
  ck.formFor = sig;
  sel.innerHTML = (d.folders || []).map((f) => `<option value="${esc(f.path)}">${"　".repeat(Math.max(0, f.depth - 1))}${esc(f.path ? f.name : "すべての文書")}（${f.count}）</option>`).join("");
  const paths = (d.folders || []).map((f) => f.path);
  if (paths.includes(cur)) sel.value = cur;
  else if (paths.length > 1) sel.value = paths[1];        // 既定はいちばん上のフォルダ（すべての文書より実際に近い）
  const old = {};
  $$("#ck-tpls [data-ck-blank]").forEach((el) => { old[el.dataset.ckBlank] = el.value; });
  const on = new Set($$("#ck-tpls [data-ck-tpl]:checked").map((el) => el.dataset.ckTpl));
  if (!on.size) on.add("customer");
  $("#ck-tpls").innerHTML = (d.templates || []).map((t) => `<div class="ck-tpl${on.has(t.key) ? " on" : ""}">
      <label class="check"><input type="checkbox" data-ck-tpl="${esc(t.key)}" ${on.has(t.key) ? "checked" : ""}> ${CK_TPL_ICON[t.form] || "📝"} ${esc(t.name)}</label>
      <div class="ck-blanks">${(t.blanks || []).map((b) => { const k = `${t.key}|${b.label}`;
        return `<input type="text" data-ck-blank="${esc(k)}" maxlength="40" value="${esc(old[k] || "")}" placeholder="${esc(b.label)}（${esc(b.hint || "")}）" aria-label="${esc(t.name)}: ${esc(b.label)}">`; }).join("")}</div></div>`).join("");
}
$("#ck-tpls").addEventListener("change", (ev) => {
  const c = ev.target.closest("[data-ck-tpl]");
  if (c) c.closest(".ck-tpl").classList.toggle("on", c.checked);
});
$("#ck-run").addEventListener("click", async () => {
  const keys = $$("#ck-tpls [data-ck-tpl]:checked").map((el) => el.dataset.ckTpl);
  const msg = $("#ck-msg");
  if (!keys.length) { msg.innerHTML = '<span class="warn-text">ひな形を 1 つ以上選んでください</span>'; return; }
  const values = {};
  for (const el of $$("#ck-tpls [data-ck-blank]")) {
    const [key, label] = el.dataset.ckBlank.split("|");
    if (!keys.includes(key)) continue;
    if (!el.value.trim()) { msg.innerHTML = `<span class="warn-text">「${esc(label)}」を入れてください</span>`; el.focus(); return; }
    (values[key] = values[key] || {})[label] = el.value.trim();
  }
  $("#ck-run").disabled = true;
  msg.textContent = "点検を始めています…";
  const out = await api("/api/research/selftest", { folder: $("#ck-folder").value, templates: keys, values, reread: $("#ck-reread").checked });
  $("#ck-run").disabled = false;
  if (out.error) { msg.innerHTML = `<span class="warn-text">${esc(out.error)}</span>`; return; }
  msg.textContent = `点検を始めました（${keys.length} テーマ・浅い）。この画面で進み具合が分かります`;
  loadSelftest();
});

function ckPct(x) { return x == null ? "—" : `${Math.round(x * 100)}%`; }
function ckWhen(t) { return t ? fmtDate(t).slice(0, 16) : ""; }
function ckMin(sec) { return sec >= 90 ? `${Math.round(sec / 60)} 分` : `${Math.round(sec)} 秒`; }
function renderSelftest() {
  const list = (ck.data || {}).selftests || [];
  const box = $("#ck-result");
  const run = list.find((x) => x.status === "running");
  $("#ck-run").disabled = !!run;
  if (!list.length) { box.innerHTML = '<p class="hint">まだ点検していません。</p>'; return; }
  const cur = list[0];
  const older = list.slice(1).filter((x) => x.status === "done");
  box.innerHTML = (cur.status === "running" ? ckProgressHtml(cur) : ckCardHtml(cur))
    + (older.length ? `<details class="rs-more ck-older"><summary>これまでの点検 ${older.length} 件</summary><ul class="ck-older-list">${older.map((x) => { const r = x.result || {};
      return `<li>${esc(ckWhen(x.finished_at))}・${esc((x.llm || {}).label || "")} ${esc((x.llm || {}).model || "")}・1 回 ${r.calls ? r.calls.median : "—"} 秒・崩れ ${ckPct(r.broken_ratio)}・落ちた引用 ${ckPct(r.dropped_ratio)}・番号 ${ckPct(r.nums_ratio)}</li>`; }).join("")}</ul></details>` : "");
}
function ckProgressHtml(st) {
  return `<div class="ck-card running"><div class="ck-head"><b>点検中</b><span class="muted">${esc(ckWhen(st.created_at))}・${esc(st.llm.label || "")} LLM ${esc(st.llm.model || "")}・浅い</span></div>
    <ul class="ck-prog">${(st.progress || []).map((p) => `<li><span class="ck-prog-t">${esc(p.title)}</span>
      <span class="muted">${esc(p.status_label)}・LLM ${p.calls}/${p.budget} 回</span>
      <div class="rs-bar" title="${Math.round((p.progress || 0) * 100)}%"><span style="width:${Math.round((p.progress || 0) * 100)}%"></span></div></li>`).join("")}</ul>
    <p class="hint">終わると、ここに点検の結果が出ます。ほかの画面に移っても点検は続きます。</p></div>`;
}
function ckCardHtml(st) {
  const r = st.result || {}, c = r.calls || {}, th = (ck.data || {}).thresholds || {};
  const est = (r.estimates || []).map((e) => `${esc(e.label)}で約 ${e.minutes} 分（${e.calls} 回）`).join("・");
  const miss = (r.dropped || 0) + (r.near_used || 0);
  const row = (k, v, bad, note) => `<div class="ck-stat${bad ? " bad" : ""}"><div class="ck-k">${k}</div><div class="ck-v">${v}</div>${note ? `<div class="ck-n muted">${note}</div>` : ""}</div>`;
  const recs = r.recommend || [];
  return `<div class="ck-card"><div class="ck-head"><b>点検の結果</b><span class="muted">${esc(ckWhen(st.finished_at))}・${esc(st.llm.label || "")} LLM ${esc(st.llm.model || "")}・${(r.themes || []).length} テーマ・浅い</span></div>
    <div class="ck-stats">
      ${row("LLM 1 回の時間", `中央値 ${c.median} 秒・最長 ${c.max} 秒`, c.median > (th.slow || 60), `全 ${c.n} 回・合計 ${ckMin(c.seconds || 0)}。見込み: ${est}`)}
      ${row("答えの形の崩れ", `${c.broken_shaped || 0}/${c.shaped || 0} 回（${ckPct(r.broken_ratio)}）`, r.broken_ratio > (th.broken_max || 0.2), "計画・事実の抜き出しで、JSON が読めない・途中で切れた・やり直した回数")}
      ${row("引用の確認で落ちた事実", `${r.dropped}/${r.facts} 件（${ckPct(r.dropped_ratio)}）`, false, miss ? `本文にそのまま無かった ${miss} 件のうち、近い引用 ${(r.near_used || 0) + (r.near_shown || 0)} 件（${ckPct(r.near_ratio)}。使った ${r.near_used || 0}・人へ回した ${r.near_shown || 0}）` : "本文にそのまま無かった引用はありません")}
      ${row("文の末尾に事実の番号", r.nums_ratio == null ? "—" : `${r.nums}/${r.sentences} 文（${ckPct(r.nums_ratio)}）`, r.nums_ratio != null && r.nums_ratio < (th.nums_min || 0.5), st.llm.fact_nums === false ? "番号を頼まない設定で流しました" : "付けなかった文は、文の出典の番号から根拠を推定します")}
      ${row("〔出典なし〕の文", `${r.no_source} 文`, false, "")}
      ${row("思考（計画・抜き出し）", c.think_calls ? `中央値 ${Number(c.think_median || 0).toLocaleString()} 字・${ckPct(c.think_ratio)}` : "思考なし",
        !!c.think_calls && (c.think_median >= (th.think_min || 300) || c.think_ratio >= (th.think_ratio || 0.3)),
        `思考した呼び出し ${c.think_calls || 0}/${c.shaped || 0} 回。割合は思考と答えを合わせた字数に占める思考の分${c.grown ? `・思考で上限に達して上限を広げた ${c.grown} 回` : ""}${(st.llm || {}).think === "off" ? "・思考を止める設定で流しました" : ""}`)}
      ${r.reused ? row("読み直さずに使った段落", `${r.reused} 段落`, false, "前の点検・調査で同じ問い・同じ LLM で読んだ段落です。抜き出しの数字には入りません。設定を変えて比べるときは「前に読んだ段落も読み直す」を入れて流します")
        : r.reread ? row("読み直さずに使った段落", "0 段落", false, "「前に読んだ段落も読み直す」で流しました") : ""}
    </div>
    <div class="ck-recs"><div class="ck-k">おすすめ</div>${recs.length ? recs.map((x) => `<div class="ck-rec${x.applied || x.done ? " done" : ""}">
        <div class="ck-rec-t"><b>${esc(x.title)}</b><span class="muted">${esc(x.why)}</span></div>
        <div class="ck-rec-e">${esc(x.effect)}</div>
        <div class="ck-rec-a">${x.applied || x.done ? `<span class="ck-ok">✓ ${x.applied ? "変えました" : "いまの設定はこのとおりです"}（設定 › 調査 で戻せます）</span>`
          : x.can_apply === false ? '<span class="muted">設定では変えられません</span>'
          : `<button class="btn small" type="button" data-ck-apply="${esc(x.key)}">この設定にする</button>`}</div></div>`).join("")
      : '<p class="hint">いまの設定のままで使えます。</p>'}</div>
    <details class="rs-more"><summary>テーマごと</summary><table class="log-table ck-themes"><tr><th>報告書</th><th>状態</th><th class="num">LLM</th><th class="num">時間</th><th class="num">事実</th><th class="num">落ちた</th></tr>
      ${(r.themes || []).map((t) => `<tr><td><button class="link-btn" type="button" data-ck-open="${esc(t.id)}">${esc(t.title)}</button></td><td class="nowrap">${esc(t.status_label)}</td>
        <td class="num">${t.calls}</td><td class="num">${ckMin(t.seconds)}</td><td class="num">${t.facts}</td><td class="num">${t.dropped}</td></tr>`).join("")}</table></details></div>`;
}
$("#ck-result").addEventListener("click", async (ev) => {
  const a = ev.target.closest("[data-ck-apply]");
  if (a) {
    const st = ck.data.selftests[0];
    a.disabled = true;
    const out = await api(`/api/research/selftest/${st.id}/apply`, { key: a.dataset.ckApply });
    if (out.error) { toast(out.error); a.disabled = false; return; }
    toast(out.selftest.note || "設定を変えました");
    const cfg = await api("/api/config");
    if (!cfg.error) { state.config = cfg; fillResearchCfg(cfg.research || {}); rs.depth = null; }
    loadSelftest();
    return;
  }
  const o = ev.target.closest("[data-ck-open]");
  if (o) rsOpenFromAnywhere(o.dataset.ckOpen);
});

function syncResearchNote() {
  const n = (d) => Number($(`#rc-calls_${d}`).value) || 0;
  $("#rc-note").textContent = `目安の時間: 浅い 約 ${Math.max(1, Math.round(n("shallow") / 3))} 分・`
    + `標準 約 ${Math.max(1, Math.round(n("standard") / 3))} 分・深い 約 ${Math.max(1, Math.round(n("deep") / 3))} 分`;
}
for (const d of ["shallow", "standard", "deep"]) $(`#rc-calls_${d}`).addEventListener("input", syncResearchNote);

// 設定 › 調査 › 前に読んだ段落の記録（v0.26.0）: 件数と［すべて消す］
function rcReadsHtml(st) {
  if (!st || !st.count) return '<span class="muted">記録はまだありません</span>';
  return `記録 <b>${st.count}</b> 件<span class="muted">（段落 ${st.chunks}・問い ${st.questions}・文書 ${st.docs}${st.oldest ? `・${esc(fmtDate(st.oldest).slice(0, 10))} から` : ""}）</span>`;
}
async function loadReadsSettings() {
  const r = await api("/api/research/reads");
  if (r.error) return;
  $("#rc-reads").innerHTML = rcReadsHtml(r.reads);
  $("#rc-reads-clear").disabled = !(r.reads || {}).count;
}
$("#rc-reads-clear").addEventListener("click", async () => {
  if (!confirm("前に読んだ段落の記録をすべて消しますか？\n次の調査からは、すべての段落を LLM で読み直します（報告書と事実の台帳は消えません）。")) return;
  const out = await api("/api/research/reads/clear", {});
  if (out.error) { $("#rc-reads-msg").textContent = `❌ ${out.error}`; return; }
  $("#rc-reads-msg").textContent = `${out.cleared} 件を消しました`;
  $("#rc-reads").innerHTML = rcReadsHtml(out.reads);
  $("#rc-reads-clear").disabled = true;
  rs.reuseKey = "";
});

// 設定 › 調査 › ひな形: 名前を変える・書き出す・消す（5 秒は戻せる）・ファイルから読み込む・最初のひな形を入れ直す
const tplSet = { list: [], editing: "", pending: new Map() };
async function loadTplSettings() {
  const r = await api("/api/research/templates");
  if (r.error) return;
  tplSet.list = r.templates || [];
  rs.templates = tplSet.list;
  renderTplSettings();
}
function renderTplSettings() {
  const list = tplSet.list.filter((t) => !tplSet.pending.has(t.id));
  $("#rc-tpls").innerHTML = list.map((t) => `<li class="rc-tpl" data-id="${esc(t.id)}">
      <span class="rs-tpl-ic" aria-hidden="true">${RS_FORM_ICON[t.form] || "📝"}</span>
      <span class="rc-tpl-main">${tplSet.editing === t.id
        ? `<input type="text" class="rc-tpl-name" value="${esc(t.name)}" maxlength="40" aria-label="ひな形の名前">`
        : `<b>${esc(t.name)}</b>`}
        <span class="muted">${esc(t.form_label)}・${esc(t.summary)}・範囲 ${esc(t.scope_label)}${t.blanks.length ? `・空欄 ${t.blanks.map((b) => `［${esc(b.label)}］`).join("")}` : ""}${t.builtin ? "・最初から" : ""}</span></span>
      <span class="rc-tpl-acts"><button class="btn small" type="button" data-tpl-rename>名前を変える</button>
        <a class="btn small" href="/api/research/templates/${encodeURIComponent(t.id)}/export" download>書き出す</a>
        <button class="btn small danger" type="button" data-tpl-del>消す</button></span></li>`).join("")
    || '<li class="muted">ひな形はありません。「最初のひな形を入れ直す」か、報告書の「…」→「ひな形にする」で作れます。</li>';
  const input = $("#rc-tpls .rc-tpl-name");
  if (input) { input.focus(); input.select(); }
}
async function tplRename(id, name) {
  tplSet.editing = "";
  const t = tplSet.list.find((x) => x.id === id);
  if (!t || !name.trim() || name.trim() === t.name) { renderTplSettings(); return; }
  const res = await fetch(`/api/research/templates/${encodeURIComponent(id)}`, { method: "PUT",
    headers: { "Content-Type": "application/json" }, body: JSON.stringify({ name }) });
  const r = await res.json().catch(() => ({ error: `HTTP ${res.status}` }));
  if (r.error) $("#rc-tpl-msg").textContent = `❌ ${r.error}`;
  else { tplSet.list = r.templates; rs.templates = r.templates; $("#rc-tpl-msg").textContent = ""; }
  renderTplSettings();
}
$("#rc-tpls").addEventListener("click", (ev) => {
  const li = ev.target.closest(".rc-tpl");
  if (!li) return;
  const id = li.dataset.id;
  if (ev.target.closest("[data-tpl-rename]")) { tplSet.editing = id; renderTplSettings(); return; }
  if (ev.target.closest("[data-tpl-del]")) {
    const t = tplSet.list.find((x) => x.id === id);
    const timer = setTimeout(async () => {
      tplSet.pending.delete(id);
      const res = await fetch(`/api/research/templates/${encodeURIComponent(id)}`, { method: "DELETE" });
      const r = await res.json().catch(() => ({}));
      if (r.templates) { tplSet.list = r.templates; rs.templates = r.templates; }
      renderTplSettings();
    }, 5000);
    tplSet.pending.set(id, timer);
    renderTplSettings();
    toast(`ひな形「${clip(t ? t.name : "", 24)}」を消しました`, { label: "元に戻す", ms: 5000, onClick: () => {
      clearTimeout(tplSet.pending.get(id)); tplSet.pending.delete(id); renderTplSettings(); } });
  }
});
$("#rc-tpls").addEventListener("keydown", (ev) => {
  if (!ev.target.matches(".rc-tpl-name")) return;
  const id = ev.target.closest(".rc-tpl").dataset.id;
  if (ev.key === "Enter" && !ev.isComposing) { ev.preventDefault(); tplRename(id, ev.target.value); }
  else if (ev.key === "Escape") { ev.preventDefault(); tplSet.editing = ""; renderTplSettings(); }
});
$("#rc-tpls").addEventListener("focusout", (ev) => {
  if (ev.target.matches(".rc-tpl-name") && tplSet.editing) tplRename(ev.target.closest(".rc-tpl").dataset.id, ev.target.value);
});
$("#rc-tpl-import").addEventListener("click", () => $("#rc-tpl-file").click());
$("#rc-tpl-file").addEventListener("change", async () => {
  const f = $("#rc-tpl-file").files[0];
  $("#rc-tpl-file").value = "";
  if (!f) return;
  let data;
  try { data = JSON.parse(await f.text()); } catch (e) { $("#rc-tpl-msg").textContent = "❌ JSON のファイルではありません"; return; }
  const r = await api("/api/research/templates", { import: data });
  if (r.error) { $("#rc-tpl-msg").textContent = `❌ ${r.error}`; return; }
  tplSet.list = r.templates; rs.templates = r.templates;
  $("#rc-tpl-msg").textContent = `✅ 「${r.template.name}」を読み込みました`;
  renderTplSettings();
});
$("#rc-tpl-restore").addEventListener("click", async () => {
  const r = await api("/api/research/templates/restore", {});
  if (r.error) { $("#rc-tpl-msg").textContent = `❌ ${r.error}`; return; }
  tplSet.list = r.templates; rs.templates = r.templates;
  $("#rc-tpl-msg").textContent = r.added ? `✅ ${r.added} つ入れ直しました` : "最初のひな形はすべてあります";
  renderTplSettings();
});

function syncModeCards() {
  $$("#graph-mode-cards .mode-card, #graph-method-cards .mode-card")
    .forEach((el) => el.classList.toggle("on", el.querySelector("input").checked));
  // LazyGraphRAG: 新しく取り込む文書のグラフは語の共起（LLM なし）で作るので、作り方の選択は文書ごとの読み込みだけに効く
  const lazy = !!$('#graph-method-cards input[value="lazy"]:checked');
  $("#graph-mode-cards").classList.toggle("dim", lazy);
  $("#graph-mode-label").textContent = lazy
    ? "グラフの作り方（LazyGraphRAG では取り込み時は「語の共起」で作ります。ここの選択は「文書の情報」から読み込むときの既定）"
    : "グラフの作り方（文書ごとに「文書の情報」から別の方式でも作れます）";
  $("#lazy-box").classList.toggle("hidden", !lazy);
  syncLazyNote();
}
function syncLazyNote() {
  const n = Math.max(6, Math.min(120, Number($("#r-lazy_budget").value) || 24));
  const calls = Math.ceil(n / 6);
  $("#lazy-budget-note").textContent = `6 段落ずつまとめて確かめるので、1 問あたり LLM 最大 ${calls} 回`
    + `（関係しそうなテーマから順に読み、役立たない段落は回答の資料から外します）`;
  $("#lazy-cost").textContent = `取り込み: LLM 0 回 ／ 質問: 最大 ${calls} 回`;
}
$$('#graph-mode-cards input[name="graph_mode"], #graph-method-cards input[name="graph_method"]')
  .forEach((el) => el.addEventListener("change", syncModeCards));
$("#r-lazy_budget").addEventListener("input", syncLazyNote);

// ---- GraphRAG Zero（試作）: 索引の状態と、点数の重み（固定 / RAG Orchestrator で学習した重み）
const ZERO_FEATS = { coverage: "質問の語の含有率", graph: "グラフで広げた語", lexical: "字句の近さ" };
let zeroTimer = null;
function renderZero(z) {
  if (!z || z.error && !z.index) { $("#zero-msg").textContent = `❌ ${(z && z.error) || "読み込めませんでした"}`; return; }
  const ix = z.index, st = ix.stats || {};
  const when = ix.built_at ? new Date(ix.built_at * 1000).toLocaleString() : "";
  $("#zero-status").textContent = (ix.built
    ? `索引: 文書 ${st.documents ?? "?"}・段落 ${st.chunks}・語 ${st.entities}・関係 ${st.relations}（${when} に作成・${st.seconds ?? "?"} 秒）`
    : "索引: まだありません（最初に使う質問のときに作ります）")
    + (ix.building ? " ・作り直し中…" : "") + (ix.error ? ` ・⚠ ${ix.error}` : "");
  const w = z.weights;
  const rows = Object.keys(ZERO_FEATS).map((f) => `${ZERO_FEATS[f]} ${w.weights[f]}`).join("・");
  let html = `<div class="zero-weights"><b>点数の重み:</b> ${esc(w.label)}<br>${esc(rows)}`
    + (w.active ? `・切片 ${w.bias}` : "") + `・基準 ${w.threshold}`;
  const m = w.metrics || {};
  if (w.active && m.baseline && m.learned) {
    html += `<br><span class="hint">学習時の評価（教師の採点に照らして）: F2 ${m.baseline.f2} → ${m.learned.f2}・`
      + `役立つ段落を外した割合 ${m.baseline.wrongly_removed} → ${m.learned.wrongly_removed}`
      + `（${(w.trained || {}).questions ?? "?"} 問・${(w.trained || {}).pairs ?? "?"} 組）</span>`;
  }
  $("#zero-weights").innerHTML = html + "</div>";
  $("#zero-reset").disabled = !w.active;
  clearTimeout(zeroTimer);
  renderZeroEval(z);
  if (ix.building || (z.eval || {}).running) zeroTimer = setTimeout(loadZero, 1500);
}
// 重みの効き目を Doc Vault の段落で確かめる（教師の LLM の採点と、固定の重み・学習した重みの判定を比べる）
let zeroEvalPerQ = 4;
function zeroEvalCalls() {
  const n = Math.max(2, Math.min(100, parseInt($("#zero-eval-n").value, 10) || 20));
  $("#zero-eval-calls").textContent = `LLM 約 ${n * zeroEvalPerQ} 回（質問を作る・採点）`;
}
function zeroPct(v) { return v == null ? "—" : `${Math.round(v * 1000) / 10}%`; }
function renderZeroEval(z) {
  const ev = z.eval || {}, lim = z.eval_limits || {};
  zeroEvalPerQ = lim.calls_per_question || 4;
  zeroEvalCalls();
  $("#zero-eval-start").disabled = !!ev.running;
  $("#zero-eval-stop").style.display = ev.running ? "" : "none";
  $("#zero-eval-status").textContent = ev.running
    ? `⏳ ${ev.phase}${ev.message ? "：" + ev.message : ""}・LLM ${ev.calls} 回`
    : ev.error ? `❌ ${ev.error}` : "";
  const r = ev.result;
  if (!r) { $("#zero-eval-result").innerHTML = ""; return; }
  const m = r.metrics || {}, f = m.fixed || {}, l = m.learned;
  const w = r.weights;
  const col = (fn) => `<td>${fn(f)}</td>` + (l ? `<td>${fn(l)}</td>` : "");
  const src = (x) => x.source ? `${zeroPct(x.source.kept)}（候補に入った ${zeroPct(x.source.in_candidates)}）` : "—";
  let html = `<div class="zero-eval-verdict lv-${esc(r.verdict.level)}">${esc(r.verdict.text)}</div>`
    + `<table class="zero-eval-table"><thead><tr><th></th><th>固定の重み</th>`
    + (l ? `<th>学習した重み</th>` : "") + `</tr></thead><tbody>`
    + `<tr><th>教師の採点との一致（F2）</th>${col((x) => x.f2)}</tr>`
    + `<tr><th>役立つ段落を外した割合</th>${col((x) => zeroPct(x.wrongly_removed))}</tr>`
    + `<tr><th>残した段落のうち役立つ割合</th>${col((x) => zeroPct(x.precision))}</tr>`
    + `<tr><th>1 問あたり資料に渡す段落</th>${col((x) => x.kept_per_question ?? "—")}</tr>`
    + `<tr><th>作った質問の元の段落を残せた割合</th>${col(src)}</tr>`
    + `</tbody></table>`;
  if (w && w.orchestrator != null) {
    html += `<div class="hint">参考: RAG Orchestrator での評価（学習時）は F2 ${w.orchestrator_baseline ?? "?"} → ${w.orchestrator}。`
      + `比べた重み: ${esc(w.label)}・基準 ${w.threshold}</div>`;
  }
  if (r.compare && r.compare.questions) {
    html += `<div class="hint">質問ごと（役立つ段落のある ${r.compare.questions} 問）: 学習した重みで良くなった ${r.compare.better} 問・`
      + `悪くなった ${r.compare.worse} 問・同じ ${r.compare.same} 問</div>`;
  }
  const q = r.questions || {};
  html += `<div class="hint">${new Date(r.evaluated_at * 1000).toLocaleString()}・質問 ${q.graded}/${q.total} 問`
    + `（履歴 ${q.history}・作った ${q.synthetic}）・採点 ${r.pairs} 段落・LLM ${r.calls} 回・採点の基準 ${esc(r.prompt)}`
    + (r.stale_index ? "・⚠ 索引の作り直し中に評価しました" : "") + `</div>`;
  if ((r.examples || []).length) {
    html += `<details class="zero-eval-examples"><summary>判定が分かれた段落（${r.examples.length} 件）</summary><ul>`
      + r.examples.map((e) => {
        const miss = e.grade >= 2 && !e.learned;
        return `<li${miss ? ' class="miss"' : ""}><div class="q">Q. ${esc(e.question)}</div>`
          + `<div>${esc(e.doc_title)}：${esc(e.text)}…</div>`
          + `<div class="hint">教師 ${e.grade} 点・固定の重み ${e.fixed ? "残す" : "外す"}・学習した重み ${e.learned ? "残す" : "外す"}`
          + (miss ? "（⚠ 役立つ段落を外した）" : "") + `</div></li>`;
      }).join("") + `</ul></details>`;
  }
  $("#zero-eval-result").innerHTML = html;
}
$("#zero-eval-n").addEventListener("input", zeroEvalCalls);
$("#zero-eval-start").addEventListener("click", async () => {
  const n = parseInt($("#zero-eval-n").value, 10) || 20;
  if (!confirm(`${n} 問で重みの効き目を確かめますか？（LLM 約 ${n * zeroEvalPerQ} 回。社外秘の段落はローカル LLM で採点します）`)) return;
  const r = await api("/api/zero/eval", { questions: n, history: $("#zero-eval-history").checked });
  $("#zero-eval-status").textContent = r.error ? `❌ ${r.error}` : "⏳ 始めました";
  if (!r.error) renderZero(r);
});
$("#zero-eval-stop").addEventListener("click", async () => {
  const r = await api("/api/zero/eval-stop", {});
  if (!r.error) renderZero(r);
});
async function loadZero() { renderZero(await api("/api/zero")); }
$("#zero-file").addEventListener("change", async (ev) => {
  const file = ev.target.files[0];
  ev.target.value = "";
  if (!file) return;
  let weights;
  try { weights = JSON.parse(await file.text()); } catch (e) { $("#zero-msg").textContent = "❌ JSON として読めません"; return; }
  const r = await api("/api/zero/weights", { weights });
  $("#zero-msg").textContent = r.error ? `❌ ${r.error}` : `✅ 読み込みました（${file.name}）。GraphRAG Zero の判定に使います`;
  if (!r.error) renderZero(r);
});
$("#zero-reset").addEventListener("click", async () => {
  if (!confirm("学習した重みを外し、GraphRAG Zero の固定の重みに戻しますか？")) return;
  const r = await api("/api/zero/reset", {});
  $("#zero-msg").textContent = r.error ? `❌ ${r.error}` : "固定の重みに戻しました";
  if (!r.error) renderZero(r);
});
$("#zero-rebuild").addEventListener("click", async () => {
  const r = await api("/api/zero/rebuild", {});
  $("#zero-msg").textContent = r.error ? `❌ ${r.error}` : "索引を作り直しています（LLM 0 回）";
  if (!r.error) renderZero(r);
});

async function saveSettings(quiet) {
  const profiles = {};
  for (const name of ["local", "cloud"]) {
    const p = { use_proxy: $(`#pf-${name}-use_proxy`).checked };
    for (const f of PROFILE_FIELDS) { const el = $(`#pf-${name}-${f}`); if (el) p[f] = el.value; }
    for (const s of ["api_key", "embed_api_key"]) { const v = $(`#pf-${name}-${s}`).value; if (v) p[s] = v; }
    profiles[name] = p;
  }
  const policy = {};
  for (const k of ["default_sensitivity", "public_ingest_profile", "chat_mode"]) policy[k] = $(`#p-${k}`).value;
  const rag = { decision_judge: $("#r-decision_judge").value, default_strategy: $("#r-default_strategy").value };
  for (const k of RAG_BOOLS) rag[k] = $(`#r-${k}`).checked;
  for (const k of RAG_NUMS) rag[k] = Number($(`#r-${k}`).value);
  const gm = $('#graph-mode-cards input[name="graph_mode"]:checked');
  if (gm) rag.graph_mode = gm.value;
  const gmethod = $('#graph-method-cards input[name="graph_method"]:checked');
  if (gmethod) rag.graph_method = gmethod.value;
  const decision_api = { provider: $("#da-provider").value, timeout: Number($("#da-timeout").value) || 60 };
  for (const prov of JUDGE_PROVIDERS) {
    const sub = { use_proxy: $(`#da-${prov}-use_proxy`).checked };
    for (const k of ["endpoint", "model", "proxy_url", "api_version"]) {
      const el = $(`#da-${prov}-${k}`);
      if (el) sub[k] = el.value;
    }
    const allow = $(`#da-${prov}-allow_internal`);
    if (allow) sub.allow_internal = allow.checked;
    if ($(`#da-${prov}-api_key`).value) sub.api_key = $(`#da-${prov}-api_key`).value;
    decision_api[prov] = sub;
  }
  const whisper = { use_proxy: $("#sp-w-use_proxy").checked };
  for (const k of WHISPER_FIELDS) whisper[k] = k === "timeout" ? Number($(`#sp-w-${k}`).value) || 120 : $(`#sp-w-${k}`).value;
  if ($("#sp-w-api_key").value) whisper.api_key = $("#sp-w-api_key").value;
  const speechCfg = { engine: $("#sp-engine").value, language: $("#sp-language").value || "ja",
    allow_cloud: $("#sp-allow_cloud").checked, whisper };
  const research = { depth: $("#rc-depth").value, web: webForm() };
  for (const d of ["shallow", "standard", "deep"]) research[`calls_${d}`] = Number($(`#rc-calls_${d}`).value) || undefined;
  if ($("#rc-auto_daily_limit").value !== "") research.auto_daily_limit = Number($("#rc-auto_daily_limit").value);
  research.batch = Number($("#rc-batch").value) || 6;
  research.fact_nums = $("#rc-fact_nums").checked;
  research.auto_time = $("#rc-auto_time").value.trim();
  const cfg = await api("/api/config", { profiles, policy, rag, decision_api, speech: speechCfg, research });
  rs.depth = null;           // 調査の依頼画面の深さを、新しい既定に合わせる
  state.config = cfg;
  if (!quiet) { $("#s-msg").textContent = "✅ 保存しました"; loadSettings(); }
  pollStatus();
}
$("#s-save").addEventListener("click", () => saveSettings(false));

// 判定 API（Decisions API）: 接続先ごとの入力欄を切り替え、保存してから接続テスト
function showJudgeProvider() {
  for (const el of document.querySelectorAll(".judge-prov")) el.hidden = el.dataset.prov !== $("#da-provider").value;
}
$("#da-provider").addEventListener("change", showJudgeProvider);
$("#da-test").addEventListener("click", async () => {
  const out = $("#da-test-result");
  out.textContent = "保存して判定中…";
  await saveSettings(true);
  const r = await api("/api/config/test", { judge_api: true });
  out.textContent = `${r.ok ? "✅" : "❌"} ${r.message || r.error || ""}${r.url ? `（送り先: ${r.url}）` : ""}`;
});
$("#sp-test").addEventListener("click", async () => {
  const out = $("#sp-test-result");
  out.textContent = "保存してテスト音を送信中…";
  await saveSettings(true);
  const r = await api("/api/config/test", { speech: true });
  out.textContent = `${r.ok ? "✅" : "❌"} ${r.message || r.error || ""}${r.url ? `（送り先: ${r.url}）` : ""}`;
});
$("#s-reindex").addEventListener("click", async () => {
  if (!confirm("全文書をテキスト抽出から処理し直します（LLM を多く呼びます）。よろしいですか？")) return;
  await saveSettings(true);
  await api("/api/docs/reindex-all", { stages: ["extract", "embed", "graph", "summary"] });
  $("#s-msg").textContent = "再処理を開始しました（文書タブで進捗を確認できます）";
  pollStatus();
});

// ---------------------------------------------------------------- init

(async function init() {
  state.collapsed = new Set(store("docvault.collapsed") || []);
  state.config = await api("/api/config");
  if (state.config.policy) $("#up-sens").value = state.config.policy.default_sensitivity;
  await Promise.all([loadDocs(true), loadChats(), pollStatus()]);
  refreshChatHead();
  if (state.chats[0]) await openChat(state.chats[0].id);
  else renderMessages();
  setInterval(pollStatus, 2500);
})();

/* Report Checkup の画面。サーバーの /api を呼び、資料・点検の進み具合・結果を描く。 */
"use strict";

const $ = (id) => document.getElementById(id);
const el = (tag, attrs = {}, ...kids) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === false || v == null) continue;
    if (k === "class") e.className = v;
    else if (k === "text") e.textContent = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) if (kid != null) e.append(kid);
  return e;
};

const ICON = { refute: "×", nosource: "!", review: "?", weak: "…", unknown: "–", support: "✓" };
const CHECK = { A: "A 検算", B: "B 出典の実在", C: "C 根拠との照合", D: "D 出典の無い断定" };
const OUTCOME = { support: "支持", refute: "反証", nei: "根拠不足", invalid: "引用不一致", unclear: "判定できず" };
const OUTCOME_V = { support: "support", refute: "refute", nei: "weak", invalid: "weak", unclear: "review" };
const S = { state: null, docId: null, doc: null, hidden: new Set(["support"]), sort: "sev", timer: null, sel: null };

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {} };
  if (opts.json !== undefined) { init.method = opts.method || "POST"; init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(opts.json); }
  if (opts.body !== undefined) { init.method = "POST"; init.body = opts.body; }
  const res = await fetch("/api/" + path, init);
  const data = await res.json().catch(() => ({ error: "サーバーの応答を読めません" }));
  if (!res.ok || data.error) throw new Error(data.error || "失敗しました");
  return data;
}

function toast(msg, err = false) {
  const t = $("toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => { t.hidden = true; }, err ? 8000 : 3500);
}
const guard = (fn) => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const label = (v) => (S.state && S.state.labels[v]) || v;
const ico = (v, ch) => el("span", { class: "ico " + v, "aria-hidden": "true", text: ch || ICON[v] });

/* ------------------------------------------------------------ 全体 */

async function loadState() {
  S.state = await api("state");
  $("ver").textContent = "v" + S.state.version;
  const pill = $("llmPill");
  pill.textContent = S.state.llm_ready ? "LLM: " + S.state.config.llm.main.model : "LLM 未設定（検算と出典の確認だけ動きます）";
  pill.className = "pill" + (S.state.llm_ready ? " ok" : "");
  renderDocs();
}

function renderDocs() {
  const ul = $("docs");
  ul.replaceChildren(...S.state.docs.map((d) => {
    const last = d.last_run;
    const issues = last ? ["refute", "nosource", "review"].reduce((n, v) => n + (last.verdicts[v] || 0), 0) : null;
    return el("li", {}, el("button", { "aria-current": d.id === S.docId ? "true" : "false", title: d.name, onclick: () => openDoc(d.id) },
      el("span", { class: "nm", text: d.name }),
      el("span", { class: "sub" }, el("span", { text: d.pages + " ページ" }),
        d.running ? el("span", { text: "点検中…" }) : last ? el("span", { text: "要注意 " + issues + " 件" }) : el("span", { text: "未点検" }))));
  }));
  if (!S.state.docs.length) ul.append(el("li", { class: "hint", text: "まだ資料がありません" }));
}

function showTab(name) {
  for (const t of ["Check", "Settings"]) {
    $("tab" + t).setAttribute("aria-selected", String(t === name));
    $("view" + t).hidden = t !== name;
  }
  if (name === "Settings") renderSettings();
}

/* ------------------------------------------------------------ 資料 */

async function upload(file, asSource = false) {
  if (!file) return;
  const q = "?name=" + encodeURIComponent(file.name);
  if (asSource) {
    await api("docs/" + S.docId + "/sources" + q, { body: file });
    toast("根拠の資料を足しました");
    return openDoc(S.docId);
  }
  toast("読み取っています…");
  const { meta } = await api("docs" + q, { body: file });
  await loadState();
  await openDoc(meta.id);
  toast("読み取りました（" + meta.read_pages + " ページ）。［点検する］で始めます");
}

async function openDoc(id) {
  S.docId = id; S.sel = null;
  S.doc = await api("docs/" + id);
  renderDocs();
  renderDoc();
  schedule();
}

function schedule() {
  clearTimeout(S.timer);
  if (S.doc && S.doc.run && S.doc.run.state === "running") {
    S.timer = setTimeout(guard(async () => {
      const before = S.doc.run.state;
      S.doc = await api("docs/" + S.docId);
      if (!S.doc.run || S.doc.run.state !== "running") { await loadState(); renderDoc(); if (before === "running") announce(); }
      else renderProgress();
      schedule();
    }), 1000);
  }
}

function announce() {
  const r = S.doc.run;
  if (!r) return;
  if (r.state === "error") toast(r.error, true);
  else if (r.state === "cancelled") toast("点検を止めました（ここまでの結果を表示しています）");
  else toast("点検が終わりました");
}

function renderDoc() {
  const d = S.doc;
  $("empty").hidden = !!d; $("doc").hidden = !d;
  if (!d) return;
  const m = d.meta, c = S.state.config.check;
  $("docTitle").textContent = m.name;
  $("docMeta").textContent = `${m.pages} ページ（読めた ${m.read_pages} ページ）・${m.chars.toLocaleString()} 字` +
    (m.unread.length ? `・読めないページ ${m.unread.length}` : "");
  $("docSens").value = m.sensitivity;
  const p = (d.result && d.result.summary.params) || (d.run && d.run.params) || c;
  document.querySelectorAll('input[name="depth"]').forEach((r) => { r.checked = r.value === p.depth; });
  $("repeats").value = p.repeats; $("scope").value = p.repeat_scope; $("useAlt").checked = !!p.use_alt;
  $("useWeb").checked = p.web === undefined ? S.state.config.web.enabled : !!p.web;
  syncRunBar();
  renderProgress();
  renderResult();
  renderSources();
  renderPages();
  renderCards();
}

function syncRunBar() {
  const deep = document.querySelector('input[name="depth"]:checked')?.value === "deep";
  for (const id of ["fldRepeats", "fldScope", "fldAlt"]) $(id).hidden = !deep;
  $("useAlt").disabled = !S.state.alt_ready;
  const n = Number($("repeats").value) || 1;
  const alt = S.state.alt_ready && $("useAlt").checked ? 1 : 0;
  const who = $("scope").value === "all" ? "すべての主張" : "1 回目が「支持」の主張";
  $("runHint").textContent = !S.state.llm_ready
    ? "LLM が未設定です。検算（A）と出典の確認（B）だけを行います。主張の照合には「設定」で LLM を入れてください。"
    : deep
      ? `念入り: ${who}について、判定を ${n} 回${alt ? "＋別モデル 1 回" : ""}取り、割れ方（フリップ率）を見ます。` +
        (S.state.alt_ready ? "" : "別モデルは未設定です（設定の「別モデル」）。")
      : "標準: 引用の照合と目隠しの判定を 1 回ずつ行います（主張 1 件につき LLM 1〜2 回）。";
}

function renderProgress() {
  const r = S.doc.run, on = !!r && r.state === "running";
  $("progress").hidden = !on;
  $("btnRun").hidden = on; $("btnCancel").hidden = !on;
  if (!on) return;
  $("progBar").style.width = (r.total ? Math.round((r.done / r.total) * 100) : 5) + "%";
  $("progText").textContent = `${r.step}${r.total ? `（${r.done} / ${r.total}）` : ""}・${r.seconds} 秒・LLM ${r.llm_calls} 回`;
  $("progLog").textContent = r.log.join("\n");
}

/* ------------------------------------------------------------ 結果 */

function renderResult() {
  const res = S.doc.result;
  $("result").hidden = !res;
  if (!res) return;
  const s = res.summary;
  $("tiles").replaceChildren(...S.state.order.map((v) => {
    const byCheck = Object.entries(s.by_check).filter(([, c]) => c[v]).map(([k, c]) => `${k} ${c[v]}`).join("・");
    return el("button", { class: "tile", "aria-pressed": String(!S.hidden.has(v)), title: "押すと、この判定の表示を切り替えます",
      onclick: () => { S.hidden.has(v) ? S.hidden.delete(v) : S.hidden.add(v); renderResult(); renderPages(); renderCards(); } },
      el("span", { class: "lbl" }, ico(v), label(v)),
      el("span", { class: "num", text: String(s.verdicts[v]) }),
      el("span", { class: "sub", text: byCheck }));
  }));
  const cl = s.claims, cov = cl.coverage;
  $("meter").replaceChildren(
    el("div", { class: "cap", text: "根拠と照合できた主張" }),
    el("div", { class: "fig", text: cov == null ? "—" : `${cl.verified} / ${cl.checkable} 件` }),
    el("div", { class: "track", role: "img", "aria-label": cov == null ? "主張なし" : `${Math.round(cov * 100)}%` },
      el("i", { style: `width:${Math.round((cov || 0) * 100)}%` })),
    el("div", { class: "cap", text: cov == null ? "主張を抜き出していません" : `${Math.round(cov * 100)}%。残りは「確かめた結果、問題なし」ではありません` }));
  $("strip").replaceChildren(el("div", { class: "cap", text: "ページごとの指摘（支持を除く）" }), ...s.pages.map((p) =>
    el("button", { title: `${p.locator}: 指摘 ${p.issues} 件${p.worst ? "（いちばん重い判定: " + label(p.worst) + "）" : ""}`,
      onclick: () => document.getElementById("pg" + p.page)?.scrollIntoView({ behavior: "smooth", block: "start" }) },
      p.worst && p.worst !== "support" ? ico(p.worst) : null, el("span", { text: `p.${p.page}` }),
      p.issues ? el("b", { text: `${p.issues} 件` }) : null)));
  const took = `所要 ${s.seconds} 秒・LLM ${s.llm_calls} 回` + (s.web ? `・通信 HTTP ${s.web.http} 回／ブラウザ ${s.web.browser} 回／ダウンロード ${s.web.download} 件` : "");
  $("notes").replaceChildren(...[took, ...s.notes].map((n) => el("li", { text: n })));
}

function renderSources() {
  const list = S.doc.meta.sources;
  $("srcCount").textContent = list.length ? `（${list.length} 件）` : "（なし）";
  $("srcList").replaceChildren(...list.map((s) => el("li", {}, el("span", { text: `${s.name}（${s.chars.toLocaleString()} 字）` }),
    el("button", { title: "この資料を外す", "aria-label": s.name + " を外す", text: "✕",
      onclick: guard(async () => { await api(`docs/${S.docId}/sources/${s.id}`, { method: "DELETE" }); await openDoc(S.docId); }) }))));
}

const ROUTE = { http: "HTTP", browser: "ブラウザ", crossref: "" };
const way = (tried) => tried.map((t) => {
  const head = (t.route in ROUTE ? ROUTE[t.route] : t.route) + (t.engine ? "（" + t.engine + "）" : "");
  return head && !String(t.result).startsWith(head) ? `${head}: ${t.result}` : t.result;
}).join(" → ");

const shown = () => ((S.doc.result && S.doc.result.findings) || []).filter((f) => !S.hidden.has(f.verdict));

function renderPages() {
  const order = S.state.order;
  const by = new Map();
  for (const f of shown()) { if (!by.has(f.page)) by.set(f.page, []); by.get(f.page).push(f); }
  $("pages").replaceChildren(...S.doc.pages.map((p) => {
    const fs = (by.get(p.page) || []).filter((f) => f.end > f.start);
    const cuts = [...new Set([0, p.text.length, ...fs.flatMap((f) => [f.start, f.end])])].filter((x) => x >= 0 && x <= p.text.length).sort((a, b) => a - b);
    const tx = el("div", { class: "tx" });
    for (let i = 0; i < cuts.length - 1; i++) {
      const a = cuts[i], b = cuts[i + 1], piece = p.text.slice(a, b);
      const cover = fs.filter((f) => f.start <= a && f.end >= b).sort((x, y) => order.indexOf(x.verdict) - order.indexOf(y.verdict));
      if (!cover.length) { tx.append(piece); continue; }
      const top = cover[0];
      tx.append(el("mark", { class: top.verdict + (cover.some((f) => f.id === S.sel) ? " sel" : ""), "data-f": cover.map((f) => f.id).join(" "),
        title: cover.map((f) => `${label(f.verdict)}: ${f.reason}`).join("\n"), tabindex: "0", role: "button",
        onclick: () => select(top.id, "card"), onkeydown: (e) => { if (e.key === "Enter") select(top.id, "card"); } }, piece));
    }
    return el("section", { class: "pg", id: "pg" + p.page }, el("h3", {}, el("span", { text: p.locator }), el("span", { text: p.heading || "" })), tx);
  }));
}

function renderCards() {
  const order = S.state.order;
  const all = (S.doc.result && S.doc.result.findings) || [];
  const counts = Object.fromEntries(order.map((v) => [v, all.filter((f) => f.verdict === v).length]));
  $("filters").replaceChildren(...order.map((v) => el("button", { class: "chip", "aria-pressed": String(!S.hidden.has(v)),
    onclick: () => { S.hidden.has(v) ? S.hidden.delete(v) : S.hidden.add(v); renderResult(); renderPages(); renderCards(); } },
    ico(v), `${label(v)} ${counts[v]}`)));
  const list = shown().slice();
  if (S.sort === "sev") list.sort((a, b) => order.indexOf(a.verdict) - order.indexOf(b.verdict) || a.page - b.page || a.start - b.start);
  else if (S.sort === "flip") list.sort((a, b) => (b.flip || 0) - (a.flip || 0) || order.indexOf(a.verdict) - order.indexOf(b.verdict));
  $("findCount").textContent = all.length ? `${list.length} / ${all.length} 件を表示` : (S.doc.result ? "指摘はありません" : "まだ点検していません");
  $("cards").replaceChildren(...list.map(card));
}

function card(f) {
  const loc = (S.doc.pages.find((p) => p.page === f.page) || {}).locator || "p." + f.page;
  const kids = [
    el("div", { class: "hd", onclick: () => select(f.id, "mark") },
      el("span", { class: "badge" }, ico(f.verdict), label(f.verdict)), el("span", { class: "kind", text: CHECK[f.check] }), el("span", { class: "loc", text: loc })),
    el("div", { class: "q", text: f.quote }),
    el("div", { class: "why", text: f.reason }),
  ];
  const d = f.detail || {};
  if (d.formula) kids.push(el("div", { class: "calc", text: "検算: " + d.formula }));
  if (d.question) kids.push(el("div", { class: "route", text: "質問（主張を伏せて聞いたこと）: " + d.question }));
  for (const e of f.evidence || []) {
    if (!e.quote && !e.url) continue;
    const head = el("div", { class: "lb" }, (e.label || "根拠") + (e.loc && !(e.label || "").includes(e.loc) ? " " + e.loc : "") + " ");
    if (e.url && /^https?:\/\//.test(e.url)) head.append(el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer", text: "開く" }));
    kids.push(el("div", { class: "ev" }, head, e.quote ? el("div", { text: "「" + e.quote + "」" }) : null));
  }
  if (f.votes && f.votes.length > 1) {
    kids.push(el("div", { class: "votes" }, el("span", { text: `判定 ${f.votes.length} 回` }),
      el("span", { class: "dots" }, ...f.votes.map((v) => el("i", { class: "ico " + OUTCOME_V[v.outcome], title: `${OUTCOME[v.outcome]}（${v.model}）${v.why ? ": " + v.why : ""}`, text: ICON[OUTCOME_V[v.outcome]] }))),
      el("span", { text: `フリップ率 ${Math.round((f.flip || 0) * 100)}%` })));
  }
  if (d.tried && d.tried.length) {
    kids.push(el("div", { class: "route", text: "通信: " + way(d.tried) }));
  }
  const mk = (m, text) => el("button", { "aria-pressed": String(f.mark === m), text,
    onclick: guard(async () => { const r = await api(`docs/${S.docId}/mark`, { json: { finding: f.id, mark: f.mark === m ? "" : m } }); f.mark = r.finding.mark; renderCards(); }) });
  kids.push(el("div", { class: "marks" }, el("span", { text: "人の確かめ:" }), mk("wrong", "誤り"), mk("ok", "誤りではない")));
  return el("article", { class: "card" + (f.id === S.sel ? " sel" : ""), id: "card" + f.id }, kids);
}

function select(id, go) {
  S.sel = id;
  renderPages(); renderCards();
  const target = go === "card" ? document.getElementById("card" + id) : document.querySelector(`mark[data-f~="${id}"]`);
  target?.scrollIntoView({ behavior: "smooth", block: "center" });
}

/* ------------------------------------------------------------ 設定 */

const PROFILE = [
  ["provider", "接続の種類", "select", [["openai", "OpenAI 互換（Ollama・LM Studio・vLLM・OpenAI など）"], ["azure", "Azure OpenAI"]]],
  ["location", "接続先の場所", "select", [["local", "社内・ローカル（社外秘の資料を送ってよい）"], ["cloud", "クラウド（公開の資料だけ）"]]],
  ["base_url", "URL", "text", "例: http://127.0.0.1:11434/v1"], ["model", "モデル（Azure はデプロイ名）", "text"],
  ["api_key", "API キー", "password"], ["api_version", "API のバージョン（Azure だけ）", "text"],
  ["max_tokens", "Max Tokens", "number"], ["timeout", "待つ秒数", "number"],
  ["use_proxy", "プロキシを通す", "bool"], ["proxy_url", "プロキシの URL（空なら環境変数・システムの設定）", "text"],
];
const SECTIONS = [
  { key: "llm.main", title: "LLM（主）", desc: "主張の抜き出しと判定に使います。", fields: PROFILE, test: "llm:main" },
  { key: "llm.alt", title: "LLM（別モデル）", desc: "念入りの点検で、主とは別のモデルにも 1 回判定させます。入れなければ使いません。", fields: PROFILE, test: "llm:alt" },
  { key: "check", title: "点検の既定", desc: "資料ごとに、点検を始めるときに変えられます。", fields: [
    ["depth", "点検の深さ", "select", [["standard", "標準（層 1〜3）"], ["deep", "念入り（層 1〜4）"]]],
    ["repeats", "念入り: 判定の回数（1〜15。1 回目を含む）", "number"],
    ["repeat_scope", "念入り: 繰り返す対象", "select", [["support", "1 回目が「支持」の主張だけ"], ["all", "すべての主張"]]],
    ["use_alt", "念入り: 別モデルでも判定する", "bool"],
    ["flip_limit", "フリップ率の上限（これを超えたら「要確認」。0〜0.49）", "number", "0.01"],
    ["repeat_temperature", "2 回目以降の温度（0 だと同じ答えが返りやすい）", "number", "0.1"],
    ["max_claims", "1 つの資料から抜き出す主張の上限", "number"], ["per_page", "1 ページから抜き出す主張の上限", "number"],
    ["sensitivity", "新しい資料の区分", "select", [["internal", "社外秘（ローカルの LLM だけ）"], ["public", "公開"]]],
  ] },
  { key: "web", title: "外部の確認（通信）", desc: "外へ出るのは、出典の URL・DOI・文献の題名だけです。資料の本文や主張は送りません。", fields: [
    ["enabled", "出典の確認で外へ通信する", "bool"], ["use_proxy", "プロキシを通す", "bool"],
    ["proxy_url", "プロキシの URL（空なら環境変数・Windows のシステムの設定）", "text", "例: http://proxy.example.co.jp:8080"],
    ["engines", "HTTP で試す検索サイトの順（duckduckgo, google, yahoo）", "list"],
    ["timeout", "待つ秒数", "number"], ["delay", "同じサイトへ続けて通信するときに空ける秒数", "number", "0.5"],
    ["max_mb", "ダウンロードする 1 ファイルの上限（MB）", "number"], ["max_sources", "1 回の点検で確かめる出典の上限", "number"],
  ], test: "web" },
  { key: "web.browser", title: "ブラウザ（Selenium）", desc: "HTTP で届かないときに切り替えます。先に検索サイトを開いて検索し、結果から目的のページへ進みます。端末の偽装や、確認画面の自動の突破はしません。", fields: [
    ["enabled", "HTTP で届かないときにブラウザへ切り替える", "bool"],
    ["kind", "ブラウザ", "select", [["auto", "自動（Windows は Edge → Chrome）"], ["edge", "Microsoft Edge"], ["chrome", "Google Chrome"]]],
    ["engines", "先に通る検索サイトの順（google, yahoo, duckduckgo）", "list"],
    ["headless", "ブラウザの窓を出さない", "bool"], ["page_timeout", "ページを待つ秒数", "number"],
    ["driver_path", "ドライバーの場所（空なら Selenium が自動で用意）", "text"], ["binary_path", "ブラウザの実行ファイルの場所（空なら既定）", "text"],
  ] },
];
const pick = (obj, path) => path.split(".").reduce((o, k) => o[k], obj);

function renderSettings() {
  const cfg = S.state.config, form = $("settingsForm");
  form.replaceChildren(...SECTIONS.map((sec) => {
    const cur = pick(cfg, sec.key);
    const grid = el("div", { class: "grid" }, sec.fields.map(([name, text, type, extra]) => {
      const id = "f_" + sec.key.replace(".", "_") + "_" + name, v = cur[name];
      if (type === "bool") return el("label", { class: "row" }, el("input", { type: "checkbox", id, checked: !!v }), text);
      if (type === "select") return el("label", {}, text, el("select", { id }, extra.map(([val, t]) => el("option", { value: val, selected: v === val, text: t }))));
      const input = el("input", { id, type: type === "list" ? "text" : type, value: type === "list" ? v.join(", ") : type === "password" ? "" : v,
        step: type === "number" ? (extra || "1") : null,
        placeholder: type === "password" ? (cur.api_key_set ? "（保存済み。変えるときだけ入れる）" : "") : type === "text" ? (extra || "") : null });
      return el("label", { class: type === "text" && (name.includes("url") || name.includes("path")) ? "wide" : "" }, text, input);
    }));
    const out = el("div", { class: "testOut", hidden: true });
    const acts = [];
    if (sec.test && sec.test.startsWith("llm")) {
      acts.push(el("button", { type: "button", class: "ghost", text: "接続を試す", onclick: guard(async () => {
        await saveSettings(true); out.hidden = false; out.textContent = "試しています…";
        const r = await api("test/llm", { json: { name: sec.test.split(":")[1] } });
        out.textContent = r.ok ? `つながりました（${r.sec} 秒）: ${r.text}` : "つながりません: " + r.error;
      }) }));
    }
    if (sec.test === "web") {
      const url = el("input", { type: "text", id: "testUrl", placeholder: "試す URL（例: https://www.meti.go.jp/）" });
      const q = el("input", { type: "text", id: "testQuery", placeholder: "試す検索語（例: ものづくり白書）" });
      acts.push(el("label", { class: "fld grow" }, "URL", url), el("label", { class: "fld grow" }, "検索語", q),
        el("button", { type: "button", class: "ghost", text: "通信を試す", onclick: guard(async () => {
          await saveSettings(true); out.hidden = false; out.textContent = "試しています…（ブラウザに切り替わると時間がかかります）";
          const r = await api("test/web", { json: { url: url.value, query: q.value } });
          const lines = [];
          if (r.search) lines.push("検索: " + (r.search.ok ? `${r.search.results.length} 件` : "できません") + "\n  道: " + way(r.search.tried) + r.search.results.slice(0, 3).map((x) => `\n  ・${x.title} ${x.url}`).join(""));
          if (r.fetch) lines.push(`ページ: ${r.fetch.ok ? "読めました" : "読めません"}（${r.fetch.status}）${r.fetch.note ? " " + r.fetch.note : ""}\n  道: ${way(r.fetch.tried)}` + (r.fetch.ok ? `\n  題名: ${r.fetch.title}（${r.fetch.chars.toLocaleString()} 字）\n  冒頭: ${r.fetch.head}` : ""));
          out.textContent = lines.join("\n") || "URL か検索語を入れてください";
        }) }));
    }
    return el("section", {}, el("h2", { text: sec.title }), el("p", { class: "desc", text: sec.desc }), grid,
      acts.length ? el("div", { class: "acts" }, acts) : null, out);
  }), el("div", { class: "saveBar" }, el("button", { type: "submit", class: "primary", text: "保存する" }),
    el("span", { class: "hint", text: `PDF: ${S.state.caps.pdf ? "読めます" : "pypdf が要ります（pip install pypdf）"}・Selenium: ${S.state.caps.selenium ? "入っています" : "入っていません（pip install selenium）"}` })));
}

async function saveSettings(quiet = false) {
  const patch = {};
  for (const sec of SECTIONS) {
    const target = sec.key.split(".").reduce((o, k) => (o[k] = o[k] || {}), patch);
    for (const [name, , type] of sec.fields) {
      const e = $("f_" + sec.key.replace(".", "_") + "_" + name);
      if (!e) continue;
      target[name] = type === "bool" ? e.checked : type === "number" ? Number(e.value)
        : type === "list" ? e.value.split(/[,、\s]+/).filter(Boolean) : e.value.trim();
    }
  }
  S.state.config = (await api("config", { json: patch })).config;
  await loadState();
  if (!quiet) { renderSettings(); toast("保存しました"); }
}

/* ------------------------------------------------------------ 操作 */

function wire() {
  $("tabCheck").onclick = () => showTab("Check");
  $("tabSettings").onclick = () => showTab("Settings");
  document.querySelector(".tabs").addEventListener("keydown", (e) => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const next = $("tabCheck").getAttribute("aria-selected") === "true" ? "Settings" : "Check";
    showTab(next); $("tab" + next).focus();
  });
  const drop = $("drop");
  $("file").onchange = guard(async (e) => { await upload(e.target.files[0]); e.target.value = ""; });
  drop.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("file").click(); } });
  for (const ev of ["dragenter", "dragover"]) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); });
  for (const ev of ["dragleave", "drop"]) drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); });
  drop.addEventListener("drop", guard(async (e) => upload(e.dataTransfer.files[0])));
  window.addEventListener("dragover", (e) => e.preventDefault());
  window.addEventListener("drop", (e) => e.preventDefault());
  $("srcFile").onchange = guard(async (e) => { await upload(e.target.files[0], true); e.target.value = ""; });
  $("btnSample").onclick = guard(async () => { const { meta } = await api("sample", { json: {} }); await loadState(); await openDoc(meta.id); toast("サンプル（架空の報告書）を読み込みました。［点検する］で始めます"); });
  $("btnDelete").onclick = guard(async () => {
    if (!confirm(`「${S.doc.meta.name}」と点検の結果を消します。よろしいですか？`)) return;
    await api("docs/" + S.docId, { method: "DELETE" }); S.docId = null; S.doc = null; await loadState(); renderDoc();
  });
  $("docSens").onchange = guard(async (e) => { await api(`docs/${S.docId}/meta`, { json: { sensitivity: e.target.value } }); S.doc.meta.sensitivity = e.target.value; });
  $("btnRun").onclick = guard(async () => {
    const depth = document.querySelector('input[name="depth"]:checked')?.value || "standard";
    const { run } = await api(`docs/${S.docId}/run`, { json: { depth, repeats: Number($("repeats").value) || 1, repeat_scope: $("scope").value,
      use_alt: $("useAlt").checked, web: $("useWeb").checked } });
    S.doc.run = run; renderProgress(); schedule();
  });
  $("btnCancel").onclick = guard(async () => { await api(`docs/${S.docId}/cancel`, { json: {} }); toast("止めています…"); });
  $("runBar").addEventListener("change", syncRunBar);
  $("repeats").addEventListener("input", syncRunBar);
  $("sort").onchange = (e) => { S.sort = e.target.value; renderCards(); };
  $("settingsForm").addEventListener("submit", guard(async (e) => { e.preventDefault(); await saveSettings(); }));
}

wire();
guard(loadState)();

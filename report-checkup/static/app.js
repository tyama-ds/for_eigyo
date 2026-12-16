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

/* 線画のアイコン（index.html の <symbol id="i-名前">）。 */
const SVG = "http://www.w3.org/2000/svg";
const icon = (name, cls) => {
  const svg = document.createElementNS(SVG, "svg"), use = document.createElementNS(SVG, "use");
  svg.setAttribute("class", "i" + (cls ? " " + cls : "")); svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name); svg.append(use);
  return svg;
};
const fileIcon = (name) => /\.pdf$/i.test(name) ? "file-text" : /\.pptx?$/i.test(name) ? "slides" : "file";

const ICON = { refute: "×", nosource: "!", review: "?", weak: "…", unknown: "–", support: "✓" };
const CHECK = { A: "A 検算", B: "B 出典の確認", C: "C 根拠との照合", D: "D 出典の無い断定" };
const CHECK_ICON = { A: "calc", B: "link", C: "scale", D: "flag" };
const OUTCOME = { support: "支持", refute: "反証", nei: "根拠不足", invalid: "引用不一致", unclear: "判定できず" };
const OUTCOME_V = { support: "support", refute: "refute", nei: "weak", invalid: "weak", unclear: "review" };
const SIDE = { support: "支持の根拠", refute: "反証の根拠" };
/* step = 手順のタブ、sub = 結果の中のタブ、set = 設定の中のタブ、open = 内訳を開いている判定、pick = 絞り込み中の内訳 {v, sub} */
const S = { state: null, docId: null, doc: null, hidden: new Set(["support"]), sort: "sev", timer: null, sel: null,
  step: "setup", sub: "find", set: "llm", open: null, pick: null };
const ISSUES = ["refute", "nosource", "review"];        // 「要注意」に数える判定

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

/* 判定の内訳（サーバーの subs: 判定 → [{code, label, hint}]）。内訳の記録が無い古い結果は code が ""。 */
const NOSUB = { code: "", label: "内訳の記録なし", hint: "古い版で点検した結果です。もう一度点検すると、内訳が付きます。" };
const subsOf = (v) => (S.state.subs && S.state.subs[v]) || [];
const subOf = (v, code) => subsOf(v).find((x) => x.code === code) || (code ? { code, label: code, hint: "" } : NOSUB);
/* 「i」の印。マウスを乗せるか Tab で合わせると、説明が出る。 */
const tip = (text) => !text ? null : el("span", { class: "tip", tabindex: "0", role: "note", "aria-label": "説明: " + text }, "i",
  el("span", { class: "bubble", "aria-hidden": "true", text }));

/* ------------------------------------------------------------ 全体 */

async function loadState() {
  S.state = await api("state");
  $("ver").textContent = "v" + S.state.version;
  const pill = $("llmPill"), on = profiles().filter((x) => x.ready);
  const first = on.find((x) => x.id === S.state.config.llm.primary) || on[0];
  $("llmPillText").textContent = first ? (first.name || first.model) + (on.length > 1 ? ` ほか ${on.length - 1}` : "") : "LLM 未設定";
  pill.title = (first ? on.map(nameOf).join("\n") : "LLM が未設定です（検算と出典の確認だけ動きます）") + "\n押すと、LLM の接続を開きます";
  pill.className = "pill" + (first ? " ok" : "");
  renderDocs();
  renderReady(first, on.length);
}

/* はじめの画面の下に出す、準備の状態（LLM・PDF・外部の確認）。 */
function renderReady(first, count) {
  const c = S.state.caps, web = S.state.config.web.enabled;
  const row = (ok, text, act) => el("li", { class: ok ? "ok" : "ng" }, icon(ok ? "check" : "alert"), text, act);
  $("ready").replaceChildren(
    row(!!first, first ? `LLM: ${first.name || first.model}${count > 1 ? ` ほか ${count - 1}` : ""}` : "LLM が未設定（検算と出典の確認だけ動きます）",
      first ? null : el("button", { class: "link", type: "button", text: "接続を入れる", onclick: () => showTab("Settings", "llm") })),
    row(c.pdf, c.pdf ? "PDF を読めます" : "PDF を読むには pypdf が要ります"),
    row(web, web ? "出典を外部で確かめます（送るのは URL・DOI・題名だけ）" : "外部の確認は切っています"));
}

/* 接続（設定の llm.profiles）。nameOf = 画面に出す名前（名前 / モデル）。 */
const profiles = () => S.state.config.llm.profiles;
const profileOf = (id) => profiles().find((x) => x.id === id);
const nameOf = (x) => !x ? "" : x.name && x.model && !x.name.includes(x.model) ? `${x.name} / ${x.model}` : x.name || x.model || x.id;
const names = (ids) => ids.map((id) => (profileOf(id) || { name: id }).name).join("・");

function renderDocs() {
  const ul = $("docs"), docs = S.state.docs;
  $("docCount").textContent = docs.length ? `（${docs.length}）` : "";
  ul.replaceChildren(...docs.map((d) => {
    const last = d.last_run;
    const issues = last ? ISSUES.reduce((n, v) => n + (last.verdicts[v] || 0), 0) : null;
    const tag = d.running ? el("span", { class: "tagS run", text: "点検中…" })
      : !last ? el("span", { class: "tagS", text: "未点検" })
        : issues ? el("span", { class: "tagS bad" }, icon("alert"), `要注意 ${issues}`)
          : el("span", { class: "tagS good" }, icon("check"), "要注意なし");
    return el("li", {}, el("button", { "aria-current": d.id === S.docId ? "true" : "false", title: d.name, onclick: guard(() => openDoc(d.id)) },
      icon(fileIcon(d.name)), el("span", { class: "nm", text: d.name }),
      el("span", { class: "sub" }, el("span", { text: d.pages + " ページ" }), tag)));
  }));
  if (!docs.length) ul.append(el("li", { class: "none", text: "まだありません。上の枠から入れます。" }));
}

function showTab(name, set) {
  for (const t of ["Check", "Settings"]) {
    $("tab" + t).setAttribute("aria-selected", String(t === name));
    $("view" + t).hidden = t !== name;
  }
  if (set) S.set = set;
  if (name === "Settings") renderSettings();
}

/* 手順のタブ（点検する / 結果を確かめる）と、いま何をすればよいかの案内。 */
function showStep(name) {
  if (name) S.step = name;
  const d = S.doc, run = d.run && d.run.state === "running", res = d.result;
  for (const [key, tab, panel] of [["setup", "stepSetup", "panelSetup"], ["result", "stepResult", "panelResult"]]) {
    $(tab).setAttribute("aria-selected", String(S.step === key));
    $(panel).hidden = S.step !== key;
  }
  $("stepSetup").parentElement.className = res ? "done" : "";
  $("stepSetup").querySelector(".num").replaceChildren(res ? icon("check") : "2");
  const issues = res ? ISSUES.reduce((n, v) => n + (res.summary.verdicts[v] || 0), 0) : 0;
  $("stepDocSub").textContent = `${d.meta.pages} ページ・${d.meta.chars.toLocaleString()} 字`;
  $("stepSetupSub").textContent = run ? "点検しています…" : res ? "点検ずみ（やり直せます）" : "深さを選んで始める";
  $("stepResultSub").textContent = run ? "終わると、ここに出ます" : res ? (issues ? `要注意 ${issues} 件` : "要注意はありません") : "まだ結果はありません";
  $("nextText").textContent = run ? "点検しています。終わると「結果を確かめる」に切り替わります。"
    : S.step === "setup"
      ? (res ? "設定を変えて、もう一度点検できます。結果は「結果を確かめる」にあります。"
        : "深さを選んで［点検する］を押します。元の資料が手元にあれば「根拠の資料」に足すと、照合が確かになります。")
      : (res ? "色の付いた箇所か右の指摘を押して確かめ、［誤り］［誤りではない］の印を付けます。上の数字を押すと内訳が出ます。目の印で、その判定の表示を切り替えます。"
        : "まだ点検していません。「点検する」に戻って始めます。");
}

function showSub(name) {
  if (name) S.sub = name;
  for (const [key, tab, view] of [["find", "subFind", "viewFind"], ["notes", "subNotes", "viewNotes"]]) {
    $(tab).setAttribute("aria-selected", String(S.sub === key));
    $(view).hidden = S.sub !== key;
  }
  $("sortBox").hidden = $("findCount").hidden = S.sub !== "find";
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
  toast("読み取りました（" + meta.read_pages + " ページ）。深さを選んで［点検する］を押します");
}

async function openDoc(id) {
  S.docId = id; S.sel = null; S.open = null; S.pick = null;
  S.doc = await api("docs/" + id);
  S.step = S.doc.result && !(S.doc.run && S.doc.run.state === "running") ? "result" : "setup";   // 結果があれば結果から
  S.sub = "find";
  showTab("Check");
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
      if (!S.doc.run || S.doc.run.state !== "running") {
        if (S.doc.result) S.step = "result";             // 終わったら、結果の手順へ進める
        await loadState(); renderDoc(); if (before === "running") announce();
      }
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
  $("docIcon").replaceChildren(icon(fileIcon(m.name)));
  syncSens();
  const p = (d.result && d.result.summary.params) || (d.run && d.run.params) || c;
  document.querySelectorAll('input[name="depth"]').forEach((r) => { r.checked = r.value === p.depth; });
  $("repeats").value = p.repeats; $("scope").value = p.repeat_scope; $("useAlt").checked = !!p.use_alt;
  $("useWeb").checked = p.web === undefined ? S.state.config.web.enabled : !!p.web;
  fillMain(p.main);
  syncRunBar();
  showStep();
  showSub();
  renderProgress();
  renderResult();
  renderSources();
  renderPages();
  renderCards();
}

/* 資料の区分の切り替えと、本文に「社外秘」などの記載があるときの札を、保存してある値に合わせる。 */
function syncSens() {
  const m = S.doc.meta;
  document.querySelectorAll('input[name="sens"]').forEach((r) => { r.checked = r.value === m.sensitivity; });
  $("docMark").hidden = !m.marked.length;
  $("docMark").replaceChildren(icon("alert"), marked(m.marked));
  $("docMark").title = "本文にこの記載があります。公開に切り替える前に確かめてください。";
}
const marked = (list) => `「${list.join("」「")}」の記載あり`;

/* 公開へ切り替える前の確認。公開にすると、公開の資料だけに使う接続（クラウド）にも本文が送られる。 */
function askPublic(name, marks) {
  const cloud = profiles().filter((x) => x.ready && x.location === "cloud").map((x) => x.name || x.model);
  return confirm(`「${name}」を公開に切り替えると、公開の資料だけに使う接続（クラウド${cloud.length ? "：" + cloud.join("・") : ""}）にも本文が送られます。` +
    (marks.length ? `\nこの資料には${marked(marks).replace("あり", "があります")}。` : "") + "\nよろしいですか？");
}

/* 主のモデルの候補 = この資料の区分で使える接続。want（無ければ今の選択）が使えなければ、設定の主のモデル。 */
function fillMain(want) {
  const use = S.doc.plan, sel = $("mainModel"), keep = want || sel.value;
  sel.replaceChildren(...use.usable.map((id) => el("option", { value: id, text: nameOf(profileOf(id)) })));
  sel.value = use.usable.includes(keep) ? keep : use.main;
}

/* 区分・設定が変わったとき: 開いている資料の「使える接続」だけを読み直す（実行バーのほかの選択は変えない）。 */
async function reloadPlan() {
  if (!S.docId) return;
  S.doc = await api("docs/" + S.docId);
  fillMain(); syncSens(); renderSources(); syncRunBar();
}

/* ［点検する］の横: 点検のしかたと、いまの扱い（社外秘 / 公開）・本文を送る接続・送らない接続。 */
function syncRunBar() {
  const deep = document.querySelector('input[name="depth"]:checked')?.value === "deep";
  const use = S.doc.plan, eff = S.doc.effective, main = $("mainModel").value;
  const others = use.usable.filter((id) => id !== main && profileOf(id).judge);   // 念入りで同時に判定する別の接続
  $("fldMain").hidden = !use.usable.length;
  for (const id of ["fldRepeats", "fldScope", "fldAlt"]) $(id).hidden = !deep;
  $("useAlt").disabled = !others.length;
  $("altCount").textContent = others.length ? `（${others.length}）` : "";
  const n = Number($("repeats").value) || 1, alt = deep && others.length && $("useAlt").checked;
  const who = $("scope").value === "all" ? "すべての主張" : "1 回目が「支持」の主張";
  const how = !use.usable.length
    ? (use.skipped.length ? "使える LLM が無いので、" : "LLM が未設定です。") +
      "検算（A）と出典の確認（B）だけを行います。主張の照合には「設定」で" + (use.skipped.length ? "社外秘を送ってよい接続" : " LLM の接続") + "を入れてください。"
    : deep
      ? `念入り: ${who}について、${names([main])}が判定を ${n} 回取り、` + (alt ? `別の接続（${names(others)}）も 1 回ずつ同時に判定して、` : "") +
        "同じモデルの答えの揺れ（フリップ率）と、接続どうしの食い違いを見ます。" +
        (others.length ? "" : use.skipped.length ? "社外秘を送ってよい別の接続はありません。" : "別の接続はありません（「設定」で 2 つ以上の接続に「使う」を入れます）。")
      : `標準: ${names([main])} で、引用の照合と目隠しの判定を 1 回ずつ行います（主張 1 件につき LLM 1〜2 回）。`;
  const pub = eff.sensitivity === "public", doc = eff.why.some((w) => w.kind === "doc");
  const src = eff.why.filter((w) => w.kind === "source").map((w) => w.name);
  const why = pub ? "この資料も、根拠の資料も公開" : doc && src.length ? `この資料と、根拠の資料 ${src.length} 件が社外秘`
    : src.length ? `根拠の資料「${src[0]}」${src.length > 1 ? `ほか ${src.length - 1} 件` : ""}が社外秘` : "この資料が社外秘";
  const to = use.usable.length ? [main].concat(alt ? others : []) : [];
  const row = (cls, ic, head, text) => el("li", { class: cls }, icon(ic), el("b", { text: head }), el("span", { text }));
  $("runHint").replaceChildren(el("p", { text: how }), el("ul", { class: "send" },
    row(pub ? "pub" : "int", pub ? "globe" : "lock", "いまの扱い", `${pub ? "公開" : "社外秘"}（${why}）`),
    row("yes", "check", "本文を送る接続", to.length ? names(to) : "なし（LLM を使いません）"),
    use.skipped.length ? row("no", "x", "送らない接続", `${names(use.skipped)}（公開の資料だけに使う接続）`) : null));
}

function renderProgress() {
  const r = S.doc.run, on = !!r && r.state === "running";
  $("progress").hidden = !on;
  $("btnRun").disabled = on; $("btnCancel").hidden = !on;
  if (!on) return;
  $("progBar").style.width = (r.total ? Math.round((r.done / r.total) * 100) : 5) + "%";
  $("progText").textContent = `${r.step}${r.total ? `（${r.done} / ${r.total}）` : ""}・${r.seconds} 秒・LLM ${r.llm_calls} 回`;
  $("progLog").textContent = r.log.join("\n");
}

/* ------------------------------------------------------------ 結果 */

function renderResult() {
  const res = S.doc.result;
  $("result").hidden = !res;
  $("notesBadge").textContent = "";
  $("notes").replaceChildren();
  if (!res) return;
  const s = res.summary, redraw = () => { renderResult(); renderPages(); renderCards(); };
  $("tiles").replaceChildren(...S.state.order.map((v) => {
    const byCheck = Object.entries(s.by_check).filter(([, c]) => c[v]).map(([k, c]) => `${k} ${c[v]}`).join("・");
    const on = !S.hidden.has(v), open = S.open === v;
    return el("div", { class: "tile" + (on ? "" : " off") + (open ? " open" : ""), style: `--tone: var(--${v})` },
      el("button", { type: "button", class: "main", "aria-expanded": String(open), "aria-controls": "subsRow",
        title: open ? "押すと、内訳を閉じます" : "押すと、内訳が出ます",
        onclick: () => { const had = S.pick; S.open = open ? null : v; S.pick = null; had ? redraw() : renderResult(); } },   // 絞り込みは、開いている内訳の中だけ
        el("span", { class: "lbl" }, ico(v), el("span", { class: "t", text: label(v) })),
        el("span", { class: "num", text: String(s.verdicts[v]) }),
        el("span", { class: "sub", text: byCheck })),
      el("button", { type: "button", class: "eye", "aria-pressed": String(on), "aria-label": `「${label(v)}」を本文と指摘に表示する`,
        title: on ? "表示しています。押すと隠します" : "隠しています。押すと表示します",
        onclick: () => { S.hidden.has(v) ? S.hidden.delete(v) : S.hidden.add(v); redraw(); } },
        icon(on ? "eye" : "eye-off")));
  }));
  renderSubs(res, redraw);
  renderMeter(s.claims);
  $("strip").replaceChildren(el("div", { class: "cap", text: "ページごとの指摘（支持を除く）。押すと、そのページへ移ります" }), ...s.pages.map((p) =>
    el("button", { title: `${p.locator}: 指摘 ${p.issues} 件${p.worst ? "（いちばん重い判定: " + label(p.worst) + "）" : ""}`,
      onclick: () => { showSub("find"); document.getElementById("pg" + p.page)?.scrollIntoView({ behavior: "smooth", block: "start" }); } },
      p.worst && p.worst !== "support" ? ico(p.worst) : null, el("span", { text: `p.${p.page}` }),
      p.issues ? el("b", { text: `${p.issues} 件` }) : null)));
  const took = `所要 ${s.seconds} 秒・LLM ${s.llm_calls} 回` + (s.web ? `・通信 HTTP ${s.web.http} 回／ブラウザ ${s.web.browser} 回／ダウンロード ${s.web.download} 件` : "");
  const m = s.models || {};
  const by = m.main ? `使ったモデル — 主: ${m.main}` + ((m.judges || []).length ? `。別の接続: ${m.judges.join("、")}` : "") : "";
  // 注意書き（点検できなかったこと・使わなかった接続など）を先に、記録（所要・使ったモデル）を後ろに
  $("notes").replaceChildren(...s.notes.map((n) => el("li", { class: "warn" }, icon("alert"), el("span", { text: n }))),
    ...[took, by].filter(Boolean).map((n) => el("li", {}, icon("info"), el("span", { text: n }))));
  $("notesBadge").textContent = s.notes.length ? String(s.notes.length) : "";
}

/* 開いている判定の内訳。件数は指摘から数える。内訳を押すと、その指摘だけに絞り込む。「i」に説明。 */
function renderSubs(res, redraw) {
  const v = S.open, row = $("subsRow");
  row.hidden = !v;
  if (!v) return row.replaceChildren();
  const have = {};
  for (const f of res.findings) if (f.verdict === v) have[f.sub || ""] = (have[f.sub || ""] || 0) + 1;
  const kinds = subsOf(v).concat(have[""] ? [NOSUB] : []);
  row.style.setProperty("--tone", `var(--${v})`);
  row.replaceChildren(el("span", { class: "hd" }, ico(v), `${label(v)}の内訳`), ...kinds.map((k) => {
    const n = have[k.code] || 0, on = !!S.pick && S.pick.v === v && S.pick.sub === k.code;
    return el("span", { class: "chip" + (n ? "" : " zero") + (on ? " on" : "") },
      el("button", { type: "button", class: "pick", disabled: !n, "aria-pressed": String(on),
        title: !n ? null : on ? "押すと、絞り込みをやめます" : "押すと、この内訳の指摘だけを表示します",
        onclick: () => { S.pick = on ? null : { v, sub: k.code }; showSub("find"); redraw(); } },
        el("span", { text: k.label }), el("b", { text: String(n) })),
      tip(k.hint));
  }), ...(S.pick ? [el("button", { type: "button", class: "link", text: "絞り込みをやめる", onclick: () => { S.pick = null; redraw(); } })] : []));
}

/* 照合できた割合。分母 = 抜き出せた主張のうち照合の対象、分子 = 外部の出典か根拠の資料で支持・反証が決まった主張。 */
const BASIS = [
  ["external", "外部の出典", "外部の出典（URL・DOI・文献）の本文で、支持か反証が決まった主張"],
  ["companion", "根拠の資料", "足した根拠の資料で、支持か反証が決まった主張"],
  ["self", "資料内だけ", "この資料の本文どうしを比べて決まった主張。外では確かめていないので、照合できた数には入れません"],
  ["none", "未照合", "根拠が無い・足りない・確かめられなかった主張。「問題なし」という意味ではありません"]];
function renderMeter(cl) {
  const cov = cl.coverage, b = cl.by_basis, lim = cl.limits;
  const pct = (n) => (cl.checkable ? (n / cl.checkable) * 100 : 0).toFixed(1) + "%";
  const kids = [el("div", { class: "cap", text: "外部の出典か根拠の資料で照合できた主張" }),
    el("div", { class: "fig" }, cov == null ? "—" : `${cl.verified} / ${cl.checkable} 件`, cov == null ? null : el("small", { text: `${Math.round(cov * 100)}%` })),
    el("div", { class: "cap", text: cov == null ? "照合の対象になる主張を抜き出していません"
      : `分母は、抜き出せた主張 ${cl.total} 件のうち、照合の対象 ${cl.checkable} 件` })];
  if (cov != null && b) {
    kids.push(el("div", { class: "track", role: "img", "aria-label": BASIS.map(([k, t]) => `${t} ${b[k]} 件`).join("、") },
      BASIS.filter(([k]) => k !== "none" && b[k]).map(([k, t]) => el("i", { class: k, style: `width:${pct(b[k])}`, title: `${t} ${b[k]} 件` }))),
      el("ul", { class: "legend" }, BASIS.map(([k, t, hint]) => el("li", { title: hint }, el("i", { class: k }), t, el("b", { text: String(b[k]) })))));
  } else if (cov != null) {
    kids.push(el("div", { class: "track", role: "img", "aria-label": `${Math.round(cov * 100)}%` }, el("i", { class: "plain", style: `width:${pct(cl.verified)}` })),
      el("div", { class: "cap", text: "内訳の記録なし（古い版の結果。資料内だけで合った主張も、この数に入っています）" }));
  }
  const l = lim || {};
  const lims = [l.no_llm && "LLM を使っていないので、主張を抜き出していません", l.stopped && "途中で止めたので、残りは点検していません",
    l.truncated && `抜き出しの上限（${l.max_claims} 件）に達しました。残りの主張は点検していません`,
    l.unread_pages && `読めなかったページ ${l.unread_pages}`, l.failed_calls && `抜き出しに失敗 ${l.failed_calls} 回`,
    l.dropped && `本文に無くて捨てた文 ${l.dropped} 件`, l.unsure && `抜き出しがあいまいで照合していない主張 ${l.unsure} 件`,
    l.fixed && `値・時点を本文に合わせて直した主張 ${l.fixed} 件`, l.merged && `重複として除いた主張 ${l.merged} 件`].filter(Boolean);
  if (lims.length) kids.push(el("ul", { class: "lims" }, lims.map((t) => el("li", {}, icon("alert"), el("span", { text: t })))));
  else kids.push(el("div", { class: "cap", text: lim ? "抜き出しの上限・失敗はありません" : "上限・失敗の記録なし（古い版の結果）" }));
  $("meter").replaceChildren(...kids);
}

/* 社外秘 / 公開 の切り替え（group = ラジオの名前、change(値) = 選び直したとき）。 */
const sensSeg = (group, cur, legend, change) => el("fieldset", { class: "seg sm" }, el("legend", { class: "sr", text: legend }),
  [["internal", "lock", "社外秘"], ["public", "globe", "公開"]].map(([val, ic, text]) =>
    el("label", {}, el("input", { type: "radio", name: group, value: val, checked: cur === val, onchange: () => change(val) }), icon(ic), text)));

/* 根拠の資料。資料ごとに 社外秘 / 公開 を切り替えられる（入れたときは社外秘。公開にするときは確かめる）。 */
function renderSources() {
  const list = S.doc.meta.sources;
  $("srcCount").textContent = list.length ? `${list.length} 件` : "";
  $("srcList").replaceChildren(...list.map((s) => el("li", {}, icon(fileIcon(s.name)),
    el("span", { class: "nm", text: `${s.name}（${s.chars.toLocaleString()} 字）` }),
    sensSeg("sens-" + s.id, s.sensitivity, s.name + " の区分", guard(async (val) => {
      if (val === "public" && !askPublic(s.name, s.marked)) return renderSources();
      await api(`docs/${S.docId}/sources/${s.id}/meta`, { json: { sensitivity: val } });
      await reloadPlan();
    })),
    el("button", { class: "rm", title: "この資料を外す", "aria-label": s.name + " を外す",
      onclick: guard(async () => { const step = S.step; await api(`docs/${S.docId}/sources/${s.id}`, { method: "DELETE" }); await openDoc(S.docId); showStep(step); }) },
      icon("x")),
    s.marked.length ? el("span", { class: "tagS mk", title: "本文にこの記載があります。公開に切り替える前に確かめてください。" }, icon("alert"), marked(s.marked)) : null)));
}

const ROUTE = { http: "HTTP", browser: "ブラウザ", crossref: "" };
const way = (tried) => tried.map((t) => {
  const head = (t.route in ROUTE ? ROUTE[t.route] : t.route) + (t.engine ? "（" + t.engine + "）" : "");
  return head && !String(t.result).startsWith(head) ? `${head}: ${t.result}` : t.result;
}).join(" → ");

/* 表示する指摘。内訳で絞り込んでいるときはその内訳だけ、そうでなければ目の印で隠していない判定。 */
const shown = () => ((S.doc.result && S.doc.result.findings) || []).filter((f) =>
  S.pick ? f.verdict === S.pick.v && (f.sub || "") === S.pick.sub : !S.hidden.has(f.verdict));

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
  const list = shown().slice();
  if (S.sort === "sev") list.sort((a, b) => order.indexOf(a.verdict) - order.indexOf(b.verdict) || a.page - b.page || a.start - b.start);
  else if (S.sort === "flip") list.sort((a, b) => (b.flip || 0) - (a.flip || 0) || order.indexOf(a.verdict) - order.indexOf(b.verdict));
  $("findBadge").textContent = all.length ? String(all.length) : "";
  $("findCount").textContent = !all.length ? "" : `${list.length} / ${all.length} 件を表示` +
    (S.pick ? `（${label(S.pick.v)}・${subOf(S.pick.v, S.pick.sub).label}に絞り込み）` : "");
  if (list.length) return $("cards").replaceChildren(...list.map(card));
  $("cards").replaceChildren(!S.doc.result
    ? el("div", { class: "emptyNote" }, icon("scan"), el("span", { text: "まだ点検していません。左は、読み取った本文です。" }),
      el("button", { class: "primary", type: "button", onclick: () => showStep("setup") }, icon("arrow"), "「点検する」へ"))
    : el("div", { class: "emptyNote" }, icon(all.length ? "eye-off" : "check"),
      el("span", { text: all.length ? "表示している判定に、指摘はありません。上の目の印を押すと、隠している判定を表示できます。" : "指摘はありません。" })));
}

/* 引用。主張と比べた値（hit = 引用の中の [開始, 終了]）を太字にする。 */
function quoted(e) {
  const q = e.quote, h = e.hit, box = el("div", { class: "qt" }, "「");
  if (Array.isArray(h) && h[0] >= 0 && h[1] > h[0] && h[1] <= q.length) {
    box.append(q.slice(0, h[0]), el("b", { class: "hit", title: "主張と比べた値", text: q.slice(h[0], h[1]) }), q.slice(h[1]));
  } else box.append(q);
  box.append("」");
  return box;
}

function card(f) {
  const loc = (S.doc.pages.find((p) => p.page === f.page) || {}).locator || "p." + f.page;
  const sub = subOf(f.verdict, f.sub || ""), d = f.detail || {};
  const kids = [
    el("div", { class: "hd", onclick: () => select(f.id, "mark") },
      el("span", { class: "badge" }, ico(f.verdict), label(f.verdict)), el("span", { class: "subTag", title: sub.hint || null, text: sub.label }),
      el("span", { class: "kind" }, icon(CHECK_ICON[f.check]), CHECK[f.check]), el("span", { class: "loc", text: loc })),
    el("div", { class: "q", text: f.quote }),
    el("div", { class: "why", text: f.reason }),
  ];
  if (d.fixed) kids.push(el("div", { class: "route fix" }, icon("info"), el("span", { text: d.fixed })));
  if (d.formula) kids.push(el("div", { class: "calc", text: "検算: " + d.formula }));
  if (d.question) kids.push(el("div", { class: "route", text: "質問（主張を伏せて聞いたこと）: " + d.question }));
  const conn = new Map((d.by_conn || []).map((b) => [b.conn, b.label]));
  for (const e of f.evidence || []) {
    if (!e.quote && !e.url) continue;
    const head = el("div", { class: "lb" });
    if (e.side) head.append(el("span", { class: "evSide" }, ico(e.side), SIDE[e.side]));
    head.append((e.label || "根拠") + (e.loc && !(e.label || "").includes(e.loc) ? " " + e.loc : "") + " ");
    if (e.url && /^https?:\/\//.test(e.url)) head.append(el("a", { href: e.url, target: "_blank", rel: "noopener noreferrer", text: "開く" }));
    if (conn.size > 1 && (e.conns || []).length) head.append(el("span", { text: `（${e.conns.map((c) => conn.get(c) || c).join("・")}の引用）` }));
    kids.push(el("div", { class: "ev" }, head, e.quote ? quoted(e) : null));
  }
  for (const i of d.source_issues || []) {
    kids.push(el("div", { class: "ev issue" }, icon("alert"),
      el("span", { text: `出典の問題: ${i.num != null ? `[${i.num}] ` : ""}${i.label}${i.note ? `（${i.note}）` : ""}` })));
  }
  if (f.votes && f.votes.length > 1) {
    kids.push(el("div", { class: "votes" }, el("span", { text: `判定 ${f.votes.length} 回` }),
      el("span", { class: "dots" }, ...f.votes.map((v) => el("i", { class: "ico " + OUTCOME_V[v.outcome], title: `${OUTCOME[v.outcome]}（${v.model}）${v.why ? ": " + v.why : ""}`, text: ICON[OUTCOME_V[v.outcome]] }))),
      f.flip == null ? null : el("span", { title: "主のモデルに繰り返し聞いたとき、多数の答えと違った回数の割合。別の接続の判定は入れません",
        text: `同じモデルの揺れ（フリップ率）${Math.round(f.flip * 100)}%` })));
    const tally = (c) => Object.entries(c).map(([o, n]) => `${OUTCOME[o] || o} ${n}`).join("・");
    if ((d.by_conn || []).length > 1) {                // 複数の接続が判定したときは、接続ごとの内訳も出す
      kids.push(el("div", { class: "route", text: "接続ごと: " + d.by_conn.map((b) =>
        `${b.label}（${b.role === "main" ? "主" : "別の接続"}${b.same_model ? "・主と同じモデル" : ""}）` +
        (b.failed ? "判定を取れず" : tally(b.votes))).join("／") }));
    } else if (!d.by_conn) {                           // 古い版の結果: モデルの名前ごとに数える
      const by = new Map();
      for (const v of f.votes) { const m = by.get(v.model) || {}; m[v.outcome] = (m[v.outcome] || 0) + 1; by.set(v.model, m); }
      if (by.size > 1) kids.push(el("div", { class: "route", text: "モデルごと: " + [...by].map(([m, c]) => `${m} ${tally(c)}`).join("／") }));
    }
  }
  if (d.note) kids.push(el("div", { class: "route fix" }, icon("info"), el("span", { text: d.note })));
  if (d.tried && d.tried.length) {
    kids.push(el("div", { class: "route", text: "通信: " + way(d.tried) }));
  }
  const mk = (m, text) => el("button", { "aria-pressed": String(f.mark === m), text,
    onclick: guard(async () => { const r = await api(`docs/${S.docId}/mark`, { json: { finding: f.id, mark: f.mark === m ? "" : m } }); f.mark = r.finding.mark; renderCards(); }) });
  kids.push(el("div", { class: "marks" }, icon("user-check"), el("span", { text: "人の確かめ:" }), mk("wrong", "誤り"), mk("ok", "誤りではない")));
  return el("article", { class: "card" + (f.id === S.sel ? " sel" : ""), id: "card" + f.id, style: `--tone: var(--${f.verdict})` }, kids);
}

function select(id, go) {
  S.sel = id;
  showSub("find");
  renderPages(); renderCards();
  const target = go === "card" ? document.getElementById("card" + id) : document.querySelector(`mark[data-f~="${id}"]`);
  target?.scrollIntoView({ behavior: "smooth", block: "center" });
}

/* ------------------------------------------------------------ 設定 */

const KIND = { openai: "OpenAI 互換", azure: "Azure OpenAI", anthropic: "Claude" };
const PROFILE = [
  ["enabled", "点検に使う", "bool"], ["judge", "念入りの点検で、別の接続として判定に加える", "bool"],
  ["name", "名前（画面に出ます）", "text"],
  ["provider", "接続の種類", "select", [["openai", "OpenAI 互換（Ollama・LM Studio・vLLM のローカル LLM、OpenAI）"], ["azure", "Azure OpenAI"], ["anthropic", "Claude（Anthropic）"]]],
  ["location", "送ってよい資料", "select", [["local", "社外秘も送ってよい（社内・ローカル、会社が認めた接続）"], ["cloud", "公開の資料だけ（クラウド）"]]],
  ["model", "モデル", "text"], ["base_url", "URL", "text"],
  ["api_key", "API キー", "password"], ["api_version", "API のバージョン", "text"],
  ["effort", "考える深さ", "select", [["", "モデルの既定"], ["low", "low（速い）"], ["medium", "medium"], ["high", "high"], ["xhigh", "xhigh"], ["max", "max（遅い）"]]],
  ["max_tokens", "Max Tokens", "number"], ["timeout", "待つ秒数", "number"],
  ["use_proxy", "プロキシを通す", "bool"], ["proxy_url", "プロキシの URL（空なら環境変数・システムの設定）", "text"],
];
const BLANK = { id: "", name: "", provider: "openai", location: "cloud", model: "", base_url: "", api_key_set: false, api_version: "2024-10-21",
  effort: "", max_tokens: 2048, timeout: 180, use_proxy: false, proxy_url: "", enabled: true, judge: true, ready: false };
const HINT = {
  openai: { url: "例: http://127.0.0.1:11434/v1（Ollama）・https://api.openai.com/v1（OpenAI）", model: "例: qwen3:32b・gpt-5", note: "" },
  azure: { url: "例: https://<リソース名>.openai.azure.com", model: "デプロイ名", note: "" },
  anthropic: { url: "空でよい（社内の中継サーバーを通すときだけ入れる）", model: "例: claude-opus-5-5",
    note: "API キーが空なら、環境変数 ANTHROPIC_API_KEY を使います。温度は送りません。Max Tokens は 16000 より小さくしません（思考にも使うため）。" +
      "安全上の理由で断られたときは、Anthropic の側で別の Claude が答えます。" },
};

/* URL が社内・手元のサーバーか（127.x・10.x・192.168.x・172.16〜31.x・localhost・ドットの無い名前・.local）。 */
function inHouse(url) {
  let host = "";
  try { host = new URL(url).hostname.replace(/^\[|\]$/g, ""); } catch { return false; }
  return host === "localhost" || host === "::1" || !host.includes(".") || host.endsWith(".local") ||
    /^(127\.|10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.)/.test(host);
}

/* 接続 1 つ分の入力欄（開閉できるカード）。入力欄は data-f で名前を持つ。 */
function connCard(x, open) {
  const f = (name) => card.querySelector(`[data-f="${name}"]`);
  const grid = el("div", { class: "grid" }, PROFILE.map(([name, text, type, extra]) => {
    const v = x[name];
    if (type === "bool") return el("label", { class: "row" }, el("input", { type: "checkbox", "data-f": name, checked: !!v }), text);
    if (type === "select") return el("label", {}, text, el("select", { "data-f": name }, extra.map(([val, t]) => el("option", { value: val, selected: v === val, text: t }))));
    return el("label", { class: name.includes("url") ? "wide" : "" }, text, el("input", { "data-f": name, type, value: type === "password" ? "" : v,
      placeholder: type === "password" && x.api_key_set ? "（保存済み。変えるときだけ入れる）" : null }));
  }));
  const state = el("span", { class: "st" }), kind = el("span", { class: "kd" }), nm = el("span", { class: "nm" });
  const note = el("p", { class: "desc" }), warn = el("p", { class: "desc warn", role: "status" }), out = el("div", { class: "testOut", hidden: true });
  const sync = () => {
    const pv = f("provider").value, h = HINT[pv];
    f("api_version").closest("label").hidden = pv !== "azure";
    f("effort").closest("label").hidden = pv !== "anthropic";
    f("base_url").placeholder = h.url; f("model").placeholder = h.model;
    const outside = f("location").value === "local" && !inHouse(f("base_url").value.trim()) && (pv === "anthropic" || f("base_url").value.trim());
    warn.textContent = outside ? "注意: 社外のサーバーへ、社外秘の資料も送る設定です。会社が認めている接続であることを確かめてください。" : "";
    warn.hidden = !outside;
    note.textContent = h.note + (pv === "anthropic" && !S.state.caps.anthropic ? "公式 SDK が入っていません（pip install anthropic）。" : "");
    note.hidden = !note.textContent;
    const filled = f("model").value.trim() && (f("base_url").value.trim() || pv === "anthropic");
    nm.textContent = f("name").value.trim() || f("model").value.trim() || "（名前なし）";
    kind.textContent = `${KIND[pv]}・${f("location").value === "local" ? "社外秘も可" : "公開の資料だけ"}`;
    state.textContent = !f("enabled").checked ? "使わない" : filled ? "使う" : "未入力";
    state.className = "st" + (f("enabled").checked && filled ? " on" : "");
    const next = icon(f("location").value === "local" ? "lock" : "globe");   // 鍵 = 社外秘も送ってよい接続
    mark.replaceWith(next); mark = next;
  };
  let mark = icon("plug");
  const card = el("details", { class: "conn", open, "data-id": x.id || "c" + Date.now().toString(36) },
    el("summary", {}, mark, nm, kind, state, icon("chevron", "chev")), grid, warn, note,
    el("div", { class: "acts" },
      el("button", { type: "button", class: "ghost", onclick: guard(async () => {
        await saveSettings(true); out.hidden = false; out.textContent = "試しています…";
        const r = await api("test/llm", { json: { id: card.dataset.id } });
        out.textContent = r.ok ? `つながりました（${r.sec} 秒・${r.model}）: ${r.text}` : "つながりません: " + r.error;
        out.className = "testOut " + (r.ok ? "good" : "bad");
      }) }, icon("zap"), "接続を試す"),
      el("button", { type: "button", class: "ghost danger", onclick: () => {
        if (!confirm(`接続「${nm.textContent}」を消します（保存するまでは元に戻せます）。よろしいですか？`)) return;
        card.remove(); syncPrimary();
      } }, icon("trash"), "この接続を消す")), out);
  card.addEventListener("input", () => { sync(); syncPrimary(); });
  sync();
  return card;
}

/* 主のモデルの選択肢を、いま画面にある接続に合わせる。 */
function syncPrimary() {
  const sel = $("f_llm_primary"), keep = sel.value;
  sel.replaceChildren(...[...document.querySelectorAll(".conn")].map((c) =>
    el("option", { value: c.dataset.id, text: c.querySelector(".nm").textContent })));
  if ([...sel.options].some((o) => o.value === keep)) sel.value = keep;
  const n = document.querySelector('#setTabs [data-tab="llm"] .cnt');
  if (n) n.textContent = sel.options.length;
}

function llmSection() {
  const list = el("div", { id: "connList" }, profiles().map((x) => connCard(x, false)));
  const primary = el("select", { id: "f_llm_primary" });
  return el("section", { "data-tab": "llm" }, el("h2", {}, icon("plug"), "LLM の接続"),
    el("p", { class: "desc", text: "いくつでも登録でき、1 回の点検の中で同時に使います。主のモデルが主張の抜き出しと判定を行い、" +
      "念入りの点検では、ほかの接続も 1 回ずつ判定します（別の接続）。社外秘の資料には「社外秘も送ってよい」接続だけを使います。" }),
    el("div", { class: "grid" }, el("label", {}, "主のモデル（点検を始めるときにも選べます）", primary)), list,
    el("div", { class: "acts" }, el("button", { type: "button", class: "ghost", onclick: () => {
      const c = connCard(BLANK, true); list.append(c); syncPrimary(); c.querySelector('[data-f="name"]').focus();
    } }, icon("plus"), "接続を足す")));
}

const SECTIONS = [
  { key: "check", tab: "check", icon: "sliders", title: "点検の既定", desc: "資料ごとに、点検を始めるときに変えられます。", fields: [
    ["depth", "点検の深さ", "select", [["standard", "標準（層 1〜3）"], ["deep", "念入り（層 1〜4）"]]],
    ["repeats", "念入り: 判定の回数（1〜15。1 回目を含む）", "number"],
    ["repeat_scope", "念入り: 繰り返す対象", "select", [["support", "1 回目が「支持」の主張だけ"], ["all", "すべての主張"]]],
    ["use_alt", "念入り: 別の接続（主のモデルのほかの接続）でも判定する", "bool"],
    ["flip_limit", "フリップ率の上限（同じモデルの答えの揺れがこれを超えたら「要確認」。0〜0.49）", "number", "0.01"],
    ["repeat_temperature", "2 回目以降の温度（0 だと同じ答えが返りやすい）", "number", "0.1"],
    ["max_claims", "1 つの資料から抜き出す主張の上限", "number"], ["per_page", "1 ページから抜き出す主張の上限", "number"],
    ["sensitivity", "新しい資料の区分（根拠の資料は、入れたときはいつも社外秘）", "select", [["internal", "社外秘（社外秘も送ってよい接続だけを使う）"], ["public", "公開（どの接続も使える）"]]],
  ] },
  { key: "web", tab: "web", icon: "globe", title: "外部の確認（通信）", desc: "外へ出るのは、出典の URL・DOI・文献の題名だけです。資料の本文や主張は送りません。", fields: [
    ["enabled", "出典の確認で外へ通信する", "bool"], ["use_proxy", "プロキシを通す", "bool"],
    ["proxy_url", "プロキシの URL（空なら環境変数・Windows のシステムの設定）", "text", "例: http://proxy.example.co.jp:8080"],
    ["engines", "HTTP で試す検索サイトの順（duckduckgo, google, yahoo）", "list"],
    ["timeout", "待つ秒数", "number"], ["delay", "同じサイトへ続けて通信するときに空ける秒数", "number", "0.5"],
    ["max_mb", "ダウンロードする 1 ファイルの上限（MB）", "number"], ["max_sources", "1 回の点検で確かめる出典の上限", "number"],
  ], test: "web" },
  { key: "web.browser", tab: "browser", icon: "window", title: "ブラウザ（Selenium）", desc: "HTTP で届かないときに切り替えます。先に検索サイトを開いて検索し、結果から目的のページへ進みます。端末の偽装や、確認画面の自動の突破はしません。", fields: [
    ["enabled", "HTTP で届かないときにブラウザへ切り替える", "bool"],
    ["kind", "ブラウザ", "select", [["auto", "自動（Windows は Edge → Chrome）"], ["edge", "Microsoft Edge"], ["chrome", "Google Chrome"]]],
    ["engines", "先に通る検索サイトの順（google, yahoo, duckduckgo）", "list"],
    ["headless", "ブラウザの窓を出さない", "bool"], ["page_timeout", "ページを待つ秒数", "number"],
    ["driver_path", "ドライバーの場所（空なら Selenium が自動で用意）", "text"], ["binary_path", "ブラウザの実行ファイルの場所（空なら既定）", "text"],
  ] },
];
const pick = (obj, path) => path.split(".").reduce((o, k) => o[k], obj);
const SET_TABS = [["llm", "plug", "LLM の接続"], ["check", "sliders", "点検の既定"], ["web", "globe", "外部の確認"], ["browser", "window", "ブラウザ"]];

/* 設定の中のタブ。どの節も画面には置いたままにして（保存でまとめて送る）、見せる節だけを切り替える。 */
function showSet(name) {
  if (name) S.set = name;
  for (const b of document.querySelectorAll("#setTabs button")) b.setAttribute("aria-selected", String(b.dataset.tab === S.set));
  for (const sec of document.querySelectorAll("#settingsForm section")) sec.hidden = sec.dataset.tab !== S.set;
}

function renderSettings() {
  const cfg = S.state.config, form = $("settingsForm");
  const tabs = el("div", { class: "subtabs", id: "setTabs", role: "tablist", "aria-label": "設定の種類" },
    SET_TABS.map(([key, ic, text]) => el("button", { type: "button", role: "tab", "data-tab": key, onclick: () => showSet(key) },
      icon(ic), text, key === "llm" ? el("span", { class: "cnt" }) : null)));
  form.replaceChildren(tabs, llmSection(), ...SECTIONS.map((sec) => {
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
    if (sec.test === "web") {
      const url = el("input", { type: "text", id: "testUrl", placeholder: "試す URL（例: https://www.meti.go.jp/）" });
      const q = el("input", { type: "text", id: "testQuery", placeholder: "試す検索語（例: ものづくり白書）" });
      acts.push(el("label", { class: "fld grow" }, "URL", url), el("label", { class: "fld grow" }, "検索語", q),
        el("button", { type: "button", class: "ghost", onclick: guard(async () => {
          await saveSettings(true); out.hidden = false; out.textContent = "試しています…（ブラウザに切り替わると時間がかかります）";
          const r = await api("test/web", { json: { url: url.value, query: q.value } });
          const lines = [];
          if (r.search) lines.push("検索: " + (r.search.ok ? `${r.search.results.length} 件` : "できません") + "\n  道: " + way(r.search.tried) + r.search.results.slice(0, 3).map((x) => `\n  ・${x.title} ${x.url}`).join(""));
          if (r.fetch) lines.push(`ページ: ${r.fetch.ok ? "読めました" : "読めません"}（${r.fetch.status}）${r.fetch.note ? " " + r.fetch.note : ""}\n  道: ${way(r.fetch.tried)}` + (r.fetch.ok ? `\n  題名: ${r.fetch.title}（${r.fetch.chars.toLocaleString()} 字）\n  冒頭: ${r.fetch.head}` : ""));
          out.textContent = lines.join("\n") || "URL か検索語を入れてください";
        }) }, icon("zap"), "通信を試す"));
    }
    return el("section", { "data-tab": sec.tab }, el("h2", {}, icon(sec.icon), sec.title), el("p", { class: "desc", text: sec.desc }), grid,
      acts.length ? el("div", { class: "acts" }, acts) : null, out);
  }), el("div", { class: "saveBar" }, el("button", { type: "submit", class: "primary" }, icon("save"), "保存する"),
    el("span", { class: "hint", text: `PDF: ${S.state.caps.pdf ? "読めます" : "pypdf が要ります（pip install pypdf）"}・Selenium: ${S.state.caps.selenium ? "入っています" : "入っていません（pip install selenium）"}・Claude の SDK: ${S.state.caps.anthropic ? "入っています" : "入っていません（pip install anthropic）"}` })));
  syncPrimary();
  $("f_llm_primary").value = cfg.llm.primary;
  showSet();
}

async function saveSettings(quiet = false) {
  const patch = { llm: { primary: $("f_llm_primary").value, profiles: [...document.querySelectorAll(".conn")].map((c) => {
    const x = { id: c.dataset.id };
    for (const [name, , type] of PROFILE) {
      const e = c.querySelector(`[data-f="${name}"]`);
      x[name] = type === "bool" ? e.checked : type === "number" ? Number(e.value) : e.value.trim();
    }
    return x;
  }) } };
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
  await reloadPlan();
  if (!quiet) { renderSettings(); toast("保存しました"); }
}

/* ------------------------------------------------------------ 操作 */

function wire() {
  $("tabCheck").onclick = () => showTab("Check");
  $("tabSettings").onclick = () => showTab("Settings");
  $("llmPill").onclick = () => showTab("Settings", "llm");
  $("btnPick").onclick = () => $("file").click();
  $("stepSetup").onclick = () => showStep("setup");
  $("stepResult").onclick = () => showStep("result");
  $("subFind").onclick = () => showSub("find");
  $("subNotes").onclick = () => showSub("notes");
  for (const [id, d] of [["repMinus", -1], ["repPlus", 1]]) $(id).onclick = () => {
    $("repeats").value = Math.min(15, Math.max(1, (Number($("repeats").value) || 1) + d)); syncRunBar();
  };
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
  $("btnSample").onclick = $("btnSample2").onclick = guard(async () => {
    const { meta } = await api("sample", { json: {} }); await loadState(); await openDoc(meta.id);
    toast("サンプル（架空の報告書）を読み込みました。［点検する］で始めます");
  });
  $("btnDelete").onclick = guard(async () => {
    if (!confirm(`「${S.doc.meta.name}」と点検の結果を消します。よろしいですか？`)) return;
    await api("docs/" + S.docId, { method: "DELETE" }); S.docId = null; S.doc = null; await loadState(); renderDoc();
  });
  $("docSens").addEventListener("change", guard(async (e) => {       // 区分が変わると、使える接続も変わる
    if (e.target.value === "public" && !askPublic(S.doc.meta.name, S.doc.meta.marked)) return syncSens();
    await api(`docs/${S.docId}/meta`, { json: { sensitivity: e.target.value } });
    await loadState(); await reloadPlan();
  }));
  $("btnRun").onclick = guard(async () => {
    const depth = document.querySelector('input[name="depth"]:checked')?.value || "standard";
    const { run } = await api(`docs/${S.docId}/run`, { json: { depth, repeats: Number($("repeats").value) || 1, repeat_scope: $("scope").value,
      use_alt: $("useAlt").checked, web: $("useWeb").checked, main: $("mainModel").value } });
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

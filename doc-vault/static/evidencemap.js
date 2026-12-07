/* EvidenceMap — 相談の回答の根拠マップ（依存なしの SVG）
 *
 * 回答の記録（meta.sources の採用根拠 why と経路 trace、回答の本文の [S1] などの印）から、
 *   総合: 質問 → 探し方（全文・埋め込み・GraphRAG・DecisionRAG…）→ 根拠の文書 → 回答の文 の流れ図
 *   個々: 根拠の文書を真ん中に、左に見つけた道（質問の手がかり → 探し方）、右に使った箇所と回答の文
 * を描き、play() で光の粒が線を 1 本ずつたどるアニメーションを見せる。
 *
 *   const model = EvidenceMap.model(message, questionText);
 *   const view = new EvidenceMap.View({ svg, steps, note, speed: () => 1, onSentences: (ids) => {}, onPick: (ref) => {} });
 *   view.show(model, "all" | "S1"); view.play(); view.stop(); view.reset(); view.showStep(i); view.focusSentence(id);
 */
"use strict";

(function (global) {
  const COLORS = ["#5aa2ff", "#34d399", "#f59e0b", "#f472b6", "#22d3ee", "#a3e635", "#fb7185", "#c084fc",
    "#fbbf24", "#60a5fa", "#4ade80", "#e879f9"];
  const OFF = "#55607a", ROUTE = "#a78bfa";
  const FONT = '"Noto Sans JP","Hiragino Sans","Yu Gothic UI","Meiryo",system-ui,sans-serif';
  const ORDER = ["dec", "bm25", "vec", "hybrid", "graph", "lazy", "summary", "community", "multi", "spread", "other"];
  const PAD = 10;

  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const cv = typeof document !== "undefined" ? document.createElement("canvas").getContext("2d") : null;
  function tw(t, size, bold) {
    if (!cv) return String(t).length * size;
    cv.font = `${bold ? 700 : 400} ${size}px ${FONT}`;
    return cv.measureText(t).width;
  }
  function wrap(text, size, bold, maxW, maxLines = 99) {
    const out = [];
    let cur = "";
    for (const ch of String(text)) {
      if (cur && tw(cur + ch, size, bold) > maxW) { out.push(cur); cur = ch === " " ? "" : ch; } else cur += ch;
    }
    if (cur) out.push(cur);
    if (out.length > maxLines) { out.length = maxLines; out[maxLines - 1] = out[maxLines - 1].replace(/.$/, "…"); out.cut = true; }
    return out;
  }
  const short = (t, n) => { const s = String(t || ""); return s.length > n ? s.slice(0, n - 1) + "…" : s; };

  /* ---------- 回答の記録 → 図のデータ ---------- */

  function routeOf(name) {
    const n = String(name || "");
    if (/^DecisionRAG/.test(n)) return { key: "dec", label: "DecisionRAG", how: "階層をたどる" };
    if (/^BM25/.test(n)) return { key: "bm25", label: "全文（BM25）", how: "語の一致" };
    if (/^埋め込み/.test(n)) return { key: "vec", label: "埋め込み", how: "意味の近さ" };
    if (/^ハイブリッド/.test(n)) return { key: "hybrid", label: "全文＋埋め込み", how: "語の一致と意味の近さ" };
    if (/^GraphRAG/.test(n)) return { key: "graph", label: "GraphRAG", how: "関係をたどる" };
    if (/^LazyGraphRAG/.test(n)) return { key: "lazy", label: "LazyGraphRAG", how: "テーマを調べ LLM が関連を確認" };
    if (/^要約/.test(n)) return { key: "summary", label: "文書要約", how: "要約との語の一致" };
    if (/^コミュニティ/.test(n)) return { key: "community", label: "コミュニティ要約", how: "テーマの要約" };
    const multi = n.match(/^マルチクエリ「(.*)」/);
    if (multi) return { key: "multi", label: "マルチクエリ", how: `対象「${multi[1]}」` };
    if (/^文書全体/.test(n)) return { key: "spread", label: "文書全体から", how: "均等に取った箇所" };
    return { key: "other", label: short(n.replace(/（.*$/, ""), 14) || "その他", how: "" };
  }

  function viaOf(route, trace, how) {
    const t = trace || {};
    if (route === "bm25" || route === "summary" || route === "hybrid") {
      return (t.terms || []).length ? [t.terms.slice(0, 3).join("・")] : [];
    }
    if (route === "vec") return ["質問の意味"];
    if (route === "graph") {
      const p = (t.graph && t.graph.path) || [];
      if (p.length) return p.length > 3 ? [p[0], "…", p[p.length - 1]] : p;
      return t.graph && (t.graph.entities || []).length ? [t.graph.entities[0]] : [];
    }
    if (route === "dec") {
      const trail = (t.decision || []).map((x) => (x.kind === "doc" ? "文書" : x.kind === "chunk" ? "段落" : short(x.title, 12))
        + (x.p != null ? ` ${Number(x.p).toFixed(2)}` : ""));
      return trail.slice(-3);
    }
    if (route === "lazy") return t.lazy && t.lazy.theme ? [short(t.lazy.theme, 24)] : [];
    if (route === "multi") return [how.replace(/^対象/, "")];
    return [];
  }

  function signalsOf(s) {
    const sig = ((s.why || {}).signals || []);
    const hasSub = sig.some((x) => x.sub);
    const list = hasSub ? sig.filter((x) => x.sub || !/^ハイブリッド/.test(x.name)) : sig;
    const best = new Map();
    for (const x of list) {
      const r = routeOf(x.name);
      const cur = best.get(r.key);
      if (!cur || (x.rank || 99) < cur.rank) {
        best.set(r.key, { route: r.key, label: r.label, how: r.how, rank: x.rank || 0, score: x.score,
          via: viaOf(r.key, s.trace, r.how) });
      }
    }
    return [...best.values()].sort((a, b) => ORDER.indexOf(a.route) - ORDER.indexOf(b.route));
  }

  function sentencesOf(content) {
    const text = String(content || "").replace(/```[\s\S]*?```/g, " ")
      .replace(/^\s*(#{1,6}|[-*+]|\d+[.)]|>)\s*/gm, "").replace(/\*\*|__|`/g, "").replace(/\|/g, " ");
    const out = [];
    const re = /[^。！？!?\n]+(?:[。！？!?]+)?(?:\s*\[(?:S|D|C)\d+\])*/g;
    for (const m of text.matchAll(re)) {
      const seg = m[0];
      const refs = [...new Set([...seg.matchAll(/\[((?:S|D|C)\d+)\]/g)].map((x) => x[1]))];
      const clean = seg.replace(/\s*\[(?:S|D|C)\d+\]\s*/g, "").trim();
      if (!clean) {
        if (refs.length && out.length) out[out.length - 1].refs = [...new Set([...out[out.length - 1].refs, ...refs])];
        continue;
      }
      out.push({ id: `t${out.length + 1}`, n: out.length + 1, text: clean, refs });
    }
    return out;
  }

  function model(message, question) {
    const meta = (message && message.meta) || {};
    const sentences = sentencesOf(message && message.content);
    const cited = new Set(sentences.flatMap((t) => t.refs));
    const sources = (meta.sources || []).map((s, i) => {
      const w = s.why || {};
      const signals = signalsOf(s);
      return {
        ref: s.ref, color: COLORS[i % COLORS.length], kind: s.kind || "chunk",
        title: s.doc_title || s.title || s.ref,
        folder: s.kind === "community" ? "コミュニティ要約" : (s.folder || "（フォルダなし）"),
        loc: s.locator || "", snippet: s.snippet || "",
        used: s.used !== false && cited.has(s.ref),
        fused: w.fused_rank || null, rrf: w.fused || null, position: w.position || i + 1,
        signals, traced: signals.length > 0,
      };
    });
    const rank = (s) => s.fused || 1000 + s.position;
    const used = sources.filter((s) => s.used).sort((a, b) => rank(a) - rank(b));
    const unused = sources.filter((s) => !s.used).sort((a, b) => rank(a) - rank(b)).slice(0, 5);
    const keys = new Set([...used, ...unused].flatMap((s) => s.signals.map((g) => g.route)));
    const routes = ORDER.filter((k) => keys.has(k)).map((k) => {
      const any = [...used, ...unused].flatMap((s) => s.signals).find((g) => g.route === k);
      return { key: k, label: any.label, how: any.how };
    });
    return { question: question || (meta.route || {}).standalone || "", sentences, sources, used, unused, routes,
      bySent: (ref) => sentences.filter((t) => t.refs.includes(ref)) };
  }

  /* ---------- 描画 ---------- */

  class View {
    constructor(o) {
      this.svg = o.svg; this.stepsEl = o.steps; this.noteEl = o.note;
      this.speed = o.speed || (() => 1);
      this.onSentences = o.onSentences || (() => {});
      this.onPick = o.onPick || (() => {});
      this.onPlayState = o.onPlayState || (() => {});
      this.raf = 0; this.timer = 0; this.playing = false;
    }

    /* 箱。文書の箱が行数の上限で「…」になったときは、正式名称（各行の全文）を full に持ち、マウスを載せると吹き出しで出す */
    node(id, x, w, items, o = {}) {
      const lines = [];
      let cut = false;
      for (const it of items) {
        const ls = wrap(it.t, it.s || 14, it.b, w - PAD * 2, it.max || 99);
        cut = cut || !!ls.cut;
        for (const l of ls) lines.push({ ...it, t: l, s: it.s || 14 });
      }
      const h = lines.reduce((a, l) => a + l.s + 7, 0) + PAD * 1.4;
      const full = cut && (o.kind === "doc" || o.kind === "off") ? items.map((it) => String(it.t)).filter(Boolean).join("\n") : "";
      this.nodes[id] = { id, x, y: 0, w, h, lines, full, ...o };
      return id;
    }

    edge(from, to, color, width, o = {}) {
      const e = { id: `em-e${this.edges.length}`, from, to, color, width, ...o };
      this.edges.push(e);
      return e.id;
    }

    /* 列の箱を上から並べる（間隔は高さに合わせて広げる） */
    stack(ids, top, H, gapMax = 70) {
      const hs = ids.map((id) => this.nodes[id].h);
      const total = hs.reduce((a, b) => a + b, 0);
      const free = H - top - 16 - total;
      const gap = ids.length > 1 ? Math.max(14, Math.min(gapMax, free / (ids.length - 1))) : 0;
      let y = top + Math.max(0, (H - top - 16 - total - gap * (ids.length - 1)) / 2);
      ids.forEach((id, i) => { this.nodes[id].y = y; y += hs[i] + gap; });
    }

    colHeight(ids, gap = 18) { return ids.reduce((a, id) => a + this.nodes[id].h, 0) + gap * Math.max(0, ids.length - 1); }

    layoutAll(m, W) {
      const top = 46;
      const X = [16, Math.round(W * 0.2), Math.round(W * 0.43), Math.round(W * 0.68)];
      const wQ = Math.min(210, X[1] - X[0] - 28), wR = Math.min(170, X[2] - X[1] - 40), wD = Math.min(270, X[3] - X[2] - 40);
      const wS = W - X[3] - 16;
      this.heads = [[X[0], "質問"], [X[1], "探し方"], [X[2], "根拠の文書（総合の順位順）"], [X[3], "回答の文"]];
      const q = this.node("q", X[0], wQ, [{ t: m.question || "（質問）", s: 14, max: 8 }], { kind: "q" });
      const routes = m.routes.map((r) => this.node(`r-${r.key}`, X[1], wR, [{ t: r.label, b: 1 }, { t: r.how, s: 13, c: "#b8c3dc" }], { kind: "route" }));
      const docs = [...m.used, ...m.unused].map((s) => this.node(`d-${s.ref}`, X[2], wD, s.used
        ? [{ t: `${s.ref}  ${s.title}`, b: 1, max: 2 }, { t: s.folder, s: 13, c: "#b8c3dc", max: 1 }]
        : [{ t: `${s.ref}  ${s.title}`, s: 13.5, c: "#8b95ad", max: 2 }, { t: "回答では引用されなかった", s: 13, c: "#7d88a3" }],
      { kind: s.used ? "doc" : "off", color: s.used ? s.color : OFF, ref: s.ref }));
      const citedSents = m.sentences.filter((t) => t.refs.some((r) => m.used.some((s) => s.ref === r)));
      const sents = citedSents.map((t) => this.node(`a-${t.id}`, X[3], wS, [{ t: `${t.n}. ${t.text}`, s: 13.5, max: 5 }], { kind: "sent", sent: t.id }));
      const H = Math.max(420, top + 30 + Math.max(this.colHeight(routes, 40), this.colHeight(docs), this.colHeight(sents, 22), this.nodes[q].h));
      this.stack([q], top, H); this.stack(routes, top, H, 110); this.stack(docs, top, H); this.stack(sents, top, H);
      const qr = Object.fromEntries(m.routes.map((r) => [r.key, this.edge(q, `r-${r.key}`, ROUTE, 2.2)]));
      this.steps = m.used.map((s) => {
        const outs = m.bySent(s.ref).filter((t) => citedSents.includes(t)).map((t) => this.edge(`d-${s.ref}`, `a-${t.id}`, s.color, 3));
        const chains = s.signals.length
          ? s.signals.map((g, k) => {
            const c = [qr[g.route], this.edge(`r-${g.route}`, `d-${s.ref}`, s.color, g.rank ? 1.2 + 4.8 / g.rank : 2)];
            return k === 0 && outs.length ? [...c, outs] : c;
          })
          : (outs.length ? [[outs]] : []);
        const ranks = s.signals.map((g) => `${g.label}${g.rank ? ` ${g.rank} 位` : ""}`).join("・") || "探し方の記録なし";
        const nums = m.bySent(s.ref).map((t) => t.n).join("・");
        return { chains, sents: m.bySent(s.ref).map((t) => t.id),
          text: `${s.ref} ${s.title}: ${ranks}${s.fused ? ` → 総合 ${s.fused} 位` : ""}${nums ? ` → 回答の ${nums} 文目` : ""}` };
      });
      for (const s of m.unused) for (const g of s.signals) this.edge(`r-${g.route}`, `d-${s.ref}`, OFF, 1.4, { dash: true });
      this.steps.push({ chains: [], all: true, sents: citedSents.map((t) => t.id),
        text: `使った根拠 ${m.used.length} 件から回答の ${citedSents.length} 文ができた`
          + (m.unused.length ? `（引用されなかった候補 ${m.unused.length} 件は点線）` : "") });
      this.note = citedSents.length
        ? "線の太さは各検索での順位（上位ほど太い）。点線は回答に渡したが引用されなかった資料。文書を押すとその根拠の「個々」、回答の文を押すとその文の根拠だけを光らせる。番号の行を押すとその線だけを見られる。"
        : "回答の本文に出典の印（S1 など）が無いため、回答の文へはつなげていません。";
      return { W, H };
    }

    layoutOne(m, s, W0) {
      const sigs = s.signals;
      const maxVia = Math.min(3, Math.max(0, ...sigs.map((g) => g.via.length)));
      const top = 46, viaW = 124, viaGap = 28, wR = 152, wD = 224, wP = 240;
      const routeX = 16 + maxVia * (viaW + viaGap), docX = (sigs.length ? routeX + wR + 40 : 16), px = docX + wD + 40, sx = px + wP + 36;
      const W = Math.max(W0, sx + 190);
      const wS = W - sx - 16;
      this.heads = [...(maxVia ? [[16, "質問の手がかり"]] : []), ...(sigs.length ? [[routeX, "探し方（順位・スコア）"]] : []),
        [docX, "根拠の文書"], [px, "使った箇所"], [sx, "回答の文"]];
      const doc = this.node(`d-${s.ref}`, docX, wD, [{ t: `${s.ref}  ${s.title}`, b: 1, max: 3 }, { t: s.folder, s: 13, c: "#b8c3dc", max: 2 },
        ...(s.fused ? [{ t: `総合 ${s.fused} 位${s.rrf ? `・RRF ${Number(s.rrf).toFixed(4)}` : ""}`, s: 13, b: 1, c: s.color }] : [])],
      { kind: "doc", color: s.color });
      const rows = sigs.map((g, i) => {
        const r = this.node(`r-${i}`, routeX, wR, [{ t: g.label, b: 1 }, { t: `${g.rank ? `${g.rank} 位` : ""}${g.score != null && g.score !== "" ? `・${fmt(g.score)}` : ""}`.replace(/^・/, "") || g.how, s: 13, c: "#b8c3dc" }], { kind: "route" });
        const vias = g.via.slice(-maxVia).map((v, j, arr) => this.node(`v-${i}-${j}`, 16 + (maxVia - arr.length + j) * (viaW + viaGap), viaW,
          [{ t: v, s: 13.5, max: 3 }], { kind: "via", color: s.color }));
        return { r, vias, g };
      });
      const rowH = rows.map((row) => Math.max(...[row.r, ...row.vias].map((id) => this.nodes[id].h)));
      const pass = this.node("p", px, wP, [{ t: s.loc || "（箇所）", b: 1, c: "#ffffff", max: 2 }, { t: s.snippet, s: 13.5, c: "#c8d1e6", max: 7 }], { kind: "passage", color: s.color });
      const sents = m.bySent(s.ref);
      const sentIds = sents.map((t) => this.node(`a-${t.id}`, sx, wS, [{ t: `${t.n}. ${t.text}`, s: 13.5, max: 6 }], { kind: "sent", sent: t.id }));
      const none = sentIds.length ? null : this.node("a-none", sx, wS, [{ t: "回答では引用されなかった（回答に渡した資料の 1 つ）", s: 13.5, c: "#9aa6c4" }], { kind: "sent" });
      const H = Math.max(420, top + 30 + Math.max(rowH.reduce((a, b) => a + b, 0) + 34 * Math.max(0, rows.length - 1),
        this.nodes[doc].h, this.nodes[pass].h, this.colHeight(sentIds.length ? sentIds : [none], 24)));
      // 行（見つけた道）を並べ、行の中の箱は行の真ん中にそろえる
      const totalRows = rowH.reduce((a, b) => a + b, 0);
      const gap = rows.length > 1 ? Math.max(20, Math.min(90, (H - top - 16 - totalRows) / (rows.length - 1))) : 0;
      let y = top + Math.max(0, (H - top - 16 - totalRows - gap * (rows.length - 1)) / 2);
      rows.forEach((row, i) => {
        const cy = y + rowH[i] / 2;
        for (const id of [row.r, ...row.vias]) this.nodes[id].y = cy - this.nodes[id].h / 2;
        y += rowH[i] + gap;
      });
      this.stack([doc], top, H); this.stack([pass], top, H); this.stack(sentIds.length ? sentIds : [none], top, H);
      this.steps = rows.map((row, i) => {
        const g = row.g;
        const chain = [];
        for (let j = 1; j < row.vias.length; j++) chain.push(this.edge(row.vias[j - 1], row.vias[j], s.color, 2.4));
        if (row.vias.length) chain.push(this.edge(row.vias[row.vias.length - 1], row.r, s.color, 2.4));
        chain.push(this.edge(row.r, doc, s.color, g.rank ? 1.2 + 4.8 / g.rank : 2));
        const v = g.via;
        const text = {
          bm25: v.length ? `質問の「${v[0]}」が本文と一致し、全文検索で ${g.rank} 位` : `全文検索で ${g.rank} 位`,
          vec: `質問と意味が近く、埋め込みで ${g.rank} 位（類似度 ${fmt(g.score)}）`,
          hybrid: `全文＋埋め込みで ${g.rank} 位`,
          graph: v.length > 1 ? `GraphRAG: 質問の「${v[0]}」から関係をたどって「${v[v.length - 1]}」→ この文書（${g.rank} 位）`
            : v.length ? `GraphRAG: 質問の「${v[0]}」がこの段落に出てくる（${g.rank} 位）` : `GraphRAG で ${g.rank} 位`,
          dec: v.length ? `DecisionRAG: ${v.join(" → ")} と 1 段ずつ判定してたどった（${g.rank} 位）` : `DecisionRAG で ${g.rank} 位`,
          summary: v.length ? `質問の「${v[0]}」が文書の要約と一致（${g.rank} 位）` : `文書要約で ${g.rank} 位`,
          community: `テーマの要約で ${g.rank} 位`,
          lazy: v.length ? `LazyGraphRAG: テーマ「${v[0]}」の段落を LLM が読み、質問に役立つと判定（${g.rank} 位）`
            : `LazyGraphRAG で ${g.rank} 位`,
        }[g.route] || `${g.label}${g.how ? `（${g.how}）` : ""}で ${g.rank} 位`;
        return { chains: [chain], text };
      });
      const outs = (sentIds.length ? sentIds : [none]).map((id) => this.edge("p", id, sentIds.length ? s.color : OFF, 3, sentIds.length ? {} : { dash: true }));
      this.steps.push({ chains: [[this.edge(doc, "p", s.color, 3), outs]], sents: sents.map((t) => t.id),
        text: (sigs.length > 1 ? `${sigs.length} つの探し方を合わせて${s.fused ? `総合 ${s.fused} 位` : "採用"}。` : "")
          + `使った箇所「${short(s.loc, 30) || "（箇所）"}」` + (sents.length ? `が回答の ${sents.map((t) => t.n).join("・")} 文目の根拠` : "（回答では引用されなかった）") });
      this.note = sigs.length
        ? "左が見つけた道（質問の手がかり → 探し方）、右が使った箇所と回答の文。線の太さは各検索での順位。番号の行を押すとその線だけを見られる。"
        : "この回答には探し方の記録がありません（以前の回答）。文書から回答の文へのつながりだけを描いています。";
      return { W, H };
    }

    show(m, view) {
      this.stop();
      this.model = m; this.view = view;
      this.nodes = {}; this.edges = []; this.steps = []; this.heads = [];
      const cw = Math.max(900, Math.round(this.svg.parentNode.clientWidth || 900));
      const src = view === "all" ? null : m.sources.find((s) => s.ref === view);
      const { W, H } = src ? this.layoutOne(m, src, cw) : this.layoutAll(m, cw);
      const svg = this.svg;
      svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
      svg.style.width = `${W}px`; svg.style.height = `${H}px`;
      svg.innerHTML = this.heads.map(([x, t]) => `<text x="${x}" y="26" font-size="13" font-weight="700" fill="#9aa6c4">${esc(t)}</text>`).join("")
        + `<g>${this.edges.map((e) => `<path class="em-edge" id="${e.id}" d="${this.path(e)}" stroke="${e.color}" stroke-width="${e.width}"${e.dash ? ' stroke-dasharray="5 6" opacity=".7"' : ""}/>`).join("")}</g>`
        + `<g>${Object.values(this.nodes).map((n) => this.nodeSvg(n)).join("")}</g><g class="em-dots"></g>`;
      for (const e of this.edges) e.el = svg.querySelector(`#${e.id}`);
      this.dots = svg.querySelector(".em-dots");
      svg.querySelectorAll(".em-node").forEach((g) => g.addEventListener("click", () => {
        const n = this.nodes[g.dataset.id];
        if ((n.kind === "doc" || n.kind === "off") && this.view === "all") this.onPick(n.ref);
        else if (n.kind === "sent" && n.sent) this.focusSentence(n.sent);
      }));
      if (this.stepsEl) {
        this.stepsEl.innerHTML = this.steps.map((st, i) => `<li tabindex="0" data-i="${i}">${esc(st.text)}</li>`).join("");
        this.stepsEl.querySelectorAll("li").forEach((li) => {
          const go = () => this.showStep(Number(li.dataset.i));
          li.addEventListener("click", go);
          li.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); } });
        });
      }
      if (this.noteEl) this.noteEl.textContent = this.note || "";
      this.onSentences([]);
    }

    path(e) {
      const a = this.nodes[e.from], b = this.nodes[e.to];
      const x1 = a.x + a.w, y1 = a.y + a.h / 2, x2 = b.x, y2 = b.y + b.h / 2, dx = Math.max(24, (x2 - x1) * 0.55);
      return `M${x1},${y1} C${x1 + dx},${y1} ${x2 - dx},${y2} ${x2},${y2}`;
    }

    nodeSvg(n) {
      const look = { q: ["#22304d", "#7c8db5", 1.4], route: ["#1f1a36", ROUTE, 1.6], doc: ["#1d2742", n.color, 2.6], off: ["#141a28", OFF, 1.2],
        via: ["#1a2235", n.color, 1.2], passage: ["#1a2235", n.color, 1.6], sent: ["#1a2235", "#3a4a70", 1.2] }[n.kind];
      let y = n.y + PAD * 0.7, t = "";
      for (const l of n.lines) {
        y += l.s + 7;
        t += `<text x="${n.x + PAD}" y="${y - 6}" font-size="${l.s}" font-weight="${l.b ? 700 : 400}" fill="${l.c || "#e6ecf7"}">${esc(l.t)}</text>`;
      }
      const click = n.kind === "doc" || n.kind === "off" || (n.kind === "sent" && n.sent);
      return `<g class="em-node${click ? " em-click" : ""}" id="${n.id === "p" ? "em-n-p" : `em-n-${esc(n.id)}`}" data-id="${esc(n.id)}"${n.full ? ` data-full="${esc(n.full)}"` : ""}>`
        + `<rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="10" fill="${look[0]}" stroke="${look[1]}" stroke-width="${look[2]}"${n.kind === "off" ? ' stroke-dasharray="4 4"' : ""}/>${t}</g>`;
    }

    nodeEl(id) { return this.svg.querySelector(`[data-id="${CSS.escape(id)}"]`); }
    edgeById(id) { return this.edges.find((e) => e.id === id); }

    litOnly(edgeIds) {
      const es = new Set(edgeIds), ns = new Set();
      for (const id of es) { const e = this.edgeById(id); ns.add(e.from); ns.add(e.to); }
      for (const e of this.edges) e.el.classList.toggle("em-dim", !es.has(e.id));
      this.svg.querySelectorAll(".em-node").forEach((g) => g.classList.toggle("em-dim", !ns.has(g.dataset.id)));
    }

    clearDash() { for (const e of this.edges) { e.el.style.strokeDasharray = ""; e.el.style.strokeDashoffset = ""; } }

    nowStep(i) { if (this.stepsEl) this.stepsEl.querySelectorAll("li").forEach((li, j) => li.classList.toggle("now", j === i)); }

    reset() {
      this.stop();
      this.clearDash();
      for (const e of this.edges) e.el.classList.remove("em-dim");
      this.svg.querySelectorAll(".em-node").forEach((g) => g.classList.remove("em-dim"));
      this.nowStep(-1);
      this.onSentences([]);
    }

    showStep(i) {
      this.stop();
      const st = this.steps[i];
      if (!st) return;
      if (st.all) { this.reset(); } else this.litOnly(st.chains.flatMap((c) => c.flatMap((x) => (Array.isArray(x) ? x : [x]))));
      this.nowStep(i);
      this.onSentences(st.sents || []);
    }

    focusSentence(id) {
      const m = this.model;
      const t = m.sentences.find((x) => x.id === id);
      if (!t) return;
      if (this.view !== "all") { this.show(m, "all"); }
      this.stop();
      const docIds = t.refs.map((r) => `d-${r}`);
      const routeIds = this.edges.filter((e) => docIds.includes(e.to) && !e.dash).map((e) => e.from);
      const es = this.edges.filter((e) => (e.to === `a-${id}` && docIds.includes(e.from))
        || (docIds.includes(e.to) && !e.dash) || (e.from === "q" && routeIds.includes(e.to)));
      this.litOnly(es.map((e) => e.id));
      this.nowStep(-1);
      this.onSentences([id]);
    }

    stop() {
      cancelAnimationFrame(this.raf); clearTimeout(this.timer);
      if (this.playing) { this.playing = false; this.onPlayState(false); }
      if (this.dots) this.dots.innerHTML = "";
    }

    play() {
      if (this.playing) { this.reset(); return; }
      if (typeof matchMedia !== "undefined" && matchMedia("(prefers-reduced-motion: reduce)").matches) {
        let i = 0;                                       // 動きを減らす設定: 段ごとに切り替える
        const next = () => { this.showStep(i); if (++i < this.steps.length) this.timer = setTimeout(next, 1600); };
        next();
        return;
      }
      this.stop();
      this.playing = true;
      this.onPlayState(true);
      const sp = Number(this.speed()) || 1, ED = 560 * sp, PAUSE = 450 * sp;
      let t = 0;
      const tl = this.steps.map((st, i) => {
        const len = Math.max(1, ...st.chains.map((c) => c.length));
        const seg = { i, start: t, st };
        t += (st.all ? 1 : len) * ED + PAUSE + (st.all ? 600 * sp : 0);
        return seg;
      });
      const total = t;
      for (const e of this.edges) {
        e.len = e.el.getTotalLength();
        e.el.style.strokeDasharray = `${e.len} ${e.len}`;
        e.el.style.strokeDashoffset = e.len;
        e.el.classList.remove("em-dim");
        e.done = false;
      }
      this.svg.querySelectorAll(".em-node").forEach((g) => g.classList.add("em-dim"));
      const reached = new Set();
      const t0 = performance.now();
      let cur = -1;
      const frame = (now) => {
        const tt = now - t0;
        let dots = "";
        for (const seg of tl) {
          if (tt < seg.start) break;
          if (cur < seg.i) {
            cur = seg.i;
            this.nowStep(seg.i);
            if (seg.st.all) {
              this.clearDash();
              for (const e of this.edges) e.el.classList.remove("em-dim");
              this.svg.querySelectorAll(".em-node").forEach((g) => g.classList.remove("em-dim"));
              this.onSentences(seg.st.sents);
            }
          }
          seg.st.chains.forEach((chain) => chain.forEach((part, k) => {
            for (const id of Array.isArray(part) ? part : [part]) {
              const e = this.edgeById(id);
              const p = Math.min(1, Math.max(0, (tt - seg.start - k * ED) / ED));
              if (p <= 0) continue;
              this.nodeEl(e.from).classList.remove("em-dim");
              if (!e.done) e.el.style.strokeDashoffset = e.len * (1 - p);
              if (p >= 1) {
                e.done = true;
                this.nodeEl(e.to).classList.remove("em-dim");
                const n = this.nodes[e.to];
                if (n.kind === "sent" && n.sent && !reached.has(n.sent)) { reached.add(n.sent); this.onSentences([...reached]); }
              } else {
                const pt = e.el.getPointAtLength(e.len * p);
                dots += `<circle cx="${pt.x}" cy="${pt.y}" r="10" fill="${e.color}" opacity=".3"/><circle cx="${pt.x}" cy="${pt.y}" r="4.5" fill="#fff"/>`;
              }
            }
          }));
        }
        this.dots.innerHTML = dots;
        if (tt < total) { this.raf = requestAnimationFrame(frame); return; }
        this.stop();
        this.clearDash();
        for (const e of this.edges) e.el.classList.remove("em-dim");
        this.svg.querySelectorAll(".em-node").forEach((g) => g.classList.remove("em-dim"));
        this.nowStep(-1);
        const last = this.steps[this.steps.length - 1];
        this.onSentences(last ? last.sents || [] : []);
      };
      this.raf = requestAnimationFrame(frame);
    }
  }

  function fmt(v) {
    const n = Number(v);
    if (!Number.isFinite(n)) return String(v ?? "");
    return Math.abs(n) >= 10 ? n.toFixed(1) : Math.abs(n) >= 1 ? n.toFixed(2) : n.toFixed(3);
  }

  global.EvidenceMap = { model, View, sentencesOf, signalsOf, COLORS };
})(typeof window !== "undefined" ? window : globalThis);

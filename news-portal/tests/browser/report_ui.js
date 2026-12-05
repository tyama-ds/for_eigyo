// レポート機能の画面のテスト（Phase 10）。Playwright（Chromium）で、テスト用のサーバー（tests/serve.py: 一時フォルダの
// アプリ＋模擬の生成AI）を相手に動かす。実際のデータ・生成AI・ネットワークは使わない。
//
//   node tests/browser/report_ui.js            （news-portal/ で実行。Playwright が要る: npm i playwright && npx playwright install chromium）
//
// 確かめること: ポータルのダイアログと別タブ（/research）で、自由レポート（依頼文 → 構成の提案 → 作成）・自分のテンプレート・
// 読み手と長さ・根拠の確認（要確認の印・根拠の文の小窓）・見出し単位の書き直し・版（見る・戻す）・手での編集、
// 狭い画面（375px）ではみ出さないこと、コンソールにエラーが出ないこと。
const { chromium } = require("playwright");
const { spawn } = require("child_process");
const path = require("path");

const ROOT = path.resolve(__dirname, "..", "..");
const PY = process.env.PYTHON || (process.platform === "win32" ? "python" : "python3");
let pass = 0; const fails = [];
function check(name, ok, detail) {
  if (ok) { pass++; console.log("PASS " + name); }
  else { fails.push(name); console.log("FAIL " + name + (detail !== undefined ? " — " + String(detail).slice(0, 300) : "")); }
}

function startServer() {
  return new Promise((resolve, reject) => {
    const srv = spawn(PY, [path.join(ROOT, "tests", "serve.py")], { cwd: ROOT, stdio: ["pipe", "pipe", "inherit"] });
    let buf = "";
    const timer = setTimeout(() => reject(new Error("テスト用のサーバーが起動しませんでした")), 30000);
    srv.stdout.on("data", (d) => { buf += String(d); const m = buf.match(/READY (\S+)/); if (m) { clearTimeout(timer); resolve({ srv, url: m[1] }); } });
    srv.on("exit", (code) => { clearTimeout(timer); reject(new Error("テスト用のサーバーが終了しました: " + code)); });
  });
}

async function newPage(browser, viewport, errs) {
  const pg = await browser.newPage({ viewport });
  pg.on("console", (m) => { if (m.type() === "error") errs.push(m.text()); });
  pg.on("pageerror", (e) => errs.push("pageerror: " + e.message));
  pg.on("dialog", (d) => d.accept());
  return pg;
}
const metaHas = (pg, re) => pg.waitForFunction((src) => new RegExp(src).test((document.querySelector("#rsLog .rpt .rpt__meta") || {}).textContent || ""), re.source, { timeout: 20000 });
const noOverflow = (pg) => pg.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
async function searchAndSelectAll(pg) {
  await pg.waitForSelector("#rsQ");
  await pg.fill("#rsQ", "");
  await pg.evaluate(() => researchSearch());
  await pg.waitForFunction(() => RS.results.length >= 8, null, { timeout: 15000 });
  await pg.evaluate(() => { RS.sel = new Set(RS.results.map((a) => a.id)); renderRsList(); });
}

(async () => {
  const { srv, url } = await startServer();
  const browser = await chromium.launch();
  const errs = [];
  try {
    // ---------------------------------------------------------------- ポータルのダイアログ（1440×900）
    let pg = await newPage(browser, { width: 1440, height: 900 }, errs);
    await pg.goto(url + "/");
    await pg.click("#researchBtn");
    await searchAndSelectAll(pg);
    await pg.evaluate(() => { RS.sel = new Set(RS.results.filter((a) => a.category === "鉄鋼").map((a) => a.id)); renderRsList(); });   // 鉄鋼の4件で作る
    await pg.evaluate(() => toggleReportForm(true));
    check("形式の一覧に新しい形式と自由レポートがある", await pg.evaluate(() => ["digest", "issues", "tech", "free"].every((v) => [...document.querySelector("#rsRT").options].some((o) => o.value === v))));
    check("自由レポートの欄は、選ぶまで出ない", await pg.isHidden("#rsFree"));
    // 「## 見出し」の判定がサーバー（_h2_head）と同じ（同じ表を tests/test_units.py でも確かめる）
    const h2 = JSON.parse(require("fs").readFileSync(path.join(ROOT, "tests", "h2_cases.json"), "utf-8"));
    const h2bad = await pg.evaluate((cases) => cases.filter(([line, want]) => mdH2Head(line) !== want).map(([line]) => line.slice(0, 20)), h2);
    check("見出しの判定がサーバーと同じ（" + h2.length + " 例）", h2bad.length === 0, JSON.stringify(h2bad));

    // 自由レポート: 依頼文だけで「開始」→ 構成を作って確かめてもらう（作り始めない）
    await pg.selectOption("#rsRT", "free");
    check("自由レポートを選ぶと欄が出る", await pg.isVisible("#rsFree"));
    await pg.fill("#rsFreeReq", "競合3社の設備投資を会社ごとに整理し、最後に商談で使える論点を3つ");
    await pg.click("#rsRStart");
    await pg.waitForFunction(() => document.querySelector("#rsFreeSecs").value.includes("商談で使える論点"), null, { timeout: 15000 });
    check("構成が空のまま開始すると、構成を作って止まる", await pg.evaluate(() => !RS.job && document.querySelector("#rsFreeSecs").value.split("\n").length === 3));
    check("構成の名前が入る", (await pg.inputValue("#rsFreeName")) === "競合の設備投資");

    // テンプレートとして保存 → 形式の一覧に出る → 選ぶと読み手が入る
    await pg.selectOption("#rsRAud", "boss");
    await pg.click("#rsFreeSave");
    await pg.waitForFunction(() => document.querySelector("#rsRT").value.startsWith("custom:"), null, { timeout: 10000 });
    check("保存したテンプレートが形式の一覧で選ばれる", await pg.evaluate(() => document.querySelector("#rsRT").selectedOptions[0].textContent === "競合の設備投資"));
    check("自分のテンプレートには「編集」が出る", await pg.isVisible("#rsTplEditBtn"));
    await pg.selectOption("#rsRAud", "");
    await pg.selectOption("#rsRT", "overview");
    await pg.selectOption("#rsRT", { label: "競合の設備投資" });
    check("自分のテンプレートを選ぶと、保存した読み手が入る", (await pg.inputValue("#rsRAud")) === "boss");

    // 作成
    await pg.selectOption("#rsRLen", "short");
    await pg.click("#rsRStart");
    await pg.waitForSelector("#rsLog .rpt .rpt__secbtn", { timeout: 30000 });
    check("自分のテンプレートの見出しでレポートができる", await pg.evaluate(() => [...document.querySelectorAll("#rsLog .rpt h3.rpt__h")].map((h) => h.firstChild.textContent).join("|") === "各社の設備投資|投資の狙いの違い|商談で使える論点"));
    check("読み手と長さが表示される", /上長・役員向け・短め/.test(await pg.textContent("#rsLog .rpt .rpt__meta")));

    // 根拠の確認: まとめ・出典番号の小窓・Esc は小窓だけを閉じる
    await pg.click("#rsLog .rpt .rpt__evbtn");
    await pg.waitForSelector("#rsLog .rpt .rpt__ev");
    check("根拠の確認のまとめが出る", /出典つきの文 \d+/.test(await pg.textContent("#rsLog .rpt .rpt__ev")));
    await pg.click("#rsLog .rpt a.cite--ev");
    await pg.waitForSelector(".evpop .evpop__q");
    check("出典番号を押すと根拠の文が出る", (await pg.textContent(".evpop .evpop__q")).length > 4);
    check("小窓にフォーカスが入る", await pg.evaluate(() => !!document.activeElement.closest(".evpop")));
    await pg.keyboard.press("Escape");
    check("Esc は小窓だけを閉じる（ダイアログは開いたまま）", (await pg.locator(".evpop").count()) === 0 && await pg.evaluate(() => document.querySelector("#researchModal").classList.contains("show")));
    check("小窓を閉じると出典番号にフォーカスが戻る", await pg.evaluate(() => document.activeElement.classList.contains("cite")));
    await pg.click("#rsLog .rpt .rpt__evbtn");
    check("根拠の確認を閉じられる", (await pg.locator("#rsLog .rpt .rpt__ev").count()) === 0);

    // 見出し単位の書き直し（指示つき）
    const other = await pg.evaluate(() => RS.msgs.find((m) => m.role === "report").report.markdown.split("## 投資の狙いの違い")[1]);
    await pg.click("#rsLog .rpt h3[data-sec='0'] .rpt__secbtn");
    await pg.waitForSelector(".rpt__rev input[type=text]");
    check("書き直しの欄を開くと指示の欄にフォーカスが入る",
      await pg.waitForFunction(() => document.activeElement.matches(".rpt__rev input"), null, { timeout: 3000 }).then(() => true, () => false));
    await pg.fill(".rpt__rev input[type=text]", "数値を中心に");
    await pg.click(".rpt__rev button:has-text('指示どおりに書き直す')");
    await metaHas(pg, /版 2/);
    const md2 = await pg.evaluate(() => RS.msgs.find((m) => m.role === "report").report.markdown);
    check("指示がその見出しに反映される", md2.split("## 投資の狙いの違い")[0].includes("指示を反映: 数値を中心に"));
    check("ほかの見出しは変わらない", md2.split("## 投資の狙いの違い")[1] === other);
    check("書き直しの結果が知らされる", /書き直しました/.test(await pg.textContent("#rsLog .rpt .rpt__banner")));

    // 版: 見る → 戻す
    await pg.click("#rsLog .rpt .rpt__versbtn");
    await pg.waitForSelector(".rpt__vers li");
    check("版の一覧に2つ並ぶ", (await pg.locator(".rpt__vers li").count()) === 2);
    await pg.click(".rpt__vers button:has-text('見る')");
    await pg.waitForSelector(".rpt__banner:has-text('を表示中')");
    check("前の版を見ている間は、書き直し・編集ができない", (await pg.locator("#rsLog .rpt .rpt__secbtn").count()) === 0 && await pg.isDisabled("#rsLog .rpt .rpt__editbtn"));
    check("前の版の本文が出る", !(await pg.textContent("#rsLog .rpt .rpt__body")).includes("指示を反映"));
    await pg.click(".rpt__banner button:has-text('この版に戻す')");
    await metaHas(pg, /版 3（版 1 に戻す）/);
    check("戻すと新しい版になり、本文は元に戻る", !(await pg.evaluate(() => RS.msgs.find((m) => m.role === "report").report.markdown)).includes("指示を反映"));

    // 手での編集: 出典に無い番号は除く・要確認の印
    await pg.click("#rsLog .rpt .rpt__editbtn");
    await pg.waitForSelector(".rpt__edit textarea");
    const ta = pg.locator(".rpt__edit textarea");
    await ta.fill((await ta.inputValue()) + "\n\n## 追記\n- 神戸製鋼所は鋼材価格を8%引き上げる [1][999]");
    await pg.click(".rpt__edit button:has-text('保存')");
    await metaHas(pg, /版 4（手で編集）/);
    const md4 = await pg.evaluate(() => RS.msgs.find((m) => m.role === "report").report.markdown);
    check("編集を保存すると、出典に無い番号は除かれる", md4.includes("8%引き上げる [1]") && !md4.includes("[999]"));
    // 編集中は、版を見る・戻すを止める（編集中の内容を黙って消さない）
    await pg.click("#rsLog .rpt .rpt__editbtn");
    await pg.waitForSelector(".rpt__edit textarea");
    await pg.fill(".rpt__edit textarea", "書きかけ");
    if (!(await pg.locator(".rpt__vers li").count())) await pg.click("#rsLog .rpt .rpt__versbtn");   // 版の一覧（開いたままなら、そのまま）
    await pg.waitForSelector(".rpt__vers li");
    check("編集中は「見る」「この版に戻す」を押せない", await pg.evaluate(() => [...document.querySelectorAll(".rpt__vers li button")].every((b) => b.disabled)));
    check("編集中の内容は残っている", (await pg.inputValue(".rpt__edit textarea")) === "書きかけ");
    await pg.click(".rpt__edit button:has-text('取り消す')");
    await pg.waitForSelector(".rpt__edit", { state: "detached" });
    check("編集をやめると、版の操作がまた使える", await pg.evaluate(() => [...document.querySelectorAll(".rpt__vers li button")].every((b) => !b.disabled)));
    await pg.click("#rsLog .rpt .rpt__evbtn");
    await pg.waitForSelector("#rsLog .rpt .ev__chip");
    check("出典の記事に無い数値の文に「要確認」が付く", (await pg.textContent("#rsLog .rpt .ev--warn")).includes("8%引き上げる"));
    await pg.click("#rsLog .rpt .ev__chip");
    await pg.waitForSelector(".evpop li");
    check("「要確認」を押すと理由が出る", /数値「8%」が出典 \[1\] の記事に見つかりません/.test(await pg.textContent(".evpop")));
    await pg.mouse.click(5, 5);
    check("小窓の外を押すと閉じる", (await pg.locator(".evpop").count()) === 0);
    check("ダイアログ（1440）で横にはみ出さない", await noOverflow(pg));
    await pg.close();

    // ---------------------------------------------------------------- 別タブ（/research）: 保存済みレポートを開いて同じ操作
    pg = await newPage(browser, { width: 1366, height: 768 }, errs);
    await pg.goto(url + "/research");
    await searchAndSelectAll(pg);
    await pg.evaluate(async () => { const d = await api("/api/research/reports"); const x = await api("/api/research/report?id=" + d.reports[0].id); RS.msgs.push({ role: "report", report: x.report }); renderRsLog(); });
    await pg.waitForSelector("#rsLog .rpt .rpt__secbtn");
    check("別タブ: 保存済みレポートに直す・確かめるボタンがある", await pg.evaluate(() => ["rpt__evbtn", "rpt__editbtn", "rpt__versbtn"].every((c) => document.querySelector("#rsLog .rpt ." + c))));
    check("別タブ: 版の数がボタンに出る", /版（4）/.test(await pg.textContent("#rsLog .rpt .rpt__versbtn")));
    // 選択中の記事を足して書き直す
    await pg.click("#rsLog .rpt h3[data-sec='1'] .rpt__secbtn");
    await pg.waitForSelector(".rpt__rev input[type=checkbox]");
    check("別タブ: 出典に無い選択中の記事を足せる", /出典に無い \d+ 件を足して書く/.test(await pg.textContent(".rpt__rev")));
    const nSrc = await pg.evaluate(() => RS.msgs.find((m) => m.role === "report").report.sources.length);
    await pg.check(".rpt__rev input[type=checkbox]");
    await pg.click(".rpt__rev button:has-text('読みやすく')");
    await metaHas(pg, /版 5/);
    check("別タブ: 足した記事が出典に入る", await pg.evaluate((n) => RS.msgs.find((m) => m.role === "report").report.sources.length > n, nSrc));
    check("別タブ: 書き直しの後、ジョブは残らない", await pg.evaluate(() => !RS.job || ["done", "error"].includes(RS.job.state)));
    // 形式: 保存したテンプレートが別タブにもある
    await pg.evaluate(() => toggleReportForm(true));
    check("別タブ: 保存したテンプレートが形式の一覧にある", await pg.evaluate(() => [...document.querySelector("#rsRT").options].some((o) => o.textContent === "競合の設備投資")));
    // テンプレートを編集して削除
    await pg.selectOption("#rsRT", { label: "競合の設備投資" });
    await pg.click("#rsTplEditBtn");
    check("別タブ: 「編集」で構成の欄に開く", (await pg.inputValue("#rsFreeSecs")).includes("各社の設備投資") && await pg.isVisible("#rsFreeDel"));
    await pg.click("#rsFreeDel");
    await pg.waitForFunction(() => ![...document.querySelector("#rsRT").options].some((o) => o.textContent === "競合の設備投資"), null, { timeout: 10000 });
    check("別タブ: テンプレートを削除できる", (await pg.inputValue("#rsRT")) === "overview");
    check("別タブ（1366）で横にはみ出さない", await noOverflow(pg));

    // ---------------------------------------------------------------- 狭い画面（375px）とダークテーマ
    await pg.evaluate(() => toggleReportForm(false));
    await pg.setViewportSize({ width: 375, height: 812 });
    await pg.evaluate(() => { document.documentElement.dataset.theme = "dark"; });
    await pg.evaluate(() => { const b = document.querySelector("#rsappTabAi") || [...document.querySelectorAll("button")].find((x) => x.textContent.trim() === "AI"); if (b) b.click(); });
    await pg.waitForSelector("#rsLog .rpt .rpt__editbtn", { state: "visible" });
    await pg.click("#rsLog .rpt .rpt__evbtn");
    await pg.waitForSelector("#rsLog .rpt .rpt__ev");
    await pg.click("#rsLog .rpt .rpt__versbtn");
    await pg.waitForSelector(".rpt__vers li");
    await pg.click("#rsLog .rpt .rpt__editbtn");
    await pg.waitForSelector(".rpt__edit textarea");
    check("375px: 編集・版の欄を開いても横にはみ出さない", await noOverflow(pg));
    check("375px: 編集の欄が画面の幅に収まる", await pg.evaluate(() => { const r = document.querySelector(".rpt__edit textarea").getBoundingClientRect(); return r.left >= 0 && r.right <= window.innerWidth + 1; }));
    await pg.close();

    check("コンソールにエラーが出ない", errs.length === 0, errs.join(" | "));
  } catch (e) {
    check("テストが最後まで走る", false, e.message);
  } finally {
    await browser.close();
    try { srv.stdin.write("\n"); srv.stdin.end(); } catch (e) { /* 終了済み */ }
    setTimeout(() => { try { srv.kill(); } catch (e) { /* 終了済み */ } }, 3000).unref();
  }
  console.log(`\n${pass} passed, ${fails.length} failed` + (fails.length ? ": " + fails.join(" / ") : ""));
  process.exit(fails.length ? 1 : 0);
})();

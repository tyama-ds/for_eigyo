"""Tensorium GUI のブラウザ E2E テスト（Playwright + 同梱サンプルデータ、外部ネットワーク不要）。

    python tests_e2e/test_gui_e2e.py [--shots DIR] [--headed]   # 終了コード 0=OK / 1=失敗 / 2=skip
    pytest -q tests_e2e/test_gui_e2e.py                          # Chromium 不在なら skip

確認項目:
 1. 初期表示（サンプル一覧・環境ピル）とコンソール/ページエラーがない
 2. サンプル CSV 読み込み → 行数・列カード・プレビューが表示される
 3. タスク設定 → 分割件数と目的変数の分布チャートが出る
 3.5 データ拡張 → 内蔵生成で 100 行の合成データを作り、均衡度と表が出る
 4. モデル選択 → ファミリー / ハイパーパラメータフォームが描画される
 5. 学習（torch があれば scratch を短時間、無ければベースライン）→ 完了ステータス
 6. 評価 → 指標タイルと混同行列 / 散布図
 7. 予測 → 手入力 1 件、ファイル一括（実測との比較）
 8. 履歴 → 一覧に実行が出る / 環境 → タイル表示
 9. Looped × 事前学習モデル（transformers があれば）→ ローカルの極小 BERT をループ化して学習し、
    層の構成チップ・ループ回数の曲線・予測時のループ回数指定が出る
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

FAILED: list[str] = []
LOGS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    line = f"[{'OK ' if cond else 'FAIL'}] {name} {detail}".rstrip()
    print(line)
    LOGS.append(line)
    if not cond:
        FAILED.append(name)


def _chromium_kwargs() -> dict:
    """同梱 Chromium を探す（PLAYWRIGHT_BROWSERS_PATH 配下、または既定）。"""
    base = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "")
    for pat in (f"{base}/chromium*/chrome-linux*/chrome", f"{base}/chromium*/chrome-linux*/headless_shell",
                f"{base}/chromium", "/opt/pw-browsers/chromium*/chrome-linux*/chrome"):
        for cand in sorted(glob.glob(pat), reverse=True):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return {"executable_path": cand}
    return {}


def run(shots: str | None = None, headed: bool = False, fmt: str = "png") -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("SKIP: playwright が未インストール（pip install playwright）")
        return 2

    # サーバは実運用と同じく別プロセスで起動（保存先はテスト用の一時フォルダ）
    import subprocess

    tmp = Path(tempfile.mkdtemp(prefix="tensorium-e2e-"))
    env = dict(os.environ, TENSORIUM_DATA_DIR=str(tmp / "data"), TENSORIUM_CONFIG_FILE=str(tmp / "config.json"),
               HF_HUB_OFFLINE="1", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen([sys.executable, str(ROOT / "server.py"), "--port", "0"], cwd=str(ROOT), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8")
    url = None
    deadline = time.time() + 30
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            break
        if "http://127.0.0.1:" in line:
            url = "http://" + line.split("http://", 1)[1].split()[0]
            break
    if not url:
        proc.kill()
        print("FAIL: サーバが起動しません")
        return 1
    threading.Thread(target=lambda: [None for _ in proc.stdout], daemon=True).start()   # ログを読み捨てる
    have_torch = False
    try:
        import torch  # noqa: F401
        have_torch = True
    except ImportError:
        pass
    have_tf = False
    try:
        import tokenizers  # noqa: F401
        import transformers  # noqa: F401
        have_tf = True
    except ImportError:
        pass
    errors: list[str] = []
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)

    def shot(page, name):
        if shots:
            page.screenshot(path=str(Path(shots) / f"{name}.{fmt}"), full_page=False,
                            **({"type": "jpeg", "quality": 82} if fmt == "jpg" else {}))

    try:
        with sync_playwright() as p:
            try:
                browser = p.chromium.launch(headless=not headed, **_chromium_kwargs())
            except Exception as e:  # noqa: BLE001
                print(f"SKIP: Chromium を起動できません: {e}")
                return 2
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
            ext_requests: list[str] = []
            page.on("request", lambda r: ext_requests.append(r.url) if not r.url.startswith(url) else None)

            # 1. 初期表示
            page.goto(url)
            page.wait_for_selector("#samples .sample")
            check("サンプル一覧が表示される", page.locator("#samples .sample").count() >= 2)
            page.wait_for_function("document.querySelector('#pill-env span:last-child').textContent !== '環境を確認中…'", timeout=30000)
            check("環境ピルが更新される", "確認中" not in page.locator("#pill-env").inner_text())
            shot(page, "01-data-empty")

            # 2. サンプル読み込み
            page.locator("#samples .sample[data-file='reviews_ja.csv']").click()
            page.wait_for_selector("#data-loaded:not(.hidden)")
            page.wait_for_function("document.querySelectorAll('#cols .col').length >= 6")
            check("行数タイル 600", "600" in page.locator("#ds-tiles").inner_text())
            check("列カード 6 枚", page.locator("#cols .col").count() == 6)
            check("プレビュー行", page.locator("#prev-tbl tbody tr").count() == 50)
            check("目的変数が自動選択", page.locator("#cols .col.is-target").count() == 1)
            shot(page, "02-data")

            # 3. タスク
            page.locator("[data-go='task']").first.click()
            page.wait_for_selector("#panel-task.active")
            page.wait_for_function("document.querySelector('#t-split').textContent.includes('学習')", timeout=15000)
            check("分割件数が表示される", "検証" in page.locator("#t-split").inner_text())
            check("タスクが分類", "active" in page.locator("#t-task button[data-v='classification']").get_attribute("class"))
            page.locator("#t-val").fill("20")
            page.locator("#t-val").dispatch_event("input")
            page.wait_for_function("document.querySelector('#t-val-v').textContent === '20%'")
            check("スライダー変更が反映", True)
            shot(page, "03-task")

            # 3.5 データ拡張（内蔵生成で 100 行）
            page.locator(".side-link[data-step='augment']").click()
            page.wait_for_selector("#panel-augment.active")
            page.wait_for_selector("#aug-body:not(.hidden)")
            page.wait_for_function("document.querySelectorAll('#aug-plan-tbl tbody tr').length >= 3", timeout=15000)
            check("拡張タブ: 分布タイル", page.locator("#aug-tiles-before .tile").count() == 4)
            page.locator("#aug-counts .chip[data-n='100']").click()
            page.wait_for_function("document.querySelector('#aug-plan-hint').textContent.includes('100')", timeout=15000)
            check("拡張タブ: 100 件の計画", "100" in page.locator("#aug-tiles-after").inner_text())
            # 配分方式: グループ別指定 → 入力が出て計画に反映される / 上限チェックの切替
            page.locator("#aug-mode button[data-v='custom']").click()
            page.wait_for_function("document.querySelectorAll('#aug-custom-tbl input').length === 3")
            page.locator("#aug-custom-tbl input").first.fill("50")
            page.locator("#aug-custom-tbl input").first.dispatch_event("input")
            page.wait_for_function("document.querySelector('#aug-plan-hint').textContent.includes('50')", timeout=15000)
            check("拡張タブ: グループ別指定が計画に反映", "+50" in page.locator("#aug-plan-tbl").inner_text())
            page.locator("#aug-mode button[data-v='balance']").click()
            page.wait_for_function("document.querySelector('#aug-plan-hint').textContent.includes('100')", timeout=15000)
            check("拡張タブ: 積み上げチャートが描画される", page.evaluate(
                "(() => { const c = document.querySelector('#aug-chart-after'); const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data; "
                "for (let i = 3; i < d.length; i += 4) if (d[i] > 0) return true; return false; })()"))
            page.locator("#llm-provider").select_option("builtin")
            page.wait_for_function("document.querySelector('#aug-plan-hint').textContent.includes('内蔵生成')", timeout=15000)
            page.locator("#aug-start").click()
            page.wait_for_function("['完了','失敗','中止'].some(s => document.querySelector('#ag-status').textContent.includes(s))", timeout=120000)
            check("拡張タブ: 生成完了", "完了" in page.locator("#ag-status").inner_text(), page.locator("#ag-error").inner_text())
            page.wait_for_selector("#aug-result:not(.hidden)")
            n_syn = page.locator("#aug-res-tbl tbody tr").count()
            check("拡張タブ: 合成行の表", n_syn >= 50, str(n_syn))
            check("拡張タブ: 均衡度の表示", "→" in page.locator("#aug-res-tiles").inner_text())
            check("サイドバーに合成件数バッジ", "+" in page.locator("#aug-badge").inner_text())
            # 学習への取り込みトグル OFF → ON
            page.locator("#aug-enabled").uncheck()
            page.wait_for_function("fetch('/api/status').then(r => r.json()).then(s => s.augment && s.augment.enabled === false)", timeout=15000)
            page.locator("#aug-enabled").check()
            page.wait_for_function("fetch('/api/status').then(r => r.json()).then(s => s.augment && s.augment.enabled === true)", timeout=15000)
            check("拡張タブ: 取り込みトグルが反映", True)
            shot(page, "03b-augment")

            # 4. モデル
            page.locator("#aug-result [data-go='model']").click()
            page.wait_for_selector("#panel-model.active")
            page.wait_for_selector("#fams .fam")
            check("ファミリーカード 7 枚", page.locator("#fams .fam").count() == 7)
            fam = "scratch" if have_torch else "baseline"
            page.locator(f"#fams .fam[data-fam='{fam}']").click()
            page.wait_for_function(f"document.querySelector('#fams .fam.on').dataset.fam === '{fam}'")
            if have_torch:
                page.wait_for_selector("[data-hp='epochs']")
                page.locator("[data-hp='epochs']").fill("3")
                page.locator("[data-hp='epochs']").dispatch_event("input")
                page.locator("[data-hp='d_model']").fill("32")
                page.locator("[data-hp='d_model']").dispatch_event("input")
                check("ハイパーパラメータフォーム", page.locator("[data-hp]").count() >= 5)
            page.locator("#m-name").fill("E2E テスト実行")
            check("モデル画面に合成データのトグル", page.locator("#m-use-syn").count() == 1 and page.locator("#m-use-syn").is_checked())
            check("学習ボタンが有効", not page.locator("#m-train").is_disabled())
            shot(page, "04-model")

            # 5. 学習
            page.locator("#m-train").click()
            page.wait_for_selector("#panel-train.active")
            page.wait_for_function("['完了','失敗','中止'].some(s => document.querySelector('#j-status').textContent.includes(s))", timeout=240000)
            status = page.locator("#j-status").inner_text()
            check("学習が完了", "完了" in status, status)
            check("ログが出ている", page.locator("#j-log div").count() >= 3)
            if have_torch:
                check("損失チャートが描画される", page.evaluate("(() => { const c = document.querySelector('#j-loss'); return c.width > 0 && c.height > 0; })()"))
            shot(page, "05-train")

            # 6. 評価
            page.locator("#j-eval").click()
            page.wait_for_selector("#panel-eval.active")
            page.wait_for_selector("#e-body .metric")
            check("指標タイル", "Accuracy" in page.locator("#e-body").inner_text())
            check("評価ヘッダに合成データ件数", "合成" in page.locator("#e-head").inner_text())
            check("混同行列キャンバス", page.locator("#e-cm").count() == 1)
            page.locator("#e-split button[data-v='test']").click()
            page.wait_for_function("document.querySelector('#e-body').textContent.includes('テストデータ')", timeout=15000)
            check("テスト分割に切替", "テストデータ" in page.locator("#e-body").inner_text())
            shot(page, "06-eval")

            # 7. 予測
            page.locator("[data-go='predict']").first.click()
            page.wait_for_selector("#panel-predict.active")
            page.wait_for_selector("#p-form [data-col]")
            page.locator("#p-form textarea[data-col='レビュー本文']").fill("掃除機を購入。期待以上でした。買ってよかった。")
            page.locator("#p-form [data-col='価格']").fill("12000")
            page.locator("#p-form [data-col='購入回数']").fill("2")
            page.locator("#p-form [data-col='カテゴリ']").fill("家電")
            page.locator("#p-one").click()
            page.wait_for_selector("#p-one-res .result-hero", timeout=60000)
            check("手入力予測の結果", page.locator("#p-one-res .result-hero").inner_text().strip() != "")
            page.locator("#p-file").set_input_files(str(ROOT / "sample_data" / "reviews_ja.csv"))
            page.wait_for_selector("#p-res-card:not(.hidden)", timeout=120000)
            check("一括予測の結果表", page.locator("#p-tbl tbody tr").count() == 200)
            check("実測との比較", "正解率" in page.locator("#p-res-metric").inner_text())
            shot(page, "07-predict")

            # 9. Looped × 事前学習モデル: ローカルに作った極小 BERT（4 層）の重みをループ構造に載せて学習する
            if have_torch and have_tf:
                sys.path.insert(0, str(ROOT / "tests"))
                from tiny_models import make_tiny_bert

                from tcore import dataio
                rows = dataio.read_table_bytes((ROOT / "sample_data" / "reviews_ja.csv").read_bytes(), "reviews_ja.csv")["rows"]
                tiny = make_tiny_bert(tmp / "tiny-bert", [r[0] for r in rows], layers=4)
                page.locator(".step[data-step='model']").click()
                page.wait_for_selector("#panel-model.active")
                page.locator("#fams .fam[data-fam='looped_hf']").click()
                page.wait_for_function("document.querySelector('#fams .fam.on').dataset.fam === 'looped_hf'")
                check("Looped×事前学習: プリセット一覧が出る", not page.locator("#preset-card").evaluate("e => e.classList.contains('hidden')")
                      and page.locator("#presets .preset").count() >= 10)
                check("Looped×事前学習: 東北大 BERT を選べる", page.locator("#presets .preset[data-id='tohoku-nlp/bert-base-japanese-v3']").count() == 1)
                check("Looped×事前学習: 層の構成を選べる", page.locator("[data-hp='layout'] option").count() == 3)
                page.locator("#m-model").fill(tiny)
                page.locator("#m-model").dispatch_event("input")
                for key, val in (("epochs", "1"), ("max_len", "48"), ("lr", "0.001")):
                    page.locator(f"[data-hp='{key}']").fill(val)
                    page.locator(f"[data-hp='{key}']").dispatch_event("input")
                page.locator("#m-name").fill("E2E Looped 事前学習")
                check("Looped×事前学習: 学習ボタンが有効", not page.locator("#m-train").is_disabled())
                shot(page, "04b-model-looped-hf")
                page.locator("#m-train").click()
                page.wait_for_selector("#panel-train.active")
                page.wait_for_function("document.querySelector('#j-title').textContent.includes('E2E Looped')", timeout=15000)
                page.wait_for_function("['完了','失敗','中止'].some(s => document.querySelector('#j-status').textContent.includes(s))", timeout=240000)
                status = page.locator("#j-status").inner_text()
                check("Looped×事前学習: 学習が完了", "完了" in status, status + " / " + page.locator("#j-log").inner_text()[-300:])
                check("Looped×事前学習: ログに層の組み替え", "Looped 化" in page.locator("#j-log").inner_text())
                page.locator("#j-eval").click()                      # 完了の直後に押しても、今回の実行の評価が出る
                page.wait_for_selector("#panel-eval.active")
                try:
                    page.wait_for_function("document.querySelector('#e-head').textContent.includes('Looped')", timeout=15000)
                except Exception:  # noqa: BLE001 — 下の check で内容つきの失敗にする
                    pass
                page.wait_for_selector("#e-body .metric")
                head = page.locator("#e-head").inner_text()
                check("Looped×事前学習: 層の構成チップ", "prelude 1 → コア 2 × 2 → coda 1" in head, head)
                check("Looped×事前学習: ループ回数の曲線", page.locator("#e-loops").count() == 1)
                shot(page, "06b-eval-looped-hf")
                page.locator("[data-go='predict']").first.click()
                page.wait_for_selector("#panel-predict.active")
                page.wait_for_selector("#p-form [data-col]")
                check("Looped×事前学習: 予測でループ回数を指定できる", not page.locator("#p-loops-wrap").evaluate("e => e.classList.contains('hidden')"))
                default_loops = page.locator("#p-loops").input_value()
                want = "4" if default_loops != "4" else "2"         # 既定と違う回数を指定する
                page.locator("#p-loops").fill(want)
                page.locator("#p-form textarea[data-col='レビュー本文']").fill("掃除機を購入。期待以上でした。買ってよかった。")
                page.locator("#p-one").click()
                page.wait_for_function(f"document.querySelector('#p-one-res').textContent.includes('{want} ループで推論')", timeout=60000)
                check(f"Looped×事前学習: {want} ループで予測", f"{want} ループで推論" in page.locator("#p-one-res").inner_text())
                # ループ回数が実際に計算へ反映される（回数を変えると確率が変わる）
                probs = page.evaluate("""async () => {
                    const run = document.querySelector('#p-run').value;
                    const row = {};                                   // 予測フォームと同じ列をそのまま送る
                    document.querySelectorAll('#p-form [data-col]').forEach((el) => { row[el.dataset.col] = el.value; });
                    const one = async (loops) => (await (await fetch('/api/predict', {method: 'POST', headers: {'Content-Type': 'application/json'},
                        body: JSON.stringify({run_id: run, rows: [row], columns: Object.keys(row), loops})})).json());
                    const a = await one(1), b = await one(4);
                    if (!a.predictions || !b.predictions) return [a.error || a.loops, b.error || b.loops, 'x', 'x'];
                    return [a.loops, b.loops, JSON.stringify(a.predictions[0].probs), JSON.stringify(b.predictions[0].probs)];
                }""")
                check("Looped×事前学習: ループ回数で予測の確率が変わる", probs[0] == 1 and probs[1] == 4 and probs[2] != probs[3], str(probs))

            # 10. 自動チューニング: 設定を変えながら学習を繰り返し、検証指標が最良のモデルを残す
            if have_torch:
                done_js = "['完了','失敗','中止'].some(s => document.querySelector('#j-status').textContent.includes(s))"
                page.locator(".step[data-step='model']").click()
                page.wait_for_selector("#panel-model.active")
                page.locator("#fams .fam[data-fam='baseline']").click()
                page.wait_for_function("document.querySelector('#fams .fam.on').dataset.fam === 'baseline'")
                check("自動チューニング: ベースラインにはカードを出さない", page.locator("#tune-card").evaluate("e => e.classList.contains('hidden')"))
                page.locator("#fams .fam[data-fam='tabular']").click()
                page.wait_for_function("document.querySelector('#fams .fam.on').dataset.fam === 'tabular'")
                check("自動チューニング: 既定は OFF（普通の学習）", not page.locator("#tu-on").is_checked()
                      and "学習を開始" in page.locator("#m-train").inner_text())
                page.locator("[data-hp='epochs']").fill("4")
                page.locator("[data-hp='epochs']").dispatch_event("input")
                page.locator("#tu-on").check()
                page.wait_for_selector("#tu-body:not(.hidden)")
                page.locator("#tu-trials").select_option("8")
                on = page.locator("#tu-params .chip.on").count()
                check("自動チューニング: 調整する項目が既定で選ばれている", on >= 3 and page.locator("#tu-params .chip").count() > on, str(on))
                check("自動チューニング: 分類にだけある項目が出る", page.locator("#tu-params [data-tu='class_weight']").count() == 1
                      and page.locator("#tu-params [data-tu='loss']").count() == 0)
                page.locator("#tu-params .chip:has([data-tu='weight_decay'])").click()      # 項目を 1 つ外す
                page.wait_for_function(f"document.querySelectorAll('#tu-params .chip.on').length === {on - 1}")
                for key in page.evaluate("[...document.querySelectorAll('#tu-params .chip.on [data-tu]')].map(e => e.dataset.tu)"):
                    page.locator(f"#tu-params .chip:has([data-tu='{key}'])").click()        # すべて外すと開始できない
                page.wait_for_function("document.querySelectorAll('#tu-params .chip.on').length === 0")
                check("自動チューニング: 項目なしでは開始できない", page.locator("#m-train").is_disabled()
                      and "1 つ以上" in page.locator("#tu-note").inner_text())
                for key in ("lr", "dropout", "layers"):
                    page.locator(f"#tu-params .chip:has([data-tu='{key}'])").click()
                page.wait_for_function("document.querySelectorAll('#tu-params .chip.on').length === 3")
                check("自動チューニング: ボタンが試行回数を示す", "自動チューニングを開始（8 試行）" in page.locator("#m-train").inner_text()
                      and not page.locator("#m-train").is_disabled(), page.locator("#m-train").inner_text())
                check("自動チューニング: 上限エポックの説明", "上限 4 エポック" in page.locator("#tu-note").inner_text(), page.locator("#tu-note").inner_text())
                page.locator("#m-name").fill("")
                shot(page, "04c-model-tune")
                page.locator("#m-train").click()
                page.wait_for_selector("#panel-train.active")
                page.wait_for_selector("#j-tune:not(.hidden)", timeout=60000)
                page.wait_for_function(done_js, timeout=240000)
                status = page.locator("#j-status").inner_text()
                check("自動チューニング: 完了", "完了" in status, status + " / " + page.locator("#j-log").inner_text()[-300:])
                chips = page.locator("#j-tune-chips").inner_text()
                check("自動チューニング: 8 試行を実行", "試行 8 / 8" in chips and "最良" in chips, chips)
                check("自動チューニング: 試行の一覧", page.locator("#j-tune-tbl tbody tr").count() == 8)
                check("自動チューニング: 終了後は確定ボタンを隠す", page.locator("#j-finish").evaluate("e => e.classList.contains('hidden')"))
                check("自動チューニング: 採用した試行を表示", "を採用" in page.locator("#j-phase").inner_text(), page.locator("#j-phase").inner_text())
                shot(page, "05c-train-tune")
                page.locator("#j-eval").click()
                page.wait_for_selector("#panel-eval.active")
                page.wait_for_selector("#e-tune-chart", timeout=15000)
                card = page.locator(".card:has(#e-tune-chart)")
                text = card.inner_text()
                check("自動チューニング: 結果カード（元の設定との比較・テスト指標）", "元の設定（試行 1）" in text and "選んだモデルのテスト" in text
                      and "テストデータ" in text, text[:300])
                check("自動チューニング: 結果の表に全試行", card.locator("table tbody tr").count() == 8)
                check("自動チューニング: 表の先頭が最良", "★" in card.locator("table tbody tr").first.inner_text())
                page.locator("#e-tune-key").select_option("dropout")
                check("自動チューニング: 項目ごとのチャート", "範囲" in page.locator("#e-tune-param-note").inner_text())
                card.scroll_into_view_if_needed()
                shot(page, "06c-eval-tune")
                best = page.evaluate("""async () => {
                    const runs = (await (await fetch('/api/runs')).json()).runs;
                    const meta = await (await fetch('/api/runs/' + runs[0].id)).json();
                    return {tuned: runs[0].tuned, lr: meta.tuning.best.params.lr, saved: meta.hparams.lr, name: meta.name,
                            n: runs.length, val: meta.metrics.val.f1_macro, best: meta.tuning.best.value, id: runs[0].id,
                            test: meta.tuning.best.test, n_best: meta.tuning.best.n, base: meta.tuning.base,
                            real_test: meta.metrics.test.f1_macro};
                }""")
                check("自動チューニング: 保存したモデルが最良の試行", best["lr"] == best["saved"] and best["val"] == best["best"], str(best))
                check("自動チューニング: 実行名に目印", "自動調整" in best["name"], best["name"])
                # 結果カードの数値と文言が、記録のとおりか（ラベルが出ているだけで通さない）
                tiles = card.locator(".tile .v").all_inner_texts()
                notes = card.locator(".tile .d").all_inner_texts()

                def num(text):
                    try:
                        return float(text.split()[0].replace(",", ""))
                    except (ValueError, IndexError):
                        return None
                near = lambda a, b: a is not None and b is not None and abs(a - b) <= 6e-4   # noqa: E731 — 表示は小数 3 桁
                check("自動チューニング: 最良と元の設定の検証指標を表示", near(num(tiles[1]), best["best"])
                      and near(num(tiles[2]), best["base"]["value"]), f"{tiles} / {best}")
                check("自動チューニング: テスト指標は選んだモデルのテストデータでの値", near(num(tiles[3]), best["test"])
                      and best["test"] == best["real_test"], f"{tiles} / {best}")
                want = ("元の設定が最良でした" if best["n_best"] == 1 else "言えません" if best["base"]["within_noise"] else "改善")
                check("自動チューニング: 元の設定との比較の文言", want in notes[2], f"{notes[2]} / {best['base']}")
                check("自動チューニング: テスト指標の比較の文言", ("元の設定は" if best["n_best"] != 1 else "探索に使っていない") in notes[3], notes[3])
                # 注意書き: 記録を書き換えて、出るべき文がすべて出るかを確かめる（あとで元に戻す）
                shows_cut = "(document.querySelector('#e-tune-notes') || {textContent: ''}).textContent.includes('時間の上限')"
                meta_path = tmp / "data" / "runs" / best["id"] / "meta.json"
                original = meta_path.read_text(encoding="utf-8")
                crafted = json.loads(original)
                tn = crafted["tuning"]
                tn["noise"].update(small=True, few_class=True, min_class=4, widened=True, empty_class=2, within=3)
                tn.update(at_edge=["lr"], edge={"lr": "high"}, at_cap=True)
                tn["best"].update(n=2, cut="時間の上限", test=0.5)
                tn["base"].update(test=0.9, value=tn["best"]["value"] - 0.001, within_noise=True, state="done")
                meta_path.write_text(json.dumps(crafted, ensure_ascii=False), encoding="utf-8")
                try:
                    page.locator(".side-link[data-step='runs']").click()
                    page.wait_for_selector("#panel-runs.active")
                    page.locator(".step[data-step='eval']").click()
                    # 注意書きの枠は書き換え前から出ている。書き換えた記録で描き直されるまで待つ
                    page.wait_for_function(shows_cut + " === true", timeout=15000)
                    warn = page.locator("#e-tune-notes").inner_text()
                    for label, text in (("検証データが少ない", "行と少ないため"), ("件数の少ないクラス", "4 行しかないクラス"),
                                        ("目安を広げた", "広めに見積もっています"), ("行の無いクラス", "1 行も無いクラスが 2 個"),
                                        ("区別できない試行", "ほかに 3 件"), ("途中で切り上げたモデル", "「時間の上限」のため"),
                                        ("探索範囲の端", "「学習率」（上端）"), ("範囲の広げ方", "範囲より外の値"),
                                        ("エポック数の上限", "エポック数の上限（4）"), ("テストでは元の設定が良い", "元の設定のほうが良い")):
                        check(f"自動チューニング: 注意書き（{label}）", text in warn, warn)
                    base_note = page.locator(".card:has(#e-tune-chart) .tile .d").all_inner_texts()
                    check("自動チューニング: ばらつきの範囲内の差は改善と言わない", "言えません" in base_note[2], base_note[2])
                    check("自動チューニング: テストで悪化したら悪化と書く", "悪化" in base_note[3], base_note[3])
                finally:
                    meta_path.write_text(original, encoding="utf-8")
                page.locator(".side-link[data-step='runs']").click()
                page.wait_for_selector("#panel-runs.active")
                page.locator(".step[data-step='eval']").click()
                # 元の記録で描き直されるまで待つ（書き換えた記録のカードのまま先へ進まない）
                page.wait_for_function("document.querySelector('#e-tune-chart') && " + shows_cut + " === false", timeout=15000)
                page.locator("#e-tune-apply").click()                # 最良の設定をフォームへ
                page.locator(".step[data-step='model']").click()
                page.wait_for_selector("#panel-model.active")
                check("自動チューニング: 最良の設定をフォームに反映", float(page.locator("[data-hp='lr']").input_value()) == best["lr"],
                      page.locator("[data-hp='lr']").input_value())
                page.locator("[data-hp='epochs']").fill("6")         # フォームを変えると、説明もすぐ変わる
                page.locator("[data-hp='epochs']").dispatch_event("input")
                check("自動チューニング: エポック数の変更が説明に出る", "上限 6 エポック" in page.locator("#tu-note").inner_text(),
                      page.locator("#tu-note").inner_text())
                page.locator("[data-hp='epochs']").fill("")          # 打ち直す途中の空欄で「NaN」を出さない
                page.locator("[data-hp='epochs']").dispatch_event("input")
                check("自動チューニング: エポック数が空欄のときの説明", "上限 – エポック" in page.locator("#tu-note").inner_text()
                      and "NaN" not in page.locator("#tu-note").inner_text(), page.locator("#tu-note").inner_text())
                page.locator("[data-hp='epochs']").fill("4")
                page.locator("[data-hp='epochs']").dispatch_event("input")
                # チャートのホバー: 利用者が入力した文字列（選択肢の値）を HTML として解釈しない。別の表示（xTip）があれば使う
                tip = page.evaluate("""() => {
                    const cv = document.createElement('canvas');
                    cv.style.cssText = 'position:fixed;left:0;top:0;width:400px;height:240px;z-index:9999';
                    document.body.appendChild(cv);
                    const hover = (opts) => {
                        Charts.line(cv, Object.assign({ series: [{ name: '<i id="xss-name">n</i>', points: [[0, 1], [1, 2]] }] }, opts));
                        const r = cv.getBoundingClientRect();
                        cv.dispatchEvent(new MouseEvent('mousemove', { clientX: r.left + 60, clientY: r.top + 100, bubbles: true }));
                        const t = document.getElementById('tip');
                        return { text: t.textContent, hidden: t.classList.contains('hidden'), nodes: t.querySelectorAll('#xss, #xss-name').length };
                    };
                    const out = { fmt: hover({ xLabel: 'x', xFmt: () => '<b id="xss">256,64</b>' }),
                                  tip: hover({ xLabel: 'x', xFmt: () => 'tick', xTip: () => '1e-5 以下' }) };
                    Charts.unbind(cv); cv.remove(); Charts.hideTip();
                    return out;
                }""")
                check("チャートのホバー: 値を文字として表示", (tip["fmt"]["hidden"], tip["fmt"]["nodes"]) == (False, 0)
                      and '<b id="xss">256,64</b>' in tip["fmt"]["text"] and '<i id="xss-name">n</i>' in tip["fmt"]["text"], str(tip["fmt"]))
                check("チャートのホバー: ホバー用の表示を優先", "1e-5 以下" in tip["tip"]["text"] and "tick" not in tip["tip"]["text"], str(tip["tip"]))
                # 途中で切り上げる: 「中止」は確認を出し（やめると続行）、「ここまでの最良で確定」は最良を残して終わる
                page.locator("#tu-trials").select_option("50")
                page.locator("#m-train").click()
                page.wait_for_selector("#panel-train.active")
                page.wait_for_function("document.querySelectorAll('#j-tune-tbl tbody tr').length >= 3 && "
                                       "document.querySelector('#j-tune-chips').textContent.includes('最良')", timeout=120000)
                asked = []
                page.once("dialog", lambda d: (asked.append(d.message), d.dismiss()))
                page.locator("#j-cancel").click()
                page.wait_for_timeout(1200)
                check("自動チューニング: 中止の前に確認する", len(asked) == 1 and "結果は残りません" in asked[0], str(asked))
                still = page.locator("#j-status").inner_text()
                check("自動チューニング: 確認でやめると続行", "中止" not in still and "失敗" not in still, still)
                if "完了" not in still:
                    page.locator("#j-finish").click()
                page.wait_for_function(done_js, timeout=240000)
                chips = page.locator("#j-tune-chips").inner_text()
                n_run = int(chips.split("試行")[1].split("/")[0])
                check("自動チューニング: 確定で切り上げ", "完了" in page.locator("#j-status").inner_text() and n_run < 50, chips)
                n_after = page.evaluate("fetch('/api/runs').then(r => r.json()).then(d => d.runs.length)")
                check("自動チューニング: 残る実行は 1 回につき 1 つ", n_after == best["n"] + 1, f"{best['n']} → {n_after}")
                page.locator(".step[data-step='model']").click()
                page.wait_for_selector("#panel-model.active")
                page.locator("#tu-on").uncheck()                     # 後続の手順のために OFF に戻す
                check("自動チューニング: OFF で普通の学習に戻る", "学習を開始" in page.locator("#m-train").inner_text())

            # 8. 履歴 / 環境
            page.locator(".side-link[data-step='runs']").click()
            page.wait_for_selector("#panel-runs.active")
            page.wait_for_selector("#r-tbl tbody tr[data-id]")
            check("履歴に実行がある", page.locator("#r-tbl tbody tr[data-id]").count() >= 1)
            if have_torch:
                check("履歴に自動チューニングの目印", "⚙" in page.locator("#r-tbl tbody").inner_text())
            shot(page, "08-runs")
            page.locator(".side-link[data-step='env']").click()
            page.wait_for_selector("#env-tiles .tile")
            check("環境タイル", page.locator("#env-tiles .tile").count() >= 4)
            shot(page, "09-env")
            # ライトテーマ
            page.locator("#theme-toggle").click()
            check("ライトテーマ切替", page.evaluate("document.documentElement.dataset.theme") == "light")
            page.locator(".side-link[data-step='runs']").click()
            page.wait_for_timeout(500)                       # パネルのフェードイン完了を待つ
            shot(page, "10-light")

            check("外部ネットワーク要求がない", not ext_requests, "; ".join(ext_requests[:3]))
            check("コンソール / ページエラーがない", not errors, "; ".join(errors[:3]))
            browser.close()
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    if FAILED:
        print(f"E2E FAILED: {FAILED}")
        return 1
    print("E2E ALL OK")
    return 0


def test_gui_e2e():
    import pytest
    code = run()
    if code == 2:
        pytest.skip("Playwright / Chromium が利用できません")
    assert code == 0, FAILED


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--shots", help="スクリーンショット保存先")
    ap.add_argument("--headed", action="store_true")
    ap.add_argument("--fmt", default="png", choices=["png", "jpg"], help="スクリーンショット形式")
    a = ap.parse_args()
    sys.exit(run(a.shots, a.headed, a.fmt))

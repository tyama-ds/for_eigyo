// Only saved queries are scored. Output edits and training decisions are not gold.
export function mountGold(host, queryId, api) {
  if (!host || !queryId || host.querySelector('[data-query-gold]')) return;
  const panel = host.ownerDocument.createElement('details');
  panel.dataset.queryGold = '';
  panel.innerHTML = `<summary>固定評価セットで検索式を検証</summary>
    <p>保存済みの検索式をファミリー単位で評価します。出力用の編集は反映されません。検索母集団全体の再現率ではありません。</p>
    <button type="button">固定セットで評価</button>
    <details><summary>独立した評価データの登録</summary>
      <p>学習用データとは別に用意した JSON 配列を貼り付けてください。gold は keep または hard_negative。family 省略時は公報 ID 単位です。</p>
      <textarea rows="4" aria-label="固定評価用 JSON" placeholder='[{"id":"JP1","family":"F1","title":"電池","gold":"keep"}]'></textarea>
      <button type="button">固定セットを保存・置換</button>
    </details>
    <pre role="status" style="white-space:pre-wrap;overflow-wrap:anywhere"></pre>`;
  host.append(panel);
  const [score, save] = panel.querySelectorAll('button');
  const input = panel.querySelector('textarea');
  const status = panel.querySelector('pre');
  async function request(register) {
    score.disabled = save.disabled = true;
    try {
      if (register) {
        const rows = JSON.parse(input.value);
        if (!host.ownerDocument.defaultView.confirm('既存の固定評価セットを置き換えますか？')) return;
        await api('/query/gold', { rows });
        input.value = '';
        status.textContent = '保存しました。固定セットで再評価してください。';
        return;
      }
      status.textContent = '評価中…';
      const r = await api('/query/gold/score', { query_id: queryId });
      const list = (ids) => `${ids.length} 件 ${ids.slice(0, 20).join('、')}${ids.length > 20 ? '…' : ''}`;
      const ratio = (n, total) => total ? `${n}/${total} (${Math.round(100 * n / total)}%)` : '対象なし';
      status.textContent = [
        `Keep 捕捉: ${ratio(r.keep_hit, r.keep_total)}`,
        `ハードネガティブ混入: ${ratio(r.hard_negative_hit, r.hard_negative_total)}`,
        `未捕捉 Keep: ${list(r.missed_keep_ids)}`,
        `混入した公報の代表 ID: ${list(r.hard_negative_hit_ids)}`,
        `現在の取込データにない評価ファミリー: ${list(r.missing_ids)}`,
        `固定セット外の新規ヒット（取込済み）: ${r.new_family_count} ファミリー`,
        r.training_overlap_count ? `注意: 学習ラベルと重複 ${r.training_overlap_count} ファミリー。独立性を確認してください。` : '',
      ].join('\n');
    } catch (error) {
      status.textContent = error instanceof SyntaxError ? 'JSON の形式を確認してください。' : error.message;
    } finally {
      score.disabled = save.disabled = false;
    }
  }
  score.addEventListener('click', () => request(false));
  save.addEventListener('click', () => request(true));
}

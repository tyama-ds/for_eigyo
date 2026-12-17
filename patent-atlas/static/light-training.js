const fields = ['title', 'abstract', 'ipc', 'fi', 'cpc', 'fterm'];
const defaults = { title: 1.5, abstract: 1, ipc: 1, fi: 1, cpc: 1, fterm: 1 };

export function mountLightTraining(root, openPatent) {
  root.innerHTML = `<section aria-label="軽量学習の詳細設定">
    <label>目的 <select name="purpose"><option value="balanced">バランス</option><option value="precision">精度優先</option><option value="recall">見逃し抑制</option></select></label>
    <label>保留幅 <input name="hold_band" type="number" min="0" max="0.4" step="0.01" value="0.1"></label>
    <label>確認順 <select name="review_order"><option value="uncertainty">不確実</option><option value="disagreement">項目間の不一致</option><option value="diversity">多様性</option></select></label>
    <fieldset><legend>項目の重み（0で無効）</legend>${fields.map(field => `<label>${field.toUpperCase()} <input name="${field}" type="number" min="0" max="5" step="0.25" value="${defaults[field]}"></label>`).join('')}</fieldset>
    <div data-queue></div></section>`;
  const options = () => ({
    purpose: root.querySelector('[name=purpose]').value,
    hold_band: Number(root.querySelector('[name=hold_band]').value),
    review_order: root.querySelector('[name=review_order]').value,
    weights: Object.fromEntries(fields.map(field => [field, Number(root.querySelector(`[name=${field}]`).value)])),
  });
  const update = (training, rows) => {
    const queue = training?.review_queue || [];
    const byId = new Map(rows.map(row => [row.id, row]));
    const box = root.querySelector('[data-queue]');
    box.replaceChildren();
    for (const item of queue) {
      if (box.childElementCount >= 50) break;
      const row = byId.get(item.id);
      if (!row || row.label === 'keep' || row.label === 'exclude') continue;
      const button = box.ownerDocument.createElement('button');
      button.type = 'button';
      button.dataset.review = item.id;
      const decision = { keep: '必要候補', exclude: '不要候補', hold: '保留' }[item.decision];
      button.textContent = `${row.title || item.id} — ${decision} · 関連度 ${item.relevance.toFixed(3)}`;
      button.addEventListener('click', () => openPatent(item.id));
      box.append(button);
    }
  };
  return { options, update };
}

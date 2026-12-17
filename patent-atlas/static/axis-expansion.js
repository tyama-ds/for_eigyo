// Read-only comparison against the saved query, independent of unsaved AND/NOT picks.
function add(parent, tag, text = '', props = {}) {
  const el = parent.ownerDocument.createElement(tag);
  Object.assign(el, { textContent: text }, props);
  parent.append(el);
  return el;
}

function display(host, { kind, expression, score, export: output }) {
  const titles = { selected: '選択案', broad: '広く（OR）', narrow: '狭く（AND）', classification: '分類で探索' };
  const card = add(host, 'article', '', { className: 'refinement-ipc-card' });
  add(card, 'strong', `${titles[kind]} · 必要 ${score.keep_hit} / 不要 ${score.exclude_hit} 件`);
  add(card, 'p', expression);
  if (output.can_copy) {
    const label = add(card, 'label', 'J-PlatPat 論理式（選択してコピー）');
    add(label, 'textarea', '', { readOnly: true, value: output.expression, rows: 3 });
  } else add(card, 'p', output.problems.join(' / '));
  const details = add(card, 'details');
  add(details, 'summary', '出力時の注意');
  for (const warning of output.warnings) add(details, 'p', warning);
}

export function mountExpansion(host, result, api) {
  if (!host) return;
  host.replaceChildren();
  const graph = result.graph;
  if (!graph?.axes?.length || !graph.query_id) return;
  const panel = add(host, 'details', '', { open: true });
  add(panel, 'summary', '探索軸ごとに代替語を試す');
  add(panel, 'p', '保存済みの最新式から比較します。未保存の変更は含めません。共起は同義の保証ではありません。');
  const inputs = graph.axes.map(({ id, terms, alternatives }) => {
    const box = add(panel, 'fieldset');
    add(box, 'legend', terms.join(' OR '));
    const mode = add(add(box, 'label', '展開方法 '), 'select');
    add(mode, 'option', '任意：元の軸 OR 追加語', { value: 'optional' });
    add(mode, 'option', '必須：元の軸 AND 追加語', { value: 'required' });
    add(mode, 'option', '別式：元の軸を追加語で置換', { value: 'separate' });
    const checks = alternatives.map(({ term, shared_keep, penalties }) => {
      const label = add(box, 'label', '', { className: 'check' });
      const input = add(label, 'input', '', { type: 'checkbox', value: term });
      const flags = penalties.map(p => p === 'common' ? '頻出' : '出願人偏り');
      add(label, 'span', `${term} · 必要 ${shared_keep} 件で共起 ${flags.join('・')}`);
      return input;
    });
    const manual = add(add(box, 'label', '追加語（カンマ区切りでOR）'), 'input', '', { type: 'text' });
    return () => ({ axis: id, mode: mode.value, terms: [
      ...checks.filter(c => c.checked).map(c => c.value),
      ...manual.value.split(/[,、，]/).map(t => t.trim()).filter(Boolean),
    ] });
  });
  const ipc = add(add(panel, 'label', '分類案：最初の展開軸のみ置換するIPC（空欄で省略）'), 'input', '', {
    value: result.classifications?.candidates?.find(c => c.kind === 'IPC')?.code || '',
  });
  const allow = add(add(panel, 'label', '未確認分類の出力を許可'), 'input', '', { type: 'checkbox' });
  const button = add(panel, 'button', '展開案を比較', { type: 'button', className: 'button small' });
  const output = add(panel, 'div', '', { className: 'refinement-ipc-options', role: 'status' });
  let serial = 0;
  panel.addEventListener('input', () => {
    serial++;
    output.replaceChildren();
  });
  button.addEventListener('click', async () => {
    const request = ++serial;
    const expansions = inputs.map(read => read()).filter(item => item.terms.length);
    output.textContent = expansions.length ? '比較中…' : '追加語を選択または入力してください。';
    if (!expansions.length) return;
    try {
      const data = await api('/refinement/expand', {
        query_id: graph.query_id, expansions, ipc: ipc.value.trim(), allow_unverified: allow.checked,
      });
      if (serial !== request) return;
      output.replaceChildren();
      for (const draft of [data.selected, ...data.proposals]) display(output, draft);
    } catch (error) {
      if (serial === request) output.textContent = error.message;
    }
  });
}

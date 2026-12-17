const { test } = require('node:test');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');

test('training controls and unlabelled review navigation', async () => {
  const { mountLightTraining } = await import('../static/light-training.js');
  const root = new JSDOM('<main></main>').window.document.querySelector('main');
  const opened = [];
  const panel = mountLightTraining(root, id => opened.push(id));
  root.querySelector('[name=purpose]').value = 'recall';
  root.querySelector('[name=ipc]').value = '0';
  assert.equal(panel.options().weights.ipc, 0);
  assert.equal(panel.options().purpose, 'recall');
  panel.update({ review_queue: [{ id: 'a', decision: 'hold', relevance: .5 }, { id: 'b', decision: 'keep', relevance: .8 }] },
    [{ id: 'a', title: '<img>' }, { id: 'b', label: 'keep' }]);
  assert.equal(root.querySelector('img'), null);
  assert.match(root.textContent, /<img>/);
  assert.match(root.textContent, /関連度 0.500/);
  root.querySelector('[data-review]').click();
  assert.deepEqual(opened, ['a']);
  panel.update(null, []);
  assert.equal(root.querySelector('[data-review]'), null);
});

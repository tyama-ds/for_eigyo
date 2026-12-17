const test = require('node:test');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');

test('gold panel scores saved query and renders external IDs as text only', async () => {
  const { mountGold } = await import('../static/query-gold.js');
  const doc = new JSDOM('<div id="query-output"></div>').window.document;
  const calls = [];
  const api = async (path, body) => {
    calls.push([path, body]);
    return { keep_hit: 1, keep_total: 2, hard_negative_hit: 0, hard_negative_total: 1,
      missed_keep_ids: ['<img>'], hard_negative_hit_ids: [], missing_ids: ['A'],
      new_family_count: 3, training_overlap_count: 1 };
  };
  mountGold(doc.querySelector('div'), 'q', api);
  doc.querySelector('button').click();
  await new Promise(setImmediate);
  assert.deepEqual(calls, [['/query/gold/score', { query_id: 'q' }]]);
  assert.match(doc.body.textContent, /1\/2/);
  assert.match(doc.body.textContent, /<img>/);
  assert.equal(doc.querySelector('img'), null);
  assert.match(doc.body.textContent, /重複.*1/);
});

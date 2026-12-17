const test = require('node:test');
const assert = require('node:assert/strict');
const { JSDOM } = require('jsdom');

test('axis mode and checked alternatives reach preview; stale exports disappear on edit', async () => {
  const { mountExpansion } = await import('../static/axis-expansion.js');
  const host = new JSDOM('<section></section>').window.document.querySelector('section');
  let request;
  const selected = {kind:'selected', expression:'<b>test</b>', score:{keep_hit:2, exclude_hit:1},
    export:{can_copy:true,expression:'output',warnings:[]}};
  mountExpansion(host, {graph:{query_id:'Q',axes:[{id:'root',terms:['battery'],
    alternatives:[{term:'cell',shared_keep:2,penalties:['applicant']}]}]}}, async (url, body) => {
      request = [url, body];
      return {selected, proposals:[{...selected,kind:'broad'}]};
    });
  assert.match(host.textContent,/出願人/);
  host.querySelector('fieldset input[type=checkbox]').click();
  host.querySelector('select').value='separate';
  host.querySelector('button').click();
  await new Promise(setImmediate);
  assert.equal(request[0],'/refinement/expand');
  assert.deepEqual(request[1].expansions,[{axis:'root',terms:['cell'],mode:'separate'}]);
  assert.equal(host.querySelectorAll('textarea').length,2);
  assert.equal(host.querySelector('textarea').value,'output');
  assert.equal(host.querySelector('b'),null);
  host.querySelector('fieldset input[type=checkbox]').click();
  assert.equal(host.querySelector('textarea'),null);
});

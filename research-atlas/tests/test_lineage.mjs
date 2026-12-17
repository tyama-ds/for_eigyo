import test from 'node:test';
import vm from 'node:vm';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
test('lineage: sample, overlap and review exclusion',()=>{
  assert.ok(fs.existsSync('static/lineage-model.js'));
  const {summarize,relation}=require('../static/lineage-model.js');
  const data=JSON.parse(fs.readFileSync('app/lineage_ev.json'));
  const result=summarize(data,{});
  assert.equal(result.length,283);
  const srm=result.find(x=>x.name.startsWith('SRM Institute'));
  assert.equal(srm.follow.size,91);
  assert.equal(srm.direct,3);
  const filtered=summarize(data,{hide:true}).find(x=>x.id===srm.id);
  assert.ok(filtered.follow.size<91);
  const paper=(id,orgs)=>({authors:[{id,orgs}]});
  assert.equal(relation(paper('A1',['I1']),paper('A2',['I1'])),'所属重複');
  assert.equal(relation(paper('A1',['I1']),paper('A1',['I2'])),'著者重複');
  assert.equal(relation(paper('A1',['I1']),paper('',[])),'不明');
  assert.equal(relation(paper('A1',['I1']),paper('A2',['I2'])),'重複なし');
});

test('supplement POST uses AtlasConnections.fetch',async()=>{
  const nodes={}, el=id=>nodes[id]??={value:''};
  const seed='L1', doi='10.1234/coil', posts=[];
  const fetch=async(url,init)=>({ok:!init, json:async()=>url==='/api/status'
    ? {datasets:[]} : {choices:[{key:seed,doi,ids:[]}],stats:{}}});
  const AtlasConnections={fetch(url,init){
    if(init?.method==='POST')posts.push([url,JSON.parse(init.body)]);
    return fetch(url,init);
  }};
  vm.runInNewContext(fs.readFileSync('static/lineage.js','utf8'),{
    document:{getElementById:el,querySelector:el},location:{hash:'#test'},
    window:{AtlasConnections},fetch,confirm:()=>true
  });
  await new Promise(resolve=>setImmediate(resolve));
  el('sets').value='demo';
  await el('sets').onchange();
  el('roots').value=seed;
  el('supplement').onclick();
  assert.deepEqual(posts,[['/api/lineage/local/demo',{seed,doi}]]);
});

import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
test('citation chart counts each paper once and retains merging paths and filters',()=>{
 const build=require('../static/citation-chart.js');
 const papers=['a','b','c','d'].map((id,i)=>({id,year:[2020,2021,2021,null][i]}));
 const edges=[['b','a'],['c','a'],['d','b'],['d','c'],['d','b'],['x','b']];
 const g=build(papers,edges,'a');
 assert.deepEqual(g.columns,[['a'],['b','c'],['d']]);
 assert.deepEqual(g.links,[['a','b'],['a','c'],['b','d'],['c','d']]);
 assert.deepEqual(g.years,[[2020,1],[2021,2],['不明',1]]);
 assert.equal(build(papers.slice(0,2),edges,'a').links.length,1);
 assert.equal(build([],edges).links.length,0);
});

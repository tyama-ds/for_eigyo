import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
const require=createRequire(import.meta.url);
test('TRL keeps missing, reviews and contradictions separate',()=>{
 const {rate,median,topic}=require('../static/trl-model.js');
 const p={title:'Battery management system',cue:'ベンチ',quote:'We tested the prototype on a test bench.'};
 assert.equal(rate(p).level,4);assert.equal(topic(p),'電池制御');
 assert.equal(rate({...p,review:true}).level,0);
 assert.equal(rate({...p,quote:'No test bench was used.'}).level,0);
 assert.equal(rate({}).level,0);
 assert.equal(rate(p,{level:6,memo:'test'}).level,6);
 assert.equal(rate(p,null,{level:0}).level,0);
 assert.equal(median([0,3,4,9,4]),4);assert.equal(median([2,9]),2);assert.equal(median([0]),0);
});

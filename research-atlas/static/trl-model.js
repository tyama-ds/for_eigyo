const TRLModel=(()=>{
 const rules=[['電池制御',/battery management|\bBMS\b|電池制御/i],['全固体電池',/solid.state batter|全固体/i],['走行中給電',/dynamic|in.motion|走行中/i],['電力変換',/converter|inverter|rectifier|\bSiC\b|インバータ/i],['磁気結合・コイル',/coil|coupler|magnetic|コイル/i],['補償回路',/compensation|resonan|補償/i],['熱管理',/thermal|cooling|熱管理/i],['電池・蓄電',/batter|storage|電池/i],['無線給電',/wireless|\bwpt\b|inductive|無線給電/i]];
 const topic=p=>rules.find(([,re])=>re.test(p.title))?.[0]||'その他';
 const steps=['技術対象と試験結果を原文で確認','応用概念と用途を定義','概念実証・測定値','実験室での再現性','想定環境の条件で検証','関連環境で統合試作機を実証','運用環境での実機試験','完成システムの適格性・規格試験','継続運用の記録','適用範囲と長期信頼性を再確認'];
 const levels=new Map(Object.entries({'原理・モデル':1,'シミュレーション':2,'試作・実験':3,'ベンチ':4,'実車':5,'運用環境':6}));
 function rate(p,manual,ai){
   if(p.review)return {level:0,method:'総説除外'};
   if(manual)return {...manual,method:'手動',reason:manual.memo};
   if(ai)return {...ai,method:'LLM'};
   const denied=/\b(no|not|never|without|future|planned|prior|previous|will|proposed)\b|予定|未実施|行っていない/i.test(p.quote||'');
   const level=denied?0:levels.get(p.cue)||0;
   return {level,method:level?'語句':'未判定',reason:denied?'否定・計画・他研究の可能性':p.cue,quote:p.quote};
 }
 function median(values){const xs=values.filter(Boolean).sort((a,b)=>a-b);return xs[Math.floor((xs.length-1)/2)]||0;}
 return {rate,topic,median,steps};
})();
if(typeof module!=='undefined')module.exports=TRLModel;

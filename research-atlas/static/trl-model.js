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
 const criteria=[
  '判定を保留', '基本原理の観察・報告', '用途や技術概念の具体化',
  '主要な機能が成立することを実験で確認', '実験室で部品や機能を検証',
  '想定用途に近い環境で部品や機能を検証', '想定用途に近い環境で統合試作機を実証',
  '実際の運用環境でシステム試作機を実証', '完成システムの要求適合性を試験で確認',
  '実運用で完成システムの性能を確認'
 ];
 const checks=['','観察結果','想定用途','測定した機能と結果','試験環境と実測値','実車での検証条件','統合試作機の試験条件'];
 function explain(p,r){
   if(r.method==='総説除外') return {criterion:'集計対象外',reason:'総説は他の研究をまとめた資料のため、実証の判定には使いません。',next:'',quote:''};
   const n=r.level;
   let reason=r.reason;
   if(r.method==='語句') reason=`分類タグ「${p.cue}」をもとに、TRL ${n} の候補にしました。${checks[n]}は原文で確認してください。`;
   if(r.method==='未判定') reason=r.reason==='否定・計画・他研究の可能性'?'否定・計画・他研究の可能性があり、この研究で実施したと判断できません。':p.cue==='製造・規格'?'製造・規格への言及だけでは、適合試験の合格や実運用は判断できません。':'判定材料が不足しています。対象や試験結果を特定できません。';
   const next=n && n<9 ? `TRL ${n+1} の確認条件：${criteria[n+1]}` : steps[n];
   return {criterion:criteria[n],reason,next:r.gap?`${next}。モデルの指摘：${r.gap}`:next,quote:r.method==='LLM'?r.quote:p.quote};
 }
 const parts=[
  ['電力変換','インバータ',/\binverters?\b|インバータ/i],['電力変換','整流器',/\brectifiers?\b|整流器|整流回路/i],['電力変換','補償回路',/compensation (network|circuit|topolog)|補償回路/i],
  ['磁気結合','コイル',/\bcoils?\b|コイル/i],['磁気結合','カプラ',/\bcouplers?\b|カプラ/i],['磁気結合','磁気遮蔽',/magnetic shield|磁気遮蔽/i],
  ['制御','位置ずれ対策',/misalignment|位置ずれ/i],['制御','電力制御',/power control|電力制御/i],
  ['安全','異物検知',/foreign object detection|異物検知/i],['安全','生体検知',/living object detection|生体検知/i],
  ['統合','走行中給電',/dynamic (wireless|inductive)|走行中給電/i],['蓄電','電池制御',/battery management|\bBMS\b|電池制御/i]
 ];
 function components(p){
  if(p.review)return [];
  const found=new Map();
  function scan(text,title){
   const hits=parts.filter(([, ,re])=>re.test(text));
   for(const [group,label] of hits){
    if(!found.has(label))found.set(label,{group,label,level:0,quote:text,reason:'要素名のみ、または実証対象を特定できないため保留'});
    if(title||hits.length!==1||/\b(no|not|never|without|future|planned|prior|previous|will|could|may|would|proposed)\b|予定|未実施|行っていない|先行研究/i.test(text))continue;
    const bench=/test bench|bench test|試験台|ベンチ試験/i.test(text);
    const measured=/\b(tested|measured|validated|demonstrated)\b|実測した|検証した|試験した/i.test(text);
    const sim=/\bsimulat(ed|ion|ions)\b|シミュレーション/i.test(text);
    const level=sim&&measured?0:bench&&measured?4:sim?2:measured&&/prototype|試作/i.test(text)?3:0;
    if(level>found.get(label).level)found.set(label,{group,label,level,quote:text,reason:'同じ文に要素名と'+({2:'シミュレーション',3:'試作と検証',4:'ベンチ試験と検証'})[level]+'の記述あり。実証対象は要確認'});
   }
  }
  scan(p.title||'',true);
  for(const sentence of (p.excerpt||p.quote||'').split(/(?<=[.!?])\s+|(?<=。)|\n+/))scan(sentence.trim(),false);
  return [...found.values()];
 }
 return {rate,topic,median,steps,explain,criteria,components};
})();
if(typeof module!=='undefined')module.exports=TRLModel;

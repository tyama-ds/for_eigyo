(() => {
'use strict';
const el=id=>document.getElementById(id), side=document.querySelector('aside');
const esc=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const types=new Map(Object.entries({company:'企業',education:'大学・教育',facility:'研究施設',government:'政府',healthcare:'医療',nonprofit:'非営利'}));
const kind=key=>types.get(key)||key;
let data, papers, rows, selected, person, busy=false;
const visible=p=>(!el('hide').checked || !p.review || !p.depth) && (!el('year').value || (p.year && p.year<=+el('year').value));
const option=(v,text)=>`<option value="${esc(v)}">${esc(text)}</option>`;
const link=p=>{
  if(data.local && !p.id.startsWith('W')){
    const href=p.eid?'https://www.scopus.com/record/display.uri?eid='+encodeURIComponent(p.eid):p.doi?'https://doi.org/'+encodeURI(p.doi):'';
    return href?`<a href="${esc(href)}" target="_blank" rel="noreferrer">${esc(p.title)} ↗</a>`:esc(p.title);
  }
  return `<a target="_blank" rel="noopener" href="https://openalex.org/${p.id}">${esc(p.title)} ↗</a>`;
};
const levels=['未判定・削除','基礎原理','概念形成','概念実証','実験室で検証','関連環境で検証','関連環境で実証','運用環境で試作実証','完成・適格性確認','実運用で実証'];
const storeKey=id=>'atlas.review.v1.'+id;
function readReview(id){
  try{
    const r=JSON.parse(localStorage.getItem(storeKey(id)));
    if(r && Number.isInteger(r.level) && r.level>=1 && r.level<=9 && typeof r.memo==='string') return r;
  }catch{}
  return null;
}
function detail(p){
  const review=readReview(p.id);
  const choices=levels.map((v,i)=>`<option value="${i||''}" ${review?.level===i?'selected':''}>${i?'TRL '+i+' ':''}${v}</option>`).join('');
  const routes=[];
  for(const [c,b] of data.edges){
    if(c!==p.id && b!==p.id) continue;
    const other=papers.get(c===p.id?b:c);
    if(!visible(other)) continue;
    const rel=data.local?esc(data.evidence.find(x=>x.child===c&&x.parent===b)?.sources.join(' + ')):relation(p,other);
    if(el('external').checked && rel!=='重複なし') continue;
    routes.push(`<span class="path">${c===p.id?'引用先':'被引用元'} · ${rel}　${link(other)}</span>`);
  }
  const source=p.pdf?`<a href="${p.pdf}" target="_blank" rel="noopener">本文 ↗</a>`:'';
  return `<details><summary>${esc(p.year)} · ${['起点','直接','二次'][p.depth]}　<span class="cue">${p.review?'総説候補 / ':''}${esc(p.cue)}</span><br>${review?' · 手動 TRL '+review.level:''}${esc(p.title)}</summary>
  <p>${link(p)} ${source}</p><p>${esc(p.provenance)} ${esc(p.doi)} ${data.local?' · '+esc(p.eid)+' · Cited by '+esc(p.citations??'不明'):''}</p>
  <p>${esc(p.authors.map(a=>a.name).join(' · '))}</p>
  <p>${esc(p.source|| (p.abstract?'該当語なし':'抄録なし'))}　${esc(p.quote)}</p>
  <p>論文別の手動評価（このブラウザに保存）</p>
  <select class="level" aria-label="手動TRL">${choices}</select>
  <textarea class="memo" rows="3" maxlength="1200" aria-label="評価根拠" placeholder="対象技術・想定用途・試験環境・出典ページを記録">${esc(review?.memo)}</textarea>
  <button class="save" data-id="${p.id}">評価を保存</button> <span role="status"></span><p></p>
  <b>引用経路 ${routes.length}</b>${routes.join('')}</details>`;
}
function inspect(){
  const row=rows.find(r=>r.id===selected);
  if(!row){side.innerHTML='該当組織なし。条件を変更してください。'+(data.local?data.papers.filter(visible).map(detail).join(''):'');return;}
  const authors=[...row.authors.values()].sort((a,b)=>b.docs.size-a.docs.size);
  const docs=[...row.docs].filter(p=>!person||row.authors.get(person)?.docs.has(p.id)).sort((a,b)=>a.year-b.year);
  const series=new Map(), cues=new Map();
  for(const p of docs){
    series.set(p.year,(series.get(p.year)||0)+1);
    const key=p.review?'総説候補':p.cue;
    cues.set(key,(cues.get(key)||0)+1);
  }
  const peak=Math.max(...series.values());
  const bars=[...series].map(([y,n])=>`<div style="height:${Math.max(30,n*100/peak)}%">${n}<small>${esc(y||'?')}</small></div>`).join('');
  side.innerHTML=`<small>${esc(kind(row.type))}　/　${esc(row.country)}　/　${row.id}</small><h2>${esc(row.name)}</h2>
    <small>所属著者 ${authors.length} ID　·　数字は組織内の文献数</small>
    <div><button class="person" data-id="" aria-pressed="${!person}">全員</button>${authors.map(a=>`<button class="person" data-id="${a.id}" aria-pressed="${a.id===person}">${esc(a.name)} ${a.docs.size}</button>`).join('')}</div>
    <p>公表年別 · ${docs.length} 件（収録年のみ）</p><div class="track">${bars}</div>
    <p class="cue">${[...cues].map(([k,n])=>`${esc(k)} ${n}`).join('　')}</p>
    <small>語句は実証候補。TRL は原文を確認して手動で記録。</small>
    <p>手動評価：${docs.filter(p=>readReview(p.id)).length} / ${docs.length} 件</p>${docs.map(detail).join('')}`;
  side.scrollTop=0;
}
function render(){
  drawCitations(data.papers.filter(visible),data.edges,'年上限・総説条件を反映');
  const q=el('q').value.toLowerCase().trim();
  rows=summarize(data,{hide:el('hide').checked,external:el('external').checked,year:+el('year').value})
    .filter(r=>(!el('type').value||el('type').value===r.type) && [r.name,...Array.from(r.authors.values(),a=>a.name)].some(n=>n.toLowerCase().includes(q)));
  if(!rows.some(r=>r.id===selected)) selected=rows[0]?.id;
  person='';
  el('count').textContent=`組織比較　${rows.length} 組織`;
  el('list').innerHTML=rows.map(r=>`<button class="row org" data-id="${r.id}" aria-pressed="${r.id===selected}"><span>${esc(r.name)}<small>${esc(kind(r.type))} · ${esc(r.country)}</small></span><span>${r.authors.size}</span><span>${r.direct}</span><span>${r.second}</span><span>${r.follow.size}</span><span>${data.local?'—':r.independent.size}</span></button>`).join('');
  el('list').scrollTop=0;inspect();
}
function display(result){
  data=result;papers=new Map(data.papers.map(p=>[p.id,p]));selected='';
  el('q').value='';el('hide').checked=el('external').checked=false;
  el('type').innerHTML=option('','全種別')+[...new Set(Object.values(data.organizations).map(r=>r.type))].sort().map(t=>option(t,kind(t))).join('');
  el('year').innerHTML=option('','全期間')+[...new Set(data.papers.map(p=>p.year).filter(Boolean))].sort().map(y=>option(y,y+' 年まで')).join('');
  el('origin').textContent=data.origin;
  el('external').disabled=!!data.local;
  el('localInfo').textContent=data.local?`起点の Cited by：${data.papers[0].citations??'不明'} ｜ ${data.hybrid?'保存データ ＋ OpenAlex（DOI照合）':'保存集合内のみ'}`:'';
  el('seed').innerHTML=link(data.papers[0]);
  const n=f=>data.papers.filter(f).length;
  el('stats').innerHTML=[`取得全体 ${papers.size} 件`,`直接 ${n(p=>p.depth===1)}`,`二次のみ ${n(p=>p.depth===2)}`,`経路 ${data.edges.length}`,`抄録あり ${n(p=>p.abstract)}`,`所属全欠測 ${n(p=>!p.authors.some(a=>a.orgs.length))}`].map(x=>`<span>${x}</span>`).join('');
  el('toTrl').onclick=()=>{const key=crypto.randomUUID();try{sessionStorage.setItem(key,JSON.stringify(data));location.href='trl.html#'+key;}catch{el('status').textContent='容量不足です。TRL分析から保存集合を開いてください。';}return false;};
  el('results').hidden=false;render();
  el('status').textContent=data.warnings.join(' ');
}
async function load(sample){
  if(busy) return;
  busy=true;el('sc').disabled=true;el('results').hidden=true;el('status').textContent='引用関係と所属を集計中…';
  const ctl=new AbortController(),timer=setTimeout(()=>ctl.abort(),120000);
  const controls=[...el('query').elements];controls.forEach(e=>e.disabled=true);
  try{
    const response=await window.AtlasConnections.fetch('/api/lineage'+(sample?'/sample':''),{signal:ctl.signal,...(sample?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({doi:el('doi').value.trim()})})});
    const json=await response.json();if(!response.ok)throw new Error(json.detail||'取得失敗');
    if(sample)el('doi').value=json.papers[0].doi;
    display(json);
  }catch(e){el('status').textContent=e.message;}
  finally{el('sc').disabled=false;clearTimeout(timer);busy=false;controls.forEach(e=>e.disabled=false);}
}
function download(text,ext){
  const a=document.createElement('a');a.download='lineage-'+data.papers[0].id+'.'+ext;
  a.href=URL.createObjectURL(new Blob([text],{type:ext==='csv'?'text/csv':'application/json'}));
  a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);
}
el('json').onclick=()=>download(JSON.stringify({...data,reviews:data.papers.map(p=>({id:p.id,review:readReview(p.id)})).filter(x=>x.review)},null,2),'json');
el('csv').onclick=()=>{
  const table=[['組織','種別','国','著者ID数','直接','二次のみ','波及','外部','組織ID','起点','総説除外','外部限定','年上限','著者','資料'],
    ...rows.map(r=>[r.name,kind(r.type),r.country,r.authors.size,r.direct,r.second,r.follow.size,data.local?'—':r.independent.size,r.id,data.papers[0].id,el('hide').checked,el('external').checked,el('year').value,[...r.authors.values()].map(a=>a.name).join('; '),data.origin])];
  const cell=v=>'"'+String(v).replace(/^\s*[=+@-]/,"'$&").replaceAll('"','""')+'"';
  download('\ufeff'+table.map(r=>r.map(cell).join(',')).join('\r\n'),'csv');
};
el('list').onclick=e=>{
  const node=e.target.closest('.org');if(!node)return;
  document.querySelector('.org[aria-pressed=true]')?.setAttribute('aria-pressed','false');node.setAttribute('aria-pressed','true');
  selected=node.dataset.id;person='';inspect();if(innerWidth<=960)side.scrollIntoView();
};
side.onclick=e=>{
  const save=e.target.closest('.save');
  if(save){
    const form=save.closest('details'), level=Number(form.querySelector('.level').value);
    const memo=form.querySelector('.memo').value.trim(), key=storeKey(save.dataset.id);
    if(level&&!memo){save.nextElementSibling.textContent='根拠を入力してください。';return;}
    try{
      if(level)localStorage.setItem(key,JSON.stringify({level,memo,date:new Date().toISOString()}));
      else localStorage.removeItem(key);
    }catch{save.nextElementSibling.textContent='保存できませんでした。';return;}
    inspect();return;
  }
  const a=e.target.closest('.person');if(a){person=a.dataset.id;inspect();}};
el('filters').oninput=()=>{if(data)render()};
el('query').onsubmit=e=>{e.preventDefault();load(false)};
el('sample').onclick=()=>load(true);
let choices=[];
async function api(url,init){
  const response=await (init?.method==='POST' && url.startsWith('/api/lineage/local/')
    ? window.AtlasConnections.fetch(url,init) : fetch(url,init)), result=await response.json();
  if(!response.ok)throw Error(result.detail||'読み込めませんでした');
  return result;
}
async function sets(id=''){
  const result=await api('/api/status');
  el('sets').innerHTML=option('','保存済みから選択')+result.datasets.filter(d=>!d.is_demo).map(d=>option(d.id,`${d.name} · ${d.paper_count}件`)).join('');
  el('sets').value=id;
}
function filterRoots(){
  const q=el('findRoot').value.toLowerCase().trim();
  const matches=choices.filter(x=>[x.title,...x.ids].join(' ').toLowerCase().includes(q));
  el('roots').innerHTML=matches.slice(0,500).map(x=>option(x.key,`直接 ${x.count} ｜ ${x.year} ${x.title} ${x.ids.join(' ')}`)).join('');
  el('scRun').disabled=!matches.length;
}
async function local(action){
  if(busy)return;
  busy=true;el('sc').disabled=true;el('results').hidden=true;el('origin').textContent='';
  el('status').textContent='保存データを確認中…';
  try{
    if(action!=='run' && action!=='supplement'){
      el('choose').hidden=true;el('coverage').textContent='';
      if(action==='save'){
        const file=el('scFile').files[0];if(!file)throw Error('CSVを選択してください。');
        const body=new FormData();body.append('file',file);body.append('provider','scopus_csv');
        const saved=await api('/api/import',{method:'POST',body});await sets(saved.dataset.id);
      }
      if(!el('sets').value)throw Error('保存済みデータを選択してください。');
      const result=await api('/api/lineage/local/'+el('sets').value);
      choices=result.choices.sort((a,b)=>b.count-a.count);
      const s=result.stats;
      el('coverage').textContent=`対象 ${s.total} 件　参考文献IDあり ${s.references} 件　集合内の引用 ${s.matched} 本 ｜ 起点候補は検索結果の上位500件`;
      el('findRoot').value='';filterRoots();el('choose').hidden=false;el('status').textContent='';
    }else{
      const seed=el('roots').value, url='/api/lineage/local/'+el('sets').value;
      if(action==='supplement'){
        const doi=choices.find(x=>x.key===seed)?.doi;
        if(!doi)throw Error('補完には起点 DOI が必要です。');
        display(await api(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({seed,doi})}));
      }else display(await api(url+'?seed='+seed));
    }
  }catch(e){el('status').textContent=e.message;}
  finally{busy=false;el('sc').disabled=false;}
}
el('findRoot').oninput=filterRoots;
el('sets').onchange=()=>local('list');
el('scSave').onclick=()=>local('save');
el('supplement').onclick=()=>{
  const doi=choices.find(x=>x.key===el('roots').value)?.doi;
  if(!doi){el('coverage').textContent='DOI のある起点を選択してください。';return;}
  if(confirm(`OpenAlex に ${doi} と取得先の文献IDを送信します。CSV・メモは送信しません。補完しますか？`))local('supplement');
};
el('scRun').onclick=()=>local('run');
el('sets').disabled=true;el('scSave').disabled=true;
sets().catch(e=>el('coverage').textContent=e.message).finally(()=>{el('sets').disabled=false;el('scSave').disabled=false;});
if(location.hash){try{el('doi').value=decodeURIComponent(location.hash.slice(1));}catch{el('status').textContent='DOI を入力してください。';}}
else load(true);
})();

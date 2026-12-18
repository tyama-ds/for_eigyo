(()=>{
'use strict';
const $=id=>document.getElementById(id), esc=v=>String(v??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const {rate,median,topic,steps}=TRLModel;
let data,org=false,rows=[],focus,subset=[],model='google/gemma-3n-e4b';
const key=p=>'atlas.review.v1.'+p.id;
function manual(p){try{const r=JSON.parse(localStorage.getItem(key(p)));if(Number.isInteger(r?.level)&&r.level>=1&&r.level<=9&&typeof r.memo==='string')return r;}catch{} }
const name=p=>p.review?'総説':p.r.level?'TRL '+p.r.level:'未判定';
const med=ps=>median(ps.map(p=>p.r.level));
async function api(url,init){const res=await fetch(url,init),d=await res.json();if(!res.ok)throw Error(typeof d.detail==='string'?d.detail:'入力内容を確認してください');return d;}
async function run(fn){$('src').disabled=true;$('msg').textContent='処理中…';try{await fn();$('msg').textContent='';}catch(e){$('msg').textContent=e.message;}finally{$('src').disabled=false;}}
async function sets(id){const d=await api('/api/status');$('sets').replaceChildren(new Option('保存集合を選択',''),...d.datasets.filter(x=>!x.is_demo).map(x=>new Option(x.name,x.id)));$('sets').value=id||'';}
$('scSave').onclick=()=>run(async()=>{const file=$('scFile').files[0];if(!file)throw Error('CSVを選択してください');const body=new FormData();body.append('file',file);body.append('provider','scopus_csv');const d=await api('/api/import',{method:'POST',body});await sets(d.dataset.id);});
$('allTrl').onclick=()=>run(async()=>{if(!$('sets').value)throw Error('保存集合を選択してください');init(await api('/api/lineage/corpus/'+encodeURIComponent($('sets').value)));});
$('demo').onclick=()=>run(async()=>init(await api('/api/lineage/sample')));
function init(d){data=d;$('query').value='';$('origin').textContent=[d.origin,...(d.warnings||[])].join('　');
 for(const p of d.papers){p.tech=topic(p);p.orgs=[...new Set(p.authors.flatMap(a=>a.orgs))].map(id=>d.organizations[id]?.name||'所属不明');if(!p.orgs.length)p.orgs=['所属不明'];}
 draw();}
$('byOrg').onclick=()=>{org=true;draw()};$('byTech').onclick=()=>{org=false;draw()};$('query').oninput=()=>draw();
function draw(keep){if(!data)return;
 $('byOrg').setAttribute('aria-pressed',org);$('byTech').setAttribute('aria-pressed',!org);
 const q=$('query').value.trim().toLowerCase();
 for(const p of data.papers)p.r=rate(p,manual(p),p.ai);
 rows=data.papers.filter(p=>[p.title,p.tech,...p.orgs].join(' ').toLowerCase().includes(q));
 drawCitations(rows,data.edges,'検索結果全体',inspect);
 const ps=rows.filter(p=>!p.review),n=ps.filter(p=>p.r.level).length;
 $('metrics').textContent=`対象 ${rows.length} 件　 判定あり ${n}　 未判定 ${ps.length-n}　 総説 ${rows.length-ps.length}　 手動 ${ps.filter(p=>p.r.method==='手動').length}`;
 const groups=new Map(),years=new Map();
 function add(map,k,p){if(!map.has(k))map.set(k,[]);map.get(k).push(p);}
 for(const p of ps){const y=p.year||'年不明';add(years,y,p);for(const g of org?p.orgs:[p.tech]){if(!groups.has(g))groups.set(g,new Map());add(groups.get(g),y,p);}}
 const ys=[...years.keys()].sort();
 $('trend').innerHTML='<small>全体<br>中央値</small>'+ys.map(y=>{const v=med(years.get(y));return `<div style="text-align:center;min-width:52px">${v||'未'}<div style="height:${v*10+1}px;background:#198579"></div>${esc(y)}</div>`}).join('');
 const cells=[];
 $('grid').innerHTML='<thead><tr><th>'+(org?'所属組織':'技術要素')+'</th>'+ys.map(y=>`<th>${esc(y)}</th>`).join('')+'</tr></thead><tbody>'+[...groups].sort((a,b)=>b[1].size-a[1].size).map(([g,map])=>`<tr><td>${esc(g)}</td>`+ys.map(y=>{
 const a=map.get(y);if(!a)return '<td>–</td>';const v=med(a),label=`${g} / ${y}　判定 ${a.filter(p=>p.r.level).length} / ${a.length} 件`;
 return `<td><button class="heat ${v>=5?'deep':v>=3?'mid':v?'':'unknown'}" title="${esc(label)}" data-i="${cells.push([label,a])-1}">${v||'未'}</button></td>`;}).join('')+'</tr>').join('')+'</tbody>';
 $('grid').onclick=e=>{const b=e.target.closest('.heat');if(!b)return;$('grid').querySelector('.selected')?.classList.remove('selected');b.classList.add('selected');show(...cells[b.dataset.i]);if(innerWidth<=960)$('label').scrollIntoView();};
 show('対象論文',rows,keep);}
function link(p,prefix=''){return `<button data-paper="${esc(p.id)}">${esc(prefix)} ${esc(p.year)} · ${name(p)}　${esc(p.title)}</button>`;}
function show(label,items,keep){subset=items;$('label').textContent=label;$('list').innerHTML=items.map(p=>link(p)).join('');$('list').scrollTop=0;inspect(keep||items[0]);}
for(const id of ['list','flow'])$(id).onclick=e=>{const b=e.target.closest('[data-paper]');if(b){inspect(data.papers.find(p=>p.id===b.dataset.paper));if(innerWidth<=960)$('proof').scrollIntoView();}};
function inspect(p){focus=p;$('flow').replaceChildren();if(!p){$('proof').textContent='該当なし';return;}
 const r=p.r,m=manual(p),text=p.excerpt||p.quote||'',doi=(p.doi||'').replace(/^https?:\/\/(dx\.)?doi.org\//i,'');
 $('proof').innerHTML=`<small>${esc(p.year)}　${esc(p.tech)}</small><h2>${esc(p.title)}</h2><p>${esc(p.orgs.join(' / '))}</p>
 ${doi?`<a target="_blank" rel="noopener" href="https://doi.org/${esc(encodeURI(doi))}">DOI 原文 ↗</a>`:''}
 <hr><b>${name(p)}　/　${r.method}</b>　${m&&!p.review?'根拠メモあり':'未確認の候補'}
 <blockquote>${esc(r.quote||p.quote||'実証条件を示す抜粋なし')}</blockquote>
 <p>${esc(r.reason||p.cue)}</p>次に確認：${esc(r.gap||steps[r.level])}
 <details><summary>${p.excerpt?'抄録'+(p.excerpt_cut?'（先頭5,000文字）':''):'収録された抜粋のみ'}</summary>${esc(text)}</details>
 ${p.review?'総説は集計対象外です。':`<select id="editLevel" aria-label="手動判定"><option value="">手動判定を解除</option>${Array.from({length:9},(_,i)=>`<option value="${i+1}">TRL ${i+1}</option>`).join('')}</select>
 <textarea id="note" placeholder="対象・試験環境・測定結果・原文のページ等（必須）">${esc(m?.memo)}</textarea><button id="saveTrl">このブラウザに保存</button>
 <details><summary>ローカルLLMで推定</summary>LM Studio（127.0.0.1:1234）にタイトルと上記の抄録または抜粋を送ります。推定はこの画面限り。手動優先。<input id="model" value="${esc(model)}"><button id="ai" ${text.length<12||m?'disabled':''}>この論文を推定</button></details><p role="status" id="result"></p>`}`;
 if(!p.review){$('editLevel').value=m?.level||'';
 $('saveTrl').onclick=()=>{const level=+$('editLevel').value,memo=$('note').value.trim();if(level&&!memo){$('result').textContent='根拠が必要です';return;}
 try{if(level)localStorage.setItem(key(p),JSON.stringify({level,memo,date:new Date().toISOString()}));else if(m&&confirm('手動判定を解除しますか？'))localStorage.removeItem(key(p));else return;}catch{$('result').textContent='保存できません';return;}draw(p);};
 $('ai').onclick=async e=>{const btn=e.target;btn.disabled=true;model=$('model').value;$('result').textContent='推定中…';try{p.ai=await api('/api/trl/estimate',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({title:p.title,text,model})});if(focus===p)draw(p);}catch(err){if(focus===p)$('result').textContent=err.message;}finally{btn.disabled=false;}};}
 const edges=data.edges.filter(([a,b])=>a===p.id||b===p.id);
 $('flow').innerHTML='<p>引用は技術継承を保証しません。検索範囲外も表示します。</p>'+(edges.map(([a,b])=>{const child=b===p.id,other=data.papers.find(x=>x.id===(child?a:b));return other?link(other,child?'被引用 →':'引用元 ←'):'';}).join('')||'集合内の引用関係なし');}
$('export').onclick=()=>{const lines=[['ID','タイトル','年','技術','所属','TRL','方法','根拠','理由','次の確認','DOI'],...subset.map(p=>[p.id,p.title,p.year,p.tech,p.orgs.join(';'),name(p),p.r.method,p.r.quote||p.quote,p.r.reason,p.r.gap||steps[p.r.level],p.doi])];
 const csv=lines.map(l=>l.map(v=>'"'+String(v??'').replace(/^\s*[=+@-]/,"'$&").replaceAll('"','""')+'"').join(',')).join('\r\n');const a=document.createElement('a');a.download='TRL.csv';a.href=URL.createObjectURL(new Blob(['\ufeff',csv],{type:'text/csv'}));a.click();setTimeout(()=>URL.revokeObjectURL(a.href),3000);};
run(async()=>{const k=location.hash.slice(1),saved=k&&sessionStorage.getItem(k);init(saved?JSON.parse(saved):await api('/api/lineage/sample'));await sets();});
})();
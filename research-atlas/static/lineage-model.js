"use strict";
function relation(a,b){
  const left=a.authors, right=b.authors;
  const ids=new Set(left.map(x=>x.id).filter(Boolean));
  const orgs=new Set(left.flatMap(x=>x.orgs));
  if(right.some(x=>ids.has(x.id))) return '著者重複';
  if(right.some(x=>x.orgs.some(id=>orgs.has(id)))) return '所属重複';
  if(!left.length || !right.length || [...left,...right].some(x=>!x.id || !x.orgs.length)) return '不明';
  return '重複なし';
}
function summarize(data,{hide,year,external}){
  const rows=new Map(), papers=new Map();
  for(const p of data.papers){
    if((hide && p.review && p.depth) || (year && (!p.year || p.year>year))) continue;
    papers.set(p.id,p);
    for(const a of p.authors) for(const id of a.orgs){
      if(!rows.has(id)) rows.set(id,{id,...data.organizations[id],docs:new Set(),
        authors:new Map(),follow:new Set(),independent:new Set(),unknown:new Set(),direct:0,second:0});
      const row=rows.get(id);
      if(!row.docs.has(p)){
        row.docs.add(p);
        if(p.depth===1) row.direct++;
        if(p.depth===2) row.second++;
      }
      if(a.id){
        if(!row.authors.has(a.id)) row.authors.set(a.id,{...a,docs:new Set()});
        row.authors.get(a.id).docs.add(p.id);
      }
    }
  }
  for(const [child,parent] of data.edges){
    const a=papers.get(child), b=papers.get(parent);
    if(!a || b?.depth!==1) continue;
    const type=relation(a,b);
    for(const id of new Set(b.authors.flatMap(x=>x.orgs))){
      const row=rows.get(id);
      if(type==='重複なし') row.independent.add(child);
      if(type==='不明') row.unknown.add(child);
      if(!external || type==='重複なし') row.follow.add(child);
    }
  }
  return [...rows.values()].sort((a,b)=>b.direct-a.direct || b.follow.size-a.follow.size || b.second-a.second || a.name.localeCompare(b.name));
}
if(typeof module!=='undefined') module.exports={relation,summarize};

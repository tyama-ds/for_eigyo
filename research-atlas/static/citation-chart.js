function citationGraph(papers, edges, root) {
  const docs = new Map(papers.map(p => [p.id,p]));
  const counts = new Map(), children = new Map();
  for (const p of docs.values()) {
    const year = p.year || '不明';
    counts.set(year,(counts.get(year)||0)+1);
    children.set(p.id,new Set());
  }
  for (const [child,parent] of edges) {
    if (child!==parent && docs.has(child)) children.get(parent)?.add(child);
  }
  const start = docs.has(root) ? root : [...docs.keys()].find(k=>children.get(k).size) ?? docs.keys().next().value;
  const first = [...(children.get(start)||[])];
  const second = new Set(), links = first.map(id=>[start,id]);
  for (const id of first) for (const next of children.get(id)) {
    if (next===start || children.get(start).has(next)) continue;
    second.add(next);
    links.push([id,next]);
  }
  const years = [...counts].sort(([a],[b])=>String(a).localeCompare(String(b)));
  return {years,columns:[docs.size?[start]:[], first, [...second]],links,docs,children};
}
if (typeof module!=='undefined') module.exports=citationGraph;

function drawCitations(papers,edges,scope,selectPaper) {
  const host=document.getElementById('citationChart');
  host.replaceChildren();
  function add(parent,tag,cls,text='') {
    const node=document.createElement(tag);
    node.className=cls;
    node.textContent=text;
    parent.append(node);
    return node;
  }
  const original=papers.find(p=>p.depth===0)?.id;
  const graph=citationGraph(papers,edges,original);
  const {years,docs,children}=graph;
  const top=add(host,'div','cc-top');
  const stats=add(top,'div','cc-stats');
  add(stats,'h2','','論文数の年次推移');
  add(stats,'div','cc-caption',`${scope} · ${docs.size} 件（総説を含む場合あり）`);
  const bars=add(top,'div','cc-bars');
  const peak=Math.max(1,...years.map(y=>y[1]));
  for(const [year,n] of years){
    const bar=add(bars,'div','cc-bar');
    add(bar,'strong','',n);
    add(bar,'div','cc-fill').style.height=Math.max(2,65*n/peak)+'px';
    add(bar,'span','',year);
  }
  const controls=add(host,'div','cc-controls');
  add(controls,'h2','','研究の系譜');
  const choose=add(controls,'select','');
  choose.setAttribute('aria-label','フローの起点論文');
  const ids=[...children].filter(([,kids])=>kids.size).map(([id])=>id);
  if(original && !children.get(original).size) ids.unshift(original);
  if(!ids.length){add(host,'div','cc-caption','対象内に照合できる引用経路がありません。');return;}
  for(const id of ids){
    const p=docs.get(id);
    choose.add(new Option(`${p.year||'年不明'} · ${p.title}`,id));
  }
  choose.value=graph.columns[0][0];
  const prev=add(controls,'button','','← 前');
  const page=add(controls,'span','cc-page');
  const next=add(controls,'button','cc-next','次 →');
  add(host,'div','cc-caption','矢印は引用された論文 → 引用した論文。技術継承を示すものではありません。最短距離の異なる列間のみ表示。');
  const scroll=add(host,'div','cc-scroll');
  const stage=add(scroll,'div','cc-stage');
  const detail=add(host,'div','cc-detail');
  let current=graph, offset=0;
  const size=6;
  function paint(){
    stage.replaceChildren();
    const {columns,links}=current;
    const total=Math.max(1,Math.ceil(links.length/size));
    prev.disabled=!offset;
    next.disabled=offset+1>=total;
    page.textContent=`${offset+1} / ${total}　全 ${links.length} 辺`;
    const first=new Set(columns[1]);
    const ordered=links.slice(columns[1].length).concat(links.slice(0,columns[1].length));
    const chunk=ordered.slice(offset*size,(offset+1)*size);
    const middle=new Set(), last=new Set();
    for(const [from,to] of chunk){
      if(first.has(to)) middle.add(to);
      else { middle.add(from); last.add(to); }
    }
    const shown=[columns[0],[...middle],[...last]];
    const height=Math.max(2,middle.size,last.size)*72;
    stage.style.height=(height+38)+'px';
    const ns='http://www.w3.org/2000/svg';
    const svg=document.createElementNS(ns,'svg');
    svg.setAttribute('viewBox',`0 0 1000 ${height}`);
    svg.setAttribute('preserveAspectRatio','none');
    svg.setAttribute('aria-hidden','true');
    stage.append(svg);
    const coords=new Map();
    let active;
    shown.forEach((group,i)=>{
      const x=i*365;
      const header=add(stage,'div','cc-head',`${['起点','直接引用','二次引用'][i]}　${columns[i].length} 件`);
      header.style.left=x/10+'%';
      group.forEach((id,j)=>{
        const p=docs.get(id), y=(j+.5)*height/group.length;
        coords.set(id,[x,y]);
        const node=add(stage,'button','cc-node');
        node.style.left=x/10+'%';node.style.top=(38+y-30)+'px';
        const label=p.review?'総説':p.r?.level?'TRL '+p.r.level:p.cue||'未判定';
        add(node,'strong','',`${p.year||'年不明'}  ·  ${label}`);
        add(node,'span','',p.title);
        node.title=p.title;
        function highlight(){
          active?.setAttribute('aria-pressed','false');
          active=node;active.setAttribute('aria-pressed','true');
          detail.textContent=`${p.year||'年不明'} ｜ ${p.title}　${p.r?.quote||p.quote||''}`;
        }
        node.onclick=()=>{highlight();selectPaper?.(p);};
        if(!i) highlight();
      });
    });
    for(const id of middle) {
      if(!chunk.some(([,to])=>to===id))chunk.push([columns[0][0],id]);
    }
    for(const [a,b] of chunk){
      const [x,y]=coords.get(a),[u,v]=coords.get(b);
      const path=document.createElementNS(ns,'path');
      path.setAttribute('class','cc-link');
      path.setAttribute('d',`M${x+270} ${y} C${x+322} ${y} ${u-52} ${v} ${u-4} ${v} m-7 -5 l7 5 -7 5`);
      svg.append(path);
    }
  }
  prev.onclick=()=>{offset--;paint();};
  next.onclick=()=>{offset++;paint();};
  choose.onchange=()=>{current=citationGraph(papers,edges,choose.value);offset=0;paint();};
  paint();
}

"""Local citation links: exact identifiers, not similarity or citation counts."""
import hashlib
import re
from collections import defaultdict
from fastapi import HTTPException
from .bibliography import normalize_doi, normalize_reference_id


def token(prefix, value):
    return prefix + hashlib.sha256(value.encode()).hexdigest()[:32]


def identifiers(p):
    aliases = p.get('aliases') or {}
    for value in [p.get('doi'), *aliases.get('dois', [])]:
        if value and (doi := normalize_doi(value)):
            yield 'doi:' + doi
    for value in [p.get('id'), *aliases.get('eids', [])]:
        if value and (eid := normalize_reference_id(value)) and eid.startswith('2-s2.0-'):
            yield eid


def category(name):
    for kind, pattern in [('company',r'\b(?:ltd|inc|corporation|gmbh|corp)\b|株式会社'),
                          ('education',r'\buniversity\b|大学'),
                          ('facility',r'national laboratory|研究所'),
                          ('government',r'ministry of|政府')]:
        if re.search(pattern, name, re.I):
            return kind
    return '未分類'


def convert(p, key, depth, orgs, describe) -> dict:
    authors = []
    for a in p.get('authors', []):
        aid = a.get('id') or ''
        known = aid.startswith(('scopus:', 'orcid:'))
        authors.append(dict(id=token('A', aid) if known else '', name=a.get('name',''),
                            original_id=aid if known else '', orgs=[]))
    # Unmapped affiliations contribute to organization counts, not author IDs.
    mapped = set()
    def assign(author, name):
        norm = ' '.join(name.casefold().split())
        oid = token('I', norm)
        orgs.setdefault(oid, dict(name=name, type=category(name), country='—'))
        if oid not in author['orgs']:
            author['orgs'].append(oid)
        mapped.add(norm)
    for author, raw in zip(authors, p.get('authors', [])):
        for name in raw.get('affiliations', []):
            assign(author, name)
    for name in p.get('affiliations', []):
        if ' '.join(name.casefold().split()) not in mapped:
            authors.append(dict(id='', name='著者対応不明', orgs=[]))
            assign(authors[-1], name)
    info = describe({'title': p['title'], 'type':(p.get('document_type') or '').lower(),
                     'local_text': p.get('abstract') or ''})
    return dict(id=key, title=p['title'], doi=p.get('doi',''), year=p.get('year'),
                eid=next((x for x in identifiers(p) if x.startswith('2-s2.0-')), ''),
                citations=p.get('citations'), providers=p.get('providers', []),
                citation_source=p.get('citation_source',''), authors=authors, depth=depth, **info)


def build(dataset, seed, describe, fetch=None) -> dict:
    docs = dataset['papers']
    if not docs or len(docs)>20000:
        raise HTTPException(422, '研究系譜は1～20,000件のデータが対象です。')
    records = {token('L', dataset['id']+':'+str(i)+':'+p['id']):p for i,p in enumerate(docs)}
    index = defaultdict(set)
    for key,p in records.items():
        for ident in identifiers(p):
            index[ident].add(key)
    children = defaultdict(dict)
    ref_docs = ambiguous = 0
    for child,p in records.items():
        refs = p.get('references') or []
        ref_docs += bool(refs)
        for ref in refs:
            # One reference can support at most one edge, even with multiple IDs.
            hits = [ident for ident in identifiers(ref) if ident in index]
            targets = {key for ident in hits for key in index[ident]}
            if len(targets) > 1:
                ambiguous += 1
            elif targets and child not in targets:
                parent = next(iter(targets))
                children[parent].setdefault(child, hits[0])
    stats = dict(total=len(docs), references=ref_docs, ambiguous=ambiguous,
                 matched=sum(map(len,children.values())))
    if seed is None:
        orgs = {}
        papers = [convert(p, key, None, orgs, describe) for key,p in records.items()]
        return dict(local=True, corpus=True, origin='保存集合 / '+dataset['name'],
                    papers=papers, organizations=orgs, stats=stats,
                    edges=[[c,p] for p, group in children.items() for c in group],
                    warnings=[f'曖昧な参照 {ambiguous} 件を除外'] if ambiguous else [])
    if not seed:
        return dict(stats=stats, choices=[dict(key=k,title=p['title'],year=p['year'],
                    ids=list(identifiers(p)), doi=p.get('doi',''), count=len(children.get(k,{}))) for k,p in records.items()])
    if seed not in records:
        raise HTTPException(404, '起点を選び直してください。')
    public: dict[str, dict] = {}
    matched: dict[str, dict] = {}
    remote_edges = {}
    orgs = {}
    origin = 'ローカル / ' + dataset['name']
    warnings = ['所属表記の揺れがあるため外部判定は無効です。CSVの機関種別は推定です。']
    if ambiguous:
        warnings.append(f'保存集合全体で参照先が複数候補になった参考文献 {ambiguous} 件を引用集計から除外しました。')
    if fetch:
        remote = fetch(records[seed].get('doi'))
        origin += ' ＋ ' + remote['origin']
        warnings.extend(remote['warnings'])
        orgs.update(remote['organizations'])
        remap = {}
        for i, paper in enumerate(remote['papers']):
            wid = paper['id']
            doi = normalize_doi(paper.get('doi'))
            matches = index.get('doi:' + doi, set()) if doi else set()
            if len(matches)>1:
                raise HTTPException(422, '同じ DOI に複数の保存論文があるため統合できません。')
            key = next(iter(matches), wid)
            if i == 0 and key != seed:
                raise HTTPException(502, '起点 DOI が一致しません。')
            remap[wid] = key
            if key in records:
                matched.setdefault(key, paper)
            else:
                public[key] = paper
        for child,parent in remote['edges']:
            c, p = remap[child], remap[parent]
            if c != p:
                remote_edges[c,p] = [child,parent]
                children[p].setdefault(c, None)
    depths = {seed:0}
    edges, evidence = [], []
    for parent in [seed, *children.get(seed,{})]:
        for child,match in children.get(parent,{}).items():
            if child != seed:
                depths.setdefault(child, depths[parent]+1)
                edges.append([child,parent])
                pair = remote_edges.get((child,parent))
                sources = (['local'] if match else []) + (['OpenAlex'] if pair else [])
                evidence.append(dict(child=child, parent=parent, identifier=match,
                                     openalex=pair, sources=sources))
    papers = []
    for key,depth in depths.items():
        if key in public:
            paper = dict(public[key], depth=depth, provenance='OpenAlex')
        else:
            paper = convert(records[key],key,depth,orgs,describe)
            paper['provenance'] = '保存データ'
            if key in matched:
                other = matched[key]
                paper['provenance'] += ' ＋ OpenAlex'
                paper['openalex_id'] = other['id']
                if not any(a['orgs'] for a in paper['authors']) and other['authors']:
                    paper['original_authors'] = paper['authors']
                    paper['authors'] = other['authors']
                    paper['provenance'] += '（著者・所属はOpenAlex）'
                if not paper['abstract'] and other['abstract']:
                    for field in ('abstract','cue','quote','source','excerpt','excerpt_cut'):
                        if field in other:
                            paper[field] = other[field]
                    paper['source'] = 'OpenAlex 抄録 ' + paper['source']
        papers.append(paper)
    if not edges:
        warnings.append('直接引用を照合できません。被引用ゼロを意味しません。')
    used = {o for p in papers for a in p['authors'] for o in a['orgs']}
    return dict(local=True, hybrid=bool(fetch), origin=origin, stats=stats, papers=papers,
                organizations={k:orgs[k] for k in sorted(used)}, edges=edges,
                evidence=evidence, warnings=warnings)

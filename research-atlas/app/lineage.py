"""OpenAlex forward citation graph. Affiliation belongs to an authorship."""
import json
import re
from pathlib import Path

from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app import connection_settings

router = APIRouter(prefix='/api/lineage')

CUES = [
    ('製造・規格', r'certification|standard compliance|mass production|量産|規格適合'),
    ('運用環境', r'field trials?|real.world testing|in.service testing|実運用|公道試験'),
    ('実車', r'actual vehicle|real vehicle|integrated (?:into|on) (?:a |an )?(?:vehicle|car)|vehicle integration|実車'),
    ('ベンチ', r'test bench|test.bed|benchtop|bench test|試験台'),
    ('試作・実験', r'prototype|experimentally|experimental (?:results|validation|setup)|試作|実験'),
    ('シミュレーション', r'simulat(?:ion|ed)|シミュレーション'),
    ('原理・モデル', r'theoretical|analytical model|mathematical model|理論'),
]


def describe(work):
    index = work.get('abstract_inverted_index') or {}
    words = sorted((pos, word) for word, positions in index.items() for pos in positions)
    text = work.get('local_text') or ' '.join(word for _, word in words)
    title = work.get('title') or ''
    review = work.get('type') == 'review' or bool(re.search(
        r'\b(review|survey|overview|meta-analysis)\b|総説|動向調査', title, re.I))
    info = dict(excerpt=text[:5000], excerpt_cut=len(text)>5000, abstract=bool(text), review=review, cue='未判定', quote='', source='')
    for label, pattern in CUES:
        match = re.search(pattern, text, re.I)
        if match:
            snippet = text[max(0, match.start()-55):match.end()+70]
            info.update(cue=label, quote=snippet, source='抄録の語句')
            break
    return info


def ident(value, kind):
    key = (value or '').rsplit('/', 1)[-1]
    return key if re.fullmatch(kind + '[0-9]+', key) else ''


def graph(seed, direct, second):
    papers, organizations, edges = {}, {}, set()
    root = ident(seed['id'], 'W')
    for depth, batch in enumerate(([seed], direct, second)):
        targets = {root} if depth == 1 else {p['id'] for p in papers.values() if p['depth'] == 1}
        for x in batch:
            key = ident(x['id'], 'W')
            if not key:
                raise ValueError('OpenAlex の論文IDが不正です。')
            if depth:
                refs = {ident(r, 'W') for r in x['referenced_works']} & targets - {key}
                if not refs or key == root:
                    continue
                edges.update((key, r) for r in refs)
            if key in papers:
                continue
            authors = []
            for row in x['authorships']:
                author = row['author']
                orgs = set()
                for item in row['institutions']:
                    oid = ident(item.get('id'), 'I')
                    if oid:
                        orgs.add(oid)
                        organizations[oid] = dict(name=item.get('display_name') or oid,
                                                  type=item.get('type') or 'unknown',
                                                  country=item.get('country_code') or '—')
                authors.append(dict(id=ident(author.get('id'), 'A'), orgs=sorted(orgs),
                                    name=author.get('display_name') or row.get('raw_author_name') or '不明'))
            papers[key] = dict(id=key, title=x.get('title') or key, doi=x.get('doi') or '',
                               year=x.get('publication_year'), depth=depth, authors=authors, **describe(x))
    return dict(papers=list(papers.values()), organizations=organizations, edges=sorted(edges))


@router.get('/sample')
def sample():
    return json.loads(Path(__file__).with_name('lineage_ev.json').read_text(encoding='utf-8'))


API = 'https://api.openalex.org/works'
FIELDS = 'id,title,type,publication_year,doi,authorships,referenced_works,abstract_inverted_index'


class Query(BaseModel):
    doi: str = Field(max_length=255)


def collect(client, ids, pages, stage, warnings):
    if not ids:
        return []
    found = {}
    for page in range(1, pages + 1):
        response = client.get(API, params={'filter': 'cites:' + '|'.join(sorted(ids)),
                              'select': FIELDS, 'per_page': 100, 'page': page})
        data = response.raise_for_status().json()
        total = data['meta']['count']
        for work in data['results']:
            found[work['id']] = work
        if len(found) >= total or len(data['results']) < 100:
            break
    if len(found) != total:
        warnings.append(f'{stage}：{total}件中{len(found)}件のみ取得。以降も部分集計です。')
    return list(found.values())


@router.post('')
def explore(query: Query):
    doi = re.sub(r'^https?://(?:dx\.)?doi\.org/', '', query.doi.strip(), flags=re.I)
    if not re.fullmatch(r'10\.\d{4,9}/[^\s?#]+', doi) or '..' in doi.split('/'):
        raise HTTPException(422, '論文の DOI を入力してください。')
    warnings = []
    try:
        with connection_settings.http_client(API, timeout=15) as client:
            response = client.get(API + '/https://doi.org/' + quote(doi, safe='/'), params={'select': FIELDS})
            if response.status_code == 404:
                raise HTTPException(404, 'OpenAlex に起点論文が見つかりません。')
            seed = response.raise_for_status().json()
            key = ident(seed['id'], 'W')
            if not key or (seed.get('doi') or '').lower() != 'https://doi.org/' + doi.lower():
                raise ValueError('DOI mismatch')
            direct = collect(client, {key}, 1, '直接', warnings)
            ids = {ident(x['id'], 'W') for x in direct if seed['id'] in x['referenced_works']}
            if '' in ids or len(ids) != len(direct):
                raise ValueError('Invalid direct edges')
            second = collect(client, ids, 5, '二次', warnings)
            result = graph(seed, direct, second)
            if len(result['papers']) != len({x['id'] for x in [seed, *direct, *second]}):
                warnings.append('引用関係を確認できない文献を除外しました。')
    except httpx.HTTPStatusError as exc:
        raise HTTPException(502, f'OpenAlex HTTP {exc.response.status_code}。時間を置いて再試行してください。') from exc
    except (httpx.HTTPError, KeyError, ValueError, TypeError, AttributeError) as exc:
        raise HTTPException(502, 'OpenAlex の通信または書誌データの確認に失敗しました。') from exc
    return dict(result, warnings=warnings, origin='OpenAlex / ' + datetime.now(timezone.utc).isoformat(timespec='minutes'))

class Supplement(Query):
    seed: str = Field(pattern=r'^L[a-f0-9]{32}$')


@router.post('/local/{dataset_id}')
def supplement(dataset_id: str, body: Supplement):
    return _local(dataset_id, body.seed, body.doi)


@router.get('/local/{dataset_id}')
def local_graph(dataset_id: str, seed: str = ''):
    return _local(dataset_id, seed, None)


@router.get('/corpus/{dataset_id}')
def trl_corpus(dataset_id: str):
    return _local(dataset_id, None, None)


def _local(dataset_id, seed, consent):
    from . import storage
    from .local_lineage import build
    try:
        meta = storage.read('datasets', dataset_id, include_papers=False)
        if meta.get('paper_count', 0) > 20000:
            raise HTTPException(422, '研究系譜は2万件まで。CSVを分けてください。')
        dataset = storage.read('datasets', dataset_id)
    except KeyError as exc:
        raise HTTPException(404, '保存データが見つかりません。') from exc
    def fetch(doi):
        if not doi or doi != consent:
            raise HTTPException(422, '起点 DOI を確認してください。')
        return explore(Query(doi=doi))
    return build(dataset, seed, describe, fetch if consent is not None else None)

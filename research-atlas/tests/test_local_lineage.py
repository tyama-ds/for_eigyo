from pathlib import Path
from fastapi.testclient import TestClient
from app.main import app


def test_scopus_saved(tmp_path, monkeypatch):
    monkeypatch.setenv('ATLAS_DATA_DIR', str(tmp_path))
    client = TestClient(app)
    raw = Path('docs/scopus-demo.csv').read_bytes().replace(b'6,Article', b'6,Review')
    upload = client.post('/api/import', files={'file': ('demo.csv', raw)})
    assert upload.status_code == 200
    url = '/api/lineage/local/' + upload.json()['dataset']['id']
    r = client.get(url)
    assert r.status_code == 200
    choices = r.json()['choices']
    assert len(choices) == 4
    g = client.get(url, params={'seed':choices[0]['key']}).json()
    assert [p['depth'] for p in g['papers']] == [0,1,2]
    a,b,c = g['papers']
    assert g['edges'] == [[b['id'],a['id']],[c['id'],b['id']]]
    assert b['review']
    assert a['citations'] == 97 and b['cue'] == 'ベンチ'
    assert len(g['organizations']) == 2
    assert b['authors'][0]['id'] == c['authors'][0]['id']
    empty = client.get(url, params={'seed':choices[3]['key']}).json()
    assert not empty['edges'] and empty['warnings']
    assert client.get(url, params={'seed':'bad'}).status_code == 404


def test_opt_in_union(tmp_path, monkeypatch):
    from app import lineage
    monkeypatch.setenv('ATLAS_DATA_DIR', str(tmp_path))
    client = TestClient(app)
    raw = Path('docs/scopus-demo.csv').read_bytes()
    ds = client.post('/api/import', files={'file': ('demo.csv', raw)}).json()['dataset']['id']
    calls = []

    def lookup(query):
        calls.append(query.doi)
        papers = [dict(id='W'+str(i), doi='https://doi.org/10.1234/'+suffix,
                       authors=[], title='OpenAlex', year=2023, abstract=False)
                  for i, suffix in enumerate(('coil','BENCH','extra'))]
        return dict(papers=papers, edges=[['W1','W0'],['W2','W1']],
                    organizations={}, origin='OpenAlex', warnings=[])

    monkeypatch.setattr(lineage, 'explore', lookup)
    url = '/api/lineage/local/' + ds
    seed = client.get(url).json()['choices'][0]['key']
    before = client.get(url, params={'seed':seed}).json()
    assert not calls
    response = client.post(url, json={'seed': seed, 'doi':'10.1234/coil'})
    assert response.status_code == 200
    g = response.json()
    assert calls == ['10.1234/coil']
    assert len(g['papers']) == 4 and len(g['edges']) == 3
    assert g['papers'][0]['citations'] == 97
    assert g['papers'][1]['title'] == 'Demo bench'
    assert g['evidence'][0]['sources'] == ['local','OpenAlex']
    assert client.get(url, params={'seed':seed}).json() == before
    assert client.post(url, json={'seed':seed,'doi':'10.1234/other'}).status_code == 422
    assert len(calls) == 1


def test_joint_reference_resolution():
    from app.local_lineage import build
    papers: list[dict] = [dict(id='2-s2.0-'+str(i), doi='10.1234/'+str(i), title=str(i), year=2022)
              for i in range(3)]
    dataset = dict(id='example', papers=papers)
    ref = dict(doi='10.1234/0', id='2-s2.0-1')
    papers[2]['references'] = [ref]
    stats = build(dataset, '', None)['stats']
    assert stats['matched'] == 0
    assert stats['ambiguous'] == 1
    ref['id'] = '2-s2.0-0'
    assert build(dataset, '', None)['stats']['matched'] == 1
    papers[1]['doi'] = papers[0]['doi']
    assert build(dataset, '', None)['stats']['matched'] == 0

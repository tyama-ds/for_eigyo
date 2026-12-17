from fastapi.testclient import TestClient
from app.main import app

client = TestClient(app)


def test_ev_snapshot():
    response = client.get('/api/lineage/sample')
    assert response.status_code == 200
    graph = response.json()
    assert len(graph['papers']) == 237
    assert len(graph['edges']) == 246
    assert sum(p['depth'] == 1 for p in graph['papers']) == 33
    assert sum(p['depth'] == 2 for p in graph['papers']) == 203
    assert len(graph['organizations']) == 283
    assert len({a['id'] for p in graph['papers'] for a in p['authors'] if a['id']}) == 762
    assert sum(p['abstract'] for p in graph['papers']) == 211
    assert '90.6 kW' in graph['papers'][0]['quote']


def test_invalid():
    assert client.post('/api/lineage', json={'doi':'not-a-doi'}).status_code == 422


def test_forward(monkeypatch):
    from app import connection_settings
    import httpx
    def paper(i, refs):
        return dict(id=f'W{i}', authorships=[], referenced_works=refs,
                    title='A review', doi='https://doi.org/10.1234/x')
    def serve(request):
        flt = request.url.params.get('filter')
        if not flt:
            return httpx.Response(200, json=paper(1, []))
        rows = [paper(2,['W1'])] if flt == 'cites:W1' else [paper(3,['W2'])]
        return httpx.Response(200, json={'results':rows,'meta':{'count':1}})
    monkeypatch.setattr(connection_settings,'http_client',lambda *a,**kw: httpx.Client(transport=httpx.MockTransport(serve)))
    result = client.post('/api/lineage',json={'doi':'10.1234/x'})
    assert result.status_code == 200
    assert result.json()['edges'] == [['W2','W1'],['W3','W2']]
    assert result.json()['papers'][1]['review']

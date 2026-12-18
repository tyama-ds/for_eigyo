from fastapi.testclient import TestClient
from app.main import app
from pathlib import Path


def test_dataset(tmp_path,monkeypatch):
    monkeypatch.setenv('ATLAS_DATA_DIR',str(tmp_path))
    client=TestClient(app)
    ds=client.post('/api/import',files={'file':('sample.csv',Path('docs/scopus-demo.csv').read_bytes())}).json()['dataset']['id']
    r=client.get('/api/lineage/corpus/'+ds)
    assert r.status_code==200
    data=r.json()
    assert len(data['papers'])==4 and len(data['edges'])==2
    assert data['papers'][1]['excerpt']=='test bench'
    assert data['papers'][3]['excerpt']==''
    seed=client.get('/api/lineage/local/'+ds).json()['choices'][0]['key']
    assert data['papers'][0]['id']==seed


def test_grounding(monkeypatch):
    from app import trl
    import json
    client=TestClient(app)
    text='We measured the prototype on a laboratory test bench.'
    body=dict(model='tiny', title='coil',text=text)
    reply=dict(level=4,quote=text,reason='実験室で測定',gap='実環境の性能')
    monkeypatch.setattr(trl,'ask',lambda q:json.dumps(reply))
    def post():return client.post('/api/trl/estimate',json=body)
    assert post().json()['level']==4
    reply['gap']='次の確認'
    assert post().json()['gap']==''
    for invalid in [8,9,True,4.5]:
        reply['level']=invalid
        assert post().status_code==422
    reply.update(level=5,quote='Invented vehicle result')
    assert post().status_code==422

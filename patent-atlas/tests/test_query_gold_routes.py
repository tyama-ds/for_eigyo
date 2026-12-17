import tempfile
import unittest

from fastapi import FastAPI
from fastapi.testclient import TestClient
from workspace import Workspace


class GoldRouteTests(unittest.TestCase):
    def test_persistent_separate_set_and_failed_replacement(self):
        from query_gold_routes import register_query_gold_routes

        with tempfile.TemporaryDirectory() as directory:
            def client():
                ws = Workspace(directory, state=dict(patents=[], queries=[dict(id='q', keywords=['cell'], classifications=[])]),
                               settings={}, job={'status': 'idle'})
                ws.load()
                app = FastAPI()
                register_query_gold_routes(app, ws)
                return TestClient(app), ws

            api, _ = client()
            path = '/api/query/gold'
            self.assertEqual(api.post(path + '/score', json={'query_id': 'q'}).status_code, 404)
            row = dict(id='A', title='cell', gold='keep')
            self.assertEqual(api.post(path, json={'rows': [row]}).status_code, 200)
            self.assertEqual(api.post(path, json={'rows': []}).status_code, 422)
            api, ws = client()
            self.assertEqual(ws.state['patents'], [])
            self.assertEqual(api.post(path + '/score', json={'query_id': 'q'}).json()['keep_hit'], 1)
            self.assertEqual(api.post(path + '/score', json={'query_id': 'bad'}).status_code, 404)

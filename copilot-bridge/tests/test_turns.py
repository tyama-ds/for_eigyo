import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from bridge.config import Config
from bridge.fake import FakeWorker
from bridge.pool import BridgeError
from server import Bridge


def user(text):
    return dict(role='user', content=text)


class TurnTests(unittest.TestCase):
    def setUp(self):
        self.bridge = Bridge(Config(backend='fake', windows=1, max_windows=1, log_dir='',
                                    models={'a': 'Alpha', 'b': 'Beta'}))
        self.worker = self.bridge.pool.workers[0]
        assert isinstance(self.worker, FakeWorker)
        self.replace(FakeWorker, 'responder', staticmethod(lambda *_: '【最終回答】ok'))
        self.addCleanup(self.bridge.close)

    def replace(self, obj, name, value):
        change = patch.object(obj, name, value)
        change.start()
        self.addCleanup(change.stop)

    def ask(self, messages, model='a', tool='read', key='job/pm'):
        tools = [dict(type='function', function=dict(name=tool, parameters={'type':'object'}))]
        return self.bridge.complete(dict(messages=messages, model=model, tools=tools), key)['choices'][0]['message']

    def test_config_change(self):
        m = [user('first')]
        m += [self.ask(m), user('second')]
        m += [self.ask(m, model='b'), user('third')]
        self.assertEqual(self.worker.models_selected, ['Alpha', 'Beta'])
        m += [self.ask(m, 'b', 'new_tool'), user('fourth')]
        self.assertIn('new_tool', self.worker.sent_texts[-1])
        self.ask(m, 'b', 'new_tool')
        self.assertEqual(self.worker.chats, 3)
        self.assertNotIn('first', self.worker.sent_texts[-1])

    def test_no_false_finish(self):
        self.replace(FakeWorker, 'responder', staticmethod(lambda *_: '作業中です'))
        with self.assertRaises(BridgeError):
            self.ask([user('first')])
        self.assertEqual(self.worker.turns, 3)

    def test_concurrent_named_turns_stay_in_order_in_one_chat(self):
        m = [user('start')]
        m.append(self.ask(m))
        entered, resume, pending = Event(), Event(), Event()
        def respond(*_):
            entered.set()
            self.assertTrue(resume.wait(4))
            return '【最終回答】ok'
        self.replace(FakeWorker, 'responder', staticmethod(respond))
        session = self.bridge.store.with_prefix('job/')[0]
        lock = session.lock
        class Observed:
            def __enter__(self):
                if lock.locked():
                    pending.set()
                lock.acquire()
            def __exit__(self, *args):
                lock.release()
        self.replace(session, 'lock', Observed())
        with ThreadPoolExecutor(2) as pool:
            one = pool.submit(self.ask, m + [user('left')])
            self.assertTrue(entered.wait(3))
            two = pool.submit(self.ask, m + [user('right')])
            try:
                self.assertTrue(pending.wait(3))
            finally:
                resume.set()
            one.result()
            two.result()
        self.assertEqual(self.worker.chats, 1)
        self.assertEqual(len(self.worker.sent_texts), 3)
        self.assertTrue(self.worker.sent_texts[1].startswith('left'))
        self.assertTrue(self.worker.sent_texts[2].startswith('right'))
        self.assertNotIn('start', self.worker.sent_texts[-1])

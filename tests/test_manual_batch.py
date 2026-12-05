import json
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine
from localdesk.server import DeskServer, RequestError


class ManualBatchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.desk = DeskServer(Engine(self.root), self.root)
        self.addCleanup(self.desk.server_close)

    def api(self, route, **body):
        return self.desk.dispatch('/api/' + route, body)

    def test_commands_stay_individually_reviewed_and_queue_survives_reload(self):
        self.api('policy', mode='all')
        items = [{'tool': 'command', 'args': {'command': 'echo first'}},
                 {'tool': 'command', 'args': {'command': 'echo second'}},
                 {'tool': 'list', 'args': {}}]
        first = self.api('preview', text=json.dumps(items))
        self.assertEqual(first['preview']['command'], 'echo first')
        self.assertEqual(self.api('overview')['manual_batch'], first)
        with self.assertRaises(RequestError):
            self.api('preview', text=json.dumps(items))
        second = self.api('execute', id=first['preview']['id'])
        self.assertEqual(second['preview']['command'], 'echo second')
        with self.assertRaises(RequestError):
            self.api('execute', id=first['preview']['id'])
        final = self.api('cancel', id=second['preview']['id'], user_feedback='跳过第二条')
        self.assertEqual(final['state'], 'done')
        results = [item['result'] for item in final['results']]
        self.assertEqual(results[0]['output'].strip(), 'first')
        self.assertTrue(results[1]['cancelled'])
        self.assertEqual(results[1]['user_feedback'], '跳过第二条')
        self.assertEqual(results[2]['entries'], [])
        self.assertEqual(self.api('overview')['manual_batch'], final)
        self.assertEqual(self.api('chat/history')['messages'], [])

    def test_manual_read_batch_and_expiry_have_truthful_receipts(self):
        items = [{'tool': 'list', 'args': {}}, {'tool': 'read', 'args': {'path': 'missing'}}]
        self.api('policy', mode='read')
        final = self.api('preview', text=json.dumps(items))
        self.assertEqual(final['state'], 'done')
        self.assertIn('entries', final['results'][0]['result'])
        self.assertFalse(final['results'][1]['result']['executed'])
        self.api('policy', mode='ask')
        self.desk.ttl = 0
        pending = self.api('preview', text=json.dumps(items))
        snapshot = self.api('overview')['manual_batch']
        self.assertEqual(snapshot['state'], 'done')
        self.assertTrue(all('过期' in item['result']['error'] for item in snapshot['results']))
        with self.assertRaises(RequestError):
            self.api('execute', id=pending['preview']['id'])

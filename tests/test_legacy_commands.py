import json
import sys
import tempfile
import unittest
from pathlib import Path

from localdesk.engine import Engine, legacy_task_command
from localdesk.server import DeskServer


class LegacyCommandTests(unittest.TestCase):
    def test_multiline_and_large_argv_remain_callable_without_shell_reinterpretation(self):
        tasks = {
            'multiline': [sys.executable, '-c', "print('first')\nprint('second')"],
            'large': [sys.executable, '-c', 'import sys; print(len(sys.argv[1]))', 'x' * 5000],
        }
        self.assertNotEqual(legacy_task_command(tasks['multiline']), legacy_task_command([sys.executable, '-c', "print('first')\\nprint('second')"]))
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with DeskServer(Engine(root, tasks), root, tasks) as desk:
                bridge = desk.dispatch('/api/bridge/start', {'kind': 'web'})['id']
                rules = desk.dispatch('/api/session', {})['allowlist']
                self.assertEqual({rule['alias'] for rule in rules}, set(tasks))
                for rule in rules:
                    command = rule['command']
                    self.assertTrue(command.startswith('LOCALDESK_TASK_'))
                    self.assertNotIn('\n', command)
                    for mode in ('ask', 'all'):
                        desk.dispatch('/api/policy', {'mode': mode})
                        key = mode + rule['alias']
                        response = desk.dispatch('/api/bridge/request', {'bridge': bridge, 'id': key,
                            'text': json.dumps({'tool': 'command', 'args': {'command': command}})})
                        if mode == 'ask':
                            self.assertEqual(response['state'], 'pending')
                            self.assertIn('参数数组', response['preview']['detail'])
                            self.assertIn('print', response['preview']['detail'])
                            result = desk.dispatch('/api/execute', {'id': response['preview']['id']})['result']
                        else:
                            result = json.loads(response['reply'])['result']
                            self.assertEqual(result['authorization'], 'allowlist')
                        self.assertEqual(result['exit_code'], 0)
                        self.assertEqual(result['output'].splitlines(), ['5000'] if rule['alias'] == 'large' else ['first','second'])
                        desk.dispatch('/api/bridge/ack', {'bridge': bridge, 'id': key})

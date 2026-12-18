import io
import json
import os
import unittest
from unittest.mock import patch

import main


class ApiTests(unittest.TestCase):
    def invoke(self, choice, host='api.deepseek.com'):
        captured = []

        def respond(request, timeout):
            captured.append(json.loads(request.data))
            return io.BytesIO(json.dumps({'choices': [choice]}).encode())

        api = dict(base_url='https://' + host, model='test', api_key='test-key')
        with patch.dict(os.environ, {}, clear=True), patch.object(main, 'urlopen', respond):
            result = main.api_summary(api, 'Summarize', 'Example data')
        return result, captured[0]

    def test_deepseek_defaults_to_thinking_with_larger_budget(self):
        result, payload = self.invoke({'message': {'content': 'Summary'}, 'finish_reason': 'stop'})
        self.assertEqual(result, 'Summary')
        self.assertEqual(payload['thinking'], {'type': 'enabled'})
        self.assertEqual(payload['max_tokens'], 16384)

    def test_other_providers_do_not_receive_thinking_parameter(self):
        _, payload = self.invoke({'message': {'content': 'Summary'}}, 'example.com')
        self.assertNotIn('thinking', payload)

    def test_reasoning_is_not_used_as_summary_or_in_error(self):
        with self.assertRaises(ValueError) as raised:
            self.invoke({'message': {'content': None, 'reasoning_content': 'PRIVATE DATA'}})
        self.assertIn('without a final answer', str(raised.exception))
        self.assertNotIn('PRIVATE DATA', str(raised.exception))

    def test_truncation_does_not_return_partial_summary(self):
        with self.assertRaisesRegex(ValueError, 'increase api.max_tokens'):
            self.invoke({'message': {'content': 'Partial'}, 'finish_reason': 'length'})

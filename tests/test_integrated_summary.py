import json
import unittest
from unittest.mock import patch

import main
import project_reports as reports


class IntegratedSummaryTests(unittest.TestCase):
    def setUp(self):
        self.db = main.open_state(':memory:')
        self.addCleanup(self.db.close)
        self.cfg = {'api': {}, 'summary': {'max_chars': 800,
                    'exclude_senders': [{'username': 'blocked', 'name': 'display'}]},
                    'groups': [
                        {'username': 'a@chatroom', 'name': 'A', 'project_name': 'P'},
                        {'username': 'b@chatroom', 'name': 'B', 'project_name': 'P',
                         'exclude_senders': ['local']},
                        {'username': 'off@chatroom', 'name': 'Disabled', 'summary_enabled': True, 'aggregate_enabled': False},
                        {'username': 'target@chatroom', 'name': 'Target', 'is_summary_target': True}]}
        for chat, identity, ts, sender, text in [
            ('a', '1', 10, 'ok', 'Original A'), ('b', '2', 11, 'ok', 'Original B'),
            ('a', '3', 12, 'blocked', 'SECRET'), ('b', '4', 13, 'local', 'SECRET'),
            ('target', '5', 14, 'ok', 'TARGET SECRET'), ('off', '6', 15, 'ok', 'OFF SECRET'),
            ('a', '7', 20, 'ok', 'AFTER WINDOW'), ('a', '8', 9, 'ok', 'BEFORE WINDOW')]:
            self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',
                            (chat+'@chatroom', identity, ts, sender, 'text', text))
        self.db.commit()

    def test_one_request_receives_all_raw_records_with_projects_and_no_daily_summaries(self):
        sources = reports.raw_sources(self.db, self.cfg, 10, 20)
        with patch.object(main, 'api_summary', return_value='Integrated findings') as api:
            result = reports.summarize_all(sources, self.cfg, 'period')
        self.assertEqual(result, 'Integrated findings')
        api.assert_called_once()
        payload = json.loads(api.call_args.args[2])
        self.assertEqual([s['project'] for s in payload], ['P', 'P'])
        self.assertEqual([s['messages'][0]['text'] for s in payload], ['Original A', 'Original B'])
        self.assertNotIn('SECRET', api.call_args.args[2])
        self.assertIn('+08:00', api.call_args.args[2])
        self.assertNotIn('AFTER WINDOW', api.call_args.args[2])

    def test_summary_switches_are_independent_for_all_combinations(self):
        group = self.cfg['groups'][0]
        for own in (False, True):
            for aggregate in (False, True):
                with self.subTest(own=own, aggregate=aggregate):
                    group.update(summary_enabled=own, aggregate_enabled=aggregate)
                    chats = [s['chat'] for s in reports.raw_sources(self.db, self.cfg, 10, 20)]
                    self.assertEqual(group['username'] in chats, aggregate)

    def test_aggregate_defaults_to_enabled_when_own_summary_disabled(self):
        self.cfg['groups'][0]['summary_enabled'] = False
        sources = reports.raw_sources(self.db, self.cfg, 10, 20)
        self.assertIn('a@chatroom', [s['chat'] for s in sources])

    def test_large_input_is_sent_once_without_truncating_or_chunking(self):
        sources = reports.raw_sources(self.db, self.cfg, 10, 20)
        large = 'raw record ' * 10000
        sources[0]['messages'][0]['text'] = large
        self.cfg['summary']['chunk_chars'] = 1000
        calls = []
        reports.summarize_all(sources, self.cfg, 'period',
                              lambda api, prompt, text: calls.append(text) or 'Complete report')
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(calls[0])[0]['messages'][0]['text'], large)

    def test_api_failure_does_not_save_partial_or_fallback_report(self):
        sources = reports.raw_sources(self.db, self.cfg, 10, 20)
        with patch.object(main, 'api_summary', side_effect=ValueError('context limit')) as api:
            with self.assertRaisesRegex(ValueError, 'context limit'):
                reports.summarize_all(sources, self.cfg, 'period')
            api.assert_called_once()

    def test_empty_window_needs_no_api(self):
        sources = reports.raw_sources(self.db, self.cfg, 100, 200)
        with patch.object(main, 'api_summary') as api:
            result = reports.summarize_all(sources, self.cfg, 'period')
            api.assert_not_called()
        self.assertEqual(result, '')

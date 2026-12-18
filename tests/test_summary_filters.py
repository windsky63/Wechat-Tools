import unittest

import main
import project_reports
from summary_filters import blocked_senders, excluded_ids


class SummaryFilterTests(unittest.TestCase):
    def test_old_and_structured_entries_merge_by_id_only(self):
        cfg = {'summary': {'exclude_senders': ['old', {'username': 'global', 'name': 'Display only'}]}}
        group = {'exclude_senders': [{'username': 'local', 'name': 'Another label'}, 'old']}
        self.assertEqual(blocked_senders(cfg, group), {'old', 'global', 'local'})
        self.assertEqual(excluded_ids([{'username': 'id', 'name': 'changed', 'remark': 'metadata'}]), {'id'})

    def test_names_never_filter_messages_or_enter_api(self):
        cfg = {'api': {}, 'summary': {'exclude_senders': [{'username': 'blocked', 'name': 'VISIBLE_METADATA'}],
                                     'template': 'summary', 'max_chars': 100}}
        group = {'exclude_senders': [{'username': 'local', 'name': 'LOCAL_METADATA'}]}
        rows = [dict(ts=1, sender=s, kind='text', text=t) for s, t in
                [('blocked', 'SECRET1'), ('local', 'SECRET2'), ('VISIBLE_METADATA', 'keep this')]]
        calls = []
        main.summarize(rows, cfg, group, 'day', lambda api, prompt, text: calls.append((prompt, text)) or 'summary')
        prompt, text = calls[0]
        self.assertNotIn('SECRET', text)
        self.assertIn('keep this', text)
        self.assertNotIn('LOCAL_METADATA', prompt + text)
        self.assertNotIn('VISIBLE_METADATA', prompt)

    def test_archive_uses_same_ids(self):
        import sqlite3
        db = sqlite3.connect(':memory:')
        project_reports.initialize(db)
        self.addCleanup(db.close)
        cfg = {'summary': {'exclude_senders': [{'username': 'blocked', 'name': 'display'}]}}
        group = {'username': 'group@chatroom', 'name': 'Group'}
        rows = [dict(id=s, sender=s, kind='text', text='message') for s in ('blocked', 'ok')]
        project_reports.archive(db, group, 'day', 1, 2, 'summary', rows, cfg)
        self.assertEqual(db.execute('SELECT message_ids FROM summary_archive').fetchone()[0], '["ok"]')

    def test_invalid_id_fails_early(self):
        for value in ([{'name': 'name only'}], [{'username': ''}], [None], 'wxid'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                excluded_ids(value)
        with self.assertRaises(ValueError):
            project_reports.validate({'groups': [], 'summary': {'exclude_senders': [{'name': 'name only'}]}})

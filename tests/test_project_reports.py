import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
import project_reports as reports
from wechat_local.delivery import DeliveryNotSent


class ProjectReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'state.db'
        self.db = main.open_state(self.path)
        self.groups = [dict(username=f'g{i}@chatroom', name=f'Group{i}',
                            project_id='p', project_name='Project') for i in range(2)]
        self.cfg = dict(state_db=str(self.path), groups=self.groups + [
                            {'username': 'target@chatroom', 'name': 'Target', 'is_summary_target': True}],
                        uia_profile='unused', summary={'max_chars': 500})
        self.now = datetime(2026, 12, 11, 8, 0, tzinfo=main.TZ)
        self.reader = SimpleNamespace(account_id='me', recent=lambda chat: [],
            contacts=lambda name: [{'nick_name': name, 'username': 'target@chatroom' if name == 'Target' else next(g['username'] for g in self.groups if g['name'] == name)}])
        self.real_summarize_all = reports.summarize_all
        aggregate = patch.object(reports, 'summarize_all', return_value='Complete report\n' + 'x' * 600)
        self.aggregate = aggregate.start()
        self.addCleanup(aggregate.stop)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_aggregate_only_sends_to_target_and_remains_pending(self):
        for group in self.groups:
            group.update(summary_enabled=False, aggregate_enabled=True)
        self.assertTrue(reports.pending(self.db, self.cfg, '2026-12-10'))
        with patch.object(main, 'summarize') as own, \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            main.daily(self.db, self.reader, self.cfg, self.now)
            own.assert_not_called()
            self.assertEqual([c.args[0] for c in sender.return_value.send.call_args_list], ['Target'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM summaries').fetchone()[0], 0)
        self.assertEqual(len(self.aggregate.call_args.args[0]), 2)
        for group in self.groups:
            group['aggregate_enabled'] = False
        self.assertFalse(reports.pending(self.db, self.cfg, '2026-12-10'))

    def test_empty_filtered_messages_skip_all_reports(self):
        start, end = main.summary_window(self.now)
        self.cfg['summary']['exclude_senders'] = ['blocked']
        for identity, sender, kind, text in [
                ('1', 'blocked', 'text', 'excluded'),
                ('2', 'ok', 'image', 'image'),
                ('3', 'ok', 'text', '   ')]:
            self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',
                            (self.groups[0]['username'], identity, start.timestamp()+1, sender, kind, text))
        self.db.commit()
        # Exercise real summary generation rather than the fixture's aggregate stub.
        with patch.object(reports, 'summarize_all', new=self.real_summarize_all), \
             patch.object(main, 'api_summary') as api, \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            main.daily(self.db, self.reader, self.cfg, self.now)
            api.assert_not_called()
            sender.assert_not_called()
        for table in ('summaries', 'summary_archive', 'aggregate_reports', 'aggregate_archive'):
            self.assertEqual(self.db.execute(f'SELECT count(*) FROM {table}').fetchone()[0], 0)

    def test_archive_survives_generation_failure_and_retry_uses_saved_result(self):
        with patch.object(main, 'summarize', side_effect=['first', RuntimeError('API')]), \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            with self.assertRaises(RuntimeError):
                main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual([c.args[0] for c in sender.return_value.send.call_args_list], ['Group0', 'Target'])
        self.assertEqual(self.db.execute('SELECT count(*) FROM summary_archive').fetchone()[0], 1)
        with patch.object(main, 'summarize', return_value='second') as summarize, \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(summarize.call_count, 1)
            self.assertEqual([c.args[0] for c in sender.return_value.send.call_args_list], ['Group1'])
            self.assertEqual(self.aggregate.call_count, 1)
        self.assertEqual(self.db.execute('SELECT count(*) FROM summaries').fetchone()[0], 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM aggregate_parts').fetchone()[0], 2)

    def test_restart_confirms_previous_part_before_sending_next(self):
        with patch.object(main, 'summarize', return_value='summary'), \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            main.daily(self.db, self.reader, self.cfg, self.now)
            part = self.db.execute('SELECT * FROM aggregate_parts WHERE part=0').fetchone()
            self.db.close()
            self.db = main.open_state(self.path)
            self.cfg['groups'][-1] = {'name': 'Changed', 'username': 'changed@chatroom', 'is_summary_target': True}
            main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(sum(c.args[0] == 'Target' for c in sender.return_value.send.call_args_list), 1)
            self.reader.recent = lambda chat: [dict(sender_username='me', content=part['text'],
                                                   create_time=part['attempted'])]
            main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(sum(c.args[0] == 'Target' for c in sender.return_value.send.call_args_list), 2)
            self.assertEqual(sender.return_value.send.call_args.args[0], 'Target')
            second = self.db.execute('SELECT * FROM aggregate_parts WHERE part=1').fetchone()
            self.reader.recent = lambda chat: [dict(sender_username='me', content=second['text'],
                                                   create_time=second['attempted'])]
            main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertFalse(reports.pending(self.db, self.cfg, '2026-12-10'))
            self.assertEqual(sum(c.args[0] == 'Target' for c in sender.return_value.send.call_args_list), 2)

    def test_definite_failure_can_retry_and_target_mismatch_cannot_send(self):
        with patch.object(main, 'summarize', return_value='summary'), \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            sender.return_value.send.side_effect = DeliveryNotSent('blocked')
            with self.assertRaises(DeliveryNotSent):
                main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(self.db.execute('SELECT status FROM aggregate_parts WHERE part=0').fetchone()[0], 'ready')
            self.reader.contacts = lambda name: [{'nick_name': name, 'username': 'wrong@chatroom'}]
            with self.assertRaises(RuntimeError):
                main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(sum(c.args[0] == 'Target' for c in sender.return_value.send.call_args_list), 1)

    def test_aggregate_failure_does_not_prevent_source_reports(self):
        def send(name, text):
            if name == 'Target':
                raise DeliveryNotSent('target unavailable')
        with patch.object(main, 'summarize', return_value='summary'), \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            sender.return_value.send.side_effect = send
            with self.assertRaises(DeliveryNotSent):
                main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual([c.args[0] for c in sender.return_value.send.call_args_list],
                             ['Group0', 'Group1', 'Target'])
            self.assertEqual(self.db.execute("SELECT count(*) FROM summaries WHERE status='sending'").fetchone()[0], 2)

    def test_shared_max_chars_applies_to_aggregate(self):
        self.cfg['summary']['max_chars'] = 250
        with patch.object(main, 'summarize', return_value='long text ' * 50), \
             patch('wechat_local.wechat_uia.WindowsUIASender'):
            main.daily(self.db, self.reader, self.cfg, self.now)
        parts = self.db.execute('SELECT text FROM aggregate_parts').fetchall()
        self.assertGreater(len(parts), 2)
        self.assertTrue(all(len(r['text']) <= 250 for r in parts))

    def test_archive_filters_sources_and_export_includes_legacy(self):
        group = self.groups[0]
        rows = [dict(id=str(i), sender=s, kind=k, text='data') for i, (s, k) in
                enumerate([('ok', 'text'), ('blocked', 'text'), ('ok', 'image')])]
        self.cfg['summary']['exclude_senders'] = ['blocked']
        reports.archive(self.db, group, 'day', 1, 2, 'saved', rows, self.cfg)
        reports.archive(self.db, group, 'day', 1, 2, 'replacement', rows, self.cfg)
        self.db.execute('INSERT INTO summaries VALUES(?,?,?,?,?)', ('old', 'old-day', 'old summary', 'sent', 1))
        self.db.commit()
        output = Path(self.tmp.name) / 'export.json'
        reports.export_history(self.cfg, output)
        data = json.loads(output.read_text(encoding='utf-8'))
        self.assertEqual(data['summaries'][0]['message_ids'], ['0'])
        self.assertEqual(data['summaries'][0]['text'], 'saved')
        self.assertEqual(data['legacy_summaries'][0]['text'], 'old summary')
        with self.assertRaises(FileExistsError):
            reports.export_history(self.cfg, output)

    def test_long_parts_preserve_integrated_report(self):
        body = '进展内容' * 1000
        parts = reports.split_report(body, 500)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(p) <= 500 for p in parts))
        self.assertEqual(''.join(p.split('\n', 1)[1] for p in parts), body)

    def test_project_name_conflicts_rejected(self):
        self.groups[1]['project_name'] = 'Other'
        with self.assertRaises(ValueError):
            reports.validate(self.cfg)

    def test_project_name_alone_groups_multiple_chats(self):
        for group in self.groups:
            del group['project_id']
        reports.validate(self.cfg)
        self.assertEqual(reports.project_identity(self.groups[0]), ('Project', 'Project'))
        for group in self.groups:
            reports.archive(self.db, group, 'day', 1, 2, 'summary', [], self.cfg)
        rows = self.db.execute('SELECT * FROM summary_archive').fetchall()
        self.assertEqual({r['project_id'] for r in rows}, {'Project'})
        self.assertEqual(len(rows), 2)
        unnamed = {'name': 'Standalone', 'username': 'single@chatroom'}
        self.assertEqual(reports.project_identity(unnamed), ('single@chatroom', 'Standalone'))

    def test_target_is_excluded_from_capture_and_sources(self):
        self.assertEqual(reports.source_groups(self.cfg), self.groups)
        reader = SimpleNamespace(account_id='me')
        with patch.object(reader, 'read', create=True, return_value=([], {})) as read:
            main.capture(self.db, reader, self.cfg)
            self.assertEqual([c.args[0] for c in read.call_args_list], [g['username'] for g in self.groups])
        self.assertTrue(reports.aggregate_enabled(self.cfg))

    def test_multiple_targets_and_missing_target_rejected(self):
        self.cfg['groups'].append({'name': 'Second', 'username': 'second@chatroom', 'is_summary_target': True})
        with self.assertRaises(ValueError):
            reports.validate(self.cfg)
        self.cfg['groups'] = self.groups
        reports.validate(self.cfg)
        self.assertFalse(reports.aggregate_enabled(self.cfg))

    def test_legacy_source_delivery_still_works(self):
        self.cfg['groups'] = self.groups
        self.reader.contacts = lambda name: [{'nick_name': name, 'username':
                                               next(g['username'] for g in self.groups if g['name'] == name)}]
        with patch.object(main, 'summarize', return_value='summary'), \
             patch('wechat_local.wechat_uia.WindowsUIASender') as sender:
            main.daily(self.db, self.reader, self.cfg, self.now)
            self.assertEqual(sender.return_value.send.call_count, 2)
        self.assertEqual(self.db.execute('SELECT count(*) FROM summary_archive').fetchone()[0], 2)

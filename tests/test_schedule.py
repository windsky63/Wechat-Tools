import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from unittest.mock import patch
import main


class ScheduleTests(unittest.TestCase):
    def test_manual_run_resumes_existing_day_and_retries_files(self):
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            try:
                db.execute('INSERT INTO daily_runs VALUES(?,?)', ('2026-12-10', 1))
                db.commit()
                cfg = {'groups': [{'username': 'g@chatroom'}]}
                with patch.object(main, 'capture') as capture, patch.object(main, 'daily') as daily, \
                     patch.object(main, 'collect') as collect, patch('download_queue.download_pending') as download:
                    main.manual_run(db, object(), cfg, datetime(2026,12,10,16,tzinfo=main.TZ))
                    capture.assert_called_once()
                    self.assertEqual(daily.call_args.args[3], datetime(2026,12,10,8,tzinfo=main.TZ))
                    download.assert_called_once()
                    collect.assert_called_once()
            finally:
                db.close()

    def test_manual_before_eight_uses_closed_period_and_files_survive_summary_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            try:
                with patch.object(main, 'capture'), patch.object(main, 'daily', side_effect=RuntimeError('API failed')) as daily, \
                     patch.object(main, 'collect') as collect, patch('download_queue.download_pending') as download:
                    with self.assertRaisesRegex(RuntimeError, 'API failed'):
                        main.manual_run(db, object(), {'groups': []}, datetime(2026,12,10,7,tzinfo=main.TZ))
                    self.assertEqual(daily.call_args.args[3], datetime(2026,12,9,8,tzinfo=main.TZ))
                    self.assertEqual(db.execute('SELECT day,files_attempted FROM daily_runs').fetchone()[:], ('2026-12-09',1))
                    download.assert_called_once()
                    collect.assert_called_once()
            finally:
                db.close()

    def test_manual_confirms_and_advances_saved_parts(self):
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            try:
                db.execute('INSERT INTO aggregate_parts VALUES(?,?,?,?,?)', ('2026-12-09',0,'report','sending',1))
                db.commit()
                def confirm(*args):
                    if daily.call_count == 2:
                        db.execute("UPDATE aggregate_parts SET status='sent'")
                        db.commit()
                with patch.object(main, 'capture'), patch.object(main, 'daily', side_effect=confirm) as daily, \
                     patch.object(main, 'collect'), patch('download_queue.download_pending'), patch.object(main.time, 'sleep'):
                    main.manual_run(db, object(), {'groups': []}, datetime(2026,12,10,16,tzinfo=main.TZ))
                    self.assertEqual(daily.call_count, 2)
            finally:
                db.close()

    def test_restart_does_not_resume_old_run_or_generate_new_target_report(self):
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            try:
                db.execute('INSERT INTO daily_runs VALUES(?,?)', ('2026-12-10', 0))
                db.commit()
                cfg = {'groups': [
                    {'username': 'g@chatroom', 'name': 'Source'},
                    {'username': 'target@chatroom', 'name': 'Target', 'is_summary_target': True}],
                    'summary': {}}
                with patch.object(main, 'capture') as capture, patch.object(main, 'daily') as daily, \
                     patch.object(main, 'collect') as collect, patch('download_queue.download_pending') as download:
                    for hour, minute in [(7, 59), (8, 0), (9, 0), (20, 0)]:
                        main.scheduled_tick(db, object(), cfg, datetime(2026,12,10,hour,minute,tzinfo=main.TZ))
                    capture.assert_not_called()
                    daily.assert_not_called()
                    collect.assert_not_called()
                    download.assert_not_called()
                    # A fresh scheduled day is still admitted normally.
                    main.scheduled_tick(db, object(), cfg, datetime(2026,12,11,8,0,tzinfo=main.TZ))
                    capture.assert_called_once()
                    daily.assert_called_once()
            finally:
                db.close()

    def test_daily_window_and_summary_only_retries(self):
        with tempfile.TemporaryDirectory() as folder:
            db=main.open_state(Path(folder)/'state.db')
            # Close before TemporaryDirectory exits on Windows.
            cfg={'groups':[{'username':'g@chatroom','summary_enabled':True}]}
            at=lambda h,m:datetime(2026,12,10,h,m,tzinfo=main.TZ)
            with patch.object(main,'capture') as capture,patch.object(main,'daily') as summary, \
                 patch.object(main,'collect') as collect,patch('download_queue.download_pending') as download:
                main.scheduled_tick(db,object(),cfg,at(7,59))
                main.scheduled_tick(db,object(),cfg,at(9,0))
                capture.assert_not_called()
                main.scheduled_tick(db,object(),cfg,at(8,0))
                self.assertEqual(capture.call_count,1)
                self.assertEqual(collect.call_count,1)
                main.scheduled_tick(db,object(),cfg,at(8,1))
                self.assertEqual(summary.call_count,2)
                self.assertEqual(capture.call_count,1)
                self.assertEqual(download.call_count,1)
                self.assertEqual(collect.call_count,1)
                db.execute('INSERT INTO summaries VALUES(?,?,?,?,?)',('g@chatroom','2026-12-09','ok','sent',1))
                db.commit()
                main.scheduled_tick(db,object(),cfg,at(8,2))
                self.assertEqual(summary.call_count,2)
            db.close()

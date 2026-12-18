import unittest
import tempfile
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main

class CollectorTests(unittest.TestCase):
    def test_summary_window_ends_at_eight_even_when_delayed(self):
        from datetime import datetime
        start, end = main.summary_window(datetime(2026, 12, 10, 8, 35, tzinfo=main.TZ))
        self.assertEqual(start.isoformat(), '2026-12-09T08:00:00+08:00')
        self.assertEqual(end.isoformat(), '2026-12-10T08:00:00+08:00')
        self.assertEqual((end-start).total_seconds(), 86400)
        # SQL uses [start, end): each boundary message belongs to one report.
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            for i, ts in enumerate([start.timestamp()-1, start.timestamp(), end.timestamp()-1, end.timestamp()]):
                db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)', ('g',str(i),ts,'s','text','hello'))
            rows = db.execute('SELECT id FROM messages WHERE ts>=? AND ts<? ORDER BY ts',
                              (start.timestamp(),end.timestamp())).fetchall()
            self.assertEqual([r['id'] for r in rows], ['1','2'])
            db.close()

    def test_capture_and_attachment_queue_are_atomic_and_idempotent(self):
        class Reader:
            account_id = 'self'
            def read(self, chat, cursor, limit):
                return [dict(shard='s', local_id=1, create_time=10, sender_username='person',
                             type=1, content='hello')], {'s': 1}
        with tempfile.TemporaryDirectory() as folder:
            db = main.open_state(Path(folder)/'state.db')
            cfg = {'groups': [{'username': 'g@chatroom'}]}
            main.capture(db, Reader(), cfg)
            main.capture(db, Reader(), cfg)
            self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT value FROM cursors').fetchone()[0], '{"s": 1}')
            db.close()

    def test_filter_before_api(self):
        calls = []
        cfg = {'api': {}, 'summary': {'exclude_senders': ['blocked'], 'template': '进展/待办', 'max_chars': 100}}
        rows = [dict(ts=1, sender=s, text=t, kind='text') for s,t in [('blocked','SECRET'),('ok','施工完成')]]
        text = main.summarize(rows,cfg,{},'2026-12-09',lambda a,p,t: calls.append(t) or '进展：施工完成')
        self.assertNotIn('SECRET', ''.join(calls))
        self.assertIn('施工完成', text)

    def test_ambiguous_files_not_uploaded(self):
        with tempfile.TemporaryDirectory() as folder:
            for sub in ['a','b']:
                p=Path(folder)/sub; p.mkdir(); (p/'x.txt').write_text('data')
            self.assertIsNone(main.find_attachment(dict(name='x.txt',size=4,md5=''),[folder]))

    def test_state_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            db=main.open_state(Path(folder)/'state.db')
            for _ in range(2):
                db.execute('INSERT OR IGNORE INTO messages VALUES(?,?,?,?,?,?)',('g','id',1,'s','text','a'))
            self.assertEqual(db.execute('SELECT count(*) FROM messages').fetchone()[0],1)
            db.close()

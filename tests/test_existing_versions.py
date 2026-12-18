import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime

import main
from download_queue import download_pending


class ExistingVersionsTests(unittest.TestCase):
    def test_downloaded_versions_in_different_months_skip_download(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder); roots=base/'files'; roots.mkdir()
            db=main.open_state(base/'state.db')
            try:
                meta=dict(name='GCC1 Piping WID.xlsx',size=4,md5='')
                for i,month,data in [('1','2026-10',b'old1'),('2','2026-11',b'new2')]:
                    path=roots/month;path.mkdir();(path/meta['name']).write_bytes(data)
                    ts=datetime.fromisoformat(month+'-15T10:00:00').replace(tzinfo=main.TZ).timestamp()
                    db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',('g@chatroom',i,ts,'s','file',''))
                    db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',('g@chatroom',i,json.dumps(meta)))
                db.commit()
                for row in db.execute('SELECT f.*,m.ts FROM files f JOIN messages m ON m.chat=f.chat AND m.id=f.id'):
                    source=main.attachment_source(db,row,meta,[roots])
                    self.assertIsNotNone(source)
                    self.assertEqual(source.parent.name,'2026-10' if row['id']=='1' else '2026-11')
                cfg=dict(_base=base,attachment_roots=[str(roots)],groups=[dict(username='g@chatroom',name='group')])
                self.assertEqual(download_pending(db,cfg,object(),lambda *a:self.fail('Existing file must not be downloaded'),now=1),0)
            finally:db.close()

    def test_same_month_ambiguous_local_versions_are_not_redownloaded(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder);roots=base/'2026-12';roots.mkdir()
            (roots/'GCC1.xlsx').write_bytes(b'old1');(roots/'GCC1(1).xlsx').write_bytes(b'new2')
            db=main.open_state(base/'state.db')
            try:
                meta=dict(name='GCC1.xlsx',size=4,md5='')
                for i,day in [('1',1),('2',2)]:
                    ts=datetime(2026,12,day,tzinfo=main.TZ).timestamp()
                    db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',('g@chatroom',i,ts,'s','file',''))
                    db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',('g@chatroom',i,json.dumps(meta)))
                db.commit()
                cfg=dict(_base=base,attachment_roots=[str(roots)],groups=[dict(username='g@chatroom',name='group')])
                download_pending(db,cfg,object(),lambda *a:self.fail('Ambiguous existing files must not trigger download'),now=1)
                rows=db.execute('SELECT download_attempts,download_error FROM files').fetchall()
                self.assertTrue(all(r['download_attempts']==0 for r in rows))
                self.assertTrue(all('日期' in r['download_error'] for r in rows))
            finally:db.close()

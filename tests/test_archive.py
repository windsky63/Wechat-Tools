import json
from pathlib import Path
import sys
import tempfile
import unittest
from datetime import datetime
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import main
import archive
import nas_sync
from openpyxl import load_workbook


class ArchiveTests(unittest.TestCase):
    def test_python_config_and_comments(self):
        for name in ('config.py','config.example.py'):
            cfg=main.load_config(main.HOME/name)
            self.assertIn('collection_root',cfg)
            self.assertTrue(Path(cfg['state_db']).is_absolute())

    def test_collect_one_upload_one_and_merge_ledger(self):
        with tempfile.TemporaryDirectory() as folder:
            base=Path(folder); source=base/'downloads'; source.mkdir()
            cfg={'_base':base,'database_account':'account','attachment_roots':[str(source)],
                 'groups':[{'name':'工作群','username':'g@chatroom'}],
                 'nas':{'target_root':str(base/'nas')}}
            db=main.open_state(base/'state.db')
            try:
                ts=datetime(2026,12,10,10,tzinfo=main.TZ).timestamp()
                for i in range(2):
                    path=source/f'file{i}.txt'; path.write_text(f'data{i}')
                    db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',('g@chatroom',str(i),ts,'s','file',''))
                    db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',('g@chatroom',str(i),json.dumps({'name':path.name,'size':path.stat().st_size,'md5':''})))
                db.commit()
                self.assertEqual(archive.collect_local(db,cfg,limit=1),1)
                self.assertFalse((base/'nas').exists())
                self.assertEqual(archive.collect_local(db,cfg),1)
                settings=nas_sync.Settings(base,base/'unused',base/'nas',base/'upload-state',scope='test')
                settings.base.mkdir()
                uploader=nas_sync.Uploader(settings)
                try:
                    self.assertEqual(archive.upload_files(db,cfg,uploader,limit=1),1)
                    self.assertEqual(len(list((base/'nas').rglob('*.txt'))),1)
                    self.assertEqual(archive.upload_files(db,cfg,uploader,limit=1),1)
                    self.assertEqual(archive.upload_files(db,cfg,uploader,limit=1),0)
                finally:
                    uploader.close()
                wb=load_workbook(base/'nas'/'文件台账.xlsx')
                try:
                    ws=wb['文件台账']
                    self.assertEqual(ws.max_row,3)
                    self.assertTrue(ws['H2'].value.startswith('工作群/2026-12-10/'))
                    self.assertEqual(ws['K2'].value,'已上传并校验')
                finally:
                    wb.close()
                self.assertEqual(db.execute("SELECT count(*) FROM files WHERE status='done'").fetchone()[0],2)
            finally:
                db.close()

    def test_duplicate_group_names_have_separate_folders(self):
        cfg={'groups':[{'name':'相同群名','username':'one'},{'name':'相同群名','username':'two'}]}
        self.assertNotEqual(archive.group_folder(cfg,'one'),archive.group_folder(cfg,'two'))

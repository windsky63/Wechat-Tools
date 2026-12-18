import hashlib
import json
from datetime import datetime
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import main
import archive
from download_queue import download_pending
from wechat_local.attachment_download import file_items, run
from test_download import Node, Reader


class VersionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base=Path(self.temp.name)
        self.downloads=self.base/'downloads'; self.downloads.mkdir()
        self.db=main.open_state(self.base/'state.db'); self.addCleanup(self.db.close)
        self.cfg=dict(_base=self.base,attachment_roots=[str(self.downloads)],
                      groups=[dict(username='g@chatroom',name='Group')],nas=dict(target_root=str(self.base/'nas')))

    def add(self,identity,day,clock,data=b'data',name='Report.pdf',disk=None,md5=True):
        sent=datetime.fromisoformat(day+'T'+clock).replace(tzinfo=main.TZ).timestamp()
        meta=dict(name=name,size=len(data),md5=hashlib.md5(data).hexdigest() if md5 else '')
        self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)',('g@chatroom',identity,sent,'sender','file',''))
        self.db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',('g@chatroom',identity,json.dumps(meta)))
        self.db.commit()
        if disk:
            (self.downloads/disk).write_bytes(data)
        return meta

    def rows(self):
        return self.db.execute('SELECT * FROM files ORDER BY id').fetchall()

    def test_original_name_is_preserved_and_cross_date_names_need_no_suffix(self):
        self.add('1','2026-12-09','10:30:01',disk='Report.pdf')
        self.add('2','2026-12-10','10:30:02',data=b'next',disk='Report(1).pdf')
        self.assertEqual(archive.collect_local(self.db,self.cfg),2)
        self.assertEqual([r['relative'] for r in self.rows()],
                         ['Group/2026-12-09/Report.pdf','Group/2026-12-10/Report.pdf'])
        self.assertEqual(Path(self.rows()[1]['local_path']).read_bytes(),b'next')

    def test_same_date_versions_have_message_time_suffix(self):
        self.add('1','2026-12-10','10:30:01',disk='Report.pdf')
        self.add('2','2026-12-10','15:40:02',data=b'next',disk='Report (1).pdf')
        self.assertEqual(archive.collect_local(self.db,self.cfg),2)
        self.assertEqual([Path(r['relative']).name for r in self.rows()],
                         ['Report（10-30-01）.pdf','Report（15-40-02）.pdf'])

    def test_same_second_never_overwrites_another_message(self):
        self.add('1','2026-12-10','10:30:01',disk='Report.pdf')
        self.add('2','2026-12-10','10:30:01',data=b'next',disk='Report_1.pdf')
        self.assertEqual(archive.collect_local(self.db,self.cfg),2)
        self.assertEqual([Path(r['relative']).name for r in self.rows()],
                         ['Report（10-30-01）.pdf','Report（10-30-01）_2.pdf'])
        self.assertEqual(Path(self.rows()[0]['local_path']).read_bytes(),b'data')

    def test_later_collision_preserves_already_archived_original(self):
        self.add('1','2026-12-10','10:30:01',disk='Report.pdf')
        archive.collect_local(self.db,self.cfg)
        original=self.rows()[0]['local_path']
        self.add('2','2026-12-10','15:40:02',data=b'next',disk='Report(1).pdf')
        archive.collect_local(self.db,self.cfg)
        self.assertEqual(self.rows()[0]['local_path'],original)
        self.assertEqual(Path(original).name,'Report.pdf')
        self.assertEqual(Path(self.rows()[1]['local_path']).name,'Report（15-40-02）.pdf')

    def test_nas_existing_different_file_is_preserved(self):
        self.add('1','2026-12-10','10:30:01',disk='Report.pdf')
        archive.collect_local(self.db,self.cfg)
        row=self.rows()[0]
        remote=self.base/'nas'/row['relative']; remote.parent.mkdir(parents=True)
        remote.write_bytes(b'older NAS content')
        relative=archive.remote_relative(self.db,self.cfg,row)
        self.assertEqual(Path(relative).name,'Report（10-30-01）.pdf')
        self.assertEqual(remote.read_bytes(),b'older NAS content')
        self.assertEqual(self.rows()[0]['relative'],relative)

    def test_no_md5_same_name_requires_a_message_bound_fresh_copy(self):
        self.add('1','2026-12-10','10:30:01',md5=False)
        self.add('2','2026-12-10','15:40:02',data=b'next',md5=False)
        self.assertEqual(archive.collect_local(self.db,self.cfg),0)
        def download(name,request):
            self.assertTrue(request['fresh_only'])
            target=Path(request['staging']); target.parent.mkdir(parents=True)
            target.write_bytes(b'data' if request['identity']['timestamp']==datetime(2026,12,10,10,30,1,tzinfo=main.TZ).timestamp() else b'next')
            return dict(status='downloaded',path=str(target),sha256=main.digest(target))
        self.assertEqual(download_pending(self.db,self.cfg,Reader(),download,now=100),2)
        self.assertEqual(archive.collect_local(self.db,self.cfg),2)
        self.assertEqual([Path(r['local_path']).read_bytes() for r in self.rows()],[b'data',b'next'])

    def test_fresh_matching_ignores_unchanged_old_file(self):
        meta=self.add('1','2026-12-10','10:30:01',disk='Report.pdf',md5=False)
        from wechat_local.attachment_download import file_snapshot
        before=file_snapshot([str(self.downloads)])
        self.assertIsNone(main.find_attachment(meta,[self.downloads],changed_since=before))
        newer=self.downloads/'Report(1).pdf'; newer.write_bytes(b'next')
        self.assertEqual(main.find_attachment(meta,[self.downloads],changed_since=before),newer)


class DateSelectionTests(unittest.TestCase):
    def item(self,stamp,sender='Alice'):
        return Node(role='ListItemControl',children=[Node(stamp),Node(sender),Node('Report.pdf'),Node('下载','ButtonControl')])

    def identity(self,stamp):
        return dict(timestamp=datetime.fromisoformat(stamp).replace(tzinfo=main.TZ).timestamp(),
                    required=True,senders=['Alice'])

    def test_same_name_selects_exact_date_and_time(self):
        old=self.item('2026年12月09日 10:30:01')
        new=self.item('2026年12月10日 15:40:02')
        root=Node(children=[Node(aid='message_list',children=[old,new])])
        _,matches=file_items(root,'Report.pdf',self.identity('2026-12-10T15:40:02'))
        self.assertEqual(matches,[new])

    def test_download_clicks_selected_message_only(self):
        old=self.item('2026-12-09 10:30:01'); new=self.item('2026-12-10 15:40:02')
        root=Node(children=[Node(aid='message_list',children=[old,new])])
        class Sender:
            def open_chat(self,name): return root,Node('Group')
        request=dict(group='Group',meta=dict(name='Report.pdf'),roots=[],history_pages=0,timeout_seconds=5,
                     identity=self.identity('2026-12-10T15:40:02'))
        with patch('wechat_local.wechat_uia.read_value',return_value=''),patch('main.find_attachment',return_value=Path('Report.pdf')):
            result=run(Sender(),json.dumps(request))
        self.assertEqual(result['status'],'downloaded')
        self.assertEqual(old.children[-1].clicks,0)
        self.assertEqual(new.children[-1].clicks,1)

    def test_missing_timestamp_never_guesses_repeated_filename(self):
        root=Node(children=[Node(aid='message_list',children=[self.item('')])])
        _,matches=file_items(root,'Report.pdf',self.identity('2026-12-10T15:40:02'))
        self.assertEqual(matches,[])

    def test_date_separator_and_item_clock_can_be_combined(self):
        item=self.item('15:40:02')
        root=Node(children=[Node(aid='message_list',children=[Node('2026年12月10日'),item])])
        self.assertEqual(file_items(root,'Report.pdf',self.identity('2026-12-10T15:40:02'))[1],[item])

    def test_same_minute_sender_can_disambiguate(self):
        alice=self.item('2026-12-10 15:40','Alice'); bob=self.item('2026-12-10 15:40','Bob')
        root=Node(children=[Node(aid='message_list',children=[alice,bob])])
        identity={**self.identity('2026-12-10T15:40:02'),'require_sender':True}
        self.assertEqual(file_items(root,'Report.pdf',identity)[1],[alice])

    def test_reused_name_in_same_minute_requires_seconds_when_requested(self):
        item=self.item('2026-12-10 15:40')
        root=Node(children=[Node(aid='message_list',children=[item])])
        identity={**self.identity('2026-12-10T15:40:02'),'require_seconds':True}
        self.assertEqual(file_items(root,'Report.pdf',identity)[1],[])

import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import main
from archive import collect_local
from download_queue import download_pending, resolve_attachment_roots
from wechat_local.attachment_download import file_items, item_state, run, click_download, timestamp_parts
from types import SimpleNamespace
from datetime import datetime


class Reader:
    def contacts(self, name):
        return [{'username': 'g@chatroom', 'nick_name': name}]


class DownloadQueueTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base/'downloads'
        self.source.mkdir()
        self.cfg = dict(_base=self.base, attachment_roots=[str(self.source)],
                        groups=[dict(username='g@chatroom', name='Group')])
        self.db = main.open_state(self.base/'state.db')
        self.addCleanup(self.db.close)
        self.meta = dict(name='drawing.pdf', size=4, md5=hashlib.md5(b'data').hexdigest())
        self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)', ('g@chatroom','1',1,'sender','file',''))
        self.db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',
                        ('g@chatroom','1',json.dumps(self.meta)))
        self.db.commit()

    def row(self):
        return self.db.execute('SELECT * FROM files WHERE id=?', ('1',)).fetchone()

    def test_download_then_existing_verified_archive_pipeline(self):
        def download(name, request):
            self.assertEqual(name, 'Group')
            self.assertEqual(request['meta'], self.meta)
            (self.source/self.meta['name']).write_bytes(b'data')
            return dict(status='downloaded')
        self.assertEqual(download_pending(self.db,self.cfg,Reader(),download,now=100),1)
        self.assertEqual(collect_local(self.db,self.cfg),1)
        self.assertEqual(self.row()['status'],'collected')

    def test_existing_file_never_touches_desktop(self):
        (self.source/self.meta['name']).write_bytes(b'data')
        self.assertEqual(download_pending(self.db,self.cfg,Reader(),lambda *a: self.fail(),now=100),0)

    def test_explicit_expiration_is_terminal(self):
        download_pending(self.db,self.cfg,Reader(),lambda *a: dict(status='expired'),now=100)
        self.assertEqual(self.row()['status'],'expired')
        self.assertEqual(download_pending(self.db,self.cfg,Reader(),lambda *a:self.fail(),now=9999),0)

    def test_retry_backoff_and_history_cursor_persist(self):
        download_pending(self.db,self.cfg,Reader(),lambda *a:dict(status='retry',scroll_percent=40),now=100)
        self.assertEqual(self.row()['status'],'pending')
        self.assertEqual(self.row()['download_next'],160)
        self.assertEqual(download_pending(self.db,self.cfg,Reader(),lambda *a:self.fail(),now=159),0)
        def retry(name, request):
            self.assertEqual(request['scroll_percent'],40)
            return dict(status='retry')
        download_pending(self.db,self.cfg,Reader(),retry,now=160)
        self.assertEqual(self.row()['download_next'],280)

    def test_unverified_download_is_not_collected(self):
        def wrong(*args):
            (self.source/self.meta['name']).write_bytes(b'nope')
            return dict(status='downloaded')
        download_pending(self.db,self.cfg,Reader(),wrong,now=100)
        self.assertEqual(self.row()['status'],'pending')
        self.assertEqual(collect_local(self.db,self.cfg),0)

    def test_wrong_group_never_clicks_but_duplicate_names_pass_message_identity(self):
        class WrongReader:
            def contacts(self,name): return [dict(username='other@chatroom',nick_name=name)]
        download_pending(self.db,self.cfg,WrongReader(),lambda *a:self.fail(),now=100)
        self.assertEqual(self.row()['status'],'pending')
        self.db.execute('INSERT INTO files(chat,id,payload) VALUES(?,?,?)',
                        ('g@chatroom','2',json.dumps(self.meta)))
        self.db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?)', ('g@chatroom','2',20,'sender','file',''))
        self.db.commit()
        identities=[]
        def download(name,request):
            identities.append(request['identity'])
            return dict(status='retry')
        download_pending(self.db,self.cfg,Reader(),download,now=1000)
        self.assertEqual(len(identities),2)
        self.assertTrue(all(i['required'] for i in identities))
        self.assertEqual({i['timestamp'] for i in identities},{1,20})

    def test_schema_migration_preserves_existing_state(self):
        second=main.open_state(self.base/'state.db')
        try:
            self.assertEqual(second.execute('SELECT count(*) FROM files').fetchone()[0],1)
            self.assertEqual(second.execute('SELECT download_attempts FROM files').fetchone()[0],0)
        finally:
            second.close()

    def test_empty_roots_detect_current_account_file_directory(self):
        reader=Reader()
        reader.account_directory=self.base/'account'
        files=reader.account_directory/'msg'/'file'
        files.mkdir(parents=True)
        self.cfg['attachment_roots']=[]
        self.assertEqual(resolve_attachment_roots(self.cfg,reader),[str(files)])

    def test_new_account_uses_account_root_until_download_directory_exists(self):
        reader=Reader()
        reader.account_directory=self.base/'account'
        reader.account_directory.mkdir()
        self.cfg['attachment_roots']=[]
        self.assertEqual(resolve_attachment_roots(self.cfg,reader),[str(reader.account_directory)])
        def download(name,request):
            files=reader.account_directory/'msg'/'file'
            files.mkdir(parents=True)
            (files/self.meta['name']).write_bytes(b'data')
            return dict(status='downloaded')
        self.assertEqual(download_pending(self.db,self.cfg,reader,download,now=100),1)
        self.assertEqual(collect_local(self.db,self.cfg),1)

    def test_manual_roots_are_preserved(self):
        reader=Reader()
        reader.account_directory=self.base
        self.assertEqual(resolve_attachment_roots(self.cfg,reader),[str(self.source)])

    def test_no_account_never_searches_other_accounts(self):
        self.cfg['attachment_roots']=[]
        self.assertEqual(resolve_attachment_roots(self.cfg,Reader()),[])


class Node:
    def __init__(self,name='',role='TextControl',aid='',children=()):
        if role == 'TextControl' and aid in ('message_list','chat_message_list','search_message_list','chat_log_message_list'):
            role = 'ListControl'
        self.Name=name; self.ControlTypeName=role; self.AutomationId=aid
        self.IsOffscreen=False; self.children=list(children); self.clicks=0
        self.ProcessId=1; self.ClassName=''; self.right_clicks=0; self.keys=[]
    def GetChildren(self): return self.children
    def Click(self): self.clicks+=1
    def GetScrollPattern(self): return None
    def RightClick(self): self.right_clicks+=1
    def SendKeys(self,keys): self.keys.append(keys)


class DownloadUITests(unittest.TestCase):
    def test_real_wechat_multiline_file_bubble_is_identified(self):
        bubble=Node('文件\ndrawing.pdf\n111B\n未下载\n微信电脑版 11月15日 18:20',role='ListItemControl')
        bubble.ClassName='mmui::ChatBubbleItemView'
        root=Node(children=[Node(aid='search_message_list',children=[bubble])])
        found,items=file_items(root,'drawing.pdf')
        self.assertEqual(items,[bubble])

    def test_plain_text_with_a_filename_is_not_a_file_card(self):
        bubble=Node('drawing.pdf',role='ListItemControl');bubble.ClassName='mmui::ChatTextItemView'
        root=Node(children=[Node(aid='search_message_list',children=[bubble])])
        self.assertEqual(file_items(root,'drawing.pdf')[1],[])

    def test_actual_cleaned_file_state_is_terminal(self):
        bubble=Node('文件\ndrawing.pdf\n111B\n已清理\n微信电脑版 11月15日 18:20',role='ListItemControl')
        self.assertEqual(item_state(bubble),('expired',None))

    def test_menu_only_download_is_invoked(self):
        download=Node('下载','MenuItemControl')
        save_as=Node('另存为...','MenuItemControl');download_to=Node('下载到...','MenuItemControl')
        root=Node(children=[Node(children=[save_as,download,download_to])])
        sender=SimpleNamespace(window=lambda:SimpleNamespace(ProcessId=1),
                               auto=SimpleNamespace(GetRootControl=lambda:root))
        item=Node()
        with patch('wechat_local.attachment_download.time.sleep'):
            self.assertTrue(click_download(sender,item))
        self.assertEqual(download.clicks,1)
        self.assertEqual(save_as.clicks+download_to.clicks,0)

    def test_save_as_is_not_used_when_download_is_missing(self):
        save_as=Node('另存为...','MenuItemControl')
        root=Node(children=[Node(children=[save_as])])
        sender=SimpleNamespace(window=lambda:SimpleNamespace(ProcessId=1),
                               auto=SimpleNamespace(GetRootControl=lambda:root))
        item=Node()
        with patch('wechat_local.attachment_download.time.sleep'), \
             patch('wechat_local.attachment_download.time.monotonic',side_effect=[0,0,4]):
            self.assertFalse(click_download(sender,item))
        self.assertEqual(save_as.clicks,0)
        self.assertEqual(item.keys,['{Esc}'])

    def test_wechat_current_year_month_day_label(self):
        day,clock=timestamp_parts('微信电脑版 11月15日 18:20',now=datetime(2026,12,10))
        self.assertEqual(day.isoformat(),'2026-11-15')
        self.assertEqual(clock,(18,20,None))

    def test_today_search_time_only_label_is_matched(self):
        today=datetime.now(main.TZ).replace(hour=11,minute=10,second=6,microsecond=0)
        bubble=Node('文件\ndrawing.pdf\n111B\n未下载\n微信电脑版 11:10',role='ListItemControl')
        root=Node(children=[Node(aid='search_message_list',children=[bubble])])
        self.assertEqual(file_items(root,'drawing.pdf',dict(required=True,timestamp=today.timestamp()))[1],[bubble])

    def test_message_bubbles_with_inherited_list_id_are_not_counted_as_lists(self):
        bubble=Node('drawing.pdf',role='ListItemControl',
                    aid='chat_message_list.qt_scrollarea_viewport.chat_bubble_item_view')
        container=Node(aid='chat_message_list',children=[bubble])
        found,items=file_items(Node(children=[container]),'drawing.pdf')
        self.assertIs(found,container)
        self.assertEqual(items,[bubble])

    def test_only_explicit_download_button_and_message_scope(self):
        button=Node('下载','ButtonControl')
        item=Node(role='ListItemControl',children=[Node('drawing.pdf'),button])
        root=Node(children=[Node('drawing.pdf','ListItemControl'),
                            Node(aid='message_list',children=[item])])
        _,items=file_items(root,'drawing.pdf')
        self.assertEqual(items,[item])
        self.assertEqual(item_state(item),('download',button))
        self.assertEqual(button.clicks,0)

    def test_file_card_with_open_button_is_never_opened(self):
        item=Node(role='ListItemControl',children=[Node('打开','ButtonControl')])
        self.assertEqual(item_state(item),('unavailable',None))

    def test_download_click_waits_for_matching_local_file(self):
        button=Node('下载','ButtonControl')
        item=Node(role='ListItemControl',children=[Node('drawing.pdf'),button])
        root=Node(children=[Node(aid='message_list',children=[item])])
        class Sender:
            def open_chat(self,name): return root,Node('Group')
        request=dict(group='Group',meta=dict(name='drawing.pdf'),roots=[],
                     history_pages=0,timeout_seconds=5)
        with patch('wechat_local.wechat_uia.read_value',return_value=''), \
             patch('main.find_attachment',return_value=Path('drawing.pdf')):
            result=run(Sender(),json.dumps(request))
        self.assertEqual(result['status'],'downloaded')
        self.assertEqual(button.clicks,1)

    def test_expired_file_is_not_clicked(self):
        button=Node('下载','ButtonControl')
        item=Node(children=[Node('文件已过期或已被清理'),button])
        self.assertEqual(item_state(item),('expired',None))
        self.assertEqual(button.clicks,0)

    def test_duplicate_visible_items_are_retried(self):
        item=lambda: Node(role='ListItemControl',children=[Node('drawing.pdf'),Node('下载','ButtonControl')])
        root=Node(children=[Node(aid='message_list',children=[item(),item()])])
        class Sender:
            def open_chat(self,name): return root,Node('Group')
        request=dict(group='Group',meta=dict(name='drawing.pdf'),roots=[],history_pages=0)
        with patch('wechat_local.wechat_uia.read_value',return_value=''):
            result=run(Sender(),json.dumps(request))
        self.assertEqual(result['status'],'retry')

    def test_missing_controls_require_adaptation(self):
        with self.assertRaisesRegex(RuntimeError,'适配'):
            file_items(Node(),'drawing.pdf')

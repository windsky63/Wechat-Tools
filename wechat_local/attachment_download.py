"""Bounded, serialized UIA downloads. Never open or execute an attachment."""
import json
import time
import re
import os
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

EXPIRED = ('文件已过期', '文件已失效', '文件已被清理', '文件已过期或已被清理')
DOWNLOAD = ('下载', '接收', '重新下载', '下载文件', 'Download', 'Receive')


def descendants(root, depth=20):
    pending = [(root, 0)]
    while pending:
        node, level = pending.pop()
        yield node
        if level < depth:
            pending.extend((c, level + 1) for c in reversed(node.GetChildren()))


def timestamp_parts(text, now=None):
    """Parse WeChat's explicit and current-year month/day date labels."""
    now = now or datetime.now(timezone(timedelta(hours=8)))
    date = re.search(r'(?<!\d)(\d{4})[年/.-](\d{1,2})[月/.-](\d{1,2})日?', text)
    day = None
    if date:
        try:
            day = datetime(*map(int, date.groups())).date()
        except ValueError:
            pass
    elif '昨天' in text or '昨日' in text:
        day = now.date()-timedelta(days=1)
    elif '今天' in text or '今日' in text:
        day = now.date()
    else:
        short = re.search(r'(?<!\d)(\d{1,2})月(\d{1,2})日', text)
        if short:
            try:
                day = datetime(now.year,*map(int,short.groups())).date()
                if day > now.date():
                    day = datetime(now.year-1,*map(int,short.groups())).date()
            except ValueError:
                pass
    clock = re.search(r'(?<!\d)([01]?\d|2[0-3])[:：]([0-5]\d)(?:[:：]([0-5]\d))?(?!\d)', text)
    value = tuple(int(v) if v is not None else None for v in clock.groups()) if clock else None
    return day, value


def matches_identity(item, identity, inherited_day=None, inherited_clock=None):
    if (identity or {}).get('indistinguishable'):
        return False
    if not identity or not identity.get('timestamp'):
        return not (identity or {}).get('required', False)
    labels = [n.Name or '' for n in descendants(item)]
    # Filename contents must not be interpreted as the message's timestamp.
    filename = identity.get('filename', '')
    text = '\n'.join(s.replace(filename, '') if filename else s for s in labels)
    day, clock = timestamp_parts(text)
    day, clock = day or inherited_day, clock or inherited_clock
    if day is None and clock is not None and identity.get('history_search'):
        # Live WeChat search rows omit the date for today's messages only.
        day = datetime.now(timezone(timedelta(hours=8))).date()
    if day is None or clock is None:
        return not identity.get('required', False)
    if identity.get('require_seconds') and clock[2] is None:
        return False
    target = datetime.fromtimestamp(identity['timestamp'], timezone(timedelta(hours=8)))
    if day != target.date() or clock[:2] != (target.hour, target.minute):
        return False
    if clock[2] is not None and clock[2] != target.second:
        return False
    # When the UI exposes a known sender, retain only that sender. Absence is
    # handled by requiring a unique date/time match across visible candidates.
    senders = identity.get('senders', [])
    return not senders or any(s and s in labels for s in senders) or not identity.get('require_sender', False)


def file_items(root, filename, identity=None):
    """Only complete file names in message-list items, never global search results."""
    from .wechat_uia import aid
    lists = [n for n in descendants(root) if n.ControlTypeName == 'ListControl'
             and any(aid(n, key) for key in ('message_list','chat_message_list','chat_log_message_list','search_message_list'))]
    if len(lists) != 1:
        raise RuntimeError('找不到唯一聊天消息列表；需要适配当前微信版本的 UIA 控件')
    items = []
    day, clock = None, None
    for node in descendants(lists[0]):
        if node.ControlTypeName in ('TextControl', 'ListItemControl'):
            current_day, current_clock = timestamp_parts((node.Name or '').replace(filename, ''))
            if current_day is not None:
                day, clock = current_day, current_clock
            elif current_clock is not None:
                clock = current_clock
        if node.ControlTypeName != 'ListItemControl' or node.IsOffscreen:
            continue
        nodes = list(descendants(node))
        if getattr(node, 'ClassName', '') == 'mmui::ChatTextItemView':
            continue
        if any(filename in (c.Name or '').splitlines() for c in nodes) and matches_identity(
                node, {**(identity or {}), 'filename':filename,
                       'history_search':aid(lists[0],'search_message_list') or aid(lists[0],'chat_log_message_list')}, day, clock):
            items.append(node)
    return lists[0], items


def item_state(item):
    nodes = list(descendants(item))
    if any(any(label in (n.Name or '') for label in EXPIRED)
           or any(line.strip() in ('已清理','已过期','已失效') for line in (n.Name or '').splitlines()) for n in nodes):
        return 'expired', None
    buttons = [n for n in nodes if not n.IsOffscreen and n.ControlTypeName in
               ('ButtonControl', 'HyperlinkControl') and (n.Name or '').strip() in DOWNLOAD]
    if len(buttons) != 1:
        return 'unavailable', None
    return 'download', buttons[0]


def file_snapshot(roots):
    result = {}
    for root in roots:
        for path in Path(root).rglob('*'):
            if path.is_file() and not path.is_symlink():
                stat = path.stat()
                result[str(path.resolve())] = (stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns)
    return result


def stage_file(source, request):
    from main import digest
    if not request.get('staging'):
        return dict(status='downloaded')
    meta = request['meta']
    if source.stat().st_size != meta['size'] or (meta.get('md5') and digest(source,'md5') != meta['md5']):
        raise RuntimeError('下载的附件未通过消息大小及 MD5 校验')
    target = Path(request['staging'])
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name+'.'+uuid.uuid4().hex+'.part')
    try:
        before = source.stat()
        sha = digest(source)
        shutil.copyfile(source,temporary)
        after = source.stat()
        if (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns) or digest(temporary) != sha:
            raise RuntimeError('附件下载或复制尚未稳定，保留待重试')
        os.replace(temporary,target)
        return dict(status='downloaded',path=str(target),sha256=sha)
    finally:
        temporary.unlink(missing_ok=True)


def open_history(sender, root, request):
    """Verified WeChat 4.x history search exposes dates unavailable in bubbles."""
    from .wechat_uia import find_control
    chat = request.get('chat')
    if not chat:
        return root
    pid = sender.window().ProcessId
    def locate():
        return find_control(sender.auto.GetRootControl(), lambda n:
            n.ProcessId == pid and n.ClassName == 'mmui::SearchMsgUniqueChatWindow'
            and n.AutomationId == chat, 2)
    history = locate()
    if history is None:
        button = find_control(root, lambda n:n.ControlTypeName=='ButtonControl' and n.Name=='聊天记录')
        if button is None:
            raise RuntimeError('当前微信没有可识别的聊天记录入口')
        button.Click()
        for _ in range(15):
            history = locate()
            if history is not None:
                break
            time.sleep(.2)
    if history is None:
        raise RuntimeError('未找到与群 ID 一致的聊天记录窗口')
    # Clear previous history filters, which otherwise hide matching messages.
    for _ in range(8):
        chip = find_control(history, lambda n:n.ControlTypeName=='ButtonControl'
                            and (n.Name or '').startswith('移除') and (n.Name or '').endswith('选项卡'))
        if chip is None:
            break
        chip.Click()
        time.sleep(.1)
    search = find_control(history, lambda n:n.ControlTypeName=='EditControl' and n.Name=='搜索')
    if search is None:
        raise RuntimeError('聊天记录搜索框不可用')
    search.GetValuePattern().SetValue(request['meta']['name'])
    search.Click()
    search.SendKeys('{Enter}')
    time.sleep(.6)
    return history


def click_download(sender, item):
    """Invoke only the explicit Download action; never open a file or Save As."""
    pid = sender.window().ProcessId
    item.RightClick()
    deadline = time.monotonic()+3
    while time.monotonic()<deadline:
        choices = []
        for window in sender.auto.GetRootControl().GetChildren():
            if window.ProcessId != pid:
                continue
            choices.extend(n for n in descendants(window,12)
                           if n.ControlTypeName=='MenuItemControl' and n.Name in DOWNLOAD)
        if len(choices)==1:
            choices[0].Click()
            return True
        if len(choices)>1:
            break
        time.sleep(.2)
    item.SendKeys('{Esc}')
    return False


def run(sender, value):
    from .wechat_uia import chat_name, read_value
    from main import find_attachment
    request = json.loads(value)
    meta, roots = request['meta'], request['roots']
    identity = request.get('identity')
    if Path(meta['name']).name != meta['name'] or any(c in meta['name'] for c in '/\\:'):
        raise ValueError('Invalid attachment name')
    root, edit = sender.open_chat(request['group'])
    if read_value(edit) != '':
        return dict(status='retry', detail='目标群有草稿，暂不操作附件')
    root = open_history(sender,root,request)
    message_list, _ = file_items(root, meta['name'])
    scroll = message_list.GetScrollPattern()
    if scroll is not None and scroll.VerticallyScrollable:
        scroll.SetScrollPercent(-1, request.get('scroll_percent', 100))
        time.sleep(.3)
    for page in range(request['history_pages'] + 1):
        # open_chat checks the group; repeat before every download/navigation.
        if chat_name(edit.Name) != request['group']:
            raise RuntimeError('下载过程中目标群发生变化')
        message_list, items = file_items(root, meta['name'], identity)
        if len(items) > 1:
            # A second pass can separate simultaneous messages by sender.
            _, items = file_items(root, meta['name'], {**(identity or {}), 'required':True, 'require_sender':True})
            if len(items) != 1:
                return dict(status='retry', detail='同名文件的日期、时间或发送人仍无法唯一核对；需要微信暴露消息时间控件')
        if items:
            status, button = item_state(items[0])
            if status == 'expired':
                return dict(status='expired', detail='微信明确提示文件过期或已清理')
            # Click only an explicitly labelled download control. Never click
            # the file card itself: downloaded executables must not be opened.
            before = file_snapshot(roots) if request.get('fresh_only') else None
            if button is not None:
                button.Click()
            elif not click_download(sender,items[0]):
                return dict(status='retry', detail='未找到唯一的下载入口，文件仍待处理')
            deadline = time.monotonic() + request['timeout_seconds']
            while time.monotonic() < deadline:
                source = find_attachment(meta, roots, changed_since=before)
                if source is not None:
                    return stage_file(source, request)
                _, current = file_items(root, meta['name'], identity)
                if len(current) == 1 and item_state(current[0])[0] == 'expired':
                    return dict(status='expired', detail='微信明确提示文件过期或已清理')
                time.sleep(2)
            return dict(status='retry', detail='下载未完成或文件未出现在 attachment_roots 中')
        if page < request['history_pages']:
            scroll = message_list.GetScrollPattern()
            if scroll is None or not scroll.VerticallyScrollable:
                break
            # UIA ScrollAmount.LargeDecrement = 0; NoAmount = 2.
            scroll.Scroll(2, 0)
            time.sleep(.3)
    scroll = message_list.GetScrollPattern()
    percent = scroll.VerticalScrollPercent if scroll is not None and scroll.VerticallyScrollable else 100
    # At the top, restart from the bottom next time; never infer expiration.
    percent = percent if percent > 0 else 100
    return dict(status='retry', scroll_percent=percent,
                detail='尚未在已加载的历史消息中定位到文件；保留待重试并继续查找历史')

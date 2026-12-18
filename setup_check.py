import importlib
import json
from types import SimpleNamespace
import sys
import main


def choose_group(groups):
    if not groups:
        raise ValueError('请先在 config.py 配置 groups')
    for i,g in enumerate(groups,1):
        print(f"{i}. {g['name']} ({g['username']})")
    if len(groups)==1:
        return groups[0]
    index = int(input('选择群聊序号：'))
    if not 1<=index<=len(groups):
        raise ValueError('无效序号')
    return groups[index-1]


def run():
    cfg = main.load_config(main.HOME/'config.py')
    from wechat_local.capture import LocalDatabaseReader
    if sys.argv[1:] == ['members']:
        group = choose_group(cfg['groups'])
        reader = LocalDatabaseReader(SimpleNamespace(**cfg))
        print(json.dumps(reader.members(group['username']),ensure_ascii=False,indent=2))
        return
    for module in ('cryptography','uiautomation','win32api','pyperclip','psutil','zstandard','openpyxl'):
        importlib.import_module(module)
    print('依赖与 Python 配置读取通过。')
    if not cfg['groups']:
        raise ValueError('尚未配置 groups')
    reader = LocalDatabaseReader(SimpleNamespace(**cfg))
    print('微信数据库可读，账户：',reader.account_name)
    from download_queue import resolve_attachment_roots
    print('附件搜索目录：', resolve_attachment_roots(cfg, reader))
    targets = list(cfg['groups'])
    for group in targets:
        matches = [c for c in reader.contacts(group['name']) if group['name'] in (c.get('nick_name'),c.get('remark'))]
        if len(matches)!=1 or matches[0]['username']!=group['username']:
            raise ValueError('群名不唯一或 ID 不匹配：'+group['name'])
    print('群聊身份检查通过。未调用 API、发送微信或连接 NAS。')


if __name__=='__main__':
    run()

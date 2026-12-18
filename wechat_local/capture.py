"""Local database capture integration; no external automation package at runtime."""
import contextlib
import hashlib
import importlib
import io
import json
import logging
import os
from pathlib import Path
import re
import time
from datetime import datetime, timezone

from wechat_local.delivery import DeliveryNotSent
from wechat_local.message_content import normalize

def load_backend():
    return importlib.import_module("wechat_local.wechat_db.reader")


def resolve_database_account(config, backend):
    data_dir = config.database_root or backend.auto_detect_db_dir()
    if not data_dir:
        raise RuntimeError('未找到微信4.x数据目录。请确认微信已登录；若使用自定义存储位置，'
                           '请在 config.py 设置 database_root 为账号文件夹的上级目录。')
    accounts = backend.list_accounts(data_dir)
    if not accounts:
        raise RuntimeError(f'微信数据目录 {data_dir} 中未找到含 db_storage 的账号文件夹。'
                           '请核对 database_root 和微信版本；当前采集器使用微信4.x数据库结构。')
    names = [entry['account'] for entry in accounts]
    account = config.database_account or (names[0] if len(names) == 1 else '')
    if not account:
        raise RuntimeError('发现多个微信账号目录，请在 config.py 设置 database_account 为当前登录账号的目录名。'
                           '候选目录：' + json.dumps(names, ensure_ascii=False))
    if account not in names:
        raise RuntimeError('database_account 与本机账号目录不匹配。请填写完整目录名，而非昵称或显示微信号。'
                           '候选目录：' + json.dumps(names, ensure_ascii=False))
    return data_dir, account


class LocalDatabaseReader:
    def __init__(self, config):
        if os.name != "nt": raise RuntimeError("Local WeChat database reading requires Windows")
        backend = load_backend()
        cache = Path(config.database_cache).resolve()
        cache.mkdir(parents=True, exist_ok=True)
        self.cache = cache
        # Third-party diagnostics can include account paths or cipher material.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            data_dir, account = resolve_database_account(config, backend)

            class Database(backend.WeChatDB):
                def _stable_key_dirs(self): return [str(cache / 'keys')]
                def _try_other_accounts(self): return False
                def _select_account_by_keys(self, candidates): return False
                def _collect_db_files(self):
                    return [item for item in super()._collect_db_files()
                            if Path(item[1]).name == 'contact.db'
                            or re.fullmatch(r'message_\d+\.db', Path(item[1]).name)]
                def _warn_once(self, key, msg, *args):
                    raise RuntimeError("Incomplete WeChat shard read")

            self.db = Database(db_dir=data_dir, account=account,
                               workdir=str(cache / 'db-cache' / account))
            own = self.db.get_self_info()
        self.account_id, self.account_name = own.get('username', ''), own.get('nick_name', '')
        if not self.account_id or not self.account_name:
            raise RuntimeError("Cannot identify the logged-in account")
        self.account_directory = (Path(data_dir) / account).resolve()

    def contacts(self, name):
        return self.db.search_contact(name)

    def members(self, username):
        return self.db.get_group_members(username)

    def catalog(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            conn = self.db._contact_conn()
            if conn is None: raise RuntimeError('Contact catalog unavailable')
            try:
                rows = conn.execute("SELECT username,nick_name,remark FROM contact ORDER BY username LIMIT 5000").fetchall()
            finally: conn.close()
        result = [{'username':'filehelper','name':'文件传输助手','kind':'private'}]
        for row in rows:
            user = row['username'] or ''
            name = row['remark'] or row['nick_name'] or user
            if not user or user in ('filehelper',self.account_id) or user.startswith('gh_'): continue
            if not re.fullmatch(r'[a-zA-Z0-9_@.\-]{1,200}',user) or len(name)>200: continue
            result.append({'username':user,'name':name,'kind':'group' if user.endswith('@chatroom') else 'private'})
        return result[:5000]

    def read(self, username, cursors, initial_limit):
        """Read each shard by monotonic local_id; ties across shards cannot skip rows."""
        def query(tables):
            checkpoints, result = dict(cursors or {}), []
            maps = self.db._shard_maps(tables)
            for conn, table in tables:
                shard = self.db._shard_label(conn)
                if not shard: raise RuntimeError("Missing shard identity")
                highest = int(conn.execute(f'SELECT coalesce(max(local_id),0) FROM {table}').fetchone()[0])
                previous = checkpoints.get(shard)
                if previous is not None and highest < previous:
                    raise RuntimeError("WeChat database was replaced; capture cursor needs review")
                if previous is None:
                    rows = conn.execute(f'SELECT *, ? AS shard FROM {table} ORDER BY local_id DESC LIMIT ?',
                                        (shard, initial_limit)).fetchall()
                    checkpoints[shard] = highest
                else:
                    rows = conn.execute(f'SELECT *, ? AS shard FROM {table} WHERE local_id>? ORDER BY local_id ASC LIMIT 500',
                                        (shard, previous)).fetchall()
                    checkpoints[shard] = max([previous] + [int(row['local_id']) for row in rows])
                result.extend(self.db._msg_row_to_dict(row, maps) for row in rows)
            result.sort(key=lambda row: (int(row.get('sort_seq') or 0), row['shard'], row['local_id']))
            return result, checkpoints
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            result = self.db._run_msg_query(username, query)
        return result if result is not None else ([], dict(cursors or {}))

    def recent(self, username):
        return self.db.get_messages(username, limit=30)



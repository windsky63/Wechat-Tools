"""Local attachment snapshots, verified NAS uploads and shared Excel ledger."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import uuid
from datetime import datetime


def safe_name(name):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')[:80]
    if not value or value.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        value = '_' + value
    return value


def group_folder(cfg, chat):
    groups = cfg['groups']
    group = next(g for g in groups if g['username'] == chat)
    name = safe_name(group['name'])
    if sum(safe_name(g['name']).casefold() == name.casefold() for g in groups) > 1:
        name += '__' + hashlib.sha256(chat.encode()).hexdigest()[:8]
    return name


def safe_filename(name):
    # Unlike group folder labels, original filenames should not be shortened.
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(' .')
    if not value or value.split('.')[0].upper() in {'CON','PRN','AUX','NUL',*(f'COM{i}' for i in range(1,10)),*(f'LPT{i}' for i in range(1,10))}:
        value = '_' + value
    return value


def archive_relative(db, cfg, row, meta, local, sha):
    """Original name if unique; local message time if a date-folder collision."""
    from main import TZ, digest
    from datetime import timedelta
    sent = datetime.fromtimestamp(row['ts'] or 0, TZ)
    start = sent.replace(hour=0, minute=0, second=0, microsecond=0)
    name = Path(safe_filename(meta['name']))
    peers = db.execute('SELECT f.id,f.payload,f.relative,m.ts FROM files f JOIN messages m '
                       'ON m.chat=f.chat AND m.id=f.id WHERE f.chat=? AND m.ts>=? AND m.ts<? ORDER BY m.ts,f.id',
                       (row['chat'],start.timestamp(),(start+timedelta(days=1)).timestamp())).fetchall()
    peers = [p for p in peers if safe_filename(json.loads(p['payload'])['name']).casefold() == name.name.casefold()]
    prefix = f"{group_folder(cfg,row['chat'])}/{sent:%Y-%m-%d}/"
    reserved = {p['relative'].casefold() for p in db.execute('SELECT relative FROM files WHERE relative IS NOT NULL AND NOT (chat=? AND id=?)', (row['chat'],row['id']))}
    timed = len(peers) > 1
    index = 0
    while True:
        suffix = f'（{sent:%H-%M-%S}）' if timed else ''
        if index:
            suffix += f'_{index+1}'
        candidate = prefix + name.stem + suffix + name.suffix
        target = local/candidate
        if candidate.casefold() not in reserved and (not target.exists() or (target.is_file() and digest(target) == sha)):
            return candidate
        if timed:
            index += 1
        timed = True


def remote_relative(db, cfg, row):
    """A different existing NAS file is preserved, even across isolated tests."""
    from main import digest, TZ
    relative = row['relative']
    root = Path(cfg['nas']['target_root'])
    target = root/relative
    if not target.exists() or (target.is_file() and digest(target) == row['sha256']):
        return relative
    message = db.execute('SELECT ts FROM messages WHERE chat=? AND id=?', (row['chat'],row['id'])).fetchone()
    sent = datetime.fromtimestamp(message['ts'] if message else 0,TZ)
    name = Path(safe_filename(json.loads(row['payload'])['name']))
    reserved = {r['relative'].casefold() for r in db.execute('SELECT relative FROM files WHERE relative IS NOT NULL AND NOT (chat=? AND id=?)',(row['chat'],row['id']))}
    index = 0
    while True:
        suffix = f'（{sent:%H-%M-%S}）' + (f'_{index+1}' if index else '')
        candidate = str(Path(relative).parent/(name.stem+suffix+name.suffix)).replace('\\','/')
        target = root/candidate
        if candidate.casefold() not in reserved and (not target.exists() or (target.is_file() and digest(target) == row['sha256'])):
            with db:
                db.execute('UPDATE files SET relative=? WHERE chat=? AND id=?',(candidate,row['chat'],row['id']))
            return candidate
        index += 1


def collect_local(db, cfg, limit=None):
    from main import attachment_source, digest, TZ, LOG
    base = cfg['_base']
    roots = [str((base/p).resolve()) for p in cfg['attachment_roots']]
    local = (base/cfg.get('collection_root', 'runtime/collected')).resolve()
    count = 0
    rows = db.execute("SELECT f.*,m.ts FROM files f LEFT JOIN messages m ON m.chat=f.chat AND m.id=f.id WHERE f.status='pending' ORDER BY m.ts,f.id").fetchall()
    for row in rows:
        if not any(g['username'] == row['chat'] and g.get('collect_files', True) and not g.get('is_summary_target', False) for g in cfg['groups']):
            continue
        try:
            meta = json.loads(row['payload'])
            source = attachment_source(db, row, meta, roots)
            if source is None:
                LOG.info('待下载或匹配不唯一：%s', meta['name'])
                continue
            before = source.stat()
            sha = digest(source)
            relative = archive_relative(db, cfg, row, meta, local, sha)
            target = local/relative
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name+'.'+uuid.uuid4().hex+'.part')
            try:
                shutil.copyfile(source, temporary)
                after = source.stat()
                if (before.st_size,before.st_mtime_ns) != (after.st_size,after.st_mtime_ns) or digest(temporary) != sha:
                    raise RuntimeError('文件尚在下载或复制校验失败')
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
            with db:
                db.execute("UPDATE files SET status='collected',local_path=?,relative=?,sha256=?,collected_at=? WHERE chat=? AND id=?",
                           (str(target),relative,sha,datetime.now(TZ).isoformat(),row['chat'],row['id']))
            print('已收集：', target)
            count += 1
            if limit and count >= limit:
                break
        except Exception as exc:
            LOG.warning('文件收集失败 %s：%s', row['id'], exc)
    return count


def upload_files(db, cfg, uploader, limit=None):
    import nas_sync as nas
    from main import digest, TZ, LOG
    count = 0
    for row in db.execute("SELECT * FROM files WHERE status='collected' ORDER BY collected_at,id").fetchall():
        if not any(g['username'] == row['chat'] and g.get('collect_files', True) and not g.get('is_summary_target', False) for g in cfg['groups']):
            continue
        try:
            path = Path(row['local_path'])
            if digest(path) != row['sha256']:
                raise RuntimeError('本地收集副本校验失败')
            stat = path.stat()
            relative = remote_relative(db,cfg,row)
            uploader.one(nas.Candidate(path,relative,stat.st_size,stat.st_mtime_ns,row['sha256']),verify_all=True)
            with db:
                db.execute("UPDATE files SET status='done',uploaded_at=? WHERE chat=? AND id=?",
                           (datetime.now(TZ).isoformat(),row['chat'],row['id']))
            count += 1
            print('已上传：', relative)
            if limit and count >= limit:
                break
        except Exception as exc:
            LOG.warning('NAS 文件上传待重试：%s', exc)
    # Export even with zero new uploads, so a failed ledger write retries next poll.
    write_ledger(db,cfg,Path(cfg['nas']['target_root']))
    return count


def write_ledger(db, cfg, target):
    from openpyxl import Workbook, load_workbook
    from main import TZ
    target.mkdir(parents=True,exist_ok=True)
    path = target/'文件台账.xlsx'
    # A byte lock on the SMB share serializes read/merge/replace across processes.
    lock = open(target/'.wechat-ledger.lock','a+b')
    temporary = target/f'.ledger-{uuid.uuid4().hex}.xlsx'
    try:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0); lock.write(b'0'); lock.flush(); lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        wb = load_workbook(path) if path.exists() else Workbook()
        ws = wb['文件台账'] if '文件台账' in wb.sheetnames else wb.create_sheet('文件台账')
        headers = ['记录ID','群名','群ID','消息日期','原文件名','大小（字节）','SHA256','NAS相对路径','收集时间','上传时间','状态']
        if ws.cell(1,1).value is None:
            ws.append(headers) if ws.max_row == 0 else None
            for i,h in enumerate(headers,1): ws.cell(1,i,h)
        if [ws.cell(1,i).value for i in range(1,len(headers)+1)] != headers:
            wb.close()
            raise ValueError('NAS 台账列结构不匹配，请保留原表后更名再重试')
        existing = {ws.cell(i,1).value:i for i in range(2,ws.max_row+1)}
        names = {g['username']:g['name'] for g in cfg['groups']}
        rows = db.execute("SELECT f.*,m.ts FROM files f LEFT JOIN messages m ON m.chat=f.chat AND m.id=f.id WHERE f.status='done' AND f.relative IS NOT NULL").fetchall()
        for row in rows:
            identity = hashlib.sha256((cfg.get('database_account','')+'|'+row['chat']+'|'+row['id']).encode()).hexdigest()
            meta = json.loads(row['payload'])
            values = [identity,names.get(row['chat'],row['chat']),row['chat'],datetime.fromtimestamp(row['ts'] or 0,TZ).strftime('%Y-%m-%d'),meta['name'],meta['size'],row['sha256'],row['relative'],row['collected_at'],row['uploaded_at'],'已上传并校验']
            index = existing.get(identity,ws.max_row+1)
            for column,value in enumerate(values,1):
                cell = ws.cell(index,column,value)
                if isinstance(value,str): cell.data_type = 's'  # Chat/file names are data, including '=' prefixes.
            existing[identity] = index
        ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
        for col,width in {'A':24,'B':24,'C':30,'D':14,'E':40,'F':18,'G':30,'H':75,'I':30,'J':30,'K':22}.items():
            ws.column_dimensions[col].width=width
        if 'Sheet' in wb.sheetnames and len(wb.sheetnames)>1 and wb['Sheet'].max_row==1 and wb['Sheet']['A1'].value is None:
            del wb['Sheet']
        try:
            wb.save(temporary)
        finally:
            wb.close()
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)
        lock.close()

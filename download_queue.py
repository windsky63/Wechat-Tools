"""Persistent download backoff; a missing file is never assumed expired."""
import json
import time
import hashlib
from pathlib import Path


def resolve_attachment_roots(cfg, reader):
    """Use the database reader's verified account, never all sibling accounts."""
    from main import LOG
    if cfg.get('attachment_roots'):
        return cfg['attachment_roots']
    account = getattr(reader, 'account_directory', None)
    if account is None or not Path(account).is_dir():
        return []
    account = Path(account).resolve()
    candidates = [account/'msg'/'file', account/'FileStorage'/'File']
    roots = [str(p) for p in candidates if p.is_dir()]
    # Also support new/changed storage layouts and a not-yet-created file
    # subdirectory, without creating or changing any WeChat-owned directory.
    cfg['attachment_roots'] = roots or [str(account)]
    LOG.info('从当前微信账户自动识别附件搜索目录：%s', '；'.join(cfg['attachment_roots']))
    return cfg['attachment_roots']


def download_pending(db, cfg, reader, download=None, now=None):
    from main import find_attachment, attachment_source, local_attachment_candidates, digest, LOG
    options = cfg.get('attachment_download', {})
    if not options.get('enabled', True):
        return 0
    roots = [str((cfg['_base']/p).resolve()) for p in resolve_attachment_roots(cfg, reader)]
    if not roots or not any(Path(p).is_dir() for p in roots):
        LOG.warning('未能识别微信附件目录；请检查账户数据目录，或手动设置 attachment_roots')
        return 0
    if download is None:
        from wechat_local.wechat_uia import WindowsUIASender
        def download(name, request):
            return WindowsUIASender(cfg['uia_profile']).download_file(name, json.dumps(request))
    now = time.time() if now is None else now
    rows = db.execute("SELECT f.*,m.ts,m.sender FROM files f LEFT JOIN messages m ON m.chat=f.chat AND m.id=f.id WHERE f.status='pending' AND f.download_next<=? ORDER BY f.download_next,f.id", (now,)).fetchall()
    count = 0
    limit = max(1, min(10, int(options.get('batch_size', 2))))
    for row in rows:
        group = next((g for g in cfg['groups'] if g['username'] == row['chat'] and g.get('collect_files', True) and not g.get('is_summary_target', False)), None)
        if group is None:
            continue
        meta = json.loads(row['payload'])
        if attachment_source(db, row, meta, roots) is not None:
            continue
        if not meta.get('md5') and local_attachment_candidates(meta,roots):
            detail='本地已有同名及大小匹配的文件，但消息日期与版本尚不能唯一关联；待匹配，不重复下载'
            with db:
                db.execute('UPDATE files SET download_error=?,download_next=? WHERE chat=? AND id=?',
                           (detail,now+300,row['chat'],row['id']))
            LOG.info('附件待匹配：%s；%s',meta['name'],detail)
            continue
        attempts = row['download_attempts'] + 1
        try:
            duplicates = db.execute("SELECT count(*) FROM files WHERE chat=? AND json_extract(payload,'$.name')=?",
                                    (row['chat'], meta['name'])).fetchone()[0]
            matches = [c for c in reader.contacts(group['name']) if group['name'] in (c.get('nick_name'), c.get('remark'))]
            if len(matches) != 1 or matches[0]['username'] != row['chat']:
                raise RuntimeError('下载目标群名不唯一或群 ID 不匹配')
            labels = [row['sender']] if row['sender'] else []
            if row['sender']:
                for contact in reader.contacts(row['sender']):
                    if contact.get('username') == row['sender']:
                        labels.extend(contact.get(k) for k in ('nick_name', 'remark') if contact.get(k))
            minute = int(row['ts'] or 0)//60
            peers = db.execute("SELECT m.ts,m.sender FROM files f JOIN messages m ON m.chat=f.chat AND m.id=f.id "
                               "WHERE f.chat=? AND json_extract(f.payload,'$.name')=? AND m.ts>=? AND m.ts<?",
                               (row['chat'],meta['name'],minute*60,(minute+1)*60)).fetchall()
            request = dict(group=group['name'], chat=row['chat'], meta=meta, roots=roots,
                           identity=dict(timestamp=row['ts'], senders=labels, required=duplicates > 1,
                                         require_seconds=len(peers)>1,
                                         require_sender=sum(p['ts']==row['ts'] for p in peers)>1,
                                         indistinguishable=sum(p['ts']==row['ts'] and p['sender']==row['sender'] for p in peers)>1),
                           fresh_only=duplicates > 1 and not meta.get('md5'),
                           staging=str((cfg['_base']/cfg.get('collection_root','runtime/collected')).parent/'downloads'/
                                       hashlib.sha256((row['chat']+'|'+row['id']).encode()).hexdigest()/meta['name']),
                           scroll_percent=row['download_cursor'],
                           timeout_seconds=max(5, min(120, int(options.get('timeout_seconds', 40)))),
                           history_pages=max(0, min(50, int(options.get('history_pages', 10)))))
            result = download(group['name'], request)
            status = result.get('status')
            if status not in ('downloaded', 'expired', 'retry'):
                raise RuntimeError('下载器返回未知状态')
            detail = result.get('detail', '')
            if status == 'downloaded':
                staged = Path(result.get('path',''))
                if (str(staged) == request['staging'] and staged.is_file() and staged.stat().st_size == meta['size']
                        and digest(staged) == result.get('sha256')
                        and (not meta.get('md5') or digest(staged,'md5') == meta['md5'])):
                    with db:
                        db.execute('UPDATE files SET download_path=?,download_sha256=? WHERE chat=? AND id=?',
                                   (str(staged), result['sha256'], row['chat'], row['id']))
                elif request['fresh_only'] or find_attachment(meta, roots) is None:
                    status, detail = 'retry', '下载结果未通过本地大小及 MD5 匹配'
        except Exception as exc:
            # No arbitrary window contents or credentials in persistent errors.
            status, detail = 'retry', '下载操作未完成：' + type(exc).__name__
            if isinstance(exc, RuntimeError):
                detail += '；' + str(exc)[:300]
            result = {}
        next_try = now + min(3600, max(30, int(options.get('retry_seconds', 60))) * 2**min(attempts-1, 6))
        with db:
            cursor = max(0, min(100, float(result.get('scroll_percent', row['download_cursor']))))
            db.execute('UPDATE files SET status=?,download_attempts=?,download_next=?,download_error=?,download_cursor=? WHERE chat=? AND id=?',
                       ('expired' if status == 'expired' else 'pending', attempts, next_try, detail, cursor, row['chat'], row['id']))
        LOG.info('附件下载 %s：%s；%s', status, meta['name'], detail)
        count += 1
        if count >= limit:
            break
    return count

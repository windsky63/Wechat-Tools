"""Explicit live checks, isolated from production scheduling and upload progress."""
from pathlib import Path
from datetime import datetime
import json
import time


def run_test(args, reader, cfg):
    import main
    from project_reports import source_groups
    groups = [g for g in source_groups(cfg) if not args.group or g['username'] == args.group]
    if not groups:
        raise ValueError('请先在 config.py 配置 groups；--group 必须匹配已配置群 ID')
    from setup_check import choose_group
    aggregate_preview = args.test == 'aggregate-preview'
    group = groups[0] if aggregate_preview else choose_group(groups)
    cfg = {**cfg, 'groups': groups if aggregate_preview else [group]}
    # Separate state for every run, so tests cannot consume scheduled summaries or upload jobs.
    stamp = datetime.now(main.TZ).strftime('%Y%m%d-%H%M%S-%f')
    base = cfg['_base']/'runtime'/'tests'/stamp
    base.mkdir(parents=True)
    cfg['collection_root'] = str(base/'collected')
    print('测试群：', '全部已启用摘要的配置群' if aggregate_preview else group['name'])
    print('测试目录：', base)
    db = main.open_state(base/'test.sqlite3')
    try:
        main.capture(db,reader,cfg)
        if aggregate_preview:
            from project_reports import raw_sources, summarize_all
            end = time.time(); start = end-86400
            period = f'{datetime.fromtimestamp(start,main.TZ):%Y-%m-%d %H:%M} - {datetime.fromtimestamp(end,main.TZ):%Y-%m-%d %H:%M} (UTC+8)'
            sources = raw_sources(db, cfg, start, end)
            text = summarize_all(sources, cfg, period)
            if not text:
                print('无可总结的文字消息，已跳过总结。')
                return
            (base/'aggregate-summary.txt').write_text(text, encoding='utf-8')
            print(text)
            print('汇总预览完成，未发送微信。文件：', base/'aggregate-summary.txt')
            return
        if args.test.startswith('summary'):
            # Tests may be run at any time: inspect the immediately preceding 24 hours.
            end = time.time(); start = end-86400
            period = f'{datetime.fromtimestamp(start,main.TZ):%Y-%m-%d %H:%M} 至 {datetime.fromtimestamp(end,main.TZ):%Y-%m-%d %H:%M}（北京时间，测试）'
            rows = db.execute('SELECT * FROM messages WHERE chat=? AND ts>=? AND ts<? ORDER BY ts,id',
                              (group['username'],start,end)).fetchall()
            text = main.summarize(rows,cfg,group,period)
            if not text:
                print('无可总结的文字消息，已跳过总结。')
                return
            (base/'summary.txt').write_text(text,encoding='utf-8')
            print(text)
            print('读取消息数：',len(rows),'；摘要文件：',base/'summary.txt')
            if args.test == 'summary-send':
                matches = [c for c in reader.contacts(group['name']) if group['name'] in (c.get('nick_name'),c.get('remark'))]
                if len(matches)!=1 or matches[0]['username']!=group['username']:
                    raise ValueError('群名不唯一或群 ID 不匹配，无法发送')
                from wechat_local.wechat_uia import WindowsUIASender
                sent_text = text
                since = time.time()
                WindowsUIASender(cfg['uia_profile']).send(group['name'],sent_text)
                for _ in range(10):
                    if any(r.get('sender_username')==reader.account_id
                           and r.get('content','').replace('\r\n','\n')==sent_text.replace('\r\n','\n')
                           and float(r.get('create_time') or 0)>=since-1 for r in reader.recent(group['username'])):
                        print('测试摘要发送成功，微信数据库已确认。')
                        break
                    time.sleep(1)
                else:
                    raise RuntimeError('发送已提交，数据库暂未确认，请核对微信后再决定是否重试')
            else:
                print('摘要预览完成，未发送微信。')
        else:
            if not group.get('collect_files',True):
                raise ValueError('该群 collect_files 已关闭，请先开启')
            if args.test=='nas' and not cfg['nas'].get('enabled',True):
                raise ValueError('NAS 上传未启用')
            from download_queue import download_pending
            if args.test == 'nas':
                cfg['attachment_download'] = {**cfg.get('attachment_download', {}), 'batch_size': 1}
            download_pending(db, cfg, reader)
            count = main.collect(db,cfg,upload=args.test=='nas',limit=1 if args.test=='nas' else None)
            report = [dict(r) for r in db.execute('SELECT * FROM files')]
            (base/'files-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
            if not count:
                raise RuntimeError('未成功上传文件' if args.test=='nas' else '未收集到文件；请核对搜索目录、群历史记录并先在微信下载附件')
            print(f'测试完成：{count} 个文件；'+('仅上传 1 个附件并更新 NAS Excel 台账。' if args.test=='nas' else '仅收集到本地，未连接 NAS。'))
    finally:
        db.close()

"""One-shot local notifications for committed dispatcher transitions."""
import hashlib
import subprocess
import sys

SCRIPT = """on run argv
display notification (item 2 of argv) with title (item 1 of argv)
end run"""
INSTRUCTION = ('完成通知由台账自动触发，不另行发送。可自行解决的阻塞静默处理；'
               '仅在确实缺少用户决定或授权时给 blocked 追加 --needs-user "具体问题"，不要附日志或敏感信息。')


def enabled(common, prefix):
    marker = common / (prefix + '-notifications.enabled')
    return not marker.is_symlink() and marker.is_file()


def post(title, body):
    subprocess.run(['/usr/bin/osascript', '-e', SCRIPT, title, body],
                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL, timeout=4, check=True)


def committed(common, prefix, task, question=''):
    """Caller has verified the delivery proof and committed the transition."""
    if not enabled(common, prefix):
        return "disabled"
    key = task['id']
    if task['state'] == 'done' and task.get('scope') and not task.get('exempt'):
        if prefix == 'mobile':
            captures = task.get('simulators', {}).get('captures', {})
            if not task.get('viewed') or not (task.get('build_link') or
                    all(captures.get(k) for k in ('ios', 'experience', 'android'))):
                return
            status = '已验收 · iOS 双版本和 Android 已同步'
        else:
            status = '已整合并验收'
        body = task.get('goal') or key
    elif task['state'] == 'blocked' and question:
        status, body = '需要你决定', key + ' · ' + question
    else:
        return "disabled"
    identity = task.get('decision_id') or task.get('event_id') or task.get('dispatch_id')
    if identity is not None:
        key += '\0' + str(identity)
    token = hashlib.sha256((key + '\0' + question).encode()).hexdigest()
    receipt = common / (prefix + '-notice-' + token)
    try:
        # Reserve before the OS call. Never replay an ambiguous submission.
        with receipt.open('x') as log:
            log.write('pending\n')
            log.flush()
            try:
                project = 'Mobile' if prefix == 'mobile' else 'Super-Codex'
                post(project + ' · ' + status, ' '.join(body.split())[:140])
            except (OSError, subprocess.SubprocessError):
                log.write('unconfirmed\n')
                print('系统通知未确认，任务状态已保存，请在执行会话说明。', file=sys.stderr)
            else:
                log.write('submitted\n')
                return 'submitted'
    except FileExistsError:
        return
    except OSError:
        print('通知回执写入失败，任务状态已保存。', file=sys.stderr)


def reserve(db, task, kinds):
    """Attach effects to the event being committed, never to its text."""
    key = task['id']
    version = db.execute('select max(rowid) from events where id=?', (key,)).fetchone()[0]
    db.execute('create table if not exists effects(task text,version integer,kind text,status text,primary key(task,version,kind))')
    db.executemany("insert into effects values(?,?,?,'pending')", [(key,version,k) for k in kinds])
    return key, version


def consume(db, ref, kind, submit):
    key, version = ref
    with db:
        changed = db.execute("""update effects set status='unknown' where task=? and version=? and kind=? and status='pending'
            and exists (select 1 from events origin join events current on current.id=origin.id
                where origin.id=effects.task and origin.rowid=effects.version
                and current.rowid=(select max(rowid) from events where id=effects.task)
                and (current.rowid=origin.rowid or
                    (json_extract(origin.data,'$.state')='done' and json_extract(origin.data,'$.event_id')>0
                     and json_remove(origin.data,'$.acked','$.turn_id')=json_remove(current.data,'$.acked','$.turn_id'))))""",
            (key,version,kind)).rowcount
    if not changed:
        return
    status = submit()
    with db:
        db.execute("update effects set status=? where task=? and version=? and kind=? and status='unknown'",
                   (status or 'unknown',key,version,kind))

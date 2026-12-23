"""Source-pinned fast-forward for a clean, claimed repair or fork fallback."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

from . import cli as c, coordination as group


def differences(base, roots):
    # Compare the actual main worktree against the repair commit, including
    # untracked files already present in that commit's synthetic tree.
    def names(*args):
        return set(c.git('--literal-pathspecs',*args,'--',*roots,cwd=c.common.parent).split('\0'))-{''}
    dirty=names('diff','--no-renames','--name-only','-z',base)
    dirty.update(names('ls-files','--others','--exclude-standard','-z'))
    result={}
    for name in sorted(dirty):
        stamp=c.main_version(name)
        if stamp!=c.version(base,name):
            result[name]=stamp
    return result


def verify_inputs(task):
    plan=task.get('repair_base')
    if not plan:
        return
    if plan.get('prerequisite'):
        # The original dependency is an immutable commit, not today's dirty main.
        c.require(c.git('rev-parse',task['base']+'^{tree}') ==
                  c.git('rev-parse',plan['prerequisite']+'^{tree}'), '依赖快照不符')
        return
    changed=differences(task['base'],plan['inputs'])
    c.require(all(c.main_version(name)==tuple(stamp) for name,stamp in plan['versions'].items()),
              '公共修复依赖变化，停止验收')
    c.require(not set(changed).difference(task['scope']),'公共修复依赖变化，停止验收')


def source_pin(db,t):
    c.require(t and t.get('local_review') and t.get('delivery')=='claimed' and t.get('dispatch_id')
              and t.get('review_revision') and t['state'] in ('review','blocked','done'),
              '依赖来源缺少核对记录')
    row=db.execute('select data from events where rowid=? and id=?',
                   (t['review_revision'],t['id'])).fetchone()
    original=json.loads(row[0]) if row else {}
    c.require(original.get('state')=='review' and c.test_pin(original)==c.test_pin(t)
              and original.get('local_review')==t['local_review'] and original.get('review')==t['review'],
              '来源核对事件与绑定不符')
    if t['state']=='done':
        group.check_acceptance(t)
    else:
        c.checked_binding(t)
    return c.test_pin(t)


def inventory(db,tasks,t,roots,ids):
    pins={k:source_pin(db,tasks.get(k)) for k in ids}
    c.require(all(pin['thread']!=t['thread'] and pin['directory']!=t['directory']
                  for pin in pins.values()), '依赖来源不能占用修复工作树')
    if not t.get('repair'):
        dep=t['rotation']['verified_dependency']
        source=tasks.get(dep['id'],{})
        c.require(ids==[dep['id']] and dep['id'] in t['after'] and source.get('state')=='done'
                  and source.get('event_id')==dep['event'] and source.get('head')==dep['head'],
                  '原计划的已验收依赖不匹配')
        c.require_ancestor(t['rotation']['main'], dep['head'], '原依赖不含主线版本')
        names=c.git('diff','--no-renames','--name-only','-z',t['base'],dep['head'],'--').split('\0')[:-1]
        c.require(not c.overlaps(names,t['scope']) and not differences(t['base'],t['scope'])
                  and all(c.overlaps([name],roots) for name in names), '依赖范围不全或写入范围已变化')
        versions={name:c.version(dep['head'],name) for name in names}
        c.require(all(versions.values()), '依赖快照不允许删除')
        return dict(id=t['id'],start=t['base'],binding=c.digest(t),inputs=roots,
                    sources=pins,files=dict.fromkeys(names,dep['id']),versions=versions,
                    prerequisite=dep['head'])
    for key,pin in t['repair']['targets'].items():
        c.require(group.block_pin(tasks[key])==pin and group.cases(tasks[key])==t['repair']['cases'],
                  '关联阻塞已变化')
    changes=differences(t['base'],roots)
    c.require(not set(changes).intersection(t['scope']),'测试起点与主目录不同')
    providers={}
    for name,stamp in changes.items():
        matches=[k for k in ids if name in tasks[k]['paths']
                 and c.version(tasks[k]['head'],name)==stamp
                 and c.version(tasks[k]['base'],name)==c.version(t['base'],name)]
        c.require(len(matches)==1,'缺少唯一、前后版本一致的依赖来源 '+name)
        providers[name]=matches[0]
    return dict(id=t['id'],start=t['base'],binding=c.digest(t),inputs=roots,
                sources=pins,files=providers,versions=changes)


def stage(plan):
    with tempfile.TemporaryDirectory() as folder:
        env=dict(os.environ,GIT_INDEX_FILE=str(Path(folder,'index')))
        def run(*args,data=None):
            return subprocess.check_output(['git',*args],env=env,input=data).decode().strip()
        run('read-tree',plan['start'])
        entries=''.join(f'{mode} {blob}\t{name}\0' for name,(mode,blob) in plan['versions'].items())
        run('update-index','-z','--index-info',data=os.fsencode(entries))
        return run('write-tree')


def prepare(ledger,args):
    with c.delivery_lock(args.id,nested=False), sqlite3.connect(ledger) as db:
        db.execute('BEGIN IMMEDIATE')
        tasks=c.latest_tasks(db)
        t=tasks.get(args.id)
        pinned = (t and not t.get('repair') and t.get('fork_failure') and t.get('after')
                  and t.get('rotation',{}).get('phase')=='bound' and t['rotation'].get('verified_dependency'))
        c.require(t and t['state']=='blocked' and (pinned or (t.get('repair') and
                  sorted(t['scope'])==group.files(t['repair']['cases']))), '需要已协调的阻塞修复单或已绑定的原计划依赖')
        role=c.control(db)
        if not args.apply and os.environ.get('CODEX_THREAD_ID')==role['current']:
            c.coordinator(role)
        else:
            c.require_owner(t)
        c.require(not role['pending'] and not any(x['id']!=t['id'] and x['state'] not in ('done','cancel')
                  and (x.get('thread')==t['thread'] or x.get('directory')==t['directory'])
                  for x in tasks.values()),'绑定占用或交接中')
        roots=sorted(set(args.inputs+t['scope']))
        c.require(all(Path(n).parts and not Path(n).is_absolute() and str(Path(n))==n
                      and not {'..','.git'}.intersection(Path(n).parts) for n in roots),'输入路径无效')
        if t.get('repair_base'):
            saved=t['repair_base']
            c.require(saved['inputs']==roots and set(saved['sources'])==set(args.source)
                      and (not args.apply or args.apply==saved['token']),'已有不同依赖基线')
            group.untouched(t)
            verify_inputs(t)
            return dict(id=t['id'],base=t['base'],applied=True)
        plan=inventory(db,tasks,t,roots,sorted(set(args.source)))
        token=c.digest(plan)
        marker='refs/agent-repair/'+t['id']+'/'+token
        prior=c.git('for-each-ref','--format=%(objectname)',marker)
        root=t['directory']
        current=c.git('rev-parse','HEAD',cwd=root)
        c.require(current==t['base'] or prior==current,'修复工作树已有其他提交')
        group.untouched(dict(t,base=current))
        if not args.apply:
            return dict(plan,token=token,applied=False)
        c.require(args.apply==token,'依赖或绑定变化，请重新核对预览')
        tree=stage(plan)
        if pinned:
            c.require(tree==c.git('rev-parse',plan['prerequisite']+'^{tree}'),'不完整的依赖快照')
        if prior:
            c.require(c.git('rev-parse',prior+'^{tree}')==tree and c.git('show','-s','--format=%P',prior)==t['base'],
                      '中断恢复引用不符')
            head=prior
        else:
            c.require(plan['files'],'没有依赖差异')
            head=c.git('commit-tree',tree,'-p',t['base'],'-m','Verified regression inputs for '+t['id'])
            c.git('update-ref',marker,head,'')
        c.require(inventory(db,tasks,t,roots,sorted(set(args.source)))==plan,'依赖变化，停止快进')
        group.untouched(dict(t,base=current))
        if current!=head:
            for name in plan['files']:
                path=Path(root,name)
                c.require(path.resolve()==path and (c.file_version(root,name) if path.exists() else None)
                          ==c.version(current,name),'工作树实物冲突 '+name)
            c.git('merge','--ff-only','--no-overwrite-ignore','--quiet',head,cwd=root)
        group.untouched(dict(t,base=head))
        c.require(not c.drift(root,t['scope'] if pinned else roots) and inventory(db,tasks,t,roots,sorted(set(args.source)))==plan,
                  '快进后依赖变化，保留现场')
        t.update(base=head,repair_base=dict(plan,token=token))
        c.save(db,t)
        return dict(id=t['id'],base=head,applied=True,scope=t['scope'])

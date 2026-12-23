"""Pure routing decisions. The caller supplies Git paths and the full base-to-head diff.

A decision never grants permission, verifies evidence or dispatches work.
"""
import re


_CONSENT = r'(?:选择|确认|决定|决策|批准|授权|拍板|取舍|同意|许可)'
_DECISION = re.compile(
    r'先(?:别|不要|不许)|暂(?:时)?(?:别|勿|不要|不许)|(?:待|等|等到|等待)我(?:确认|选|拍板|同意|决定|批准)|'
    r'(?:请|要|须|得)?先问我|未授权(?:修改|操作|执行)|未经(?:我|用户)(?:同意|允许|批准)|'
    r'\b(?:wait for my |ask me (?:before|first)|do not (?:change|edit|modify|start))|'
    r'(?<![无不])(?:需要?|须|必须|等待?|请|交由|待)(?:先)?(?:征得|获得|取得|请求)?'
    r'(?:用户|本人)(?:的|先)?' + _CONSENT + r'|'
    r'(?:用户|本人)(?:仍|还)?(?:需要?|须|必须|尚未|未)(?:先)?(?:征得|获得|取得)?' + _CONSENT + r'|'
    r'(?:先|待)(?:征得|获得|取得)(?:用户|本人)?(?:的)?(?:同意|许可|批准|授权)|'
    r'(?<![无不])(?:需要?|须|必须|尚未|未)(?:先)?(?:征得|获得|取得)(?:用户|本人)?(?:的)?'
    r'(?:同意|许可|批准|授权)|'
    r'产品(?:方向|规则|目标)(?:冲突|待定)|重大产品取舍|'
    r'超出(?:本次|当前)?(?:任务|授权|允许)?范围|跨作用域|越过(?:授权|权限)边界|'
    r'(?:^|[，,\s])未授权(?:$|[，,。\s])|无权(?:操作|访问|修改|执行)|'
    r'(?:缺少|没有|尚未获得|未获)(?:必要)?(?:权限|授权)|(?:权限|授权)(?:不足|不够|已?撤销(?!后)|已?过期|失效)|'
    r"\b(?:(?<!not )(?:needs?|requires?|awaiting|pending|waiting for) (?:the )?user(?:[’']s)? "
    r'(?:choice|decision|confirmation|approval|consent|permission)|'
    r'(?:needs?|must|requires?|awaiting|pending) (?:obtain )?(?:consent|approval|permission)|'
    r'user (?:approval|consent|confirmation) (?:required|pending)|'
    r'(?:outside|out of) (?:the )?(?:authorized )?scope|cross[- ]scope|'
    r'permission denied|(?:missing|insufficient) (?:access|permissions?|authorization)|'
    r'authorization (?:revoked|expired)|not authorized|unresolved product choice)\b', re.I)
_SCENARIO = re.compile(
    r'多(?:个)?入口|跨页|跨端|手势|视觉方案|交互方案|兼容|反复返工|'
    r'\b(?:gestures?|swipe|compatibility|multiple (?:screens|entry points)|'
    r'visual (?:alternatives|options)|interaction design)\b', re.I)

# Narrow exception for a cosmetic removal in the brief. Never strip code or path signals.
_COSMETIC = re.compile(
    r'删除(?:一个|一条)?(?:多余|重复)?的?(?:提示|文案|标签|空行|空格|按钮|图标)|'
    r'\b(?:remove|delete) (?:(?:an?|the|extra|redundant|duplicate) )*'
    r'(?:hint|label|button|icon|tooltip|whitespace|blank line)s?\b', re.I)

_CAMEL = re.compile(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])')
_FLUTTER_LOCAL = re.compile(r'\bsetState\s*\(\s*(?=\()')
_HIGH = re.compile(
    r'数据|写入|写盘|持久化|迁移|存储|存档|保存(?:进度|记录|状态|文件)|丢失状态|'
    r'状态(?:机|写|变更|转移|丢失|损失|覆盖|恢复|不一致|错乱)|'
    r'落盘|写文件|覆盖文件|替换文件|读写|鉴权|鉴别身份|身份验证|鉴别权限|管理员|提权|越权|'
    r'权限|授权|凭据|密钥|签名材料|访问控制|并发|互斥|事务|死锁|加锁|解锁|竞态|'
    r'投递|派单|分叉|换班|回执|恢复|备份|回滚|清理|删除|回收|跨天|跨日|跨午夜|次日(?:重启|重新打开)|'
    r'外发|对外发布|付费|'
    r'(?<![a-z])(?:'
    r'data|databases?|db|storage|sql(?:ite\d*)?|migrat[a-z]*|persist[a-z]*|ledger|'
    r'writes?|writing|wrote|saved?|saving|prefs|preferences|user defaults|localstorage|indexeddb|'
    r'insert|upsert|truncate|state|transactions?|atomic|fsync|'
    r"""open\([^()\n]*,\s*(?:mode\s*=\s*)?['"](?:[awx][bt]?\+?|[rawx]\+[bt]?|r[bt]\+)['"]|"""
    r'owner|uid|gid|deny|forbid|thread(?:s|ing)?|worker pool|go\s+\w+\s*\(|'
    r'file mode|open sync|open write|open file|append sync|isolate\.spawn|'
    r'admins?|administrators?|superusers?|roles?|privileges?|acl|rbac|access|authz|'
    r'allowlist|denylist|allow all|is[ _](?:allowed|staff|root)|can[ _](?:edit|view|manage)|'
    r'login|jwt|grant|granted|file output stream|set item|append file|create file|'
    r'permissions?|auth(?:enticated|enticate|entication|orize|orized|ization)?|oauth|'
    r'credentials?|passwords?|secrets?|tokens?|revoked?|signing|chmod|chown|sudo|'
    r'concurr[a-z]*|mutex|(?:dead|un|f)?lock(?:ed|s|ing)?|race|semaphore|compare and swap|'
    r'dispatch(?:er|ing)?|deliver(?:y|ies|ed)?|fork(?:ed|ing)?|receipts?|workflow|handoff|'
    r'restored?|recover(?:y|ed)?|rollback|resumed?|backups?|cleanup|prune|'
    r'delet(?:e|ed|ion|ing)|remov(?:e|ed|al|ing)|unlink|rmtree|rmdir|rm|'
    r'git\s+(?:push|reset\s+--hard|clean)|publish|payments?|drop\s+table|update\s+\w+\s+set'
    r')(?![a-z])')
_OPAQUE = re.compile(
    r'^(?:GIT binary patch|Binary files |deleted file mode |(?:new|old)(?: file)? mode (?:100755|120000|160000))',
    re.M)

# Even a task described as cosmetic can replace live files or remove a guard.
# Match both sides of a hunk, never unrelated unchanged context.
_BEHAVIOR = re.compile(
    r'\bgo\s+[\w.]+\s*\(|'
    r'\b(?:replace|rename|move|copy(?:file|tree|2)?|put|clear|fopen)(?:Sync)?\s*\(|'
    r'(?:^[+-]?|[;&|])[ \t]*(?:cp|mv|install)\s+|'
    r'^[+-]?[ \t]*(?:return\s+(?:false|none|null|nil|0|401|403)\b|(?:raise|throw|deny|reject|forbid)\b)',
    re.I | re.M)


# Control flow, guard removals and new executable calls require evidence.
# Match a small vocabulary of presentational changes as local UI edits.
_CONTROL = re.compile(
    r'\b(?:if|unless|guard|assert|return|switch|raise|throw|yield|await|async|case|'
    r'process|thread|future|promise|spawn|taskgroup|executor|goroutine|synchronized|'
    r'multiprocessing|parallel|coroutine|isolate|eventloop|semaphore)\b|'
    r'\b\w*(?:Async|Future|Thread|Executor|Process|Pool|Worker)\b|'
    r'(?<!\w)(?:!=|!==|===|==|&&|\|\|)|\b(?:run|start|schedule|launch)\s*\(',re.I)
_UI_CALL = re.compile(r'^(?:Text|Padding|EdgeInsets|SizedBox|Color|Icon|FontWeight|TextStyle|'
                      r'Align|Spacer|Image|Center|Row|Column|Expanded|Container|BoxDecoration|'
                      r'BorderRadius|Offset|Positioned|SafeArea|setState)$')


def behavior(changed, paths):
    if _CONTROL.search(changed):
        return True
    if not any(p.lower().endswith(('.go','.py','.js','.ts','.dart','.kt','.swift','.rs','.java',
                                   '.sh','.zig','.cc','.cpp','.rb','.php','.tsx','.html','.vue')) for p in paths):
        return False
    return any(not _UI_CALL.fullmatch(f) for f in re.findall(r'\b([A-Za-z_]\w*)\s*\(',changed))


def _sensitive(text):
    # Split identifiers, so e.g. checkPermission is recognized but author and clock are not.
    return bool(_HIGH.search(_CAMEL.sub(' ', text.replace('SQLite', 'Sqlite')).lower()))


def _changed(diff):
    # Both removed safeguards and added behavior matter. Exclude unchanged context
    # (often persistence code next to a purely visual change).
    if not diff.startswith(('diff --git ', '--- ', '@@ ')):
        return diff
    return '\n'.join(line[1:] for line in diff.split('\n') if line.startswith(('+', '-')))


def _valid_path(name):
    return (isinstance(name, str) and not re.search(r'^[A-Za-z]:|[\x00-\x1f\\]', name)
            and all(part.lower() not in ('', '.', '..', '.git') for part in name.split('/')))


def decide(task, *, diff=''):
    """Return the next gate, retaining any review requirement while paused."""
    scope = task.get('scope', [])
    paths = task.get('paths', [])
    if not all(isinstance(group, (list, tuple)) and all(map(_valid_path, group))
               for group in (scope, paths)):
        return dict(next='decision', reason='路径或授权范围不明确', requires_review=True)
    if not isinstance(diff, str) or any(task.get(k) is not None and not isinstance(task[k], str)
                                        for k in ('risk', 'goal', 'accept')):
        return dict(next='investigate', reason='任务信息或差异格式不明', requires_review=True)
    risk = (task.get('risk') or '').strip().lower()
    failed = task.get('failed_rounds', 0)
    brief = '\n'.join((task.get('goal') or '', task.get('accept') or ''))
    changed = _changed(diff)
    if risk == 'high' or _sensitive(risk):
        reason = '任务已标为高风险'
    elif any(map(_sensitive, (*scope, *paths))):
        reason = '授权范围或实际路径涉及高风险操作'
    elif _sensitive(_COSMETIC.sub('', brief)) or _BEHAVIOR.search(brief):
        reason = '目标或验收要求涉及高风险操作'
    elif behavior(changed, paths) or _OPAQUE.search(diff) or _BEHAVIOR.search(changed) or _sensitive(_FLUTTER_LOCAL.sub('(', changed)):
        reason = '净差异涉及高风险操作或不透明变更'
    else:
        reason = ''

    def result(step, message):
        return dict(next=step, reason=message, requires_review=bool(reason))

    if (task.get('needs_user') or risk in ('decision', 'outside')
            or _DECISION.search(brief) or _DECISION.search(risk)):
        return result('decision', '需先确认用户选择或操作权限')
    if 'scope' in task and ((diff and not scope) or any(
            not any(p == s or p.startswith(s + '/') for s in scope) for p in paths)):
        return result('decision', '实际变更超出授权范围')
    if type(failed) is not int or failed < 0 or failed >= 2:
        return result('investigate', '连续两轮未收敛或轮次不明，先排查原因')
    if reason:
        return result('independent_review', reason)
    if failed or risk == 'scenario' or len(set(scope)) > 1 or len(set(paths)) > 1 or _SCENARIO.search(brief):
        return result('scenario_check', '需补充专项场景验证')
    return result('project_acceptance', '局部低风险改动，保留项目验收')

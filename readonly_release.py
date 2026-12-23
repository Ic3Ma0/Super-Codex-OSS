"""Local, opt-in read-only commands. Never select a lifecycle writer."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parent
RELEASES = ROOT / '.git' / 'readonly-releases'
REPORTS = ('v2-status','resource-preview','route-check','receipt-check')
LOCAL = ('archive-verify','blind-plan','blind-score')
COMMANDS = ('health','inspection-v2','compare','compare-plan','observation',*REPORTS,*LOCAL,'search-fallback','record-preview','adapter-info')


def fingerprint(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('文件异常')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(path):
    if path.resolve() != path:
        raise ValueError('路径已变化')
    st = path.stat()
    return hashlib.sha256(f'{path}/{st.st_dev}/{st.st_ino}'.encode()).hexdigest()


def selected(command, common=None):
    if command not in COMMANDS or RELEASES.resolve() != RELEASES:
        raise ValueError('只读入口无效')
    pointer = RELEASES / 'active.json'
    if pointer.is_symlink() or not pointer.is_file():
        raise ValueError('尚未启用')
    cfg = json.loads(pointer.read_bytes())
    if (cfg['launcher'] != fingerprint(Path(__file__).resolve())
            or cfg['entry'] != fingerprint(ROOT/'dispatch.py')):
        raise ValueError('启动文件有变化')
    if common is None:
        common = Path(subprocess.check_output(
            ['git','rev-parse','--path-format=absolute','--git-common-dir'],
            text=True, timeout=5).strip()).resolve(strict=True)
    project = cfg['projects'].get(identity(common), {})
    if project.get(command) is not True:
        raise ValueError('当前项目未启用该能力')
    if command in REPORTS + LOCAL + ('search-fallback','record-preview','adapter-info'):
        check_sources(cfg)
    if command in ('health','inspection-v2',*REPORTS,'search-fallback','record-preview','adapter-info'):
        prefix = project['prefix']
        if prefix not in ('mobile', 'agent'):
            raise ValueError('适配不明')
        ledger = common / (prefix+'-dispatch.sqlite3')
        if (not ledger.is_file() or project['generation'] != identity(ledger)
                or any(os.path.lexists(str(ledger)+s) for s in ('-wal','-journal','-shm'))):
            raise ValueError('台账已变化或正在使用，请稍后核实')
        if prefix == 'mobile':
            tools = common.parent/'tools'
            for name in ('dispatch.py','dispatch_project.py','simulator_delivery.py'):
                if fingerprint(tools/name) != project['adapter'][name]:
                    raise ValueError('项目适配已变化')
    version = cfg['version']
    if not re.fullmatch(r'[0-9a-f]{20}',version):
        raise ValueError('版本无效')
    binary = RELEASES / version / 'boardsearch'
    stamp = binary.with_suffix('.sha256')
    if (binary.resolve()!=binary or fingerprint(binary)!=cfg['sha256']
            or stamp.is_symlink() or not stamp.is_file() or stamp.read_bytes()!=cfg['sha256'].encode()
            or not os.access(binary, os.X_OK)):
        raise ValueError('程序未校验')
    return binary, project, cfg


def inspection_args(options):
    if not options:
        return ['--all']
    if (len(options) != 4 or options[0] != '--since' or options[2] != '--marker'
            or not re.fullmatch(r'0|[1-9][0-9]{0,18}', options[1])
            or int(options[1]) > (1 << 63) - 1
            or not re.fullmatch(r'[0-9a-f]{64}', options[3])):
        raise ValueError('需要配对的 --since 和 --marker')
    return ['--all', *options]


def check_sources(cfg):
    for name in ('cli','board','board_index','evaluation','field','blind','bundle_restore'):
        if cfg['sources'][name] != fingerprint(ROOT/'agent_dispatch'/(name+'.py')):
            raise ValueError('选择的程序文件发生变化')


def run(command, options=(), adapter=None):
    try:
        binary, project, cfg = selected(command)
        if adapter is not None:
            if project.get('adapter-info') is not True or adapter != project.get('prefix'):
                raise ValueError('此项目适配入口尚未启用')
            check_sources(cfg)
            if adapter == 'mobile' and fingerprint(Path(sys.argv[0]).absolute()) != project['adapter']['dispatch.py']:
                raise ValueError('请从登记的应用入口执行')
        if command in REPORTS + LOCAL:
            from agent_dispatch import field
            try:
                report = field.run(command, options, binary, project, cfg)
            except field.FAILURES:
                raise ValueError('输入、归档或快照无效，保留原件并核对依据') from None
            if selected(command) != (binary, project, cfg):
                raise ValueError('核对期间版本变化')
            print(json.dumps(report,ensure_ascii=False))
            return
        if options and command != 'inspection-v2':
            raise ValueError('不接受附加参数')
        if command in ('compare','compare-plan','observation'):
            if cfg.get('evaluation') != fingerprint(ROOT/'agent_dispatch/evaluation.py'):
                raise ValueError('评估程序版本已变化')
            from agent_dispatch.evaluation import process
            payload = process(command, sys.stdin.buffer)
            if command != 'compare':
                if selected(command) != (binary, project, cfg):
                    raise ValueError('核对期间版本变化')
                print(json.dumps(payload, ensure_ascii=False))
                return
            args = ['core','compare']
        else:
            args = ['core','--prefix',project['prefix']]
            args += ['health'] if command=='health' else ['inspection', *inspection_args(options)]
            payload = b''
        result = subprocess.run([binary,*args],timeout=30,stdout=subprocess.PIPE,input=payload)
        if result.returncode:
            raise SystemExit(result.returncode)
        report = json.loads(result.stdout)
        if command == 'health' and (report.get('mode')!='readonly' or
                                    report.get('generation')!=project['generation']):
            raise ValueError('台账身份不匹配')
        if command == 'inspection-v2' and (report.get('mode')!='go-readonly' or
                                           not re.fullmatch(r'[0-9a-f]{64}',report.get('marker',''))):
            raise ValueError('巡检标记无效')
        if command == 'compare' and report.get('source')!='offline':
            raise ValueError('评分来源不匹配')
        if selected(command) != (binary, project, cfg):
            raise ValueError('执行期间版本或台账已变化')
        report['readonly_release'] = {k: cfg[k] for k in ('version','sha256','commit')}
        print(json.dumps(report, ensure_ascii=False))
    except (OSError, KeyError, ValueError, TypeError, AttributeError, RecursionError, subprocess.SubprocessError) as exc:
        raise SystemExit(f'2.0 只读入口未运行，{exc}') from None

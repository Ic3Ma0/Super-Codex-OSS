"""Run the validated Go control core from the target Git repository."""
import os
import json
import uuid
import subprocess
import sys
from agent_dispatch import board_index

if __name__ == '__main__':
    import agent_dispatch as selected
    if hasattr(selected, 'REPOSITORY'):
        import runpy
        if (sys.argv[1:2] == ['--prefix'] and len(sys.argv)>3 and
                sys.argv[2]==selected.PREFIX and sys.argv[3] in ('list','tasks','task-status')):
            del sys.argv[1:3]
        try:
            runpy.run_path(str(selected.REPOSITORY/'dispatch.py'),run_name='__main__')
        except SystemExit as result:
            if result.code not in (0,None):
                raise
        selected.complete_init()
        raise SystemExit(0)


def main():
    sys.dont_write_bytecode = True
    from agent_dispatch.smart import ACTIVE, COMMANDS, PROJECT, enrolled, intercept
    args = sys.argv[1:]
    explicit = args[:1] == ['--prefix'] and len(args) >= 3
    op = args[2:] if explicit else args
    if (os.path.lexists(ACTIVE) and op and (op[0] in COMMANDS + PROJECT +
            ('send','route-check','v2-status','handoff') or op[0] in ('plan','activate','bind','prompt'))):
        from pathlib import Path
        from agent_dispatch.route_tree import git
        try:
            common = Path(git(Path.cwd(),'rev-parse','--path-format=absolute','--git-common-dir').strip())
            mobile = (common/'mobile-dispatch.sqlite3').is_file()
            if explicit and args[1] != ('mobile' if mobile else 'agent'):
                raise SystemExit('项目适配不可绕过')
            if mobile and enrolled(common,'mobile'):
                entry = common.parent/'tools/dispatch.py'
                os.execv(sys.executable,[sys.executable,'-B',str(entry),*op])
            if explicit and not mobile:
                del sys.argv[1:3]
        except (ValueError, OSError, KeyError):
            raise SystemExit('项目或路由绑定已变化，禁止降级投递') from None
    if intercept(sys.argv[1:]):
        return
    # Python remains an explicit compatibility and migration escape hatch.
    if os.environ.get('SUPER_CODEX_CORE') == 'python':
        from agent_dispatch.cli import main as python_main
        python_main()
        return
    command = sys.argv[1:]
    if command[:1] in (['upgrade'], ['core-status']):
        from agent_dispatch.cli import main as maintenance_main
        maintenance_main()
        return
    # A registered generic preview uses the pilot inventory. It must never
    # shadow the separately enrolled mobile observation journal.
    generic_preview = False
    if command == ['resource-preview']:
        from pathlib import Path
        common = Path(subprocess.check_output(['git','rev-parse','--path-format=absolute','--git-common-dir'],
                                              text=True,timeout=5).strip()).resolve(strict=True)
        generic_preview = (os.path.lexists(common/'agent-pilot.json')
                           and not any(os.path.lexists(common/('mobile-'+name))
                                       for name in ('dispatch.sqlite3','pilot.json','ledger.bound')))
    if not generic_preview and command and command[0] in ('health','inspection-v2','compare','compare-plan','observation','route-check','resource-preview','v2-status','receipt-check','archive-verify','blind-plan','blind-score'):
        from readonly_release import run
        return run(command[0], command[1:])
    try:
        binary = board_index.executable()
    except (OSError, FileNotFoundError) as exc:
        raise SystemExit('Go 核心缺失或未校验，请先运行 python3 dispatch.py upgrade：' + str(exc))
    if not binary.is_file() or not os.access(binary, os.X_OK):
        raise SystemExit('Go 核心缺失或未校验，请先运行 python3 dispatch.py upgrade')
    if command and command != ['--help']:
        from pathlib import Path
        from agent_dispatch import runtime
        if command[0] not in runtime.READS:
            common = Path(subprocess.check_output(['git','rev-parse','--path-format=absolute','--git-common-dir'],
                                                 text=True).strip()).resolve()
            prefix = 'mobile' if any(os.path.lexists(common/('mobile-'+suffix))
                                  for suffix in ('dispatch.sqlite3','pilot.json','ledger.bound')) else 'agent'
            if command[0] == '--prefix' and len(command) > 2 and prefix == 'agent' and command[1] == 'mobile':
                prefix = 'mobile'
            runtime.guard(common, prefix, command[0])
    stdin = None
    env = None
    if command[:2] == ['board', 'add'] and len(command) > 2 and not command[2].startswith('-'):
        # Preserve the historical positional convenience form at the Go edge.
        kind = command[2]
        fields = {'kind': kind}
        i = 3
        while i < len(command):
            if not command[i].startswith('--') or i + 1 >= len(command):
                raise SystemExit('board add 参数无效')
            key = command[i][2:].replace('-', '_')
            fields[key] = command[i + 1]
            i += 2
        command = ['board', 'add']
        stdin = json.dumps(fields, ensure_ascii=False)
        env = dict(os.environ, BOARD_REQUEST_ID=os.getenv('BOARD_REQUEST_ID') or str(uuid.uuid4()))
    result = subprocess.run([str(binary), 'core', *command], input=stdin, text=True, env=env)
    raise SystemExit(result.returncode)

if __name__ == '__main__':
    main()

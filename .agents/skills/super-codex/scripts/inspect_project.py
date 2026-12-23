"""Read-only discovery. Never import target code or open a task database."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess


def inspect_project(target):
    target = target.resolve()
    root = Path(__file__).resolve().parents[4]
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    info = dict(target=str(target), thread_present=bool(os.getenv('CODEX_THREAD_ID', '').strip()),
                checkout=str(root) if (root / 'dispatch.py').is_file() and
                (root / 'agent_dispatch/smart.py').is_file() else None,
                native=shutil.which('super-codex'), go=shutil.which('go'))
    if not shutil.which('git') or not target.is_dir():
        return dict(info, state='missing_git_or_directory')

    def git(*args):
        result = subprocess.run(['git', '--no-optional-locks', 'rev-parse', *args],
                                cwd=target, env=env, capture_output=True, text=True, timeout=10)
        return result.stdout.rstrip('\n') if result.returncode == 0 else None

    top = git('--show-toplevel')
    if not top:
        return dict(info, state='no_worktree')
    project = Path(top).resolve()
    common = git('--path-format=absolute', '--git-common-dir')
    if not common or not Path(common).is_absolute():
        return dict(info, state='check_git_common_dir')
    common = Path(common).resolve()
    info.update(project=str(project), head=git('--verify', 'HEAD'),
                project_entry=(project / 'tools/dispatch.py').is_file())
    if project == root:
        return dict(info, state='tool_checkout')
    if common != (project / '.git').resolve() or not (project / '.git').is_dir():
        return dict(info, state='check_primary_worktree')
    if not info['head']:
        return dict(info, state='no_commit')
    markers = sorted(p.name for p in common.iterdir()
                     if any(x in p.name for x in ('-dispatch.sqlite3', '-pilot.json',
                            '-ledger.bound', '-board.sqlite3', '-board.enabled', '.init-')))
    if info['project_entry'] or any(not x.startswith('agent-') for x in markers):
        state = 'check_project_entry'
    elif 'agent-dispatch.sqlite3' in markers:
        state = 'check_existing'
    elif markers:
        state = 'check_recovery'
    else:
        state = 'no_local_markers'
    return dict(info, state=state, marker_count=len(markers))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('project', nargs='?', default='.', type=Path)
    args = parser.parse_args()
    print(json.dumps(inspect_project(args.project), ensure_ascii=False, indent=2))

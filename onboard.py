"""Readiness check and explicit, project-scoped opt-in for a standalone checkout."""
import argparse
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

from agent_dispatch import desktop, runtime, smart
from agent_dispatch.route_channel import _account
from agent_dispatch.route_flow import lock
from agent_dispatch.route_store import Store, authorized, check, identity
from agent_dispatch.route_tree import git


def desktop_ready():
    check(shutil.which('codex'), 'PATH 中缺少 codex，请先安装 Codex CLI')
    try:
        with desktop.connect() as call:
            _account(call)
    except ImportError:
        raise ValueError('请用当前 Python 执行 python -m pip install -r requirements.txt') from None
    except Exception:
        raise ValueError('无法连接已登录的 Codex 桌面服务。检查 codex app-server daemon version、登录状态、CODEX_HOME 和沙箱权限。') from None


def enable(common):
    folder = smart.ACTIVE.parent
    check(folder.parent.is_dir() and folder.resolve() == folder, '工具需要独立完整 Git 克隆')
    folder.mkdir(mode=0o700, exist_ok=True)
    store = Store(common, 'agent', None)
    with lock(folder/'onboard.lock'), store.connect(write=True) as db:
        authorized(db)
        if smart.selected(common, 'agent'):
            return
        check(not db.execute('SELECT 1 FROM events LIMIT 1').fetchone(),
              '已有任务历史，不自动切换，请保留原调度方式')
        cfg = dict(sources=smart.sources(), projects={}, generic=True, generic_since=2**40,
                   allow=[], bindings={})
        if os.path.lexists(smart.ACTIVE):
            old = json.loads(smart.ACTIVE.read_bytes(), object_pairs_hook=smart.unique)
            check(set(old)==set(cfg) and all(old[k]==cfg[k] for k in ('sources','projects','generic','generic_since')),
                  '已有其他版本的配置，请保留原安装并另行克隆')
            cfg = old
        key = identity(common)
        check(key not in cfg['bindings'], '台账身份已改变，请核对原安装')
        cfg['allow'].append(key)
        cfg['bindings'][key] = store.generation
        with tempfile.NamedTemporaryFile(mode='w', dir=folder, delete=False) as out:
            json.dump(cfg,out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(out.name, smart.ACTIVE)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable', action='store_true', help='为当前已初始化的空项目开启智能路由，不派单')
    args = parser.parse_args()
    root = Path.cwd()
    check(root != smart.ROOT and (root/'.git').is_dir() and (root/'.git').resolve()==root/'.git',
          '请进入业务项目 Git 主工作区')
    common = root/'.git'
    check(git(root,'rev-parse','--path-format=absolute','--git-common-dir').strip()==str(common),
          'Git 公共目录不匹配')
    check(not (root/'tools/dispatch.py').exists() and not any(
        not p.name.startswith('agent-') and p.name.endswith(('-dispatch.sqlite3','-pilot.json','-ledger.bound','-board.sqlite3'))
        for p in common.iterdir()), '项目已有专用适配，请保留原入口')
    check(git(root,'rev-parse','--verify','HEAD').strip(), '项目需要首个提交')
    check(os.getenv('CODEX_THREAD_ID','').strip(), '请在真实 Codex 会话中运行')
    check(runtime.status()['state']=='ready', '请在工具仓库执行 python3 -B dispatch.py upgrade')
    desktop_ready()
    if not (common/'agent-dispatch.sqlite3').is_file():
        check(not args.enable, '请先使用 dispatch.py init 初始化新项目')
        print('核心和桌面连接就绪。尚未接入，请先检查项目标记再初始化。')
        return
    if args.enable:
        enable(common)
    active = bool(smart.selected(common,'agent'))
    check(not args.enable or active, '未能确认路由状态，禁止投递')
    print(json.dumps(dict(core='ready', desktop='connected', routing=active, sent=False)))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        raise SystemExit('接入已停止，未派单。' + str(exc))

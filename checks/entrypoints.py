"""Exercise the offline pilot through its public launchers and separate fixture HOME."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

from baseline import CORE, git, sandbox, seed, snapshot
from pilot import publish, select_fixture_health

sys.path.insert(0, str(CORE))
from agent_dispatch import runtime


def run(root, mobile):
    binary = runtime.index.executable()
    home = root/'home'
    target = home/'.cache/super-codex'/binary.parent.name/binary.name
    target.parent.mkdir(parents=True)
    shutil.copyfile(binary, target)
    target.chmod(0o700)
    env = dict(PATH=os.environ['PATH'], HOME=str(home), CODEX_HOME=str(home/'offline'),
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1', CODEX_THREAD_ID='boss')

    def call(repo, *args, data=None, project=False, reject=False, token=''):
        tool = repo/'tools/dispatch.py' if project else CORE/'dispatch.py'
        result = subprocess.run([sys.executable, '-B', tool, *args], cwd=repo, text=True,
                                input=json.dumps(data or {}), timeout=20, capture_output=True,
                                env=dict(env, SUPER_CODEX_LESSON_CAPABILITY=token))
        if reject:
            assert result.returncode and reject in result.stderr, (args, result.stderr[:160])
        else:
            assert result.returncode == 0, (args, result.stderr[:160])
            return json.loads(result.stdout)

    adapter = sandbox(root/'adapter', mobile)
    db = seed(adapter)
    before = snapshot(db)
    for mode in (False, True):
        call(adapter,'blocked','a','probe', project=mode, reject='未校验')
    assert snapshot(db) == before
    db.close()
    shutil.copyfile(binary.with_suffix('.sha256'), target.with_suffix('.sha256'))
    call(adapter, 'health', project=True, reject='尚未启用')
    select_fixture_health(adapter, target)
    assert call(adapter, 'health', project=True)['mode'] == 'readonly'

    projects = []
    for name in ('alpha','beta','gamma'):
        repo = root/name
        repo.mkdir()
        git(repo,'init','-q')
        git(repo,'-c','user.name=test','-c','user.email=test@invalid','commit','-qm','base','--allow-empty')
        call(repo,'init')
        common = repo/'.git'
        pin = dict(release=runtime.manifest(common, 'agent'), readonly=False, routing='shadow',
                   review='off', learning='enforce', principles=['2'], resources='shadow')
        publish(common/'agent-pilot.json',pin)
        (repo/'sample').write_text('private fixture '+name)
        projects.append(repo)
    a,b,c = projects
    proof = dict(sample='sample', reproduced_without=True, prevented_with=True, control_passed=True)
    source = call(a,'lessons','publish',data=dict(proof,principle=2))
    adoption = dict(proof,key=source['key'],revision=1)
    call(b,'lessons','adopt',data=adoption)
    derived = call(b,'lessons','derive',data=adoption)
    call(c,'lessons','adopt',data=dict(proof,key=derived['key'],revision=1))
    query = dict(scope=['lib'])
    assert len(call(c,'lessons','current',data=query)['advice']) == 1
    call(a,'lessons','withdraw',data=dict(key=source['key'],revision=1),token=source['withdraw_capability'])
    assert not call(c,'lessons','current',data=query)['advice']
    shared = (home/'.local/share/super-codex/principles.sqlite3').read_bytes()
    assert all(value not in shared for value in (b'private fixture',os.fsencode(root),b'alpha',b'beta',b'gamma'))

    cache = common/'super-codex-artifacts'/'sample'
    cache.mkdir(parents=True)
    obj = cache/'file.o'
    obj.write_bytes(b'aaa')
    now = int(time.time())
    old = now - 3*86400
    for path in (obj,cache):
        os.utime(path,(old,old))
    st = cache.stat()
    identity = hashlib.sha256(f'{cache}/{st.st_dev}/{st.st_ino}'.encode()).hexdigest()
    item = dict(identity=identity,path='sample',rebuildable_files=[obj.name],managed=True,authorized=True,
                no_users=True,no_refs=True,resolved=True,rebuilt=True,registered=old,last_use=old)
    item['class'] = 'rebuildable'
    item['file_proofs'] = {obj.name:hashlib.sha256(obj.read_bytes()).hexdigest()}
    pin.update(inventory=[item],opt_in=old,policy_version=2,valid_until=now+300,max_items=1,max_bytes=4,
               paused=False,revoked=False)
    for change, count in [({},1),({'revoked':True},0),({'max_bytes':2},0),({'valid_until':now},0)]:
        publish(common/'agent-pilot.json',dict(pin,**change))
        report = call(c,'resource-preview')
        assert report['selected']==count and report['released_bytes']==0 and obj.read_bytes()==b'aaa'
    print('Verified launchers reject missing checksums, withdrawal traverses three projects, preview stays read-only.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp).resolve(),Path(sys.argv[1]).resolve())

"""All references, repositories and ignored products in this test are synthetic."""
from pathlib import Path
import hashlib
import os
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from bundle_restore import verify


class Recovery(unittest.TestCase):
    def test_recover(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            def git(*args):
                return subprocess.check_output(
                    ['git','-c','core.hooksPath=/dev/null','-c','user.name=test','-c','user.email=t@invalid',*args],
                    env=dict(PATH=os.environ['PATH'], HOME=str(root), GIT_CONFIG_NOSYSTEM='1',
                             GIT_CONFIG_GLOBAL=os.devnull), cwd=root, text=True).strip()
            git('init','-q','-b','base')
            (root/'.gitignore').write_text('*.apk\n')
            git('add','.gitignore')
            git('commit','-qm','baseline')
            for branch in ('dependency','feature'):
                git('switch','-q','-c',branch)
                (root/branch).write_text(branch)
                git('add',branch)
                git('commit','-qm',branch)
            refs = {'refs/heads/'+k:git('rev-parse', k+'^{commit}') for k in ('base','dependency','feature')}
            bundle = root/'archive.bundle'
            git('bundle','create',str(bundle),*refs)
            (root/'only.apk').write_bytes(b'protected')
            expected = dict(sha256=hashlib.sha256(bundle.read_bytes()).hexdigest(),
                            base=refs['refs/heads/base'],head='refs/heads/feature',refs=refs)
            with patch.dict(os.environ, GIT_DIR=str(root/'.git'), GIT_ALTERNATE_OBJECT_DIRECTORIES='/no'):
                proof = verify(bundle,expected)
            self.assertEqual(proof['tree'],git('rev-parse','HEAD^{tree}'))
            self.assertEqual((proof['activation'],proof['actual_reclaimed_bytes'],proof['verified_refs']),(False,0,3))
            for change in (dict(sha256='a'*64),dict(base='1'*40),dict(head='refs/heads/base',base=proof['head']),
                           dict(refs={k:v for k,v in refs.items() if not k.endswith('dependency')}),
                           dict(refs={**refs,'refs/heads/missing':proof['head']})):
                with self.assertRaises((ValueError,subprocess.CalledProcessError)):
                    verify(bundle,dict(expected,**change))
            self.assertEqual((root/'only.apk').read_bytes(), b'protected')
            self.assertEqual(git('rev-parse','HEAD'),proof['head'])


if __name__ == '__main__':
    unittest.main()

"""Run the project's current tests only in an isolated sibling checkout."""
import subprocess, sys, tempfile
from pathlib import Path
from baseline import sandbox

if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp:
        repo = sandbox(Path(tmp).resolve(),Path(sys.argv[1]).resolve())
        sys.exit(subprocess.call([sys.executable,'-B','test_dispatch.py',*sys.argv[2:]],cwd=repo/'tools'))

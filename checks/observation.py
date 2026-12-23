"""Offline journal check. No permission to perform maintenance."""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agent_dispatch.evaluation import DAY, assess, unique_object

if __name__ == '__main__':
    print(json.dumps(assess(json.loads(line,object_pairs_hook=unique_object) for line in sys.stdin if line.strip())))

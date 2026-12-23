"""Standalone source distribution. Private deployment pins are not portable."""
from pathlib import Path
import os

_control = Path(__file__).resolve().parent.parent / '.git'
if any(os.path.lexists(_control / name) for name in ('writer-releases', 'smart-routing/writer.required')):
    raise SystemExit('此副本含外部写入版本配置，请使用独立克隆。')

"""Link this checkout into the current user’s Codex skill directory without replacing existing files."""
from pathlib import Path
import os

source = Path(__file__).resolve().parents[1]
target = Path.home() / ".agents/skills/super-codex"
legacy = Path(os.getenv("CODEX_HOME") or Path.home() / ".codex") / "skills/super-codex"
if not (source / "SKILL.md").is_file() or not (source.parents[2] / "dispatch.py").is_file():
    raise SystemExit("请使用完整的 Super-Codex 源码目录")
if target.is_symlink() and target.resolve() == source.resolve():
    print("已连接", target)
elif any(os.path.lexists(p) for p in (target, legacy)):
    raise SystemExit("发现同名技能，已保留原件。请先用免安装方式。")
else:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.symlink_to(source, target_is_directory=True)
    print("已连接", target)

"""Default local project policy. An entry point may pass a subclass to main()."""
from pathlib import Path


class Policy:
    prefix = 'agent'
    env = 'AGENT'
    initial = None
    retired = ()
    entry = Path(__file__).resolve().parents[1] / 'dispatch.py'
    manual = entry.with_name('GUIDE.md')
    instructions = '项目约定'
    reminder = ''
    delivery = '核实增量已完整整合并填写验收证据，未通过须 blocked。'
    receipt = None
    command = None
    ignored_terms = set()
    public_names = {'readme.md', 'glossary.md', 'claude.md', 'agents.md'}
    public_dirs = ()
    source_dirs = {'src', 'lib', 'test', 'tests', 'assets'}

    @classmethod
    def category(cls, paths):
        roots = {Path(p).parts[0].casefold() for p in paths if Path(p).parts}
        if roots.intersection(cls.source_dirs):
            return 'app'
        if 'tools' in roots and roots <= {'tools', 'docs', 'claude.md', 'agents.md', 'readme.md', 'glossary.md', 'review.md'}:
            return 'tools'
        if 'design' in roots and roots <= {'design', 'docs', 'claude.md', 'agents.md', 'readme.md', 'glossary.md', 'review.md'}:
            return 'design'
        if all(Path(p).parts[0].casefold() == 'docs' or Path(p).suffix.casefold() in ('.md', '.rst') for p in paths):
            return 'docs'
        return 'other'

    @staticmethod
    def options(cmd):
        cmd.add_argument('--exempt', choices=['docs', 'tools', 'design'])

    @classmethod
    def verify(cls, task, args, common, integration, require):
        if args.exempt:
            require(cls.category(task['paths']) == args.exempt, '豁免类型与交付文件不符')
            task['exempt'] = args.exempt
        require(integration(task) == 'integrated', '主目录未完整整合本次增量')

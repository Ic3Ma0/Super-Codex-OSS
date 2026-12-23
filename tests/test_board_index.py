"""Local, disposable board projection tests. No desktop, app or network."""
import json
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent_dispatch import board
from agent_dispatch import board_index as idx

BASE = Path(__file__).resolve().parents[1]
# Explicit Top-7 labels. Every query also needs the global rule.
CASES = [
    ('书架排序', [], {'bookmark', 'chapter'}),
    ('阅读进度合并', [], {'progress'}),
    ('Shelf 双主题', [], {'theme'}),
    ('否决渐变', [], {'no'}),
    ('排版', ['lib/shelf/card'], {'local'}),
    ('间距', [], {'wide','narrow'}),
    ('过期组件', [], {'old'}),
    ('接口变更', ['api/item'], {'live-next', 'update'}),
    ('章', [], {'chapter'}),
    ('bookmarkTag', [], {'bookmark'}),
    ('shelf_theme.dart', [], {'theme'}),
]


def seed(db, size=1000):
    db.execute('CREATE TABLE notes(id TEXT PRIMARY KEY,data TEXT NOT NULL)')
    def note(k, topic, scope, kind='lesson', text='示例', **kwargs):
        return k, json.dumps(dict(kind=kind, topic=topic, scope=scope, text=text,
                                  why='核对', deps=[], **kwargs), ensure_ascii=False)
    fixed = [
        note('global','验收规范','*','rule'),
        note('bookmark','书架排序 标记 bookmarkTag','design/bookmark.js'),
        note('chapter','书架排序 章节','design/chapter.js'),
        note('progress','阅读进度合并','assets/reader','decision'),
        note('theme','Shelf 双主题','lib/shelf_theme.dart','decision'),
        note('launch','启动动画','lib/brand_intro.dart'),
        note('no','否决渐变','ui','reject'),
        note('base','排版','lib','decision'),
        note('local','排版','lib/shelf','decision',replaces='base'),
        note('wide','间距','ui','decision','大'),
        note('narrow','间距','ui','decision','小'),
        note('old','过期组件','lib/old','component', file='lib/old',stamp=['100644','bad']),
        note('update','接口变更','api/item','contract',task='next'),
    ]
    db.executemany('INSERT INTO notes VALUES(?,?)',fixed)
    db.executemany('INSERT INTO notes VALUES(?,?)',
                   (note('n'+str(i),'3D 背景道具 '+str(i),'demo/'+str(i)) for i in range(size-len(fixed))))
    idx.refresh(db,True)


TASKS = {'next':dict(id='next', scope=['api/item'],state='running')}


class Projection(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/'board.db'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        with self.db:
            seed(self.db)

    def lookup(self, q, scope=(), engine='indexed'):
        trace = {}
        with self.db:
            out = board.summary(self.db,self.root,TASKS,q,scope,engine=engine,trace=trace)
        return out,trace

    def test_labels(self):
        for engine in ['indexed'] + (['go'] if idx.binary().is_file() else []):
            for q,scope,expected in CASES:
                with self.subTest(engine=engine,query=q):
                    out,tr = self.lookup(q,scope,engine)
                    self.assertEqual(tr['engine'],engine)
                    self.assertEqual({l.split()[1] for l in out.splitlines()[1:]},expected|{'global'},out)
                    self.assertLessEqual(len(out),780)
            self.assertIn('漂移待核',self.lookup('过期组件',engine=engine)[0])
            self.assertIn('冲突待核',self.lookup('间距',engine=engine)[0])
            self.assertIn('未交付',self.lookup('接口变更',['api/item'],engine)[0])
            self.assertIn('- base ',self.lookup('',['lib/home'],engine)[0])

    def test_go_timeout_preserves_search_rules(self):
        before = self.db.total_changes
        for query, scope, expected in CASES:
            with self.subTest(query=query):
                with patch('agent_dispatch.field.enabled', return_value=True), \
                        patch.object(subprocess, 'check_output', side_effect=subprocess.TimeoutExpired('go', .15)):
                    result, trace = self.lookup(query, scope, 'go')
                self.assertEqual(trace['engine'], 'python')
                self.assertEqual(trace['fallback'], 'TimeoutExpired')
                self.assertEqual({line.split()[1] for line in result.splitlines()[1:]}, expected | {'global'})
                self.assertLessEqual(len(result), 780)
        self.assertEqual(self.db.total_changes, before)

    def test_legacy_writes_and_interruption(self):
        old = self.db.execute('SELECT * FROM notes ORDER BY id').fetchall()
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            idx.refresh(self.db,True)
            self.assertEqual(idx.verify(self.db),1000)
        self.assertEqual(old,self.db.execute('SELECT * FROM notes ORDER BY id').fetchall())
        with sqlite3.connect(self.path) as other:
            other.execute("UPDATE notes SET data=replace(data,'标记','书签') WHERE id='bookmark'")
        out,tr = self.lookup('书签')
        self.assertEqual(tr['engine'],'python')
        self.assertIn('书签',out)
        with self.assertRaises(RuntimeError),self.db:
            self.db.execute('BEGIN IMMEDIATE')
            idx.refresh(self.db)
            raise RuntimeError('interrupted')
        self.assertIn('fallback',self.lookup('书签')[1])
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.assertEqual(idx.refresh(self.db),1)
            self.assertEqual(idx.verify(self.db),1000)
            self.assertEqual(idx.refresh(self.db),0)
        self.assertEqual(self.lookup('书签')[1]['engine'],'indexed')
        with self.db:
            board.store(self.db,dict(kind='lesson',topic='新结论',text='示例',why='核对',scope='lib',deps=['next']))
        self.assertEqual(self.lookup('新结论')[1]['engine'],'indexed')
        self.assertEqual(self.db.execute("SELECT count(*) FROM kb_edge WHERE target='next'").fetchone()[0],1)

    def test_degrade(self):
        for error in (FileNotFoundError(),subprocess.TimeoutExpired('go',.15),ValueError()):
            with patch.object(subprocess,'check_output',side_effect=error):
                out,tr=self.lookup('标记',engine='go')
                self.assertEqual(tr['engine'],'python')
                self.assertIn('- bookmark ',out)
        with patch.object(subprocess,'check_output',return_value=b'{"revision":1,"plan":"old","ids":[]}'):
            self.assertIn('fallback',self.lookup('标记',engine='go')[1])

    def test_concurrent_and_priority(self):
        from concurrent.futures import ThreadPoolExecutor
        def write(i):
            with sqlite3.connect(self.path) as db:
                db.execute('BEGIN IMMEDIATE')
                board.store(db,dict(kind='contract',topic='变更'+str(i),scope='api/item',task='next',
                                    text='接口',why='测试',deps=[]))
        with ThreadPoolExecutor(3) as workers:
            list(workers.map(write, range(12)))
        self.assertEqual(idx.verify(self.db),1012)
        out,tr = self.lookup('变更',['api/item'])
        self.assertIn('- global ',out.splitlines()[1])
        self.assertIn('未交付',out)
        self.assertEqual(tr['engine'],'indexed')

    def test_disabled_trigger(self):
        with self.db:
            self.db.execute('DROP TRIGGER kb_edit')
            self.db.execute("UPDATE notes SET data=replace(data,'标记','书签') WHERE id='bookmark'")
        out,tr=self.lookup('书签')
        self.assertEqual(tr['engine'],'python')
        self.assertIn('- bookmark ',out)

    def test_plan(self):
        plans = self.db.execute('EXPLAIN QUERY PLAN '+idx.QUERY,(json.dumps(idx.request('标记',[],[])),))
        plan=' '.join(row[3] for row in plans)
        for name in ('SEARCH kb_term','kb_scope','kb_reverse','kb_source'):
            self.assertIn(name,plan)
        self.assertLess(self.lookup('标记')[1]['candidates'],10)


if __name__=='__main__':
    unittest.main()

CREATE TABLE IF NOT EXISTS kb_meta(
 version INTEGER PRIMARY KEY CHECK(version=1), revision INTEGER NOT NULL,
 engine TEXT NOT NULL CHECK(engine IN ('python','indexed','go')));
CREATE TABLE IF NOT EXISTS kb_dirty(id TEXT PRIMARY KEY) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS kb_item(
 id TEXT PRIMARY KEY, seq INTEGER UNIQUE NOT NULL, kind TEXT NOT NULL, topic TEXT NOT NULL,
 scope TEXT NOT NULL, task TEXT, event INTEGER, head TEXT, file TEXT, mode TEXT, blob TEXT,
 evidence TEXT NOT NULL CHECK(evidence IN ('policy','accepted','reported','pending','history')),
 fingerprint TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS kb_scope ON kb_item(scope,kind,topic);
CREATE INDEX IF NOT EXISTS kb_topic ON kb_item(topic,scope);
CREATE INDEX IF NOT EXISTS kb_source ON kb_item(task,event);
CREATE INDEX IF NOT EXISTS kb_version ON kb_item(file,blob);
CREATE INDEX IF NOT EXISTS kb_status ON kb_item(kind,evidence,seq);
CREATE TABLE IF NOT EXISTS kb_edge(
 id TEXT NOT NULL, rel TEXT NOT NULL CHECK(rel IN ('depends','replaces','summary')),
 target TEXT NOT NULL, PRIMARY KEY(id,rel,target),
 CHECK(rel!='replaces' OR id!=target)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS kb_reverse ON kb_edge(rel,target,id);
CREATE TABLE IF NOT EXISTS kb_term(
 term TEXT NOT NULL, seq INTEGER NOT NULL, id TEXT NOT NULL,
 PRIMARY KEY(term,seq DESC,id)) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS kb_postings ON kb_term(id);
CREATE TRIGGER IF NOT EXISTS kb_add AFTER INSERT ON notes BEGIN
 INSERT OR REPLACE INTO kb_dirty VALUES(new.id);
 UPDATE kb_meta SET revision=revision+1;
END;
CREATE TRIGGER IF NOT EXISTS kb_edit AFTER UPDATE ON notes BEGIN
 INSERT OR REPLACE INTO kb_dirty VALUES(old.id);
 INSERT OR REPLACE INTO kb_dirty VALUES(new.id);
 UPDATE kb_meta SET revision=revision+1;
END;
CREATE TRIGGER IF NOT EXISTS kb_remove AFTER DELETE ON notes BEGIN
 INSERT OR REPLACE INTO kb_dirty VALUES(old.id);
 UPDATE kb_meta SET revision=revision+1;
END;

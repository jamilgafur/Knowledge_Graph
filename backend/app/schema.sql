PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS files (
  id INTEGER PRIMARY KEY,
  folder_id INTEGER NOT NULL DEFAULT 1,  -- folders live in global.db (no cross-DB FK)
  path TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  mtime REAL NOT NULL,
  size INTEGER NOT NULL,
  type TEXT NOT NULL,
  title TEXT,
  meta_json TEXT DEFAULT '{}',
  status TEXT NOT NULL DEFAULT 'new',  -- new | indexed | changed | stale | error
  error TEXT,
  added_at TEXT DEFAULT (datetime('now')),
  indexed_at TEXT,
  UNIQUE(folder_id, path)
);

CREATE TABLE IF NOT EXISTS notes (
  id INTEGER PRIMARY KEY,
  slug TEXT UNIQUE NOT NULL,
  file_id INTEGER REFERENCES files(id) ON DELETE SET NULL,
  parent_id INTEGER REFERENCES notes(id) ON DELETE CASCADE,  -- drill-down hierarchy
  level INTEGER DEFAULT 0,                                   -- 0 = file note, 1 = drilled idea
  kind TEXT DEFAULT '',                                      -- drill facet: idea|claim|method|metric|result|related-work|question
  title TEXT NOT NULL,
  summary TEXT DEFAULT '',
  body_md TEXT DEFAULT '',
  version INTEGER DEFAULT 1,
  stale INTEGER DEFAULT 0,             -- 1 when source vanished (kept for audit)
  created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS chunks (
  id INTEGER PRIMARY KEY,
  file_id INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  heading_path TEXT DEFAULT '',
  text TEXT NOT NULL,
  page INTEGER,
  offset_start INTEGER DEFAULT 0,
  parent_id INTEGER REFERENCES chunks(id) ON DELETE CASCADE  -- set on retrievable children:
                                                            -- the pointed-at row is the
                                                            -- context parent (not indexed)
);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
  text, content='chunks', content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
  INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
  INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;

CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  description TEXT DEFAULT '',
  created_by TEXT DEFAULT 'user',      -- user | model
  created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS note_tags (
  note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  tag_id INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
  confidence REAL DEFAULT 1.0,
  rationale TEXT DEFAULT '',
  actor TEXT DEFAULT 'user',           -- user | <model name>
  pending INTEGER DEFAULT 0,           -- 1 = model proposal awaiting review
  applied_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY (note_id, tag_id)
);

CREATE TABLE IF NOT EXISTS edges (
  src_note INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  dst_note INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                  -- wikilink | semantic | xdoc | usage | inferred | <typed predicate>
  weight REAL DEFAULT 1.0,
  evidence TEXT DEFAULT '',
  confidence REAL DEFAULT 1.0,         -- extraction certainty + corroboration count
  is_inferred INTEGER DEFAULT 0,       -- 1 = synthesized by link prediction, not read from a source
  created_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY (src_note, dst_note, kind)
);

CREATE TABLE IF NOT EXISTS llm_runs (
  id INTEGER PRIMARY KEY,
  ts TEXT DEFAULT (datetime('now')),
  model TEXT NOT NULL,
  purpose TEXT NOT NULL,               -- synthesize_note | retag_check | chat | embed | organize | propose_tags
  prompt TEXT NOT NULL,
  response TEXT DEFAULT '',
  tokens_in INTEGER DEFAULT 0,
  tokens_out INTEGER DEFAULT 0,
  latency_ms INTEGER DEFAULT 0,
  subject TEXT DEFAULT ''              -- e.g. note slug, file path, tag name
);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY,
  ts TEXT DEFAULT (datetime('now')),
  actor TEXT NOT NULL,                 -- user | system | <model> | mcp:<client>
  action TEXT NOT NULL,                -- scan | ingest | tag_apply | tag_create | chat | mcp_call | settings_change | organize_apply | ...
  subject TEXT DEFAULT '',
  payload_json TEXT DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit_log(ts);

CREATE TABLE IF NOT EXISTS review_history (
  id INTEGER PRIMARY KEY,
  ts TEXT DEFAULT (datetime('now')),
  note_slug TEXT NOT NULL,
  suggestion TEXT NOT NULL,
  reason TEXT DEFAULT '',
  action TEXT NOT NULL,            -- accept | reject
  snapshot_json TEXT DEFAULT '{}', -- data needed to undo (applied tag row / deleted proposal)
  undone INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_review_ts ON review_history(ts);

CREATE TABLE IF NOT EXISTS chat_sessions (id TEXT PRIMARY KEY, created_at TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS chat_messages (
  id INTEGER PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES chat_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  citations_json TEXT DEFAULT '[]',
  ts TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS file_organization (
  id INTEGER PRIMARY KEY,
  ts TEXT DEFAULT (datetime('now')),
  action TEXT NOT NULL,                -- propose | apply
  folder_id INTEGER NOT NULL DEFAULT 1, -- folders live in global.db (no cross-DB FK)
  src_path TEXT NOT NULL,
  dst_path TEXT NOT NULL,
  rationale TEXT DEFAULT '',
  status TEXT DEFAULT 'proposed'       -- proposed | applied | rejected
);

-- usage signals: engagement events (views, searches, citations) that adapt.py turns
-- into usage edges; timestamps are ISO UTC strings written by app.adapt.record()
CREATE TABLE IF NOT EXISTS signals (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,               -- view | search_hit | cite
  note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  query TEXT DEFAULT '',            -- search query that surfaced the note, if any
  session TEXT DEFAULT '',          -- shared context: normalized query or chat session id
  event TEXT DEFAULT '',            -- per-record() token: one call = one co-engagement event
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_signals_ts ON signals(created_at);
CREATE INDEX IF NOT EXISTS idx_signals_note ON signals(note_id);

-- community layer: clusters of densely connected notes with an LLM summary, rebuilt
-- wholesale by the consolidate job (app/consolidate.py). key = smallest note id of the cluster
CREATE TABLE IF NOT EXISTS communities (
  key TEXT PRIMARY KEY,
  label TEXT DEFAULT '',
  summary TEXT DEFAULT '',
  members_json TEXT DEFAULT '[]',      -- member note slugs
  size INTEGER DEFAULT 0,
  created_at TEXT DEFAULT (datetime('now'))
);

-- vector stores (sqlite-vec); dim 768 = nomic-embed-text
CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(embedding float[768]);
CREATE VIRTUAL TABLE IF NOT EXISTS vec_notes  USING vec0(embedding float[768]);

-- which embedding space the stored vectors were made in (model + document prefix); the
-- watcher re-embeds everything when this drifts from the current config (pipeline.reembed)
CREATE TABLE IF NOT EXISTS embedding_meta(key TEXT PRIMARY KEY, value TEXT);

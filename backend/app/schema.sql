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
  validation_status TEXT DEFAULT '',   -- latest refinement verdict: '' | validated | questionable | refuted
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
  kind TEXT NOT NULL,                  -- link | similar | related | used-together | guessed | <typed predicate>
  weight REAL DEFAULT 1.0,
  evidence TEXT DEFAULT '',
  confidence REAL DEFAULT 1.0,         -- extraction certainty + corroboration count
  is_inferred INTEGER DEFAULT 0,       -- 1 = synthesized by link prediction, not read from a source
  created_at TEXT DEFAULT (datetime('now')),
  PRIMARY KEY (src_note, dst_note, kind)
);

-- AI-extracted claim layer: LLM relation claims staged with their raw terms and provenance.
-- Endpoints are normalized downstream (app/normalize.py) and only confirmed claims are
-- promoted into edges — an unmatchable claim is kept, never dropped, never auto-merged.
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY,
  src_text TEXT NOT NULL,
  dst_text TEXT NOT NULL,
  kind TEXT NOT NULL,
  quote TEXT DEFAULT '',
  confidence REAL DEFAULT 0.7,
  source TEXT DEFAULT '',            -- source note slug the claim was extracted from
  src_note INTEGER REFERENCES notes(id) ON DELETE SET NULL,
  dst_note INTEGER REFERENCES notes(id) ON DELETE SET NULL,
  match_kind TEXT DEFAULT '',        -- exact | fuzzy | '' (unresolved)
  status TEXT DEFAULT 'proposed',    -- proposed | confirmed | rejected
  created_at TEXT DEFAULT (datetime('now'))
);

-- recurring multi-hop claim chains across documents (reverse-pattern discovery)
CREATE TABLE IF NOT EXISTS patterns (
  key TEXT PRIMARY KEY,              -- "kind1>kind2"
  label TEXT DEFAULT '',
  support INTEGER DEFAULT 0,         -- distinct source documents exhibiting the chain
  examples_json TEXT DEFAULT '[]',
  created_at TEXT DEFAULT (datetime('now'))
);

-- enrichment bridge: external concept summaries (Wikipedia), kept SEPARATE from notes and
-- bridged to canonical terms downstream — the contextual layer, never merged blindly
CREATE TABLE IF NOT EXISTS external_concepts (
  id INTEGER PRIMARY KEY,
  term TEXT NOT NULL,
  source TEXT DEFAULT 'wikipedia',
  url TEXT DEFAULT '',
  summary TEXT DEFAULT '',
  note_id INTEGER REFERENCES notes(id) ON DELETE SET NULL,
  match_kind TEXT DEFAULT '',
  status TEXT DEFAULT 'proposed',
  created_at TEXT DEFAULT (datetime('now')),
  UNIQUE(term, source)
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

-- refinement phase (app/refine.py): each note checked against the source text it was
-- synthesized from. The refined_summary is a staged rewrite keeping only source-supported
-- statements — it lands in the note only when the user accepts it (status -> applied).
CREATE TABLE IF NOT EXISTS validations (
  id INTEGER PRIMARY KEY,
  note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
  verdict TEXT NOT NULL,               -- validated | questionable | refuted
  issues_json TEXT DEFAULT '[]',       -- [{statement, problem, evidence}]
  refined_summary TEXT DEFAULT '',
  model TEXT DEFAULT '',
  status TEXT DEFAULT 'proposed',      -- proposed | applied | rejected (of the refined_summary)
  created_at TEXT DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_validations_note ON validations(note_id);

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
  level INTEGER DEFAULT 0,             -- 0 = coarse (all edges), 1 = fine (strong links only)
  created_at TEXT DEFAULT (datetime('now'))
);

-- vector stores (sqlite-vec); dim 768 = nomic-embed-text
CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(embedding float[768]);
CREATE VIRTUAL TABLE IF NOT EXISTS vec_notes  USING vec0(embedding float[768]);

-- which embedding space the stored vectors were made in (model + document prefix); the
-- watcher re-embeds everything when this drifts from the current config (pipeline.reembed)
CREATE TABLE IF NOT EXISTS embedding_meta(key TEXT PRIMARY KEY, value TEXT);

-- =============================================================
-- Marginalia — schema.sql
-- SQLite database schema with FTS5 full-text search
-- =============================================================

-- Books
CREATE TABLE IF NOT EXISTS books (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  author TEXT NOT NULL,
  genre TEXT,
  category TEXT,
  cover_url TEXT,
  status TEXT DEFAULT 'Finished'
    CHECK(status IN ('Finished','Reading','Want to Read')),
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Highlights
CREATE TABLE IF NOT EXISTS highlights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  book_id INTEGER NOT NULL REFERENCES books(id) ON DELETE CASCADE,
  text TEXT NOT NULL,
  page_number INTEGER,
  chapter TEXT,
  note TEXT,
  last_seen_at TIMESTAMP,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Tags
CREATE TABLE IF NOT EXISTS tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT UNIQUE NOT NULL,
  parent_id INTEGER REFERENCES tags(id) ON DELETE SET NULL
);

-- Highlight Tags junction
CREATE TABLE IF NOT EXISTS highlight_tags (
  highlight_id INTEGER REFERENCES highlights(id) ON DELETE CASCADE,
  tag_id INTEGER REFERENCES tags(id) ON DELETE CASCADE,
  PRIMARY KEY (highlight_id, tag_id)
);

-- Cross-links between highlights
CREATE TABLE IF NOT EXISTS highlight_links (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  highlight_id_1 INTEGER REFERENCES highlights(id) ON DELETE CASCADE,
  highlight_id_2 INTEGER REFERENCES highlights(id) ON DELETE CASCADE,
  link_note TEXT,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(highlight_id_1, highlight_id_2)
);

-- Collections
CREATE TABLE IF NOT EXISTS collections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  description TEXT,
  created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Collection Books junction
CREATE TABLE IF NOT EXISTS collection_books (
  collection_id INTEGER REFERENCES collections(id) ON DELETE CASCADE,
  book_id INTEGER REFERENCES books(id) ON DELETE CASCADE,
  PRIMARY KEY (collection_id, book_id)
);

-- Daily highlight log
CREATE TABLE IF NOT EXISTS daily_highlights (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  highlight_id INTEGER REFERENCES highlights(id) ON DELETE CASCADE,
  shown_date DATE NOT NULL UNIQUE
);

-- =============================================================
-- FTS5 virtual table indexing highlights + notes + book metadata
-- =============================================================

CREATE VIRTUAL TABLE IF NOT EXISTS highlights_fts USING fts5(
  highlight_text,
  note_text,
  chapter,
  book_title,
  author
);

-- =============================================================
-- FTS5 sync triggers
-- =============================================================

-- After INSERT on highlights: add row to FTS index
CREATE TRIGGER IF NOT EXISTS highlights_ai AFTER INSERT ON highlights BEGIN
  INSERT INTO highlights_fts(rowid, highlight_text, note_text, chapter, book_title, author)
  SELECT NEW.id, NEW.text, COALESCE(NEW.note,''), COALESCE(NEW.chapter,''), b.title, b.author
  FROM books b WHERE b.id = NEW.book_id;
END;

-- After DELETE on highlights: remove row from FTS index
CREATE TRIGGER IF NOT EXISTS highlights_ad AFTER DELETE ON highlights BEGIN
  DELETE FROM highlights_fts WHERE rowid = OLD.id;
END;

-- After UPDATE on highlights: delete old FTS row, insert new one
CREATE TRIGGER IF NOT EXISTS highlights_au AFTER UPDATE ON highlights BEGIN
  DELETE FROM highlights_fts WHERE rowid = OLD.id;
  INSERT INTO highlights_fts(rowid, highlight_text, note_text, chapter, book_title, author)
  SELECT NEW.id, NEW.text, COALESCE(NEW.note,''), COALESCE(NEW.chapter,''), b.title, b.author
  FROM books b WHERE b.id = NEW.book_id;
END;

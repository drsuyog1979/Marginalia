# =============================================================
# Marginalia — app.py
# Complete Flask application with all routes
# =============================================================

import os
import re
import json
import random
import sqlite3
import tempfile
import uuid
import zipfile
import urllib.error
from io import BytesIO
from datetime import date, datetime

from flask import (
    Flask, g, redirect, url_for, render_template,
    request, session, flash, jsonify
)

from database import get_db, init_db, close_db, query_db, execute_db, executemany_db
from enrich_covers import open_library_candidates

# -------------------------------------------------------------
# App factory / setup
# -------------------------------------------------------------

app = Flask(__name__)
app.secret_key = os.urandom(24)
app.config['DATABASE'] = os.path.join(os.path.dirname(__file__), 'marginalia.db')
app.config['IMPORT_STAGING_DIR'] = os.path.join(tempfile.gettempdir(), 'marginalia_imports')

# Initialise DB on first run
if not os.path.exists(app.config['DATABASE']):
    with app.app_context():
        init_db()

# Register teardown
app.teardown_appcontext(close_db)
os.makedirs(app.config['IMPORT_STAGING_DIR'], exist_ok=True)


def _import_payload_path(token: str) -> str:
    return os.path.join(app.config['IMPORT_STAGING_DIR'], f'{token}.json')


def _save_import_payload(data, source: str) -> None:
    token = uuid.uuid4().hex
    path = _import_payload_path(token)
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump({'source': source, 'books': data}, fh)

    old_token = session.get('import_token')
    if old_token and old_token != token:
        old_path = _import_payload_path(old_token)
        try:
            os.remove(old_path)
        except FileNotFoundError:
            pass

    session['import_token'] = token


def _load_import_payload():
    token = session.get('import_token')
    if not token:
        return None

    path = _import_payload_path(token)
    if not os.path.exists(path):
        return None

    with open(path, 'r', encoding='utf-8') as fh:
        return json.load(fh)


def _clear_import_payload() -> None:
    token = session.pop('import_token', None)
    session.pop('import_data', None)
    session.pop('import_source', None)
    if not token:
        return

    path = _import_payload_path(token)
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


# -------------------------------------------------------------
# Context processor — inject collections into every template
# (needed for the "Add to Collection" dropdown on book_detail)
# -------------------------------------------------------------

@app.context_processor
def inject_globals():
    try:
        collections = query_db('SELECT id, name FROM collections ORDER BY name')
    except Exception:
        collections = []
    return dict(all_collections=collections)


# =============================================================
# HOMEPAGE
# =============================================================

@app.route('/')
def index():
    db = get_db()
    today = date.today().isoformat()

    # --- Daily highlight ---
    daily = query_db(
        'SELECT dh.highlight_id FROM daily_highlights dh WHERE dh.shown_date = ?',
        (today,), one=True
    )

    if daily:
        highlight_id = daily['highlight_id']
    else:
        # Find a candidate highlight not seen in 30+ days or never seen
        candidates = query_db(
            '''
            SELECT h.id
            FROM highlights h
            JOIN books b ON h.book_id = b.id
            WHERE h.last_seen_at IS NULL
               OR julianday('now') - julianday(h.last_seen_at) >= 30
            ORDER BY (h.note IS NOT NULL) DESC, RANDOM()
            LIMIT 20
            '''
        )
        if candidates:
            chosen = random.choice(candidates)
            highlight_id = chosen['id']
            try:
                execute_db(
                    'INSERT INTO daily_highlights(highlight_id, shown_date) VALUES (?,?)',
                    (highlight_id, today)
                )
            except sqlite3.IntegrityError:
                pass
        else:
            # Fallback: pick any random highlight
            row = query_db('SELECT id FROM highlights ORDER BY RANDOM() LIMIT 1', one=True)
            highlight_id = row['id'] if row else None

    daily_highlight = None
    if highlight_id:
        execute_db(
            "UPDATE highlights SET last_seen_at = datetime('now') WHERE id = ?",
            (highlight_id,)
        )
        daily_highlight = query_db(
            '''
            SELECT h.*, b.title AS book_title, b.author, b.id AS book_id
            FROM highlights h
            JOIN books b ON h.book_id = b.id
            WHERE h.id = ?
            ''',
            (highlight_id,), one=True
        )

    # --- Stats ---
    stats = {
        'books':      query_db('SELECT COUNT(*) AS c FROM books', one=True)['c'],
        'highlights': query_db('SELECT COUNT(*) AS c FROM highlights', one=True)['c'],
        'tags':       query_db('SELECT COUNT(*) AS c FROM tags', one=True)['c'],
        'notes':      query_db(
                          "SELECT COUNT(*) AS c FROM highlights WHERE note IS NOT NULL AND note != ''",
                          one=True
                      )['c'],
    }

    # --- Recent highlights (last 10) ---
    recent = query_db(
        '''
        SELECT h.*, b.title AS book_title, b.author, b.id AS book_id
        FROM highlights h
        JOIN books b ON h.book_id = b.id
        ORDER BY h.created_at DESC
        LIMIT 10
        '''
    )

    # Attach tags to each recent highlight
    recent_with_tags = []
    for h in recent:
        tags = query_db(
            '''
            SELECT t.name FROM tags t
            JOIN highlight_tags ht ON t.id = ht.tag_id
            WHERE ht.highlight_id = ?
            ORDER BY t.name
            ''',
            (h['id'],)
        )
        recent_with_tags.append({'highlight': h, 'tags': tags})

    return render_template(
        'index.html',
        daily_highlight=daily_highlight,
        stats=stats,
        recent=recent_with_tags
    )


@app.route('/surprise')
def surprise():
    """Return a random highlight as JSON for the 'Surprise Me' button."""
    today_row = query_db(
        'SELECT highlight_id FROM daily_highlights WHERE shown_date = ?',
        (date.today().isoformat(),), one=True
    )
    exclude_id = today_row['highlight_id'] if today_row else 0

    row = query_db(
        'SELECT h.*, b.title AS book_title, b.author, b.id AS book_id '
        'FROM highlights h JOIN books b ON h.book_id = b.id '
        'WHERE h.id != ? ORDER BY RANDOM() LIMIT 1',
        (exclude_id,), one=True
    )
    if not row:
        return jsonify({'error': 'No highlights found'}), 404

    execute_db(
        "UPDATE highlights SET last_seen_at = datetime('now') WHERE id = ?",
        (row['id'],)
    )

    return jsonify({
        'id':         row['id'],
        'text':       row['text'],
        'note':       row['note'],
        'book_title': row['book_title'],
        'author':     row['author'],
        'book_id':    row['book_id'],
        'chapter':    row['chapter'],
        'page_number': row['page_number'],
    })


# =============================================================
# SEARCH
# =============================================================

@app.route('/search')
def search():
    q          = request.args.get('q', '').strip()
    notes_only = request.args.get('notes_only', '0') == '1'
    tag_filter = request.args.get('tag', '').strip()

    if not q and not tag_filter:
        return redirect(url_for('index'))

    results = []

    if q:
        # Escape FTS5 special characters and append wildcard
        fts_query = q.replace('"', '""')

        base_sql = '''
            SELECT h.*, b.title AS book_title, b.author, b.id AS book_id,
                   snippet(highlights_fts, 0, '<mark>', '</mark>', '...', 20) AS snippet,
                   snippet(highlights_fts, 1, '<mark>', '</mark>', '...', 20) AS note_snippet
            FROM highlights_fts
            JOIN highlights h ON highlights_fts.rowid = h.id
            JOIN books b ON h.book_id = b.id
        '''
        where_clauses = ['highlights_fts MATCH ?']
        params = [fts_query]

        if notes_only:
            where_clauses.append("h.note IS NOT NULL AND h.note != ''")

        if tag_filter:
            base_sql += ' JOIN highlight_tags ht ON h.id = ht.highlight_id JOIN tags t ON ht.tag_id = t.id '
            where_clauses.append('t.name = ?')
            params.append(tag_filter)

        sql = base_sql + ' WHERE ' + ' AND '.join(where_clauses) + ' ORDER BY rank LIMIT 50'

        try:
            results = query_db(sql, tuple(params))
        except Exception as e:
            flash(f'Search error: {e}', 'error')
            results = []
    else:
        # Tag-only filter
        if tag_filter:
            extra = "AND h.note IS NOT NULL AND h.note != ''" if notes_only else ''
            results = query_db(
                f'''
                SELECT h.*, b.title AS book_title, b.author, b.id AS book_id,
                       h.text AS snippet, h.note AS note_snippet
                FROM highlights h
                JOIN books b ON h.book_id = b.id
                JOIN highlight_tags ht ON h.id = ht.highlight_id
                JOIN tags t ON ht.tag_id = t.id
                WHERE t.name = ? {extra}
                ORDER BY h.created_at DESC
                LIMIT 50
                ''',
                (tag_filter,)
            )

    # Attach tags to each result
    results_with_tags = []
    for r in results:
        tags = query_db(
            'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
            (r['id'],)
        )
        results_with_tags.append({'highlight': r, 'tags': tags})

    return render_template(
        'search.html',
        query=q,
        notes_only=notes_only,
        tag_filter=tag_filter,
        results=results_with_tags
    )


# =============================================================
# BOOKS
# =============================================================

@app.route('/books')
def books():
    status_filter = request.args.get('status', '').strip()
    if status_filter:
        rows = query_db(
            '''
            SELECT b.*,
                   COUNT(h.id) AS highlight_count,
                   SUM(CASE WHEN h.note IS NOT NULL AND h.note != '' THEN 1 ELSE 0 END) AS note_count
            FROM books b
            LEFT JOIN highlights h ON b.id = h.book_id
            WHERE b.status = ?
            GROUP BY b.id
            ORDER BY b.created_at DESC
            ''',
            (status_filter,)
        )
    else:
        rows = query_db(
            '''
            SELECT b.*,
                   COUNT(h.id) AS highlight_count,
                   SUM(CASE WHEN h.note IS NOT NULL AND h.note != '' THEN 1 ELSE 0 END) AS note_count
            FROM books b
            LEFT JOIN highlights h ON b.id = h.book_id
            GROUP BY b.id
            ORDER BY b.created_at DESC
            '''
        )
    return render_template('books.html', books=rows, status_filter=status_filter)


@app.route('/books/<int:book_id>')
def book_detail(book_id):
    book = query_db('SELECT * FROM books WHERE id = ?', (book_id,), one=True)
    if not book:
        flash('Book not found.', 'error')
        return redirect(url_for('books'))

    highlights = query_db(
        '''
        SELECT h.*,
               (SELECT COUNT(*) FROM highlight_links hl
                WHERE hl.highlight_id_1 = h.id OR hl.highlight_id_2 = h.id) AS link_count
        FROM highlights h
        WHERE h.book_id = ?
        ORDER BY h.created_at DESC
        ''',
        (book_id,)
    )

    highlights_with_tags = []
    for h in highlights:
        tags = query_db(
            'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
            (h['id'],)
        )
        links = query_db(
            '''
            SELECT hl.id AS link_id, hl.link_note,
                   CASE WHEN hl.highlight_id_1 = ? THEN hl.highlight_id_2
                        ELSE hl.highlight_id_1 END AS other_id,
                   h2.text AS other_text, b2.title AS other_book_title
            FROM highlight_links hl
            JOIN highlights h2 ON h2.id = CASE WHEN hl.highlight_id_1 = ?
                                               THEN hl.highlight_id_2
                                               ELSE hl.highlight_id_1 END
            JOIN books b2 ON b2.id = h2.book_id
            WHERE hl.highlight_id_1 = ? OR hl.highlight_id_2 = ?
            ''',
            (h['id'], h['id'], h['id'], h['id'])
        )
        links_as_dicts = [{'link_id': lnk['link_id'], 'link_note': lnk['link_note'], 'other_id': lnk['other_id'], 'other_text': lnk['other_text'], 'other_book_title': lnk['other_book_title']} for lnk in links]
        highlights_with_tags.append({'highlight': h, 'tags': tags, 'links': links_as_dicts})
    total_highlights = len(highlights)
    total_notes = sum(
        1 for h in highlights
        if h['note'] and h['note'].strip()
    )

    return render_template(
        'book_detail.html',
        book=book,
        highlights=highlights_with_tags,
        total_highlights=total_highlights,
        total_notes=total_notes
    )


@app.route('/books/add', methods=['GET', 'POST'])
def add_book():
    if request.method == 'POST':
        title    = request.form.get('title', '').strip()
        author   = request.form.get('author', '').strip()
        genre    = request.form.get('genre', '').strip() or None
        category = request.form.get('category', '').strip() or None
        cover    = request.form.get('cover_url', '').strip() or None
        status   = request.form.get('status', 'Finished')

        if not title or not author:
            flash('Title and author are required.', 'error')
            return render_template('add_book.html', form=request.form)

        book_id = execute_db(
            'INSERT INTO books(title, author, genre, category, cover_url, status) VALUES(?,?,?,?,?,?)',
            (title, author, genre, category, cover, status)
        )
        flash(f'"{title}" added successfully.', 'success')
        return redirect(url_for('book_detail', book_id=book_id))

    return render_template('add_book.html', form={})


@app.route('/books/<int:book_id>/edit', methods=['GET', 'POST'])
def edit_book(book_id):
    book = query_db('SELECT * FROM books WHERE id = ?', (book_id,), one=True)
    if not book:
        flash('Book not found.', 'error')
        return redirect(url_for('books'))

    if request.method == 'POST':
        title    = request.form.get('title', '').strip()
        author   = request.form.get('author', '').strip()
        genre    = request.form.get('genre', '').strip() or None
        category = request.form.get('category', '').strip() or None
        cover    = request.form.get('cover_url', '').strip() or None
        status   = request.form.get('status', 'Finished')

        if not title or not author:
            flash('Title and author are required.', 'error')
            return render_template('edit_book.html', book=book, form=request.form)

        execute_db(
            'UPDATE books SET title=?, author=?, genre=?, category=?, cover_url=?, status=? WHERE id=?',
            (title, author, genre, category, cover, status, book_id)
        )
        flash(f'"{title}" updated.', 'success')
        return redirect(url_for('book_detail', book_id=book_id))

    return render_template('edit_book.html', book=book, form=book)


@app.route('/books/<int:book_id>/cover-search', methods=['GET'])
def book_cover_search(book_id):
    book = query_db('SELECT * FROM books WHERE id = ?', (book_id,), one=True)
    if not book:
        flash('Book not found.', 'error')
        return redirect(url_for('books'))

    title_query = (request.args.get('title') or book['title'] or '').strip()
    author_query = (request.args.get('author') or book['author'] or '').strip()
    candidates = []
    error = None

    if title_query:
        try:
            candidates = open_library_candidates(title_query, author_query, limit=6)
        except urllib.error.URLError as exc:
            error = f'Cover search failed: {exc.reason}'
        except Exception as exc:
            error = f'Cover search failed: {exc}'

    return render_template(
        'cover_search.html',
        book=book,
        title_query=title_query,
        author_query=author_query,
        candidates=candidates,
        error=error,
    )


@app.route('/books/<int:book_id>/cover', methods=['POST'])
def save_book_cover(book_id):
    book = query_db('SELECT * FROM books WHERE id = ?', (book_id,), one=True)
    if not book:
        flash('Book not found.', 'error')
        return redirect(url_for('books'))

    cover_url = request.form.get('cover_url', '').strip() or None
    execute_db('UPDATE books SET cover_url = ? WHERE id = ?', (cover_url, book_id))

    if cover_url:
        flash(f'Cover updated for "{book["title"]}".', 'success')
    else:
        flash(f'Cover cleared for "{book["title"]}".', 'success')

    return redirect(url_for('book_detail', book_id=book_id))


@app.route('/books/<int:book_id>/delete', methods=['POST'])
def delete_book(book_id):
    book = query_db('SELECT title FROM books WHERE id = ?', (book_id,), one=True)
    if book:
        execute_db('DELETE FROM books WHERE id = ?', (book_id,))
        flash(f'"{book["title"]}" and all its highlights deleted.', 'success')
    return redirect(url_for('books'))


# =============================================================
# HIGHLIGHTS
# =============================================================

def _sync_tags(highlight_id, tag_string):
    """
    Parse a comma-separated tag string, ensure all tags exist in the
    tags table, delete existing highlight_tags for this highlight,
    and re-insert the new set.
    All operations use parameterised queries.
    """
    db = get_db()

    # Remove existing tag associations
    db.execute('DELETE FROM highlight_tags WHERE highlight_id = ?', (highlight_id,))

    if not tag_string or not tag_string.strip():
        db.commit()
        return

    raw_tags = [t.strip().lower() for t in tag_string.split(',') if t.strip()]

    for tag_name in raw_tags:
        # Insert tag if it doesn't exist
        db.execute(
            'INSERT OR IGNORE INTO tags(name) VALUES(?)',
            (tag_name,)
        )
        tag_row = db.execute('SELECT id FROM tags WHERE name = ?', (tag_name,)).fetchone()
        if tag_row:
            try:
                db.execute(
                    'INSERT INTO highlight_tags(highlight_id, tag_id) VALUES(?,?)',
                    (highlight_id, tag_row['id'])
                )
            except sqlite3.IntegrityError:
                pass  # Already linked

    db.commit()


@app.route('/highlights/add', methods=['GET', 'POST'])
def add_highlight():
    book_id = request.args.get('book_id', type=int) or request.form.get('book_id', type=int)

    if request.method == 'POST':
        book_id     = request.form.get('book_id', type=int)
        text        = request.form.get('text', '').strip()
        page_number = request.form.get('page_number', type=int)
        chapter     = request.form.get('chapter', '').strip() or None
        note        = request.form.get('note', '').strip() or None
        tag_string  = request.form.get('tags', '')

        if not book_id or not text:
            flash('Book and highlight text are required.', 'error')
            books_list = query_db('SELECT id, title, author FROM books ORDER BY title')
            return render_template('add_highlight.html', books=books_list,
                                   selected_book_id=book_id, form=request.form)

        highlight_id = execute_db(
            'INSERT INTO highlights(book_id, text, page_number, chapter, note) VALUES(?,?,?,?,?)',
            (book_id, text, page_number, chapter, note)
        )
        _sync_tags(highlight_id, tag_string)
        flash('Highlight added.', 'success')
        return redirect(url_for('book_detail', book_id=book_id))

    books_list = query_db('SELECT id, title, author FROM books ORDER BY title')
    return render_template('add_highlight.html', books=books_list,
                           selected_book_id=book_id, form={})


@app.route('/highlights/<int:highlight_id>/edit', methods=['GET', 'POST'])
def edit_highlight(highlight_id):
    highlight = query_db('SELECT * FROM highlights WHERE id = ?', (highlight_id,), one=True)
    if not highlight:
        flash('Highlight not found.', 'error')
        return redirect(url_for('books'))

    if request.method == 'POST':
        text        = request.form.get('text', '').strip()
        page_number = request.form.get('page_number', type=int)
        chapter     = request.form.get('chapter', '').strip() or None
        note        = request.form.get('note', '').strip() or None
        tag_string  = request.form.get('tags', '')

        if not text:
            flash('Highlight text is required.', 'error')
            return redirect(url_for('edit_highlight', highlight_id=highlight_id))

        execute_db(
            'UPDATE highlights SET text=?, page_number=?, chapter=?, note=? WHERE id=?',
            (text, page_number, chapter, note, highlight_id)
        )
        _sync_tags(highlight_id, tag_string)
        flash('Highlight updated.', 'success')
        return redirect(url_for('book_detail', book_id=highlight['book_id']))

    # Load current tags as comma-separated string
    current_tags = query_db(
        'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
        (highlight_id,)
    )
    tag_string = ', '.join(t['name'] for t in current_tags)

    book = query_db('SELECT * FROM books WHERE id = ?', (highlight['book_id'],), one=True)
    return render_template('edit_highlight.html', highlight=highlight,
                           tag_string=tag_string, book=book)


@app.route('/highlights/<int:highlight_id>/delete', methods=['POST'])
def delete_highlight(highlight_id):
    highlight = query_db('SELECT book_id FROM highlights WHERE id = ?', (highlight_id,), one=True)
    if highlight:
        book_id = highlight['book_id']
        execute_db('DELETE FROM highlights WHERE id = ?', (highlight_id,))
        flash('Highlight deleted.', 'success')
        return redirect(url_for('book_detail', book_id=book_id))
    return redirect(url_for('books'))


@app.route('/highlights/<int:highlight_id>/note', methods=['POST'])
def save_note(highlight_id):
    """AJAX endpoint: save or clear a note on a highlight."""
    data = request.get_json(force=True, silent=True) or {}
    note = data.get('note', '').strip() or None

    highlight = query_db('SELECT id FROM highlights WHERE id = ?', (highlight_id,), one=True)
    if not highlight:
        return jsonify({'success': False, 'error': 'Highlight not found'}), 404

    execute_db('UPDATE highlights SET note=? WHERE id=?', (note, highlight_id))
    return jsonify({'success': True, 'note': note})


# =============================================================
# TAGS
# =============================================================

@app.route('/tags')
def tags():
    # Parent tags (no parent_id)
    parent_tags = query_db(
        '''
        SELECT t.*,
               COUNT(ht.highlight_id) AS highlight_count
        FROM tags t
        LEFT JOIN highlight_tags ht ON t.id = ht.tag_id
        WHERE t.parent_id IS NULL
        GROUP BY t.id
        ORDER BY t.name
        '''
    )

    # Build hierarchy: for each parent, get children
    tag_tree = []
    for parent in parent_tags:
        children = query_db(
            '''
            SELECT t.*,
                   COUNT(ht.highlight_id) AS highlight_count
            FROM tags t
            LEFT JOIN highlight_tags ht ON t.id = ht.tag_id
            WHERE t.parent_id = ?
            GROUP BY t.id
            ORDER BY t.name
            ''',
            (parent['id'],)
        )
        tag_tree.append({'tag': parent, 'children': children})

    return render_template('tags.html', tag_tree=tag_tree)


@app.route('/tags/<string:tag_name>')
def tag_detail(tag_name):
    tag = query_db('SELECT * FROM tags WHERE name = ?', (tag_name,), one=True)
    if not tag:
        flash(f'Tag "{tag_name}" not found.', 'error')
        return redirect(url_for('tags'))

    highlights = query_db(
        '''
        SELECT h.*, b.title AS book_title, b.author, b.id AS book_id
        FROM highlights h
        JOIN books b ON h.book_id = b.id
        JOIN highlight_tags ht ON h.id = ht.highlight_id
        JOIN tags t ON ht.tag_id = t.id
        WHERE t.name = ?
        ORDER BY h.created_at DESC
        ''',
        (tag_name,)
    )

    highlights_with_tags = []
    for h in highlights:
        all_tags = query_db(
            'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
            (h['id'],)
        )
        highlights_with_tags.append({'highlight': h, 'tags': all_tags})

    return render_template('tag_detail.html', tag=tag,
                           highlights=highlights_with_tags)


# =============================================================
# COLLECTIONS
# =============================================================

@app.route('/collections')
def collections():
    rows = query_db(
        '''
        SELECT c.*,
               COUNT(cb.book_id) AS book_count
        FROM collections c
        LEFT JOIN collection_books cb ON c.id = cb.collection_id
        GROUP BY c.id
        ORDER BY c.created_at DESC
        '''
    )
    return render_template('collections.html', collections=rows)


@app.route('/collections/<int:collection_id>')
def collection_detail(collection_id):
    collection = query_db('SELECT * FROM collections WHERE id = ?', (collection_id,), one=True)
    if not collection:
        flash('Collection not found.', 'error')
        return redirect(url_for('collections'))

    books_in = query_db(
        '''
        SELECT b.*,
               COUNT(h.id) AS highlight_count
        FROM books b
        JOIN collection_books cb ON b.id = cb.book_id
        LEFT JOIN highlights h ON b.id = h.book_id
        WHERE cb.collection_id = ?
        GROUP BY b.id
        ORDER BY b.title
        ''',
        (collection_id,)
    )

    # All highlights from all books in this collection
    all_highlights = query_db(
        '''
        SELECT h.*, b.title AS book_title, b.author, b.id AS book_id
        FROM highlights h
        JOIN books b ON h.book_id = b.id
        JOIN collection_books cb ON b.id = cb.book_id
        WHERE cb.collection_id = ?
        ORDER BY b.title, h.created_at DESC
        ''',
        (collection_id,)
    )

    highlights_with_tags = []
    for h in all_highlights:
        tags = query_db(
            'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
            (h['id'],)
        )
        highlights_with_tags.append({'highlight': h, 'tags': tags})

    # Books not yet in this collection (for the add dropdown)
    books_not_in = query_db(
        '''
        SELECT b.id, b.title, b.author FROM books b
        WHERE b.id NOT IN (
            SELECT book_id FROM collection_books WHERE collection_id = ?
        )
        ORDER BY b.title
        ''',
        (collection_id,)
    )

    return render_template(
        'collection_detail.html',
        collection=collection,
        books=books_in,
        highlights=highlights_with_tags,
        books_not_in=books_not_in
    )


@app.route('/collections/add', methods=['GET', 'POST'])
def add_collection():
    if request.method == 'POST':
        name        = request.form.get('name', '').strip()
        description = request.form.get('description', '').strip() or None
        if not name:
            flash('Collection name is required.', 'error')
            return render_template('add_collection.html', form=request.form)
        execute_db(
            'INSERT INTO collections(name, description) VALUES(?,?)',
            (name, description)
        )
        flash(f'Collection "{name}" created.', 'success')
        return redirect(url_for('collections'))
    return render_template('add_collection.html', form={})


@app.route('/collections/<int:collection_id>/delete', methods=['POST'])
def delete_collection(collection_id):
    col = query_db('SELECT name FROM collections WHERE id = ?', (collection_id,), one=True)
    if col:
        execute_db('DELETE FROM collections WHERE id = ?', (collection_id,))
        flash(f'Collection "{col["name"]}" deleted.', 'success')
    return redirect(url_for('collections'))


@app.route('/collections/<int:collection_id>/add_book', methods=['POST'])
def collection_add_book(collection_id):
    book_id = request.form.get('book_id', type=int)
    if book_id:
        try:
            execute_db(
                'INSERT INTO collection_books(collection_id, book_id) VALUES(?,?)',
                (collection_id, book_id)
            )
            flash('Book added to collection.', 'success')
        except sqlite3.IntegrityError:
            flash('That book is already in this collection.', 'warning')
    return redirect(url_for('collection_detail', collection_id=collection_id))


@app.route('/collections/<int:collection_id>/remove_book/<int:book_id>', methods=['POST'])
def collection_remove_book(collection_id, book_id):
    execute_db(
        'DELETE FROM collection_books WHERE collection_id = ? AND book_id = ?',
        (collection_id, book_id)
    )
    flash('Book removed from collection.', 'success')
    return redirect(url_for('collection_detail', collection_id=collection_id))


# =============================================================
# CROSS-LINKS
# =============================================================

@app.route('/highlights/<int:highlight_id>/link', methods=['POST'])
def link_highlights(highlight_id):
    """Create a cross-link between two highlights. Always stores smaller id first."""
    data = request.get_json(force=True, silent=True) or {}
    target_id = data.get('target_highlight_id')
    link_note = (data.get('link_note') or '').strip() or None

    if not target_id or target_id == highlight_id:
        return jsonify({'success': False, 'error': 'Invalid target highlight'}), 400

    id1 = min(highlight_id, target_id)
    id2 = max(highlight_id, target_id)

    try:
        link_id = execute_db(
            'INSERT INTO highlight_links(highlight_id_1, highlight_id_2, link_note) VALUES(?,?,?)',
            (id1, id2, link_note)
        )
        return jsonify({'success': True, 'link_id': link_id})
    except sqlite3.IntegrityError:
        return jsonify({'success': False, 'error': 'These highlights are already linked'}), 409


@app.route('/highlight_links/<int:link_id>/delete', methods=['POST'])
def delete_link(link_id):
    execute_db('DELETE FROM highlight_links WHERE id = ?', (link_id,))
    return jsonify({'success': True})


@app.route('/highlights/<int:highlight_id>/link_search')
def link_search(highlight_id):
    """FTS5 search for highlights to link to. Excludes self and already-linked highlights."""
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify([])

    # Get already-linked highlight IDs
    linked = query_db(
        '''
        SELECT CASE WHEN highlight_id_1 = ? THEN highlight_id_2
                    ELSE highlight_id_1 END AS other_id
        FROM highlight_links
        WHERE highlight_id_1 = ? OR highlight_id_2 = ?
        ''',
        (highlight_id, highlight_id, highlight_id)
    )
    exclude_ids = {highlight_id} | {r['other_id'] for r in linked}

    try:
        rows = query_db(
            '''
            SELECT h.id, h.text, b.title AS book_title, b.author
            FROM highlights_fts
            JOIN highlights h ON highlights_fts.rowid = h.id
            JOIN books b ON h.book_id = b.id
            WHERE highlights_fts MATCH ?
            ORDER BY rank
            LIMIT 20
            ''',
            (q,)
        )
    except Exception:
        return jsonify([])

    results = [
        {
            'id':         r['id'],
            'text':       r['text'][:200],
            'book_title': r['book_title'],
            'author':     r['author'],
        }
        for r in rows
        if r['id'] not in exclude_ids
    ]
    return jsonify(results)


# =============================================================
# ANNOTATED HIGHLIGHTS
# =============================================================

@app.route('/annotated')
def annotated():
    highlights = query_db(
        '''
        SELECT h.*, b.title AS book_title, b.author, b.id AS book_id
        FROM highlights h
        JOIN books b ON h.book_id = b.id
        WHERE h.note IS NOT NULL AND h.note != ''
        ORDER BY h.created_at DESC
        '''
    )

    # Group by book
    from collections import OrderedDict
    grouped = OrderedDict()
    for h in highlights:
        key = (h['book_id'], h['book_title'], h['author'])
        if key not in grouped:
            grouped[key] = []
        tags = query_db(
            'SELECT t.name FROM tags t JOIN highlight_tags ht ON t.id = ht.tag_id WHERE ht.highlight_id = ? ORDER BY t.name',
            (h['id'],)
        )
        grouped[key].append({'highlight': h, 'tags': tags})

    return render_template('annotated.html', grouped=grouped)


# =============================================================
# IMPORT
# =============================================================

@app.route('/import')
def import_page():
    return render_template('import.html')


# ------------------------------------------------------------------
# Obsidian / Readwise .md parser
# ------------------------------------------------------------------

def parse_obsidian_md(content: str, filename: str) -> dict:
    """
    Parse an Obsidian/Readwise export .md file.

    Returns a dict:
    {
        'title':  str,
        'author': str,
        'genre':  str | None,
        'category': str | None,
        'cover_url': str | None,
        'highlights': [
            {
                'text': str,
                'page_number': int | None,
                'note': str | None,
                'chapter': None,
            }, ...
        ]
    }
    """
    # --- Step 1: YAML frontmatter ---
    meta = {}
    fm_match = re.match(r'^---\s*\n(.*?)\n---\s*\n', content, re.DOTALL)
    if fm_match:
        fm_text = fm_match.group(1)
        for line in fm_text.splitlines():
            if ':' in line:
                key, _, value = line.partition(':')
                meta[key.strip().lower()] = value.strip()

    # Extract fields from frontmatter
    authors_raw = meta.get('authors', '') or meta.get('author', '')
    author = authors_raw.split(',')[0].strip() if authors_raw else 'Unknown'
    genre      = meta.get('genre') or None
    category   = meta.get('category') or None
    cover_url  = meta.get('coversmallurl') or meta.get('cover_url') or None

    # --- Step 2: Title from filename ---
    base = os.path.splitext(filename)[0]
    # Format "Author-Title" → take part after last hyphen-separated author token
    # Simple heuristic: if the author name appears at the start, strip it.
    # Otherwise use the whole filename as title.
    if author and author != 'Unknown':
        author_slug = author.replace(' ', '-').replace(',', '')
        if base.startswith(author_slug + '-') or base.startswith(author.replace(' ', '-') + '-'):
            title = base[len(author.replace(' ', '-')) + 1:]
        else:
            # Try: "Firstname-Lastname-Title" → skip first two tokens
            parts = base.split('-')
            if len(parts) > 2:
                title = '-'.join(parts[2:]).replace('-', ' ').title()
            else:
                title = base.replace('-', ' ').replace('_', ' ')
    else:
        title = base.replace('-', ' ').replace('_', ' ')

    # Override with Subtitle or Title from meta if present
    if meta.get('title'):
        title = meta['title']
    elif meta.get('subtitle'):
        title = meta['subtitle']

    # --- Step 3: Remove dataview block ---
    content = re.sub(r'```dataview.*?```', '', content, flags=re.DOTALL)

    # --- Step 4: Find ## Highlights section ---
    highlights_section = ''
    hl_match = re.search(r'^## Highlights\s*\n(.*)', content, re.DOTALL | re.MULTILINE)
    if hl_match:
        raw_after = hl_match.group(1)
        # Stop at any top-level heading (# but not ##)
        stop = re.search(r'^\# [^#]', raw_after, re.MULTILINE)
        highlights_section = raw_after[:stop.start()] if stop else raw_after
    else:
        highlights_section = content

    # --- Parse each highlight block ---
    # Pattern: highlight text — location: [N](kindle://...) ^ref-XXX
    #          > [!NOTE]
    #          > note text (possibly empty)
    pattern = re.compile(
        r'(.+?)\s*—\s*location:\s*\[(\d+)\]\([^)]*\)\s*\^ref-[\w]+\s*\n+'
        r'>\s*\[!NOTE\]\s*\n>'
        r'[ \t]?(.*?)(?=\n\n|\Z)',
        re.DOTALL
    )

    highlights = []
    for m in pattern.finditer(highlights_section):
        # Strip leading --- separator lines that appear between highlight blocks
        raw_text    = m.group(1)
        text        = re.sub(r'\A[\s]*-{3,}[\s]*\n', '', raw_text).strip()
        page_number = int(m.group(2))
        note_raw    = m.group(3).strip()
        note        = note_raw if note_raw else None

        if text:
            highlights.append({
                'text':        text,
                'page_number': page_number,
                'note':        note,
                'chapter':     None,
            })

    return {
        'title':      title,
        'author':     author,
        'genre':      genre,
        'category':   category,
        'cover_url':  cover_url,
        'highlights': highlights,
    }


# ------------------------------------------------------------------
# KoReader JSON parser
# ------------------------------------------------------------------

def _normalize_koreader_timestamp(value):
    """Convert KoReader timestamps to app-friendly SQL datetime strings."""
    if value in (None, ''):
        return None

    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(value).isoformat(sep=' ')
        except (OverflowError, OSError, ValueError):
            return None

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None
        if value.isdigit():
            try:
                return datetime.fromtimestamp(int(value)).isoformat(sep=' ')
            except (OverflowError, OSError, ValueError):
                return None
        for fmt in (
            '%Y-%m-%d %H:%M:%S',
            '%Y-%m-%dT%H:%M:%S',
            '%Y-%m-%dT%H:%M:%S.%f',
        ):
            try:
                return datetime.strptime(value, fmt).isoformat(sep=' ')
            except ValueError:
                continue

    return None


def _normalize_koreader_page(value):
    if value in (None, ''):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        value = value.strip()
        if value.isdigit():
            return int(value)
    return None


def _parse_koreader_book(data) -> list:
    """Parse one KoReader book object with top-level metadata + `entries`."""
    if not isinstance(data, dict):
        raise ValueError('Expected a KoReader book object.')

    title = (data.get('title') or 'Unknown Title').strip()
    author = (data.get('author') or 'Unknown Author').strip()
    entries = data.get('entries') or []
    if not isinstance(entries, list):
        raise ValueError('Expected `entries` to be a list.')

    book = {
        'title': title,
        'author': author,
        'genre': None,
        'category': None,
        'cover_url': None,
        'highlights': [],
    }

    for item in entries:
        if not isinstance(item, dict):
            continue
        if item.get('sort') and item.get('sort') != 'highlight':
            continue

        text = (item.get('text') or '').strip()
        if not text:
            continue

        note = (item.get('note') or '').strip() or None
        chapter = (item.get('chapter') or '').strip() or None
        book['highlights'].append({
            'text': text,
            'page_number': _normalize_koreader_page(item.get('page')),
            'note': note,
            'chapter': chapter,
            'created_at': _normalize_koreader_timestamp(item.get('time')),
        })

    return [book]


def _parse_koreader_flat_list(data) -> list:
    """Parse the original flat KoReader export format."""
    if not isinstance(data, list):
        raise ValueError('Expected a list of KoReader highlights.')

    # Group by (title, author)
    books = {}
    for item in data:
        if not isinstance(item, dict):
            continue

        title = (item.get('title') or 'Unknown Title').strip()
        author = (item.get('author') or 'Unknown Author').strip()
        genre = (item.get('genre') or '').strip() or None
        category = (item.get('category') or '').strip() or None
        cover_url = (item.get('cover_url') or '').strip() or None
        key = (title.lower(), author.lower())

        if key not in books:
            books[key] = {
                'title': title,
                'author': author,
                'genre': genre,
                'category': category,
                'cover_url': cover_url,
                'highlights': [],
            }
        else:
            if genre and not books[key]['genre']:
                books[key]['genre'] = genre
            if category and not books[key]['category']:
                books[key]['category'] = category
            if cover_url and not books[key]['cover_url']:
                books[key]['cover_url'] = cover_url

        text = (item.get('text') or '').strip()
        note = (item.get('note') or '').strip() or None
        chapter = (item.get('chapter') or '').strip() or None

        if text:
            books[key]['highlights'].append({
                'text': text,
                'page_number': _normalize_koreader_page(item.get('page')),
                'note': note,
                'chapter': chapter,
                'created_at': _normalize_koreader_timestamp(item.get('time')),
            })

    return list(books.values())


def parse_koreader_json(content: str) -> list:
    """
    Parse a KoReader JSON export.

    Returns a list of book dicts (same structure as parse_obsidian_md
    but no genre/category/cover):
    [
        {
            'title':  str,
            'author': str,
            'genre':  None,
            'category': None,
            'cover_url': None,
            'highlights': [ ... ]
        }, ...
    ]
    """
    data = json.loads(content)

    if isinstance(data, list):
        return _parse_koreader_flat_list(data)
    if isinstance(data, dict) and isinstance(data.get('entries'), list):
        return _parse_koreader_book(data)

    raise ValueError('Unsupported KoReader JSON structure.')


def parse_koreader_zip(content: bytes) -> list:
    """Parse a zip archive containing one or more KoReader JSON book files."""
    books = []

    with zipfile.ZipFile(BytesIO(content)) as archive:
        json_names = sorted(
            name for name in archive.namelist()
            if not name.endswith('/') and name.lower().endswith('.json')
        )
        if not json_names:
            raise ValueError('Zip file does not contain any .json files.')

        for name in json_names:
            raw = archive.read(name).decode('utf-8', errors='replace')
            parsed = parse_koreader_json(raw)
            books.extend(parsed)

    return books


# ------------------------------------------------------------------
# Import routes
# ------------------------------------------------------------------

@app.route('/import/obsidian', methods=['POST'])
def import_obsidian():
    f = request.files.get('file')
    if not f or not f.filename.endswith('.md'):
        flash('Please upload a .md file.', 'error')
        return redirect(url_for('import_page'))

    content  = f.read().decode('utf-8', errors='replace')
    filename = f.filename

    try:
        parsed = parse_obsidian_md(content, filename)
    except Exception as e:
        flash(f'Parse error: {e}', 'error')
        return redirect(url_for('import_page'))

    _save_import_payload([parsed], 'obsidian')
    return redirect(url_for('import_preview'))


@app.route('/import/koreader', methods=['POST'])
def import_koreader():
    f = request.files.get('file')
    filename = (f.filename or '').lower() if f else ''
    if not f or not (filename.endswith('.json') or filename.endswith('.zip')):
        flash('Please upload a KoReader .json or .zip file.', 'error')
        return redirect(url_for('import_page'))

    content = f.read()

    try:
        if filename.endswith('.zip'):
            parsed = parse_koreader_zip(content)
        else:
            parsed = parse_koreader_json(content.decode('utf-8', errors='replace'))
    except Exception as e:
        flash(f'Parse error: {e}', 'error')
        return redirect(url_for('import_page'))

    _save_import_payload(parsed, 'koreader')
    return redirect(url_for('import_preview'))


@app.route('/import/preview')
def import_preview():
    payload = _load_import_payload()
    if not payload:
        flash('No import data found. Please upload a file.', 'error')
        return redirect(url_for('import_page'))

    books = payload.get('books', [])
    source = payload.get('source', 'unknown')
    return render_template('import_preview.html', books=books, source=source)


@app.route('/import/confirm', methods=['POST'])
def import_confirm():
    payload = _load_import_payload()
    if not payload:
        flash('No import data found. Please upload a file again.', 'error')
        return redirect(url_for('import_page'))

    books_data = payload.get('books', [])
    db = get_db()

    total_imported  = 0
    total_skipped   = 0
    last_book_id    = None

    for book_data in books_data:
        title    = book_data['title']
        author   = book_data['author']
        genre    = book_data.get('genre')
        category = book_data.get('category')
        cover    = book_data.get('cover_url')

        # Find or create book (case-insensitive match on title + author)
        existing_book = db.execute(
            'SELECT id, genre, category, cover_url '
            'FROM books '
            'WHERE LOWER(title) = LOWER(?) AND LOWER(COALESCE(author, "")) = LOWER(?)',
            (title, author)
        ).fetchone()

        if existing_book:
            book_id = existing_book['id']
            if genre and not existing_book['genre']:
                db.execute('UPDATE books SET genre = ? WHERE id = ?', (genre, book_id))
            if category and not existing_book['category']:
                db.execute('UPDATE books SET category = ? WHERE id = ?', (category, book_id))
            if cover and not existing_book['cover_url']:
                db.execute('UPDATE books SET cover_url = ? WHERE id = ?', (cover, book_id))
        else:
            cur = db.execute(
                'INSERT INTO books(title, author, genre, category, cover_url) VALUES(?,?,?,?,?)',
                (title, author, genre, category, cover)
            )
            book_id = cur.lastrowid

        last_book_id = book_id

        for hl in book_data.get('highlights', []):
            text = hl['text']

            # Duplicate detection: same book + same text (case-insensitive)
            dup = db.execute(
                'SELECT id FROM highlights WHERE book_id = ? AND LOWER(text) = LOWER(?)',
                (book_id, text)
            ).fetchone()

            if dup:
                total_skipped += 1
                continue

            page    = hl.get('page_number')
            chapter = hl.get('chapter')
            note    = hl.get('note')
            created = hl.get('created_at')

            if created:
                db.execute(
                    'INSERT INTO highlights(book_id, text, page_number, chapter, note, created_at) VALUES(?,?,?,?,?,?)',
                    (book_id, text, page, chapter, note, created)
                )
            else:
                db.execute(
                    'INSERT INTO highlights(book_id, text, page_number, chapter, note) VALUES(?,?,?,?,?)',
                    (book_id, text, page, chapter, note)
                )
            total_imported += 1

    db.commit()

    # Clear staged import data
    _clear_import_payload()

    flash(
        f'Import complete: {total_imported} highlight(s) imported, '
        f'{total_skipped} duplicate(s) skipped.',
        'success'
    )

    if last_book_id:
        return redirect(url_for('book_detail', book_id=last_book_id))
    return redirect(url_for('books'))


# =============================================================
# LINKS PAGE (overview of all cross-links)
# =============================================================

@app.route('/links')
def links():
    all_links = query_db(
        '''
        SELECT hl.id, hl.link_note, hl.created_at,
               h1.id AS h1_id, h1.text AS h1_text,
               b1.title AS b1_title, b1.id AS b1_book_id,
               h2.id AS h2_id, h2.text AS h2_text,
               b2.title AS b2_title, b2.id AS b2_book_id
        FROM highlight_links hl
        JOIN highlights h1 ON hl.highlight_id_1 = h1.id
        JOIN highlights h2 ON hl.highlight_id_2 = h2.id
        JOIN books b1 ON h1.book_id = b1.id
        JOIN books b2 ON h2.book_id = b2.id
        ORDER BY hl.created_at DESC
        '''
    )
    return render_template('links.html', links=all_links)


# =============================================================
# Run
# =============================================================

if __name__ == '__main__':
    app.run(debug=False, host='0.0.0.0', port=8080)

# Marginalia

A personal highlights management app for readers who want to do more than
just collect passages. Marginalia lets you store, search, annotate, and
cross-reference every highlight from every book you have ever read — running
locally on your own machine or Raspberry Pi.

---

## What is Marginalia?

Marginalia is a self-hosted web app built with Flask and SQLite. You import
highlights from Obsidian / Readwise exports or KoReader, then annotate them
with personal notes, tag them, group books into collections, and draw
cross-links between highlights that share ideas across different books.
A daily highlight surfaces a random passage you haven't seen recently, so
your reading compounds over time instead of being forgotten.

Everything runs on a single SQLite database file. No cloud account required.
No data leaves your machine unless you configure the optional Google Drive
backup.

---

## Installation

**Requirements:** Python 3.9 or later. SQLite with FTS5 support (included
in all standard Python distributions since 3.8).

```bash
# 1. Clone or copy the project folder
cd marginalia

# 2. (Recommended) Create a virtual environment
python3 -m venv venv
source venv/bin/activate        # Linux / macOS
venv\Scripts\activate           # Windows

# 3. Install dependencies
pip install -r requirements.txt
```

---

## Running

```bash
python app.py
```

The app starts on port 5000. The database file `marginalia.db` is created
automatically in the project folder on the first run.

---

## Access

**On the same machine:**

```
http://localhost:5000
```

**On your local network (e.g. Raspberry Pi):**

```
http://[pi-ip-address]:5000
```

To find your Raspberry Pi's IP address, run this on the Pi:

```bash
hostname -I
```

Use the first IP address shown (e.g. `192.168.1.42`), then open
`http://192.168.1.42:5000` in any browser on your network.

To keep the app running after you close the terminal, use `screen`,
`tmux`, or a systemd service. A simple `screen` example:

```bash
screen -S marginalia
python app.py
# Press Ctrl+A then D to detach
# Re-attach later with: screen -r marginalia
```

---

## Importing Highlights

### From Obsidian / Readwise

1. In Obsidian, locate your Readwise export file (`.md` format).
   The file should have YAML frontmatter and Kindle-style location
   references in the format:

   ```
   Passage text — location: [499](kindle://...) ^ref-64563

   > [!NOTE]
   > Your personal note
   ```

2. Go to **Import** in the Marginalia navbar.
3. Under **Obsidian / Readwise**, click **Choose File** and select your `.md` file.
4. Click **Upload & Preview** to see what will be imported.
5. Review the preview and click **Confirm Import**.

The book title is extracted from the filename. The author, genre, category,
and cover image URL are read from the YAML frontmatter. Dataview blocks and
top-level heading sections are skipped automatically.

### From KoReader

1. Export your highlights from KoReader as a JSON file.
   Each highlight object should include at minimum `title`, `author`,
   and `text` fields.

2. Go to **Import** in the Marginalia navbar.
3. Under **KoReader**, click **Choose File** and select your `.json` file.
4. Click **Upload & Preview** to see what will be imported.
5. Review the preview and click **Confirm Import**.

A single JSON file may contain highlights from multiple books. Each unique
`title + author` combination becomes a separate book in Marginalia.

### Filling Missing Cover Images

If an import source does not include cover URLs, you can enrich them later
from Open Library:

```bash
python enrich_covers.py --dry-run
python enrich_covers.py
```

Useful flags:

```bash
python enrich_covers.py --limit 10
python enrich_covers.py --book-id 123
python enrich_covers.py --all
```

The script searches Open Library by `title + author`, applies a conservative
match threshold, and stores the resulting cover image URL only when the match
looks strong enough. Ambiguous books are left unchanged.

You can also review and set covers manually inside the app:

1. Open a book detail page.
2. Click **Find Cover**.
3. Adjust the search title/author if needed.
4. Pick one of the Open Library candidates and save it.

For a second pass on harder matches, you can enable Google Books fallback
with an API key:

```bash
export GOOGLE_BOOKS_API_KEY=your_key_here
python enrich_covers.py --dry-run
python enrich_covers.py
```

Open Library is always tried first. Google Books is used only when Open
Library does not produce a confident cover match.

### Duplicate Detection

Both importers check for duplicates before saving. A duplicate is defined
as a highlight with the same book title (case-insensitive) and the same
highlight text (case-insensitive). Duplicates are skipped and counted in
the import summary. It is safe to re-import an updated export — only new
highlights will be added.

---

## Backup Setup

Marginalia includes a standalone backup script that copies your database
locally and optionally uploads it to Google Drive via `rclone`.

### Step 1 — Install rclone

```bash
sudo apt install rclone
```

### Step 2 — Configure Google Drive

```bash
rclone config
```

Follow the interactive setup. When prompted for a name for the remote,
enter **gdrive**. Choose **Google Drive** as the storage type and follow
the OAuth flow to authorise access.

### Step 3 — Test the backup manually

```bash
python backup.py
```

This creates a file like `backups/marginalia_backup_2024-01-15.db` and
attempts to upload it to `gdrive:Marginalia/backups/`. Check
`backups/backup.log` for the result.

### Step 4 — Schedule automatic daily backups with cron

Open your crontab:

```bash
crontab -e
```

Add this line to run the backup every day at 2:00 AM:

```
0 2 * * * /usr/bin/python3 /home/pi/marginalia/backup.py >> /home/pi/marginalia/backups/cron.log 2>&1
```

Adjust the path `/home/pi/marginalia/` if your project is in a different
location. Save and exit.

**Notes:**
- Local backups are always created regardless of whether rclone succeeds.
- Only the 7 most recent local backup files are kept. Older ones are
  deleted automatically.
- If rclone is not installed, the script logs a warning and exits cleanly.
  Your local backup is not affected.

---

## Project Structure

```
marginalia/
├── app.py              — Flask application, all routes
├── database.py         — SQLite connection and query helpers
├── schema.sql          — Database schema, FTS5 table, sync triggers
├── backup.py           — Standalone backup script
├── requirements.txt    — Python dependencies (flask only)
├── README.md           — This file
├── marginalia.db       — SQLite database (created on first run)
├── static/             — Static assets (empty; CDN used for CSS/JS)
├── backups/            — Local backup files and logs (created by backup.py)
└── templates/          — Jinja2 HTML templates
    ├── base.html
    ├── index.html
    ├── books.html
    ├── book_detail.html
    ├── add_book.html
    ├── edit_book.html
    ├── add_highlight.html
    ├── edit_highlight.html
    ├── search.html
    ├── tags.html
    ├── tag_detail.html
    ├── collections.html
    ├── collection_detail.html
    ├── add_collection.html
    ├── links.html
    ├── annotated.html
    ├── import.html
    └── import_preview.html
```

---

## Tech Stack

| Layer       | Technology                              |
|-------------|------------------------------------------|
| Backend     | Python 3 + Flask                        |
| Database    | SQLite with FTS5 full-text search       |
| Templating  | Jinja2                                  |
| CSS         | Tailwind CSS + DaisyUI (CDN, night theme) |
| JavaScript  | Alpine.js (CDN, no build step)          |

No npm. No build pipeline. No external database server. Runs anywhere
Python runs.

---

## Features

- **Full-text search** across highlight text, notes, chapters, and book
  metadata using SQLite FTS5 with ranked results and inline snippet
  highlighting.
- **Inline note editing** on every highlight card — add, edit, or clear
  notes without leaving the page.
- **Cross-links** — draw connections between highlights from different
  books, with an optional note explaining the connection.
- **Tag system** with hierarchy (parent and child tags), highlight counts,
  and live filtering.
- **Collections** — group books by theme, course, or reading list.
- **Daily highlight** — a random passage surfaced each day, preferring
  books not seen recently.
- **Surprise Me** — fetch a random highlight instantly via Alpine.js
  without a page reload.
- **Import** from Obsidian / Readwise `.md` exports and KoReader `.json`
  exports, with preview before commit and automatic duplicate detection.
- **Annotated view** — all highlights that have personal notes, grouped by
  book.
- **Automatic backup** to local disk and Google Drive via rclone.

---

## License

Personal use. No warranty.

import argparse
import json
import os
import re
import sqlite3
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


DB_PATH = Path(__file__).with_name("marginalia.db")
OPEN_LIBRARY_SEARCH_URL = "https://openlibrary.org/search.json"
OPEN_LIBRARY_COVER_URL = "https://covers.openlibrary.org/b/id/{cover_id}-M.jpg"
GOOGLE_BOOKS_VOLUMES_URL = "https://www.googleapis.com/books/v1/volumes"
USER_AGENT = "MarginaliaCoverEnricher/1.0"


def normalize_text(value: str) -> str:
    value = (value or "").lower()
    value = unicodedata.normalize("NFKD", value)
    value = "".join(ch for ch in value if not unicodedata.combining(ch))
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return re.sub(r"\s+", " ", value).strip()


def author_variants(author: str) -> list[str]:
    author = (author or "").strip()
    variants = set()
    normalized = normalize_text(author)
    if normalized:
        variants.add(normalized)

    cleaned = re.sub(r"[;]+", ",", author)
    parts = [part.strip() for part in cleaned.split(",") if part.strip()]
    if len(parts) >= 2:
        reordered = " ".join(parts[1:] + [parts[0]])
        normalized = normalize_text(reordered)
        if normalized:
            variants.add(normalized)

    return [v for v in variants if v]


def title_variants(title: str, author: str) -> list[str]:
    raw_title = title or ""
    normalized = normalize_text(raw_title)
    variants = {normalized}
    for sep in (":", " - ", " | "):
        if sep in raw_title:
            variants.add(normalize_text(raw_title.split(sep, 1)[0]))

    surnames = []
    for author_variant in author_variants(author):
        parts = author_variant.split()
        if parts:
            surnames.append(parts[-1])

    for surname in surnames:
        stripped = re.sub(rf"^\s*{re.escape(surname)}\s+", "", normalized)
        if stripped:
            variants.add(stripped)

    for author_variant in author_variants(author):
        stripped = normalize_text(re.sub(rf"\bby\s+{re.escape(author_variant)}\b", "", normalized))
        if stripped:
            variants.add(stripped)

    for variant in list(variants):
        stripped = re.sub(r"\b\d{10,13}\b", "", variant).strip()
        if stripped:
            variants.add(stripped)
        stripped = re.sub(r"\b[a-z]+\s+[a-z]+\s+and\s+\d{4}\s+nineteen\s+eighty\s+four\b", "", variant).strip()
        if stripped:
            variants.add(stripped)
        stripped = re.sub(r"\s+", " ", re.sub(r"\b[a-z]+\b\s{2,}", " ", variant)).strip()
        if stripped:
            variants.add(stripped)
        if "..." in raw_title or "…" in raw_title:
            variants.add(normalize_text(raw_title.replace("...", " ").replace("…", " ")))

    return [v for v in variants if v]


def dedupe_preserve_order(values: list[str]) -> list[str]:
    seen = set()
    result = []
    for value in values:
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def google_query_variants(title: str, author: str) -> list[str]:
    variants = []
    for title_variant in title_variants(title, author):
        parts = [f'intitle:"{title_variant}"']
        author_candidates = author_variants(author)
        if author_candidates:
            parts.append(f'inauthor:"{author_candidates[0]}"')
        variants.append(" ".join(parts))
        variants.append(title_variant)
    return dedupe_preserve_order(variants)


def fetch_json(url: str) -> dict:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.load(resp)


def score_candidate(book_title: str, book_author: str, doc: dict) -> tuple[int, str]:
    doc_title = normalize_text(doc.get("title", ""))
    doc_authors = []
    for a in (doc.get("author_name") or []):
        doc_authors.extend(author_variants(a))
    title_scores = []
    for variant in title_variants(book_title, book_author):
        if variant == doc_title:
            title_scores.append(120)
        elif doc_title.startswith(variant) or variant.startswith(doc_title):
            title_scores.append(95)
        elif variant and variant in doc_title:
            title_scores.append(75)
        else:
            title_scores.append(0)
    title_score = max(title_scores or [0])

    wanted_authors = author_variants(book_author)
    author_score = 0
    for wanted_author in wanted_authors:
        for author in doc_authors:
            if author == wanted_author:
                author_score = max(author_score, 80)
            elif wanted_author in author or author in wanted_author:
                author_score = max(author_score, 55)

    has_cover = 20 if doc.get("cover_i") else 0
    edition_bonus = min(int(doc.get("edition_count") or 0), 20)
    score = title_score + author_score + has_cover + edition_bonus

    reason = (
        f"title={title_score} author={author_score} "
        f"cover={has_cover} editions={edition_bonus}"
    )
    return score, reason


def find_cover_url(title: str, author: str) -> tuple[str | None, dict | None]:
    docs = search_open_library_docs(title, author, limit=10)

    best_doc = None
    best_score = -1
    best_reason = ""

    for doc in docs:
        score, reason = score_candidate(title, author, doc)
        if score > best_score:
            best_score = score
            best_doc = doc
            best_reason = reason

    if not best_doc or not best_doc.get("cover_i"):
        return None, None

    if best_score < 180:
        return None, {
            "score": best_score,
            "reason": best_reason,
            "title": best_doc.get("title"),
            "author_name": best_doc.get("author_name"),
        }

    return OPEN_LIBRARY_COVER_URL.format(cover_id=best_doc["cover_i"]), {
        "provider": "openlibrary",
        "score": best_score,
        "reason": best_reason,
        "title": best_doc.get("title"),
        "author_name": best_doc.get("author_name"),
    }


def search_open_library_docs(title: str, author: str, limit: int = 10) -> list[dict]:
    params = urllib.parse.urlencode(
        {
            "title": title,
            "author": author,
            "limit": limit,
        }
    )
    payload = fetch_json(f"{OPEN_LIBRARY_SEARCH_URL}?{params}")
    return payload.get("docs") or []


def open_library_candidates(title: str, author: str, limit: int = 5) -> list[dict]:
    candidates = []
    for doc in search_open_library_docs(title, author, limit=max(limit * 2, 10)):
        cover_id = doc.get("cover_i")
        if not cover_id:
            continue
        score, reason = score_candidate(title, author, doc)
        candidates.append({
            "provider": "openlibrary",
            "score": score,
            "reason": reason,
            "title": doc.get("title"),
            "author": ", ".join(doc.get("author_name") or []),
            "year": doc.get("first_publish_year"),
            "cover_url": OPEN_LIBRARY_COVER_URL.format(cover_id=cover_id),
            "openlibrary_key": doc.get("key"),
        })

    candidates.sort(key=lambda item: item["score"], reverse=True)

    seen = set()
    deduped = []
    for candidate in candidates:
        key = (candidate["title"], candidate["author"], candidate["cover_url"])
        if key in seen:
            continue
        seen.add(key)
        deduped.append(candidate)
        if len(deduped) >= limit:
            break

    return deduped


def score_google_candidate(book_title: str, book_author: str, item: dict) -> tuple[int, str]:
    volume_info = item.get("volumeInfo") or {}
    doc_title = normalize_text(volume_info.get("title", ""))
    doc_subtitle = normalize_text(volume_info.get("subtitle", ""))
    title_scores = []
    for variant in title_variants(book_title, book_author):
        if variant == doc_title:
            title_scores.append(120)
        elif doc_subtitle and variant == f"{doc_title} {doc_subtitle}".strip():
            title_scores.append(115)
        elif doc_title.startswith(variant) or variant.startswith(doc_title):
            title_scores.append(95)
        elif variant and (variant in doc_title or variant in f"{doc_title} {doc_subtitle}".strip()):
            title_scores.append(75)
        else:
            title_scores.append(0)
    title_score = max(title_scores or [0])

    doc_authors = []
    for author in volume_info.get("authors") or []:
        doc_authors.extend(author_variants(author))

    author_score = 0
    for wanted_author in author_variants(book_author):
        for author in doc_authors:
            if author == wanted_author:
                author_score = max(author_score, 80)
            elif wanted_author in author or author in wanted_author:
                author_score = max(author_score, 55)

    image_links = volume_info.get("imageLinks") or {}
    has_cover = 20 if image_links.get("thumbnail") or image_links.get("smallThumbnail") else 0
    score = title_score + author_score + has_cover
    reason = f"title={title_score} author={author_score} cover={has_cover}"
    return score, reason


def find_google_books_cover_url(title: str, author: str, api_key: str) -> tuple[str | None, dict | None]:
    best_item = None
    best_score = -1
    best_reason = ""

    for query in google_query_variants(title, author):
        params = urllib.parse.urlencode(
            {
                "q": query,
                "maxResults": 10,
                "printType": "books",
                "projection": "lite",
                "key": api_key,
            }
        )
        payload = fetch_json(f"{GOOGLE_BOOKS_VOLUMES_URL}?{params}")
        items = payload.get("items") or []

        for item in items:
            score, reason = score_google_candidate(title, author, item)
            if score > best_score:
                best_score = score
                best_item = item
                best_reason = reason

        if best_score >= 180:
            break

    if not best_item:
        return None, None

    volume_info = best_item.get("volumeInfo") or {}
    image_links = volume_info.get("imageLinks") or {}
    cover_url = image_links.get("thumbnail") or image_links.get("smallThumbnail")
    if not cover_url:
        return None, None

    if best_score < 180:
        return None, {
            "provider": "google_books",
            "score": best_score,
            "reason": best_reason,
            "title": volume_info.get("title"),
            "author_name": volume_info.get("authors"),
        }

    return cover_url.replace("http://", "https://"), {
        "provider": "google_books",
        "score": best_score,
        "reason": best_reason,
        "title": volume_info.get("title"),
        "author_name": volume_info.get("authors"),
    }


def find_cover_url_with_fallback(title: str, author: str, google_books_api_key: str | None):
    cover_url, info = find_cover_url(title, author)
    if cover_url:
        return cover_url, info

    if google_books_api_key:
        google_cover_url, google_info = find_google_books_cover_url(title, author, google_books_api_key)
        if google_cover_url:
            return google_cover_url, google_info
        if google_info:
            return None, google_info

    return None, info


def select_books(conn: sqlite3.Connection, *, missing_only: bool, limit: int | None, book_id: int | None):
    sql = "SELECT id, title, author, cover_url FROM books"
    clauses = []
    params = []

    if missing_only:
        clauses.append("(cover_url IS NULL OR trim(cover_url) = '')")
    if book_id is not None:
        clauses.append("id = ?")
        params.append(book_id)

    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY id"
    if limit is not None:
        sql += " LIMIT ?"
        params.append(limit)

    return conn.execute(sql, params).fetchall()


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Fill missing book cover URLs via Open Library, with optional Google Books fallback."
    )
    parser.add_argument("--db", default=str(DB_PATH), help="Path to SQLite database.")
    parser.add_argument("--limit", type=int, default=None, help="Max number of books to process.")
    parser.add_argument("--book-id", type=int, default=None, help="Only process one book id.")
    parser.add_argument("--all", action="store_true", help="Process all books, not only missing covers.")
    parser.add_argument("--dry-run", action="store_true", help="Do not write changes to the database.")
    parser.add_argument("--pause", type=float, default=0.2, help="Delay between API requests in seconds.")
    parser.add_argument(
        "--google-books-api-key",
        default=os.environ.get("GOOGLE_BOOKS_API_KEY"),
        help="Google Books API key. Falls back to GOOGLE_BOOKS_API_KEY from the environment.",
    )
    args = parser.parse_args()

    conn = sqlite3.connect(args.db)
    conn.row_factory = sqlite3.Row

    rows = select_books(
        conn,
        missing_only=not args.all,
        limit=args.limit,
        book_id=args.book_id,
    )

    updated = 0
    unresolved = 0
    failed = 0

    for row in rows:
        try:
            cover_url, info = find_cover_url_with_fallback(
                row["title"],
                row["author"] or "",
                args.google_books_api_key,
            )
        except urllib.error.HTTPError as exc:
            failed += 1
            print(f"ERROR  book_id={row['id']} http={exc.code} title={row['title']!r}")
            time.sleep(args.pause)
            continue
        except Exception as exc:
            failed += 1
            print(f"ERROR  book_id={row['id']} error={exc} title={row['title']!r}")
            time.sleep(args.pause)
            continue

        if cover_url:
            updated += 1
            provider = info.get("provider") if info else "unknown"
            print(
                f"MATCH  provider={provider} book_id={row['id']} score={info['score']} "
                f"title={row['title']!r} author={row['author']!r} url={cover_url}"
            )
            if not args.dry_run:
                conn.execute(
                    "UPDATE books SET cover_url = ? WHERE id = ?",
                    (cover_url, row["id"]),
                )
        else:
            unresolved += 1
            score = info["score"] if info else None
            provider = info.get("provider") if info else "none"
            print(
                f"MISS   provider={provider} book_id={row['id']} score={score} "
                f"title={row['title']!r} author={row['author']!r}"
            )

        time.sleep(args.pause)

    if not args.dry_run:
        conn.commit()

    print(
        f"SUMMARY processed={len(rows)} updated={updated} "
        f"unresolved={unresolved} failed={failed} dry_run={args.dry_run}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

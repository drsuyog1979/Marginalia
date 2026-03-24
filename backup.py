# =============================================================
# Marginalia — backup.py
# Standalone backup script. Run directly: python backup.py
#
# What it does:
#   1. Copies marginalia.db to backups/marginalia_backup_YYYY-MM-DD.db
#   2. Keeps only the last 7 local backup copies (deletes older ones)
#   3. Uploads the backup to Google Drive via rclone
#      (rclone must be configured separately — see README.md)
#   4. Logs all actions with timestamps to backups/backup.log
# =============================================================

import os
import shutil
import subprocess
import glob
import sys
from datetime import datetime

# -------------------------------------------------------------
# Configuration
# -------------------------------------------------------------

# Resolve paths relative to this script's location so the script
# works correctly when called from cron with an absolute path.
SCRIPT_DIR   = os.path.dirname(os.path.abspath(__file__))
DB_PATH      = os.path.join(SCRIPT_DIR, 'marginalia.db')
BACKUP_DIR   = os.path.join(SCRIPT_DIR, 'backups')
LOG_FILE     = os.path.join(BACKUP_DIR, 'backup.log')
RCLONE_DEST  = 'gdrive:Marginalia/backups/'
MAX_BACKUPS  = 7


# -------------------------------------------------------------
# Logging helper
# -------------------------------------------------------------

def log(message: str):
    """
    Write a timestamped message to both stdout and the log file.
    Creates the log file (and backups/ directory) if needed.
    """
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    line = f'[{timestamp}] {message}'
    print(line)
    os.makedirs(BACKUP_DIR, exist_ok=True)
    with open(LOG_FILE, 'a', encoding='utf-8') as f:
        f.write(line + '\n')


# -------------------------------------------------------------
# Step 1 — Create local backup copy
# -------------------------------------------------------------

def create_local_backup() -> str | None:
    """
    Copy marginalia.db to backups/marginalia_backup_YYYY-MM-DD.db.

    Returns the full path to the new backup file, or None if the
    source database could not be found.
    """
    if not os.path.exists(DB_PATH):
        log(f'ERROR: Source database not found at {DB_PATH}. '
            f'Has the app been run at least once?')
        return None

    os.makedirs(BACKUP_DIR, exist_ok=True)

    date_str     = datetime.now().strftime('%Y-%m-%d')
    backup_name  = f'marginalia_backup_{date_str}.db'
    backup_path  = os.path.join(BACKUP_DIR, backup_name)

    try:
        shutil.copy2(DB_PATH, backup_path)
        size_kb = os.path.getsize(backup_path) // 1024
        log(f'Local backup created: {backup_path} ({size_kb} KB)')
        return backup_path
    except OSError as exc:
        log(f'ERROR: Failed to create local backup: {exc}')
        return None


# -------------------------------------------------------------
# Step 2 — Rotate: keep only the last MAX_BACKUPS copies
# -------------------------------------------------------------

def rotate_backups():
    """
    Find all files matching the backup naming pattern and delete
    the oldest ones so that at most MAX_BACKUPS copies remain.
    Files are sorted by name (which sorts correctly because the
    date portion is in YYYY-MM-DD format).
    """
    pattern  = os.path.join(BACKUP_DIR, 'marginalia_backup_*.db')
    backups  = sorted(glob.glob(pattern))          # oldest first

    excess   = len(backups) - MAX_BACKUPS
    if excess <= 0:
        log(f'Rotation: {len(backups)} backup(s) present — '
            f'no deletion needed (limit: {MAX_BACKUPS})')
        return

    to_delete = backups[:excess]
    for old_file in to_delete:
        try:
            os.remove(old_file)
            log(f'Rotation: deleted old backup {os.path.basename(old_file)}')
        except OSError as exc:
            log(f'WARNING: Could not delete {old_file}: {exc}')

    remaining = len(backups) - len(to_delete)
    log(f'Rotation complete: {remaining} backup(s) retained')


# -------------------------------------------------------------
# Step 3 — Upload to Google Drive via rclone
# -------------------------------------------------------------

def upload_to_gdrive(backup_path: str):
    """
    Upload the given backup file to Google Drive using rclone.

    rclone must be installed and a remote named 'gdrive' must be
    configured (see README.md for setup instructions).

    If rclone is not found or returns a non-zero exit code, the
    error is logged but this function does NOT raise an exception.
    Local backup integrity is never compromised by upload failures.
    """
    log(f'rclone: uploading {os.path.basename(backup_path)} '
        f'to {RCLONE_DEST} …')

    try:
        result = subprocess.run(
            ['rclone', 'copy', backup_path, RCLONE_DEST],
            capture_output=True,
            text=True,
            timeout=120          # 2-minute timeout for slow Pi upload
        )

        if result.returncode == 0:
            log(f'rclone: upload succeeded')
            if result.stdout.strip():
                log(f'rclone stdout: {result.stdout.strip()}')
        else:
            log(f'ERROR: rclone exited with code {result.returncode}')
            if result.stderr.strip():
                log(f'rclone stderr: {result.stderr.strip()}')
            if result.stdout.strip():
                log(f'rclone stdout: {result.stdout.strip()}')

    except FileNotFoundError:
        log('WARNING: rclone is not installed or not in PATH. '
            'Skipping cloud upload. '
            'Install with: sudo apt install rclone')

    except subprocess.TimeoutExpired:
        log('WARNING: rclone upload timed out after 120 seconds. '
            'Local backup is still intact.')

    except OSError as exc:
        log(f'WARNING: Could not run rclone: {exc}')


# -------------------------------------------------------------
# Main entry point
# -------------------------------------------------------------

def main():
    log('=' * 60)
    log('Marginalia backup started')
    log('=' * 60)

    # Step 1 — local backup (must succeed before anything else)
    backup_path = create_local_backup()
    if backup_path is None:
        log('Backup aborted: no source database.')
        sys.exit(1)

    # Step 2 — rotate old local backups
    rotate_backups()

    # Step 3 — cloud upload (failure is non-fatal)
    upload_to_gdrive(backup_path)

    log('Backup run complete')
    log('=' * 60)


if __name__ == '__main__':
    main()

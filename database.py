"""SQLite persistence, email thread/job deduplication, and application status state machine."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from parser import (
    classify_status,
    extract_company_name,
    extract_job_id,
    extract_role_title,
    extract_sender_email,
    is_job_relevant,
    is_noise,
    make_snippet,
    normalize_company_key,
    normalize_role_key,
    parse_email,
)

DEFAULT_DB_PATH = Path("job_tracker.db")

STATUS_RANK: dict[str, int] = {
    "UNDETERMINED": 1,
    "PENDING": 2,
    "ACTIVE": 4,
    "REJECTED": 5,
    "ACCEPTED": 6,
}

VALID_STATUSES = tuple(STATUS_RANK.keys())
RESPONSE_STATUSES = ("ACCEPTED", "ACTIVE", "REJECTED")
LINK_WINDOW_DAYS = 90


def get_connection(db_path: str | Path = DEFAULT_DB_PATH) -> sqlite3.Connection:
    """Open a SQLite connection with Row factory enabled."""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(
    conn: sqlite3.Connection, table: str, column: str, definition: str
) -> None:
    cols = {
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db(db_path: str | Path = DEFAULT_DB_PATH) -> None:
    """Create and migrate SQLite tables for applications, emails, sync_state, and filtering."""
    with get_connection(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company_name TEXT,
                role_title TEXT,
                job_id TEXT DEFAULT '',
                raw_company_name TEXT DEFAULT '',
                raw_role_title TEXT DEFAULT '',
                raw_job_id TEXT DEFAULT '',
                status TEXT,
                applied_date TEXT,
                last_updated TEXT,
                email_count INTEGER,
                manual_override INTEGER DEFAULT 0,
                manual_company INTEGER DEFAULT 0,
                manual_role INTEGER DEFAULT 0,
                manual_job_id INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS emails (
                message_id TEXT PRIMARY KEY,
                in_reply_to TEXT,
                references_header TEXT,
                sender TEXT,
                subject TEXT,
                snippet TEXT,
                body TEXT DEFAULT '',
                job_id TEXT DEFAULT '',
                received_at TEXT,
                classified_status TEXT,
                application_id INTEGER,
                FOREIGN KEY (application_id) REFERENCES applications(id)
            );

            CREATE TABLE IF NOT EXISTS sync_state (
                key TEXT PRIMARY KEY,
                value TEXT
            );

            CREATE TABLE IF NOT EXISTS ignored_emails (
                message_id TEXT PRIMARY KEY,
                ignored_at TEXT
            );

            CREATE TABLE IF NOT EXISTS discarded_threads (
                message_id TEXT PRIMARY KEY,
                discarded_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_emails_application_id
                ON emails(application_id);
            CREATE INDEX IF NOT EXISTS idx_applications_company
                ON applications(company_name);
            """
        )
        _ensure_column(conn, "applications", "job_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "applications", "raw_company_name", "TEXT DEFAULT ''")
        _ensure_column(conn, "applications", "raw_role_title", "TEXT DEFAULT ''")
        _ensure_column(conn, "applications", "raw_job_id", "TEXT DEFAULT ''")
        _ensure_column(conn, "applications", "manual_override", "INTEGER DEFAULT 0")
        _ensure_column(conn, "applications", "manual_company", "INTEGER DEFAULT 0")
        _ensure_column(conn, "applications", "manual_role", "INTEGER DEFAULT 0")
        _ensure_column(conn, "applications", "manual_job_id", "INTEGER DEFAULT 0")
        _ensure_column(conn, "emails", "body", "TEXT DEFAULT ''")
        _ensure_column(conn, "emails", "job_id", "TEXT DEFAULT ''")

        conn.execute(
            """
            UPDATE applications
            SET raw_company_name = COALESCE(NULLIF(raw_company_name, ''), company_name),
                raw_role_title = COALESCE(NULLIF(raw_role_title, ''), role_title),
                raw_job_id = COALESCE(NULLIF(raw_job_id, ''), job_id)
            WHERE raw_company_name = '' OR raw_company_name IS NULL
            """
        )
        conn.commit()


def get_sync_state(key: str, db_path: str | Path = DEFAULT_DB_PATH) -> str | None:
    """Read a value from the sync_state table."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT value FROM sync_state WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None


def set_sync_state(key: str, value: str, db_path: str | Path = DEFAULT_DB_PATH) -> None:
    """Insert or update a value in the sync_state table."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        conn.execute(
            """
            INSERT INTO sync_state (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )
        conn.commit()


def normalize_status(status: str) -> str:
    """Normalize and validate an application status string."""
    cleaned = (status or "").strip().upper()
    if cleaned == "WAITLIST":
        return "UNDETERMINED"
    if cleaned not in STATUS_RANK:
        raise ValueError(f"Invalid status '{status}'. Expected one of {VALID_STATUSES}.")
    return cleaned


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text[:19] if len(fmt) > 8 else text[:10], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _extract_message_ids(header_value: str | None) -> list[str]:
    if not header_value:
        return []
    bracketed = re.findall(r"<[^>\s]+>", header_value)
    if bracketed:
        return bracketed
    return [tok.strip() for tok in header_value.split() if tok.strip()]


def _should_transition(current_status: str, incoming_status: str) -> bool:
    current = STATUS_RANK.get(current_status, 0)
    incoming = STATUS_RANK.get(incoming_status, 0)
    return incoming > current


def _is_in_discarded_thread(
    conn: sqlite3.Connection, in_reply_to: str | None, references_header: str | None
) -> bool:
    candidate_ids = [
        *_extract_message_ids(in_reply_to),
        *_extract_message_ids(references_header),
    ]
    for ref_id in candidate_ids:
        row = conn.execute(
            "SELECT 1 FROM discarded_threads WHERE message_id = ?", (ref_id,)
        ).fetchone()
        if row is not None:
            return True
    return False


def _mark_discarded_thread(conn: sqlite3.Connection, message_id: str) -> None:
    if not message_id:
        return
    conn.execute(
        """
        INSERT OR IGNORE INTO discarded_threads (message_id, discarded_at)
        VALUES (?, ?)
        """,
        (message_id, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
    )


def _find_thread_application(
    conn: sqlite3.Connection, in_reply_to: str | None, references_header: str | None
) -> int | None:
    candidate_ids: list[str] = []
    if in_reply_to:
        candidate_ids.extend(_extract_message_ids(in_reply_to))
    if references_header:
        candidate_ids.extend(reversed(_extract_message_ids(references_header)))

    for ref_id in candidate_ids:
        row = conn.execute(
            "SELECT application_id FROM emails WHERE message_id = ?", (ref_id,)
        ).fetchone()
        if row and row["application_id"] is not None:
            return int(row["application_id"])
    return None


def _applications_match(
    company_a: str,
    role_a: str,
    job_id_a: str,
    date_a: str | None,
    company_b: str,
    role_b: str,
    job_id_b: str,
    date_b: str | None,
) -> bool:
    """Determine if two records refer to the same job at the same company."""
    norm_co_a = normalize_company_key(company_a)
    norm_co_b = normalize_company_key(company_b)
    if (
        not norm_co_a
        or not norm_co_b
        or norm_co_a == "unknown company"
        or norm_co_b == "unknown company"
        or norm_co_a != norm_co_b
    ):
        return False

    id_a = (job_id_a or "").strip().upper()
    id_b = (job_id_b or "").strip().upper()

    if id_a and id_b:
        return id_a == id_b

    norm_role_a = normalize_role_key(role_a)
    norm_role_b = normalize_role_key(role_b)
    if norm_role_a and norm_role_b:
        return norm_role_a == norm_role_b

    dt_a = _parse_datetime(date_a)
    dt_b = _parse_datetime(date_b)
    if dt_a is None or dt_b is None:
        return True
    return abs((dt_a.date() - dt_b.date()).days) <= LINK_WINDOW_DAYS


def _app_raw_identity(row: sqlite3.Row | dict[str, Any]) -> tuple[str, str, str]:
    raw_co = (row["raw_company_name"] or "").strip() or (row["company_name"] or "")
    raw_role = (row["raw_role_title"] or "").strip() or (row["role_title"] or "")
    raw_id = (row["raw_job_id"] or "").strip() or (row["job_id"] or "")
    return raw_co, raw_role, raw_id


def _find_matching_application(
    conn: sqlite3.Connection,
    company_name: str,
    role_title: str,
    job_id: str,
    received_at: str,
) -> int | None:
    norm_company = normalize_company_key(company_name)
    if not norm_company or norm_company == "unknown company":
        return None

    rows = conn.execute(
        """
        SELECT id, company_name, role_title, job_id,
               raw_company_name, raw_role_title, raw_job_id,
               applied_date, last_updated
        FROM applications
        ORDER BY last_updated DESC, id DESC
        """
    ).fetchall()

    # Pass 1: Exact company + job_id match (using immutable raw identity)
    clean_job_id = (job_id or "").strip().upper()
    if clean_job_id:
        for row in rows:
            raw_co, _, raw_id = _app_raw_identity(row)
            if (
                normalize_company_key(raw_co) == norm_company
                and raw_id.upper() == clean_job_id
            ):
                return int(row["id"])

    # Pass 2: Exact company + role_title match (without conflicting job_ids)
    norm_role = normalize_role_key(role_title)
    if norm_role:
        for row in rows:
            raw_co, raw_role, raw_id = _app_raw_identity(row)
            if normalize_company_key(raw_co) != norm_company:
                continue
            if clean_job_id and raw_id and clean_job_id != raw_id.upper():
                continue
            if normalize_role_key(raw_role) == norm_role:
                return int(row["id"])

    # Pass 3: Fallback when one side has Unknown Role (within 90-day window)
    for row in rows:
        raw_co, raw_role, raw_id = _app_raw_identity(row)
        if _applications_match(
            raw_co,
            raw_role,
            raw_id,
            row["last_updated"] or row["applied_date"],
            company_name,
            role_title,
            clean_job_id,
            received_at,
        ):
            return int(row["id"])

    return None


def _insert_or_link_email(conn: sqlite3.Connection, record: dict[str, Any]) -> bool:
    message_id = (record.get("message_id") or "").strip()
    if not message_id:
        raise ValueError("Email record must include a non-empty message_id.")

    if conn.execute(
        "SELECT 1 FROM ignored_emails WHERE message_id = ?", (message_id,)
    ).fetchone() is not None:
        return False

    if conn.execute(
        "SELECT 1 FROM discarded_threads WHERE message_id = ?", (message_id,)
    ).fetchone() is not None:
        return False

    existing_email = conn.execute(
        "SELECT body FROM emails WHERE message_id = ?", (message_id,)
    ).fetchone()
    if existing_email is not None:
        incoming_body = (record.get("body") or "").strip()
        if not (existing_email["body"] or "").strip() and incoming_body:
            conn.execute(
                "UPDATE emails SET body = ? WHERE message_id = ?",
                (incoming_body, message_id),
            )
        return False

    in_reply_to = (record.get("in_reply_to") or "").strip()
    references_header = (record.get("references_header") or "").strip()
    sender = (record.get("sender") or "").strip()
    subject = (record.get("subject") or "").strip()
    snippet = (record.get("snippet") or "").strip()
    body = (record.get("body") or "").strip()
    job_id = (record.get("job_id") or "").strip().upper()
    received_at = (
        record.get("received_at") or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ).strip()
    classified_status = normalize_status(record.get("classified_status", "UNDETERMINED"))
    company_name = (
        (record.get("company_name") or "Unknown Company").strip() or "Unknown Company"
    )
    role_title = (record.get("role_title") or "Unknown Role").strip() or "Unknown Role"

    app_id = _find_thread_application(conn, in_reply_to, references_header)
    if app_id is None:
        app_id = _find_matching_application(
            conn, company_name, role_title, job_id, received_at
        )

    if app_id is None:
        cursor = conn.execute(
            """
            INSERT INTO applications (
                company_name, role_title, job_id,
                raw_company_name, raw_role_title, raw_job_id,
                status, applied_date, last_updated, email_count,
                manual_override, manual_company, manual_role, manual_job_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, 0, 0, 0)
            """,
            (
                company_name,
                role_title,
                job_id,
                company_name,
                role_title,
                job_id,
                classified_status,
                received_at,
                received_at,
            ),
        )
        app_id = int(cursor.lastrowid)
    else:
        app_row = conn.execute(
            "SELECT * FROM applications WHERE id = ?", (app_id,)
        ).fetchone()
        current_status = normalize_status(app_row["status"])
        manual_status = int(app_row["manual_override"] or 0)
        manual_company = int(app_row["manual_company"] or 0)
        manual_role = int(app_row["manual_role"] or 0)
        manual_job_id = int(app_row["manual_job_id"] or 0)

        if manual_status:
            new_status = current_status
        else:
            new_status = (
                classified_status
                if _should_transition(current_status, classified_status)
                else current_status
            )

        raw_co, raw_role, raw_id = _app_raw_identity(app_row)
        new_raw_company = (
            company_name
            if normalize_company_key(raw_co) == "unknown company"
            and normalize_company_key(company_name) != "unknown company"
            else raw_co
        )
        new_raw_role = (
            role_title
            if raw_role.strip().lower() == "unknown role"
            and role_title.lower() != "unknown role"
            else raw_role
        )
        new_raw_id = raw_id.upper() or job_id

        new_company = (
            app_row["company_name"]
            if manual_company
            else (
                company_name
                if normalize_company_key(app_row["company_name"]) == "unknown company"
                and normalize_company_key(company_name) != "unknown company"
                else app_row["company_name"]
            )
        )
        new_role = (
            app_row["role_title"]
            if manual_role
            else (
                role_title
                if (app_row["role_title"] or "").strip().lower() == "unknown role"
                and role_title.lower() != "unknown role"
                else app_row["role_title"]
            )
        )
        new_job_id = (
            app_row["job_id"]
            if manual_job_id
            else ((app_row["job_id"] or "").strip().upper() or job_id)
        )

        email_dt = _parse_datetime(received_at)
        applied_dt = _parse_datetime(app_row["applied_date"])
        updated_dt = _parse_datetime(app_row["last_updated"])

        new_applied = app_row["applied_date"]
        if email_dt and (applied_dt is None or email_dt < applied_dt):
            new_applied = received_at

        new_updated = app_row["last_updated"]
        if email_dt and (updated_dt is None or email_dt > updated_dt):
            new_updated = received_at

        conn.execute(
            """
            UPDATE applications
            SET company_name = ?,
                role_title = ?,
                job_id = ?,
                raw_company_name = ?,
                raw_role_title = ?,
                raw_job_id = ?,
                status = ?,
                applied_date = ?,
                last_updated = ?,
                email_count = COALESCE(email_count, 0) + 1
            WHERE id = ?
            """,
            (
                new_company,
                new_role,
                new_job_id,
                new_raw_company,
                new_raw_role,
                new_raw_id,
                new_status,
                new_applied,
                new_updated,
                app_id,
            ),
        )

    conn.execute(
        """
        INSERT INTO emails (
            message_id, in_reply_to, references_header, sender, subject,
            snippet, body, job_id, received_at, classified_status, application_id
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            message_id,
            in_reply_to,
            references_header,
            sender,
            subject,
            snippet,
            body,
            job_id,
            received_at,
            classified_status,
            app_id,
        ),
    )
    return True


def ingest_raw_emails(
    raw_emails: list[dict[str, Any]],
    user_email: str = "",
    db_path: str | Path = DEFAULT_DB_PATH,
) -> dict[str, int]:
    """Filter, track user-initiated threads, classify, and persist raw IMAP emails chronologically."""
    init_db(db_path)
    if not raw_emails:
        return {"fetched": 0, "relevant": 0, "new_emails": 0}

    sorted_raw = sorted(
        raw_emails,
        key=lambda item: _parse_datetime(item.get("received_at")) or datetime.min,
    )
    normalized_user = (user_email or "").strip().lower()
    relevant_count = 0
    inserted_count = 0

    with get_connection(db_path) as conn:
        for raw_email in sorted_raw:
            msg_id = (raw_email.get("message_id") or "").strip()
            in_reply_to = (raw_email.get("in_reply_to") or "").strip()
            references_header = (raw_email.get("references_header") or "").strip()
            sender = raw_email.get("sender", "") or ""
            subject = raw_email.get("subject", "") or ""
            body = raw_email.get("body", "") or ""

            if not msg_id:
                continue

            existing_row = conn.execute(
                "SELECT body FROM emails WHERE message_id = ?", (msg_id,)
            ).fetchone()
            if existing_row is not None:
                if not (existing_row["body"] or "").strip() and body.strip():
                    conn.execute(
                        "UPDATE emails SET body = ? WHERE message_id = ?",
                        (body.strip(), msg_id),
                    )
                relevant_count += 1
                continue

            # Discard replies in threads that originated from the user
            if _is_in_discarded_thread(conn, in_reply_to, references_header):
                _mark_discarded_thread(conn, msg_id)
                continue

            parent_app_id = _find_thread_application(conn, in_reply_to, references_header)
            sender_addr = extract_sender_email(sender)
            is_from_user = bool(normalized_user and sender_addr == normalized_user)

            # If user initiated this chain (not replying to a tracked external thread), discard & remember ID
            if is_from_user and parent_app_id is None:
                _mark_discarded_thread(conn, msg_id)
                continue

            if parent_app_id is not None:
                # Keep all emails belonging to an already-tracked chain under its header
                if is_noise(subject, body, sender=sender) and not is_from_user:
                    continue
                record = {
                    **raw_email,
                    "classified_status": (
                        "UNDETERMINED" if is_from_user else classify_status(subject, body)
                    ),
                    "company_name": extract_company_name(sender, subject, body),
                    "role_title": extract_role_title(subject, body),
                    "job_id": extract_job_id(subject, body),
                    "snippet": make_snippet(body),
                }
            else:
                parsed = parse_email(raw_email)
                if parsed is None:
                    continue
                record = {**raw_email, **parsed}

            relevant_count += 1
            if _insert_or_link_email(conn, record):
                inserted_count += 1

        conn.commit()

    return {
        "fetched": len(raw_emails),
        "relevant": relevant_count,
        "new_emails": inserted_count,
    }


def process_email(record: dict[str, Any], db_path: str | Path = DEFAULT_DB_PATH) -> bool:
    """Persist a single parsed email record and update/create its linked application."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        inserted = _insert_or_link_email(conn, record)
        conn.commit()
        return inserted


def process_emails(
    records: list[dict[str, Any]], db_path: str | Path = DEFAULT_DB_PATH
) -> int:
    """Persist a batch of parsed emails chronologically and return count of newly stored emails."""
    init_db(db_path)
    if not records:
        return 0

    sorted_records = sorted(
        records,
        key=lambda item: _parse_datetime(item.get("received_at")) or datetime.min,
    )
    inserted_count = 0
    with get_connection(db_path) as conn:
        for record in sorted_records:
            if _insert_or_link_email(conn, record):
                inserted_count += 1
        conn.commit()
    return inserted_count


def update_application_fields(
    app_id: int,
    company_name: str | None = None,
    role_title: str | None = None,
    job_id: str | None = None,
    status: str | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> bool:
    """Persist manual UI edits to Company, Role, Job ID, and/or Status with sticky override flags."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM applications WHERE id = ?", (int(app_id),)
        ).fetchone()
        if row is None:
            return False

        new_company = row["company_name"]
        manual_company = int(row["manual_company"] or 0)
        if company_name is not None:
            cleaned_co = company_name.strip() or "Unknown Company"
            if cleaned_co != (row["company_name"] or ""):
                new_company = cleaned_co
                manual_company = 1

        new_role = row["role_title"]
        manual_role = int(row["manual_role"] or 0)
        if role_title is not None:
            cleaned_role = role_title.strip() or "Unknown Role"
            if cleaned_role != (row["role_title"] or ""):
                new_role = cleaned_role
                manual_role = 1

        new_job_id = row["job_id"] or ""
        manual_job_id = int(row["manual_job_id"] or 0)
        if job_id is not None:
            cleaned_id = job_id.strip().upper()
            if cleaned_id != (row["job_id"] or "").strip().upper():
                new_job_id = cleaned_id
                manual_job_id = 1

        new_status = normalize_status(row["status"])
        manual_override = int(row["manual_override"] or 0)
        if status is not None:
            normalized_st = normalize_status(status)
            if normalized_st != new_status:
                new_status = normalized_st
                manual_override = 1

        conn.execute(
            """
            UPDATE applications
            SET company_name = ?,
                role_title = ?,
                job_id = ?,
                status = ?,
                manual_company = ?,
                manual_role = ?,
                manual_job_id = ?,
                manual_override = ?
            WHERE id = ?
            """,
            (
                new_company,
                new_role,
                new_job_id,
                new_status,
                manual_company,
                manual_role,
                manual_job_id,
                manual_override,
                int(app_id),
            ),
        )
        conn.commit()
        return True


def update_application_status(
    app_id: int, new_status: str, db_path: str | Path = DEFAULT_DB_PATH
) -> bool:
    """Manually override an application's status in SQLite and mark manual_override=1."""
    return update_application_fields(app_id, status=new_status, db_path=db_path)


def ignore_and_delete_application(
    app_id: int, db_path: str | Path = DEFAULT_DB_PATH
) -> bool:
    """Delete an application and permanently ignore its linked email message_ids."""
    init_db(db_path)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_connection(db_path) as conn:
        email_rows = conn.execute(
            "SELECT message_id FROM emails WHERE application_id = ?", (int(app_id),)
        ).fetchall()
        for row in email_rows:
            conn.execute(
                """
                INSERT OR IGNORE INTO ignored_emails (message_id, ignored_at)
                VALUES (?, ?)
                """,
                (row["message_id"], now_str),
            )
        conn.execute("DELETE FROM emails WHERE application_id = ?", (int(app_id),))
        cursor = conn.execute("DELETE FROM applications WHERE id = ?", (int(app_id),))
        conn.commit()
        return cursor.rowcount > 0


def _recompute_application_rollups(conn: sqlite3.Connection, app_id: int) -> None:
    app_row = conn.execute(
        "SELECT * FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if app_row is None:
        return

    email_rows = conn.execute(
        """
        SELECT sender, subject, snippet, body, job_id, received_at, classified_status
        FROM emails
        WHERE application_id = ?
        ORDER BY received_at ASC, rowid ASC
        """,
        (app_id,),
    ).fetchall()

    if not email_rows:
        return

    applied_date = email_rows[0]["received_at"]
    last_updated = email_rows[-1]["received_at"]
    email_count = len(email_rows)

    raw_co, raw_role, raw_id = _app_raw_identity(app_row)
    best_raw_id = raw_id.upper()
    best_status = "UNDETERMINED"
    for mail in email_rows:
        if not best_raw_id and mail["job_id"]:
            best_raw_id = mail["job_id"].strip().upper()
        mail_status = normalize_status(mail["classified_status"])
        if _should_transition(best_status, mail_status):
            best_status = mail_status

    final_status = (
        normalize_status(app_row["status"])
        if int(app_row["manual_override"] or 0)
        else best_status
    )
    final_job_id = (
        app_row["job_id"]
        if int(app_row["manual_job_id"] or 0)
        else ((app_row["job_id"] or "").strip().upper() or best_raw_id)
    )

    conn.execute(
        """
        UPDATE applications
        SET job_id = ?,
            raw_company_name = ?,
            raw_role_title = ?,
            raw_job_id = ?,
            status = ?,
            applied_date = ?,
            last_updated = ?,
            email_count = ?
        WHERE id = ?
        """,
        (
            final_job_id,
            raw_co,
            raw_role,
            best_raw_id,
            final_status,
            applied_date,
            last_updated,
            email_count,
            app_id,
        ),
    )


def prune_emails_before_date(
    start_date: str, db_path: str | Path = DEFAULT_DB_PATH
) -> dict[str, int]:
    """Remove stored emails dated before start_date and recompute/delete affected applications."""
    init_db(db_path)
    cutoff_dt = _parse_datetime(start_date.strip()[:10])
    if cutoff_dt is None:
        raise ValueError(f"Invalid start_date '{start_date}'. Expected YYYY-MM-DD.")
    cutoff_date = cutoff_dt.date()

    removed_emails = 0
    removed_apps = 0
    affected_app_ids: set[int] = set()

    with get_connection(db_path) as conn:
        rows = conn.execute(
            "SELECT message_id, received_at, application_id FROM emails"
        ).fetchall()
        for row in rows:
            email_dt = _parse_datetime(row["received_at"])
            if email_dt is not None and email_dt.date() < cutoff_date:
                conn.execute(
                    "DELETE FROM emails WHERE message_id = ?", (row["message_id"],)
                )
                removed_emails += 1
                if row["application_id"] is not None:
                    affected_app_ids.add(int(row["application_id"]))

        for app_id in affected_app_ids:
            remaining = conn.execute(
                "SELECT COUNT(*) AS cnt FROM emails WHERE application_id = ?",
                (app_id,),
            ).fetchone()["cnt"]
            if remaining == 0:
                conn.execute("DELETE FROM applications WHERE id = ?", (app_id,))
                removed_apps += 1
            else:
                _recompute_application_rollups(conn, app_id)

        conn.commit()

    return {"removed_emails": removed_emails, "removed_apps": removed_apps}


def clean_and_dedupe_database(
    db_path: str | Path = DEFAULT_DB_PATH,
    user_email: str = "",
) -> dict[str, int]:
    """Re-filter stored emails, drop user-originated chains, and merge duplicate jobs."""
    init_db(db_path)
    removed_emails = 0
    removed_apps = 0
    merged_apps = 0
    normalized_user = (user_email or "").strip().lower()

    with get_connection(db_path) as conn:
        # 0. Drop non-overridden applications whose earliest email originated from user_email
        if normalized_user:
            all_apps = conn.execute(
                """
                SELECT id, COALESCE(manual_override, 0) AS manual_override,
                       COALESCE(manual_company, 0) AS manual_company,
                       COALESCE(manual_role, 0) AS manual_role
                FROM applications
                """
            ).fetchall()
            for app in all_apps:
                if app["manual_override"] or app["manual_company"] or app["manual_role"]:
                    continue
                first_mail = conn.execute(
                    """
                    SELECT message_id, sender
                    FROM emails
                    WHERE application_id = ?
                    ORDER BY received_at ASC, rowid ASC
                    LIMIT 1
                    """,
                    (app["id"],),
                ).fetchone()
                if first_mail and extract_sender_email(first_mail["sender"]) == normalized_user:
                    chain_mails = conn.execute(
                        "SELECT message_id FROM emails WHERE application_id = ?",
                        (app["id"],),
                    ).fetchall()
                    for cm in chain_mails:
                        _mark_discarded_thread(conn, cm["message_id"])
                    removed_emails += len(chain_mails)
                    conn.execute("DELETE FROM emails WHERE application_id = ?", (app["id"],))
                    conn.execute("DELETE FROM applications WHERE id = ?", (app["id"],))
                    removed_apps += 1

        # 1. Re-evaluate stored emails (preserving applications with manual_override=1)
        rows = conn.execute(
            """
            SELECT
                e.message_id,
                e.sender,
                e.subject,
                e.snippet,
                e.body,
                e.job_id,
                e.classified_status,
                e.application_id,
                COALESCE(a.manual_override, 0) AS manual_override
            FROM emails e
            LEFT JOIN applications a ON e.application_id = a.id
            """
        ).fetchall()

        for row in rows:
            sender = row["sender"] or ""
            subject = row["subject"] or ""
            body = row["body"] or ""
            snippet = row["snippet"] or ""
            text_for_noise = body or snippet
            is_from_user = bool(
                normalized_user and extract_sender_email(sender) == normalized_user
            )

            if int(row["manual_override"]) == 0 and not is_from_user:
                if is_noise(subject, text_for_noise, sender=sender):
                    conn.execute(
                        "DELETE FROM emails WHERE message_id = ?", (row["message_id"],)
                    )
                    removed_emails += 1
                    continue
                if body and not is_job_relevant(sender, subject, body):
                    # Keep if replying within a multi-email chain; only drop standalone non-job emails
                    sibling_count = conn.execute(
                        "SELECT COUNT(*) AS cnt FROM emails WHERE application_id = ?",
                        (row["application_id"],),
                    ).fetchone()["cnt"]
                    if sibling_count <= 1:
                        conn.execute(
                            "DELETE FROM emails WHERE message_id = ?", (row["message_id"],)
                        )
                        removed_emails += 1
                        continue

            new_status = normalize_status(row["classified_status"])
            if body and not is_from_user:
                new_status = classify_status(subject, body)
            elif new_status in ("UNDETERMINED", "ACTIVE") and not is_from_user:
                snippet_status = classify_status(subject, snippet)
                if snippet_status in ("ACCEPTED", "REJECTED"):
                    new_status = snippet_status

            new_job_id = (row["job_id"] or "").strip().upper() or extract_job_id(
                subject, text_for_noise
            )
            conn.execute(
                """
                UPDATE emails
                SET classified_status = ?, job_id = ?
                WHERE message_id = ?
                """,
                (new_status, new_job_id, row["message_id"]),
            )

        # 2. Remove orphaned applications (with no emails left and not manually overridden)
        orphan_rows = conn.execute(
            """
            SELECT a.id
            FROM applications a
            LEFT JOIN emails e ON e.application_id = a.id
            WHERE e.message_id IS NULL AND COALESCE(a.manual_override, 0) = 0
            """
        ).fetchall()
        for orphan in orphan_rows:
            conn.execute("DELETE FROM applications WHERE id = ?", (orphan["id"],))
            removed_apps += 1

        # 3. Recompute rollups on remaining applications before merging
        remaining_ids = [
            int(r["id"])
            for r in conn.execute(
                "SELECT id FROM applications ORDER BY manual_override DESC, applied_date ASC, id ASC"
            ).fetchall()
        ]
        for app_id in remaining_ids:
            _recompute_application_rollups(conn, app_id)

        # 4. Merge duplicate applications using raw immutable identity (preserving manual edits)
        apps = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM applications ORDER BY manual_override DESC, applied_date ASC, id ASC"
            ).fetchall()
        ]
        survivors: list[dict[str, Any]] = []
        for app in apps:
            app_co, app_role, app_id_raw = _app_raw_identity(app)
            matched_survivor: dict[str, Any] | None = None
            for surv in survivors:
                surv_co, surv_role, surv_id_raw = _app_raw_identity(surv)
                if _applications_match(
                    surv_co,
                    surv_role,
                    surv_id_raw,
                    surv["last_updated"] or surv["applied_date"],
                    app_co,
                    app_role,
                    app_id_raw,
                    app["applied_date"],
                ):
                    matched_survivor = surv
                    break

            if matched_survivor is None:
                survivors.append(app)
            else:
                surv_id = int(matched_survivor["id"])
                dup_id = int(app["id"])
                conn.execute(
                    "UPDATE emails SET application_id = ? WHERE application_id = ?",
                    (surv_id, dup_id),
                )

                surv_co, surv_role, surv_id_raw = _app_raw_identity(matched_survivor)
                if (
                    normalize_company_key(surv_co) == "unknown company"
                    and normalize_company_key(app_co) != "unknown company"
                ):
                    matched_survivor["raw_company_name"] = app_co
                    if not int(matched_survivor.get("manual_company") or 0):
                        matched_survivor["company_name"] = app["company_name"]

                if (
                    surv_role.strip().lower() == "unknown role"
                    and app_role.strip().lower() != "unknown role"
                ):
                    matched_survivor["raw_role_title"] = app_role
                    if not int(matched_survivor.get("manual_role") or 0):
                        matched_survivor["role_title"] = app["role_title"]

                if not surv_id_raw and app_id_raw:
                    matched_survivor["raw_job_id"] = app_id_raw
                    if not int(matched_survivor.get("manual_job_id") or 0):
                        matched_survivor["job_id"] = app["job_id"]

                conn.execute(
                    """
                    UPDATE applications
                    SET company_name = ?, role_title = ?, job_id = ?,
                        raw_company_name = ?, raw_role_title = ?, raw_job_id = ?
                    WHERE id = ?
                    """,
                    (
                        matched_survivor["company_name"],
                        matched_survivor["role_title"],
                        matched_survivor.get("job_id") or "",
                        matched_survivor.get("raw_company_name") or matched_survivor["company_name"],
                        matched_survivor.get("raw_role_title") or matched_survivor["role_title"],
                        matched_survivor.get("raw_job_id") or "",
                        surv_id,
                    ),
                )
                conn.execute("DELETE FROM applications WHERE id = ?", (dup_id,))
                _recompute_application_rollups(conn, surv_id)
                merged_apps += 1

        conn.commit()

    return {
        "removed_emails": removed_emails,
        "removed_apps": removed_apps,
        "merged_apps": merged_apps,
    }


def count_emails_missing_body(db_path: str | Path = DEFAULT_DB_PATH) -> int:
    """Return number of stored emails that were synced without full body text."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM emails WHERE body IS NULL OR TRIM(body) = ''"
        ).fetchone()
        return int(row["cnt"]) if row else 0


def get_all_applications(db_path: str | Path = DEFAULT_DB_PATH) -> list[dict[str, Any]]:
    """Return all tracked applications along with their latest email subject."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                a.id,
                a.company_name,
                a.role_title,
                a.job_id,
                a.status,
                a.applied_date,
                a.last_updated,
                a.email_count,
                COALESCE(a.manual_override, 0) AS manual_override,
                COALESCE(a.manual_company, 0) AS manual_company,
                COALESCE(a.manual_role, 0) AS manual_role,
                COALESCE(a.manual_job_id, 0) AS manual_job_id,
                (
                    SELECT e.subject
                    FROM emails e
                    WHERE e.application_id = a.id
                    ORDER BY e.received_at DESC, e.rowid DESC
                    LIMIT 1
                ) AS latest_subject
            FROM applications a
            ORDER BY a.last_updated DESC, a.id DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]


def get_emails_for_application(
    app_id: int, db_path: str | Path = DEFAULT_DB_PATH
) -> list[dict[str, Any]]:
    """Return all emails linked to a given application ordered chronologically."""
    init_db(db_path)
    with get_connection(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                message_id,
                in_reply_to,
                references_header,
                sender,
                subject,
                snippet,
                body,
                job_id,
                received_at,
                classified_status,
                application_id
            FROM emails
            WHERE application_id = ?
            ORDER BY received_at ASC, rowid ASC
            """,
            (int(app_id),),
        ).fetchall()
        return [dict(row) for row in rows]


def get_dashboard_metrics(db_path: str | Path = DEFAULT_DB_PATH) -> dict[str, Any]:
    """Compute top-level KPIs, rates, and average days to first non-PENDING response."""
    init_db(db_path)
    counts = {status: 0 for status in VALID_STATUSES}

    with get_connection(db_path) as conn:
        app_rows = conn.execute(
            "SELECT id, status, applied_date, last_updated FROM applications"
        ).fetchall()

        for row in app_rows:
            status = normalize_status(row["status"])
            if status in counts:
                counts[status] += 1

        response_rows = conn.execute(
            """
            SELECT
                application_id,
                MIN(received_at) AS first_response_at
            FROM emails
            WHERE classified_status IN ('ACCEPTED', 'ACTIVE', 'REJECTED')
            GROUP BY application_id
            """
        ).fetchall()

    first_response_map = {
        int(row["application_id"]): row["first_response_at"] for row in response_rows
    }

    response_days: list[int] = []
    for row in app_rows:
        app_id = int(row["id"])
        applied_dt = _parse_datetime(row["applied_date"])
        if applied_dt is None:
            continue

        resp_str = first_response_map.get(app_id)
        if resp_str is None and normalize_status(row["status"]) in RESPONSE_STATUSES:
            resp_str = row["last_updated"]

        if resp_str is None:
            continue

        resp_dt = _parse_datetime(resp_str)
        if resp_dt is None:
            continue

        delta_days = max(0, (resp_dt.date() - applied_dt.date()).days)
        response_days.append(delta_days)

    total = len(app_rows)
    responded = counts["ACCEPTED"] + counts["ACTIVE"] + counts["REJECTED"]
    response_rate = (responded / total * 100.0) if total > 0 else 0.0
    active_rate = (counts["ACTIVE"] / total * 100.0) if total > 0 else 0.0
    accepted_rate = (counts["ACCEPTED"] / total * 100.0) if total > 0 else 0.0
    avg_days = (
        sum(response_days) / len(response_days) if response_days else None
    )

    return {
        "total": total,
        "accepted": counts["ACCEPTED"],
        "active": counts["ACTIVE"],
        "pending": counts["PENDING"],
        "rejected": counts["REJECTED"],
        "undetermined": counts["UNDETERMINED"],
        "response_rate": response_rate,
        "active_rate": active_rate,
        "accepted_rate": accepted_rate,
        "avg_days_to_response": avg_days,
    }

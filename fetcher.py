"""Gmail IMAP connection, incremental UID fetching, and MIME message decoding."""

from __future__ import annotations

import email
import hashlib
import html
import imaplib
import re
from datetime import datetime
from email.header import decode_header
from email.message import Message
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from auth import IMAP_HOST, IMAP_PORT, normalize_app_password
from database import (
    DEFAULT_DB_PATH,
    count_emails_missing_body,
    get_sync_state,
    ingest_raw_emails,
    prune_emails_before_date,
    set_sync_state,
)

_IMAP_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

SYNC_KEY_HIGHEST_UID = "highest_uid"
SYNC_KEY_START_DATE = "last_start_date"
FETCH_BATCH_SIZE = 50


def format_imap_since_date(start_date: str) -> str:
    """Format YYYY-MM-DD as IMAP SINCE date DD-Mon-YYYY (locale-independent)."""
    dt = datetime.strptime(start_date.strip()[:10], "%Y-%m-%d")
    month = _IMAP_MONTHS[dt.month - 1]
    return f"{dt.day:02d}-{month}-{dt.year}"


def decode_mime_header(value: str | None) -> str:
    """Decode an RFC 2047 encoded email header safely into a Unicode string."""
    if not value:
        return ""
    parts: list[str] = []
    for chunk, charset in decode_header(value):
        if isinstance(chunk, bytes):
            enc = charset or "utf-8"
            try:
                parts.append(chunk.decode(enc, errors="replace"))
            except LookupError:
                parts.append(chunk.decode("utf-8", errors="replace"))
        else:
            parts.append(chunk)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def strip_html(html_text: str) -> str:
    """Strip HTML tags and unescape HTML entities using stdlib regex + html.unescape."""
    if not html_text:
        return ""
    cleaned = re.sub(
        r"<(script|style)\b[^>]*>.*?</\1>",
        " ",
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = re.sub(r"<(?:br|/?p|/?div|/?tr|/?li|/?h[1-6])\b[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", " ", cleaned)
    cleaned = html.unescape(cleaned)
    cleaned = re.sub(r"[ \t\r\f\v]+", " ", cleaned)
    cleaned = re.sub(r"\n\s*\n+", "\n", cleaned)
    return cleaned.strip()


def _decode_part_payload(part: Message) -> str:
    payload = part.get_payload(decode=True)
    if payload is None:
        raw = part.get_payload()
        return raw if isinstance(raw, str) else ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def extract_body(msg: Message) -> str:
    """Extract email body, preferring text/plain and falling back to stripped text/html."""
    plain_parts: list[str] = []
    html_parts: list[str] = []

    parts = msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.is_multipart():
            continue
        disposition = (part.get("Content-Disposition") or "").lower()
        if "attachment" in disposition:
            continue
        content_type = (part.get_content_type() or "text/plain").lower()
        if content_type == "text/plain":
            text = _decode_part_payload(part).strip()
            if text:
                plain_parts.append(text)
        elif content_type == "text/html":
            text = _decode_part_payload(part).strip()
            if text:
                html_parts.append(text)

    if plain_parts:
        return "\n".join(plain_parts).strip()
    if html_parts:
        return strip_html("\n".join(html_parts))
    return ""


def parse_email_date(date_header: str | None) -> str:
    """Parse an email Date header into 'YYYY-MM-DD HH:MM:SS'."""
    if date_header:
        try:
            dt = parsedate_to_datetime(date_header.strip())
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except (TypeError, ValueError, IndexError, OverflowError):
            pass
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def decode_raw_email(raw_bytes: bytes, uid: int | None = None) -> dict[str, Any]:
    """Decode raw RFC822 message bytes into structured headers and plain-text body."""
    msg = email.message_from_bytes(raw_bytes)
    sender = decode_mime_header(msg.get("From"))
    subject = decode_mime_header(msg.get("Subject"))
    date_raw = msg.get("Date")
    received_at = parse_email_date(date_raw)

    message_id = (msg.get("Message-ID") or "").strip()
    if not message_id:
        digest = hashlib.sha256(
            f"{sender}|{subject}|{received_at}".encode("utf-8", errors="replace")
        ).hexdigest()[:16]
        message_id = f"<missing-{uid or 0}-{digest}@local>"

    in_reply_to = (msg.get("In-Reply-To") or "").strip()
    references_header = (msg.get("References") or "").strip()
    body = extract_body(msg)

    return {
        "uid": uid,
        "message_id": message_id,
        "in_reply_to": in_reply_to,
        "references_header": references_header,
        "sender": sender,
        "subject": subject,
        "received_at": received_at,
        "body": body,
    }


def _select_mailbox(conn: imaplib.IMAP4_SSL) -> str:
    try:
        status, _ = conn.select('"[Gmail]/All Mail"', readonly=True)
        if status == "OK":
            return "[Gmail]/All Mail"
    except imaplib.IMAP4.error:
        pass
    status, _ = conn.select("INBOX", readonly=True)
    if status == "OK":
        return "INBOX"
    raise imaplib.IMAP4.error("Unable to select [Gmail]/All Mail or INBOX.")


def fetch_emails(
    email_addr: str,
    app_password: str,
    start_date: str,
    since_uid: int | None = None,
) -> tuple[list[dict[str, Any]], int | None]:
    """Connect to Gmail IMAP and fetch emails since start_date (and optionally uid > since_uid)."""
    clean_email = email_addr.strip()
    clean_password = normalize_app_password(app_password)
    imap_date = format_imap_since_date(start_date)

    conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=30)
    try:
        conn.login(clean_email, clean_password)
        _select_mailbox(conn)

        status, search_data = conn.uid("search", None, "SINCE", imap_date)
        if status != "OK":
            raise imaplib.IMAP4.error(f"IMAP search failed: {search_data}")

        raw_uid_bytes = search_data[0] if search_data and search_data[0] else b""
        all_uids = [
            int(tok)
            for tok in raw_uid_bytes.decode("ascii", errors="ignore").split()
            if tok.isdigit()
        ]

        if since_uid is not None:
            target_uids = [uid for uid in all_uids if uid > since_uid]
        else:
            target_uids = all_uids

        if not target_uids:
            return [], since_uid

        highest_uid = max(target_uids) if since_uid is None else max(since_uid, max(target_uids))
        fetched: list[dict[str, Any]] = []

        for idx in range(0, len(target_uids), FETCH_BATCH_SIZE):
            batch = target_uids[idx : idx + FETCH_BATCH_SIZE]
            uid_set = ",".join(str(uid) for uid in batch)
            fetch_status, msg_data = conn.uid("fetch", uid_set, "(UID BODY.PEEK[])")
            if fetch_status != "OK" or not msg_data:
                continue

            for item in msg_data:
                if not isinstance(item, tuple) or len(item) < 2:
                    continue
                meta_bytes, raw_msg = item[0], item[1]
                if not isinstance(raw_msg, (bytes, bytearray)):
                    continue
                uid_match = re.search(rb"\bUID\s+(\d+)", meta_bytes or b"")
                uid_val = int(uid_match.group(1)) if uid_match else None
                fetched.append(decode_raw_email(bytes(raw_msg), uid=uid_val))

        return fetched, highest_uid
    finally:
        try:
            conn.logout()
        except Exception:
            pass


def sync_emails(
    email_addr: str,
    app_password: str,
    start_date: str,
    db_path: str | Path = DEFAULT_DB_PATH,
    force_rescan: bool = False,
) -> dict[str, int]:
    """Fetch new emails incrementally, filter/classify them, and persist to SQLite."""
    stored_start_date = get_sync_state(SYNC_KEY_START_DATE, db_path)
    stored_uid_raw = get_sync_state(SYNC_KEY_HIGHEST_UID, db_path)
    stored_uid = int(stored_uid_raw) if stored_uid_raw and stored_uid_raw.isdigit() else None

    # Trigger full rescan if start_date moved earlier, force_rescan=True, or legacy rows lack full body
    missing_bodies = count_emails_missing_body(db_path) > 0
    full_rescan = (
        force_rescan
        or missing_bodies
        or stored_start_date is None
        or start_date < stored_start_date
    )
    since_uid = None if full_rescan else stored_uid

    raw_emails, new_highest_uid = fetch_emails(
        email_addr=email_addr,
        app_password=app_password,
        start_date=start_date,
        since_uid=since_uid,
    )

    stats = ingest_raw_emails(
        raw_emails=raw_emails,
        user_email=email_addr,
        db_path=db_path,
    )
    prune_emails_before_date(start_date, db_path=db_path)

    if new_highest_uid is not None:
        final_uid = max(stored_uid or 0, new_highest_uid)
        set_sync_state(SYNC_KEY_HIGHEST_UID, str(final_uid), db_path)
    set_sync_state(SYNC_KEY_START_DATE, start_date, db_path)

    return stats

"""Local credential validation and .env configuration management."""

from __future__ import annotations

import imaplib
from datetime import date, timedelta
from pathlib import Path

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
DEFAULT_ENV_PATH = Path(".env")
CONFIG_KEYS = ("GMAIL_EMAIL", "GMAIL_APP_PASSWORD", "START_DATE")


def default_start_date() -> str:
    """Return a sensible default start date (90 days ago) in YYYY-MM-DD format."""
    return (date.today() - timedelta(days=90)).isoformat()


def normalize_app_password(app_password: str) -> str:
    """Strip whitespace from a Google App Password (handles spaced 4x4 format)."""
    return "".join(app_password.split())


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and (
        (value.startswith('"') and value.endswith('"'))
        or (value.startswith("'") and value.endswith("'"))
    ):
        return value[1:-1]
    return value


def _format_env_value(value: str) -> str:
    cleaned = value.replace("\r", "").replace("\n", "")
    if any(ch in cleaned for ch in (' ', '"', "'", "#", "=")):
        escaped = cleaned.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return cleaned


def load_config(env_path: str | Path = DEFAULT_ENV_PATH) -> dict[str, str]:
    """Load GMAIL_EMAIL, GMAIL_APP_PASSWORD, and START_DATE from a local .env file."""
    path = Path(env_path)
    config = {
        "GMAIL_EMAIL": "",
        "GMAIL_APP_PASSWORD": "",
        "START_DATE": default_start_date(),
    }
    if not path.exists():
        return config

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key in config:
            parsed = _unquote(value)
            if parsed or key != "START_DATE":
                config[key] = parsed

    return config


def save_config(
    email: str,
    app_password: str,
    start_date: str,
    env_path: str | Path = DEFAULT_ENV_PATH,
) -> None:
    """Persist GMAIL_EMAIL, GMAIL_APP_PASSWORD, and START_DATE to a local .env file."""
    path = Path(env_path)
    existing_lines: list[str] = []
    if path.exists():
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            stripped = raw_line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                key = stripped.partition("=")[0].strip()
                if key in CONFIG_KEYS:
                    continue
            existing_lines.append(raw_line)

    new_entries = [
        f"GMAIL_EMAIL={_format_env_value(email.strip())}",
        f"GMAIL_APP_PASSWORD={_format_env_value(normalize_app_password(app_password))}",
        f"START_DATE={_format_env_value(start_date.strip())}",
    ]
    lines = [*existing_lines, *new_entries]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def validate_credentials(email: str, app_password: str) -> tuple[bool, str]:
    """Test login against imap.gmail.com:993 using IMAP4_SSL."""
    clean_email = email.strip()
    clean_password = normalize_app_password(app_password)

    if not clean_email or "@" not in clean_email:
        return False, "Please enter a valid Gmail address."
    if not clean_password:
        return False, "Please enter your 16-character Google App Password."

    conn: imaplib.IMAP4_SSL | None = None
    try:
        conn = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=15)
        status, _ = conn.login(clean_email, clean_password)
        if status != "OK":
            return False, "Gmail IMAP login failed. Check your email and App Password."
        return True, "Connected to Gmail IMAP successfully."
    except imaplib.IMAP4.error as exc:
        detail = str(exc).strip()
        return (
            False,
            f"Authentication failed ({detail}). Ensure IMAP is enabled and use a 16-character App Password.",
        )
    except (TimeoutError, OSError) as exc:
        return False, f"Network error connecting to {IMAP_HOST}:{IMAP_PORT}: {exc}"
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

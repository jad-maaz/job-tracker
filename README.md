# job-tracker

A 100% local Python + Streamlit application that scans your Gmail inbox via IMAP using a Google App Password, classifies job application emails, tracks status progressions in SQLite, and provides analytics plus CSV/TSV export for Google Sheets and Excel.

## Installation & Running

### 1. Clone the Repository

```bash
git clone https://www.github.com/jad-maaz/job-tracker
cd job-tracker
```

### 2. Launch the App

The launcher scripts automatically create `.venv`, install `requirements.txt` if missing, and open `app.py` in Streamlit:

- **Windows (PowerShell):**
  ```powershell
  ./run.ps1
  ```
  *(If PowerShell blocks unsigned scripts under your execution policy, run:)*
  ```powershell
  powershell -ExecutionPolicy Bypass -File .\run.ps1
  ```
- **macOS / Linux / Git Bash:**
  ```bash
  chmod +x run.sh
  ./run.sh
  ```

*(Manual alternative: `pip install -r requirements.txt && streamlit run app.py`)*

---

## Usage

### 1. Generate a Gmail App Password

> Note: App Passwords are for personal `@gmail.com` accounts with **2-Step Verification** enabled. Managed Google Workspace accounts often restrict App Passwords in favor of OAuth 2.0.

1. Ensure **2-Step Verification** is enabled on your Google Account (`https://myaccount.google.com/security`).
2. Visit **App Passwords**: [https://myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords).
3. Enter an app name (e.g., `job-tracker`) and click **Create**.
4. Copy the 16-character password Google generates.

### 2. Connect & Sync

1. Open the **Streamlit sidebar** (opens automatically at `http://127.0.0.1:8501`).
2. Enter your **Gmail Address**, **16-Character App Password**, and **Start Date**.
3. Click **Save & Test Connection** (credentials are saved locally to `.env`).
4. Click **Sync Emails** to scan your inbox and populate your local SQLite database (`job_tracker.db`).
5. *(Optional)* Click **Clean & Dedupe Database** anytime after updating rules or syncing legacy emails to re-filter noise and merge duplicate jobs.

### 3. Manage Applications

- **Dashboard & Stats:** View KPIs (`Total`, `Accepted`, `Active`, `Pending`, `Rejected`, `Undetermined`), response/active/offer rates, average days to response, and weekly submission charts.
- **Applications Ledger:** Search/filter applications, edit **Company**, **Role**, **Job ID**, or **Status** inline (edits stay sticky across future syncs), inspect collapsible full-body emails under **Underlying Email History**, or click **Remove & Ignore** to permanently dismiss a false positive.
- **Export:** Preview the full table, download `job_applications.csv`, or copy TSV/CSV directly into Google Sheets, Excel, or Notion.

---

## Features

- **100% Local & Private:** Connects only to `imap.gmail.com:993` over SSL/TLS using your local `.env` credentials. Streamlit usage telemetry is disabled and the server is bound strictly to `127.0.0.1` in `.streamlit/config.toml`.
- **Incremental IMAP Sync:** Tracks the highest seen IMAP UID in SQLite (`job_tracker.db`) so repeat syncs only fetch new messages (automatically rescanning if `START_DATE` moves earlier or stored rows need full-body backfill).
- **Smart Filtering & Deduplication:** Filters out job alerts, newsletters, and non-job emails (including chains started by your own email address); classifies emails (`Accepted`, `Active`, `Pending`, `Rejected`, `Undetermined`); extracts company, role, and job IDs; and merges emails referencing the same job ID or role without inflating counts.

## Project Structure

- `app.py` — Streamlit UI (Dashboard, editable Applications Ledger, Export, Sidebar settings)
- `auth.py` — `.env` credential management and `imap.gmail.com:993` connection test
- `fetcher.py` — IMAP fetching, MIME/HTML body decoding, and incremental UID sync
- `parser.py` — Noise filtering, job relevance check, status classification, and metadata extraction
- `database.py` — SQLite schema, thread/job deduplication, sticky overrides, and status state machine
- `run.ps1` / `run.sh` — Native venv bootstrap and Streamlit launchers for Windows PowerShell and macOS/Linux/Git Bash
- `.streamlit/config.toml` — Disables Streamlit usage telemetry and binds server to `127.0.0.1`
- `requirements.txt` — Minimal dependencies (`streamlit`, `pandas`)
- `tests/` — Automated test suite (`pytest`)

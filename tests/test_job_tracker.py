"""Unit tests for auth, parser, database, and fetcher modules."""

from __future__ import annotations

import imaplib
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import auth
import database
import fetcher
import parser


# ---------------------------------------------------------------------------
# auth.py tests
# ---------------------------------------------------------------------------


def test_save_and_load_config_roundtrip(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    auth.save_config(
        email="user@gmail.com",
        app_password="abcd efgh ijkl mnop",
        start_date="2026-01-15",
        env_path=env_file,
    )
    loaded = auth.load_config(env_file)
    assert loaded["GMAIL_EMAIL"] == "user@gmail.com"
    assert loaded["GMAIL_APP_PASSWORD"] == "abcdefghijklmnop"
    assert loaded["START_DATE"] == "2026-01-15"


def test_validate_credentials_success_and_failure() -> None:
    ok, msg = auth.validate_credentials("", "abcd")
    assert ok is False
    assert "valid Gmail" in msg

    mock_conn = MagicMock()
    mock_conn.login.return_value = ("OK", [b"Logged in"])
    with patch("auth.imaplib.IMAP4_SSL", return_value=mock_conn) as mock_cls:
        ok, msg = auth.validate_credentials("user@gmail.com", "abcd efgh ijkl mnop")
        assert ok is True
        mock_cls.assert_called_once_with("imap.gmail.com", 993, timeout=15)
        mock_conn.login.assert_called_once_with("user@gmail.com", "abcdefghijklmnop")
        mock_conn.logout.assert_called_once()

    mock_conn_fail = MagicMock()
    mock_conn_fail.login.side_effect = imaplib.IMAP4.error("Invalid credentials")
    with patch("auth.imaplib.IMAP4_SSL", return_value=mock_conn_fail):
        ok, msg = auth.validate_credentials("user@gmail.com", "wrong")
        assert ok is False
        assert "Authentication failed" in msg


# ---------------------------------------------------------------------------
# parser.py tests
# ---------------------------------------------------------------------------


def test_parser_filters_noise_and_newsletters() -> None:
    alert = {
        "sender": "LinkedIn <jobs-noreply@linkedin.com>",
        "subject": "30 new jobs matching Software Engineer",
        "body": "Here are jobs for you this week.",
    }
    assert parser.parse_email(alert) is None

    newsletter = {
        "sender": "Weekly Digest <news@techblog.io>",
        "subject": "Top AI Tools in 2026",
        "body": "Read our latest post. Click here to unsubscribe.",
    }
    assert parser.parse_email(newsletter) is None

    levels_email = {
        "sender": "Levels.fyi <hello@levels.fyi>",
        "subject": "New Software Engineer salary data and open roles",
        "body": "Check out top paying companies hiring for Senior Engineer positions.",
    }
    assert parser.parse_email(levels_email) is None

    rent_statement = {
        "sender": "Oakwood Apartments <billing@apartments.com>",
        "subject": "Monthly Rent Statement — Payment Application",
        "body": "Your monthly rent statement for Apartment 4B is ready. Amount due: $1,950.00.",
    }
    assert parser.parse_email(rent_statement) is None

    single_word_billing = {
        "sender": "Acme Billing <noreply@acmecorp.com>",
        "subject": "Your application of credit",
        "body": "Your invoice payment has been posted to your account balance.",
    }
    assert parser.parse_email(single_word_billing) is None

    leetcode_email = {
        "sender": "LeetCode <no-reply@leetcode.com>",
        "subject": "Weekly coding challenge & interview prep",
        "body": "Practice technical interview questions for your next role.",
    }
    assert parser.parse_email(leetcode_email) is None

    new_roles_digest = {
        "sender": "Talent Digest <digest@examplejobs.com>",
        "subject": "New roles matching your profile",
        "body": "Apply to these open engineering positions.",
    }
    assert parser.parse_email(new_roles_digest) is None

    rent_any_sender = {
        "sender": "PropMgr <no-reply@greenhouse.io>",
        "subject": "Your rent balance",
        "body": "Please pay rent for your unit.",
    }
    assert parser.parse_email(rent_any_sender) is None

    rental_any_sender = {
        "sender": "Realty <info@realtyco.com>",
        "subject": "Your rental inquiry",
        "body": "Thank you for applying for our rental property.",
    }
    assert parser.parse_email(rental_any_sender) is None

    # Whole-word check: "different" and "current" must NOT be flagged by "rent"
    contains_different = parser.parse_email(
        {
            "sender": "Acme <jobs@greenhouse.io>",
            "subject": "Thank you for applying for Backend Engineer at Acme",
            "body": "We are reviewing candidates for a different current opening.",
        }
    )
    assert contains_different is not None

    indeed_top_applicant = {
        "sender": "Indeed <donotreply@indeed.com>",
        "subject": "Acme Corp sees you as a top applicant!",
        "body": "Apply to this Software Engineer role today.",
    }
    assert parser.parse_email(indeed_top_applicant) is None

    indeed_generic_promo = {
        "sender": "Indeed <alerts@indeed.com>",
        "subject": "Backend Engineer position open now",
        "body": "Check out this engineering job opening.",
    }
    assert parser.parse_email(indeed_generic_promo) is None

    indeed_real_confirmation = parser.parse_email(
        {
            "sender": "Indeed <indeedapply@indeed.com>",
            "subject": "Indeed Application: Backend Engineer at Acme",
            "body": "Your application was submitted.",
        }
    )
    assert indeed_real_confirmation is not None
    assert indeed_real_confirmation["classified_status"] == "PENDING"

    product_updates_footer = {
        "sender": "Radar <hello@customdomain.io>",
        "subject": "Software Engineer openings this week",
        "body": "View roles here.\n\nProduct updates | Unsubscribe",
    }
    assert parser.parse_email(product_updates_footer) is None

    trakker_alert = {
        "sender": "Trakker Alerts <alerts@trakker.example>",
        "subject": "New role just posted: Backend Engineer",
        "body": "A new role was just posted matching your preferences. Trakker Alerts.",
    }
    assert parser.parse_email(trakker_alert) is None


def test_parser_keeps_ats_with_unsubscribe_and_classifies_statuses() -> None:
    pending = parser.parse_email(
        {
            "sender": "Acme via Greenhouse <no-reply@greenhouse.io>",
            "subject": "Thank you for applying for the Backend Engineer position at Acme Corp (JR104922)",
            "body": "We received your application. Manage preferences or unsubscribe.",
        }
    )
    assert pending is not None
    assert pending["classified_status"] == "PENDING"
    assert pending["company_name"] == "Acme Corp"
    assert pending["role_title"] == "Backend Engineer"
    assert pending["job_id"] == "JR104922"

    active = parser.parse_email(
        {
            "sender": "recruiting@stripe.com",
            "subject": "Next steps: Interview with Stripe",
            "body": "We would love to schedule a call for a phone screen. Please share your availability.",
        }
    )
    assert active is not None
    assert active["classified_status"] == "ACTIVE"
    assert active["company_name"] == "Stripe"

    accepted = parser.parse_email(
        {
            "sender": "talent@stripe.com",
            "subject": "Your offer letter from Stripe",
            "body": "We are pleased to offer you the Software Engineer position at Stripe. Please review your formal offer.",
        }
    )
    assert accepted is not None
    assert accepted["classified_status"] == "ACCEPTED"
    assert accepted["company_name"] == "Stripe"

    # Waitlist / talent-pool emails now file under UNDETERMINED
    waitlist_as_undetermined = parser.parse_email(
        {
            "sender": "talent@ashbyhq.com",
            "subject": "Update on your application for Data Scientist at Notion",
            "body": "We are placing your candidacy in our talent pool and will keep your resume on file for future opportunities.",
        }
    )
    assert waitlist_as_undetermined is not None
    assert waitlist_as_undetermined["classified_status"] == "UNDETERMINED"
    assert waitlist_as_undetermined["company_name"] == "Notion"
    assert waitlist_as_undetermined["role_title"] == "Data Scientist"

    rejected = parser.parse_email(
        {
            "sender": "no-reply@lever.co",
            "subject": "Your application with Datadog",
            "body": "Thank you for applying. Unfortunately, we are not moving forward with your candidacy at this time.",
        }
    )
    assert rejected is not None
    assert rejected["classified_status"] == "REJECTED"
    assert rejected["company_name"] == "Datadog"

    rejected_offer_wording = parser.parse_email(
        {
            "sender": "hr@exampleco.com",
            "subject": "Update on your Software Engineer application",
            "body": "Thank you for interviewing. We are unable to extend an offer at this time.",
        }
    )
    assert rejected_offer_wording is not None
    assert rejected_offer_wording["classified_status"] == "REJECTED"

    undetermined = parser.parse_email(
        {
            "sender": "updates@myworkdayjobs.com",
            "subject": "Status update on your candidacy",
            "body": "Please log in to your portal to view an update regarding your position.",
        }
    )
    assert undetermined is not None
    assert undetermined["classified_status"] == "UNDETERMINED"
    assert undetermined["role_title"] == "Unknown Role"


def test_parser_extracts_company_from_domain_fallback() -> None:
    parsed = parser.parse_email(
        {
            "sender": "No-Reply <noreply@careers.cloudflare.com>",
            "subject": "Application submitted",
            "body": "Role: Systems Engineer\nWe have logged your submission.",
        }
    )
    assert parsed is not None
    assert parsed["classified_status"] == "PENDING"
    assert parsed["company_name"] == "Cloudflare"
    assert parsed["role_title"] == "Systems Engineer"


# ---------------------------------------------------------------------------
# database.py tests
# ---------------------------------------------------------------------------


def test_database_thread_linking_state_machine_and_idempotency(tmp_path: Path) -> None:
    db_file = tmp_path / "test.db"
    database.init_db(db_file)

    emails = [
        {
            "message_id": "<msg-1@acme.com>",
            "in_reply_to": "",
            "references_header": "",
            "sender": "Acme <jobs@acme.com>",
            "subject": "Thank you for applying for Backend Engineer at Acme",
            "snippet": "We received your application.",
            "received_at": "2026-01-01 09:00:00",
            "classified_status": "PENDING",
            "company_name": "Acme",
            "role_title": "Backend Engineer",
        },
        {
            "message_id": "<msg-2@acme.com>",
            "in_reply_to": "<msg-1@acme.com>",
            "references_header": "<msg-1@acme.com>",
            "sender": "Acme <recruiter@acme.com>",
            "subject": "Re: Thank you for applying",
            "snippet": "Let's schedule an interview.",
            "received_at": "2026-01-06 14:00:00",
            "classified_status": "ACTIVE",
            "company_name": "Unknown Company",
            "role_title": "Unknown Role",
        },
        # Late confirmation should NOT downgrade ACTIVE -> PENDING
        {
            "message_id": "<msg-3@acme.com>",
            "in_reply_to": "",
            "references_header": "",
            "sender": "Acme <noreply@acme.com>",
            "subject": "Application received",
            "snippet": "Confirmation",
            "received_at": "2026-01-07 10:00:00",
            "classified_status": "PENDING",
            "company_name": "acme",
            "role_title": "Unknown Role",
        },
        # Rejection SHOULD override ACTIVE -> REJECTED
        {
            "message_id": "<msg-4@acme.com>",
            "in_reply_to": "",
            "references_header": "<msg-1@acme.com> <msg-2@acme.com>",
            "sender": "Acme <noreply@acme.com>",
            "subject": "Update on your candidacy at Acme",
            "snippet": "Unfortunately we are not moving forward.",
            "received_at": "2026-01-11 16:00:00",
            "classified_status": "REJECTED",
            "company_name": "Acme",
            "role_title": "Backend Engineer",
        },
    ]

    inserted = database.process_emails(emails, db_path=db_file)
    assert inserted == 4

    # Re-syncing the exact same batch must be idempotent
    inserted_again = database.process_emails(emails, db_path=db_file)
    assert inserted_again == 0

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    app = apps[0]
    assert app["company_name"] == "Acme"
    assert app["role_title"] == "Backend Engineer"
    assert app["status"] == "REJECTED"
    assert app["email_count"] == 4
    assert app["applied_date"] == "2026-01-01 09:00:00"
    assert app["last_updated"] == "2026-01-11 16:00:00"

    metrics = database.get_dashboard_metrics(db_file)
    assert metrics["total"] == 1
    assert metrics["rejected"] == 1
    assert metrics["response_rate"] == 100.0
    # First non-PENDING response was msg-2 on 2026-01-06 (5 days after 2026-01-01)
    assert metrics["avg_days_to_response"] == 5.0

    # Manual override
    assert database.update_application_status(app["id"], "ACTIVE", db_file) is True
    updated_apps = database.get_all_applications(db_file)
    assert updated_apps[0]["status"] == "ACTIVE"


def test_database_dedupes_same_job_and_separates_distinct_roles(tmp_path: Path) -> None:
    db_file = tmp_path / "dedupe.db"
    database.process_emails(
        [
            # Two emails from Acme Corp / Acme, Inc. referencing the same job_id -> 1 row
            {
                "message_id": "<id1@acme.com>",
                "sender": "jobs@acme.com",
                "subject": "Application received for Backend Engineer",
                "snippet": "Received",
                "received_at": "2026-01-01 10:00:00",
                "classified_status": "PENDING",
                "company_name": "Acme Corp",
                "role_title": "Backend Engineer",
                "job_id": "JR-100",
            },
            {
                "message_id": "<id2@acme.com>",
                "sender": "recruiting@acme.com",
                "subject": "Offer letter for Backend Engineer",
                "snippet": "Pleased to offer",
                "received_at": "2026-05-01 10:00:00",
                "classified_status": "ACCEPTED",
                "company_name": "Acme, Inc.",
                "role_title": "Unknown Role",
                "job_id": "JR-100",
            },
            # Different role & job_id at Acme -> distinct row
            {
                "message_id": "<id3@acme.com>",
                "sender": "jobs@acme.com",
                "subject": "Application received for Frontend Engineer",
                "snippet": "Received",
                "received_at": "2026-01-05 10:00:00",
                "classified_status": "PENDING",
                "company_name": "Acme",
                "role_title": "Frontend Engineer",
                "job_id": "JR-200",
            },
            # Same role title at Acme without job_id -> merges into Frontend Engineer
            {
                "message_id": "<id4@acme.com>",
                "sender": "jobs@acme.com",
                "subject": "Interview for Frontend Engineer",
                "snippet": "Schedule a call",
                "received_at": "2026-01-10 10:00:00",
                "classified_status": "ACTIVE",
                "company_name": "Acme LLC",
                "role_title": "Frontend Engineer",
                "job_id": "",
            },
        ],
        db_path=db_file,
    )
    apps = database.get_all_applications(db_file)
    assert len(apps) == 2
    by_role = {a["role_title"]: a for a in apps}
    assert by_role["Backend Engineer"]["status"] == "ACCEPTED"
    assert by_role["Backend Engineer"]["email_count"] == 2
    assert by_role["Frontend Engineer"]["status"] == "ACTIVE"
    assert by_role["Frontend Engineer"]["email_count"] == 2


def test_sticky_manual_override_cleanup_and_ignore(tmp_path: Path) -> None:
    db_file = tmp_path / "cleanup.db"
    database.process_emails(
        [
            {
                "message_id": "<good-1@stripe.com>",
                "sender": "jobs@stripe.com",
                "subject": "Application for Engineer",
                "snippet": "Thanks",
                "body": "Thank you for applying for the Engineer position at Stripe.",
                "received_at": "2026-01-01 10:00:00",
                "classified_status": "PENDING",
                "company_name": "Stripe",
                "role_title": "Engineer",
            },
            {
                "message_id": "<levels@levels.fyi>",
                "sender": "Levels.fyi <hello@levels.fyi>",
                "subject": "Salary data",
                "snippet": "New salary data",
                "body": "New salary data for engineers.",
                "received_at": "2026-01-02 10:00:00",
                "classified_status": "UNDETERMINED",
                "company_name": "Levels",
                "role_title": "Unknown Role",
            },
            {
                "message_id": "<dup-1@datadog.com>",
                "sender": "jobs@datadog.com",
                "subject": "Application for SRE",
                "snippet": "Thanks",
                "body": "Thank you for applying for the SRE role at Datadog. Job ID: REQ-99",
                "received_at": "2026-01-03 10:00:00",
                "classified_status": "PENDING",
                "company_name": "Datadog",
                "role_title": "SRE",
                "job_id": "",
            },
            {
                "message_id": "<dup-2@datadog.com>",
                "sender": "jobs@datadog.com",
                "subject": "Offer for SRE",
                "snippet": "We are pleased to offer",
                "body": "We are pleased to offer you the SRE role at Datadog. Job ID: REQ-99",
                "received_at": "2026-01-15 10:00:00",
                "classified_status": "ACTIVE",
                "company_name": "Datadog, Inc.",
                "role_title": "SRE",
                "job_id": "REQ-99",
            },
        ],
        db_path=db_file,
    )

    apps_before = {a["company_name"]: a for a in database.get_all_applications(db_file)}
    stripe_id = apps_before["Stripe"]["id"]
    assert database.update_application_status(stripe_id, "ACTIVE", db_file) is True

    # Incoming REJECTED email should NOT overwrite sticky manual override on Stripe
    database.process_email(
        {
            "message_id": "<good-2@stripe.com>",
            "in_reply_to": "<good-1@stripe.com>",
            "sender": "jobs@stripe.com",
            "subject": "Update",
            "snippet": "Unfortunately not moving forward",
            "body": "Unfortunately we are not moving forward.",
            "received_at": "2026-01-05 10:00:00",
            "classified_status": "REJECTED",
            "company_name": "Stripe",
            "role_title": "Engineer",
        },
        db_path=db_file,
    )

    summary = database.clean_and_dedupe_database(db_file)
    assert summary["removed_emails"] == 1
    assert summary["removed_apps"] == 1

    apps_after = database.get_all_applications(db_file)
    by_co = {a["company_name"]: a for a in apps_after}
    assert "Levels" not in by_co
    assert by_co["Stripe"]["status"] == "ACTIVE"
    assert by_co["Datadog"]["status"] == "ACCEPTED"
    assert by_co["Datadog"]["email_count"] == 2

    # Removing and ignoring prevents re-ingestion
    assert database.ignore_and_delete_application(stripe_id, db_file) is True
    assert (
        database.process_email(
            {
                "message_id": "<good-1@stripe.com>",
                "sender": "jobs@stripe.com",
                "subject": "Application for Engineer",
                "snippet": "Thanks",
                "received_at": "2026-01-01 10:00:00",
                "classified_status": "PENDING",
                "company_name": "Stripe",
                "role_title": "Engineer",
            },
            db_path=db_file,
        )
        is False
    )


def test_app_title_and_ui_qol_features() -> None:
    app_src = (Path(__file__).resolve().parent.parent / "app.py").read_text(
        encoding="utf-8"
    )
    assert 'page_title="job-tracker"' in app_src
    assert 'st.title("job-tracker")' in app_src
    assert 'InputInstructions' in app_src
    assert 'key="inspector_selected_app_id"' in app_src
    assert "expanded=False" in app_src


def test_user_originated_chains_discarded_and_recruiter_chains_kept(tmp_path: Path) -> None:
    db_file = tmp_path / "chains.db"
    raw_batch = [
        # User starts a chain -> both user's email and HR's reply must be discarded
        {
            "message_id": "<user-init@gmail.com>",
            "in_reply_to": "",
            "references_header": "",
            "sender": "Me <me@gmail.com>",
            "subject": "Question about your engineering role",
            "received_at": "2026-02-01 09:00:00",
            "body": "Hi HR, is this role remote?",
        },
        {
            "message_id": "<hr-reply@company.com>",
            "in_reply_to": "<user-init@gmail.com>",
            "references_header": "<user-init@gmail.com>",
            "sender": "HR <hr@company.com>",
            "subject": "Re: Question about your engineering role",
            "received_at": "2026-02-01 11:00:00",
            "body": "Thanks for your application question, we can schedule an interview.",
        },
        # Recruiter starts a chain -> recruiter email, user reply, and follow-up stay under 1 header
        {
            "message_id": "<rec-init@acme.com>",
            "in_reply_to": "",
            "references_header": "",
            "sender": "Recruiter <recruiter@acme.com>",
            "subject": "Interview invitation at Acme",
            "received_at": "2026-02-02 10:00:00",
            "body": "We would love to schedule a phone screen for the Backend Engineer role.",
        },
        {
            "message_id": "<user-rep@gmail.com>",
            "in_reply_to": "<rec-init@acme.com>",
            "references_header": "<rec-init@acme.com>",
            "sender": "Me <me@gmail.com>",
            "subject": "Re: Interview invitation at Acme",
            "received_at": "2026-02-02 12:00:00",
            "body": "Tuesday at 2pm works great!",
        },
        {
            "message_id": "<rec-confirm@acme.com>",
            "in_reply_to": "<user-rep@gmail.com>",
            "references_header": "<rec-init@acme.com> <user-rep@gmail.com>",
            "sender": "Recruiter <recruiter@acme.com>",
            "subject": "Re: Interview invitation at Acme",
            "received_at": "2026-02-02 13:00:00",
            "body": "Calendar invite sent, talk soon.",
        },
    ]

    stats = database.ingest_raw_emails(raw_batch, user_email="me@gmail.com", db_path=db_file)
    assert stats["new_emails"] == 3

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    assert apps[0]["company_name"] == "Acme"
    assert apps[0]["email_count"] == 3
    linked = database.get_emails_for_application(apps[0]["id"], db_file)
    assert [m["message_id"] for m in linked] == [
        "<rec-init@acme.com>",
        "<user-rep@gmail.com>",
        "<rec-confirm@acme.com>",
    ]


def test_manual_metadata_edits_persist_without_breaking_aggregation(tmp_path: Path) -> None:
    db_file = tmp_path / "manual_fields.db"
    database.process_email(
        {
            "message_id": "<ca-1@companya.com>",
            "sender": "jobs@companya.com",
            "subject": "Application received at Company A",
            "snippet": "Thanks",
            "body": "Thank you for applying at Company A.",
            "received_at": "2026-03-01 09:00:00",
            "classified_status": "PENDING",
            "company_name": "Company A",
            "role_title": "Unknown Role",
            "job_id": "",
        },
        db_path=db_file,
    )

    app_id = database.get_all_applications(db_file)[0]["id"]
    assert (
        database.update_application_fields(
            app_id,
            company_name="Company A (Cloud)",
            role_title="Platform Engineer",
            job_id="REQ-777",
            db_path=db_file,
        )
        is True
    )

    # A follow-up email still arrives under raw "Company A" / "Unknown Role"
    database.process_email(
        {
            "message_id": "<ca-2@companya.com>",
            "sender": "recruiter@companya.com",
            "subject": "Next steps: Interview at Company A",
            "snippet": "Schedule a call",
            "body": "We would like to schedule an interview at Company A.",
            "received_at": "2026-03-05 10:00:00",
            "classified_status": "ACTIVE",
            "company_name": "Company A",
            "role_title": "Unknown Role",
            "job_id": "",
        },
        db_path=db_file,
    )

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    assert apps[0]["company_name"] == "Company A (Cloud)"
    assert apps[0]["role_title"] == "Platform Engineer"
    assert apps[0]["job_id"] == "REQ-777"
    # Status was NOT manually overridden, so it still upgraded PENDING -> ACTIVE
    assert apps[0]["status"] == "ACTIVE"
    assert apps[0]["email_count"] == 2


def test_backfill_empty_body_on_resync(tmp_path: Path) -> None:
    db_file = tmp_path / "backfill.db"
    long_body = "Thank you for applying for the Backend Engineer role at Acme. " + ("Detail sentence. " * 30)

    # Simulate legacy email stored before `body` column existed
    database.process_email(
        {
            "message_id": "<legacy-1@greenhouse.io>",
            "sender": "Acme <jobs@greenhouse.io>",
            "subject": "Thank you for applying at Acme",
            "snippet": long_body[:237] + "...",
            "body": "",
            "received_at": "2026-01-15 12:00:00",
            "classified_status": "PENDING",
            "company_name": "Acme",
            "role_title": "Backend Engineer",
        },
        db_path=db_file,
    )
    assert database.count_emails_missing_body(db_file) == 1

    raw_full = _build_raw_email(
        subject="Thank you for applying at Acme",
        sender="Acme <jobs@greenhouse.io>",
        body_text=long_body,
        msg_id="<legacy-1@greenhouse.io>",
    )
    mock_conn = MagicMock()
    mock_conn.login.return_value = ("OK", [b"ok"])
    mock_conn.select.return_value = ("OK", [b"1"])
    mock_conn.uid.side_effect = [
        ("OK", [b"500"]),
        ("OK", [(b"1 (UID 500 BODY[] {500}", raw_full), b")"]),
    ]

    with patch("fetcher.imaplib.IMAP4_SSL", return_value=mock_conn):
        res = fetcher.sync_emails("u@gmail.com", "pw", "2026-01-01", db_path=db_file)

    assert res["new_emails"] == 0
    assert database.count_emails_missing_body(db_file) == 0
    app_id = database.get_all_applications(db_file)[0]["id"]
    emails = database.get_emails_for_application(app_id, db_file)
    assert len(emails) == 1
    assert emails[0]["body"].strip() == long_body.strip()
    assert not emails[0]["body"].endswith("...")


# ---------------------------------------------------------------------------
# fetcher.py tests
# ---------------------------------------------------------------------------


def _build_raw_email(
    subject: str,
    sender: str,
    body_text: str | None = None,
    body_html: str | None = None,
    msg_id: str = "<id-1@example.com>",
    date_str: str = "Thu, 15 Jan 2026 12:00:00 +0000",
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = subject
    msg["Message-ID"] = msg_id
    msg["Date"] = date_str
    if body_text is not None and body_html is not None:
        msg.set_content(body_text)
        msg.add_alternative(body_html, subtype="html")
    elif body_html is not None:
        msg.add_alternative(body_html, subtype="html")
    else:
        msg.set_content(body_text or "")
    return msg.as_bytes()


def test_decode_raw_email_prefers_plain_and_strips_html() -> None:
    raw_html_only = _build_raw_email(
        subject="Application received",
        sender="Stripe <no-reply@stripe.com>",
        body_html="<html><style>p{color:red}</style><body><p>Thank you for applying &amp; good luck!</p></body></html>",
    )
    decoded = fetcher.decode_raw_email(raw_html_only, uid=42)
    assert decoded["uid"] == 42
    assert "Thank you for applying & good luck!" in decoded["body"]
    assert "color:red" not in decoded["body"]


def test_sync_emails_incremental_and_earlier_date_rescan(tmp_path: Path) -> None:
    db_file = tmp_path / "sync.db"

    raw_100 = _build_raw_email(
        subject="Thank you for applying for Engineer at Acme",
        sender="Acme <jobs@greenhouse.io>",
        body_text="We received your application.",
        msg_id="<100@greenhouse.io>",
        date_str="Tue, 03 Feb 2026 12:00:00 +0000",
    )
    raw_101 = _build_raw_email(
        subject="Interview invitation at Acme",
        sender="Acme <jobs@greenhouse.io>",
        body_text="Let's schedule a call.",
        msg_id="<101@greenhouse.io>",
        date_str="Wed, 04 Feb 2026 12:00:00 +0000",
    )
    raw_90 = _build_raw_email(
        subject="Thank you for applying for Analyst at Zeta",
        sender="Zeta <jobs@lever.co>",
        body_text="Application submitted.",
        msg_id="<90@lever.co>",
        date_str="Thu, 15 Jan 2026 12:00:00 +0000",
    )

    mock_conn = MagicMock()
    mock_conn.login.return_value = ("OK", [b"ok"])
    mock_conn.select.side_effect = [("NO", [b"missing"]), ("OK", [b"1"])]  # tests INBOX fallback
    mock_conn.uid.side_effect = [
        # Sync 1: SINCE 01-Feb-2026 -> UID 100
        ("OK", [b"100"]),
        ("OK", [(b"1 (UID 100 BODY[] {100}", raw_100), b")"]),
        # Sync 2 (same date): SINCE 01-Feb-2026 -> UID 100, 101 -> fetches only 101
        ("OK", [b"100 101"]),
        ("OK", [(b"2 (UID 101 BODY[] {100}", raw_101), b")"]),
        # Sync 3 (earlier start date): SINCE 01-Jan-2026 -> UID 90, 100, 101 -> full rescan
        ("OK", [b"90 100 101"]),
        (
            "OK",
            [
                (b"1 (UID 90 BODY[] {100}", raw_90),
                b")",
                (b"2 (UID 100 BODY[] {100}", raw_100),
                b")",
                (b"3 (UID 101 BODY[] {100}", raw_101),
                b")",
            ],
        ),
    ]

    with patch("fetcher.imaplib.IMAP4_SSL", return_value=mock_conn):
        res1 = fetcher.sync_emails("u@gmail.com", "pw", "2026-02-01", db_path=db_file)
        assert res1 == {"fetched": 1, "relevant": 1, "new_emails": 1}
        assert database.get_sync_state("highest_uid", db_file) == "100"

        # Reset select side_effect for next calls
        mock_conn.select.side_effect = [("OK", [b"1"]), ("OK", [b"1"])]

        res2 = fetcher.sync_emails("u@gmail.com", "pw", "2026-02-01", db_path=db_file)
        assert res2 == {"fetched": 1, "relevant": 1, "new_emails": 1}
        assert database.get_sync_state("highest_uid", db_file) == "101"

        res3 = fetcher.sync_emails("u@gmail.com", "pw", "2026-01-01", db_path=db_file)
        assert res3 == {"fetched": 3, "relevant": 3, "new_emails": 1}
        assert database.get_sync_state("highest_uid", db_file) == "101"
        assert database.get_sync_state("last_start_date", db_file) == "2026-01-01"


# ---------------------------------------------------------------------------
# Additional edge-case tests
# ---------------------------------------------------------------------------


def test_decode_raw_email_rfc2047_missing_msgid_and_attachment_skip() -> None:
    from email.header import Header

    msg = EmailMessage()
    msg["From"] = str(Header("Société Recruiting <jobs@societe.fr>", "utf-8"))
    msg["Subject"] = str(Header("Application reçue — Ingénieur", "utf-8"))
    msg["Date"] = "Mon, 02 Feb 2026 08:30:00 +0000"
    msg.set_content("Thank you for applying.")
    msg.add_attachment(b"PDFDATA", maintype="application", subtype="pdf", filename="offer.pdf")

    decoded_a = fetcher.decode_raw_email(msg.as_bytes(), uid=77)
    decoded_b = fetcher.decode_raw_email(msg.as_bytes(), uid=77)
    assert "Société Recruiting" in decoded_a["sender"]
    assert "Ingénieur" in decoded_a["subject"]
    assert decoded_a["message_id"].startswith("<missing-77-")
    assert decoded_a["message_id"] == decoded_b["message_id"]
    assert "PDFDATA" not in decoded_a["body"]


def test_ingest_out_of_order_chronological_sorting(tmp_path: Path) -> None:
    db_file = tmp_path / "ooo.db"
    # Rejection appears first in list, confirmation appears second
    batch = [
        {
            "message_id": "<late@acme.com>",
            "in_reply_to": "<early@acme.com>",
            "references_header": "<early@acme.com>",
            "sender": "Acme <jobs@greenhouse.io>",
            "subject": "Update on Backend Engineer at Acme",
            "received_at": "2026-02-15 15:00:00",
            "body": "Unfortunately, we are not moving forward with your candidacy.",
        },
        {
            "message_id": "<early@acme.com>",
            "in_reply_to": "",
            "references_header": "",
            "sender": "Acme <jobs@greenhouse.io>",
            "subject": "Thank you for applying for Backend Engineer at Acme",
            "received_at": "2026-02-01 09:00:00",
            "body": "We received your application.",
        },
    ]

    stats = database.ingest_raw_emails(batch, user_email="me@gmail.com", db_path=db_file)
    assert stats["new_emails"] == 2

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    assert apps[0]["status"] == "REJECTED"
    assert apps[0]["applied_date"] == "2026-02-01 09:00:00"
    assert apps[0]["last_updated"] == "2026-02-15 15:00:00"


def test_legacy_waitlist_and_user_chain_purged_on_cleanup(tmp_path: Path) -> None:
    db_file = tmp_path / "legacy_clean.db"
    database.init_db(db_file)
    # Insert legacy WAITLIST row and legacy user-initiated row directly
    with database.get_connection(db_file) as conn:
        conn.execute(
            """
            INSERT INTO applications (company_name, role_title, status, applied_date, last_updated, email_count)
            VALUES ('Notion', 'Data Scientist', 'WAITLIST', '2026-01-10 10:00:00', '2026-01-10 10:00:00', 1)
            """
        )
        notion_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO emails (message_id, sender, subject, snippet, body, received_at, classified_status, application_id)
            VALUES ('<notion@ashbyhq.com>', 'Notion <jobs@ashbyhq.com>', 'Update at Notion', 'Talent pool', 'Keeping resume in talent pool.', '2026-01-10 10:00:00', 'WAITLIST', ?)
            """,
            (notion_id,),
        )

        conn.execute(
            """
            INSERT INTO applications (company_name, role_title, status, applied_date, last_updated, email_count)
            VALUES ('OldCo', 'Engineer', 'UNDETERMINED', '2026-01-12 09:00:00', '2026-01-12 12:00:00', 2)
            """
        )
        oldco_id = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute(
            """
            INSERT INTO emails (message_id, sender, subject, snippet, body, received_at, classified_status, application_id)
            VALUES ('<u-start@gmail.com>', 'Me <me@gmail.com>', 'Quick question', 'Question', 'Hi HR, question?', '2026-01-12 09:00:00', 'UNDETERMINED', ?)
            """,
            (oldco_id,),
        )
        conn.execute(
            """
            INSERT INTO emails (message_id, in_reply_to, sender, subject, snippet, body, received_at, classified_status, application_id)
            VALUES ('<hr-ans@oldco.com>', '<u-start@gmail.com>', 'HR <hr@oldco.com>', 'Re: Quick question', 'Answer', 'Here is the answer.', '2026-01-12 12:00:00', 'UNDETERMINED', ?)
            """,
            (oldco_id,),
        )
        conn.commit()

    assert database.normalize_status("WAITLIST") == "UNDETERMINED"
    summary = database.clean_and_dedupe_database(db_file, user_email="me@gmail.com")
    assert summary["removed_apps"] == 1
    assert summary["removed_emails"] == 2

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    assert apps[0]["company_name"] == "Notion"
    assert apps[0]["status"] == "UNDETERMINED"


def test_normalization_and_gitignore_rules() -> None:
    assert parser.normalize_company_key("Acme, Inc.") == "acme"
    assert parser.normalize_company_key("Acme Corporation") == "acme"
    assert parser.normalize_company_key("Acme LLC") == "acme"
    assert parser.normalize_role_key("Backend Engineer (JR104922)") == "backend engineer"
    assert parser.extract_job_id("Job ID: Information", "No digits here") == ""
    assert parser.extract_job_id("Req #ENG-2048", "") == "ENG-2048"

    gitignore_lines = {
        line.strip()
        for line in (Path(__file__).resolve().parent.parent / ".gitignore")
        .read_text(encoding="utf-8")
        .splitlines()
    }
    assert ".env" in gitignore_lines
    assert "*.db" in gitignore_lines
    assert "prefs.md" in gitignore_lines


def test_prune_emails_when_start_date_moved_forward(tmp_path: Path) -> None:
    db_file = tmp_path / "prune.db"
    database.process_emails(
        [
            {
                "message_id": "<jan@acme.com>",
                "sender": "Acme <jobs@greenhouse.io>",
                "subject": "Thank you for applying for Engineer at Acme",
                "snippet": "Received",
                "body": "We received your application.",
                "received_at": "2026-01-10 09:00:00",
                "classified_status": "PENDING",
                "company_name": "Acme",
                "role_title": "Engineer",
            },
            {
                "message_id": "<feb@acme.com>",
                "sender": "Acme <jobs@greenhouse.io>",
                "subject": "Interview at Acme",
                "snippet": "Interview",
                "body": "Let's schedule an interview.",
                "received_at": "2026-02-05 10:00:00",
                "classified_status": "ACTIVE",
                "company_name": "Acme",
                "role_title": "Engineer",
            },
            {
                "message_id": "<jan-only@beta.com>",
                "sender": "Beta <jobs@lever.co>",
                "subject": "Thank you for applying at Beta",
                "snippet": "Received",
                "body": "We received your application.",
                "received_at": "2026-01-15 11:00:00",
                "classified_status": "PENDING",
                "company_name": "Beta",
                "role_title": "Analyst",
            },
        ],
        db_path=db_file,
    )
    assert len(database.get_all_applications(db_file)) == 2

    # Move Start Date forward to 2026-02-01 -> Beta is removed, Acme updates to 1 email starting Feb 5
    pruned = database.prune_emails_before_date("2026-02-01", db_path=db_file)
    assert pruned == {"removed_emails": 2, "removed_apps": 1}

    apps = database.get_all_applications(db_file)
    assert len(apps) == 1
    assert apps[0]["company_name"] == "Acme"
    assert apps[0]["email_count"] == 1
    assert apps[0]["applied_date"] == "2026-02-05 10:00:00"
    assert apps[0]["status"] == "ACTIVE"

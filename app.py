"""job-tracker — Local Gmail Job Application Tracker Streamlit Web UI."""

from __future__ import annotations

import html
import json
from datetime import date, datetime
from typing import Any

import pandas as pd
import streamlit as st
import streamlit.components.v1 as components

from auth import load_config, save_config, validate_credentials
from database import (
    DEFAULT_DB_PATH,
    clean_and_dedupe_database,
    get_all_applications,
    get_dashboard_metrics,
    get_emails_for_application,
    ignore_and_delete_application,
    init_db,
    prune_emails_before_date,
    set_sync_state,
    update_application_fields,
)
from fetcher import SYNC_KEY_START_DATE, sync_emails

DISPLAY_STATUS_OPTIONS = [
    "Accepted",
    "Active",
    "Pending",
    "Rejected",
    "Undetermined",
]

_DB_TO_DISPLAY = {
    "ACCEPTED": "Accepted",
    "ACTIVE": "Active",
    "PENDING": "Pending",
    "REJECTED": "Rejected",
    "UNDETERMINED": "Undetermined",
}


def to_display_status(status: str) -> str:
    """Convert canonical uppercase DB status to Title Case UI label."""
    return _DB_TO_DISPLAY.get((status or "").strip().upper(), "Undetermined")


def to_db_status(display_status: str) -> str:
    """Convert Title Case UI status label to canonical uppercase DB status."""
    return (display_status or "UNDETERMINED").strip().upper()


def _format_date_only(value: str | None) -> str:
    if not value:
        return ""
    return value.strip()[:10]


def _days_since(date_str: str | None) -> int:
    if not date_str:
        return 0
    try:
        applied = datetime.strptime(date_str.strip()[:10], "%Y-%m-%d").date()
        return max(0, (date.today() - applied).days)
    except ValueError:
        return 0


def build_export_dataframe(applications: list[dict[str, Any]]) -> pd.DataFrame:
    """Build the clean export DataFrame used in Tab 3 (preview, CSV download, TSV copy)."""
    columns = [
        "Company",
        "Role",
        "Job ID",
        "Status",
        "Applied Date",
        "Last Updated",
        "Days Since Applied",
        "Email Count",
        "Latest Subject",
    ]
    if not applications:
        return pd.DataFrame(columns=columns)

    rows = [
        {
            "Company": app.get("company_name") or "Unknown Company",
            "Role": app.get("role_title") or "Unknown Role",
            "Job ID": app.get("job_id") or "",
            "Status": to_display_status(app.get("status", "UNDETERMINED")),
            "Applied Date": _format_date_only(app.get("applied_date")),
            "Last Updated": _format_date_only(app.get("last_updated")),
            "Days Since Applied": _days_since(app.get("applied_date")),
            "Email Count": int(app.get("email_count") or 0),
            "Latest Subject": app.get("latest_subject") or "",
        }
        for app in applications
    ]
    return pd.DataFrame(rows, columns=columns)


def _render_copy_button(text_to_copy: str, label: str = "Copy to Clipboard") -> None:
    payload = json.dumps(text_to_copy)
    components.html(
        f"""
        <div style="margin: 0; padding: 0;">
          <button id="copy-btn" style="
            padding: 0.45rem 0.9rem;
            border-radius: 0.5rem;
            border: 1px solid rgba(49, 51, 63, 0.2);
            background: #ffffff;
            color: #31333F;
            font-family: sans-serif;
            font-size: 0.875rem;
            cursor: pointer;
          ">{label}</button>
          <span id="copy-msg" style="margin-left: 0.6rem; font-family: sans-serif; font-size: 0.85rem; color: #09ab3b;"></span>
        </div>
        <script>
          const btn = document.getElementById("copy-btn");
          const msg = document.getElementById("copy-msg");
          const text = {payload};
          btn.addEventListener("click", async () => {{
            try {{
              await navigator.clipboard.writeText(text);
              msg.textContent = "Copied!";
            }} catch (e) {{
              const ta = document.createElement("textarea");
              ta.value = text;
              document.body.appendChild(ta);
              ta.select();
              document.execCommand("copy");
              document.body.removeChild(ta);
              msg.textContent = "Copied!";
            }}
            setTimeout(() => {{ msg.textContent = ""; }}, 2500);
          }});
        </script>
        """,
        height=44,
    )


def _render_sidebar() -> dict[str, str]:
    config = load_config()
    # Show Streamlit's "Press Enter to submit form" hint only when an input is empty
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"] [data-testid="stForm"] [data-testid="stTextInput"]:has(input:not(:placeholder-shown)) [data-testid="InputInstructions"] {
            display: none;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )
    st.sidebar.header("Gmail IMAP Settings")
    st.sidebar.caption(
        "100% local sync using a Google App Password. "
        "[Generate an App Password](https://myaccount.google.com/apppasswords)"
    )

    try:
        default_date = datetime.strptime(config["START_DATE"], "%Y-%m-%d").date()
    except ValueError:
        default_date = date.today()

    with st.sidebar.form("credentials_form"):
        email_input = st.text_input(
            "Gmail Address",
            value=config.get("GMAIL_EMAIL", ""),
            placeholder="you@gmail.com",
        )
        password_input = st.text_input(
            "16-Character App Password",
            value=config.get("GMAIL_APP_PASSWORD", ""),
            type="password",
            placeholder="abcd efgh ijkl mnop",
        )
        start_date_input = st.date_input(
            "Start Date",
            value=default_date,
        )
        submitted = st.form_submit_button("Save & Test Connection", use_container_width=True)

    if submitted:
        prev_start_date = config.get("START_DATE", "")
        start_date_str = start_date_input.isoformat()
        with st.spinner("Testing Gmail IMAP connection..."):
            ok, message = validate_credentials(email_input, password_input)
        if ok:
            save_config(email_input, password_input, start_date_str)
            config = load_config()
            if prev_start_date and start_date_str > prev_start_date:
                pruned = prune_emails_before_date(start_date_str, DEFAULT_DB_PATH)
                set_sync_state(SYNC_KEY_START_DATE, start_date_str, DEFAULT_DB_PATH)
                st.sidebar.success(message)
                if pruned["removed_emails"] > 0:
                    st.toast(
                        f"Removed {pruned['removed_emails']} email(s) before {start_date_str}"
                    )
                    st.rerun()
            else:
                st.sidebar.success(message)
        else:
            st.sidebar.error(message)

    st.sidebar.divider()
    has_creds = bool(config.get("GMAIL_EMAIL") and config.get("GMAIL_APP_PASSWORD"))
    if st.sidebar.button(
        "Sync Emails",
        type="primary",
        use_container_width=True,
        disabled=not has_creds,
    ):
        with st.spinner("Scanning Gmail inbox and updating tracker..."):
            try:
                result = sync_emails(
                    email_addr=config["GMAIL_EMAIL"],
                    app_password=config["GMAIL_APP_PASSWORD"],
                    start_date=config["START_DATE"],
                    db_path=DEFAULT_DB_PATH,
                )
                st.toast(f"Synced {result['new_emails']} new emails")
                st.sidebar.success(
                    f"Synced {result['new_emails']} new emails "
                    f"({result['relevant']} relevant out of {result['fetched']} scanned)."
                )
            except Exception as exc:
                st.sidebar.error(f"Sync failed: {exc}")

    if not has_creds:
        st.sidebar.info("Enter your Gmail address and App Password above to enable syncing.")

    if st.sidebar.button(
        "Clean & Dedupe Database",
        use_container_width=True,
        help="Re-filter stored emails, drop user-started chains, reclassify offers, and merge duplicate jobs while preserving manual edits.",
    ):
        with st.spinner("Cleaning and deduplicating database..."):
            pruned = prune_emails_before_date(config["START_DATE"], DEFAULT_DB_PATH)
            summary = clean_and_dedupe_database(
                DEFAULT_DB_PATH,
                user_email=config.get("GMAIL_EMAIL", ""),
            )
        total_removed_emails = pruned["removed_emails"] + summary["removed_emails"]
        total_removed_apps = pruned["removed_apps"] + summary["removed_apps"]
        st.toast(
            f"Cleaned {total_removed_emails} email(s), merged {summary['merged_apps']} duplicate(s)"
        )
        st.sidebar.success(
            f"Removed {total_removed_emails} out-of-range/non-job email(s), "
            f"{total_removed_apps} empty entry/entries, and merged {summary['merged_apps']} duplicate(s)."
        )
        st.rerun()

    return config


def _render_dashboard_tab(applications: list[dict[str, Any]], metrics: dict[str, Any]) -> None:
    st.subheader("Overview")
    k1, k2, k3, k4, k5, k6 = st.columns(6)
    k1.metric("Total Applications", metrics["total"])
    k2.metric("Accepted", metrics["accepted"])
    k3.metric("Active", metrics["active"])
    k4.metric("Pending", metrics["pending"])
    k5.metric("Rejected", metrics["rejected"])
    k6.metric("Undetermined", metrics["undetermined"])

    s1, s2, s3, s4 = st.columns(4)
    s1.metric("Response Rate", f"{metrics['response_rate']:.1f}%")
    s2.metric("Active / Interview Rate", f"{metrics['active_rate']:.1f}%")
    s3.metric("Accepted / Offer Rate", f"{metrics['accepted_rate']:.1f}%")
    avg_days = metrics["avg_days_to_response"]
    s4.metric(
        "Avg Days to Response",
        f"{avg_days:.1f} days" if avg_days is not None else "N/A",
    )

    st.divider()
    if not applications:
        st.info("No job applications tracked yet. Configure your Gmail credentials in the sidebar and click **Sync Emails**.")
        return

    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Applications by Status")
        status_df = pd.DataFrame(
            {
                "Status": ["Accepted", "Active", "Pending", "Rejected", "Undetermined"],
                "Count": [
                    metrics["accepted"],
                    metrics["active"],
                    metrics["pending"],
                    metrics["rejected"],
                    metrics["undetermined"],
                ],
            }
        ).set_index("Status")
        st.bar_chart(status_df)

    with c2:
        st.subheader("Weekly Applications Submitted")
        dates = pd.to_datetime(
            [app.get("applied_date") for app in applications], errors="coerce"
        ).dropna()
        if dates.empty:
            st.info("No valid application dates available for weekly chart.")
        else:
            weekly_series = (
                dates.to_series()
                .dt.to_period("W")
                .apply(lambda p: p.start_time.strftime("%Y-%m-%d"))
                .value_counts()
                .sort_index()
            )
            weekly_df = weekly_series.rename_axis("Week").to_frame("Applications")
            st.bar_chart(weekly_df)


def _render_ledger_tab(applications: list[dict[str, Any]]) -> None:
    st.subheader("Applications Ledger")
    if not applications:
        st.info("No applications found yet. Sync your inbox from the sidebar to populate the ledger.")
        return

    f1, f2 = st.columns([2, 2])
    with f1:
        search_query = st.text_input(
            "Search by Company, Role, or Job ID",
            placeholder="e.g., Acme, Software Engineer, JR1049",
        ).strip().lower()
    with f2:
        selected_statuses = st.multiselect(
            "Filter by Status",
            options=DISPLAY_STATUS_OPTIONS,
            default=DISPLAY_STATUS_OPTIONS,
        )

    filtered = [
        app
        for app in applications
        if to_display_status(app["status"]) in selected_statuses
        and (
            not search_query
            or search_query in (app.get("company_name") or "").lower()
            or search_query in (app.get("role_title") or "").lower()
            or search_query in (app.get("job_id") or "").lower()
        )
    ]

    if not filtered:
        st.warning("No applications match the current filters.")
        return

    ledger_rows = [
        {
            "id": int(app["id"]),
            "Company": app.get("company_name") or "Unknown Company",
            "Role": app.get("role_title") or "Unknown Role",
            "Job ID": app.get("job_id") or "",
            "Status": to_display_status(app["status"]),
            "Applied Date": _format_date_only(app.get("applied_date")),
            "Last Updated": _format_date_only(app.get("last_updated")),
            "Emails": int(app.get("email_count") or 0),
        }
        for app in filtered
    ]
    ledger_df = pd.DataFrame(ledger_rows).set_index("id")

    edited_df = st.data_editor(
        ledger_df,
        key="applications_ledger_editor",
        hide_index=True,
        use_container_width=True,
        disabled=["Applied Date", "Last Updated", "Emails"],
        column_config={
            "Company": st.column_config.TextColumn(
                "Company",
                help="Manually edit the company name (sticky without changing aggregation).",
            ),
            "Role": st.column_config.TextColumn(
                "Role",
                help="Manually edit the role title (sticky without changing aggregation).",
            ),
            "Job ID": st.column_config.TextColumn(
                "Job ID",
                help="Manually edit the job/req ID (sticky without changing aggregation).",
            ),
            "Status": st.column_config.SelectboxColumn(
                "Status",
                options=DISPLAY_STATUS_OPTIONS,
                required=True,
                help="Manually override the application status (sticky across syncs).",
            ),
            "Emails": st.column_config.NumberColumn("Emails", format="%d"),
        },
    )

    def _cell_str(val: Any) -> str:
        return "" if pd.isna(val) else str(val)

    updated_count = 0
    for app_id in ledger_df.index:
        if app_id not in edited_df.index:
            continue
        old_co = _cell_str(ledger_df.loc[app_id, "Company"])
        new_co = _cell_str(edited_df.loc[app_id, "Company"])
        old_role = _cell_str(ledger_df.loc[app_id, "Role"])
        new_role = _cell_str(edited_df.loc[app_id, "Role"])
        old_jid = _cell_str(ledger_df.loc[app_id, "Job ID"])
        new_jid = _cell_str(edited_df.loc[app_id, "Job ID"])
        old_st = _cell_str(ledger_df.loc[app_id, "Status"])
        new_st = _cell_str(edited_df.loc[app_id, "Status"])

        if (new_co, new_role, new_jid, new_st) != (old_co, old_role, old_jid, old_st):
            update_application_fields(
                int(app_id),
                company_name=new_co if new_co != old_co else None,
                role_title=new_role if new_role != old_role else None,
                job_id=new_jid if new_jid != old_jid else None,
                status=to_db_status(new_st) if new_st != old_st else None,
                db_path=DEFAULT_DB_PATH,
            )
            updated_count += 1

    if updated_count:
        st.toast(f"Saved manual edits for {updated_count} application(s)")
        st.rerun()

    st.divider()
    option_map = {
        int(app["id"]): (
            f"#{app['id']} — {app.get('company_name') or 'Unknown Company'} | "
            f"{app.get('role_title') or 'Unknown Role'}"
            + (f" [{app['job_id']}]" if app.get("job_id") else "")
            + f" ({to_display_status(app['status'])})"
        )
        for app in filtered
    }
    option_ids = list(option_map.keys())
    if (
        "inspector_selected_app_id" not in st.session_state
        or st.session_state["inspector_selected_app_id"] not in option_ids
    ):
        last_idx = int(st.session_state.get("inspector_last_index", 0))
        clamped_idx = max(0, min(last_idx, len(option_ids) - 1))
        st.session_state["inspector_selected_app_id"] = option_ids[clamped_idx]

    col_sel, col_del = st.columns([4, 1])
    with col_sel:
        selected_app_id = st.selectbox(
            "Select Application to Inspect Emails",
            options=option_ids,
            key="inspector_selected_app_id",
            format_func=lambda aid: option_map[aid],
        )
        st.session_state["inspector_last_index"] = option_ids.index(selected_app_id)
    with col_del:
        st.write("")
        st.write("")
        if st.button(
            "Remove & Ignore",
            use_container_width=True,
            help="Delete this entry and ignore its emails on future syncs.",
        ):
            ignore_and_delete_application(selected_app_id, DEFAULT_DB_PATH)
            st.toast("Application removed and its emails ignored.")
            st.rerun()

    st.markdown("**Underlying Email History**")
    linked_emails = get_emails_for_application(selected_app_id, DEFAULT_DB_PATH)
    if not linked_emails:
        st.write("No emails recorded for this application.")
    else:
        for idx, mail in enumerate(linked_emails, start=1):
            subj = mail.get("subject") or "(No Subject)"
            date_only = _format_date_only(mail.get("received_at"))
            status_label = to_display_status(mail.get("classified_status", "UNDETERMINED"))
            with st.expander(f"{idx}. {subj} — {date_only} ({status_label})", expanded=False):
                st.markdown(
                    f"**From:** `{mail.get('sender') or 'Unknown'}` &nbsp;|&nbsp; "
                    f"**Date:** `{mail.get('received_at') or ''}` &nbsp;|&nbsp; "
                    f"**Classified:** `{status_label}`"
                )
                full_body = (mail.get("body") or "").strip()
                snippet = (mail.get("snippet") or "").strip()
                content = full_body or snippet
                if content:
                    escaped = html.escape(content)
                    st.markdown(
                        f"<div style='white-space: pre-wrap; word-break: break-word; font-size: 0.9rem;'>{escaped}</div>",
                        unsafe_allow_html=True,
                    )
                    if not full_body and snippet:
                        st.caption("Showing preview snippet from an earlier sync — click Sync Emails in the sidebar to load the full email body.")
                else:
                    st.caption("(No email body available)")


def _render_export_tab(applications: list[dict[str, Any]]) -> None:
    st.subheader("Export Applications")
    export_df = build_export_dataframe(applications)

    st.dataframe(export_df, hide_index=True, use_container_width=True)

    csv_data = export_df.to_csv(index=False)
    tsv_data = export_df.to_csv(index=False, sep="\t")

    st.download_button(
        label="Download CSV",
        data=csv_data.encode("utf-8"),
        file_name="job_applications.csv",
        mime="text/csv",
        type="primary",
    )

    st.divider()
    copy_format = st.radio(
        "Copyable Text Format",
        options=["TSV (Best for Google Sheets / Excel)", "CSV"],
        horizontal=True,
    )
    copy_payload = tsv_data if copy_format.startswith("TSV") else csv_data
    st.text_area(
        "Copyable Output (Paste directly into Google Sheets or Excel)",
        value=copy_payload,
        height=240,
    )
    _render_copy_button(copy_payload, label="Copy to Clipboard")


def main() -> None:
    st.set_page_config(
        page_title="job-tracker",
        page_icon="📬",
        layout="wide",
    )
    init_db(DEFAULT_DB_PATH)

    st.title("job-tracker")
    _render_sidebar()

    applications = get_all_applications(DEFAULT_DB_PATH)
    metrics = get_dashboard_metrics(DEFAULT_DB_PATH)

    tab_dashboard, tab_ledger, tab_export = st.tabs(
        ["Dashboard & Stats", "Applications Ledger", "Export"]
    )
    with tab_dashboard:
        _render_dashboard_tab(applications, metrics)
    with tab_ledger:
        _render_ledger_tab(applications)
    with tab_export:
        _render_export_tab(applications)


if __name__ == "__main__":
    main()

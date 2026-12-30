"""
Naukri Auto-Updater — Streamlit Multi-User Web UI.

Allows users to register or update their daily Naukri profile toggle schedule
and inspect their latest automation run status.
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import streamlit as st
from dotenv import load_dotenv
from supabase import Client, create_client

from crypto_utils import EncryptionConfigError, encrypt_password

load_dotenv()

IST = timezone(timedelta(hours=5, minutes=30))

TIME_SLOTS_IST = [
    "06:00 AM",
    "09:00 AM",
    "12:00 PM",
    "06:00 PM",
    "12:00 AM",
]

FIELD_OPTIONS = [
    "Profile Name",
    "Resume Headline",
]

TABLE_NAME = "users_schedule"


def get_config_value(key: str) -> str:
    """Read configuration from Streamlit secrets first, falling back to env vars."""
    try:
        if key in st.secrets:
            return str(st.secrets[key]).strip()
    except Exception:
        # st.secrets raises if no secrets.toml exists locally
        pass
    return os.environ.get(key, "").strip()


@st.cache_resource(show_spinner=False)
def _build_supabase_client(url: str, key: str) -> Client:
    return create_client(url, key)


def get_supabase_client() -> Optional[Client]:
    url = get_config_value("SUPABASE_URL")
    key = get_config_value("SUPABASE_KEY")
    if not url or not key:
        return None
    return _build_supabase_client(url, key)


def format_ist_timestamp(iso_str: Optional[str]) -> str:
    if not iso_str:
        return "Never run yet"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        dt_ist = dt.astimezone(IST)
        return dt_ist.strftime("%d %b %Y, %I:%M %p IST")
    except ValueError:
        return iso_str


def fetch_user_record(supabase: Client, email: str) -> Optional[dict[str, Any]]:
    normalized = email.strip().lower()
    if not normalized:
        return None
    response = (
        supabase.table(TABLE_NAME)
        .select(
            "id, email, update_time_ist, field_type, value_a, value_b, "
            "last_value, is_active, last_run_at, last_status, last_error, created_at"
        )
        .eq("email", normalized)
        .limit(1)
        .execute()
    )
    rows = response.data or []
    return rows[0] if rows else None


def render_status_badge(status: str) -> None:
    if status == "Success":
        st.success(f"Status: **{status}**")
    elif status == "Needs OTP":
        st.warning(f"Status: **{status}** — CAPTCHA/OTP or manual verification required.")
    elif status == "Failed":
        st.error(f"Status: **{status}**")
    else:
        st.info(f"Status: **{status or 'Pending'}**")


def main() -> None:
    st.set_page_config(
        page_title="Naukri Auto-Updater",
        page_icon="🔄",
        layout="centered",
    )

    st.title("🔄 Naukri Auto-Updater")
    st.caption(
        "Keep your Naukri profile active by automatically toggling a profile field on a daily IST schedule. "
        "Passwords are encrypted at rest with Fernet (AES-128-CBC + HMAC)."
    )

    supabase = get_supabase_client()
    encryption_key = get_config_value("ENCRYPTION_KEY")

    if supabase is None or not encryption_key:
        st.error(
            "Application is missing required configuration (`SUPABASE_URL`, `SUPABASE_KEY`, or `ENCRYPTION_KEY`). "
            "Add them in Streamlit Cloud **Settings → Secrets** or your local `.env` file."
        )
        st.stop()

    tab_schedule, tab_status = st.tabs(["⚙️ Configure Schedule", "📊 Test / Run Status"])

    with tab_schedule:
        st.subheader("Register or Update Your Schedule")
        st.write(
            "Enter your Naukri email to create a new schedule or update an existing one. "
            "If you are updating an existing account, leave the password blank to keep your saved encrypted password."
        )

        with st.form("schedule_form", clear_on_submit=False):
            email = st.text_input(
                "Naukri Email / Username",
                placeholder="you@example.com",
            ).strip().lower()

            password = st.text_input(
                "Naukri Password",
                type="password",
                placeholder="Required for new accounts; leave blank to keep existing password",
            )

            col1, col2 = st.columns(2)
            with col1:
                update_time_ist = st.selectbox(
                    "Preferred Update Time (IST)",
                    options=TIME_SLOTS_IST,
                    index=1,  # Default: 09:00 AM
                )
            with col2:
                field_type = st.selectbox(
                    "Update Field",
                    options=FIELD_OPTIONS,
                    index=0,  # Default: Profile Name
                )

            col_a, col_b = st.columns(2)
            with col_a:
                value_a = st.text_input(
                    "Toggle Value A",
                    placeholder="e.g., Madhan Koka",
                ).strip()
            with col_b:
                value_b = st.text_input(
                    "Toggle Value B",
                    placeholder="e.g., Madhan koka",
                ).strip()

            is_active = st.toggle("Active (Pause to temporarily stop daily updates)", value=True)

            submitted = st.form_submit_button("Save Schedule", type="primary", use_container_width=True)

        if submitted:
            if not email or "@" not in email:
                st.error("Please enter a valid Naukri email address.")
                st.stop()
            if not value_a or not value_b:
                st.error("Please provide both Toggle Value A and Toggle Value B.")
                st.stop()
            if value_a == value_b:
                st.error("Toggle Value A and Toggle Value B must be different (case-sensitive).")
                st.stop()

            try:
                existing = fetch_user_record(supabase, email)
                payload: dict[str, Any] = {
                    "email": email,
                    "update_time_ist": update_time_ist,
                    "field_type": field_type,
                    "value_a": value_a,
                    "value_b": value_b,
                    "is_active": is_active,
                }

                if password:
                    payload["encrypted_password"] = encrypt_password(password, key=encryption_key)
                elif not existing:
                    st.error("Password is required when registering a new account.")
                    st.stop()

                if existing:
                    supabase.table(TABLE_NAME).update(payload).eq("email", email).execute()
                    st.success(
                        f"Updated schedule for **{email}** — runs daily at **{update_time_ist} IST** "
                        f"({'Active' if is_active else 'Paused'})."
                    )
                else:
                    payload["last_status"] = "Pending"
                    supabase.table(TABLE_NAME).insert(payload).execute()
                    st.success(
                        f"Registered **{email}** — your profile will update daily at **{update_time_ist} IST**."
                    )

            except EncryptionConfigError as exc:
                st.error(f"Encryption error: {exc}")
            except Exception as exc:
                st.error(f"Could not save schedule: {exc}")

    with tab_status:
        st.subheader("Check Last Run Status")
        lookup_email = st.text_input(
            "Enter your registered Naukri Email",
            placeholder="you@example.com",
            key="status_email_lookup",
        ).strip().lower()

        if st.button("Check Status", use_container_width=True):
            if not lookup_email:
                st.warning("Please enter an email address first.")
            else:
                try:
                    record = fetch_user_record(supabase, lookup_email)
                    if not record:
                        st.info("No schedule found for that email address.")
                    else:
                        status = record.get("last_status") or "Pending"
                        render_status_badge(status)

                        m1, m2, m3 = st.columns(3)
                        m1.metric("Schedule (IST)", record.get("update_time_ist", "—"))
                        m2.metric("Field", record.get("field_type", "—"))
                        m3.metric("Active", "Yes" if record.get("is_active") else "Paused")

                        st.markdown(f"**Last Run:** {format_ist_timestamp(record.get('last_run_at'))}")
                        st.markdown(f"**Last Applied Value:** `{record.get('last_value') or 'None yet'}`")
                        st.markdown(
                            f"**Toggle Pair:** `{record.get('value_a')}` ⇄ `{record.get('value_b')}`"
                        )

                        last_error = record.get("last_error")
                        if last_error:
                            with st.expander("Last Error Details", expanded=True):
                                st.code(last_error, language="text")

                        if status == "Needs OTP":
                            st.info(
                                "Tip: Log in to Naukri manually from a browser to clear any OTP/CAPTCHA challenge, "
                                "or verify your saved password in the Configure Schedule tab."
                            )
                except Exception as exc:
                    st.error(f"Failed to fetch status: {exc}")

    st.divider()
    st.caption(
        "Security note: This app never stores or logs plaintext passwords. "
        "To delete your account from the database, remove your row in Supabase or contact the deployment owner."
    )


if __name__ == "__main__":
    main()

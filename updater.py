"""
Naukri Auto-Updater — Headless Playwright Automation Worker.

Runs on a GitHub Actions cron schedule (or manually via CLI / workflow_dispatch).
Fetches active users matching the current IST time slot from Supabase, decrypts
their passwords in memory, toggles the configured profile field on Naukri, and
records run outcomes back to Supabase.

Optional: Sends a failure alert email via Gmail SMTP if login fails (e.g., OTP,
CAPTCHA, or invalid credentials) when SMTP_EMAIL and SMTP_APP_PASSWORD are set.
"""

from __future__ import annotations

import argparse
import logging
import os
import smtplib
import sys
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Any, Optional

from dotenv import load_dotenv
from playwright.sync_api import (
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)
from supabase import Client, create_client

from crypto_utils import EncryptionConfigError, decrypt_password

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("naukri-updater")

IST = timezone(timedelta(hours=5, minutes=30))
TABLE_NAME = "users_schedule"

LOGIN_URL = "https://www.naukri.com/nlogin/login"
PROFILE_URL = "https://www.naukri.com/mnjuser/profile"

REALISTIC_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)


class NeedsOTPOrVerificationError(RuntimeError):
    """Raised when Naukri presents an OTP or CAPTCHA verification prompt."""


class LoginFailedError(RuntimeError):
    """Raised when login fails due to invalid credentials or timeout."""


def parse_ist_time_minutes(time_label: str) -> Optional[int]:
    """Parse a 12-hour IST string (e.g., '09:15 AM' or '12:00 PM') into minutes since midnight."""
    cleaned = time_label.strip().upper()
    if not cleaned:
        return None
    try:
        dt = datetime.strptime(cleaned, "%I:%M %p")
        return dt.hour * 60 + dt.minute
    except ValueError:
        return None


def parse_user_times(update_time_ist: Optional[str]) -> list[str]:
    """Split a comma-separated update_time_ist value into individual time labels."""
    if not update_time_ist:
        return []
    return [part.strip().upper() for part in update_time_ist.split(",") if part.strip()]


def time_matches_window(
    target_time_label: str,
    now_utc: Optional[datetime] = None,
    tolerance_minutes: int = 16,
) -> bool:
    """Return True if target_time_label (12-hour IST) falls within +/- tolerance_minutes of now."""
    target_minutes = parse_ist_time_minutes(target_time_label)
    if target_minutes is None:
        return False

    now_ist = (now_utc or datetime.now(timezone.utc)).astimezone(IST)
    current_minutes = now_ist.hour * 60 + now_ist.minute

    raw_diff = abs(current_minutes - target_minutes)
    circular_diff = min(raw_diff, 1440 - raw_diff)
    return circular_diff <= tolerance_minutes


def recently_ran(last_run_at: Optional[str], now_utc: datetime, cooldown_minutes: int) -> bool:
    """Prevent duplicate runs within the same cron window for the same user."""
    if not last_run_at:
        return False
    try:
        last_dt = datetime.fromisoformat(last_run_at.replace("Z", "+00:00"))
        elapsed_seconds = (now_utc - last_dt).total_seconds()
        return elapsed_seconds < cooldown_minutes * 60
    except ValueError:
        return False


def get_supabase_client() -> Client:
    url = os.environ.get("SUPABASE_URL", "").strip()
    key = os.environ.get("SUPABASE_KEY", "").strip()
    if not url or not key:
        raise RuntimeError("Missing SUPABASE_URL or SUPABASE_KEY environment variables.")
    return create_client(url, key)


def send_failure_alert(recipient_email: str, status: str, error_message: str) -> None:
    """
    Optionally notify a user via Gmail SMTP when login fails (OTP/CAPTCHA/wrong password).
    Requires SMTP_EMAIL and SMTP_APP_PASSWORD (Google App Password) in environment variables.
    """
    smtp_email = os.environ.get("SMTP_EMAIL", "").strip()
    smtp_app_password = os.environ.get("SMTP_APP_PASSWORD", "").strip()
    if not smtp_email or not smtp_app_password:
        return

    msg = EmailMessage()
    msg["Subject"] = f"[Naukri Auto-Updater] Action needed: {status}"
    msg["From"] = smtp_email
    msg["To"] = recipient_email
    msg.set_content(
        "Hi,\n\n"
        "Your scheduled Naukri Auto-Updater run could not complete.\n\n"
        f"Status: {status}\n"
        f"Details: {error_message}\n\n"
        "Please sign in to Naukri manually to check for any OTP/CAPTCHA prompt, "
        "or update your saved password in the Naukri Auto-Updater dashboard.\n\n"
        "— Naukri Auto-Updater"
    )

    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=15) as server:
            server.login(smtp_email, smtp_app_password)
            server.send_message(msg)
        logger.info("Sent failure alert email to %s", recipient_email)
    except Exception as exc:
        logger.warning("Failed to send SMTP alert to %s: %s", recipient_email, exc)


def apply_stealth_scripts(page: Page) -> None:
    """Apply basic stealth overrides so headless Chromium looks like a standard desktop browser."""
    page.add_init_script(
        """
        Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
        Object.defineProperty(navigator, 'languages', { get: () => ['en-IN', 'en-US', 'en'] });
        Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
        window.chrome = { runtime: {} };
        """
    )


def detect_otp_or_captcha(page: Page) -> Optional[str]:
    """Check visible page text for OTP, CAPTCHA, or WAF/Access Denied prompts."""
    try:
        body_text = page.locator("body").inner_text(timeout=5000).lower()
    except Exception:
        body_text = ""

    access_denied_markers = (
        "access denied",
        "you don't have permission to access",
        "errors.edgesuite.net",
        "request blocked",
    )
    otp_markers = (
        "enter otp",
        "enter the otp",
        "otp sent to",
        "your otp should arrive",
        "verify otp",
        "one time password",
        "verification code",
        "enter the code sent",
    )
    captcha_markers = (
        "captcha",
        "recaptcha",
        "are you a human",
        "security check",
    )
    if any(marker in body_text for marker in access_denied_markers):
        return (
            "Naukri blocked the cloud runner IP (Access Denied / WAF). "
            "Try running updater.py from a home/local IP or self-hosted GitHub runner."
        )
    if any(marker in body_text for marker in otp_markers):
        return "Naukri requested OTP verification during login."
    if any(marker in body_text for marker in captcha_markers):
        return "Naukri presented a CAPTCHA / security check during login."
    return None


def log_page_diagnostics(page: Page, context_label: str) -> None:
    """Log safe page diagnostics (URL, title, body snippet — never credentials)."""
    try:
        title = page.title()
    except Exception:
        title = "<unavailable>"
    try:
        snippet = page.locator("body").inner_text(timeout=3000).strip().replace("\n", " ")[:900]
    except Exception:
        snippet = "<unavailable>"
    logger.warning("[%s] url=%s | title=%s | body=%s", context_label, page.url, title, snippet)


def login_to_naukri(page: Page, email: str, password: str) -> None:
    """Log into Naukri using explicit waits and raise typed errors on failure."""
    username_selector = (
        "#usernameField, "
        "input[name='username'], "
        "input[type='email'], "
        "input[placeholder*='Email' i], "
        "input[placeholder*='Username' i], "
        "input[placeholder*='Mobile' i]"
    )
    password_selector = "#passwordField, input[type='password']"

    logger.info("Navigating to Naukri login page for %s", email)
    page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=30000)
    page.wait_for_timeout(3000)

    # Check immediately if Naukri served an Access Denied / CAPTCHA page
    challenge = detect_otp_or_captcha(page)
    if challenge:
        log_page_diagnostics(page, "login-page-challenge")
        raise NeedsOTPOrVerificationError(challenge)

    username_input = page.locator(username_selector).first

    # Fallback: try opening the login drawer from the homepage if /nlogin/login didn't render the form
    if username_input.count() == 0 or not username_input.is_visible():
        log_page_diagnostics(page, "nlogin-fallback")
        logger.info("Login input not immediately visible on /nlogin/login; trying homepage login drawer.")
        page.goto("https://www.naukri.com/", wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)
        challenge = detect_otp_or_captcha(page)
        if challenge:
            log_page_diagnostics(page, "homepage-challenge")
            raise NeedsOTPOrVerificationError(challenge)
        login_btn = page.locator("#login_Layer, a:has-text('Login')").first
        if login_btn.count() > 0 and login_btn.is_visible():
            login_btn.click()
            page.wait_for_timeout(2000)
        username_input = page.locator(username_selector).first

    try:
        username_input.wait_for(state="visible", timeout=20000)
    except PlaywrightTimeoutError:
        log_page_diagnostics(page, "username-not-found")
        raise

    username_input.fill(email)

    password_input = page.locator(password_selector).first
    password_input.wait_for(state="visible", timeout=15000)
    password_input.fill(password)

    submit_btn = page.locator(
        "button[type='submit'], button:has-text('Login')"
    ).first
    submit_btn.wait_for(state="visible", timeout=10000)
    submit_btn.click()

    # Wait up to 20s for redirect off /nlogin/, logged-in profile link/drawer, or OTP/CAPTCHA
    for _ in range(10):
        page.wait_for_timeout(2000)
        if "/nlogin/" not in page.url.lower():
            return
        try:
            logged_in_marker = page.locator(
                "img[alt*='naukri user profile' i], .nI-gNb-drawer, a[href*='/mnjuser/profile']"
            )
            if logged_in_marker.count() > 0:
                return
        except Exception:
            pass
        challenge = detect_otp_or_captcha(page)
        if challenge:
            log_page_diagnostics(page, "post-login-challenge")
            raise NeedsOTPOrVerificationError(challenge)

    # Still on login page — inspect why
    challenge = detect_otp_or_captcha(page)
    if challenge:
        log_page_diagnostics(page, "post-login-challenge")
        raise NeedsOTPOrVerificationError(challenge)

    error_locator = page.locator(
        ".err-container, .erLbl, [class*='error' i], .server-err"
    ).first
    if error_locator.count() > 0 and error_locator.is_visible():
        err_text = error_locator.inner_text(timeout=3000).strip()
        if err_text:
            raise LoginFailedError(f"Login rejected: {err_text}")

    log_page_diagnostics(page, "post-login-stuck")
    raise LoginFailedError("Login did not redirect from the login page. Check credentials or retry later.")


def choose_next_value(current_value: str, value_a: str, value_b: str) -> str:
    """
    Toggle Strategy:
    If the current value equals value_a (exact match), return value_b; otherwise return value_a.
    """
    return value_b if current_value.strip() == value_a.strip() else value_a


def toggle_profile_name(page: Page, value_a: str, value_b: str) -> str:
    """Open the Basic Details / Name edit modal and toggle the profile name."""
    edit_icon = page.locator(
        "em.icon.edit, span.edit.icon, .edit.icon, [class*='edit-icon' i]"
    ).first
    edit_icon.wait_for(state="visible", timeout=20000)
    edit_icon.click()

    name_input = page.locator("#name, input[placeholder*='Enter Your Name' i]").first
    name_input.wait_for(state="visible", timeout=15000)

    current_name = name_input.input_value(timeout=5000)
    new_name = choose_next_value(current_name, value_a, value_b)

    name_input.click()
    name_input.fill("")
    name_input.fill(new_name)

    save_button = page.locator("#saveBasicDetailsBtn, button:has-text('Save')").first
    save_button.wait_for(state="visible", timeout=10000)
    save_button.click()

    # Wait for modal to close after save
    name_input.wait_for(state="hidden", timeout=15000)
    return new_name


def toggle_resume_headline(page: Page, value_a: str, value_b: str) -> str:
    """Open the Resume Headline edit modal and toggle the headline text."""
    headline_section = page.locator("#lazyResumeHead, .resumeHeadline").first
    headline_section.wait_for(state="visible", timeout=20000)

    edit_icon = headline_section.locator(".edit.icon, em.icon.edit, span:has-text('editOneTheme')").first
    edit_icon.click()

    textarea = page.locator("#resumeHeadlineTxt, textarea").first
    textarea.wait_for(state="visible", timeout=15000)

    current_headline = textarea.input_value(timeout=5000)
    new_headline = choose_next_value(current_headline, value_a, value_b)

    textarea.click()
    textarea.fill("")
    textarea.fill(new_headline)

    save_button = page.locator("form[name='resumeHeadlineForm'] button[type='submit'], button:has-text('Save')").first
    save_button.wait_for(state="visible", timeout=10000)
    save_button.click()

    textarea.wait_for(state="hidden", timeout=15000)
    return new_headline


def run_for_user(browser, user: dict[str, Any]) -> tuple[str, Optional[str], Optional[str]]:
    """
    Execute the update flow for a single user row.
    Returns (status, applied_value, error_message).
    """
    email = user["email"]
    field_type = user.get("field_type", "Profile Name")
    value_a = user["value_a"]
    value_b = user["value_b"]

    # Decrypt strictly in memory — never log the result
    password = decrypt_password(user["encrypted_password"])

    context = browser.new_context(
        user_agent=REALISTIC_USER_AGENT,
        viewport={"width": 1366, "height": 768},
        locale="en-IN",
        timezone_id="Asia/Kolkata",
    )
    page = context.new_page()
    apply_stealth_scripts(page)

    try:
        login_to_naukri(page, email, password)

        logger.info("Navigating to profile page for %s", email)
        page.goto(PROFILE_URL, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(3000)

        challenge = detect_otp_or_captcha(page)
        if challenge:
            raise NeedsOTPOrVerificationError(challenge)

        if field_type == "Resume Headline":
            new_value = toggle_resume_headline(page, value_a, value_b)
        else:
            new_value = toggle_profile_name(page, value_a, value_b)

        logger.info("Successfully updated %s (%s) to '%s'", email, field_type, new_value)
        return "Success", new_value, None

    finally:
        # Clear password reference promptly and close isolated context
        password = ""  # noqa: F841
        context.close()


def update_user_status(
    supabase: Client,
    user_id: str,
    status: str,
    last_value: Optional[str],
    last_error: Optional[str],
) -> None:
    payload: dict[str, Any] = {
        "last_run_at": datetime.now(timezone.utc).isoformat(),
        "last_status": status,
        "last_error": last_error[:1000] if last_error else None,
    }
    if last_value is not None:
        payload["last_value"] = last_value
    supabase.table(TABLE_NAME).update(payload).eq("id", user_id).execute()


def fetch_target_users(
    supabase: Client,
    slot: Optional[str],
    target_email: Optional[str],
    run_all: bool,
    tolerance_minutes: int,
) -> list[dict[str, Any]]:
    query = supabase.table(TABLE_NAME).select("*").eq("is_active", True)

    if target_email:
        query = query.eq("email", target_email.strip().lower())

    response = query.execute()
    rows = response.data or []

    # Manual targeted email or run-all overrides time window filtering
    if target_email or run_all:
        return rows

    now_utc = datetime.now(timezone.utc)

    # Explicit --slot flag matches users who included that time
    if slot:
        normalized_slot = slot.strip().upper()
        matched: list[dict[str, Any]] = []
        for row in rows:
            times = parse_user_times(row.get("update_time_ist"))
            if any(
                parse_ist_time_minutes(t) == parse_ist_time_minutes(normalized_slot)
                for t in times
            ):
                matched.append(row)
        return matched

    # Scheduled cron run: match any user who has at least one time inside +/- tolerance_minutes
    matched = []
    for row in rows:
        times = parse_user_times(row.get("update_time_ist"))
        if not any(time_matches_window(t, now_utc=now_utc, tolerance_minutes=tolerance_minutes) for t in times):
            continue
        if recently_ran(row.get("last_run_at"), now_utc=now_utc, cooldown_minutes=tolerance_minutes):
            logger.info("Skipping %s because it already ran within the last %d minutes.", row["email"], tolerance_minutes)
            continue
        matched.append(row)
    return matched


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Naukri Auto-Updater Playwright Worker")
    parser.add_argument(
        "--slot",
        help="Manually specify a 12-hour IST time (e.g., '09:15 AM').",
    )
    parser.add_argument(
        "--email",
        help="Run only for a specific registered email address.",
    )
    parser.add_argument(
        "--all",
        action="store_true",
        dest="run_all",
        help="Run for all active users regardless of schedule time.",
    )
    parser.add_argument(
        "--window",
        type=int,
        default=16,
        help="Matching window in minutes (+/-) around current IST time (default: 16).",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Launch the browser visibly (headless=False) for local testing.",
    )
    parser.add_argument(
        "--chrome",
        action="store_true",
        help="Use locally installed Google Chrome (channel='chrome') instead of bundled Chromium.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    supabase = get_supabase_client()

    now_ist = datetime.now(timezone.utc).astimezone(IST).strftime("%Y-%m-%d %I:%M %p IST")
    logger.info("Worker started at %s (window: +/- %d min, manual slot: %s)", now_ist, args.window, args.slot or "None")

    users = fetch_target_users(
        supabase=supabase,
        slot=args.slot,
        target_email=args.email,
        run_all=args.run_all,
        tolerance_minutes=args.window,
    )

    if not users:
        logger.info("No active users matched for this run. Exiting cleanly.")
        return 0

    logger.info("Found %d active user(s) to process.", len(users))

    with sync_playwright() as p:
        launch_kwargs: dict[str, Any] = {
            "headless": not args.headed,
            "args": [
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        }
        if args.chrome:
            launch_kwargs["channel"] = "chrome"
        browser = p.chromium.launch(**launch_kwargs)
        try:
            for user in users:
                user_id = user["id"]
                email = user["email"]
                status = "Failed"
                applied_value: Optional[str] = None
                error_message: Optional[str] = None

                try:
                    status, applied_value, error_message = run_for_user(browser, user)
                except NeedsOTPOrVerificationError as exc:
                    status = "Needs OTP"
                    error_message = str(exc)
                    logger.warning("User %s requires manual verification: %s", email, error_message)
                    send_failure_alert(email, status, error_message)
                except LoginFailedError as exc:
                    status = "Failed"
                    error_message = str(exc)
                    logger.error("Login failed for %s: %s", email, error_message)
                    send_failure_alert(email, status, error_message)
                except EncryptionConfigError as exc:
                    status = "Failed"
                    error_message = str(exc)
                    logger.error("Decryption error for %s: %s", email, error_message)
                except PlaywrightTimeoutError as exc:
                    status = "Failed"
                    error_message = f"Timed out waiting for page element: {exc}"
                    logger.error("Timeout for %s: %s", email, error_message)
                except Exception as exc:
                    status = "Failed"
                    error_message = f"Unexpected error: {exc}"
                    logger.exception("Unexpected error for %s", email)

                try:
                    update_user_status(supabase, user_id, status, applied_value, error_message)
                except Exception as db_exc:
                    logger.error("Failed to update Supabase status for %s: %s", email, db_exc)
        finally:
            browser.close()

    logger.info("Worker finished processing %d user(s).", len(users))
    return 0


if __name__ == "__main__":
    sys.exit(main())

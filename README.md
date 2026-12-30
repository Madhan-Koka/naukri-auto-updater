# Naukri Auto-Updater

A 100% free-tier, multi-user web application that keeps Naukri profiles fresh by automatically toggling a profile field (such as **Profile Name** capitalization or **Resume Headline**) on a daily IST schedule.

## Architecture & Free-Tier Stack

- **Frontend UI:** Streamlit (`app.py`) — hosted on **Streamlit Community Cloud**
- **Database:** PostgreSQL (`schema.sql`) — hosted on **Supabase** free tier (`supabase-py`)
- **Automation Worker:** Python + Playwright headless Chromium (`updater.py`) — scheduled via **GitHub Actions** cron workflows (`.github/workflows/daily_update.yml`)
- **Security:** Fernet symmetric encryption (`crypto_utils.py`) using `cryptography.fernet`. Passwords are encrypted before database storage and decrypted only in memory during the run. Never stored or logged in plaintext.
- **Optional Alerts:** Gmail SMTP failure notifications when login fails (OTP, CAPTCHA, or wrong password).

## Folder Structure

```text
naukri-auto-updater/
├── .github/
│   └── workflows/
│       └── daily_update.yml   # GitHub Actions cron + manual dispatch workflow
├── .env.example               # Template for local environment variables
├── .gitignore                 # Keeps secrets and temp files out of Git
├── README.md                  # Deployment & usage guide
├── app.py                     # Multi-user Streamlit web UI
├── crypto_utils.py            # Fernet encrypt/decrypt helpers + key generator
├── requirements.txt           # Python dependencies
├── schema.sql                 # Supabase PostgreSQL schema & RLS setup
└── updater.py                 # Playwright headless automation worker
```

---

## Step-by-Step Free Deployment

### 1. Generate Your Fernet Encryption Key

Run locally:

```bash
pip install cryptography
python crypto_utils.py
```

Copy the printed key — you will store this **exact same key** as `ENCRYPTION_KEY` in both Streamlit Community Cloud and GitHub Actions Secrets.

> **Important:** Do not lose or rotate `ENCRYPTION_KEY` without re-encrypting existing rows, or `updater.py` will not be able to decrypt saved passwords.

---

### 2. Set Up Supabase (Database)

1. Create a free account and project at [https://supabase.com](https://supabase.com).
2. Open **SQL Editor** → **New query**.
3. Paste the entire contents of [`schema.sql`](schema.sql) and click **Run**.
4. Go to **Project Settings → API** and copy:
   - **Project URL** → `SUPABASE_URL`
   - **`service_role` secret key** → `SUPABASE_KEY`

> Because `schema.sql` enables Row Level Security (RLS) with no public policies, only your backend server (`app.py` on Streamlit Cloud and `updater.py` on GitHub Actions) using the `service_role` key can access the table. Never put `service_role` in client-side code or commit it to Git.

---

### 3. Push to GitHub & Configure GitHub Actions Secrets

1. Create a **private** GitHub repository (recommended) and push this folder to `main`.
2. In your GitHub repo, go to **Settings → Secrets and variables → Actions → New repository secret**.
3. Add the required secrets:
   - `SUPABASE_URL` — your Supabase Project URL
   - `SUPABASE_KEY` — your Supabase `service_role` key
   - `ENCRYPTION_KEY` — the Fernet key generated in Step 1
4. *(Optional)* Add Gmail SMTP secrets for failure alert emails (OTP/CAPTCHA/wrong password):
   - `SMTP_EMAIL` — your Gmail address
   - `SMTP_APP_PASSWORD` — a 16-character **Google App Password** (create one at Google Account → Security → 2-Step Verification → App Passwords)
5. Go to the **Actions** tab and enable workflows if prompted.

#### IST → UTC Schedule Mapping

| IST Time | UTC Cron Expression |
| --- | --- |
| `06:00 AM IST` | `30 0 * * *` |
| `09:00 AM IST` | `30 3 * * *` |
| `12:00 PM IST` | `30 6 * * *` |
| `06:00 PM IST` | `30 12 * * *` |
| `12:00 AM IST` | `30 18 * * *` |

GitHub Actions can experience a few minutes of cron jitter; `updater.py` matches slots within a `±45 min` window so scheduled runs are not missed.

---

### 4. Deploy the Streamlit UI on Streamlit Community Cloud

1. Go to [https://share.streamlit.io](https://share.streamlit.io) and sign in with GitHub.
2. Click **Create app** and select:
   - Repository: your `naukri-auto-updater` repo
   - Branch: `main`
   - Main file path: `app.py`
3. Before clicking **Deploy**, open **Advanced settings → Secrets** and paste:

```toml
SUPABASE_URL = "https://your-project-ref.supabase.co"
SUPABASE_KEY = "your-supabase-service-role-key"
ENCRYPTION_KEY = "your-generated-fernet-key"
```

4. Click **Deploy**. Your multi-user web app will be live in ~1–2 minutes.

---

## Testing & Verification

### Local Setup

```bash
python -m venv .venv
source .venv/bin/activate   # On Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
playwright install chromium
cp .env.example .env        # Fill in your real values
```

Run the Streamlit UI locally:

```bash
streamlit run app.py
```

Run the automation worker manually for a specific account:

```bash
python updater.py --email you@example.com
```

Or trigger it manually in **GitHub → Actions → Daily Naukri Profile Auto-Updater → Run workflow**.

---

## Caveats & Notes

- **OTP / CAPTCHA:** Naukri occasionally challenges headless or new-IP logins with OTP or CAPTCHA. This app does **not** bypass CAPTCHAs—it detects the prompt, marks the run as `Needs OTP` in Supabase, and sends an optional Gmail alert so the user can check their account manually.
- **GitHub Actions Free Tier:** Public repos get unlimited minutes; private repos get 2,000 free minutes/month, which is plenty for 5 short daily runs (~1–2 minutes each).
- **Selectors:** Websites periodically update their HTML/CSS. If Naukri changes its login or edit modal markup, update the locator strings inside `login_to_naukri`, `toggle_profile_name`, or `toggle_resume_headline` in `updater.py`.

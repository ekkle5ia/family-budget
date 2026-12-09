# Family Budget

A self-hosted family expense tracker for an Unraid server.

- **Reads myBCA notification emails** from Gmail (QRIS payments, virtual-account payments such as
  OVO top-ups, and transfers) and records them as expenses automatically.
- **Manual entry** for cash and everything else.
- **Bank statement import** (Settings → Statement): upload the monthly BCA statement PDF to add what
  emails don't cover (debit-card and QR purchases, bank fees, Flazz top-ups). Shows a preview, checks the
  bank's own total, skips anything already recorded, and never stores the PDF.
- **Merchant rules** (Settings → Rules) put expenses into categories automatically.
- **Receipt scanning** (with an Anthropic API key): photograph a receipt and Claude fills in the
  expense (merchant, date, total incl. tax/service, items) and suggests a category; if the expense is
  already recorded (e.g. from a statement) it offers to attach the receipt to it instead. Receipt photos
  are kept compressed in the app-data folder.
- **Optional AI suggestions**: with an Anthropic API key, new merchants get a suggested category
  (Claude, with web search for unfamiliar names) that you accept with one tap. Only the merchant
  name, plus the city for QRIS payments, is sent; never amounts, accounts or transfers to people.
- **Reports**: 12-month totals, category trends, what changed vs last month, top merchants.
- Light and dark themes; works well on phones.

Everything is stored in one SQLite file in the app-data folder.

---

## Install on Unraid

**Full step-by-step guide with troubleshooting: [docs/INSTALL-UNRAID.md](docs/INSTALL-UNRAID.md).** Short version below.

### 1. Create a Gmail app password (once)
The app reads the Gmail account that receives the myBCA emails. It needs an *app password*, not your
normal password. App passwords require 2-Step Verification to be turned on.

1. Open your Google Account → **Security** → **2-Step Verification** → **App passwords**.
2. Create one named `Family Budget`. Google shows a 16-character code. Keep it for step 3.

The app only *reads* mail (it never marks emails as read, moves or deletes them), only from
`bca@bca.co.id`, and only if Gmail confirms the email genuinely came from BCA (DKIM/DMARC).
You can revoke the app password at any time from the same Google page.

### Quick install (recommended)
Make sure the image is public (GitHub → Packages → family-budget → Package settings → Change visibility).
Then, on GitHub, open `unraid/install.sh` → **Raw** → copy everything, and in the Unraid terminal:

```bash
nano /tmp/install.sh
```
Paste, save (Ctrl+O, Enter, Ctrl+X), then run:

```bash
bash /tmp/install.sh
```
It asks for the household password, Gmail address and app password (typed locally, never shown),
writes the template, starts the container and runs the first Gmail check. Steps 2–4 below are the
manual alternative.

### 2. Add the template
The repository is private, so copy the template onto the server by hand (once):

1. Open `unraid/family-budget.xml` in this repository on GitHub and click **Raw**, then copy everything.
2. On Unraid, open a terminal (top-right **>_** icon) and run:
   ```bash
   nano /boot/config/plugins/dockerMan/templates-user/my-family-budget.xml
   ```
3. Paste, then save with **Ctrl+O**, **Enter**, **Ctrl+X**.

(The image itself is public, so Unraid can download and update it without a GitHub login.)

### 3. Create the container
**Docker** tab → **Add Container** → choose **family-budget** under *Template*. Fill in:

| Field | Value |
|---|---|
| Web UI port | `8085` (or any free port) |
| App data | `/mnt/user/appdata/family-budget` |
| Household password | the password your family will log in with |
| Gmail address | the Gmail that receives myBCA emails |
| Gmail app password | the 16-character code from step 1 |
| Import emails since | `2026-11-25` |

Click **Apply**, then open `http://<your-unraid-ip>:8085`.

### 4. Check that email reading works
Go to **Settings → Email** and tap **Check now**. You should see your recent BCA transactions
in *Recent emails* and in the ledger. If Gmail rejects the login, re-check the address and app
password in the container settings.

---

## Updating
Every push to `main` builds a new image automatically (GitHub Actions → GitHub Container Registry).
On Unraid: **Docker** tab → **Check for Updates** → **Apply Update**. Your data is kept.

## Backups
All data lives in `/mnt/user/appdata/family-budget`. Back it up with the
**Appdata Backup** plugin (Community Applications), which stops the container briefly so the
database is copied consistently.

## Settings reference

| Variable | Default | Meaning |
|---|---|---|
| `APP_PASSWORD` | *(required)* | Shared household login password |
| `IMAP_USER` | *(empty = off)* | Gmail address to read |
| `IMAP_PASSWORD` | | Google app password |
| `IMPORT_SINCE` | `2026-11-25` | Earliest email date to import |
| `POLL_MINUTES` | `60` | How often Gmail is checked |
| `ALLOWED_SENDERS` | `bca@bca.co.id` | Comma-separated trusted senders |
| `REQUIRE_EMAIL_AUTH` | `true` | Require Gmail's DKIM/DMARC pass |
| `IMAP_FOLDER` | *(auto: All Mail)* | Override the folder to search |
| `ANTHROPIC_API_KEY` | *(empty = off)* | Enables AI-suggested categories for new merchants |
| `AI_DAILY_LIMIT` | `30` | Max merchant look-ups per day (cost guard) |
| `AI_MODEL` | `claude-opus-5-5` | Claude model used for suggestions |
| `TZ` | `Asia/Jakarta` | Timezone |
| `PUID` / `PGID` | `99` / `100` | Owner of the app-data files |
| `SECRET_KEY` | *(auto, stored in app data)* | Session signing key |

## Development

```bash
pip install -r requirements-dev.txt
python -m pytest -q
DATA_DIR=./data APP_PASSWORD=dev uvicorn app.main:app --reload
```

Adding support for a new BCA email format: save a masked sample under
`tests/fixtures/emails/`, add its expected values to `tests/test_bca_parser.py`, then extend
`app/bca_parser.py`.

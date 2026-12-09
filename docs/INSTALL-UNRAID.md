# Installing Family Budget on Unraid: step by step

Time needed: about 15 minutes. You need a computer with a browser on the same network as the Unraid server.

**Overview**
- Part 1: Check Unraid is ready
- Part 2: Make the app image public on GitHub (once)
- Part 3: Create a Gmail app password (once)
- Part 4: Install, using **option A** (installer script, easiest) or **option B** (Unraid's Docker screen, by hand)
- Part 5: First login and first email check
- Part 6: Use it on the family's phones
- Part 7: Updates, backups, and access from outside the house
- Part 8: Troubleshooting

---

## Part 1: Check Unraid is ready

1. Open the Unraid web interface in your browser, e.g. `http://tower.local` or `http://192.168.1.x`.
2. **Docker must be enabled.**
   - Go to **Settings → Docker**.
   - **Enable Docker** should say **Yes**. If it doesn't, stop the array if asked, set it to Yes, click **Apply**, and start the array again.
3. **Note your server's IP address.** It's shown at the top right of the web interface, and under **Settings → Network Settings**. You'll open the app at `http://<that-ip>:8085`.
4. **Check that port 8085 is free.**
   - Go to the **Docker** tab and look at the *Port Mappings* column.
   - If another container already uses **8085**, pick another free number (e.g. 8086) and use it wherever this guide says 8085.

---

## Part 2: Make the app image public (once)

The code repository stays private. Only the ready-built app image becomes downloadable, so Unraid can fetch and update it without a GitHub login. The image contains no data and no passwords.

1. Sign in at **github.com**.
2. Open **https://github.com/ekkle5ia?tab=packages** and click **family-budget**.
3. In the right-hand column, click **Package settings**.
4. Scroll down to **Danger Zone** → **Change visibility**.
5. Choose **Public**, type `family-budget` to confirm, and click **I understand, change package visibility**.

---

## Part 3: Create a Gmail app password (once)

Do this for the **personal Gmail account that receives the myBCA emails**.

1. Make sure **2-Step Verification** is on: **https://myaccount.google.com/security** → *How you sign in to Google* → **2-Step Verification**. Google only offers app passwords when it's on.
2. Open **https://myaccount.google.com/apppasswords**. Sign in again if asked.
3. Type the name `Family Budget` and click **Create**.
4. Google shows a **16-letter code** in four groups, like `abcd efgh ijkl mnop`.
   - Copy it somewhere safe for the next part. Google only shows it once.
   - If you lose it, delete it on the same page and create a new one.

> **What the app does with it:** it signs in to Gmail and *reads* emails from `bca@bca.co.id` only, and only those that Gmail confirms genuinely came from BCA. It never marks emails as read, moves them or deletes them. You can revoke access at any time by deleting the app password on that page.

---

## Part 4: Install

Choose **one** option.

### Option A: installer script (recommended)

**A1. Copy the installer from GitHub**
1. Open **https://github.com/ekkle5ia/family-budget/blob/main/unraid/install.sh**.
2. Click **Raw** (top right of the file).
3. Select everything with **Ctrl+A** (Mac: **Cmd+A**) and copy it.

**A2. Open the Unraid terminal**
1. In the Unraid web interface, click the **>_** icon at the top right. A black terminal window opens.

**A3. Create the file and paste**
1. Type this and press **Enter**:
   ```bash
   nano /tmp/install.sh
   ```
2. Paste the installer:
   - right-click → **Paste**, or **Ctrl+Shift+V** (Mac: **Cmd+V**)
3. Save and exit:
   - press **Ctrl+O**, then **Enter**, then **Ctrl+X**.

**A4. Run it**
```bash
bash /tmp/install.sh
```

It asks four questions:

| Prompt | What to type |
|---|---|
| Household password | The password the family will use to log in. Nothing appears on screen as you type, which is normal. |
| Repeat household password | The same again |
| Gmail address | The personal Gmail from Part 3, e.g. `yourname@gmail.com` |
| Gmail app password | The 16-letter code. Spaces are fine. Nothing appears as you type. |

Then it:
- downloads the app
- writes the Unraid template
- starts the container
- runs the first Gmail check

The end of the output looks like this:

```
Running the first Gmail check (can take a minute)…
  Checked Gmail. 3 new expense(s) recorded.
Done. Open http://192.168.1.20:8085 and log in with your household password.
```

Continue with **Part 5**.

> **Using a different port or folder?** Run it like this instead:
> `PORT=8086 bash /tmp/install.sh`
> To use a different data folder: `APPDATA=/mnt/user/appdata/budget bash /tmp/install.sh`

### Option B: by hand, with Unraid's Docker screen

**B1. Add the template**
1. Open **https://github.com/ekkle5ia/family-budget/blob/main/unraid/family-budget.xml** → **Raw** → copy everything.
2. In the Unraid terminal (**>_** icon), run:
   ```bash
   nano /boot/config/plugins/dockerMan/templates-user/my-family-budget.xml
   ```
3. Paste, then save with **Ctrl+O**, **Enter**, **Ctrl+X**.

**B2. Create the container**
1. Go to the **Docker** tab and click **Add Container** at the bottom.
2. In the **Template** drop-down, choose **family-budget** under *User templates*.
3. Fill in the fields:

| Field | Value |
|---|---|
| Name | `family-budget` (already filled in) |
| Repository | `ghcr.io/ekkle5ia/family-budget:latest` (already filled in) |
| Web UI port | `8085` |
| App data | `/mnt/user/appdata/family-budget` |
| Household password | your family login password |
| Gmail address | the Gmail from Part 3 |
| Gmail app password | the 16-letter code |
| Import emails since | `2026-11-25` |

   Click **Show more settings…** to see timezone (`Asia/Jakarta`), check interval (60 minutes), allowed sender (`bca@bca.co.id`) and PUID/PGID (99/100). The defaults are right.
4. Click **Apply**. Unraid downloads the image and starts the container. Click **Done** when it finishes.

---

## Part 5: First login and first email check

1. Open **`http://<server-ip>:8085`**. You can also click the family-budget icon in the **Docker** tab and choose **WebUI**.
2. Log in with the **household password**.
3. Go to **Settings** in the bottom bar, then the **Email** tab.
   - **Gmail connection** should show your address and "Reads emails from bca@bca.co.id".
   - Tap **Check now**.
   - Under **Recent emails** you should see one line per BCA email since 25 November, marked **imported**.
4. Go back to **Ledger**. Your BCA transactions are listed with a **BCA** source.
5. Tidy up categories:
   - Open **Settings → Rules**. *Needs a rule* lists the merchants with no category yet, such as the helper's name or new shops.
   - Pick a category and tap **Create rule**. From then on, that merchant is categorised automatically.

From now on the app checks Gmail once an hour by itself. Tap **Check now** on Settings → Email any time you want it sooner.

---

## Part 6: Use it on the family's phones

The phones need to be on the **home Wi-Fi**. For use away from home, see Part 7.

**iPhone (Safari)**
1. Open `http://<server-ip>:8085` and log in.
2. Tap **Share** → **Add to Home Screen** → **Add**.

**Android (Chrome)**
1. Open the address and log in.
2. Tap **⋮** → **Add to Home screen**.

Logins last 90 days per device.

**Dark mode:** the app follows each phone's own setting. You can also tap the half-circle button at the top to choose Light or Dark.

> **Tip:** give the server a fixed IP address, so the bookmark keeps working. Set this in your router's DHCP reservation settings.

---

## Part 7: Updates, backups, and away-from-home access

**Updates**
- Every time the code changes, GitHub automatically builds a new image.
- On Unraid, go to the **Docker** tab → **Check for Updates** (bottom) → click **apply update** next to family-budget.
- Your data, rules and settings are kept.

**Backups**
- Everything lives in **`/mnt/user/appdata/family-budget`**.
- Install **Appdata Backup**: **Apps** tab → search "Appdata Backup" → **Install**.
- Then go to **Settings → Appdata Backup**:
  - choose a destination, ideally a different disk or share
  - set a weekly schedule
  - make sure **family-budget** is included

  The plugin stops the container briefly, so the database is copied cleanly.

**Using it away from home**
- **Don't** open port 8085 on your router to the internet.
- Use **Tailscale** instead:
  1. Install the Tailscale plugin from **Apps**.
  2. Install the Tailscale app on each phone, and sign everyone in to the same Tailscale account.
  3. Open the app at `http://<server-tailscale-name>:8085` from anywhere.

**Changing settings later**
- Go to the **Docker** tab → click the family-budget icon → **Edit**.
- Change the password, Gmail details or port, then click **Apply**.

---

## Monthly: import the bank statement

BCA doesn't email debit-card purchases, ATM withdrawals or bank fees. Once a month:
1. In **myBCA** or **KlikBCA**, download the account statement (Rekening Tahapan PDF) for last month.
2. In the app, go to **Settings → Statement**. Choose the PDF and enter its password if it has one.
   Then tap **Read statement**.
3. Check the preview:
   - **✓** means the app read every debit and the total matches the bank's.
   - New transactions are ticked.
   - Anything already recorded from emails is unticked.
   - ATM withdrawals are unticked. Tick them if you don't record cash spending by hand.
4. Tap **Import**. Rules and AI suggestions categorise the new expenses. Importing the same statement
   again adds nothing.

---

## Optional: AI-suggested categories

The app can suggest a category for each new merchant, for example *"Kopi Kenangan → Dining
(Indonesian coffee chain)"*. Each suggestion appears in **Settings → Rules → Needs a rule**, with an
**Accept** button. Nothing is categorised until someone accepts.

1. Create an API key at **https://console.anthropic.com**:
   - **API Keys** → **Create Key**.
   - Add a payment method and a monthly spend limit under **Billing**.
2. On Unraid, go to **Docker** → **family-budget** → **Edit**.
3. Paste the key into **Anthropic API key (optional)** and click **Apply**.
4. In the app, open **Settings → Rules** and tap **Suggest categories**. From then on, new merchants
   are looked up automatically after each hourly Gmail check.

**Receipts:** with the key set, the **+** page and the Ledger get a **Scan a receipt** button.
Take a photo, and Claude fills in the expense and suggests a category for you to check before saving.
If the same amount is already recorded around that date (from an email or statement), you can attach
the receipt to that expense instead. On iPhone, if photos are saved as HEIC, set
**Settings → Camera → Formats → Most Compatible**.

**What's sent:** for receipts, the receipt image. For merchant suggestions, only the merchant name, plus the city for QRIS payments. Amounts, dates, account
numbers and transfers to people are never sent.

**Cost:** each merchant is looked up once. Look-ups are capped at 30 a day; change this in
**Show more settings → AI look-ups per day**.

---

## Part 8: Troubleshooting

| What you see | What to do |
|---|---|
| Installer says *could not download … Is the package set to Public* | Do **Part 2**, then run the installer again. |
| Installer says *a container called 'family-budget' already exists* | It's already installed. To start over: **Docker** tab → click the icon → **Stop** → **Remove**, then run the installer again. Your data folder is kept. |
| Browser can't open `:8085` | Check the container is running (green icon in the **Docker** tab), that you're on the home network, and the port. To see errors: click the icon → **Logs**. |
| *Gmail rejected the login* (Settings → Email) | Re-check the Gmail address, and create a fresh app password (Part 3). Then **Docker → family-budget → Edit**, paste it into **Gmail app password**, and click **Apply**. |
| A BCA email is marked **rejected** | It failed Gmail's authenticity check. If you're sure it's genuine, send the email (with account numbers masked) to whoever maintains the app. |
| A BCA email is marked **skipped**, with "unsupported myBCA transaction type" | That transaction type isn't supported yet. Use **Settings → Email → Paste a myBCA notification** for now, and share a masked sample so it can be added. |
| Wrong amounts or times | Check the timezone is `Asia/Jakarta` (**Edit** → *Show more settings*). |
| Forgot the household password | **Docker → family-budget → Edit** → set a new **Household password** → **Apply**. |

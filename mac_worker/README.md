# Mac Payment Approvals — setup, health, rollback

One designated Mac reads bank credit SMS and approves "Full amount received"
UTRs when the UTR **and** amount match exactly. The accountant's WhatsApp
"received" flow keeps working whether the switch is ON or OFF.
Backend: `backend/services/mac_payment_service.py`. Switch: Dashboard → Payment
Recon → **Mac Payment Approvals** (Super Admin only). The switch ships **OFF**.

## What leaves the Mac

Request id, UTR, amount in paise, SMS arrival time, and a sha256 of the SMS
(used for duplicate detection). It never sends the SMS text, other messages or
OTPs. OTP-like texts are dropped before any parser sees them.

For a bank credit SMS that no parser recognises, the Mac log (v4+) carries its
*shape*: every digit becomes 9 and every word outside a fixed bank-template
vocabulary becomes X (`shape()` in the worker). For example, `INR 9999.99 credited | A/c no. XX9999 | … UPI/X9A/999999999999/X /X`.
That is enough to write the parser, and it carries no name, UPI id, amount or reference.

## 1. Messages forwarding (iPhone → Mac)

1. Sign in to the same Apple ID on the iPhone that receives the bank SMS and on the Mac.
2. iPhone: Settings → Apps → Messages → **Text Message Forwarding** → turn on this Mac.
3. On the Mac, open Messages once and confirm a bank SMS appears there.
4. Keep the Mac awake and logged in. Turn off sleep, or use `caffeinate`.

## 2. Install

```bash
mkdir -p ~/fol-mac-payments/current ~/fol-mac-payments/previous ~/fol-mac-payments/state "$HOME/Library/Application Support/FOLMacPayments"
```

```bash
cp mac_worker/fol_mac_launcher.py mac_worker/release_pubkey.pem ~/fol-mac-payments/ && cp mac_worker/fol_mac_worker.py ~/fol-mac-payments/current/
```

Create `~/Library/Application Support/FOLMacPayments/config.json`:

```json
{
  "base_url": "https://<your FOL backend>",
  "accounts": {"axis": ["<digits as printed, e.g. 1234>"], "icici": ["828"]},
  "live_banks": [],
  "poll_seconds": 60,
  "max_age_hours": 72
}
```

`accounts` lists the receiving accounts exactly as the SMS prints them (`XX828` → `"828"`).
`live_banks` starts **empty**. See step 5.

## 3. Credential (Keychain)

Dashboard → Mac Payment Approvals → **Issue**. The credential is shown once. On the Mac:

```bash
security add-generic-password -U -s fol-mac-payments -a worker -w
```

(It prompts for the value, so the credential never reaches your shell history.)
**Rotate** issues a new one and kills the old one. **Revoke** cuts the Mac off.

## 4. Full Disk Access

Messages' database (`~/Library/Messages/chat.db`) needs Full Disk Access. The
worker opens it read-only (`mode=ro`).

```bash
python3 -c "import sys; print(sys.executable)"
```

System Settings → Privacy & Security → Full Disk Access → **+** → add that
interpreter path. Press ⌘⇧G in the file picker to paste it.

## 5. Dry run, then verify each bank

Offline, with no network and no Messages access:

```bash
python3 mac_worker/fol_mac_worker.py --fixtures mac_worker/fixtures
```

Against real SMS and the real server, as a **match-only** run. The server runs
every check and then rolls back, so it records no payment, sends no WhatsApp
message and does not even flag a request for review:

```bash
python3 ~/fol-mac-payments/current/fol_mac_worker.py --dry-run --once
```

**Verifying a bank** (required before adding it to `live_banks`):
1. Collect 3–5 real credit SMS for that bank: UPI, IMPS and NEFT if you get them.
2. Redact names, VPAs and account digits. Keep the layout, punctuation, amount format and the shape of the reference.
3. Add them to `mac_worker/test_fol_mac_worker.py` and make them pass, adjusting the parser in `PARSERS` if needed.
4. Check the sender id (`AX-AXISBK-S` and similar) against `SENDERS`.
5. Only then add the bank to `live_banks`.

**Axis UPI credits are verified** against a real SMS (2026-11-26, in `test_axis_real_sms`); its IMPS/NEFT forms are not. ICICI and HDFC come from public examples and are **not yet verified**.

## 6. LaunchAgent

```bash
sed -e "s#__PYTHON__#$(python3 -c 'import sys;print(sys.executable)')#" -e "s#__LAUNCHER__#$HOME/fol-mac-payments/fol_mac_launcher.py#" mac_worker/com.mtm.fol-mac-payments.plist > ~/Library/LaunchAgents/com.mtm.fol-mac-payments.plist
```

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.mtm.fol-mac-payments.plist
```

Then a Super Admin turns the switch **ON**. Only UTRs submitted after that moment are processed.

## Automatic updates (no need to touch the Mac)

The LaunchAgent runs `fol_mac_launcher.py`, which runs the worker in
`current/` and every 15 minutes fetches `GET /mac-payments/worker/release`.
It installs a new worker only if:
- its signature verifies against `release_pubkey.pem`. The private key is only
  on the developer Mac (`~/.config/fol-mac-worker/release_signing_key.pem`), so
  the server cannot forge a release.
- its `VERSION` is higher than the running one, so an old signed release can't be replayed.
- it compiles.

The old copy goes to `previous/`. If the new worker crashes 3 times or doesn't
complete a cycle within 10 minutes, the launcher restores it and skips that
version for 24 hours. Installs and rollbacks appear in the dashboard's
**Mac log**.

**Releasing a new worker version (developer):**
1. Bump `VERSION` in `fol_mac_worker.py`.
2. Run `mac_worker/sign_release.sh`.
3. Run the tests (`test_fol_mac_launcher.py` fails if the signature is stale).
4. Commit and push to `neworigin main`. The Mac picks it up within about 15 minutes of the deploy.

**Back up the private key.** If it's lost, generate a new pair and replace
`release_pubkey.pem` on the Mac by hand, once. If it leaks, do the same.

Still manual: the launcher itself, Full Disk Access, Keychain, and the config
(`accounts`, `live_banks`).

## Health

- **Dashboard:** the card shows "Mac last check-in" (red after 5 minutes of silence), the worker's counts, and the latest approval or failure. Failed receipts get a **Retry** button. Retrying resends the receipt only and never credits the order again.
- **On the Mac:**

```bash
launchctl print gui/$(id -u)/com.mtm.fol-mac-payments | grep -E "state|last exit"
```

```bash
tail -50 /tmp/fol-mac-payments.log
```

The log holds request ids and outcomes only. "cannot read Messages" means Full Disk Access is missing.

## What is left for a human (status `review`, or never proposed)

Amount mismatch (including partial payments), a UTR typed incompletely, a
masked reference in the SMS, an unsupported format, an unconfigured account,
two SMS or two orders sharing one UTR, an SMS more than 72 h from the request,
an order already paid, edited or rejected. In every case the accounts WhatsApp
line is already there for the accountant's "received".

## Rollback

1. Dashboard: switch **OFF**. Approvals already fetched by the worker can no longer commit. Manual approval is unaffected.
2. Click **Revoke**.
3. On the Mac:

```bash
launchctl bootout gui/$(id -u)/com.mtm.fol-mac-payments
```

```bash
security delete-generic-password -s fol-mac-payments -a worker
```

4. Optional, code: remove the `mac_payments` router lines in `backend/main.py` and the `create_request` block in `update_utr_number`. The tables (`mac_payment_*`) are read by nothing else and can be dropped.

Payments the Mac already approved stay recorded: they are ordinary paid orders with a receipt number, just as if the accountant had replied "received".

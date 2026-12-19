# SQUARREL — Interactive 5X / 20X Live Number Arena

Full-stack web application built with **Python 3 (stdlib)**, **SQLite (WAL mode)**, and **Vanilla JavaScript / HTML5 / CSS3**, faithfully styled after the SQUARREL design mockup and tailored exclusively for **Android** and **Windows** devices.

## Quick Start (Windows)

Double-click `start_squarrel.bat`, or run:

```bash
python server.py
```

- **Windows Browser:** `http://localhost:8080`
- **Android Phone (same Wi-Fi):** `http://<YOUR_PC_LAN_IP>:8080` (installable as a PWA via Chrome/Edge!)
- **Pre-seeded Demo Account:** Phone `9999999999` | Password `squirrel123` (Starting Balance: `₹12,345`)
- **Bonus Gift Codes:** `SQUARREL2026` (+₹100), `ACORN50` (+₹50), `TONBOOST` (+₹150)

## Pages & Features Included

1. **Sign Up Page** — Cute squirrel mascot & SQUARREL logo, `+91` Phone / Email toggle, Password visibility toggle, Sign in Code (referral & promo bonus support).
2. **Log In Page** — Phone / Email toggle, Quick Demo Login button, Forget Password 6-digit recovery code modal.
3. **Main Dashboard (Collapsed Menu)** — Left profile card (`User Name`, `Account ID`, `Edit Profile`, `Bal.`, `Sign Out`), wood-plank banner, dual **5X** & **20X** boards (`01`–`25`), live 30-second countdown clock, glowing `Bid Amount` pill with quick chips, 10-digit `Period` boxes, right `•LIVE` rail, and bottom 4-column results ledger (`ACCOUNT ID | Win Number | Win Amount | 5X / 20X`).
4. **Main Dashboard (Expanded Menu)** — All 9 interactive sidebar items backed by SQLite:
   - `Customization` (Classic / Forest Night / Golden Acorn themes, sound, animations, compact Android mode)
   - `Account Info` (stats, membership, referral count, full SQLite transaction history)
   - `Language` (live English & Hindi / हिन्दी switch)
   - `Updates/News` (winning number frequency bar chart + announcements)
   - `Gift / Bonus` (daily check-in gift, referral Sign in Code copy, promo code redemption)
   - `Membership` (Bronze → Silver → Gold → Golden Acorn VIP tier progress)
   - `Chat with us` (live SQLite chat + smart support replies + Telegram bot link)
   - `About Us` (rules, least-selected algorithm overview, TON payment architecture)
   - `Feedback` (1–5 star rating + category form saved to SQLite)

## Round Resolution Algorithm (`engine.py`)

Every 30-second round combines all bets across **both 5X and 20X** boards from SQLite and selects **strictly one winning number** (`01`–`25`):
- Numbers ranked by `(bet_count, total_payout_liability, total_stake)` ascending.
- Unselected numbers (`bet_count = 0`) always outrank selected numbers; if all 25 are picked, the least-selected number wins.
- Exact ties break uniformly via `secrets.choice`.

## Payment API & Telegram TON Coin Allocation (`payment_api.py`)

When a deposit hits `POST /api/payments/deposit`:
1. Full gross deposit credits the player's playable balance.
2. Configured split (default **70% Telegram TON** / **30% In-App Winner Payout Reserve**) is recorded atomically in SQLite (`ton_orders` and `treasury_ledger`).
3. If `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` are set in environment variables, orders post directly to your Telegram Bot chat; otherwise the app runs cleanly in **Local Simulation Mode**.
4. Confirm settlement via `POST /api/payments/telegram-webhook` (optional HMAC check with `TELEGRAM_WEBHOOK_SECRET`).

## Run Automated Tests

```bash
python -m unittest discover -s . -p "test_*.py" -v
```

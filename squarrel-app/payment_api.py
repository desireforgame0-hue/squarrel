"""Payment API & Telegram TON Coin allocation service.

When a user deposits funds into the app:
1. Full gross amount credits the player's playable SQLite balance.
2. According to the configured split (default 70% TON / 30% payout reserve):
   - Majority share is logged as a Telegram -> TON Coin purchase order in `ton_orders`.
   - If `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` env vars are configured, the order
     notification is dispatched via the Telegram Bot API. Otherwise it runs cleanly in
     local simulation mode (`telegram_status = 'simulated'`).
   - Remaining share stays inside the app's `payout_reserve` in SQLite to pay winners.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import urllib.error
import urllib.request
from typing import Any

from db import get_db, get_setting, now_ts, set_setting


def _dispatch_telegram_message(payload: dict[str, Any]) -> tuple[str, str]:
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not bot_token or not chat_id:
        return (
            "simulated",
            "Local simulation mode: set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID to send live Telegram TON purchase alerts.",
        )

    text = (
        f"🐿️ *SQUARREL TON Purchase Order*\n"
        f"Order Ref: `{payload['order_ref']}`\n"
        f"Account: `{payload['account_id']}`\n"
        f"Gross Deposit: ₹{payload['gross_amount_inr']:.2f}\n"
        f"TON Allocation ({payload['ton_split_percent']}%): ₹{payload['ton_allocation_inr']:.2f}\n"
        f"Estimated TON: `{payload['estimated_ton']:.6f} TON` (@ ₹{payload['ton_rate_inr']:.2f})\n"
        f"In-App Payout Reserve ({payload['reserve_split_percent']}%): ₹{payload['reserve_allocation_inr']:.2f}\n"
        f"Method: {payload['payment_method']}\n"
        f"Status: Ready to purchase TON via Telegram Wallet"
    )

    body = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "Markdown",
        }
    ).encode("utf-8")

    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            resp_text = resp.read().decode("utf-8", errors="replace")
            return ("sent_to_telegram", resp_text[:500])
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")
        return ("failed", f"HTTP {exc.code}: {err[:300]}")
    except Exception as exc:
        return ("queued", f"Queued locally ({exc})")


def process_deposit(
    user_id: int,
    amount_inr: float,
    payment_method: str = "UPI / Telegram TON",
    ton_wallet_address: str = "",
) -> dict[str, Any]:
    """Credit user's balance and split the deposit between Telegram TON purchase & payout reserve."""
    amount = round(float(amount_inr), 2)
    if amount < 10 or amount > 1000000:
        raise ValueError("Deposit amount must be between ₹10 and ₹1,000,000.")

    method = (payment_method or "UPI / Telegram TON").strip()[:60]
    wallet = (ton_wallet_address or "").strip()[:120]
    ts = now_ts()
    order_ref = f"TON-{ts}-{secrets.token_hex(3).upper()}"

    with get_db() as conn:
        user = conn.execute("SELECT id, account_id, balance FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise ValueError("User account not found.")

        ton_pct = float(get_setting(conn, "ton_split_percent", "70"))
        reserve_pct = round(100.0 - ton_pct, 2)
        ton_rate = max(1.0, float(get_setting(conn, "ton_rate_inr", "480.0")))

        ton_alloc_inr = round(amount * (ton_pct / 100.0), 2)
        reserve_alloc_inr = round(amount - ton_alloc_inr, 2)
        estimated_ton = round(ton_alloc_inr / ton_rate, 6)

        # Credit player balance
        new_balance = round(float(user["balance"]) + amount, 2)
        if wallet:
            conn.execute(
                "UPDATE users SET balance = ?, ton_wallet_address = ?, updated_at = ? WHERE id = ?",
                (new_balance, wallet, ts, user_id),
            )
        else:
            conn.execute(
                "UPDATE users SET balance = ?, updated_at = ? WHERE id = ?",
                (new_balance, ts, user_id),
            )

        # Update app treasury counters
        current_reserve = float(get_setting(conn, "payout_reserve", "15000.0"))
        new_reserve = round(current_reserve + reserve_alloc_inr, 2)
        set_setting(conn, "payout_reserve", f"{new_reserve:.2f}")

        total_ton_inr = round(float(get_setting(conn, "total_ton_allocated_inr", "0.0")) + ton_alloc_inr, 2)
        set_setting(conn, "total_ton_allocated_inr", f"{total_ton_inr:.2f}")

        total_ton_coin = round(float(get_setting(conn, "total_ton_purchased", "0.0")) + estimated_ton, 6)
        set_setting(conn, "total_ton_purchased", f"{total_ton_coin:.6f}")

        payload = {
            "order_ref": order_ref,
            "account_id": user["account_id"],
            "gross_amount_inr": amount,
            "ton_split_percent": ton_pct,
            "ton_allocation_inr": ton_alloc_inr,
            "reserve_split_percent": reserve_pct,
            "reserve_allocation_inr": reserve_alloc_inr,
            "ton_rate_inr": ton_rate,
            "estimated_ton": estimated_ton,
            "payment_method": method,
            "telegram_bot": get_setting(conn, "telegram_bot_username", "@SquarrelTonBot"),
            "ton_wallet_address": wallet,
        }

        conn.execute(
            """
            INSERT INTO transactions (
                user_id, account_id, tx_type, amount, balance_after,
                description, reference_id, created_at
            ) VALUES (?, ?, 'deposit', ?, ?, ?, ?, ?)
            """,
            (
                user_id,
                user["account_id"],
                amount,
                new_balance,
                f"Deposit ({method}) • {ton_pct:.0f}%→TON ({estimated_ton:.4f}) / {reserve_pct:.0f}%→Reserve",
                order_ref,
                ts,
            ),
        )

        conn.execute(
            """
            INSERT INTO treasury_ledger (
                entry_type, amount_inr, reserve_after, ton_allocated_delta,
                reference_id, note, created_at
            ) VALUES ('deposit_split', ?, ?, ?, ?, ?, ?)
            """,
            (
                reserve_alloc_inr,
                new_reserve,
                ton_alloc_inr,
                order_ref,
                f"₹{amount:.2f} deposit split: ₹{ton_alloc_inr:.2f} ({estimated_ton:.4f} TON) to Telegram, ₹{reserve_alloc_inr:.2f} to winner reserve",
                ts,
            ),
        )

        conn.execute(
            """
            INSERT INTO ton_orders (
                order_ref, user_id, account_id, gross_amount_inr,
                ton_allocation_inr, reserve_allocation_inr, ton_rate_inr,
                estimated_ton, payment_method, telegram_status,
                telegram_payload_json, telegram_response, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, '', ?, ?)
            """,
            (
                order_ref,
                user_id,
                user["account_id"],
                amount,
                ton_alloc_inr,
                reserve_alloc_inr,
                ton_rate,
                estimated_ton,
                method,
                json.dumps(payload),
                ts,
                ts,
            ),
        )

    # Dispatch outside DB lock to avoid holding SQLite during network call
    tg_status, tg_response = _dispatch_telegram_message(payload)
    with get_db() as conn:
        conn.execute(
            "UPDATE ton_orders SET telegram_status = ?, telegram_response = ?, updated_at = ? WHERE order_ref = ?",
            (tg_status, tg_response, now_ts(), order_ref),
        )
        telegram_channel_url = get_setting(conn, "telegram_channel_url", "https://t.me/SquarrelTonBot")

    return {
        "order_ref": order_ref,
        "balance_after": new_balance,
        "gross_amount_inr": amount,
        "ton_split_percent": ton_pct,
        "reserve_split_percent": reserve_pct,
        "ton_allocation_inr": ton_alloc_inr,
        "reserve_allocation_inr": reserve_alloc_inr,
        "ton_rate_inr": ton_rate,
        "estimated_ton": estimated_ton,
        "payout_reserve": new_reserve,
        "telegram_status": tg_status,
        "telegram_response": tg_response,
        "telegram_bot_url": f"{telegram_channel_url}?start={order_ref}",
        "telegram_payload": payload,
    }


def process_withdrawal(
    user_id: int,
    amount_inr: float,
    destination_type: str,
    destination_value: str,
) -> dict[str, Any]:
    amount = round(float(amount_inr), 2)
    dest_type = (destination_type or "TON Wallet").strip()[:40]
    dest_val = (destination_value or "").strip()[:140]
    if amount < 50:
        raise ValueError("Minimum withdrawal is ₹50.")
    if not dest_val:
        raise ValueError("Please enter your TON wallet address or UPI ID.")

    ts = now_ts()
    wref = f"WDR-{ts}-{secrets.token_hex(3).upper()}"
    with get_db() as conn:
        user = conn.execute("SELECT id, account_id, balance FROM users WHERE id = ?", (user_id,)).fetchone()
        if not user:
            raise ValueError("User not found.")
        if float(user["balance"]) < amount:
            raise ValueError("Insufficient balance for withdrawal.")

        new_balance = round(float(user["balance"]) - amount, 2)
        conn.execute("UPDATE users SET balance = ?, updated_at = ? WHERE id = ?", (new_balance, ts, user_id))
        conn.execute(
            """
            INSERT INTO withdrawals (withdraw_ref, user_id, account_id, amount_inr, destination_type, destination_value, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'pending', ?)
            """,
            (wref, user_id, user["account_id"], amount, dest_type, dest_val, ts),
        )
        conn.execute(
            """
            INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
            VALUES (?, ?, 'withdrawal', ?, ?, ?, ?, ?)
            """,
            (user_id, user["account_id"], -amount, new_balance, f"Withdrawal request to {dest_type} ({dest_val})", wref, ts),
        )

    return {
        "withdraw_ref": wref,
        "amount_inr": amount,
        "balance_after": new_balance,
        "destination_type": dest_type,
        "destination_value": dest_val,
        "status": "pending",
    }


def verify_webhook_signature(raw_body: bytes, signature: str) -> bool:
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    if not secret:
        return True  # Local simulation mode allows unsigned test payloads
    expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.strip())


def confirm_ton_order_webhook(order_ref: str, tx_hash: str = "") -> dict[str, Any]:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM ton_orders WHERE order_ref = ?", (order_ref,)).fetchone()
        if not row:
            raise ValueError(f"TON order {order_ref} not found.")
        resp_msg = f"Confirmed via Telegram webhook. tx_hash={tx_hash or 'simulated'}"
        conn.execute(
            "UPDATE ton_orders SET telegram_status = 'confirmed', telegram_response = ?, updated_at = ? WHERE order_ref = ?",
            (resp_msg, now_ts(), order_ref),
        )
    return {"order_ref": order_ref, "status": "confirmed", "tx_hash": tx_hash}


def get_treasury_summary() -> dict[str, Any]:
    with get_db() as conn:
        ton_pct = float(get_setting(conn, "ton_split_percent", "70"))
        reserve_pct = round(100.0 - ton_pct, 2)
        ton_rate = float(get_setting(conn, "ton_rate_inr", "480.0"))
        payout_reserve = float(get_setting(conn, "payout_reserve", "15000.0"))
        total_ton_inr = float(get_setting(conn, "total_ton_allocated_inr", "0.0"))
        total_ton_coin = float(get_setting(conn, "total_ton_purchased", "0.0"))
        bot_user = get_setting(conn, "telegram_bot_username", "@SquarrelTonBot")
        bot_url = get_setting(conn, "telegram_channel_url", "https://t.me/SquarrelTonBot")

        recent_orders = [
            dict(r)
            for r in conn.execute(
                """
                SELECT order_ref, idempotency_key, account_id, gross_amount_inr, ton_allocation_inr,
                       reserve_allocation_inr, ton_rate_inr, estimated_ton,
                       payment_method, network, sender_wallet, tx_hash, telegram_status, created_at
                FROM ton_orders ORDER BY id DESC LIMIT 20
                """
            ).fetchall()
        ]
        recent_ledger = [
            dict(r)
            for r in conn.execute(
                "SELECT entry_type, amount_inr, reserve_after, ton_allocated_delta, reference_id, note, created_at FROM treasury_ledger ORDER BY id DESC LIMIT 15"
            ).fetchall()
        ]

    return {
        "ton_split_percent": ton_pct,
        "reserve_split_percent": reserve_pct,
        "ton_rate_inr": ton_rate,
        "payout_reserve": round(payout_reserve, 2),
        "total_ton_allocated_inr": round(total_ton_inr, 2),
        "total_ton_purchased": round(total_ton_coin, 6),
        "telegram_bot_username": bot_user,
        "telegram_channel_url": bot_url,
        "ton_network": os.environ.get("TON_NETWORK", "testnet"),
        "ton_verify_mode": os.environ.get("TON_VERIFY_MODE", "simulation"),
        "live_telegram_configured": bool(
            os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")
        ),
        "recent_orders": recent_orders,
        "recent_ledger": recent_ledger,
    }

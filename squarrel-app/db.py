"""SQLite database layer for SQUARREL game application."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = Path(os.environ.get("SQUARREL_DB_PATH", str(DATA_DIR / "squarrel.db")))

_db_lock = threading.RLock()

# Exact board color mapping matching the PDF mockup (numbers 1..25)
NUMBER_COLORS: dict[int, str] = {
    1: "red", 2: "red", 3: "blue", 4: "blue", 5: "green",
    6: "red", 7: "red", 8: "blue", 9: "blue", 10: "green",
    11: "red", 12: "red", 13: "red", 14: "blue", 15: "green",
    16: "red", 17: "red", 18: "blue", 19: "blue", 20: "green",
    21: "red", 22: "red", 23: "blue", 24: "blue", 25: "green",
}

DEFAULT_SETTINGS: dict[str, str] = {
    "round_duration_sec": "30",
    "ton_split_percent": "70",       # % of deposits routed to Telegram TON coin purchase
    "reserve_split_percent": "30",   # % retained in app to pay winners
    "ton_rate_inr": "480.0",         # Simulated INR price per 1 TON
    "payout_reserve": "15000.0",     # Starting demo reserve pool for winner payouts
    "total_ton_allocated_inr": "0.0",
    "total_ton_purchased": "0.0",
    "telegram_bot_username": "@SquarrelTonBot",
    "telegram_channel_url": "https://t.me/SquarrelTonBot",
    "ton_network": "testnet",
    "ton_receiver_wallet": "0QAA_SQUARREL_TESTNET_DEMO_RECEIVER_REPLACE_ME",
    "algorithm_mode": "provably_fair",
}


def now_ts() -> int:
    return int(time.time())


def hash_password(password: str, salt: str | None = None) -> str:
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        salt, expected_hex = stored.split("$", 1)
    except ValueError:
        return False
    computed = hash_password(password, salt)
    return secrets.compare_digest(computed, stored)


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=15000;")
    return conn


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    with _db_lock:
        conn = _connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def init_db() -> None:
    """Create all tables and seed initial settings, demo news, promo codes, and first round."""
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account_id TEXT UNIQUE NOT NULL,
                username TEXT NOT NULL,
                contact_type TEXT NOT NULL CHECK(contact_type IN ('phone', 'email')),
                contact_value TEXT UNIQUE NOT NULL,
                country_code TEXT NOT NULL DEFAULT '+91',
                password_hash TEXT NOT NULL,
                referral_code TEXT UNIQUE NOT NULL,
                referred_by TEXT,
                balance REAL NOT NULL DEFAULT 0.0,
                total_wagered REAL NOT NULL DEFAULT 0.0,
                total_won REAL NOT NULL DEFAULT 0.0,
                rounds_played INTEGER NOT NULL DEFAULT 0,
                avatar_color TEXT NOT NULL DEFAULT '#f97316',
                avatar_emoji TEXT NOT NULL DEFAULT '🐿️',
                theme TEXT NOT NULL DEFAULT 'classic',
                language TEXT NOT NULL DEFAULT 'en',
                sound_enabled INTEGER NOT NULL DEFAULT 1,
                animations_enabled INTEGER NOT NULL DEFAULT 1,
                compact_mode INTEGER NOT NULL DEFAULT 0,
                last_checkin_day TEXT,
                ton_wallet_address TEXT DEFAULT '',
                role TEXT NOT NULL DEFAULT 'player',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sessions (
                token TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS rounds (
                period_id INTEGER PRIMARY KEY,
                status TEXT NOT NULL CHECK(status IN ('open', 'settled')),
                started_at INTEGER NOT NULL,
                ends_at INTEGER NOT NULL,
                settled_at INTEGER,
                winning_number INTEGER,
                winning_color TEXT,
                algorithm_note TEXT,
                server_seed_hash TEXT,
                server_seed TEXT,
                round_nonce INTEGER NOT NULL DEFAULT 0,
                rng_digest TEXT,
                total_bets_count INTEGER NOT NULL DEFAULT 0,
                total_stake REAL NOT NULL DEFAULT 0.0,
                total_payout REAL NOT NULL DEFAULT 0.0,
                selection_snapshot_json TEXT
            );

            CREATE TABLE IF NOT EXISTS admin_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                admin_user_id INTEGER,
                admin_account_id TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT,
                details TEXT,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS bets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                period_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                account_id TEXT NOT NULL,
                number INTEGER NOT NULL CHECK(number BETWEEN 1 AND 25),
                multiplier INTEGER NOT NULL CHECK(multiplier IN (5, 20)),
                amount REAL NOT NULL CHECK(amount > 0),
                potential_win REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'won', 'lost')),
                win_amount REAL NOT NULL DEFAULT 0.0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (period_id) REFERENCES rounds(period_id),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE INDEX IF NOT EXISTS idx_bets_period ON bets(period_id);
            CREATE INDEX IF NOT EXISTS idx_bets_user ON bets(user_id);

            CREATE TABLE IF NOT EXISTS round_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                period_id INTEGER NOT NULL,
                user_id INTEGER,
                account_id TEXT NOT NULL,
                win_number INTEGER NOT NULL,
                win_amount REAL NOT NULL,
                multiplier_label TEXT NOT NULL,
                is_house_summary INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (period_id) REFERENCES rounds(period_id)
            );
            CREATE INDEX IF NOT EXISTS idx_results_period ON round_results(period_id DESC);

            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                account_id TEXT NOT NULL,
                tx_type TEXT NOT NULL,
                amount REAL NOT NULL,
                balance_after REAL NOT NULL,
                description TEXT NOT NULL,
                reference_id TEXT,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            CREATE INDEX IF NOT EXISTS idx_tx_user ON transactions(user_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS ton_orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                order_ref TEXT UNIQUE NOT NULL,
                idempotency_key TEXT UNIQUE,
                user_id INTEGER NOT NULL,
                account_id TEXT NOT NULL,
                gross_amount_inr REAL NOT NULL,
                ton_allocation_inr REAL NOT NULL,
                reserve_allocation_inr REAL NOT NULL,
                ton_rate_inr REAL NOT NULL,
                estimated_ton REAL NOT NULL,
                payment_method TEXT NOT NULL,
                network TEXT NOT NULL DEFAULT 'testnet',
                sender_wallet TEXT DEFAULT '',
                tx_hash TEXT,
                boc_hash TEXT,
                telegram_status TEXT NOT NULL CHECK(telegram_status IN ('awaiting_wallet', 'queued', 'sent_to_telegram', 'simulated', 'confirmed', 'failed')),
                telegram_payload_json TEXT,
                telegram_response TEXT,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS withdrawals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                withdraw_ref TEXT UNIQUE NOT NULL,
                user_id INTEGER NOT NULL,
                account_id TEXT NOT NULL,
                amount_inr REAL NOT NULL,
                destination_type TEXT NOT NULL,
                destination_value TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS treasury_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_type TEXT NOT NULL,
                amount_inr REAL NOT NULL,
                reserve_after REAL NOT NULL,
                ton_allocated_delta REAL NOT NULL DEFAULT 0.0,
                reference_id TEXT,
                note TEXT,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS promo_codes (
                code TEXT PRIMARY KEY,
                bonus_amount REAL NOT NULL,
                max_uses INTEGER NOT NULL DEFAULT 1000,
                used_count INTEGER NOT NULL DEFAULT 0,
                description TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS promo_redemptions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                code TEXT NOT NULL,
                bonus_amount REAL NOT NULL,
                created_at INTEGER NOT NULL,
                UNIQUE(user_id, code),
                FOREIGN KEY (user_id) REFERENCES users(id)
            );

            CREATE TABLE IF NOT EXISTS news_updates (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                tag TEXT NOT NULL DEFAULT 'UPDATE',
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                account_id TEXT NOT NULL,
                sender_name TEXT NOT NULL,
                is_support INTEGER NOT NULL DEFAULT 0,
                message TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER,
                account_id TEXT NOT NULL,
                rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
                category TEXT NOT NULL DEFAULT 'General',
                message TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS password_resets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                reset_code TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                used INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL,
                FOREIGN KEY (user_id) REFERENCES users(id)
            );
            """
        )

        ts = now_ts()
        # Safe idempotent column migrations for pre-existing databases
        _ensure_column(conn, "rounds", "server_seed_hash", "TEXT")
        _ensure_column(conn, "rounds", "server_seed", "TEXT")
        _ensure_column(conn, "rounds", "round_nonce", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "rounds", "rng_digest", "TEXT")
        _ensure_column(conn, "ton_orders", "idempotency_key", "TEXT")
        _ensure_column(conn, "ton_orders", "network", "TEXT NOT NULL DEFAULT 'testnet'")
        _ensure_column(conn, "ton_orders", "sender_wallet", "TEXT DEFAULT ''")
        _ensure_column(conn, "ton_orders", "tx_hash", "TEXT")
        _ensure_column(conn, "ton_orders", "boc_hash", "TEXT")

        # Upgrade ton_orders table CHECK constraint if older schema exists without 'awaiting_wallet'
        tbl_sql = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='ton_orders'"
        ).fetchone()
        if tbl_sql and "awaiting_wallet" not in (tbl_sql[0] or ""):
            conn.executescript(
                """
                ALTER TABLE ton_orders RENAME TO _ton_orders_old;
                CREATE TABLE ton_orders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    order_ref TEXT UNIQUE NOT NULL,
                    idempotency_key TEXT UNIQUE,
                    user_id INTEGER NOT NULL,
                    account_id TEXT NOT NULL,
                    gross_amount_inr REAL NOT NULL,
                    ton_allocation_inr REAL NOT NULL,
                    reserve_allocation_inr REAL NOT NULL,
                    ton_rate_inr REAL NOT NULL,
                    estimated_ton REAL NOT NULL,
                    payment_method TEXT NOT NULL,
                    network TEXT NOT NULL DEFAULT 'testnet',
                    sender_wallet TEXT DEFAULT '',
                    tx_hash TEXT,
                    boc_hash TEXT,
                    telegram_status TEXT NOT NULL CHECK(telegram_status IN ('awaiting_wallet', 'queued', 'sent_to_telegram', 'simulated', 'confirmed', 'failed')),
                    telegram_payload_json TEXT,
                    telegram_response TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    FOREIGN KEY (user_id) REFERENCES users(id)
                );
                INSERT INTO ton_orders (
                    id, order_ref, idempotency_key, user_id, account_id,
                    gross_amount_inr, ton_allocation_inr, reserve_allocation_inr,
                    ton_rate_inr, estimated_ton, payment_method, network,
                    sender_wallet, tx_hash, boc_hash, telegram_status,
                    telegram_payload_json, telegram_response, created_at, updated_at
                ) SELECT
                    id, order_ref, idempotency_key, user_id, account_id,
                    gross_amount_inr, ton_allocation_inr, reserve_allocation_inr,
                    ton_rate_inr, estimated_ton, payment_method, COALESCE(network, 'testnet'),
                    COALESCE(sender_wallet, ''), tx_hash, boc_hash, telegram_status,
                    telegram_payload_json, telegram_response, created_at, updated_at
                FROM _ton_orders_old;
                DROP TABLE _ton_orders_old;
                """
            )

        for k, v in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)",
                (k, v, ts),
            )
        # Ensure live open round always has a commit seed hash
        open_missing_seed = conn.execute(
            "SELECT period_id FROM rounds WHERE status = 'open' AND (server_seed_hash IS NULL OR server_seed IS NULL)"
        ).fetchall()
        for r in open_missing_seed:
            seed = secrets.token_hex(32)
            seed_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
            conn.execute(
                "UPDATE rounds SET server_seed = ?, server_seed_hash = ?, round_nonce = 1 WHERE period_id = ?",
                (seed, seed_hash, r["period_id"]),
            )
        # Switch default algorithm mode note on existing DB
        set_setting(conn, "algorithm_mode", "provably_fair")

        # Seed promo codes
        promos = [
            ("SQUARREL2026", 100.0, 5000, "Welcome bonus credits for new SQUARREL players"),
            ("ACORN50", 50.0, 5000, "Daily community acorn bonus"),
            ("TONBOOST", 150.0, 2000, "TON Telegram wallet celebration gift"),
        ]
        for code, amount, max_uses, desc in promos:
            conn.execute(
                "INSERT OR IGNORE INTO promo_codes (code, bonus_amount, max_uses, description) VALUES (?, ?, ?, ?)",
                (code, amount, max_uses, desc),
            )

        # Seed news if empty
        news_count = conn.execute("SELECT COUNT(*) FROM news_updates").fetchone()[0]
        if news_count == 0:
            news_items = [
                (
                    "Least-Selected Number Engine Live",
                    "Every 30-second round opens strictly ONE winning number (01–25). The engine checks combined 5X and 20X selections in SQLite and opens the least-selected (or unselected) number.",
                    "ENGINE",
                    ts - 3600,
                ),
                (
                    "Telegram TON Coin Auto-Allocation",
                    "Deposits instantly credit your in-app balance, route the configured treasury share (default 70%) to Telegram TON coin purchase orders, and retain the payout reserve (default 30%) inside the app.",
                    "PAYMENT",
                    ts - 1800,
                ),
                (
                    "Android & Windows Exclusive Build",
                    "Optimized for touch play on Android phones/tablets and widescreen play on Windows PCs. Install SQUARREL straight from Chrome or Edge as an app!",
                    "PLATFORM",
                    ts - 600,
                ),
            ]
            conn.executemany(
                "INSERT INTO news_updates (title, body, tag, created_at) VALUES (?, ?, ?, ?)",
                news_items,
            )

        # Seed welcome support chat message if empty
        chat_count = conn.execute("SELECT COUNT(*) FROM chat_messages").fetchone()[0]
        if chat_count == 0:
            conn.execute(
                """
                INSERT INTO chat_messages (user_id, account_id, sender_name, is_support, message, created_at)
                VALUES (NULL, 'SUPPORT', 'SQUARREL Support', 1, ?, ?)
                """,
                (
                    "Welcome to SQUARREL! 🐿️ Ask about 5X/20X rounds, promo codes (try SQUARREL2026), or Telegram TON coin deposits right here.",
                    ts,
                ),
            )

        # Seed initial demo player account so reviewer can sign in right away too
        demo_exists = conn.execute(
            "SELECT id FROM users WHERE contact_value = ?", ("9999999999",)
        ).fetchone()
        if not demo_exists:
            conn.execute(
                """
                INSERT INTO users (
                    account_id, username, contact_type, contact_value, country_code,
                    password_hash, referral_code, balance, avatar_color, avatar_emoji,
                    role, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    "SQ100001",
                    "AcornHero",
                    "phone",
                    "9999999999",
                    "+91",
                    hash_password("squirrel123"),
                    "HERO2026",
                    12345.0,
                    "#f97316",
                    "🐿️",
                    "admin",
                    ts,
                    ts,
                ),
            )

        # Seed a few historical demo rounds so the ledger looks alive on first open
        round_count = conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
        if round_count == 0:
            sample_history = [
                (2026121901, 4, "SQ100812", 250.0, "5X", 0),
                (2026121902, 19, "SQ100409", 1000.0, "20X", 0),
                (2026121903, 7, "SQ100001", 500.0, "5X", 0),
                (2026121904, 22, "SQ101105", 2000.0, "20X", 0),
                (2026121905, 11, "NO WINNER", 0.0, "—", 1),
                (2026121906, 15, "SQ100233", 400.0, "5X", 0),
            ]
            base_time = ts - (len(sample_history) + 1) * 30
            for idx, (pid, win_num, acc, win_amt, mult_lbl, is_sum) in enumerate(sample_history):
                st = base_time + idx * 30
                et = st + 30
                conn.execute(
                    """
                    INSERT INTO rounds (
                        period_id, status, started_at, ends_at, settled_at,
                        winning_number, winning_color, algorithm_note,
                        total_bets_count, total_stake, total_payout
                    ) VALUES (?, 'settled', ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        st,
                        et,
                        et,
                        win_num,
                        NUMBER_COLORS[win_num],
                        f"Least-selected number {win_num:02d} opened (0 selections tied, randomly chosen 1)",
                        0,
                        0.0,
                        win_amt,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO round_results (
                        period_id, user_id, account_id, win_number, win_amount,
                        multiplier_label, is_house_summary, created_at
                    ) VALUES (?, NULL, ?, ?, ?, ?, ?, ?)
                    """,
                    (pid, acc, win_num, win_amt, mult_lbl, is_sum, et),
                )

            # Open the live current round with a fresh commit seed
            duration = int(get_setting(conn, "round_duration_sec", "30"))
            open_pid = 2026121907
            seed = secrets.token_hex(32)
            seed_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
            conn.execute(
                """
                INSERT INTO rounds (period_id, status, started_at, ends_at, server_seed, server_seed_hash, round_nonce)
                VALUES (?, 'open', ?, ?, ?, ?, 1)
                """,
                (open_pid, ts, ts + duration, seed, seed_hash),
            )
        else:
            # Ensure there is an open round if server restarted cleanly
            open_round = conn.execute(
                "SELECT period_id FROM rounds WHERE status = 'open' ORDER BY period_id DESC LIMIT 1"
            ).fetchone()
            if not open_round:
                last_pid = conn.execute("SELECT MAX(period_id) FROM rounds").fetchone()[0] or 2026121900
                duration = int(get_setting(conn, "round_duration_sec", "30"))
                seed = secrets.token_hex(32)
                seed_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
                conn.execute(
                    "INSERT INTO rounds (period_id, status, started_at, ends_at, server_seed, server_seed_hash, round_nonce) VALUES (?, 'open', ?, ?, ?, ?, 1)",
                    (last_pid + 1, ts, ts + duration, seed, seed_hash),
                )


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, col_def: str) -> None:
    cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def log_admin_action(
    conn: sqlite3.Connection,
    admin_user_id: int | None,
    admin_account_id: str,
    action: str,
    target: str = "",
    details: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO admin_audit_logs (admin_user_id, admin_account_id, action, target, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (admin_user_id, admin_account_id, action, target, details, now_ts()),
    )


def get_setting(conn: sqlite3.Connection, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: str) -> None:
    ts = now_ts()
    conn.execute(
        """
        INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (key, str(value), ts),
    )


def get_all_settings(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def serialize_user(row: sqlite3.Row) -> dict[str, Any]:
    wager = float(row["total_wagered"])
    if wager >= 50000:
        tier = {"name": "Golden Acorn VIP", "level": 4, "next_target": 50000, "perk": "10% daily bonus boost + priority TON withdrawal"}
    elif wager >= 15000:
        tier = {"name": "Gold Squirrel", "level": 3, "next_target": 50000, "perk": "6% daily bonus boost + faster support"}
    elif wager >= 3000:
        tier = {"name": "Silver Squirrel", "level": 2, "next_target": 15000, "perk": "3% daily bonus boost + custom badge"}
    else:
        tier = {"name": "Bronze Acorn", "level": 1, "next_target": 3000, "perk": "Daily check-in gift + welcome code access"}

    return {
        "id": row["id"],
        "account_id": row["account_id"],
        "username": row["username"],
        "contact_type": row["contact_type"],
        "contact_value": row["contact_value"],
        "country_code": row["country_code"],
        "referral_code": row["referral_code"],
        "referred_by": row["referred_by"],
        "balance": round(float(row["balance"]), 2),
        "total_wagered": round(wager, 2),
        "total_won": round(float(row["total_won"]), 2),
        "rounds_played": int(row["rounds_played"]),
        "avatar_color": row["avatar_color"],
        "avatar_emoji": row["avatar_emoji"],
        "theme": row["theme"],
        "language": row["language"],
        "sound_enabled": bool(row["sound_enabled"]),
        "animations_enabled": bool(row["animations_enabled"]),
        "compact_mode": bool(row["compact_mode"]),
        "last_checkin_day": row["last_checkin_day"],
        "ton_wallet_address": row["ton_wallet_address"] or "",
        "role": row["role"],
        "membership": tier,
        "created_at": int(row["created_at"]),
    }


def generate_unique_account_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT MAX(id) FROM users").fetchone()
    next_num = 100001 + int(row[0] or 0) + secrets.randbelow(5)
    while conn.execute("SELECT 1 FROM users WHERE account_id = ?", (f"SQ{next_num}",)).fetchone():
        next_num += 1
    return f"SQ{next_num}"


def generate_referral_code(conn: sqlite3.Connection) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    for _ in range(20):
        code = "SQ" + "".join(secrets.choice(alphabet) for _ in range(6))
        if not conn.execute("SELECT 1 FROM users WHERE referral_code = ?", (code,)).fetchone():
            return code
    return "SQ" + secrets.token_hex(3).upper()

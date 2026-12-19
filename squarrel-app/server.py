"""SQUARREL full-stack Python HTTP server (stdlib + SQLite).

Includes:
- Provably Fair Commit-Reveal RNG round engine
- TON Connect 2.0 Testnet payment adapter + Telegram Bot webhook
- Role-based Admin Panel API with full audit logging
- Rate limiting, security headers, .env loading, and online SQLite backup

Run:
    python server.py
"""

from __future__ import annotations

import collections
import datetime
import json
import mimetypes
import os
import re
import secrets
import threading
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from env_loader import load_dotenv

load_dotenv()

from backup_db import create_backup  # noqa: E402
from db import (  # noqa: E402
    BASE_DIR,
    NUMBER_COLORS,
    generate_referral_code,
    generate_unique_account_id,
    get_db,
    get_setting,
    hash_password,
    init_db,
    log_admin_action,
    now_ts,
    serialize_user,
    set_setting,
    verify_password,
)
from engine import RoundScheduler, settle_round_and_advance, verify_round_result  # noqa: E402
from payment_api import (  # noqa: E402
    confirm_ton_order_webhook,
    get_treasury_summary,
    process_deposit,
    process_withdrawal,
    verify_webhook_signature,
)
from ton_connect import (  # noqa: E402
    confirm_ton_connect_order,
    create_ton_connect_order,
    get_ton_config,
)

STATIC_DIR = BASE_DIR / "static"
SESSION_TTL_SEC = 60 * 60 * 24 * 14  # 14 days
COOKIE_NAME = "squarrel_session"

mimetypes.add_type("application/manifest+json", ".json")
mimetypes.add_type("image/svg+xml", ".svg")
mimetypes.add_type("application/javascript", ".js")

# Simple sliding-window in-memory rate limiter (ip, bucket) -> deque[timestamps]
_rl_lock = threading.Lock()
_rl_hits: dict[tuple[str, str], collections.deque[float]] = {}


def _check_rate_limit(ip: str, bucket: str, max_hits: int, window_sec: int = 60) -> bool:
    now = time.monotonic()
    key = (ip, bucket)
    with _rl_lock:
        q = _rl_hits.setdefault(key, collections.deque())
        cutoff = now - window_sec
        while q and q[0] < cutoff:
            q.popleft()
        if len(q) >= max_hits:
            return False
        q.append(now)
        return True


def _clean_phone(val: str) -> str:
    return re.sub(r"\D+", "", val or "")


def _clean_email(val: str) -> str:
    return (val or "").strip().lower()


def _create_session(conn, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    ts = now_ts()
    conn.execute(
        "INSERT INTO sessions (token, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (token, user_id, ts, ts + SESSION_TTL_SEC),
    )
    return token


def _get_live_state(current_user: dict[str, Any] | None = None, filter_mode: str = "all") -> dict[str, Any]:
    settle_round_and_advance()
    ts = now_ts()

    with get_db() as conn:
        open_round = conn.execute(
            "SELECT * FROM rounds WHERE status = 'open' ORDER BY period_id DESC LIMIT 1"
        ).fetchone()

        if open_round:
            pid = int(open_round["period_id"])
            remaining = max(0, int(open_round["ends_at"]) - ts)
            ends_at = int(open_round["ends_at"])
            started_at = int(open_round["started_at"])
            duration = max(1, ends_at - started_at)
            seed_hash = open_round["server_seed_hash"] or ""
            round_nonce = int(open_round["round_nonce"] or 1)
        else:
            pid = 2026121907
            remaining = 30
            ends_at = ts + 30
            duration = 30
            seed_hash = ""
            round_nonce = 1

        agg = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(amount), 0) FROM bets WHERE period_id = ?",
            (pid,),
        ).fetchone()
        active_bets_count = int(agg[0])
        active_pool_inr = round(float(agg[1]), 2)

        my_active_bets: list[dict[str, Any]] = []
        if current_user:
            rows = conn.execute(
                """
                SELECT id, number, multiplier, amount, potential_win, created_at
                FROM bets WHERE period_id = ? AND user_id = ? ORDER BY id DESC
                """,
                (pid, current_user["id"]),
            ).fetchall()
            my_active_bets = [dict(r) for r in rows]

        recent_rounds_rows = conn.execute(
            """
            SELECT period_id, winning_number, winning_color, algorithm_note,
                   server_seed_hash, server_seed, round_nonce, rng_digest,
                   total_bets_count, total_stake, total_payout, settled_at
            FROM rounds WHERE status = 'settled' ORDER BY period_id DESC LIMIT 18
            """
        ).fetchall()
        recent_rounds = [dict(r) for r in recent_rounds_rows]

        if filter_mode == "winners":
            ledger_rows = conn.execute(
                """
                SELECT period_id, account_id, win_number, win_amount, multiplier_label, is_house_summary, created_at
                FROM round_results WHERE is_house_summary = 0 ORDER BY id DESC LIMIT 40
                """
            ).fetchall()
        elif filter_mode == "mine" and current_user:
            ledger_rows = conn.execute(
                """
                SELECT period_id, account_id, win_number, win_amount, multiplier_label, 0 AS is_house_summary, created_at
                FROM round_results WHERE user_id = ? OR account_id = ? ORDER BY id DESC LIMIT 40
                """,
                (current_user["id"], current_user["account_id"]),
            ).fetchall()
        else:
            ledger_rows = conn.execute(
                """
                SELECT period_id, account_id, win_number, win_amount, multiplier_label, is_house_summary, created_at
                FROM round_results ORDER BY id DESC LIMIT 40
                """
            ).fetchall()

        results = [dict(r) for r in ledger_rows]

        freq_rows = conn.execute(
            """
            SELECT winning_number, COUNT(*) AS hits FROM (
                SELECT winning_number FROM rounds WHERE status = 'settled' ORDER BY period_id DESC LIMIT 50
            ) GROUP BY winning_number
            """
        ).fetchall()
        freq = {str(n).zfill(2): 0 for n in range(1, 26)}
        for fr in freq_rows:
            if fr["winning_number"] is not None:
                freq[f"{int(fr['winning_number']):02d}"] = int(fr["hits"])

        payout_reserve = round(float(get_setting(conn, "payout_reserve", "15000.0")), 2)
        ton_split = float(get_setting(conn, "ton_split_percent", "70"))
        ton_rate = float(get_setting(conn, "ton_rate_inr", "480.0"))
        total_ton_purchased = round(float(get_setting(conn, "total_ton_purchased", "0.0")), 4)

    return {
        "server_time": ts,
        "period_id": pid,
        "period_display": f"{pid:010d}",
        "remaining_sec": remaining,
        "ends_at": ends_at,
        "round_duration_sec": duration,
        "algorithm_mode": "provably_fair",
        "current_seed_hash": seed_hash,
        "round_nonce": round_nonce,
        "active_bets_count": active_bets_count,
        "active_pool_inr": active_pool_inr,
        "my_active_bets": my_active_bets,
        "last_settled": recent_rounds[0] if recent_rounds else None,
        "recent_rounds": recent_rounds,
        "ledger": results,
        "number_frequency": freq,
        "treasury": {
            "payout_reserve": payout_reserve,
            "ton_split_percent": ton_split,
            "reserve_split_percent": round(100.0 - ton_split, 2),
            "ton_rate_inr": ton_rate,
            "total_ton_purchased": total_ton_purchased,
            "ton_network": os.environ.get("TON_NETWORK", "testnet"),
            "ton_verify_mode": os.environ.get("TON_VERIFY_MODE", "simulation"),
        },
        "user": current_user,
    }


def _safe_join_static(rel_path: str) -> Path | None:
    rel = rel_path.lstrip("/").replace("\\", "/")
    if not rel or rel == "/":
        rel = "index.html"
    candidate = (STATIC_DIR / rel).resolve()
    try:
        candidate.relative_to(STATIC_DIR.resolve())
    except ValueError:
        return None
    if candidate.is_file():
        return candidate
    return None


class SquarrelHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        if os.environ.get("SQUARREL_VERBOSE") == "1":
            super().log_message(fmt, *args)

    def _client_ip(self) -> str:
        fwd = self.headers.get("X-Forwarded-For", "")
        if fwd:
            return fwd.split(",")[0].strip()
        return self.client_address[0] if self.client_address else "unknown"

    def _apply_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")

    def _send_json(self, payload: dict[str, Any], status: int = 200, extra_headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._apply_security_headers()
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, message: str, status: int = 400) -> None:
        self._send_json({"ok": False, "error": message}, status=status)

    def _read_raw_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length <= 0:
            return b""
        if length > 2 * 1024 * 1024:
            raise ValueError("Request body too large.")
        return self.rfile.read(length)

    def _read_json(self) -> dict[str, Any]:
        raw = self._read_raw_body()
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            raise ValueError("Invalid JSON request body.")
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _extract_token(self) -> str | None:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip() or None
        cookie_header = self.headers.get("Cookie", "")
        if cookie_header:
            c = SimpleCookie()
            try:
                c.load(cookie_header)
            except Exception:
                return None
            if COOKIE_NAME in c:
                return c[COOKIE_NAME].value.strip() or None
        return None

    def _get_current_user(self) -> dict[str, Any] | None:
        token = self._extract_token()
        if not token:
            return None
        ts = now_ts()
        with get_db() as conn:
            row = conn.execute(
                """
                SELECT u.* FROM sessions s
                JOIN users u ON u.id = s.user_id
                WHERE s.token = ? AND s.expires_at > ?
                """,
                (token, ts),
            ).fetchone()
            return serialize_user(row) if row else None

    def _require_user(self) -> dict[str, Any] | None:
        u = self._get_current_user()
        if not u:
            self._send_error_json("Please log in to continue.", status=401)
            return None
        return u

    def _require_admin(self) -> dict[str, Any] | None:
        u = self._require_user()
        if not u:
            return None
        if u.get("role") != "admin":
            self._send_error_json("Admin access required.", status=403)
            return None
        return u

    def _session_cookie_header(self, token: str, max_age: int = SESSION_TTL_SEC) -> str:
        secure = "; Secure" if os.environ.get("SQUARREL_SECURE_COOKIE") == "1" else ""
        return f"{COOKIE_NAME}={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}{secure}"

    def _serve_static(self, path: str) -> None:
        # Dynamic TON Connect manifest matching current Host header (works on localhost, LAN, or HTTPS domain)
        if path == "/tonconnect-manifest.json":
            host = self.headers.get("Host", "localhost:8080")
            proto = "https" if self.headers.get("X-Forwarded-Proto") == "https" else "http"
            origin = f"{proto}://{host}"
            manifest = {
                "url": origin,
                "name": "SQUARREL Live Arena (Testnet)",
                "iconUrl": f"{origin}/assets/icon-192.png",
                "termsOfUseUrl": f"{origin}/",
                "privacyPolicyUrl": f"{origin}/",
            }
            self._send_json(manifest, extra_headers={"Access-Control-Allow-Origin": "*"})
            return

        target = _safe_join_static(path)
        if not target:
            if "." not in Path(path).name:
                target = _safe_join_static("index.html")
        if not target:
            self.send_response(404)
            self.send_header("Content-Type", "text/plain")
            self._apply_security_headers()
            self.end_headers()
            self.wfile.write(b"Not Found")
            return

        content = target.read_bytes()
        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
            ctype = f"{ctype}; charset=utf-8"

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        cache = "no-cache" if target.suffix in (".html", ".js", ".css") else "public, max-age=86400"
        self.send_header("Cache-Control", cache)
        self._apply_security_headers()
        self.end_headers()
        self.wfile.write(content)

    # ── GET Routing ───────────────────────────────────────────────────────────

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if not path.startswith("/api/"):
            self._serve_static(path)
            return

        try:
            if path == "/api/health":
                self._send_json({
                    "ok": True,
                    "app": "SQUARREL",
                    "algorithm": "provably_fair",
                    "ton_network": os.environ.get("TON_NETWORK", "testnet"),
                    "colors": NUMBER_COLORS,
                })
                return

            if path == "/api/auth/me":
                self._send_json({"ok": True, "user": self._get_current_user()})
                return

            if path == "/api/game/state":
                user = self._get_current_user()
                flt = (qs.get("filter", ["all"])[0] or "all").lower()
                self._send_json({"ok": True, **_get_live_state(user, flt)})
                return

            if path.startswith("/api/game/verify/"):
                pid_str = path.rsplit("/", 1)[-1]
                if not pid_str.isdigit():
                    raise ValueError("Invalid period_id.")
                pid = int(pid_str)
                with get_db() as conn:
                    r = conn.execute("SELECT * FROM rounds WHERE period_id = ?", (pid,)).fetchone()
                    if not r:
                        self._send_error_json("Round not found.", status=404)
                        return
                    if r["status"] != "settled":
                        self._send_json({
                            "ok": True,
                            "period_id": pid,
                            "status": "open",
                            "server_seed_hash": r["server_seed_hash"],
                            "round_nonce": int(r["round_nonce"] or 1),
                            "message": "Round still open! Seed will be revealed immediately after round ends.",
                        })
                        return
                    if not r["server_seed"]:
                        self._send_json({
                            "ok": True,
                            "period_id": pid,
                            "status": "settled",
                            "winning_number": r["winning_number"],
                            "message": "Historical demo round (pre-dates commit-reveal upgrade).",
                        })
                        return
                    ver = verify_round_result(
                        r["server_seed"], r["server_seed_hash"], pid, int(r["round_nonce"] or 1)
                    )
                self._send_json({
                    "ok": True,
                    "period_id": pid,
                    "status": "settled",
                    "server_seed": r["server_seed"],
                    "round_nonce": int(r["round_nonce"] or 1),
                    **ver,
                })
                return

            if path == "/api/game/my-bets":
                user = self._require_user()
                if not user:
                    return
                with get_db() as conn:
                    rows = conn.execute(
                        """
                        SELECT id, period_id, number, multiplier, amount, potential_win, status, win_amount, created_at
                        FROM bets WHERE user_id = ? ORDER BY id DESC LIMIT 50
                        """,
                        (user["id"],),
                    ).fetchall()
                self._send_json({"ok": True, "bets": [dict(r) for r in rows]})
                return

            if path == "/api/tonconnect/config":
                self._send_json({"ok": True, **get_ton_config()})
                return

            if path == "/api/payments/summary":
                summary = get_treasury_summary()
                user = self._get_current_user()
                withdrawals: list[dict[str, Any]] = []
                if user:
                    with get_db() as conn:
                        withdrawals = [
                            dict(r)
                            for r in conn.execute(
                                """
                                SELECT withdraw_ref, amount_inr, destination_type, destination_value, status, created_at
                                FROM withdrawals WHERE user_id = ? ORDER BY id DESC LIMIT 20
                                """,
                                (user["id"],),
                            ).fetchall()
                        ]
                self._send_json({"ok": True, **summary, "my_withdrawals": withdrawals})
                return

            if path == "/api/payments/ton-orders":
                user = self._require_user()
                if not user:
                    return
                with get_db() as conn:
                    if user["role"] == "admin":
                        rows = conn.execute("SELECT * FROM ton_orders ORDER BY id DESC LIMIT 40").fetchall()
                    else:
                        rows = conn.execute(
                            "SELECT * FROM ton_orders WHERE user_id = ? ORDER BY id DESC LIMIT 30",
                            (user["id"],),
                        ).fetchall()
                self._send_json({"ok": True, "orders": [dict(r) for r in rows]})
                return

            if path == "/api/account/transactions":
                user = self._require_user()
                if not user:
                    return
                with get_db() as conn:
                    rows = conn.execute(
                        """
                        SELECT id, tx_type, amount, balance_after, description, reference_id, created_at
                        FROM transactions WHERE user_id = ? ORDER BY id DESC LIMIT 50
                        """,
                        (user["id"],),
                    ).fetchall()
                    ref_count = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE referred_by = ?", (user["referral_code"],)
                    ).fetchone()[0]
                self._send_json({"ok": True, "transactions": [dict(r) for r in rows], "referrals_count": int(ref_count)})
                return

            if path == "/api/bonus/info":
                user = self._require_user()
                if not user:
                    return
                today = datetime.date.today().isoformat()
                with get_db() as conn:
                    promos = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT code, bonus_amount, description FROM promo_codes WHERE active = 1"
                        ).fetchall()
                    ]
                    used = {
                        r["code"]
                        for r in conn.execute(
                            "SELECT code FROM promo_redemptions WHERE user_id = ?", (user["id"],)
                        ).fetchall()
                    }
                    for p in promos:
                        p["redeemed"] = p["code"] in used
                    ref_count = conn.execute(
                        "SELECT COUNT(*) FROM users WHERE referred_by = ?", (user["referral_code"],)
                    ).fetchone()[0]
                self._send_json({
                    "ok": True,
                    "today": today,
                    "checked_in_today": user["last_checkin_day"] == today,
                    "referral_code": user["referral_code"],
                    "referrals_count": int(ref_count),
                    "promos": promos,
                })
                return

            if path == "/api/news":
                with get_db() as conn:
                    items = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT id, title, body, tag, created_at FROM news_updates ORDER BY id DESC LIMIT 20"
                        ).fetchall()
                    ]
                self._send_json({"ok": True, "news": items})
                return

            if path == "/api/chat":
                with get_db() as conn:
                    msgs = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT id, account_id, sender_name, is_support, message, created_at FROM chat_messages ORDER BY id DESC LIMIT 50"
                        ).fetchall()
                    ]
                msgs.reverse()
                self._send_json({"ok": True, "messages": msgs})
                return

            if path == "/api/feedback":
                user = self._require_user()
                if not user:
                    return
                with get_db() as conn:
                    if user["role"] == "admin":
                        items = [
                            dict(r)
                            for r in conn.execute(
                                "SELECT id, account_id, rating, category, message, created_at FROM feedback ORDER BY id DESC LIMIT 40"
                            ).fetchall()
                        ]
                    else:
                        items = [
                            dict(r)
                            for r in conn.execute(
                                "SELECT id, rating, category, message, created_at FROM feedback WHERE user_id = ? ORDER BY id DESC LIMIT 20",
                                (user["id"],),
                            ).fetchall()
                        ]
                self._send_json({"ok": True, "feedback": items})
                return

            # ── Admin Panel GET Endpoints (Strictly role == 'admin') ─────────
            if path == "/api/admin/overview":
                self._handle_admin_overview()
                return
            if path == "/api/admin/users":
                self._handle_admin_users(qs.get("q", [""])[0] or "")
                return
            if path == "/api/admin/withdrawals":
                self._handle_admin_withdrawals()
                return
            if path == "/api/admin/rounds":
                self._handle_admin_rounds()
                return
            if path == "/api/admin/ton-orders":
                self._handle_admin_ton_orders()
                return
            if path == "/api/admin/audit-logs":
                self._handle_admin_audit_logs()
                return

            self._send_error_json("API endpoint not found.", status=404)
        except ValueError as exc:
            self._send_error_json(str(exc), status=400)
        except Exception as exc:
            self._send_error_json(str(exc), status=500)

    # ── POST Routing ──────────────────────────────────────────────────────────

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        ip = self._client_ip()

        try:
            # Rate limit auth & payment routes
            if path in ("/api/auth/login", "/api/auth/signup", "/api/auth/forgot-password"):
                if not _check_rate_limit(ip, "auth", max_hits=30, window_sec=60):
                    self._send_error_json("Too many attempts. Please wait a minute.", status=429)
                    return
            if path in ("/api/payments/deposit", "/api/payments/withdraw", "/api/tonconnect/create-intent", "/api/tonconnect/confirm"):
                if not _check_rate_limit(ip, "pay", max_hits=40, window_sec=60):
                    self._send_error_json("Too many payment requests. Please slow down.", status=429)
                    return

            if path == "/api/payments/telegram-webhook":
                self._handle_telegram_webhook()
                return

            data = self._read_json()

            if path == "/api/auth/signup":
                self._handle_signup(data)
                return
            if path == "/api/auth/login":
                self._handle_login(data)
                return
            if path == "/api/auth/logout":
                self._handle_logout()
                return
            if path == "/api/auth/forgot-password":
                self._handle_forgot_password(data)
                return
            if path == "/api/auth/reset-password":
                self._handle_reset_password(data)
                return

            if path == "/api/game/bet":
                self._handle_place_bet(data)
                return
            if path == "/api/game/verify":
                res = verify_round_result(
                    server_seed=str(data.get("server_seed", "")).strip(),
                    published_hash=str(data.get("published_hash", "")).strip(),
                    period_id=int(data.get("period_id", 0)),
                    nonce=int(data.get("round_nonce", 1)),
                )
                self._send_json({"ok": True, **res})
                return
            if path == "/api/game/settle-now":
                user = self._require_user()
                if not user:
                    return
                res = settle_round_and_advance(force=True)
                self._send_json({"ok": True, "settled": res, "state": _get_live_state(user)})
                return

            # TON Connect 2.0 Testnet endpoints
            if path == "/api/tonconnect/create-intent":
                user = self._require_user()
                if not user:
                    return
                intent = create_ton_connect_order(
                    user_id=user["id"],
                    amount_inr=float(data.get("amount", 0)),
                    sender_wallet=str(data.get("sender_wallet", "")),
                    idempotency_key=str(data.get("idempotency_key", "")),
                )
                self._send_json({"ok": True, **intent})
                return

            if path == "/api/tonconnect/confirm":
                user = self._require_user()
                if not user:
                    return
                res = confirm_ton_connect_order(
                    user_id=user["id"],
                    order_ref=str(data.get("order_ref", "")),
                    tx_hash=str(data.get("tx_hash", "")),
                    boc_hash=str(data.get("boc_hash", "")),
                    sender_wallet=str(data.get("sender_wallet", "")),
                )
                with get_db() as conn:
                    fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
                self._send_json({"ok": True, **res, "user": fresh})
                return

            if path == "/api/payments/deposit":
                user = self._require_user()
                if not user:
                    return
                res = process_deposit(
                    user_id=user["id"],
                    amount_inr=float(data.get("amount", 0)),
                    payment_method=str(data.get("method", "TON Connect / Telegram")),
                    ton_wallet_address=str(data.get("ton_wallet_address", "")),
                )
                with get_db() as conn:
                    fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
                self._send_json({"ok": True, **res, "user": fresh})
                return

            if path == "/api/payments/withdraw":
                user = self._require_user()
                if not user:
                    return
                res = process_withdrawal(
                    user_id=user["id"],
                    amount_inr=float(data.get("amount", 0)),
                    destination_type=str(data.get("destination_type", "TON Wallet")),
                    destination_value=str(data.get("destination_value", "")),
                )
                with get_db() as conn:
                    fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
                self._send_json({"ok": True, **res, "user": fresh})
                return

            if path == "/api/payments/config":
                admin = self._require_admin()
                if not admin:
                    return
                self._handle_admin_settings(data, admin)
                return

            if path == "/api/profile/update":
                self._handle_profile_update(data)
                return
            if path == "/api/bonus/checkin":
                self._handle_daily_checkin()
                return
            if path == "/api/bonus/redeem":
                self._handle_redeem_promo(data)
                return
            if path == "/api/chat":
                self._handle_chat_post(data)
                return
            if path == "/api/feedback":
                self._handle_feedback_post(data)
                return

            # ── Admin Panel POST Endpoints ───────────────────────────────────
            if path == "/api/admin/users/adjust-balance":
                admin = self._require_admin()
                if not admin:
                    return
                self._handle_admin_adjust_balance(data, admin)
                return
            if path == "/api/admin/users/set-role":
                admin = self._require_admin()
                if not admin:
                    return
                self._handle_admin_set_role(data, admin)
                return
            if path == "/api/admin/withdrawals/decide":
                admin = self._require_admin()
                if not admin:
                    return
                self._handle_admin_withdrawal_decide(data, admin)
                return
            if path == "/api/admin/ton-orders/confirm":
                admin = self._require_admin()
                if not admin:
                    return
                res = confirm_ton_connect_order(
                    user_id=None,
                    order_ref=str(data.get("order_ref", "")),
                    tx_hash=str(data.get("tx_hash", "")),
                    bypass_owner_check=True,
                )
                with get_db() as conn:
                    log_admin_action(conn, admin["id"], admin["account_id"], "confirm_ton_order", res["order_ref"], res.get("message", ""))
                self._send_json({"ok": True, **res})
                return
            if path == "/api/admin/settings":
                admin = self._require_admin()
                if not admin:
                    return
                self._handle_admin_settings(data, admin)
                return
            if path == "/api/admin/backup":
                admin = self._require_admin()
                if not admin:
                    return
                bpath = create_backup()
                with get_db() as conn:
                    log_admin_action(conn, admin["id"], admin["account_id"], "sqlite_backup", bpath.name, f"{bpath.stat().st_size} bytes")
                self._send_json({"ok": True, "backup_file": bpath.name, "size_bytes": bpath.stat().st_size})
                return

            self._send_error_json("API endpoint not found.", status=404)
        except ValueError as exc:
            self._send_error_json(str(exc), status=400)
        except Exception as exc:
            self._send_error_json(str(exc), status=500)

    # ── Telegram Webhook & Command Handler ───────────────────────────────────

    def _handle_telegram_webhook(self) -> None:
        raw = self._read_raw_body()
        sig = self.headers.get("X-Squarrel-Signature", "") or self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not verify_webhook_signature(raw, sig):
            self._send_error_json("Invalid webhook signature.", status=403)
            return
        data = json.loads(raw.decode("utf-8")) if raw else {}

        # Handle Telegram Bot message commands (/status <ref>, /reserve)
        msg = data.get("message")
        if isinstance(msg, dict) and msg.get("text"):
            text = str(msg["text"]).strip()
            if text.startswith("/reserve"):
                summary = get_treasury_summary()
                self._send_json({
                    "ok": True,
                    "reply": f"Payout Reserve: ₹{summary['payout_reserve']:.2f} | TON Allocated: ₹{summary['total_ton_allocated_inr']:.2f} ({summary['total_ton_purchased']:.4f} TON)",
                })
                return
            if text.startswith("/status"):
                parts = text.split()
                if len(parts) >= 2:
                    ref = parts[1].strip()
                    with get_db() as conn:
                        row = conn.execute("SELECT order_ref, telegram_status, gross_amount_inr, estimated_ton, tx_hash FROM ton_orders WHERE order_ref = ?", (ref,)).fetchone()
                    if not row:
                        self._send_json({"ok": True, "reply": f"Order {ref} not found."})
                    else:
                        self._send_json({"ok": True, "reply": f"Order {row['order_ref']}: {row['telegram_status']} | ₹{row['gross_amount_inr']:.2f} | {row['estimated_ton']:.4f} TON"})
                    return
            self._send_json({"ok": True, "reply": "Commands: /reserve, /status <ORDER_REF>"})
            return

        order_ref = str(data.get("order_ref", "")).strip()
        tx_hash = str(data.get("tx_hash", "")).strip()
        if order_ref.startswith("TONC-"):
            res = confirm_ton_connect_order(None, order_ref, tx_hash, bypass_owner_check=True)
            self._send_json({"ok": True, **res})
            return
        res = confirm_ton_order_webhook(order_ref, tx_hash)
        self._send_json({"ok": True, **res})

    # ── Admin Panel Handlers ──────────────────────────────────────────────────

    def _handle_admin_overview(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        with get_db() as conn:
            total_users = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            total_bets = int(conn.execute("SELECT COUNT(*) FROM bets").fetchone()[0])
            total_wagered = round(float(conn.execute("SELECT COALESCE(SUM(amount), 0) FROM bets").fetchone()[0]), 2)
            total_payout = round(float(conn.execute("SELECT COALESCE(SUM(win_amount), 0) FROM bets WHERE status='won'").fetchone()[0]), 2)
            pending_withdrawals = int(conn.execute("SELECT COUNT(*) FROM withdrawals WHERE status='pending'").fetchone()[0])
            ton_orders_count = int(conn.execute("SELECT COUNT(*) FROM ton_orders").fetchone()[0])
            confirmed_ton_orders = int(conn.execute("SELECT COUNT(*) FROM ton_orders WHERE telegram_status='confirmed'").fetchone()[0])
            total_feedback = int(conn.execute("SELECT COUNT(*) FROM feedback").fetchone()[0])
            open_round = conn.execute("SELECT period_id, server_seed_hash, ends_at FROM rounds WHERE status='open' ORDER BY period_id DESC LIMIT 1").fetchone()
            settings = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM app_settings").fetchall()}

        self._send_json({
            "ok": True,
            "kpis": {
                "total_users": total_users,
                "total_bets": total_bets,
                "total_wagered": total_wagered,
                "total_payout": total_payout,
                "pending_withdrawals": pending_withdrawals,
                "ton_orders_count": ton_orders_count,
                "confirmed_ton_orders": confirmed_ton_orders,
                "total_feedback": total_feedback,
                "payout_reserve": float(settings.get("payout_reserve", 15000)),
                "total_ton_allocated_inr": float(settings.get("total_ton_allocated_inr", 0)),
                "total_ton_purchased": float(settings.get("total_ton_purchased", 0)),
            },
            "open_round": dict(open_round) if open_round else None,
            "settings": settings,
            "ton_config": get_ton_config(),
        })

    def _handle_admin_users(self, query: str) -> None:
        admin = self._require_admin()
        if not admin:
            return
        q = f"%{query.strip()}%"
        with get_db() as conn:
            if query.strip():
                rows = conn.execute(
                    """
                    SELECT id, account_id, username, contact_type, contact_value, country_code,
                           balance, total_wagered, total_won, rounds_played, role, ton_wallet_address, created_at
                    FROM users
                    WHERE account_id LIKE ? OR username LIKE ? OR contact_value LIKE ?
                    ORDER BY id DESC LIMIT 100
                    """,
                    (q, q, q),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, account_id, username, contact_type, contact_value, country_code,
                           balance, total_wagered, total_won, rounds_played, role, ton_wallet_address, created_at
                    FROM users ORDER BY id DESC LIMIT 100
                    """
                ).fetchall()
        self._send_json({"ok": True, "users": [dict(r) for r in rows]})

    def _handle_admin_adjust_balance(self, data: dict[str, Any], admin: dict[str, Any]) -> None:
        target_acc = str(data.get("account_id", "")).strip().upper()
        delta = round(float(data.get("amount", 0)), 2)
        reason = str(data.get("reason", "Admin balance adjustment")).strip()[:160]
        if delta == 0:
            raise ValueError("Adjustment amount cannot be zero.")
        ts = now_ts()
        with get_db() as conn:
            u = conn.execute("SELECT id, account_id, balance FROM users WHERE account_id = ?", (target_acc,)).fetchone()
            if not u:
                raise ValueError(f"Account {target_acc} not found.")
            new_bal = round(float(u["balance"]) + delta, 2)
            if new_bal < 0:
                raise ValueError("Cannot reduce balance below ₹0.")
            conn.execute("UPDATE users SET balance = ?, updated_at = ? WHERE id = ?", (new_bal, ts, u["id"]))
            conn.execute(
                """
                INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
                VALUES (?, ?, 'admin_adjust', ?, ?, ?, ?, ?)
                """,
                (u["id"], u["account_id"], delta, new_bal, reason, admin["account_id"], ts),
            )
            log_admin_action(conn, admin["id"], admin["account_id"], "adjust_balance", target_acc, f"{delta:+.2f} ({reason}) -> ₹{new_bal:.2f}")
        self._send_json({"ok": True, "account_id": target_acc, "new_balance": new_bal})

    def _handle_admin_set_role(self, data: dict[str, Any], admin: dict[str, Any]) -> None:
        target_acc = str(data.get("account_id", "")).strip().upper()
        new_role = str(data.get("role", "player")).strip().lower()
        if new_role not in ("player", "admin"):
            raise ValueError("Role must be player or admin.")
        with get_db() as conn:
            u = conn.execute("SELECT id, account_id FROM users WHERE account_id = ?", (target_acc,)).fetchone()
            if not u:
                raise ValueError("Account not found.")
            conn.execute("UPDATE users SET role = ?, updated_at = ? WHERE id = ?", (new_role, now_ts(), u["id"]))
            log_admin_action(conn, admin["id"], admin["account_id"], "set_role", target_acc, f"role -> {new_role}")
        self._send_json({"ok": True, "account_id": target_acc, "role": new_role})

    def _handle_admin_withdrawals(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        with get_db() as conn:
            rows = conn.execute("SELECT * FROM withdrawals ORDER BY id DESC LIMIT 100").fetchall()
        self._send_json({"ok": True, "withdrawals": [dict(r) for r in rows]})

    def _handle_admin_withdrawal_decide(self, data: dict[str, Any], admin: dict[str, Any]) -> None:
        wref = str(data.get("withdraw_ref", "")).strip()
        decision = str(data.get("decision", "")).strip().lower()
        if decision not in ("approved", "rejected"):
            raise ValueError("Decision must be approved or rejected.")
        ts = now_ts()
        with get_db() as conn:
            w = conn.execute("SELECT * FROM withdrawals WHERE withdraw_ref = ?", (wref,)).fetchone()
            if not w:
                raise ValueError("Withdrawal not found.")
            if w["status"] != "pending":
                raise ValueError(f"Withdrawal already {w['status']}.")
            conn.execute("UPDATE withdrawals SET status = ? WHERE withdraw_ref = ?", (decision, wref))
            if decision == "rejected":
                amt = float(w["amount_inr"])
                conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE id = ?", (amt, ts, w["user_id"]))
                bal_after = float(conn.execute("SELECT balance FROM users WHERE id = ?", (w["user_id"],)).fetchone()["balance"])
                conn.execute(
                    """
                    INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
                    VALUES (?, ?, 'refund', ?, ?, ?, ?, ?)
                    """,
                    (w["user_id"], w["account_id"], amt, round(bal_after, 2), f"Refund: withdrawal {wref} rejected by admin", wref, ts),
                )
            log_admin_action(conn, admin["id"], admin["account_id"], f"withdrawal_{decision}", wref, f"₹{float(w['amount_inr']):.2f} ({w['account_id']})")
        self._send_json({"ok": True, "withdraw_ref": wref, "status": decision})

    def _handle_admin_rounds(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT period_id, status, winning_number, winning_color, server_seed_hash, server_seed,
                       round_nonce, rng_digest, total_bets_count, total_stake, total_payout, started_at, settled_at
                FROM rounds ORDER BY period_id DESC LIMIT 40
                """
            ).fetchall()
        self._send_json({"ok": True, "rounds": [dict(r) for r in rows]})

    def _handle_admin_ton_orders(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        with get_db() as conn:
            rows = conn.execute(
                """
                SELECT order_ref, idempotency_key, account_id, gross_amount_inr, ton_allocation_inr,
                       reserve_allocation_inr, estimated_ton, payment_method, network, sender_wallet,
                       tx_hash, telegram_status, telegram_response, created_at, updated_at
                FROM ton_orders ORDER BY id DESC LIMIT 60
                """
            ).fetchall()
        self._send_json({"ok": True, "orders": [dict(r) for r in rows]})

    def _handle_admin_audit_logs(self) -> None:
        admin = self._require_admin()
        if not admin:
            return
        with get_db() as conn:
            rows = conn.execute(
                "SELECT * FROM admin_audit_logs ORDER BY id DESC LIMIT 80"
            ).fetchall()
        self._send_json({"ok": True, "logs": [dict(r) for r in rows]})

    def _handle_admin_settings(self, data: dict[str, Any], admin: dict[str, Any]) -> None:
        updates: dict[str, str] = {}
        with get_db() as conn:
            if "ton_split_percent" in data:
                ton_split = float(data["ton_split_percent"])
                if ton_split < 0 or ton_split > 95:
                    raise ValueError("TON split percent must be between 0 and 95.")
                set_setting(conn, "ton_split_percent", f"{ton_split:.2f}")
                set_setting(conn, "reserve_split_percent", f"{round(100.0 - ton_split, 2):.2f}")
                updates["ton_split_percent"] = f"{ton_split:.2f}"
            if "ton_rate_inr" in data:
                rate = float(data["ton_rate_inr"])
                if rate < 1 or rate > 100000:
                    raise ValueError("TON rate INR must be between 1 and 100,000.")
                set_setting(conn, "ton_rate_inr", f"{rate:.2f}")
                updates["ton_rate_inr"] = f"{rate:.2f}"
            if "round_duration_sec" in data:
                dur = int(data["round_duration_sec"])
                if dur < 10 or dur > 600:
                    raise ValueError("Round duration must be between 10 and 600 seconds.")
                set_setting(conn, "round_duration_sec", str(dur))
                updates["round_duration_sec"] = str(dur)
            if "telegram_bot_username" in data:
                bot_user = str(data["telegram_bot_username"]).strip()[:64]
                if bot_user:
                    set_setting(conn, "telegram_bot_username", bot_user)
                    set_setting(conn, "telegram_channel_url", f"https://t.me/{bot_user.lstrip('@')}")
                    updates["telegram_bot_username"] = bot_user
            if "ton_receiver_wallet" in data:
                w = str(data["ton_receiver_wallet"]).strip()[:120]
                if w:
                    set_setting(conn, "ton_receiver_wallet", w)
                    updates["ton_receiver_wallet"] = w
            if "ton_network" in data and data["ton_network"] in ("testnet", "mainnet"):
                set_setting(conn, "ton_network", data["ton_network"])
                updates["ton_network"] = data["ton_network"]
            log_admin_action(conn, admin["id"], admin["account_id"], "update_settings", "app_settings", json.dumps(updates))
        self._send_json({"ok": True, "updated": updates, **get_treasury_summary()})

    # ── Standard Player Handlers ──────────────────────────────────────────────

    def _handle_signup(self, data: dict[str, Any]) -> None:
        contact_type = str(data.get("contact_type", "phone")).strip().lower()
        if contact_type not in ("phone", "email"):
            raise ValueError("Contact type must be phone or email.")

        raw_contact = str(data.get("contact_value", "")).strip()
        country_code = str(data.get("country_code", "+91")).strip() or "+91"
        password = str(data.get("password", ""))
        sign_in_code = str(data.get("sign_in_code", "")).strip().upper()
        username = str(data.get("username", "")).strip()[:24]

        if contact_type == "phone":
            contact_value = _clean_phone(raw_contact)
            if len(contact_value) < 6 or len(contact_value) > 15:
                raise ValueError("Please enter a valid phone number.")
        else:
            contact_value = _clean_email(raw_contact)
            if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", contact_value):
                raise ValueError("Please enter a valid email address.")

        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters long.")

        ts = now_ts()
        with get_db() as conn:
            if conn.execute("SELECT id FROM users WHERE contact_value = ?", (contact_value,)).fetchone():
                raise ValueError("An account with this phone or email already exists. Please log in.")

            account_id = generate_unique_account_id(conn)
            ref_code = generate_referral_code(conn)
            display_name = username or f"Player_{account_id[-4:]}"

            start_balance = 500.0
            referred_by = None
            bonus_note = "Welcome starter balance"
            if sign_in_code:
                referrer = conn.execute(
                    "SELECT id, account_id, referral_code FROM users WHERE referral_code = ?",
                    (sign_in_code,),
                ).fetchone()
                promo = conn.execute(
                    "SELECT code, bonus_amount FROM promo_codes WHERE code = ? AND active = 1",
                    (sign_in_code,),
                ).fetchone()
                if referrer:
                    referred_by = referrer["referral_code"]
                    start_balance += 150.0
                    bonus_note = f"Welcome + Referral Sign-in Code ({sign_in_code}) bonus"
                    conn.execute("UPDATE users SET balance = balance + 100.0, updated_at = ? WHERE id = ?", (ts, referrer["id"]))
                    r_bal = float(conn.execute("SELECT balance FROM users WHERE id = ?", (referrer["id"],)).fetchone()["balance"])
                    conn.execute(
                        """
                        INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
                        VALUES (?, ?, 'referral', 100.0, ?, ?, ?, ?)
                        """,
                        (referrer["id"], referrer["account_id"], round(r_bal, 2), f"Referral reward for inviting {account_id}", account_id, ts),
                    )
                elif promo:
                    start_balance += float(promo["bonus_amount"])
                    bonus_note = f"Welcome + Sign-in Code ({promo['code']}) bonus"
                    conn.execute("UPDATE promo_codes SET used_count = used_count + 1 WHERE code = ?", (promo["code"],))
                else:
                    bonus_note = f"Welcome starter balance (code noted: {sign_in_code})"

            cur = conn.execute(
                """
                INSERT INTO users (
                    account_id, username, contact_type, contact_value, country_code,
                    password_hash, referral_code, referred_by, balance,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (account_id, display_name, contact_type, contact_value, country_code, hash_password(password), ref_code, referred_by, start_balance, ts, ts),
            )
            uid = int(cur.lastrowid)
            conn.execute(
                """
                INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
                VALUES (?, ?, 'bonus', ?, ?, ?, ?, ?)
                """,
                (uid, account_id, start_balance, start_balance, bonus_note, account_id, ts),
            )
            if sign_in_code:
                promo_check = conn.execute("SELECT code, bonus_amount FROM promo_codes WHERE code = ?", (sign_in_code,)).fetchone()
                if promo_check:
                    conn.execute(
                        "INSERT OR IGNORE INTO promo_redemptions (user_id, code, bonus_amount, created_at) VALUES (?, ?, ?, ?)",
                        (uid, promo_check["code"], promo_check["bonus_amount"], ts),
                    )

            token = _create_session(conn, uid)
            user = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (uid,)).fetchone())

        self._send_json(
            {"ok": True, "token": token, "user": user, "message": bonus_note},
            status=201,
            extra_headers={"Set-Cookie": self._session_cookie_header(token)},
        )

    def _handle_login(self, data: dict[str, Any]) -> None:
        contact_type = str(data.get("contact_type", "phone")).strip().lower()
        raw_contact = str(data.get("contact_value", "")).strip()
        password = str(data.get("password", ""))
        contact_value = _clean_phone(raw_contact) if contact_type == "phone" else _clean_email(raw_contact)
        if not contact_value or not password:
            raise ValueError("Please enter your phone/email and password.")

        with get_db() as conn:
            row = conn.execute("SELECT * FROM users WHERE contact_value = ?", (contact_value,)).fetchone()
            if not row:
                alt = _clean_email(raw_contact)
                row = conn.execute("SELECT * FROM users WHERE contact_value = ? OR account_id = ?", (alt, raw_contact.upper())).fetchone()
            if not row or not verify_password(password, row["password_hash"]):
                self._send_error_json("Invalid phone/email or password.", status=401)
                return
            token = _create_session(conn, int(row["id"]))
            user = serialize_user(row)

        self._send_json(
            {"ok": True, "token": token, "user": user},
            extra_headers={"Set-Cookie": self._session_cookie_header(token)},
        )

    def _handle_logout(self) -> None:
        token = self._extract_token()
        if token:
            with get_db() as conn:
                conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
        self._send_json({"ok": True}, extra_headers={"Set-Cookie": self._session_cookie_header("", max_age=0)})

    def _handle_forgot_password(self, data: dict[str, Any]) -> None:
        raw = str(data.get("contact_value", "")).strip()
        with get_db() as conn:
            row = conn.execute(
                "SELECT id FROM users WHERE contact_value IN (?, ?)",
                (_clean_phone(raw), _clean_email(raw)),
            ).fetchone()
            if not row:
                raise ValueError("No account found matching that phone or email.")
            code = f"{secrets.randbelow(900000) + 100000}"
            ts = now_ts()
            conn.execute(
                "INSERT INTO password_resets (user_id, reset_code, expires_at, created_at) VALUES (?, ?, ?, ?)",
                (row["id"], code, ts + 600, ts),
            )
        self._send_json({"ok": True, "message": "6-digit recovery code generated (demo preview shown below).", "demo_reset_code": code})

    def _handle_reset_password(self, data: dict[str, Any]) -> None:
        raw = str(data.get("contact_value", "")).strip()
        code = str(data.get("reset_code", "")).strip()
        new_pw = str(data.get("new_password", ""))
        if len(new_pw) < 6:
            raise ValueError("New password must be at least 6 characters.")
        ts = now_ts()
        with get_db() as conn:
            user = conn.execute(
                "SELECT id FROM users WHERE contact_value IN (?, ?)", (_clean_phone(raw), _clean_email(raw))
            ).fetchone()
            if not user:
                raise ValueError("Account not found.")
            reset_row = conn.execute(
                "SELECT id FROM password_resets WHERE user_id = ? AND reset_code = ? AND used = 0 AND expires_at > ? ORDER BY id DESC LIMIT 1",
                (user["id"], code, ts),
            ).fetchone()
            if not reset_row:
                raise ValueError("Invalid or expired reset code.")
            conn.execute("UPDATE users SET password_hash = ?, updated_at = ? WHERE id = ?", (hash_password(new_pw), ts, user["id"]))
            conn.execute("UPDATE password_resets SET used = 1 WHERE id = ?", (reset_row["id"],))
        self._send_json({"ok": True, "message": "Password updated successfully! You can now log in."})

    def _handle_place_bet(self, data: dict[str, Any]) -> None:
        user = self._require_user()
        if not user:
            return
        settle_round_and_advance()
        multiplier = int(data.get("multiplier", 0))
        if multiplier not in (5, 20):
            raise ValueError("Multiplier must be 5 or 20.")
        numbers_raw = data.get("numbers", [])
        if not isinstance(numbers_raw, list) or len(numbers_raw) == 0:
            raise ValueError("Select at least one number (01–25) first.")
        numbers = sorted({int(n) for n in numbers_raw if 1 <= int(n) <= 25})
        if not numbers:
            raise ValueError("Selected numbers must be between 01 and 25.")
        amount_per_number = round(float(data.get("amount", 0)), 2)
        if amount_per_number < 1 or amount_per_number > 100000:
            raise ValueError("Bid amount must be between ₹1 and ₹100,000.")

        total_cost = round(amount_per_number * len(numbers), 2)
        ts = now_ts()
        with get_db() as conn:
            open_round = conn.execute("SELECT * FROM rounds WHERE status = 'open' ORDER BY period_id DESC LIMIT 1").fetchone()
            if not open_round:
                raise ValueError("Round is refreshing. Please try again in a second.")
            if int(open_round["ends_at"]) - ts < 2:
                raise ValueError("Betting closed for the final 2 seconds of this round.")
            pid = int(open_round["period_id"])
            bal = float(conn.execute("SELECT balance FROM users WHERE id = ?", (user["id"],)).fetchone()["balance"])
            if bal < total_cost:
                raise ValueError(f"Insufficient balance (need ₹{total_cost:.2f}, have ₹{bal:.2f}). Deposit via TON Connect!")

            new_bal = round(bal - total_cost, 2)
            conn.execute("UPDATE users SET balance = ?, total_wagered = total_wagered + ?, updated_at = ? WHERE id = ?", (new_bal, total_cost, ts, user["id"]))
            new_reserve = round(float(get_setting(conn, "payout_reserve", "15000.0")) + total_cost, 2)
            set_setting(conn, "payout_reserve", f"{new_reserve:.2f}")

            placed = []
            for num in numbers:
                pot_win = round(amount_per_number * multiplier, 2)
                cur = conn.execute(
                    "INSERT INTO bets (period_id, user_id, account_id, number, multiplier, amount, potential_win, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                    (pid, user["id"], user["account_id"], num, multiplier, amount_per_number, pot_win, ts),
                )
                placed.append({"id": cur.lastrowid, "number": num, "multiplier": multiplier, "amount": amount_per_number, "potential_win": pot_win})

            num_lbl = ", ".join(f"{n:02d}" for n in numbers)
            conn.execute(
                "INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at) VALUES (?, ?, 'bet', ?, ?, ?, ?, ?)",
                (user["id"], user["account_id"], -total_cost, new_bal, f"Period {pid} • BET {multiplier}X on [{num_lbl}] (₹{amount_per_number:.2f} each)", f"P{pid}", ts),
            )
            fresh_user = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())

        self._send_json({"ok": True, "period_id": pid, "placed": placed, "total_cost": total_cost, "user": fresh_user, "payout_reserve": new_reserve})

    def _handle_profile_update(self, data: dict[str, Any]) -> None:
        user = self._require_user()
        if not user:
            return
        fields: list[str] = []
        params: list[Any] = []
        if "username" in data:
            name = str(data["username"]).strip()[:24]
            if len(name) < 2:
                raise ValueError("Username must be at least 2 characters.")
            fields.append("username = ?")
            params.append(name)
        if "avatar_color" in data and re.match(r"^#[0-9a-fA-F]{6}$", str(data["avatar_color"]).strip()):
            fields.append("avatar_color = ?")
            params.append(str(data["avatar_color"]).strip())
        if "avatar_emoji" in data and str(data["avatar_emoji"]).strip():
            fields.append("avatar_emoji = ?")
            params.append(str(data["avatar_emoji"]).strip()[:8])
        if "theme" in data and data["theme"] in ("classic", "forest", "gold"):
            fields.append("theme = ?")
            params.append(data["theme"])
        if "language" in data and data["language"] in ("en", "hi"):
            fields.append("language = ?")
            params.append(data["language"])
        if "sound_enabled" in data:
            fields.append("sound_enabled = ?")
            params.append(1 if data["sound_enabled"] else 0)
        if "animations_enabled" in data:
            fields.append("animations_enabled = ?")
            params.append(1 if data["animations_enabled"] else 0)
        if "compact_mode" in data:
            fields.append("compact_mode = ?")
            params.append(1 if data["compact_mode"] else 0)
        if "ton_wallet_address" in data:
            fields.append("ton_wallet_address = ?")
            params.append(str(data["ton_wallet_address"]).strip()[:120])
        if not fields:
            self._send_json({"ok": True, "user": user})
            return
        fields.append("updated_at = ?")
        params.extend([now_ts(), user["id"]])
        with get_db() as conn:
            conn.execute(f"UPDATE users SET {', '.join(fields)} WHERE id = ?", params)
            fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
        self._send_json({"ok": True, "user": fresh})

    def _handle_daily_checkin(self) -> None:
        user = self._require_user()
        if not user:
            return
        today = datetime.date.today().isoformat()
        ts = now_ts()
        with get_db() as conn:
            u = conn.execute("SELECT balance, last_checkin_day FROM users WHERE id = ?", (user["id"],)).fetchone()
            if u["last_checkin_day"] == today:
                raise ValueError("Daily acorn gift already claimed today! Come back tomorrow.")
            tier_bonus = 25.0 * int(user["membership"]["level"])
            new_bal = round(float(u["balance"]) + tier_bonus, 2)
            conn.execute("UPDATE users SET balance = ?, last_checkin_day = ?, updated_at = ? WHERE id = ?", (new_bal, today, ts, user["id"]))
            conn.execute(
                "INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at) VALUES (?, ?, 'bonus', ?, ?, ?, ?, ?)",
                (user["id"], user["account_id"], tier_bonus, new_bal, f"Daily check-in gift ({user['membership']['name']})", f"CHK-{today}", ts),
            )
            fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
        self._send_json({"ok": True, "bonus_amount": tier_bonus, "user": fresh})

    def _handle_redeem_promo(self, data: dict[str, Any]) -> None:
        user = self._require_user()
        if not user:
            return
        code = str(data.get("code", "")).strip().upper()
        if not code:
            raise ValueError("Please enter a gift or promo code.")
        ts = now_ts()
        with get_db() as conn:
            promo = conn.execute("SELECT * FROM promo_codes WHERE code = ? AND active = 1", (code,)).fetchone()
            if not promo:
                raise ValueError("Invalid or expired gift code.")
            if int(promo["used_count"]) >= int(promo["max_uses"]):
                raise ValueError("This gift code has reached its redemption limit.")
            if conn.execute("SELECT id FROM promo_redemptions WHERE user_id = ? AND code = ?", (user["id"], code)).fetchone():
                raise ValueError("You have already redeemed this gift code.")
            bonus = float(promo["bonus_amount"])
            conn.execute("INSERT INTO promo_redemptions (user_id, code, bonus_amount, created_at) VALUES (?, ?, ?, ?)", (user["id"], code, bonus, ts))
            conn.execute("UPDATE promo_codes SET used_count = used_count + 1 WHERE code = ?", (code,))
            conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE id = ?", (bonus, ts, user["id"]))
            bal_after = float(conn.execute("SELECT balance FROM users WHERE id = ?", (user["id"],)).fetchone()["balance"])
            conn.execute(
                "INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at) VALUES (?, ?, 'bonus', ?, ?, ?, ?, ?)",
                (user["id"], user["account_id"], bonus, round(bal_after, 2), f"Gift code redeemed: {code}", code, ts),
            )
            fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone())
        self._send_json({"ok": True, "code": code, "bonus_amount": bonus, "user": fresh})

    def _handle_chat_post(self, data: dict[str, Any]) -> None:
        user = self._require_user()
        if not user:
            return
        msg = str(data.get("message", "")).strip()[:400]
        if not msg:
            raise ValueError("Message cannot be empty.")
        ts = now_ts()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO chat_messages (user_id, account_id, sender_name, is_support, message, created_at) VALUES (?, ?, ?, 0, ?, ?)",
                (user["id"], user["account_id"], user["username"], msg, ts),
            )
            low = msg.lower()
            reply = None
            if any(k in low for k in ("ton", "telegram", "deposit", "pay", "wallet")):
                reply = "Click Deposit / TON → TON Connect (Testnet) to connect your Tonkeeper/Telegram wallet, sign a Testnet transaction, and verify it idempotently!"
            elif any(k in low for k in ("fair", "rng", "seed", "hash", "verify")):
                reply = "Every round publishes a SHA-256 server_seed_hash BEFORE betting closes and reveals the server_seed after! Open Updates/News → Verify Fairness to audit any round."
            elif any(k in low for k in ("bonus", "gift", "code", "promo")):
                reply = "Open Gift / Bonus in the left menu! Try SQUARREL2026, ACORN50, or TONBOOST for free credits."
            elif any(k in low for k in ("admin", "panel")):
                reply = "Admin users (e.g. demo account SQ100001) see the 🛡️ Admin Panel button in the sidebar to manage users, withdrawals, TON orders, rounds, and SQLite backups."
            if reply:
                conn.execute(
                    "INSERT INTO chat_messages (user_id, account_id, sender_name, is_support, message, created_at) VALUES (NULL, 'SUPPORT', 'SQUARREL Support', 1, ?, ?)",
                    (reply, ts + 1),
                )
            msgs = [
                dict(r)
                for r in conn.execute("SELECT id, account_id, sender_name, is_support, message, created_at FROM chat_messages ORDER BY id DESC LIMIT 50").fetchall()
            ]
        msgs.reverse()
        self._send_json({"ok": True, "messages": msgs})

    def _handle_feedback_post(self, data: dict[str, Any]) -> None:
        user = self._require_user()
        if not user:
            return
        rating = int(data.get("rating", 5))
        if rating < 1 or rating > 5:
            raise ValueError("Rating must be between 1 and 5.")
        category = str(data.get("category", "General")).strip()[:40]
        message = str(data.get("message", "")).strip()[:600]
        if len(message) < 4:
            raise ValueError("Please write a short feedback message.")
        with get_db() as conn:
            conn.execute(
                "INSERT INTO feedback (user_id, account_id, rating, category, message, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user["id"], user["account_id"], rating, category, message, now_ts()),
            )
        self._send_json({"ok": True, "message": "Thank you! Your feedback has been saved."})


def create_server(host: str = "0.0.0.0", port: int = 8080) -> tuple[ThreadingHTTPServer, RoundScheduler]:
    init_db()
    scheduler = RoundScheduler()
    scheduler.start()
    server = ThreadingHTTPServer((host, port), SquarrelHandler)
    return server, scheduler


def main() -> None:
    host = os.environ.get("SQUARREL_HOST", "0.0.0.0")
    port = int(os.environ.get("SQUARREL_PORT", "8080"))
    server, scheduler = create_server(host, port)
    print(f"SQUARREL server running on http://localhost:{port} (Provably Fair Commit-Reveal RNG + TON Connect Testnet)", flush=True)
    print("Admin & Demo account: Phone 9999999999 | Password squirrel123 | Role: admin", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down SQUARREL server...", flush=True)
    finally:
        scheduler.stop()
        server.server_close()


if __name__ == "__main__":
    main()

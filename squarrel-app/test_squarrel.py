"""Automated verification tests for SQUARREL algorithm, SQLite DB, payment split, and HTTP API."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

# Use an isolated temporary SQLite file for testing
_tmp_dir = tempfile.TemporaryDirectory()
os.environ["SQUARREL_DB_PATH"] = str(Path(_tmp_dir.name) / "test_squarrel.db")

from db import get_db, init_db  # noqa: E402
from engine import compute_least_selected_winner, settle_round_and_advance  # noqa: E402
from server import create_server  # noqa: E402


class TestLeastSelectedAlgorithm(unittest.TestCase):
    def test_unselected_number_two_always_wins_when_all_others_picked(self) -> None:
        bets = [
            {"account_id": f"SQ{100 + n}", "number": n, "multiplier": 5, "amount": 100.0}
            for n in range(1, 26)
            if n != 2
        ]
        winner, meta = compute_least_selected_winner(bets)
        self.assertEqual(winner, 2)
        self.assertEqual(meta["unselected_count"], 1)
        self.assertEqual(meta["candidates"], [2])

    def test_least_selected_number_wins_when_all_25_picked(self) -> None:
        bets = []
        for n in range(1, 26):
            count = 1 if n == 2 else 3
            for i in range(count):
                bets.append({"account_id": f"SQ{i}_{n}", "number": n, "multiplier": 5, "amount": 50.0})
        winner, meta = compute_least_selected_winner(bets)
        self.assertEqual(winner, 2)
        self.assertEqual(meta["unselected_count"], 0)
        self.assertEqual(meta["candidates"], [2])

    def test_always_opens_strictly_one_number_and_picks_unselected_over_heavy(self) -> None:
        bets = [{"account_id": "SQ1", "number": 7, "multiplier": 20, "amount": 500.0}] * 10
        winner, meta = compute_least_selected_winner(bets)
        self.assertIsInstance(winner, int)
        self.assertTrue(1 <= winner <= 25)
        self.assertNotEqual(winner, 7)
        self.assertEqual(meta["unselected_count"], 24)


class TestFullServerFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server, cls.scheduler = create_server("127.0.0.1", 0)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.scheduler.stop()
        cls.server.shutdown()
        cls.server.server_close()

    def _req(self, method: str, path: str, body: dict | None = None, token: str | None = None) -> tuple[int, dict]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_end_to_end_signup_deposit_bet_settle_and_menus(self) -> None:
        # 1. Health & static assets
        code, health = self._req("GET", "/api/health")
        self.assertEqual(code, 200)
        self.assertTrue(health["ok"])

        # 2. Sign up new player with promo code SQUARREL2026
        code, signup = self._req(
            "POST",
            "/api/auth/signup",
            {
                "contact_type": "phone",
                "country_code": "+91",
                "contact_value": "9876543210",
                "password": "password123",
                "sign_in_code": "SQUARREL2026",
            },
        )
        self.assertEqual(code, 201)
        token = signup["token"]
        self.assertEqual(signup["user"]["balance"], 600.0)  # 500 starter + 100 promo

        # 3. Deposit ₹1000 via Payment API -> 70% TON (₹700), 30% payout reserve (₹300)
        code, dep = self._req(
            "POST",
            "/api/payments/deposit",
            {"amount": 1000, "method": "UPI / Telegram TON", "ton_wallet_address": "UQTestWallet123"},
            token=token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(dep["ton_allocation_inr"], 700.0)
        self.assertEqual(dep["reserve_allocation_inr"], 300.0)
        self.assertEqual(dep["telegram_status"], "simulated")
        self.assertEqual(dep["user"]["balance"], 1600.0)

        # 4. Place bets on 24 numbers leaving ONLY #2 unselected, settle round -> #2 MUST win!
        nums_except_2 = [n for n in range(1, 26) if n != 2]
        code, bet_res = self._req(
            "POST",
            "/api/game/bet",
            {"multiplier": 5, "numbers": nums_except_2, "amount": 10},
            token=token,
        )
        self.assertEqual(code, 200)
        self.assertEqual(bet_res["total_cost"], 240.0)

        code, settled = self._req("POST", "/api/game/settle-now", {}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(settled["settled"]["winning_number"], 2)

        # 5. Daily check-in, profile customization, chat, feedback, treasury summary
        code, chk = self._req("POST", "/api/bonus/checkin", {}, token=token)
        self.assertEqual(code, 200)
        self.assertGreater(chk["bonus_amount"], 0)

        code, prof = self._req("POST", "/api/profile/update", {"theme": "forest", "language": "hi"}, token=token)
        self.assertEqual(code, 200)
        self.assertEqual(prof["user"]["theme"], "forest")
        self.assertEqual(prof["user"]["language"], "hi")

        code, chat = self._req("POST", "/api/chat", {"message": "How does Telegram TON deposit work?"}, token=token)
        self.assertEqual(code, 200)
        self.assertTrue(any("TON" in m["message"] for m in chat["messages"] if m["is_support"]))

        code, fb = self._req("POST", "/api/feedback", {"rating": 5, "category": "Design", "message": "Awesome squirrel theme!"}, token=token)
        self.assertEqual(code, 200)

        code, summary = self._req("GET", "/api/payments/summary", token=token)
        self.assertEqual(code, 200)
        self.assertEqual(len(summary["recent_orders"]), 1)

        # Confirm TON webhook works
        order_ref = dep["order_ref"]
        code, wh = self._req("POST", "/api/payments/telegram-webhook", {"order_ref": order_ref, "tx_hash": "0xabc123"})
        self.assertEqual(code, 200)
        self.assertEqual(wh["status"], "confirmed")

        # Verify SQLite persistence
        with get_db() as conn:
            row = conn.execute("SELECT telegram_status FROM ton_orders WHERE order_ref = ?", (order_ref,)).fetchone()
            self.assertEqual(row["telegram_status"], "confirmed")


if __name__ == "__main__":
    unittest.main(verbosity=2)

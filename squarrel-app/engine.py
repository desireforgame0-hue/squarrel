"""Provably fair Commit-Reveal RNG round resolver and background scheduler."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
from typing import Any

from db import NUMBER_COLORS, get_db, get_setting, now_ts, set_setting


def generate_round_seed() -> tuple[str, str]:
    """Generate a secret server seed and its public SHA-256 commitment hash."""
    seed = secrets.token_hex(32)
    commit_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    return seed, commit_hash


def compute_provably_fair_winner(server_seed: str, period_id: int, nonce: int = 1) -> tuple[int, dict[str, Any]]:
    """Derive strictly ONE winning number (1..25) from the pre-committed server seed.

    Verification formula (anyone can reproduce after the round ends):
        1. SHA-256(server_seed) == published server_seed_hash
        2. digest = HMAC-SHA256(key=server_seed, msg=f"{period_id}:{nonce}")
        3. winning_number = (int(digest[:16], 16) % 25) + 1
    """
    message = f"{period_id}:{nonce}".encode("utf-8")
    digest = hmac.new(server_seed.encode("utf-8"), message, hashlib.sha256).hexdigest()
    winner = (int(digest[:16], 16) % 25) + 1
    expected_hash = hashlib.sha256(server_seed.encode("utf-8")).hexdigest()
    return winner, {
        "winning_number": winner,
        "winning_color": NUMBER_COLORS[winner],
        "server_seed": server_seed,
        "server_seed_hash": expected_hash,
        "round_nonce": nonce,
        "rng_digest": digest,
        "formula": f"HMAC-SHA256(server_seed, '{period_id}:{nonce}')[:16] mod 25 + 1",
        "note": f"Provably Fair Reveal: #{winner:02d} ({NUMBER_COLORS[winner]}) verified from pre-committed seed hash",
    }


def verify_round_result(server_seed: str, published_hash: str, period_id: int, nonce: int = 1) -> dict[str, Any]:
    """Independently verify that a revealed seed matches its commitment and winning number."""
    computed_hash = hashlib.sha256(server_seed.encode("utf-8")).hexdigest()
    hash_matches = secrets.compare_digest(computed_hash, (published_hash or "").strip().lower())
    winner, meta = compute_provably_fair_winner(server_seed, period_id, nonce)
    return {
        "valid_commitment": hash_matches,
        "computed_hash": computed_hash,
        "published_hash": published_hash,
        "winning_number": winner,
        "winning_color": NUMBER_COLORS[winner],
        "rng_digest": meta["rng_digest"],
        "formula": meta["formula"],
    }


def settle_round_and_advance(period_id: int | None = None, force: bool = False) -> dict[str, Any] | None:
    """Settle the active round using its pre-committed seed and open the next round atomically."""
    ts = now_ts()
    with get_db() as conn:
        if period_id is not None:
            r = conn.execute("SELECT * FROM rounds WHERE period_id = ?", (period_id,)).fetchone()
        else:
            r = conn.execute(
                "SELECT * FROM rounds WHERE status = 'open' ORDER BY period_id DESC LIMIT 1"
            ).fetchone()

        if not r:
            last_pid = conn.execute("SELECT MAX(period_id) FROM rounds").fetchone()[0] or 2026121900
            duration = max(10, int(get_setting(conn, "round_duration_sec", "30")))
            new_seed, new_hash = generate_round_seed()
            conn.execute(
                "INSERT INTO rounds (period_id, status, started_at, ends_at, server_seed, server_seed_hash, round_nonce) VALUES (?, 'open', ?, ?, ?, ?, 1)",
                (last_pid + 1, ts, ts + duration, new_seed, new_hash),
            )
            return None

        if r["status"] != "open":
            return None
        if not force and ts < int(r["ends_at"]):
            return None

        pid = int(r["period_id"])
        seed = r["server_seed"]
        nonce = int(r["round_nonce"] or 1)
        if not seed:
            seed, commit_hash = generate_round_seed()
            conn.execute(
                "UPDATE rounds SET server_seed = ?, server_seed_hash = ?, round_nonce = ? WHERE period_id = ?",
                (seed, commit_hash, nonce, pid),
            )

        bet_rows = conn.execute(
            "SELECT * FROM bets WHERE period_id = ? AND status = 'pending' ORDER BY id ASC",
            (pid,),
        ).fetchall()
        bets = [dict(b) for b in bet_rows]

        # Track selection distribution for admin auditing only
        counts_by_number = {
            f"{n:02d}": {"count": 0, "stake": 0.0, "liability": 0.0} for n in range(1, 26)
        }
        for b in bets:
            k = f"{int(b['number']):02d}"
            counts_by_number[k]["count"] += 1
            counts_by_number[k]["stake"] = round(counts_by_number[k]["stake"] + float(b["amount"]), 2)
            counts_by_number[k]["liability"] = round(
                counts_by_number[k]["liability"] + float(b["amount"]) * int(b["multiplier"]), 2
            )

        winner_num, meta = compute_provably_fair_winner(seed, pid, nonce)
        winner_color = NUMBER_COLORS[winner_num]

        total_stake = round(sum(float(b["amount"]) for b in bets), 2)
        total_payout = 0.0
        reserve = float(get_setting(conn, "payout_reserve", "15000.0"))
        winners_recorded = 0
        user_round_seen: set[int] = set()

        for b in bets:
            bid = int(b["id"])
            uid = int(b["user_id"])
            acc = b["account_id"]
            mult = int(b["multiplier"])
            amt = float(b["amount"])

            if uid not in user_round_seen:
                user_round_seen.add(uid)
                conn.execute(
                    "UPDATE users SET rounds_played = rounds_played + 1, updated_at = ? WHERE id = ?",
                    (ts, uid),
                )

            if int(b["number"]) == winner_num:
                win_amt = round(amt * mult, 2)
                total_payout = round(total_payout + win_amt, 2)
                conn.execute(
                    "UPDATE bets SET status = 'won', win_amount = ? WHERE id = ?",
                    (win_amt, bid),
                )
                conn.execute(
                    "UPDATE users SET balance = balance + ?, total_won = total_won + ?, updated_at = ? WHERE id = ?",
                    (win_amt, win_amt, ts, uid),
                )
                bal_after = float(
                    conn.execute("SELECT balance FROM users WHERE id = ?", (uid,)).fetchone()["balance"]
                )
                conn.execute(
                    """
                    INSERT INTO transactions (user_id, account_id, tx_type, amount, balance_after, description, reference_id, created_at)
                    VALUES (?, ?, 'win', ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        acc,
                        win_amt,
                        round(bal_after, 2),
                        f"Period {pid} WIN on #{winner_num:02d} ({mult}X)",
                        f"P{pid}-B{bid}",
                        ts,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO round_results (
                        period_id, user_id, account_id, win_number, win_amount,
                        multiplier_label, is_house_summary, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (pid, uid, acc, winner_num, win_amt, f"{mult}X", ts),
                )
                winners_recorded += 1
            else:
                conn.execute("UPDATE bets SET status = 'lost', win_amount = 0.0 WHERE id = ?", (bid,))

        new_reserve = round(reserve - total_payout, 2)
        if total_payout > 0:
            set_setting(conn, "payout_reserve", f"{new_reserve:.2f}")
            conn.execute(
                """
                INSERT INTO treasury_ledger (entry_type, amount_inr, reserve_after, ton_allocated_delta, reference_id, note, created_at)
                VALUES ('winner_payout', ?, ?, 0.0, ?, ?, ?)
                """,
                (-total_payout, new_reserve, f"P{pid}", f"Paid {winners_recorded} winner(s) on #{winner_num:02d}", ts),
            )

        if winners_recorded == 0:
            conn.execute(
                """
                INSERT INTO round_results (
                    period_id, user_id, account_id, win_number, win_amount,
                    multiplier_label, is_house_summary, created_at
                ) VALUES (?, NULL, 'NO WINNER', ?, 0.0, '—', 1, ?)
                """,
                (pid, winner_num, ts),
            )

        conn.execute(
            """
            UPDATE rounds SET
                status = 'settled',
                settled_at = ?,
                winning_number = ?,
                winning_color = ?,
                algorithm_note = ?,
                rng_digest = ?,
                total_bets_count = ?,
                total_stake = ?,
                total_payout = ?,
                selection_snapshot_json = ?
            WHERE period_id = ?
            """,
            (
                ts,
                winner_num,
                winner_color,
                meta["note"],
                meta["rng_digest"],
                len(bets),
                total_stake,
                total_payout,
                json.dumps(counts_by_number),
                pid,
            ),
        )

        # Immediately open the next round with a fresh pre-committed SHA-256 hash
        duration = max(10, int(get_setting(conn, "round_duration_sec", "30")))
        next_pid = pid + 1
        next_seed, next_hash = generate_round_seed()
        conn.execute(
            """
            INSERT INTO rounds (period_id, status, started_at, ends_at, server_seed, server_seed_hash, round_nonce)
            VALUES (?, 'open', ?, ?, ?, ?, 1)
            """,
            (next_pid, ts, ts + duration, next_seed, next_hash),
        )

        return {
            "period_id": pid,
            "winning_number": winner_num,
            "winning_color": winner_color,
            "server_seed_hash": meta["server_seed_hash"],
            "server_seed": meta["server_seed"],
            "rng_digest": meta["rng_digest"],
            "round_nonce": nonce,
            "total_bets": len(bets),
            "total_stake": total_stake,
            "total_payout": total_payout,
            "winners_count": winners_recorded,
            "note": meta["note"],
            "next_period_id": next_pid,
            "next_server_seed_hash": next_hash,
            "payout_reserve": new_reserve,
        }


class RoundScheduler(threading.Thread):
    """Background daemon that settles expired rounds every 0.5s."""

    def __init__(self) -> None:
        super().__init__(daemon=True, name="squarrel-round-scheduler")
        self._stop_event = threading.Event()
        self.last_settled: dict[str, Any] | None = None

    def run(self) -> None:
        while not self._stop_event.is_set():
            try:
                result = settle_round_and_advance()
                if result is not None:
                    self.last_settled = result
            except Exception as exc:
                print(f"[RoundScheduler] error: {exc}", flush=True)
            self._stop_event.wait(0.5)

    def stop(self) -> None:
        self._stop_event.set()

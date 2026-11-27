"""Tiny DB helper for the real-backend tap E2E test (test database only).

Usage:
  python tests/frontend/db_helper.py set-setting <key> <json-value>
  python tests/frontend/db_helper.py set-energy <telegram_id> <energy> [seconds_ago]
  python tests/frontend/db_helper.py balance <telegram_id>
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from sqlalchemy import func, select  # noqa: E402

from backend.db.models import Balance, SystemSetting, Tap, Transaction, User  # noqa: E402
from backend.db.session import session_scope  # noqa: E402


def main(argv: list[str]) -> None:
    cmd = argv[0]
    with session_scope() as db:
        if cmd == "set-setting":
            row = db.get(SystemSetting, argv[1])
            if row is None:
                raise SystemExit(f"unknown setting {argv[1]}")
            row.value = json.loads(argv[2])
            print(json.dumps({"ok": True}))
            return
        user = db.execute(select(User).where(User.telegram_id == int(argv[1]))).scalar_one()
        if cmd == "set-energy":
            seconds_ago = float(argv[3]) if len(argv) > 3 else 0.0
            user.current_energy = int(argv[2])
            user.last_energy_update = datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)
            print(json.dumps({"ok": True}))
            return
        if cmd == "balance":
            bal = db.get(Balance, user.id)
            ledger = db.execute(
                select(func.coalesce(func.sum(Transaction.amount), 0)).where(
                    Transaction.user_id == user.id, Transaction.tx_type == "tap"
                )
            ).scalar_one()
            taps = db.execute(
                select(func.coalesce(func.sum(Tap.tap_count), 0)).where(Tap.user_id == user.id)
            ).scalar_one()
            print(json.dumps({
                "current_points": bal.current_points,
                "total_taps": bal.total_taps,
                "tap_ledger_sum": int(ledger),
                "taps_rows_sum": int(taps),
                "current_energy": user.current_energy,
            }))
            return
    raise SystemExit(f"unknown command {cmd}")


if __name__ == "__main__":
    main(sys.argv[1:])

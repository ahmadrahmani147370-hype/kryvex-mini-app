"""Fraud-score helpers. Weak automated-tap evidence never auto-bans a user."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from backend.db.models import FraudScore

REVIEW_THRESHOLD = 50
SCORE_INCREMENT = 10
MAX_EVENTS = 50


def risk_level_for_score(score: int) -> str:
    if score >= 75:
        return "critical"
    if score >= 50:
        return "high"
    if score >= 25:
        return "medium"
    return "low"


def record_rate_violation(
    session: Session,
    *,
    user_id: int,
    signal_type: str,
    evidence: dict[str, Any] | None = None,
    increment: int = SCORE_INCREMENT,
) -> FraudScore:
    """Increment a user's fraud score and append structured evidence.

    This never changes ``users.status``. A score of 50 or higher only sets
    ``requires_manual_review = True`` so an admin can inspect the account later.
    """
    now = datetime.now(timezone.utc)
    fraud = session.execute(
        select(FraudScore).where(FraudScore.user_id == user_id).with_for_update()
    ).scalar_one_or_none()
    if fraud is None:
        session.add(
            FraudScore(
                user_id=user_id,
                score=0,
                risk_level="low",
                signals={},
                requires_manual_review=False,
            )
        )
        session.flush()
        fraud = session.execute(
            select(FraudScore).where(FraudScore.user_id == user_id).with_for_update()
        ).scalar_one()

    fraud.score = min(100, int(fraud.score) + max(0, increment))
    fraud.risk_level = risk_level_for_score(fraud.score)
    signals = dict(fraud.signals or {})
    events = list(signals.get("events") or [])
    event = {"type": signal_type, "at": now.isoformat()}
    if evidence:
        event.update(evidence)
    events.append(event)
    signals["events"] = events[-MAX_EVENTS:]
    count_key = f"{signal_type}_count"
    signals[count_key] = int(signals.get(count_key, 0) or 0) + 1
    fraud.signals = signals
    flag_modified(fraud, "signals")
    if fraud.score >= REVIEW_THRESHOLD:
        fraud.requires_manual_review = True
    fraud.updated_at = now
    session.flush()
    return fraud

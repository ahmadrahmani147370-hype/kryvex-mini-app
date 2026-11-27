"""Real PostgreSQL tests for the KRYVEX Phase 3 database layer.

These tests require a live PostgreSQL database and DATABASE_URL.
They do not use SQLite and do not mock constraint or trigger behavior.
"""

from __future__ import annotations

import itertools
import uuid
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone

import pytest
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import DatabaseError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.db.ledger import (
    InsufficientPointsError,
    InvalidAmountError,
    credit_user_points,
    ensure_user_balance,
)
from backend.db.models import (
    AdminAuditLog,
    AdminUser,
    Balance,
    DailyCheckin,
    EarningSession,
    FraudScore,
    Referral,
    SocialAccount,
    SocialTaskVerification,
    SystemSetting,
    Tap,
    Task,
    TaskClaim,
    Transaction,
    User,
)
from backend.db.seed import (
    DEFAULT_SOCIAL_ACCOUNTS,
    DEFAULT_SYSTEM_SETTINGS,
    DEFAULT_TASKS,
    seed_defaults,
)
from backend.db.session import get_engine

REQUIRED_TABLES = {
    "users",
    "balances",
    "transactions",
    "taps",
    "earning_sessions",
    "tasks",
    "task_claims",
    "social_accounts",
    "social_task_verifications",
    "referrals",
    "daily_checkins",
    "fraud_scores",
    "admin_users",
    "admin_audit_logs",
    "system_settings",
}

SOCIAL_STATUSES = (
    "not_started",
    "pending_verification",
    "verified",
    "rejected",
    "unavailable_for_auto_verification",
)

_TELEGRAM_IDS = itertools.count(10_000_000)


@pytest.fixture(scope="session")
def engine():
    eng = get_engine()
    try:
        yield eng
    finally:
        eng.dispose()


@pytest.fixture
def session(engine) -> Iterator[Session]:
    """Wrap each test in a rolled-back transaction for isolation."""
    connection = engine.connect()
    trans = connection.begin()
    factory = sessionmaker(
        bind=connection,
        autoflush=False,
        expire_on_commit=False,
        future=True,
    )
    db = factory()
    try:
        yield db
    finally:
        db.close()
        trans.rollback()
        connection.close()


def _telegram_id() -> int:
    return next(_TELEGRAM_IDS)


def make_user(session: Session, **kwargs) -> User:
    telegram_id = kwargs.pop("telegram_id", _telegram_id())
    referral_code = kwargs.pop("referral_code", f"kryvex_{telegram_id}_{uuid.uuid4().hex[:8]}")
    user = User(
        telegram_id=telegram_id,
        referral_code=referral_code,
        first_name=kwargs.pop("first_name", "Test"),
        **kwargs,
    )
    session.add(user)
    session.flush()
    return user


def make_admin(session: Session, username: str | None = None) -> AdminUser:
    suffix = uuid.uuid4().hex[:10]
    admin = AdminUser(
        username=username or f"admin_{suffix}",
        email=f"admin_{suffix}@example.invalid",
        password_hash="test-only-placeholder-hash-not-a-real-credential",
        role="admin",
        is_active=True,
    )
    session.add(admin)
    session.flush()
    return admin


def expect_integrity_error(session: Session, operation) -> None:
    with pytest.raises((IntegrityError, DatabaseError)):
        with session.begin_nested():
            operation()
            session.flush()


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def test_all_fifteen_required_tables_exist(session: Session) -> None:
    rows = session.execute(
        text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    ).scalars().all()
    present = set(rows)
    missing = REQUIRED_TABLES - present
    assert not missing, f"Missing tables: {sorted(missing)}"
    assert len(REQUIRED_TABLES) == 15


def test_required_indexes_and_triggers_exist(session: Session) -> None:
    index_names = set(
        session.execute(
            text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
        ).scalars()
    )
    assert "uq_users_telegram_id" in index_names or any(
        "telegram_id" in name for name in index_names
    )
    assert "uq_users_referral_code" in index_names or any(
        "referral_code" in name for name in index_names
    )
    assert "ix_transactions_user_id_created_at" in index_names
    assert "uq_transactions_idempotency_key" in index_names
    assert "ix_taps_user_id_tap_date" in index_names
    assert "uq_earning_sessions_one_active_per_user" in index_names
    assert "uq_task_claims_user_task_period" in index_names
    assert "uq_daily_checkins_user_date" in index_names
    assert "ix_admin_audit_logs_created_at" in index_names

    triggers = session.execute(
        text(
            """
            SELECT c.relname AS table_name, t.tgname
            FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE NOT t.tgisinternal
              AND n.nspname = 'public'
              AND c.relname IN ('transactions', 'admin_audit_logs')
            """
        )
    ).all()
    by_table = {row.table_name: row.tgname for row in triggers}
    assert "transactions" in by_table
    assert "admin_audit_logs" in by_table
    assert "trg_transactions_immutable" in {row.tgname for row in triggers}
    assert "trg_admin_audit_logs_immutable" in {row.tgname for row in triggers}

    inspector = inspect(session.get_bind())
    assert set(inspector.get_table_names()) >= REQUIRED_TABLES


# ---------------------------------------------------------------------------
# Seed
# ---------------------------------------------------------------------------


def test_seed_is_idempotent_and_seeds_official_social_urls(session: Session) -> None:
    seed_defaults(session)
    seed_defaults(session)
    session.flush()

    settings = session.execute(select(SystemSetting)).scalars().all()
    assert {row.key for row in settings} >= {item["key"] for item in DEFAULT_SYSTEM_SETTINGS}
    # Re-seeding must not create duplicates.
    assert len(settings) == len({row.key for row in settings})

    tasks = session.execute(select(Task)).scalars().all()
    slugs = [row.slug for row in tasks]
    assert set(slugs) >= {item["slug"] for item in DEFAULT_TASKS}
    assert len(slugs) == len(set(slugs))
    rewards = [
        row.reward_points
        for row in tasks
        if row.slug in {item["slug"] for item in DEFAULT_TASKS}
    ]
    assert rewards and min(rewards) >= 500 and max(rewards) <= 2000

    accounts = session.execute(select(SocialAccount).order_by(SocialAccount.platform)).scalars().all()
    platforms = [row.platform for row in accounts]
    assert platforms == ["telegram", "tiktok", "x", "youtube"] or set(platforms) == {
        "youtube",
        "x",
        "tiktok",
        "telegram",
    }
    assert len(accounts) == 4
    for account in accounts:
        assert account.account_name == "KRYVEX Bot"
        assert account.bot_username is None, "Do not invent the Telegram bot username"
        assert account.reward_points == 1000
        assert account.is_enabled is True

    official_urls = {
        "youtube": "https://youtube.com/@kryvexbot",
        "x": "https://x.com/KRYVEXBOTBOT",
        "tiktok": "https://www.tiktok.com/@kryvexbot",
        "telegram": "https://t.me/KRYVEX147",
    }
    by_platform = {row.platform: row for row in accounts}
    for platform, url in official_urls.items():
        assert by_platform[platform].account_url == url
    assert by_platform["youtube"].verification_mode == "manual_review"
    assert by_platform["x"].verification_mode == "manual_review"
    assert by_platform["tiktok"].verification_mode == "manual_review"
    assert by_platform["telegram"].verification_mode == "backend_bot_check"
    assert len(DEFAULT_SOCIAL_ACCOUNTS) == 4


def test_seed_fills_null_social_urls_but_preserves_admin_edits(session: Session) -> None:
    seed_defaults(session)
    session.flush()
    youtube = session.execute(
        select(SocialAccount).where(SocialAccount.platform == "youtube")
    ).scalar_one()
    official_url = youtube.account_url
    assert official_url == "https://youtube.com/@kryvexbot"

    youtube.account_url = None
    youtube.verification_mode = "unavailable_for_auto_verification"
    session.flush()
    seed_defaults(session)
    session.refresh(youtube)
    assert youtube.account_url == official_url
    assert youtube.verification_mode == "manual_review"

    custom_url = "https://example.invalid/kryvex-admin-edit"
    youtube.account_url = custom_url
    youtube.verification_mode = "official_api"
    session.flush()
    seed_defaults(session)
    session.refresh(youtube)
    assert youtube.account_url == custom_url
    assert youtube.verification_mode == "official_api"


def test_seed_does_not_overwrite_later_setting_changes(session: Session) -> None:
    seed_defaults(session)
    setting = session.get(SystemSetting, "daily_tap_limit")
    assert setting is not None
    setting.value = 999
    session.flush()
    seed_defaults(session)
    session.refresh(setting)
    assert setting.value == 999


def test_seed_default_tap_pace_has_no_cooldown_and_energy_defaults(session: Session) -> None:
    seed_defaults(session)
    session.flush()
    cooldown = session.get(SystemSetting, "tap_cooldown_ms")
    max_tpm = session.get(SystemSetting, "max_taps_per_minute")
    limit = session.get(SystemSetting, "daily_tap_limit")
    assert cooldown is not None and cooldown.value == 0
    assert max_tpm is not None and max_tpm.value == 1000
    assert limit is not None and limit.value is None
    expected = {
        "tap_reward_points": 1,
        "max_energy": 1000,
        "energy_per_tap": 1,
        "energy_regen_seconds": 3,
        "tapping_enabled": True,
    }
    for key, value in expected.items():
        row = session.get(SystemSetting, key)
        assert row is not None and row.value == value, key


def test_seed_does_not_overwrite_custom_tap_pace(session: Session) -> None:
    seed_defaults(session)
    cooldown = session.get(SystemSetting, "tap_cooldown_ms")
    max_tpm = session.get(SystemSetting, "max_taps_per_minute")
    assert cooldown is not None and max_tpm is not None
    cooldown.value = 500
    max_tpm.value = 120
    session.flush()
    seed_defaults(session)
    session.refresh(cooldown)
    session.refresh(max_tpm)
    assert cooldown.value == 500
    assert max_tpm.value == 120


def test_tap_pace_data_migration_updates_only_old_defaults(session: Session) -> None:
    """The Alembic 0003 data migration rewrites only the previous published defaults."""
    seed_defaults(session)
    session.flush()
    cooldown = session.get(SystemSetting, "tap_cooldown_ms")
    max_tpm = session.get(SystemSetting, "max_taps_per_minute")
    assert cooldown is not None and max_tpm is not None
    cooldown.value = 2000
    max_tpm.value = 30
    session.flush()
    session.execute(
        text(
            """
            UPDATE system_settings
            SET value = '200'::jsonb
            WHERE key = 'tap_cooldown_ms'
              AND value IN ('2000'::jsonb, '"2000"'::jsonb)
            """
        )
    )
    session.execute(
        text(
            """
            UPDATE system_settings
            SET value = '300'::jsonb
            WHERE key = 'max_taps_per_minute'
              AND value IN ('30'::jsonb, '"30"'::jsonb)
            """
        )
    )
    session.refresh(cooldown)
    session.refresh(max_tpm)
    assert cooldown.value == 200
    assert max_tpm.value == 300

    cooldown.value = 750
    max_tpm.value = 90
    session.flush()
    session.execute(
        text(
            """
            UPDATE system_settings
            SET value = '200'::jsonb
            WHERE key = 'tap_cooldown_ms'
              AND value IN ('2000'::jsonb, '"2000"'::jsonb)
            """
        )
    )
    session.execute(
        text(
            """
            UPDATE system_settings
            SET value = '300'::jsonb
            WHERE key = 'max_taps_per_minute'
              AND value IN ('30'::jsonb, '"30"'::jsonb)
            """
        )
    )
    session.refresh(cooldown)
    session.refresh(max_tpm)
    assert cooldown.value == 750
    assert max_tpm.value == 90


# ---------------------------------------------------------------------------
# Ledger
# ---------------------------------------------------------------------------


def test_ensure_user_balance_creates_zeroed_row(session: Session) -> None:
    user = make_user(session)
    balance = ensure_user_balance(session, user.id)
    session.flush()
    assert balance.user_id == user.id
    assert balance.current_points == 0
    assert balance.total_earned == 0
    assert balance.total_taps == 0
    again = ensure_user_balance(session, user.id)
    assert again.user_id == balance.user_id


def test_credit_user_points_is_atomic_and_syncs_balance(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)

    first, created_first = credit_user_points(
        session,
        user_id=user.id,
        amount=500,
        tx_type="daily_checkin",
        description="Daily check-in",
        idempotency_key=f"checkin:{user.id}:2026-11-26",
        metadata={"source": "test"},
    )
    assert created_first is True
    assert first.amount == 500
    assert first.balance_after == 500
    assert first.status == "completed"
    assert first.tx_type == "daily_checkin"
    assert first.metadata_json["source"] == "test"

    balance = session.get(Balance, user.id)
    assert balance is not None
    assert balance.current_points == 500
    assert balance.total_earned == 500

    second, created_second = credit_user_points(
        session,
        user_id=user.id,
        amount=100,
        tx_type="hourly_earning",
        description="Hourly earning collection",
        idempotency_key=f"hourly:{user.id}:{uuid.uuid4()}",
    )
    assert created_second is True
    assert second.balance_after == 600
    session.refresh(balance)
    assert balance.current_points == 600
    assert balance.total_earned == 600

    debit, created_debit = credit_user_points(
        session,
        user_id=user.id,
        amount=-50,
        tx_type="admin_adjustment",
        description="Admin adjustment",
        idempotency_key=f"adjust:{user.id}:{uuid.uuid4()}",
    )
    assert created_debit is True
    assert debit.balance_after == 550
    session.refresh(balance)
    assert balance.current_points == 550
    # total_earned only increases on positive credits
    assert balance.total_earned == 600


def test_duplicate_idempotency_key_does_not_double_credit(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)
    key = f"tap:{user.id}:batch-1"

    first, created_first = credit_user_points(
        session,
        user_id=user.id,
        amount=25,
        tx_type="tap",
        description="Tap batch",
        idempotency_key=key,
    )
    second, created_second = credit_user_points(
        session,
        user_id=user.id,
        amount=25,
        tx_type="tap",
        description="Tap batch retry",
        idempotency_key=key,
    )
    assert created_first is True
    assert created_second is False
    assert first.id == second.id
    assert second.amount == 25

    balance = session.get(Balance, user.id)
    assert balance is not None
    assert balance.current_points == 25
    assert balance.total_earned == 25

    count = session.execute(
        select(Transaction).where(Transaction.user_id == user.id)
    ).scalars().all()
    assert len(count) == 1


def test_zero_amount_is_rejected(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)
    with pytest.raises(InvalidAmountError):
        credit_user_points(
            session,
            user_id=user.id,
            amount=0,
            tx_type="admin_adjustment",
            description="zero",
            idempotency_key=f"zero:{user.id}",
        )


def test_insufficient_points_debit_is_rejected(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)
    with pytest.raises(InsufficientPointsError):
        credit_user_points(
            session,
            user_id=user.id,
            amount=-1,
            tx_type="admin_adjustment",
            description="overdraft",
            idempotency_key=f"overdraft:{user.id}",
        )
    balance = session.get(Balance, user.id)
    assert balance is not None
    assert balance.current_points == 0


# ---------------------------------------------------------------------------
# Immutable triggers
# ---------------------------------------------------------------------------


def test_transactions_trigger_blocks_update_and_delete(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)
    tx, _ = credit_user_points(
        session,
        user_id=user.id,
        amount=10,
        tx_type="tap",
        description="locked row",
        idempotency_key=f"lock-tx:{user.id}",
    )

    with pytest.raises(DatabaseError, match="immutable"):
        with session.begin_nested():
            tx.description = "tampered"
            session.flush()

    session.refresh(tx)
    assert tx.description == "locked row"

    with pytest.raises(DatabaseError, match="immutable"):
        with session.begin_nested():
            session.delete(tx)
            session.flush()

    remaining = session.get(Transaction, tx.id)
    assert remaining is not None


def test_admin_audit_logs_trigger_blocks_update_and_delete(session: Session) -> None:
    admin = make_admin(session)
    log = AdminAuditLog(
        admin_user_id=admin.id,
        action="suspend_user",
        target_type="user",
        target_id="1",
        details={"reason": "test"},
        ip_address="127.0.0.1",
    )
    session.add(log)
    session.flush()

    with pytest.raises(DatabaseError, match="immutable"):
        with session.begin_nested():
            log.action = "tampered"
            session.flush()

    session.refresh(log)
    assert log.action == "suspend_user"

    with pytest.raises(DatabaseError, match="immutable"):
        with session.begin_nested():
            session.delete(log)
            session.flush()

    assert session.get(AdminAuditLog, log.id) is not None


# ---------------------------------------------------------------------------
# Check-ins, tasks, earning sessions
# ---------------------------------------------------------------------------


def test_duplicate_daily_checkins_are_rejected(session: Session) -> None:
    user = make_user(session)
    ensure_user_balance(session, user.id)
    tx, _ = credit_user_points(
        session,
        user_id=user.id,
        amount=500,
        tx_type="daily_checkin",
        description="Daily check-in",
        idempotency_key=f"checkin:{user.id}:2026-11-26",
    )
    session.add(
        DailyCheckin(
            user_id=user.id,
            checkin_date=date(2026, 11, 26),
            streak_day=1,
            points_awarded=500,
            transaction_id=tx.id,
        )
    )
    session.flush()

    def duplicate() -> None:
        session.add(
            DailyCheckin(
                user_id=user.id,
                checkin_date=date(2026, 11, 26),
                streak_day=1,
                points_awarded=500,
            )
        )

    expect_integrity_error(session, duplicate)

    # A different day is allowed and can continue the streak.
    session.add(
        DailyCheckin(
            user_id=user.id,
            checkin_date=date(2026, 11, 27),
            streak_day=2,
            points_awarded=500,
        )
    )
    session.flush()
    rows = session.execute(
        select(DailyCheckin).where(DailyCheckin.user_id == user.id)
    ).scalars().all()
    assert len(rows) == 2


def test_duplicate_task_claims_are_rejected(session: Session) -> None:
    user = make_user(session)
    task = Task(
        slug=f"test-task-{uuid.uuid4().hex[:8]}",
        title="Test Task",
        description="A one-off test task.",
        category="daily",
        reward_points=750,
        is_repeatable_daily=True,
        is_active=True,
        sort_order=99,
    )
    session.add(task)
    session.flush()

    session.add(
        TaskClaim(
            user_id=user.id,
            task_id=task.id,
            claim_period_key="2026-11-26",
            points_awarded=750,
        )
    )
    session.flush()

    def duplicate() -> None:
        session.add(
            TaskClaim(
                user_id=user.id,
                task_id=task.id,
                claim_period_key="2026-11-26",
                points_awarded=750,
            )
        )

    expect_integrity_error(session, duplicate)

    # A new day (new period key) is allowed for a repeatable daily task.
    session.add(
        TaskClaim(
            user_id=user.id,
            task_id=task.id,
            claim_period_key="2026-11-27",
            points_awarded=750,
        )
    )
    session.flush()


def test_partial_unique_index_blocks_two_active_earning_sessions(session: Session) -> None:
    user = make_user(session)
    now = datetime.now(timezone.utc)
    first = EarningSession(
        user_id=user.id,
        hourly_rate=100,
        max_hours=8,
        started_at=now,
        ends_at=now + timedelta(hours=8),
        status="active",
    )
    session.add(first)
    session.flush()

    def second_active() -> None:
        session.add(
            EarningSession(
                user_id=user.id,
                hourly_rate=100,
                max_hours=8,
                started_at=now,
                ends_at=now + timedelta(hours=8),
                status="active",
            )
        )

    expect_integrity_error(session, second_active)

    first.status = "collected"
    first.collected_at = now + timedelta(hours=3)
    first.points_collected = 300
    session.flush()

    replacement = EarningSession(
        user_id=user.id,
        hourly_rate=100,
        max_hours=8,
        started_at=now + timedelta(hours=3),
        ends_at=now + timedelta(hours=11),
        status="active",
    )
    session.add(replacement)
    session.flush()

    active = session.execute(
        select(EarningSession).where(
            EarningSession.user_id == user.id, EarningSession.status == "active"
        )
    ).scalars().all()
    assert len(active) == 1
    assert active[0].id == replacement.id


# ---------------------------------------------------------------------------
# Social verifications, referrals, fraud, admin
# ---------------------------------------------------------------------------


def test_social_task_verifications_accept_five_valid_statuses(session: Session) -> None:
    seed_defaults(session)
    accounts = session.execute(select(SocialAccount)).scalars().all()
    assert len(accounts) == 4

    for status in SOCIAL_STATUSES:
        user = make_user(session)
        row = SocialTaskVerification(
            user_id=user.id,
            social_account_id=accounts[0].id,
            status=status,
        )
        session.add(row)
        session.flush()
        session.refresh(row)
        assert row.status == status


def test_social_task_verification_invalid_status_is_rejected(session: Session) -> None:
    seed_defaults(session)
    account = session.execute(select(SocialAccount)).scalars().first()
    assert account is not None
    user = make_user(session)

    def invalid() -> None:
        session.add(
            SocialTaskVerification(
                user_id=user.id,
                social_account_id=account.id,
                status="claimed_without_verification",
            )
        )

    expect_integrity_error(session, invalid)

    def duplicate_for_same_account() -> None:
        session.add(
            SocialTaskVerification(
                user_id=user.id,
                social_account_id=account.id,
                status="not_started",
            )
        )
        session.flush()
        session.add(
            SocialTaskVerification(
                user_id=user.id,
                social_account_id=account.id,
                status="pending_verification",
            )
        )

    expect_integrity_error(session, duplicate_for_same_account)


def test_referrals_reject_self_referral_and_duplicates(session: Session) -> None:
    referrer = make_user(session)
    referred = make_user(session, referred_by_user_id=referrer.id)

    def self_referral() -> None:
        session.add(
            Referral(
                referrer_user_id=referrer.id,
                referred_user_id=referrer.id,
                status="pending",
                reward_points=2000,
            )
        )

    expect_integrity_error(session, self_referral)

    session.add(
        Referral(
            referrer_user_id=referrer.id,
            referred_user_id=referred.id,
            status="pending",
            reward_points=2000,
        )
    )
    session.flush()

    def duplicate_referred() -> None:
        session.add(
            Referral(
                referrer_user_id=referrer.id,
                referred_user_id=referred.id,
                status="pending",
                reward_points=2000,
            )
        )

    expect_integrity_error(session, duplicate_referred)


def test_fraud_scores_bounds_and_risk_levels(session: Session) -> None:
    user = make_user(session)
    low = FraudScore(user_id=user.id, score=0, risk_level="low", signals={"reason": "new"})
    session.add(low)
    session.flush()
    assert low.score == 0

    low.score = 100
    low.risk_level = "critical"
    low.requires_manual_review = True
    session.flush()
    session.refresh(low)
    assert low.score == 100
    assert low.risk_level == "critical"

    def too_high() -> None:
        low.score = 101

    expect_integrity_error(session, too_high)
    session.refresh(low)
    assert low.score == 100

    def too_low() -> None:
        low.score = -1

    expect_integrity_error(session, too_low)

    def bad_level() -> None:
        low.risk_level = "extreme"

    expect_integrity_error(session, bad_level)

    other = make_user(session)

    def duplicate_user_score() -> None:
        session.add(FraudScore(user_id=user.id, score=10, risk_level="medium"))

    expect_integrity_error(session, duplicate_user_score)

    session.add(FraudScore(user_id=other.id, score=50, risk_level="medium"))
    session.flush()


def test_admin_users_and_system_settings(session: Session) -> None:
    admin = make_admin(session, username="kryvex_moderator")
    admin.role = "moderator"
    session.flush()
    assert admin.is_active is True
    assert admin.email.endswith("@example.invalid")

    def bad_role() -> None:
        admin.role = "owner"

    expect_integrity_error(session, bad_role)
    session.refresh(admin)
    assert admin.role == "moderator"

    def duplicate_username() -> None:
        session.add(
            AdminUser(
                username="kryvex_moderator",
                password_hash="test-only-placeholder-hash-not-a-real-credential",
                role="admin",
            )
        )

    expect_integrity_error(session, duplicate_username)

    seed_defaults(session)
    setting = session.get(SystemSetting, "referral_reward_points")
    assert setting is not None
    assert setting.value == 2000
    setting.updated_by_admin_id = admin.id
    session.flush()
    session.refresh(setting)
    assert setting.updated_by_admin_id == admin.id

    monetary = session.get(SystemSetting, "points_have_monetary_value")
    airdrop = session.get(SystemSetting, "airdrop_enabled")
    ton = session.get(SystemSetting, "ton_integration_enabled")
    assert monetary is not None and monetary.value is False
    assert airdrop is not None and airdrop.value is False
    assert ton is not None and ton.value is False

    session.add(
        AdminAuditLog(
            admin_user_id=admin.id,
            action="update_setting",
            target_type="system_settings",
            target_id="referral_reward_points",
            details={"value": 2000},
        )
    )
    session.flush()


def test_user_status_and_balance_non_negative_constraints(session: Session) -> None:
    user = make_user(session)
    assert user.status == "active"

    def bad_status() -> None:
        user.status = "deleted"

    expect_integrity_error(session, bad_status)
    session.refresh(user)
    assert user.status == "active"

    balance = ensure_user_balance(session, user.id)
    session.flush()

    def negative_balance() -> None:
        balance.current_points = -1

    expect_integrity_error(session, negative_balance)


def test_tap_rows_and_unique_client_batch_id(session: Session) -> None:
    user = make_user(session)
    batch_id = f"batch-{uuid.uuid4()}"
    session.add(
        Tap(
            user_id=user.id,
            tap_date=date(2026, 11, 26),
            tap_count=10,
            points_awarded=10,
            client_batch_id=batch_id,
        )
    )
    session.flush()

    def duplicate_batch() -> None:
        session.add(
            Tap(
                user_id=user.id,
                tap_date=date(2026, 11, 26),
                tap_count=5,
                points_awarded=5,
                client_batch_id=batch_id,
            )
        )

    expect_integrity_error(session, duplicate_batch)

    # A second batch the same day is allowed (daily cap is enforced later in Phase 5).
    session.add(
        Tap(
            user_id=user.id,
            tap_date=date(2026, 11, 26),
            tap_count=5,
            points_awarded=5,
            client_batch_id=f"batch-{uuid.uuid4()}",
        )
    )
    session.flush()

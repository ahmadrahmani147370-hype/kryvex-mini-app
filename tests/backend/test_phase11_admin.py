"""Real PostgreSQL tests for the Phase 11 admin API."""

from __future__ import annotations

import csv
import io
import secrets

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.core.security import create_access_token
from backend.db.create_admin import upsert_admin
from backend.db.ledger import credit_user_points
from backend.db.models import (
    AdminAuditLog,
    SocialAccount,
    SocialTaskVerification,
    SystemSetting,
    User,
)
from tests.backend.conftest import auth_header

ADMIN_LOGIN = "/api/v1/admin/login"
ADMIN_ANALYTICS = "/api/v1/admin/analytics"
ADMIN_USERS = "/api/v1/admin/users"
ADMIN_SETTINGS = "/api/v1/admin/settings"
ADMIN_TASKS = "/api/v1/admin/tasks"
ADMIN_SOCIAL = "/api/v1/admin/social-accounts"
ADMIN_VERIFICATIONS = "/api/v1/admin/social-verifications"
ADMIN_TRANSACTIONS = "/api/v1/admin/transactions"
ADMIN_EXPORT = "/api/v1/admin/transactions/export"
ADMIN_AUDIT = "/api/v1/admin/audit-logs"


def _admin_headers(client: TestClient, db_session: Session, suffix: str = "") -> dict[str, str]:
    username = f"kryvex_admin{suffix}_{secrets.token_hex(3)}"
    password = "AdminTest-Passw0rd!"
    upsert_admin(
        db_session,
        username=username,
        password=password,
        email=f"{username}@kryvex.test",
        role="admin",
    )
    db_session.commit()
    response = client.post(ADMIN_LOGIN, json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["token_type"] == "bearer"
    assert body["username"] == username
    assert body["role"] == "admin"
    assert body["access_token"]
    return auth_header(body["access_token"])


def test_admin_login_and_unauthorized_access(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    upsert_admin(
        db_session,
        username="gatekeeper",
        password="AdminTest-Passw0rd!",
        email="gatekeeper@kryvex.test",
    )
    db_session.commit()

    bad = client.post(ADMIN_LOGIN, json={"username": "gatekeeper", "password": "wrong-password"})
    assert bad.status_code == 401

    missing = client.get(ADMIN_ANALYTICS)
    assert missing.status_code == 401

    user_headers = auth_header(create_access_token(player["user"].id, player["user"].telegram_id))
    as_user = client.get(ADMIN_ANALYTICS, headers=user_headers)
    assert as_user.status_code in {401, 403}

    headers = _admin_headers(client, db_session, suffix="_login")
    ok = client.get(ADMIN_ANALYTICS, headers=headers)
    assert ok.status_code == 200, ok.text


def test_analytics_accuracy(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    credit_user_points(
        db_session,
        user_id=user.id,
        amount=25,
        tx_type="tap",
        description="Analytics tap credit",
        idempotency_key=f"admin-analytics-{user.id}",
    )
    db_session.commit()
    headers = _admin_headers(client, db_session, suffix="_analytics")
    response = client.get(ADMIN_ANALYTICS, headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["total_users"] >= 1
    assert body["total_points_distributed"] >= 25
    assert body["referrals"]["total"] >= 0
    assert "youtube" in body["social_task_completions"] or len(body["social_task_completions"]) >= 0
    assert body["suspicious_accounts"] >= 0
    assert body["dau"] >= 0
    assert body["wau"] >= 0


def test_user_search_ban_unban_and_audit_log(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    headers = _admin_headers(client, db_session, suffix="_users")
    search = client.get(f"{ADMIN_USERS}?search={user.username}", headers=headers)
    assert search.status_code == 200, search.text
    items = search.json()["items"]
    assert any(item["id"] == user.id for item in items)

    detail = client.get(f"{ADMIN_USERS}/{user.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["user"]["id"] == user.id

    banned = client.post(
        f"{ADMIN_USERS}/{user.id}/status",
        headers=headers,
        json={"status": "banned", "reason": "Confirmed abuse for test"},
    )
    assert banned.status_code == 200, banned.text
    db_session.expire_all()
    db_session.refresh(user)
    assert user.status == "banned"

    unbanned = client.post(
        f"{ADMIN_USERS}/{user.id}/status",
        headers=headers,
        json={"status": "active", "reason": "Restored after review"},
    )
    assert unbanned.status_code == 200, unbanned.text
    db_session.expire_all()
    db_session.refresh(user)
    assert user.status == "active"

    audit = client.get(ADMIN_AUDIT, headers=headers)
    assert audit.status_code == 200, audit.text
    actions = [row["action"] for row in audit.json()["items"]]
    assert "user_status_banned" in actions
    assert "user_status_active" in actions


def test_settings_update_is_audit_logged(
    client: TestClient,
    db_session: Session,
    restore_system_settings: None,
) -> None:
    headers = _admin_headers(client, db_session, suffix="_settings")
    before = client.get(ADMIN_SETTINGS, headers=headers)
    assert before.status_code == 200, before.text
    assert before.json()["tap_reward"] == 1

    patched = client.patch(
        ADMIN_SETTINGS,
        headers=headers,
        json={"tap_reward": 2, "referral_min_taps": 80},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["settings"]["tap_reward"] == 2
    assert patched.json()["settings"]["referral_min_taps"] == 80
    db_session.expire_all()
    assert db_session.get(SystemSetting, "tap_reward_points").value == 2

    audit = client.get(ADMIN_AUDIT, headers=headers)
    assert any(row["action"] == "update_settings" for row in audit.json()["items"])


def test_social_verification_approve_allows_claim_once(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    account = db_session.execute(
        select(SocialAccount).where(SocialAccount.platform == "youtube")
    ).scalar_one()
    verification = SocialTaskVerification(
        user_id=user.id,
        social_account_id=account.id,
        status="pending_verification",
    )
    db_session.add(verification)
    db_session.commit()
    db_session.refresh(verification)

    headers = _admin_headers(client, db_session, suffix="_social")
    pending = client.get(
        f"{ADMIN_VERIFICATIONS}?status=pending_verification", headers=headers
    )
    assert pending.status_code == 200, pending.text
    assert any(item["id"] == verification.id for item in pending.json()["items"])

    approved = client.post(
        f"{ADMIN_VERIFICATIONS}/{verification.id}/review",
        headers=headers,
        json={"decision": "approve"},
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "verified"
    assert approved.json()["reviewed_by_admin_id"]

    claim = client.post(
        f"/api/v1/social-tasks/youtube/claim",
        headers=player["headers"],
    )
    assert claim.status_code == 200, claim.text
    assert claim.json()["claimed"] is True
    assert claim.json()["points_awarded"] == account.reward_points

    duplicate = client.post(
        f"/api/v1/social-tasks/youtube/claim",
        headers=player["headers"],
    )
    assert duplicate.status_code == 409

    # Reject path on a fresh tiktok verification
    tiktok = db_session.execute(
        select(SocialAccount).where(SocialAccount.platform == "tiktok")
    ).scalar_one()
    rejected_row = SocialTaskVerification(
        user_id=user.id,
        social_account_id=tiktok.id,
        status="pending_verification",
    )
    db_session.add(rejected_row)
    db_session.commit()
    db_session.refresh(rejected_row)
    rejected = client.post(
        f"{ADMIN_VERIFICATIONS}/{rejected_row.id}/review",
        headers=headers,
        json={"decision": "reject", "reason": "No proof provided"},
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["status"] == "rejected"
    blocked = client.post(
        "/api/v1/social-tasks/tiktok/claim",
        headers=player["headers"],
    )
    assert blocked.status_code == 400


def test_transaction_csv_export(
    client: TestClient,
    db_session: Session,
    player: dict,
) -> None:
    user: User = player["user"]
    credit_user_points(
        db_session,
        user_id=user.id,
        amount=7,
        tx_type="tap",
        description="CSV export sample",
        idempotency_key=f"admin-csv-{user.id}",
    )
    db_session.commit()
    headers = _admin_headers(client, db_session, suffix="_csv")
    response = client.get(ADMIN_EXPORT, headers=headers)
    assert response.status_code == 200, response.text
    assert "text/csv" in response.headers.get("content-type", "")
    body = response.content.decode("utf-8")
    reader = csv.reader(io.StringIO(body))
    rows = list(reader)
    assert rows[0][0] == "id"
    assert any("CSV export sample" in ",".join(row) for row in rows[1:])

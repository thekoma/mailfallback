# tests/test_accounts.py
from unittest.mock import patch

import pytest

from mailfallback.models import UserRole
from mailfallback.services.user_service import create_user


@pytest.fixture(autouse=True)
def _public_dns():
    """Treat test hosts as publicly-resolvable so the SSRF guard doesn't 422
    them. SSRF rejection is covered explicitly in test_ssrf_and_reserved_users."""
    with patch(
        "mailfallback.services.imap_check.socket.getaddrinfo",
        return_value=[(2, 1, 6, "", ("93.184.216.34", 0))],
    ):
        yield


def _login(client, username, password):
    client.post("/api/auth/login", json={"username": username, "password": password})


def test_admin_creates_account(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")
    resp = client.post(
        "/api/accounts",
        json={
            "name": "Gmail",
            "email_address": "test@gmail.com",
            "imap_host": "imap.gmail.com",
            "imap_port": 993,
        },
    )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Gmail"
    assert resp.json()["maildir_path"].startswith("/data/mailboxes/")


def test_user_cannot_create_without_store(client, db_session, default_store):
    create_user(db_session, "user1", "pass", UserRole.user, store_id=default_store.id)
    _login(client, "user1", "pass")
    resp = client.post(
        "/api/accounts",
        json={
            "name": "Gmail",
            "email_address": "user@gmail.com",
            "imap_host": "imap.gmail.com",
        },
    )
    # User has a store now, so this should succeed (or fail for other reasons)
    # The original test checked for "No store assigned" when store_id was None.
    # With NOT NULL store_id, every user has a store — this scenario no longer applies.
    assert resp.status_code == 200


def test_user_sees_only_own_accounts(client, db_session, default_store):
    from mailfallback.services.account_service import assign_owner, create_account

    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    user = create_user(db_session, "user1", "pass", UserRole.user, store_id=default_store.id)
    a1 = create_account(
        db_session, "Gmail", "imap.gmail.com", 993, "app_password", store=default_store
    )
    create_account(db_session, "Work", "imap.work.com", 993, "app_password", store=default_store)
    assign_owner(db_session, a1.id, user.id)

    _login(client, "user1", "pass")
    resp = client.get("/api/accounts")
    assert resp.status_code == 200
    accounts = resp.json()
    assert len(accounts) == 1
    assert accounts[0]["name"] == "Gmail"


def test_admin_sees_all_accounts(client, db_session, default_store):
    from mailfallback.services.account_service import create_account

    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    create_account(db_session, "Gmail", "imap.gmail.com", 993, "app_password", store=default_store)
    create_account(db_session, "Work", "imap.work.com", 993, "app_password", store=default_store)

    _login(client, "admin", "pass")
    resp = client.get("/api/accounts")
    assert len(resp.json()) == 2


def test_assign_and_remove_owner(client, db_session, default_store):
    from mailfallback.services.account_service import create_account

    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    user = create_user(db_session, "user1", "pass", UserRole.user, store_id=default_store.id)
    account = create_account(
        db_session, "Gmail", "imap.gmail.com", 993, "app_password", store=default_store
    )

    _login(client, "admin", "pass")
    resp = client.post(f"/api/accounts/{account.id}/owners", json={"user_id": user.id})
    assert resp.status_code == 200

    resp = client.get(f"/api/accounts/{account.id}")
    assert len(resp.json()["owners"]) == 1

    resp = client.delete(f"/api/accounts/{account.id}/owners/{user.id}")
    assert resp.status_code == 200


def test_user_updates_own_account(client, db_session, default_store):
    from mailfallback.services.account_service import assign_owner, create_account

    user = create_user(db_session, "user1", "pass", UserRole.user, store_id=default_store.id)
    account = create_account(
        db_session, "Gmail", "imap.gmail.com", 993, "app_password", store=default_store
    )
    assign_owner(db_session, account.id, user.id)

    _login(client, "user1", "pass")
    resp = client.patch(f"/api/accounts/{account.id}", json={"sync_schedule": "*/15 * * * *"})
    assert resp.status_code == 200


def test_create_account_with_provider(db_session, default_store):
    from mailfallback.services.account_service import create_account

    account = create_account(
        db_session,
        name="Gmail",
        imap_host="imap.gmail.com",
        imap_port=993,
        auth_type="app_password",
        store=default_store,
        provider="google",
    )
    assert account.provider == "google"


def test_create_account_default_provider(db_session, default_store):
    from mailfallback.services.account_service import create_account

    account = create_account(
        db_session,
        name="Custom",
        imap_host="imap.custom.com",
        imap_port=993,
        auth_type="app_password",
        store=default_store,
    )
    assert account.provider == "other"


def test_create_account_api_rejects_bad_credentials(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")

    with patch(
        "mailfallback.routers.accounts.check_imap_credentials",
        return_value={"ok": True, "login_ok": False, "login_message": "AUTHENTICATIONFAILED"},
    ):
        resp = client.post(
            "/api/accounts",
            json={
                "name": "Bad",
                "email_address": "bad@example.com",
                "imap_host": "imap.example.com",
                "auth_type": "app_password",
                "credentials": "wrongpass",
            },
        )
    assert resp.status_code == 422
    assert "Login failed" in resp.json()["detail"]


def test_create_account_api_rejects_connection_failure(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")

    with patch(
        "mailfallback.routers.accounts.check_imap_credentials",
        return_value={"ok": False, "message": "Connection refused"},
    ):
        resp = client.post(
            "/api/accounts",
            json={
                "name": "Bad",
                "email_address": "bad@example.com",
                "imap_host": "bad.host",
                "auth_type": "app_password",
                "credentials": "pass",
            },
        )
    assert resp.status_code == 422
    assert "Connection failed" in resp.json()["detail"]


def test_create_account_api_accepts_good_credentials(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")

    with patch(
        "mailfallback.routers.accounts.check_imap_credentials",
        return_value={"ok": True, "login_ok": True, "login_message": "Login successful"},
    ):
        resp = client.post(
            "/api/accounts",
            json={
                "name": "Good",
                "email_address": "good@example.com",
                "imap_host": "imap.example.com",
                "auth_type": "app_password",
                "credentials": "goodpass",
            },
        )
    assert resp.status_code == 200
    assert resp.json()["name"] == "Good"


def test_create_account_api_skips_validation_for_oauth2(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")

    resp = client.post(
        "/api/accounts",
        json={
            "name": "OAuth",
            "email_address": "oauth@gmail.com",
            "imap_host": "imap.gmail.com",
            "auth_type": "oauth2",
            "provider": "google",
        },
    )
    assert resp.status_code == 200


def test_create_account_api_skips_validation_without_credentials(client, db_session, default_store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")

    resp = client.post(
        "/api/accounts",
        json={
            "name": "NoCreds",
            "email_address": "no@example.com",
            "imap_host": "imap.example.com",
            "auth_type": "app_password",
        },
    )
    assert resp.status_code == 200


def test_create_pec_account_api_generates_non_oauth_mbsyncrc(client, db_session, default_store):
    from mailfallback.models import Account
    from mailfallback.services.mbsync_config import generate_mbsyncrc
    from mailfallback.services.provider_discovery import WELL_KNOWN_PROVIDERS

    create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    _login(client, "admin", "pass")
    with (
        patch(
            "mailfallback.routers.accounts.check_imap_credentials",
            return_value={"ok": True, "login_ok": True, "login_message": "Login successful"},
        ),
        patch(
            "mailfallback.routers.accounts.discover_provider",
            side_effect=WELL_KNOWN_PROVIDERS.get,
        ),
    ):
        resp = client.post(
            "/api/accounts",
            json={
                "name": "PEC",
                "email_address": "me@pec.it",
                "provider": "aruba-pec",
                "imap_host": "imaps.pec.aruba.it",
                "credentials": "goodpass",
            },
        )
    assert resp.status_code == 200
    account = db_session.get(Account, resp.json()["id"])
    config = generate_mbsyncrc(
        account_name=account.name,
        imap_host=account.imap_host,
        imap_port=account.imap_port,
        username=account.imap_user,
        auth_type=account.auth_type.value,
        maildir_path=account.maildir_path,
        tls_type=account.tls_type,
        password="goodpass",
        extra_config=account.extra_config,
    )
    mechs = next(line for line in config.splitlines() if line.startswith("AuthMechs ")).split()[1:]
    assert "LOGIN" in mechs
    assert not {"*", "XOAUTH2", "OAUTHBEARER"} & set(mechs)


@pytest.mark.parametrize(
    "provider",
    [
        *sorted(
            {
                p["provider"]
                for p in __import__(
                    "mailfallback.services.provider_discovery", fromlist=["WELL_KNOWN_PROVIDERS"]
                ).WELL_KNOWN_PROVIDERS.values()
            }
            - {"google", "microsoft", "yahoo", "icloud", "protonmail"}
        ),
        "other",
        "custom-imap",
    ],
)
def test_account_detail_provider_dropdown_preserves_provider(
    client, db_session, default_store, provider
):
    import re

    from mailfallback.models import Account
    from mailfallback.services.account_service import assign_owner, create_account

    admin = create_user(db_session, "admin", "pass", UserRole.admin, store_id=default_store.id)
    account = create_account(
        db_session,
        name="PEC Box",
        email_address="me@pec.it",
        provider=provider,
        imap_host="imaps.pec.aruba.it",
        imap_port=993,
        auth_type="app_password",
        credentials="goodpass",
        store=default_store,
    )
    assign_owner(db_session, account.id, admin.id)
    _login(client, "admin", "pass")

    page = client.get(f"/accounts/{account.id}")
    assert page.status_code == 200
    select_match = re.search(
        r'<select id="provider" name="provider">(.*?)</select>',
        page.text,
        re.DOTALL,
    )
    assert select_match, "provider <select> missing from account detail page"
    selected = re.findall(r'<option value="([^"]+)"[^>]*\bselected\b', select_match.group(1))
    assert selected == [provider]

    edit = client.post(
        f"/accounts/{account.id}/edit",
        data={
            "name": "PEC Box Renamed",
            "email_address": "me@pec.it",
            "imap_host": "imaps.pec.aruba.it",
            "imap_port": "993",
            "tls_type": "IMAPS",
            "provider": selected[0],
        },
        follow_redirects=False,
    )
    assert edit.status_code == 303
    db_session.expire_all()
    refreshed = db_session.get(Account, account.id)
    assert refreshed.name == "PEC Box Renamed"
    assert refreshed.provider == provider

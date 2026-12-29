"""Saving a backup policy must reach the running scheduler, not only the DB."""

import pytest
from sqlalchemy.orm import sessionmaker

import mailfallback.services.scheduler as sched
from mailfallback.models import Account, BackupPolicy, Repository, UserRole
from mailfallback.services.user_service import create_user


@pytest.fixture
def live_scheduler(db_session, monkeypatch):
    """A running but paused scheduler, so that no job ever fires."""
    if sched.scheduler.running:
        sched.scheduler.shutdown(wait=False)
    sched.scheduler.remove_all_jobs()
    monkeypatch.setattr(sched, "SessionLocal", sessionmaker(bind=db_session.get_bind()))
    sched.scheduler.start(paused=True)
    try:
        yield sched.scheduler
    finally:
        sched.scheduler.remove_all_jobs()
        sched.scheduler.shutdown(wait=False)


def _setup(client, db_session, store):
    create_user(db_session, "admin", "pass", UserRole.admin, store_id=store.id)
    client.post("/api/auth/login", json={"username": "admin", "password": "pass"})
    acc = Account(name="pec", imap_host="h", maildir_path="/data/m/pec", store_id=store.id)
    repo = Repository(
        name="r", backend_type="s3", restic_password="enc"
    )  # pragma: allowlist secret
    db_session.add_all([acc, repo])
    db_session.commit()
    return acc.id, repo.id


def _save(client, acc_id, repo_id, schedule):
    resp = client.post(
        f"/accounts/{acc_id}/backup/configure",
        data={"destination_id": repo_id, "schedule": schedule},
        follow_redirects=False,
    )
    assert resp.status_code == 303


def test_new_policy_is_scheduled(client, db_session, default_store, live_scheduler):
    acc_id, repo_id = _setup(client, db_session, default_store)
    _save(client, acc_id, repo_id, "0 2 * * *")
    policy = db_session.query(BackupPolicy).one()
    assert live_scheduler.get_job(f"backup-{policy.id}") is not None


def test_changed_schedule_is_applied(client, db_session, default_store, live_scheduler):
    acc_id, repo_id = _setup(client, db_session, default_store)
    _save(client, acc_id, repo_id, "0 2 * * *")
    sched.refresh_scheduler()
    _save(client, acc_id, repo_id, "30 5 * * *")
    policy = db_session.query(BackupPolicy).one()
    trigger = str(live_scheduler.get_job(f"backup-{policy.id}").trigger)
    assert "hour='5'" in trigger and "minute='30'" in trigger

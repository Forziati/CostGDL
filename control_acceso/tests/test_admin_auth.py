from datetime import datetime, timedelta, timezone

from core.admin_auth import GENERIC_ERROR, attempt_login, session_state_valid
from core.security import hash_password
from tests.fakes import SETTINGS, FakeRepo


class AdminRepo(FakeRepo):
    def __init__(self):
        super().__init__()
        self.admins = {"admin": dict(id=1, username="admin", password_hash=hash_password("Clave-Segura-2024"),
                                     active=True, failed_attempts=0, locked_until=None)}

    def get_admin(self, u):
        return self.admins.get(u)

    def update_admin(self, aid, values):
        self.admins[next(k for k, v in self.admins.items() if v["id"] == aid)].update(values)


def test_login_ok_and_resets_counters():
    r = AdminRepo(); r.admins["admin"]["failed_attempts"] = 3
    admin, err = attempt_login(r, SETTINGS, " Admin ", "Clave-Segura-2024")
    assert admin and not err and r.admins["admin"]["failed_attempts"] == 0


def test_wrong_password_and_unknown_user_same_message():
    r = AdminRepo()
    assert attempt_login(r, SETTINGS, "admin", "mala")[1] == GENERIC_ERROR
    assert attempt_login(r, SETTINGS, "nadie", "mala")[1] == GENERIC_ERROR


def test_lockout_after_max_failures_blocks_even_correct_password():
    r = AdminRepo()
    for _ in range(SETTINGS.admin_max_failures):
        attempt_login(r, SETTINGS, "admin", "mala")
    admin, err = attempt_login(r, SETTINGS, "admin", "Clave-Segura-2024")
    assert admin is None and "bloqueada" in err


def test_lock_expires():
    r = AdminRepo()
    r.admins["admin"]["locked_until"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    assert attempt_login(r, SETTINGS, "admin", "Clave-Segura-2024")[0]


def test_inactive_admin_cannot_login():
    r = AdminRepo(); r.admins["admin"]["active"] = False
    assert attempt_login(r, SETTINGS, "admin", "Clave-Segura-2024")[0] is None


def test_session_timeouts():
    s = {"login_ts": 1000.0, "last_seen_ts": 1000.0}
    assert session_state_valid(s, SETTINGS, 1000 + 60)
    assert not session_state_valid(s, SETTINGS, 1000 + SETTINGS.admin_idle_minutes * 60 + 1)
    s2 = {"login_ts": 0.0, "last_seen_ts": SETTINGS.admin_session_hours * 3600}
    assert not session_state_valid(s2, SETTINGS, SETTINGS.admin_session_hours * 3600 + 10)
    assert not session_state_valid(None, SETTINGS, 0)

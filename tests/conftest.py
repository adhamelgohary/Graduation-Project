import os
import sys
from unittest.mock import MagicMock

import pytest

# Make project root importable when pytest is invoked from anywhere.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import app as app_module  # noqa: E402
import routes.password_reset  # noqa: E402,F401  (registered by app.py)
from routes.login import User  # noqa: E402


class Result:
    """Scripted result returned by a FakeCursor.execute call."""

    def __init__(self, rows=None, one=..., rowcount=None, lastrowid=None,
                 description=None, error=None):
        self.rows = list(rows) if rows is not None else []
        self.one = one
        self.rowcount = rowcount
        self.lastrowid = lastrowid
        self.description = description
        self.error = error


class FakeCursor:
    def __init__(self, connection, dictionary=False):
        self.connection = connection
        self.dictionary = dictionary
        self.db = connection.db
        self.closed = False
        self._result = Result()
        self._index = 0

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def execute(self, sql, params=None):
        self.db.queries.append((sql, params))
        self._result = self.db._match(sql, params)
        if self._result.error is not None:
            error = self._result.error
            if isinstance(error, type):
                error = error("simulated database error")
            raise error
        self._index = 0
        rows = self._result.rows
        if self._result.rowcount is not None:
            self.rowcount = self._result.rowcount
        elif sql.lstrip().upper().startswith(("SELECT", "SHOW", "DESCRIBE", "EXPLAIN")):
            self.rowcount = len(rows)
        else:
            self.rowcount = 1
        if self._result.lastrowid is not None:
            self.lastrowid = self._result.lastrowid
        elif sql.lstrip().upper().startswith(("INSERT", "REPLACE")):
            self.lastrowid = 1
        else:
            self.lastrowid = 0
        self.description = self._result.description
        return None

    def executemany(self, sql, seq_params=None):
        self.db.queries.append((sql, seq_params))
        self.db.executemany_calls.append((sql, seq_params))
        self._result = Result(rowcount=len(seq_params or []), lastrowid=0)
        self._index = 0
        return None

    def fetchone(self):
        if self._result.one is not ...:
            return self._result.one
        rows = self._result.rows
        if self._index >= len(rows):
            return None
        row = rows[self._index]
        self._index += 1
        return self._convert(row)

    def fetchall(self):
        rows = self._result.rows[self._index:]
        self._index = len(self._result.rows)
        return [self._convert(r) for r in rows]

    def fetchmany(self, size=1):
        rows = self._result.rows[self._index:self._index + size]
        self._index += len(rows)
        return [self._convert(r) for r in rows]

    def _convert(self, row):
        if not self.dictionary and isinstance(row, dict):
            return tuple(row.values())
        return row

    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None:
                return
            yield row

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, db):
        self.db = db
        self.closed = False
        self.broken = False
        self.autocommit = False
        self.database = "Health_Guide"
        self.commits = 0
        self.rollbacks = 0
        self.transactions = 0

    def is_connected(self):
        return not self.closed and not self.broken

    def cursor(self, **kwargs):
        return FakeCursor(self, dictionary=kwargs.get("dictionary", False))

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def start_transaction(self):
        self.transactions += 1

    def close(self):
        self.closed = True

    def ping(self, **kwargs):
        if not self.is_connected():
            raise RuntimeError("connection is closed")


class FakeDB:
    """Rule-based stand-in for mysql-connector.

    Tests configure responses by SQL substring:

        fake_db.on("FROM users", rows=[{...}])
        fake_db.on("SELECT COUNT", one={"total": 3})
        fake_db.error("INSERT INTO users", mysql.connector.Error("boom"))

    Unmatched queries return an empty result set. Every new
    get_db_connection() call creates a fresh FakeConnection sharing rules.
    """

    def __init__(self):
        self.rules = []
        self.queries = []
        self.connections = []
        self.executemany_calls = []
        self.available = True
        self.connect_error = None

    def on(self, match, rows=None, one=..., rowcount=None, lastrowid=None,
           description=None):
        self.rules.append((match, Result(rows=rows, one=one, rowcount=rowcount,
                                         lastrowid=lastrowid,
                                         description=description)))
        return self

    def error(self, match, error):
        self.rules.append((match, Result(error=error)))
        return self

    def _match(self, sql, params):
        for match, result in reversed(self.rules):
            if callable(match):
                try:
                    if match(sql, params):
                        return result
                except Exception:
                    continue
            elif str(match).lower() in sql.lower():
                return result
        return Result()

    def new_connection(self):
        if self.connect_error is not None:
            raise self.connect_error
        if not self.available:
            return None
        conn = FakeConnection(self)
        self.connections.append(conn)
        return conn

    def executed(self, substring=None):
        if substring is None:
            return [q for q, _ in self.queries]
        return [q for q, _ in self.queries if substring.lower() in q.lower()]

    def params_for(self, substring):
        return [p for q, p in self.queries if substring.lower() in q.lower()]


def _make_user(role="admin", user_id=1, **overrides):
    status = overrides.pop("account_status", "active")
    verification = overrides.pop("doctor_verification_status", None)
    if role == "doctor" and verification is None:
        verification = "approved"
    data = {
        "user_id": user_id,
        "username": f"{role}user",
        "email": f"{role}@example.com",
        "password": "hashed",
        "user_type": role,
        "account_status": status,
        "first_name": role.title(),
        "last_name": "User",
        "profile_picture": None,
        "phone": "1234567890",
        "doctor_verification_status": verification,
    }
    data.update(overrides)
    return User(data)


USER_FACTORIES = {
    "admin": lambda user_id=1, **kw: _make_user("admin", user_id, **kw),
    "doctor": lambda user_id=2, **kw: _make_user("doctor", user_id, **kw),
    "patient": lambda user_id=3, **kw: _make_user("patient", user_id, **kw),
    "nutritionist": lambda user_id=4, **kw: _make_user("nutritionist", user_id, **kw),
}


@pytest.fixture(autouse=True)
def _clear_module_caches():
    import routes.Website
    for name, module in list(sys.modules.items()):
        if module is not None and name.startswith("routes"):
            if hasattr(module, "ENUM_CACHE"):
                module.ENUM_CACHE.clear()
            if hasattr(module, "ENUM_CACHE_APPT"):
                module.ENUM_CACHE_APPT.clear()
    yield


@pytest.fixture(scope="session")
def flask_app():
    app_module.app.config.update(TESTING=True, SECRET_KEY="test-secret-key")
    return app_module.app


@pytest.fixture
def app(flask_app):
    original_config = dict(flask_app.config)
    flask_app.config.update(TESTING=True)
    yield flask_app
    flask_app.config.clear()
    flask_app.config.update(original_config)


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def fake_db(monkeypatch):
    import mysql.connector
    import db as db_module

    fake = FakeDB()

    def fake_get_connection():
        return fake.new_connection()

    for name, module in list(sys.modules.items()):
        if module is None:
            continue
        if (name == "db" or name.startswith("routes") or name.startswith("utils")):
            if hasattr(module, "get_db_connection"):
                monkeypatch.setattr(module, "get_db_connection", fake_get_connection,
                                    raising=False)
    monkeypatch.setattr(db_module, "get_db_connection", fake_get_connection,
                        raising=False)
    return fake


@pytest.fixture
def render_template_mock(monkeypatch):
    mock = MagicMock(return_value="RENDERED")

    def fake_render(template_name, *args, **kwargs):
        return mock(template_name, **kwargs)

    import app as app_mod
    for name, module in list(sys.modules.items()):
        if module is None:
            continue
        if (name == "routes" or name.startswith("routes.") or name == "app"):
            if hasattr(module, "render_template"):
                monkeypatch.setattr(module, "render_template", fake_render,
                                    raising=False)
    return mock


@pytest.fixture
def login_as(client, monkeypatch):
    from routes.login import login_manager

    def _login(role="admin", user_id=None, **overrides):
        if isinstance(role, User):
            user = role
        else:
            factory = USER_FACTORIES[role]
            user = factory(user_id=user_id or {
                "admin": 1, "doctor": 2, "patient": 3, "nutritionist": 4
            }[role], **overrides)
        monkeypatch.setattr(login_manager, "_user_callback", lambda _uid: user)
        with client.session_transaction() as sess:
            sess["_user_id"] = user.get_id()
            sess["_fresh"] = True
        return user

    return _login


@pytest.fixture
def flashes(client):
    def _get():
        with client.session_transaction() as sess:
            return list(sess.get("_flashes", []))
    return _get

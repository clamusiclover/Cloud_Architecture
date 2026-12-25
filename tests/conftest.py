import os

import pytest

from app import create_app
from app.auth import password_mark
from app.models import User, db


@pytest.fixture()
def app(tmp_path):
    """SQLite by default. TEST_DATABASE_URL runs the same tests on MySQL, which is stricter
    (column lengths, number ranges). It must be an empty throwaway database: every table is dropped."""
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path/'test.db'}"
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": url, "SECRET_KEY": "test"})
    with app.app_context():
        if not url.startswith("sqlite"):
            db.drop_all()
            db.create_all()
        yield app
        db.session.remove()
        db.engine.dispose()


@pytest.fixture()
def login_as(app):
    """login_as("cs") returns a client signed in as a user with that role (named <role>-user)."""
    def make(role):
        user = User(username=f"{role}-user", role=role, password_hash="unused")
        db.session.add(user)
        db.session.commit()
        client = app.test_client()
        with client.session_transaction() as s:
            s["uid"], s["pw"], s["code_ok"] = user.id, password_mark(user), role == "admin"
        return client
    return make


@pytest.fixture()
def client(login_as):
    return login_as("admin")

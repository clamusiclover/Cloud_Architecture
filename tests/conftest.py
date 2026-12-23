import pytest

from app import create_app
from app.models import User, db


@pytest.fixture()
def app(tmp_path):
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{tmp_path/'test.db'}",
                      "SECRET_KEY": "test"})
    with app.app_context():
        yield app
        db.session.remove()


@pytest.fixture()
def login_as(app):
    """login_as("cs") returns a client signed in as a user with that role (named <role>-user)."""
    def make(role):
        user = User(username=f"{role}-user", role=role, password_hash="unused")
        db.session.add(user)
        db.session.commit()
        client = app.test_client()
        with client.session_transaction() as s:
            s["uid"] = user.id
        return client
    return make


@pytest.fixture()
def client(login_as):
    return login_as("admin")

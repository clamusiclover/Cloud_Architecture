"""Shipment tracking prototype for CT141 Scenario 04 (Regional Logistics).

Runs locally on SQLite by default and on Amazon RDS MySQL in the Learner Lab
by setting DATABASE_URL (see .env.example).
"""
import os
from datetime import timedelta

from flask import Flask

from .models import db


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-only-change-me"),
        # Lax: other websites cannot send a signed-in user's cookie with a POST (CSRF).
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=8),  # one shift
        SQLALCHEMY_DATABASE_URI=os.environ.get(
            "DATABASE_URL", "sqlite:///" + os.path.join(app.instance_path, "logistics.db")
        ),
        SQLALCHEMY_ENGINE_OPTIONS={"pool_pre_ping": True},
        MAX_CONTENT_LENGTH=2 * 1024 * 1024,  # 2 MB CSV uploads
        SIMULATE_OUTAGE=False,
        RETRY_MAX_ATTEMPTS=5,
        DEPOTS=["DEP-A", "DEP-B", "DEP-C", "HQ-CENTRAL"],
        CATEGORIES=["Parcel", "Pallet", "Container", "Cold chain", "Bulky"],
        # Flow 4: when a queue URL is set (EC2 .env), UI/API milestones go to SQS and the
        # SQS worker writes them. Unset locally, so updates are written straight to the DB.
        SQS_QUEUE_URL=os.environ.get("SQS_QUEUE_URL") or None,
        MILESTONES_VIA_SQS=os.environ.get("MILESTONES_VIA_SQS", "on").lower() not in ("off", "0", "false"),
    )
    if test_config:
        app.config.update(test_config)

    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)

    from . import api, auth, cli, views

    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    app.register_blueprint(api.bp)
    cli.register(app)

    with app.app_context():
        db.create_all()

    return app

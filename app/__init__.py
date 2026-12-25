"""Shipment tracking prototype for CT141 Scenario 04 (Regional Logistics).

Runs locally on SQLite by default and on Amazon RDS MySQL in the Learner Lab
by setting DATABASE_URL (see .env.example).
"""
import os
from datetime import timedelta

from flask import Flask, g, jsonify, render_template, request

from .models import DB_DOWN, add_new_columns, db, one_server_at_a_time, rest_after_slow_failure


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
        SQS_DLQ_URL=os.environ.get("SQS_DLQ_URL") or None,   # only to show its count on the Retry page
        # Flows 1 to 3: when set, the Import page puts the file in this bucket for the Lambda validator.
        IMPORT_BUCKET=os.environ.get("IMPORT_BUCKET") or None,
        # Shown to customers on the tracking page. Both are made up: .example and 0000 reach nobody.
        SUPPORT_PHONE=os.environ.get("SUPPORT_PHONE", "03-0000 0000"),
        SUPPORT_EMAIL=os.environ.get("SUPPORT_EMAIL", "help@logitrack.example"),
        LEAVING_FILE="/run/logitrack-leaving",   # there while this server is being shut down
        MILESTONES_VIA_SQS=os.environ.get("MILESTONES_VIA_SQS", "on").lower() not in ("off", "0", "false"),
    )
    if test_config:
        app.config.update(test_config)
    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("mysql"):
        # Give up quickly when RDS is down, so the page can answer and the update can be queued.
        # READ COMMITTED: after waiting for a locked shipment, read what the other update has just saved.
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
            "pool_pre_ping": True, "isolation_level": "READ COMMITTED", "connect_args": {"connect_timeout": 3, "read_timeout": 30, "write_timeout": 30}}

    os.makedirs(app.instance_path, exist_ok=True)
    db.init_app(app)

    from . import api, auth, cli, services, views
    app.session_interface = auth.Sessions()

    def create_tables():
        """The app must also start during a database outage, to accept updates into the queue."""
        try:
            with one_server_at_a_time():
                db.create_all()
                add_new_columns()
            app.extensions["tables_ready"] = True
        except DB_DOWN as exc:
            db.session.rollback()
            app.logger.warning("tables not checked, will try again: %s", exc.orig)
        return app.extensions.get("tables_ready", False)

    @app.before_request
    def tables_ready():
        g.db_down = False
        if not app.extensions.get("tables_ready") and request.endpoint not in ("api.health", "static"):
            g.db_down = not create_tables()

    def database_down(exc):
        app.logger.error("database unavailable: %s", getattr(exc, "orig", exc))
        db.session.rollback()
        g.db_down = True
        if auth.is_api():
            return jsonify(error="the database is not available, nothing was saved, try again later"), 503
        if request.endpoint == "views.track":
            return render_template("track.html", unavailable=True), 503
        return render_template("unavailable.html", saved=False), 503

    for error in (*DB_DOWN, services.DatabaseDown):
        app.register_error_handler(error, database_down)

    app.register_blueprint(auth.bp)
    app.register_blueprint(views.bp)
    app.register_blueprint(api.bp)
    cli.register(app)

    with app.app_context():
        rest_after_slow_failure(db.engine)
        create_tables()

    return app

"""Sign-in and roles (R19). Stands in for Amazon Cognito, which the Learner Lab does not offer.

Every page and API call needs a signed-in user, except the ones in PUBLIC. What each
role may do follows Table 15 of the A2 report:

* cs        look up shipments and their history
* operator  the above, plus create shipments, import batches and record milestones
* admin     the above, plus edit and delete shipments, failure injection and the audit log
"""
import os
import secrets
from functools import wraps
from types import SimpleNamespace

from flask import (Blueprint, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from . import services
from .models import DB_DOWN, ROLES, User, db

bp = Blueprint("auth", __name__)

PUBLIC = {"auth.login", "auth.api_login", "api.health", "static"}
# Still work while the database is down: the update goes to the queue (A2 Section 8.3)
QUEUE_ONLY = {"views.milestone_add", "api.add_milestone"}
ROLE_LABELS = {"operator": "Operator", "cs": "Customer service", "admin": "Administrator"}
DEMO_USERS = {"operator1": "operator", "cs1": "cs", "admin1": "admin"}
MIN_PASSWORD = 8
# Checked when the username is unknown, so a wrong username takes as long as a wrong password.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(8))


# ---------------------------------------------------------------- who is signed in
def is_api():
    return request.path.startswith("/api/")


@bp.before_app_request
def require_login():
    g.user = None
    if request.endpoint in PUBLIC:
        return None                      # /health must answer even when the database is down
    uid = session.get("uid")
    try:
        g.user = db.session.get(User, uid) if uid and not g.db_down else None
    except DB_DOWN:
        db.session.rollback()
        g.db_down = True
    if g.db_down:
        if request.endpoint in QUEUE_ONLY and uid and session.get("role"):
            # The user cannot be looked up, so use the name and role from the signed cookie.
            g.user = SimpleNamespace(id=uid, username=session["name"], role=session["role"])
            return None
        raise services.DatabaseDown("sign-in could not be checked")
    if g.user:
        return None
    if is_api():
        return jsonify(error="sign in first (POST /api/login)"), 401
    return redirect(url_for("auth.login", next=request.full_path if request.method == "GET" else None))


@bp.app_context_processor
def inject_user():
    user = g.get("user")
    role = user.role if user else None
    return {"user": user, "ROLE_LABELS": ROLE_LABELS,
            "can_write": role in ("operator", "admin"), "is_admin": role == "admin"}


def roles(*allowed):
    """Let only these roles use a view. Others get 403."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if g.user.role not in allowed:
                if is_api():
                    return jsonify(error=f"role '{g.user.role}' is not allowed to do this"), 403
                return render_template("forbidden.html", allowed=allowed), 403
            return view(*args, **kwargs)
        return wrapped
    return decorator


# ---------------------------------------------------------------- sign in / out
def sign_in(username, password):
    user = User.query.filter_by(username=str(username or "").strip().lower()).first()
    ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, str(password or ""))
    if not (user and ok):
        return None
    session.clear()
    session["uid"], session["name"], session["role"] = user.id, user.username, user.role
    session.permanent = True             # ends after PERMANENT_SESSION_LIFETIME
    return user


def safe_next(target):
    """Only follow links inside this site after sign-in."""
    # isprintable: browsers drop tabs and line breaks, so "/<tab>/other.site" would become "//other.site"
    if target and target.startswith("/") and not target.startswith(("//", "/\\")) and target.isprintable():
        return target
    return url_for("views.dashboard")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if sign_in(request.form.get("username"), request.form.get("password")):
            return redirect(safe_next(request.args.get("next")))
        flash("Wrong username or password.", "error")
        return render_template("login.html"), 401
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/api/login", methods=["POST"])
def api_login():
    """Body: {username, password}. Sets the same session cookie as the web page."""
    data = request.get_json(force=True, silent=True)
    data = data if isinstance(data, dict) else {}
    user = sign_in(data.get("username"), data.get("password"))
    if not user:
        return jsonify(error="wrong username or password"), 401
    return jsonify(username=user.username, role=user.role)


# ---------------------------------------------------------------- managing users (flask create-user, seed)
def save_user(username, role, password):
    """Create a user, or give an existing one a new role and password."""
    username = username.strip().lower()
    if not username or len(username) > 60:
        raise ValueError("username must have 1 to 60 characters")
    if role not in ROLES:
        raise ValueError(f"role must be one of {', '.join(ROLES)}")
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"password must have at least {MIN_PASSWORD} characters")
    user = User.query.filter_by(username=username).first()
    services.write_audit("user", f"user:{username}", {"role": user.role} if user else None, {"role": role})
    if not user:
        user = User(username=username)
        db.session.add(user)
    user.role, user.password_hash = role, generate_password_hash(password)
    db.session.commit()
    return user


def seed_users():
    """Create the missing demo users. The password comes from DEMO_PASSWORD, or is made up and shown once."""
    missing = [u for u in DEMO_USERS if not User.query.filter_by(username=u).first()]
    if not missing:
        return "Demo users already exist - skipped."
    given = os.environ.get("DEMO_PASSWORD")
    password = given or secrets.token_urlsafe(9)
    for username in missing:
        save_user(username, DEMO_USERS[username], password)
    shown = "the one in DEMO_PASSWORD" if given else f"{password}   (shown once, write it down)"
    return f"Created demo users {', '.join(missing)}. Password: {shown}"

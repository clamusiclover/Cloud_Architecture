"""Sign-in and roles (R19). Stands in for Amazon Cognito, which the Learner Lab does not offer.

Every page and API call needs a signed-in user, except the ones in PUBLIC. What each
role may do follows Table 15 of the A2 report:

* cs        look up shipments and their history
* operator  the above, plus create shipments, import batches and record milestones
* admin     the above, plus edit and delete shipments, manage users, failure injection and the audit log
"""
import hashlib
import os
import re
import secrets
from functools import wraps
from types import SimpleNamespace

from flask import (Blueprint, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import services
from .models import DB_DOWN, ROLES, User, db, utcnow

bp = Blueprint("auth", __name__)

PUBLIC = {"auth.login", "auth.api_login", "api.health", "static", "views.track"}
# Still work while the database is down: the update goes to the queue (A2 Section 8.3)
QUEUE_ONLY = {"views.milestone_add", "api.add_milestone"}
ROLE_LABELS = {"operator": "Operator", "cs": "Customer service", "admin": "Administrator"}
DEMO_USERS = {"operator1": "operator", "cs1": "cs", "admin1": "admin"}
MIN_PASSWORD = 8
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,59}")
# Checked when the username is unknown, so a wrong username takes as long as a wrong password.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(8))


# ---------------------------------------------------------------- who is signed in
def is_api():
    return request.path.startswith("/api/")


def password_mark(user):
    """Kept in the session. It changes with the password, so a new password ends the old sessions."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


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
    if g.user and (g.user.switched_off_at or session.get("pw") != password_mark(g.user)):
        g.user = None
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
    """Start a session, or raise ValueError with the reason."""
    user = User.query.filter_by(username=str(username or "").strip().lower()).first()
    ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, str(password or ""))
    if not (user and ok):
        raise ValueError("Wrong username or password.")
    if user.switched_off_at:             # only said to somebody who knows the password
        raise ValueError("This account is switched off. Ask your administrator.")
    session.clear()
    session["uid"], session["name"], session["role"] = user.id, user.username, user.role
    session["pw"] = password_mark(user)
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
        try:
            sign_in(request.form.get("username"), request.form.get("password"))
            return redirect(safe_next(request.args.get("next")))
        except ValueError as exc:
            flash(str(exc), "error")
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
    try:
        user = sign_in(data.get("username"), data.get("password"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 401
    return jsonify(username=user.username, role=user.role)


# ---------------------------------------------------------------- managing users (Users page, flask create-user, seed)
def save_user(username, role, password, new=False):
    """Create a user, or give an existing one a new role and password.

    An empty password keeps the one an existing user has. With new=True a name that is taken is
    refused, so that adding a user can never reset somebody else's account."""
    username = str(username or "").strip().lower()
    user = User.query.filter_by(username=username).first()
    if user and new:
        raise ValueError(f"Username '{username}' is already taken.")
    # The audit log names users next to "system" and "file:<name>", so nobody may be called that.
    if not user and (username == "system" or not USERNAME_RE.fullmatch(username)):
        raise ValueError("Username must have 1 to 60 characters: letters a to z, digits, dot, dash or underscore, "
                         "starting with a letter or digit, and not 'system'.")
    if role not in ROLES:
        raise ValueError(f"Role must be one of {', '.join(ROLES)}.")
    if (password or not user) and len(password or "") < MIN_PASSWORD:
        raise ValueError(f"Password must have at least {MIN_PASSWORD} characters.")
    before = {"role": user.role} if user else None
    after = {"role": role, "password": "changed"} if user and password else {"role": role}
    if after == before:
        return user
    services.write_audit("user", f"user:{username}", before, after)
    if not user:
        user = User(username=username)
        db.session.add(user)
    user.role = role
    if password:
        user.password_hash = generate_password_hash(password)
    try:
        db.session.commit()
    except IntegrityError:               # somebody else added the same name a moment ago
        db.session.rollback()
        raise ValueError(f"Username '{username}' is already taken.")
    return user


def switch_account(user, on):
    """Somebody whose account is off cannot sign in, and is signed out with their next click.
    Nothing is deleted, so the history and the audit log keep their name."""
    if on == (user.switched_off_at is None):
        return
    before, after = ("off", "on") if on else ("on", "off")
    services.write_audit("user", f"user:{user.username}", {"account": before}, {"account": after})
    user.switched_off_at = None if on else utcnow()
    db.session.commit()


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

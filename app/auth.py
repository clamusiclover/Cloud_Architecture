"""Sign-in and roles (R19). Stands in for Amazon Cognito, which the Learner Lab does not offer.

Every page and API call needs a signed-in user, except the ones in PUBLIC. What each
role may do follows Table 15 of the A2 report:

* cs        look up shipments and their history
* operator  the above, plus create shipments, import batches and record milestones
* admin     the above, plus edit and delete shipments, manage users, failure injection and the audit log

An administrator also needs a code from an authenticator app. Five wrong passwords or codes in a row lock
the account for a few minutes (LOCK_MINUTES).
"""
import hashlib
import os
import re
import secrets
import time
from datetime import timedelta
from functools import wraps
from types import SimpleNamespace

from flask import (Blueprint, flash, g, jsonify, redirect, render_template, request, session,
                   url_for)
from flask.sessions import SecureCookieSessionInterface
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from . import second_step, services
from .models import DB_DOWN, ROLES, User, db, utcnow

bp = Blueprint("auth", __name__)
PUBLIC = {"auth.login", "auth.login_code", "auth.api_login", "api.health", "static", "views.track"}
# Still work while the database is down: the update goes to the queue (A2 Section 8.3)
QUEUE_ONLY = {"views.milestone_add", "api.add_milestone"}
ROLE_LABELS = {"operator": "Operator", "cs": "Customer service", "admin": "Administrator"}
DEMO_USERS = {"operator1": "operator", "cs1": "cs", "admin1": "admin"}
MIN_PASSWORD = 8
MAX_TRIES, LOCK_MINUTES = 5, 3
LOCK_TIME = timedelta(minutes=LOCK_MINUTES)
CODE_TIME = 10 * 60         # seconds between the password and the code
WAIT_RULE = f"After {MAX_TRIES} wrong tries you have to wait {LOCK_MINUTES} minutes."
WRONG = f"Wrong username or password. {WAIT_RULE}"
WRONG_CODE = f"This code is not right. Wait for the next one and try again. {WAIT_RULE}"
USERNAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,59}")
# Checked when the username is unknown, so a wrong username takes as long as a wrong password.
_DUMMY_HASH = generate_password_hash(secrets.token_hex(8))


# ---------------------------------------------------------------- who is signed in
def came_over_https():
    """Set by the HTTPS gateway, which overwrites what a visitor sends. Locally there is no gateway."""
    return request.headers.get("X-Client-Proto") == "https"


class Sessions(SecureCookieSessionInterface):
    """A cookie from the HTTPS address is never sent over plain HTTP (R17)."""
    def get_cookie_secure(self, app):
        return came_over_https()


@bp.after_app_request
def safe_headers(response):
    """Stay on HTTPS (R17). No other website may show the app in a frame, and none learns which page a visitor came from."""
    response.headers.update({"X-Frame-Options": "DENY", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin"})
    if came_over_https():
        response.headers["Strict-Transport-Security"] = "max-age=31536000"
    return response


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
    if g.user and (g.user.switched_off_at or session.get("pw") != password_mark(g.user)
                   or needs_code(g.user) and not session.get("code_ok")):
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
def needs_code(user):
    return user.role == "admin"


def count_wrong_try(user):
    user.wrong_tries = User.wrong_tries + 1      # added by the database, so tries at the same moment all count
    db.session.commit()
    if user.wrong_tries >= MAX_TRIES:
        user.wrong_tries, user.locked_until = 0, utcnow() + LOCK_TIME
        services.write_audit("user", f"user:{user.username}", None, {"sign-in": f"locked for {LOCK_MINUTES} minutes"})
        db.session.commit()


def check_password(username, password):
    """The user, or ValueError with the reason. A locked account gets the same answer as a wrong password,
    so somebody who guesses does not learn that the last guess was right."""
    user = User.query.filter_by(username=str(username or "").strip().lower()).first()
    ok = check_password_hash(user.password_hash if user else _DUMMY_HASH, str(password or ""))
    if not user or user.locked:
        raise ValueError(WRONG)
    if not ok:
        count_wrong_try(user)
        raise ValueError(WRONG)
    if user.switched_off_at:             # only said to somebody who knows the password
        raise ValueError("This account is switched off. Ask your administrator.")
    return user


def count_here(username):
    """Count a wrong try for this name in this browser, and give the seconds to wait after the fifth.

    The lock itself is in the database. This only decides what the sign-in page says, and it also counts names
    that do not exist, so the countdown does not tell a stranger which accounts there are."""
    name, now = str(username or "").strip().lower()[:60], int(time.time())
    others = [t for t in session.get("tries", []) if t[0] != name]
    count, until = next((t[1:] for t in session.get("tries", []) if t[0] == name), (0, 0))
    if until <= now:
        count = 1 if until else count + 1
        until = now + int(LOCK_TIME.total_seconds()) + 2 if count >= MAX_TRIES else 0     # never over before the lock
    session["tries"] = others[-4:] + [[name, count, until]]
    return max(0, until - now)


def check_code(user, secret, code):
    """Accept each code once, or raise ValueError."""
    if user.locked:
        raise ValueError(WRONG_CODE)
    step = second_step.matching_step(secret, code)
    if step and User.query.filter(User.id == user.id, or_(User.code_step.is_(None), User.code_step < step)).update(
            {"code_step": step}, synchronize_session=False):
        return
    count_wrong_try(user)
    raise ValueError(WRONG_CODE)


def start_session(user):
    user.wrong_tries = 0
    db.session.commit()
    session.clear()
    session["uid"], session["name"], session["role"] = user.id, user.username, user.role
    session["pw"], session["code_ok"] = password_mark(user), needs_code(user)
    session.permanent = True             # ends after PERMANENT_SESSION_LIFETIME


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
            user = check_password(request.form.get("username"), request.form.get("password"))
        except ValueError as exc:
            wait = count_here(request.form.get("username")) if str(exc) == WRONG else 0
            if not wait:
                flash(str(exc), "error")
            return render_template("login.html", wait=wait, longest=LOCK_MINUTES * 60), 401
        if needs_code(user):
            session.clear()
            session["half"] = [user.id, password_mark(user), int(time.time())]
            return redirect(url_for("auth.login_code", next=request.args.get("next")))
        start_session(user)
        return redirect(safe_next(request.args.get("next")))
    return render_template("login.html")


def half_signed_in():
    """The administrator who has given the password in the last 10 minutes, but not the code yet."""
    uid, mark, since = session.get("half", (0, "", 0))
    user = db.session.get(User, uid) if uid and time.time() - since < CODE_TIME else None
    return user if user and not user.switched_off_at and mark == password_mark(user) else None


@bp.route("/login/code", methods=["GET", "POST"])
def login_code():
    """The second step. The first time, it shows the picture that connects the authenticator app."""
    user = half_signed_in()
    if not user:
        session.clear()
        flash("Please sign in again.", "error")
        return redirect(url_for("auth.login", next=request.args.get("next")))
    secret = user.code_secret or session.setdefault("new_secret", second_step.new_secret())
    status, wait = 200, 0
    if request.method == "POST":
        try:
            check_code(user, secret, request.form.get("code"))
            if not user.code_secret:
                user.code_secret = secret
                services.write_audit("user", f"user:{user.username}", None, {"second step": "set up"}, who=user.username)
            start_session(user)
            return redirect(safe_next(request.args.get("next")))
        except ValueError as exc:
            status = 401
            if user.locked:              # the password was right, so the real time can be shown
                wait = int((user.locked_until - utcnow()).total_seconds()) + 2
                session["tries"] = [[user.username, MAX_TRIES, int(time.time()) + wait]]
            else:
                flash(str(exc), "error")
    qr = None if user.code_secret else second_step.qr_code(user.username, secret)
    return render_template("login_code.html", qr=qr, secret=secret if qr else None, wait=wait,
                           longest=LOCK_MINUTES * 60), status


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/api/login", methods=["POST"])
def api_login():
    """Body: {username, password}, and code for an administrator. Sets the same session cookie as the web page."""
    data = request.get_json(force=True, silent=True)
    data = data if isinstance(data, dict) else {}
    try:
        user = check_password(data.get("username"), data.get("password"))
        if needs_code(user):
            if not user.code_secret:
                raise ValueError("Sign in on the web page once, to set up the second step.")
            if not data.get("code"):
                raise ValueError("An administrator also needs the 6-digit 'code' from the authenticator app.")
            check_code(user, user.code_secret, data["code"])
    except ValueError as exc:
        return jsonify(error=str(exc)), 401
    start_session(user)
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
        user.wrong_tries, user.locked_until = 0, None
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


def reset_second_step(user):
    """For a lost or new phone. The next sign-in shows a new picture to scan."""
    if user.code_secret:
        services.write_audit("user", f"user:{user.username}", {"second step": "set up"}, {"second step": "reset"})
        user.code_secret = user.code_step = None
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

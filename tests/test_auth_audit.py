"""Sign-in, roles (R19), audit log (R8, R21) and the queue-age alarm (R12)."""
import re

import pytest

from app import auth, services
from app.models import AuditLog, Milestone, RetryItem, Shipment, User, db, local_iso, utcnow
from tests.test_app import SHIP, make
from tests.test_sqs_worker import FakeSQS, msg, poll, queued  # noqa: F401 - queued is a fixture

PASSWORD = "correct-horse-1"


def entries(entity=None):
    q = AuditLog.query.order_by(AuditLog.id)
    return (q.filter_by(entity=entity) if entity else q).all()


# ---------------------------------------------------------------- sign-in
def test_tc24_everything_needs_sign_in_except_login_and_health(app):
    anon = app.test_client()
    for rule in app.url_map.iter_rules():
        url = re.sub(r"<[^>]+>", "SHP-000001", rule.rule)
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            if rule.endpoint in auth.PUBLIC:
                continue
            r = anon.open(url, method=method)
            if url.startswith("/api/"):
                assert r.status_code == 401, (method, url)
            else:
                assert r.status_code == 302 and "/login" in r.headers["Location"], (method, url)
    assert anon.get("/health").status_code == 200
    assert anon.get("/login").status_code == 200


def test_tc25_sign_in_and_out(app):
    auth.save_user("Operator9", "operator", PASSWORD)
    c = app.test_client()
    assert c.post("/login", data={"username": "operator9", "password": "wrong"}).status_code == 401
    assert c.post("/login", data={"username": "nobody", "password": PASSWORD}).status_code == 401
    assert c.get("/shipments").status_code == 302                 # still signed out
    r = c.post("/login?next=/shipments", data={"username": " OPERATOR9 ", "password": PASSWORD})
    assert r.status_code == 302 and r.headers["Location"] == "/shipments"
    assert "operator9" in c.get("/shipments").get_data(as_text=True)
    c.post("/logout")
    assert c.get("/shipments").status_code == 302

    api = app.test_client()
    assert api.post("/api/login", json={"username": "operator9", "password": "wrong"}).status_code == 401
    assert api.post("/api/login", json=["not", "an", "object"]).status_code == 401
    r = api.post("/api/login", json={"username": "operator9", "password": PASSWORD})
    assert r.get_json() == {"username": "operator9", "role": "operator"}
    assert api.get("/api/shipments").status_code == 200


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", ""])
def test_tc26_sign_in_never_redirects_to_another_site(app, target):
    auth.save_user("op", "operator", PASSWORD)
    r = app.test_client().post("/login", query_string={"next": target}, data={"username": "op", "password": PASSWORD})
    assert r.headers["Location"] == "/"


def test_tc27_passwords_are_hashed_and_session_ends_when_user_is_removed(app):
    user = auth.save_user("op", "operator", PASSWORD)
    assert PASSWORD not in user.password_hash
    c = app.test_client()
    c.post("/login", data={"username": "op", "password": PASSWORD})
    assert c.get("/").status_code == 200
    db.session.delete(user)
    db.session.commit()
    assert c.get("/").status_code == 302
    for bad in [("op", "boss", PASSWORD), ("op", "admin", "short"), ("  ", "admin", PASSWORD)]:
        with pytest.raises(ValueError):
            auth.save_user(*bad)


def test_tc28_two_servers_accept_the_same_session(app):
    """Behind the ALB, one instance signs the cookie and another one reads it."""
    from app import create_app
    auth.save_user("op", "operator", PASSWORD)
    other = create_app({"TESTING": True, "SECRET_KEY": app.config["SECRET_KEY"],
                        "SQLALCHEMY_DATABASE_URI": app.config["SQLALCHEMY_DATABASE_URI"]})
    cookie = app.test_client().post("/login", data={"username": "op", "password": PASSWORD}).headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
    c = other.test_client(use_cookies=False)
    assert c.get("/shipments", headers={"Cookie": cookie.split(";")[0]}).status_code == 200


def test_tc29_seed_creates_demo_users_once(app, monkeypatch):
    monkeypatch.setenv("DEMO_PASSWORD", PASSWORD)
    out = app.test_cli_runner().invoke(args=["seed", "--shipments", "3"]).output
    assert PASSWORD not in out                                     # a given password is never printed
    assert {u.username: u.role for u in User.query} == auth.DEMO_USERS
    before = {u.username: u.password_hash for u in User.query}
    assert "already exist" in app.test_cli_runner().invoke(args=["seed"]).output
    assert {u.username: u.password_hash for u in User.query} == before


def test_tc53_new_users_and_role_changes_are_in_the_audit_log(app):
    auth.save_user("new1", "cs", PASSWORD)
    auth.save_user("new1", "operator", PASSWORD + "x")
    log = entries("user:new1")
    assert [(a.action, a.who, a.before_data, a.after_data) for a in log] == [
        ("user", "system", None, {"role": "cs"}),
        ("user", "system", {"role": "cs"}, {"role": "operator", "password": "changed"})]
    assert PASSWORD not in str([a.after_data for a in log])


# ---------------------------------------------------------------- Users page (A2 Table 15: administrators manage users)
def user_form(username=None, role="operator", password=PASSWORD, repeat=None):
    form = {"role": role, "password": password, "password2": password if repeat is None else repeat}
    return dict(form, username=username) if username is not None else form


def signed_in(app, username, password=PASSWORD):
    c = app.test_client()
    return c, c.post("/login", data={"username": username, "password": password}).status_code == 302


def test_tc76_admin_adds_a_user_who_can_sign_in(app, client):
    r = client.post("/users/new", data=user_form(" Depot.B-2 ", "operator"))
    assert r.status_code == 302 and r.headers["Location"] == "/users"
    page = client.get("/users").get_data(as_text=True)
    assert "User depot.b-2 created." in page and 'href="/users/depot.b-2/edit"' in page
    c, ok = signed_in(app, "depot.b-2")
    assert ok and c.get("/import").status_code == 200 and c.get("/users").status_code == 403
    assert [(a.who, a.before_data, a.after_data) for a in entries("user:depot.b-2")] == [("admin-user", None, {"role": "operator"})]


@pytest.mark.parametrize("form, message", [
    (user_form("taken", "admin"), "already taken"),
    (user_form("TAKEN", "admin"), "already taken"),
    (user_form("", "cs"), "Username must have"),
    (user_form("two words", "cs"), "Username must have"),
    (user_form("file:depot_a.csv", "cs"), "Username must have"),
    (user_form("system", "cs"), "Username must have"),
    (user_form("x" * 61, "cs"), "Username must have"),
    (user_form("new2", "boss"), "Role must be"),
    (user_form("new2", "cs", "short"), "at least 8"),
    (user_form("new2", "cs", ""), "at least 8"),
    (user_form("new2", "cs", PASSWORD, "something-else"), "not the same"),
    ({}, "Username must have"),
])
def test_tc77_a_bad_new_user_is_refused_and_nothing_changes(app, client, form, message):
    auth.save_user("taken", "cs", PASSWORD + "-old")
    before = [(u.username, u.role, u.password_hash) for u in User.query]
    logged = AuditLog.query.count()
    r = client.post("/users/new", data=form)
    assert r.status_code == 200 and message in r.get_data(as_text=True)
    assert [(u.username, u.role, u.password_hash) for u in User.query] == before
    assert AuditLog.query.count() == logged
    if form.get("password"):
        assert form["password"] not in r.get_data(as_text=True)    # a typed password is never sent back


def test_tc78_a_new_role_works_at_once_and_keeps_the_password(app, client):
    auth.save_user("kim", "cs", PASSWORD)
    c, _ = signed_in(app, "kim")
    assert c.get("/import").status_code == 403
    assert client.post("/users/kim/edit", data=user_form(role="operator", password="")).status_code == 302
    assert c.get("/import").status_code == 200                     # same session, no new sign-in
    assert signed_in(app, "kim")[1]
    client.post("/users/kim/edit", data=user_form(role="operator", password=""))   # no change, no entry
    assert [a.after_data for a in entries("user:kim")] == [{"role": "cs"}, {"role": "operator"}]


def test_tc79_a_new_password_replaces_the_old_one_and_signs_the_person_out(app, client):
    auth.save_user("kim", "cs", PASSWORD)
    c, _ = signed_in(app, "kim")
    assert client.post("/users/kim/edit", data=user_form(role="cs", password="another-one-2")).status_code == 302
    assert c.get("/shipments").status_code == 302                  # the open session has ended
    assert not signed_in(app, "kim")[1] and signed_in(app, "kim", "another-one-2")[1]
    log = entries("user:kim")[-1]
    assert (log.who, log.after_data) == ("admin-user", {"role": "cs", "password": "changed"})
    assert client.get("/users/nobody/edit").status_code == 404


def test_tc80_an_admin_cannot_lock_everyone_out(app, client):
    r = client.post("/users/admin-user/edit", data=user_form(role="cs", password=""))
    assert "cannot change your own role" in r.get_data(as_text=True)
    assert client.get("/users").status_code == 200                 # still an administrator
    assert client.post("/users/admin-user/edit", data=user_form(role="admin", password="another-one-2")).status_code == 302
    assert client.get("/users").status_code == 200                 # and still signed in after a new password
    assert signed_in(app, "admin-user", "another-one-2")[1]


def test_tc81_two_admins_adding_the_same_name_at_once(app, client, monkeypatch):
    """The other server saves the name after this one has checked that it is free."""
    real = services.write_audit

    def other_server_first(*args, **kwargs):
        with db.engine.begin() as con:
            con.execute(User.__table__.insert().values(username="kim", role="cs", password_hash="theirs"))
        real(*args, **kwargs)

    monkeypatch.setattr(services, "write_audit", other_server_first)
    r = client.post("/users/new", data=user_form("kim", "admin"))
    assert r.status_code == 200 and "already taken" in r.get_data(as_text=True)
    assert [(u.role, u.password_hash) for u in User.query.filter_by(username="kim")] == [("cs", "theirs")]


# ---------------------------------------------------------------- roles (A2 Table 15)
def test_tc30_roles_can_only_do_their_own_job(client, login_as):
    operator, cs = login_as("operator"), login_as("cs")
    ref = make(client)
    rules = [  # method, url, body, roles that may use it
        ("GET", "/", None, "cs operator admin"),
        ("GET", "/shipments", None, "cs operator admin"),
        ("GET", f"/shipments/{ref}", None, "cs operator admin"),
        ("GET", f"/api/shipments/{ref}", None, "cs operator admin"),
        ("GET", "/shipments/export.csv", None, "cs operator admin"),
        ("GET", "/shipments/new", None, "operator admin"),
        ("POST", "/shipments/new", {}, "operator admin"),
        ("GET", "/import", None, "operator admin"),
        ("POST", "/import", {}, "operator admin"),
        ("GET", "/retry", None, "operator admin"),
        ("POST", "/retry/run", {}, "operator admin"),
        ("POST", f"/shipments/{ref}/milestones", {}, "operator admin"),
        ("POST", "/api/shipments", "json", "operator admin"),
        ("POST", "/api/milestones", "json", "operator admin"),
        ("GET", f"/shipments/{ref}/edit", None, "admin"),
        ("POST", f"/shipments/{ref}/edit", {}, "admin"),
        ("POST", "/retry/outage", {"on": "0"}, "admin"),
        ("GET", "/audit", None, "admin"),
        ("GET", "/users", None, "admin"),
        ("GET", "/users/new", None, "admin"),
        ("POST", "/users/new", {}, "admin"),
        ("GET", "/users/cs-user/edit", None, "admin"),
        ("POST", "/users/cs-user/edit", {}, "admin"),
        ("POST", f"/shipments/{ref}/delete", {}, "admin"),
        ("DELETE", "/api/shipments/SHP-999999", None, "admin"),
    ]
    for role, c in (("cs", cs), ("operator", operator), ("admin", client)):
        for method, url, body, allowed in rules:
            kw = {"json": {}} if body == "json" else {"data": body}
            blocked = c.open(url, method=method, **kw).status_code == 403
            assert blocked == (role not in allowed.split()), (role, method, url)
    assert Shipment.query.count() == 0                             # only the admin's delete went through


def test_tc31_pages_hide_what_the_role_cannot_do(client, login_as):
    ref = make(client)
    links = {"cs": [], "operator": ["/shipments/new", "/import", "/retry", "Record milestone"],
             "admin": ["/shipments/new", "/import", "/retry", "Record milestone", "/edit", "/delete", "/audit", "/users"]}
    everything = links["admin"]
    for role, c in (("cs", login_as("cs")), ("operator", login_as("operator")), ("admin", client)):
        html = "".join(c.get(u).get_data(as_text=True) for u in ("/", "/shipments", f"/shipments/{ref}"))
        assert [x for x in everything if x in html] == links[role], role


# ---------------------------------------------------------------- audit log
def test_tc32_audit_log_records_who_and_before_and_after(client, login_as):
    operator = login_as("operator")
    ref = make(operator)
    operator.post(f"/shipments/{ref}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A"})
    client.post(f"/shipments/{ref}/edit", data=dict(SHIP, destination="Melaka Outlet"))
    client.post(f"/shipments/{ref}/edit", data=dict(SHIP, destination="Melaka Outlet"))  # no change, no entry
    log = entries(ref)
    assert [(a.who, a.action) for a in log] == [("operator-user", "create"), ("operator-user", "milestone"), ("admin-user", "update")]
    assert log[0].before_data is None and log[0].after_data["destination"] == "Ipoh Distribution"
    assert log[1].before_data == {"current_status": "CREATED"} and log[1].after_data["current_status"] == "DISPATCHED"
    assert (log[2].before_data, log[2].after_data) == ({"destination": "Ipoh Distribution"}, {"destination": "Melaka Outlet"})
    page = client.get(f"/audit?entity={ref}").get_data(as_text=True)
    assert "operator-user" in page and "Melaka Outlet" in page


def test_tc33_api_delete_is_logged_and_blocked_after_dispatch(client):
    ref, gone = make(client), make(client)
    client.post("/api/milestones", json={"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"})
    assert client.delete(f"/api/shipments/{ref}").status_code == 409
    assert client.delete(f"/api/shipments/{gone}").status_code == 204
    assert client.delete(f"/api/shipments/{gone}").status_code == 404
    last = entries(gone)[-1]                                       # the entry outlives the shipment
    assert (last.who, last.action, last.after_data) == ("admin-user", "delete", None)
    assert last.before_data["customer_name"] == "Test Customer"
    assert "delete" not in [a.action for a in entries(ref)]


def test_tc34_rejected_or_duplicate_updates_leave_no_entry(client):
    ref = make(client)
    body = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A", "event_time": local_iso(utcnow())}
    client.post("/api/milestones", json=dict(body, status="DELIVERED"))
    client.post("/api/milestones", json=body)
    client.post("/api/milestones", json=body)
    assert [a.action for a in entries(ref)] == ["create", "milestone"]


def test_tc35_queue_and_retry_keep_the_persons_name(app, login_as, queued):  # noqa: F811
    operator, admin = login_as("operator"), login_as("admin")
    operator.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "DISPATCHED", "depot": "DEP-A"})
    assert entries("SHP-000900")[-1].action == "create"            # logged when applied, not when queued
    assert poll(queued)["recorded"] == 1
    assert entries("SHP-000900")[-1].who == "operator-user"

    app.config["SQS_QUEUE_URL"] = None                             # retry-table fallback, run by someone else
    services.set_outage(True)
    operator.post("/api/milestones", json={"shipment_ref": "SHP-000900", "status": "ARRIVED", "depot": "DEP-B"})
    services.set_outage(False)
    assert RetryItem.query.count() == 1
    admin.post("/retry/run")
    last = entries("SHP-000900")[-1]
    assert last.after_data["current_status"] == "ARRIVED" and last.who == "operator-user"


def test_tc36_depot_files_and_imports_are_logged(client):
    poll(FakeSQS([msg("CREATED", "2026-11-28T08:00:00")]))
    assert [(a.who, a.action) for a in entries("SHP-000900")] == [("file:test.csv", "create")]
    client.post("/import", data={"depot": "DEP-A", "file": open("sample_data/depot_A_batch.csv", "rb")})
    batch = AuditLog.query.filter_by(action="import").one()
    assert batch.who == "admin-user" and (batch.after_data["accepted"], batch.after_data["rejected"]) == (21, 7)
    # every history row has exactly one entry behind it (a DISPATCHED first row also adds its CREATED row)
    changes = AuditLog.query.filter(AuditLog.action.in_(["create", "milestone"])).count()
    assert changes == Milestone.query.count()


def test_tc37_audit_log_is_append_only(client):
    ref = make(client)
    entry = entries(ref)[0]
    entry.who = "someone-else"
    with pytest.raises(RuntimeError):
        db.session.commit()
    db.session.rollback()
    db.session.delete(entries(ref)[0])
    with pytest.raises(RuntimeError):
        db.session.commit()
    db.session.rollback()
    assert entries(ref)[0].who == "admin-user"


@pytest.mark.parametrize("target", ["https://evil.example", "//evil.example", "/\\evil.example", "/\t/evil.example", "/\n/evil.example"])
def test_tc75_sign_in_never_leads_to_another_website(app, target):
    auth.save_user("operator9", "operator", PASSWORD)
    r = app.test_client().post("/login", query_string={"next": target}, data={"username": "operator9", "password": PASSWORD})
    assert (r.status_code, r.location) == (302, "/")


# ---------------------------------------------------------------- templates
def test_tc38_queue_age_alarm_and_login_settings_in_templates():
    decode = pytest.importorskip("cfnlint.decode").decode
    alarm = decode("cfn/5-monitoring.yaml")[0]["Resources"]["QueueAgeAlarm"]["Properties"]
    assert (alarm["Namespace"], alarm["MetricName"]) == ("AWS/SQS", "ApproximateAgeOfOldestMessage")
    assert (alarm["Threshold"], alarm["Statistic"], alarm["Period"]) == (120, "Maximum", 60)
    assert alarm["ComparisonOperator"] == "GreaterThanThreshold" and alarm["AlarmActions"]
    # the login cookie key must be shared by all instances, never random per instance
    boot = open("cfn/4-compute.yaml").read()
    assert "SECRET_KEY=$SESSION_KEY" in boot and "openssl rand" not in boot

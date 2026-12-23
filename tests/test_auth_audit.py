"""Sign-in, roles (R19), audit log (R8, R21) and the queue-age alarm (R12)."""
import re

import pytest

from app import auth, services
from app.models import AuditLog, Milestone, RetryItem, Shipment, User, db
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
        ("user", "system", None, {"role": "cs"}), ("user", "system", {"role": "cs"}, {"role": "operator"})]
    assert PASSWORD not in str([a.after_data for a in log])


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
             "admin": ["/shipments/new", "/import", "/retry", "Record milestone", "/edit", "/delete", "/audit"]}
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
    body = {"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A", "event_time": "2026-11-28T09:00:00"}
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

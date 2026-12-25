"""The last gaps between the app and the A1 requirements: a second sign-in step and a limit on guesses (R19),
the whole audit log (R21), encrypted links (R17), backups (R24) and updates (R22)."""
import base64
import csv
import io
import re
import types
from datetime import timedelta

import pytest
from sqlalchemy import create_engine, inspect, text

from app import auth, create_app, second_step, services
from app.cli import compare_copy
from app.models import AuditLog, Milestone, Shipment, User, db, utcnow
from tests.test_app import SHIP, make
from tests.test_auth_audit import PASSWORD, entries, user_form


@pytest.fixture()
def clock(monkeypatch):
    """The time of the codes and of the locks, which only moves when the test says so."""
    now = types.SimpleNamespace(seconds=1_800_000_000)
    monkeypatch.setattr(second_step, "time", types.SimpleNamespace(time=lambda: now.seconds))
    monkeypatch.setattr(auth, "time", types.SimpleNamespace(time=lambda: now.seconds))
    return now


@pytest.fixture()
def boss(app):
    """An administrator with an authenticator app, and the code that the app shows at this moment."""
    auth.save_user("boss", "admin", PASSWORD)
    user = User.query.filter_by(username="boss").one()
    user.code_secret = second_step.new_secret()
    db.session.commit()
    secret = user.code_secret
    return lambda steps=0: second_step.code_at(secret, int(second_step.time.time()) // 30 + steps)


def password_step(app, name="boss", password=PASSWORD):
    c = app.test_client()
    return c, c.post("/login", data={"username": name, "password": password})


# ---------------------------------------------------------------- second sign-in step (R19)
@pytest.mark.parametrize("seconds,code", [(59, "287082"), (1111111109, "081804"), (1234567890, "005924"), (20000000000, "353130")])
def test_tc105_the_codes_are_the_ones_of_the_standard(seconds, code):
    secret = base64.b32encode(b"12345678901234567890").decode()          # the examples in RFC 6238, appendix B
    assert second_step.code_at(secret, seconds // 30) == code


def test_tc106_an_administrator_connects_a_phone_once(app, clock):
    auth.save_user("boss", "admin", PASSWORD)
    c, r = password_step(app)
    assert r.status_code == 302 and r.location.startswith("/login/code")
    assert c.get("/users").status_code == 302 and c.get("/api/shipments").status_code == 401     # the password is not enough

    page = c.get("/login/code").text
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", page)[1]
    assert "<svg" in page and secret in c.get("/login/code").text                                # the same after a reload
    assert c.post("/login/code", data={"code": "abc"}).status_code == 401
    code = second_step.code_at(secret, clock.seconds // 30)
    assert c.post("/login/code", data={"code": f"{code[:3]} {code[3:]}"}).status_code == 302
    assert c.get("/users").status_code == 200
    assert entries("user:boss")[-1].after_data == {"second step": "set up"}

    c, _ = password_step(app)
    page = c.get("/login/code").text
    assert "<svg" not in page and secret not in page                                             # shown once, never again


def test_tc107_a_code_works_once_and_for_about_a_minute(app, boss, clock):
    def tries(code):
        return password_step(app)[0].post("/login/code", data={"code": code}).status_code
    assert (tries(boss(-2)), tries(boss(2))) == (401, 401)
    assert (tries(boss(-1)), tries(boss())) == (302, 302)              # a phone clock may be 30 seconds slow
    assert tries(boss()) == 401                                        # somebody saw the code and types it again
    clock.seconds += 30
    assert tries(boss(1)) == 302                                       # or 30 seconds fast


def test_tc108_only_administrators_need_a_code(app):
    for role in ("operator", "cs"):
        auth.save_user(role, role, PASSWORD)
        c, r = password_step(app, role)
        assert r.location == "/" and c.get("/shipments").status_code == 200


def test_tc132_somebody_who_becomes_an_administrator_needs_a_code_at_once(app, client):
    auth.save_user("kim", "operator", PASSWORD)
    c, _ = password_step(app, "kim")
    client.post("/users/kim/edit", data=user_form(role="admin", password=""))
    assert c.get("/users").status_code == 302 and c.get("/api/shipments").status_code == 401   # signed out, no rights yet
    assert password_step(app, "kim")[1].location.startswith("/login/code")


def test_tc109_the_password_step_ends_after_ten_minutes(app, boss, clock):
    c, _ = password_step(app)
    clock.seconds += 601
    r = c.post("/login/code", data={"code": boss()}, follow_redirects=True)
    assert "Please sign in again" in r.text and c.get("/users").status_code == 302
    assert app.test_client().get("/login/code").status_code == 302     # and nobody can start with the second step


def test_tc110_the_api_asks_an_administrator_for_the_code_too(app, boss, clock):
    login = {"username": "boss", "password": PASSWORD}
    c = app.test_client()
    r = c.post("/api/login", json=login)
    assert r.status_code == 401 and "6-digit" in r.get_json()["error"]
    assert c.post("/api/login", json=dict(login, code="000000")).status_code == 401
    assert c.post("/api/login", json=dict(login, code=boss())).status_code == 200 and c.get("/api/shipments").status_code == 200
    auth.save_user("new", "admin", PASSWORD)
    assert "web page" in c.post("/api/login", json=dict(login, username="new")).get_json()["error"]


def test_tc111_a_lost_phone(app, client, login_as, boss, clock):
    assert login_as("operator").post("/users/boss/reset-step").status_code == 403
    assert "Reset second step" in client.get("/users").text
    client.post("/users/boss/reset-step")
    c, _ = password_step(app)
    secret = re.search(r"<code>([A-Z2-7]{32})</code>", c.get("/login/code").text)[1]
    assert c.post("/login/code", data={"code": second_step.code_at(secret, clock.seconds // 30)}).status_code == 302
    assert [(e.who, e.after_data) for e in entries("user:boss")][-2:] == [
        ("admin-user", {"second step": "reset"}), ("boss", {"second step": "set up"})]
    result = app.test_cli_runner().invoke(args=["reset-second-step", "boss"])
    assert result.exit_code == 0 and User.query.filter_by(username="boss").one().code_secret is None


# ---------------------------------------------------------------- guessing (R19)
def test_tc112_five_wrong_passwords_lock_the_account_for_3_minutes(app, client):
    auth.save_user("op2", "operator", PASSWORD)
    auth.save_user("op3", "operator", PASSWORD)
    answers = {password_step(app, "op2", f"guess-{n}")[1].text for n in range(5)}
    answers.add(password_step(app, "nobody", "guess")[1].text.replace("nobody", "op2"))
    left = User.query.filter_by(username="op2").one().locked_until - utcnow()
    assert timedelta(seconds=150) < left <= timedelta(minutes=3)
    right = password_step(app, "op2")[1]
    assert right.status_code == 401 and answers == {right.text}         # a stranger cannot tell the answers apart
    assert app.test_client().post("/api/login", json={"username": "op2", "password": PASSWORD}).status_code == 401
    assert password_step(app, "op3")[1].status_code == 302
    assert entries("user:op2")[-1].after_data == {"sign-in": "locked for 3 minutes"}
    assert "Locked until" in client.get("/users").text

    User.query.filter_by(username="op2").one().locked_until = utcnow() - timedelta(seconds=1)      # 3 minutes later
    db.session.commit()
    assert password_step(app, "op2")[1].status_code == 302


def test_tc143_the_sign_in_page_shows_how_long_to_wait(app, client, clock):
    auth.save_user("op2", "operator", PASSWORD)
    auth.save_user("op3", "operator", PASSWORD)
    c = app.test_client()

    def sign_in(name, password="wrong-password"):
        return c.post("/login", data={"username": name, "password": password})

    pages = {}
    for name in ("op2", "nobody"):
        for n in range(4):
            assert "Too many wrong tries" not in sign_in(name).text
        pages[name] = sign_in(name).text.replace(name, "")
        assert "Too many wrong tries" in pages[name] and ">3:00</p>" in pages[name] and "Wrong username" not in pages[name]
    assert pages["op2"] == pages["nobody"]                              # so nobody learns which accounts exist
    clock.seconds += 92
    r = sign_in(" OP2 ", PASSWORD)                                      # the right password is refused, with the time left
    assert r.status_code == 401 and ">1:30</p>" in r.text
    assert "Too many wrong tries" not in sign_in("op3").text            # another name does not have to wait

    client.post("/users/op2/edit", data=user_form(role="operator", password="another-password"))
    assert sign_in("op2", "another-password").status_code == 302        # an administrator ends the wait at once
    c.post("/logout")
    assert "Too many wrong tries" not in sign_in("op2").text


def test_tc143_after_the_wait_the_count_starts_again(app, clock):
    c = app.test_client()
    for n in range(5):
        r = c.post("/login", data={"username": "nobody", "password": "wrong-password"})
    assert "Too many wrong tries" in r.text
    clock.seconds += 3 * 60 + 2
    for n in range(4):
        r = c.post("/login", data={"username": "nobody", "password": "wrong-password"})
        assert "Wrong username" in r.text and "Too many wrong tries" not in r.text


def test_tc144_five_wrong_codes_show_the_wait_too(app, boss, clock):
    c, _ = password_step(app)
    for n in range(4):
        assert "This code is not right" in c.post("/login/code", data={"code": "000000"}).text
    for code in ("000000", boss()):                                     # the right code is refused as well
        r = c.post("/login/code", data={"code": code})
        assert r.status_code == 401 and re.search(r">[23]:\d\d</p>", r.text) and "This code is not right" not in r.text
    r = c.post("/login", data={"username": "boss", "password": PASSWORD})
    assert r.status_code == 401 and "Too many wrong tries" in r.text


def test_tc113_a_new_password_unlocks_and_a_sign_in_starts_the_count_again(app, client):
    auth.save_user("op2", "operator", PASSWORD)
    for _ in range(2):
        for n in range(4):
            password_step(app, "op2", "wrong-password")
        assert password_step(app, "op2")[1].status_code == 302          # 8 wrong tries, but never 5 in a row
    for n in range(5):
        password_step(app, "op2", "wrong-password")
    client.post("/users/op2/edit", data=user_form(role="operator", password="another-password"))
    assert password_step(app, "op2", "another-password")[1].status_code == 302


def test_tc114_wrong_codes_count_as_wrong_tries(app, boss, clock):
    for n in range(5):                                                  # the password is known, only the code is guessed
        c, r = password_step(app)
        assert r.status_code == 302 and c.post("/login/code", data={"code": "000000"}).status_code == 401
    assert c.post("/login/code", data={"code": boss()}).status_code == 401
    assert password_step(app)[1].status_code == 401


def test_tc115_a_database_from_before_this_update_gets_the_new_columns(app):
    auth.save_user("op2", "operator", PASSWORD)
    new = ["switched_off_at", "wrong_tries", "locked_until", "code_secret", "code_step"]
    with db.engine.begin() as conn:
        for name in new:
            conn.execute(text(f"ALTER TABLE users DROP COLUMN {name}"))
    db.session.remove()
    again = create_app({"TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": app.config["SQLALCHEMY_DATABASE_URI"]})
    with again.app_context():
        assert set(new) <= {c["name"] for c in inspect(db.engine).get_columns("users")}
        assert password_step(again, "op2", "wrong-password")[1].status_code == 401
        assert User.query.filter_by(username="op2").one().wrong_tries == 1      # the old rows start at 0
        db.engine.dispose()


# ---------------------------------------------------------------- the whole audit log (R21)
def audit_lines(page):
    return re.findall(r'data-label="On" class="long"><a href="[^"]*">([^<]+)<', page)


def test_tc116_every_audit_entry_can_be_reached(app, client):
    for n in range(120):
        db.session.add(AuditLog(who="op2" if n < 5 else "depot-clerk", action="update", entity=f"SHP-{n:06d}", at=utcnow() - timedelta(days=200 - n)))
    db.session.commit()
    seen, url = [], "/audit"
    while url:
        page = client.get(url).text
        seen += audit_lines(page)
        url = next(iter(re.findall(r'href="([^"]+)" aria-label="Next page"', page)), "").replace("&amp;", "&")
    assert seen == [f"SHP-{n:06d}" for n in range(119, -1, -1)]
    assert audit_lines(client.get("/audit?who=op2").text) == [f"SHP-{n:06d}" for n in (4, 3, 2, 1, 0)]
    assert audit_lines(client.get("/audit?who=op2&entity=SHP-000003").text) == ["SHP-000003"]


def test_tc117_audit_days_are_malaysian_days(app, client):
    for at, name in (("2026-03-01 15:59:59", "1 March 23:59"), ("2026-03-01 16:00:00", "2 March 00:00"),
                     ("2026-03-02 15:59:59", "2 March 23:59"), ("2026-03-02 16:00:00", "3 March 00:00")):
        db.session.add(AuditLog(who="op2", action="update", entity=name, at=services.parse_time(at)))
    db.session.commit()
    assert audit_lines(client.get("/audit?from=2026-03-02&to=2026-03-02").text) == ["2 March 23:59", "2 March 00:00"]
    for wrong in ("yesterday", "0001-01-01", "9999-12-31", ""):
        assert client.get(f"/audit?from={wrong}&to={wrong}").status_code == 200


def test_tc118_the_audit_log_as_a_file(client, login_as):
    ref = make(client)
    client.post(f"/shipments/{ref}/edit", data=dict(SHIP, customer_name='=HYPERLINK("http://x")', weight_kg="3"))
    rows = list(csv.DictReader(io.StringIO(client.get(f"/audit/export.csv?entity={ref}").text)))
    assert [(r["who"], r["action"], r["on"]) for r in rows] == [("admin-user", "update", ref), ("admin-user", "create", ref)]
    assert '"customer_name": "=HYPERLINK' in rows[0]["after"] and rows[0]["time_malaysia"].endswith("+08:00")
    assert [login_as(role).get("/audit/export.csv").status_code for role in ("operator", "cs")] == [403, 403]


# ---------------------------------------------------------------- small problems of the last check
@pytest.mark.parametrize("name", ["=1+1", "+60", "-5", "@SUM(A1)"])
def test_tc119_a_name_is_never_a_formula_in_the_export(client, name):
    client.post("/api/shipments", json=dict(SHIP, customer_name=name))
    client.post("/api/shipments", json=dict(SHIP, customer_name="Aina = Co"))
    names = {r["customer_name"] for r in csv.DictReader(io.StringIO(client.get("/shipments/export.csv").text))}
    assert names == {f"'{name}", "Aina = Co"}


def test_tc120_a_wrong_address_shows_the_way_back(app, client):
    r = client.get("/shipments/SHP-999000")
    assert r.status_code == 404 and "We could not find SHP-999000" in r.text and 'href="/shipments"' in r.text
    assert client.get("/nothing-here").status_code == 404 and client.get("/api/nothing-here").get_json()["error"]
    assert app.test_client().get("/nothing-here").status_code == 302                    # strangers get the sign-in page


def test_tc121_the_depot_of_an_arrival_has_to_be_chosen(client):
    def suggested(ref):
        form = client.get(f"/shipments/{ref}").text
        return re.findall(r"<option selected>(DEP-\w|HQ-CENTRAL)</option>", form)
    ref = make(client)
    assert suggested(ref) == ["DEP-A"]                                                  # it leaves from where it is
    client.post("/api/milestones", json={"shipment_ref": ref, "status": "DISPATCHED", "depot": "DEP-A"})
    client.post("/api/milestones", json={"shipment_ref": ref, "status": "IN_TRANSIT", "depot": "DEP-A"})
    assert suggested(ref) == []
    client.post("/api/milestones", json={"shipment_ref": ref, "status": "ARRIVED", "depot": "DEP-C"})
    assert suggested(ref) == ["DEP-C"]


def test_tc122_both_pages_show_the_same_change_for_on_the_way(client):
    def updates(steps, days_ago):
        shipment = Shipment.query.filter_by(shipment_ref=make(client)).one()
        for n, status in enumerate(steps):
            at = utcnow() - timedelta(days=days_ago, minutes=9 - n)
            db.session.add(Milestone(shipment_id=shipment.id, status=status, depot="DEP-A", event_time=at, source="ui",
                                     idempotency_key=services.idempotency_key(shipment.shipment_ref, status, at)))
        db.session.commit()
    updates(["DISPATCHED"], 8)                                          # 1 update last week, 3 this week
    updates(["DISPATCHED", "IN_TRANSIT"], 1)
    updates(["DISPATCHED"], 1)
    for url in ("/", "/shipments"):
        shown = re.search(r'On the way</(?:span|div)>.*?class="pill[^>]*>([^<]+)<', client.get(url).text, re.S)[1]
        assert shown == "\u2191 200.0%", url


def test_tc123_filters_stay_in_every_link_and_cannot_break_the_page(client):
    for n in range(12):
        client.post("/api/shipments", json=dict(SHIP, customer_name=f"Filter & Co {n}"))
    page = client.get("/shipments?q=Filter+%26+Co&category=Parcel").text
    assert "/shipments?q=Filter+%26+Co&amp;category=Parcel&amp;page=2" in page
    assert "/shipments/export.csv?q=Filter+%26+Co&amp;category=Parcel" in page
    second = client.get("/shipments?q=Filter&category=Parcel&page=2").text
    assert 'href="/shipments?category=Parcel" title="Remove"' in second                          # another filter, page 1 again
    for tricky in ("endpoint=x", "path=//evil.example", "_external=1&_scheme=javascript", "page=99999999999"):
        r = client.get(f"/shipments?{tricky}")
        assert r.status_code == 200 and "evil.example/" not in r.text and "javascript:" not in r.text


def test_tc124_a_weight_of_zero_gets_the_right_message(client):
    r = client.post("/api/shipments", json=dict(SHIP, weight_kg=0))
    assert r.status_code == 400 and "between 0.01 and 30000" in r.get_json()["error"]


def test_tc131_a_restored_copy_is_compared_row_by_row(app, client, tmp_path):
    """The copy here is a second database with the same rows, like one that AWS restored."""
    if db.engine.dialect.name == "mysql":
        url = db.engine.url.set(database=f"{db.engine.url.database}_copy")
        with db.engine.begin() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {url.database}"))
            conn.execute(text(f"CREATE DATABASE {url.database} CHARACTER SET utf8mb4"))
    else:
        url = f"sqlite:///{tmp_path / 'copy.db'}"
    copy = create_engine(url)
    make(client)
    until = utcnow() + timedelta(seconds=1)
    db.metadata.create_all(copy)
    with copy.begin() as conn:
        for table in ("users", "shipments", "milestones", "audit_log"):
            for row in db.session.execute(text(f"SELECT * FROM {table}")).mappings():
                conn.execute(text(f"INSERT INTO {table} ({', '.join(f'`{c}`' for c in row)}) VALUES ({', '.join(':' + c for c in row)})"), dict(row))
    good = {"milestones": {"rows": 1, "missing": 0, "newer": 0}, "audit_log": {"rows": 1, "missing": 0, "newer": 0}}
    assert compare_copy(copy, until) == good
    db.session.add(AuditLog(who="op2", action="update", entity="SHP-000001", at=until + timedelta(minutes=5)))
    db.session.commit()
    assert compare_copy(copy, until) == good                            # changes after the chosen time do not count
    with copy.begin() as conn:
        conn.execute(text("UPDATE milestones SET depot = 'DEP-B'"))
        conn.execute(text("UPDATE audit_log SET at = :t"), {"t": until + timedelta(minutes=1)})
    assert compare_copy(copy, until) == {"milestones": {"rows": 1, "missing": 1, "newer": 0}, "audit_log": {"rows": 1, "missing": 1, "newer": 1}}
    copy.dispose()


# ---------------------------------------------------------------- HTTPS, backups, logs and updates on AWS
@pytest.fixture(scope="module")
def aws():
    """Every resource of the six templates: aws["AppListener"] gives its properties."""
    decode = pytest.importorskip("cfnlint.decode").decode
    found = {}
    for path in ("0-kms", "1-network", "2-data", "3-events", "4-compute", "5-monitoring"):
        found.update({name: r.get("Properties", {}) for name, r in decode(f"cfn/{path}.yaml")[0]["Resources"].items()})
    return found


def test_tc125_the_cookie_of_the_https_address_is_never_sent_over_http(app):
    auth.save_user("op2", "operator", PASSWORD)
    for headers, secure in (({"X-Client-Proto": "https"}, True), ({}, False)):
        r = app.test_client().post("/login", data={"username": "op2", "password": PASSWORD}, headers=headers)
        assert ("; Secure" in r.headers["Set-Cookie"], "Strict-Transport-Security" in r.headers) == (secure, secure)


def template(name):
    return pytest.importorskip("cfnlint.decode").decode(f"cfn/{name}.yaml")[0]


def test_tc126_only_the_https_gateway_reaches_the_app(aws):
    assert aws["HttpIntegration"]["IntegrationUri"] == {"Ref": "AppListener"} and aws["HttpIntegration"]["ConnectionType"] == "VPC_LINK"
    assert aws["AppListener"]["LoadBalancerArn"] == {"Ref": "AppLoadBalancer"}
    # the gateway got no answer from a public load balancer, because that one only has public addresses
    assert aws["AppLoadBalancer"]["Scheme"] == "internal" and "PrivateSubnet1Id" in str(aws["AppLoadBalancer"]["Subnets"])
    [rule] = aws["AlbSecurityGroup"]["SecurityGroupIngress"]
    assert (rule["FromPort"], rule["SourceSecurityGroupId"]) == (aws["AppListener"]["Port"], {"Ref": "LinkSecurityGroup"})


def test_tc133_the_http_address_goes_away_completely():
    compute = template("4-compute")
    assert compute["Conditions"]["PublicAddress"] == {"Fn::Equals": [{"Ref": "HttpsOnly"}, "false"]}
    public = {name for name, r in compute["Resources"].items()
              if r["Properties"].get("Scheme") == "internet-facing" or r["Properties"].get("CidrIp") == "0.0.0.0/0"}
    assert public == {"LoadBalancer", "PublicHttpRule"}
    assert {compute["Resources"][name].get("Condition") for name in public} == {"PublicAddress"}


def test_tc134_no_stack_reads_a_name_that_goes_away():
    """CloudFormation refuses to remove an export that another stack still imports."""
    stacks = [template(name) for name in ("0-kms", "1-network", "2-data", "3-events", "4-compute", "5-monitoring")]
    stay = {o["Export"]["Name"]["Fn::Sub"] for t in stacks for o in t["Outputs"].values() if "Export" in o and "Condition" not in o}
    read = {name for t in stacks for name in re.findall(r"'Fn::ImportValue': \{'Fn::Sub': '([^']+)'\}", str(t))}
    assert "${ProjectName}-AppAlbFullName" in read and read <= stay


def test_tc127_the_firewall_counts_visitors_and_not_the_gateway(aws):
    """All requests come from the gateway. Counting its address would block everybody at once."""
    overwritten = {k.split("header.")[1]: v for k, v in aws["HttpIntegration"]["RequestParameters"].items() if k.startswith("overwrite:header.")}
    limits = [r["Statement"]["RateBasedStatement"] for r in aws["WebAcl"]["Rules"] if "RateBasedStatement" in r["Statement"]]
    assert len(limits) == 2
    for limit in limits:
        assert limit["AggregateKeyType"] == "FORWARDED_IP"
        assert overwritten[limit["ForwardedIPConfig"]["HeaderName"]] == "$context.identity.sourceIp"


def test_tc128_backups_logs_and_buckets_follow_the_reports(aws):
    assert aws["Database"]["BackupRetentionPeriod"] == 35                                       # A1 R24
    assert aws["BackupPlan"]["BackupPlan"]["BackupPlanRule"][0]["Lifecycle"]["DeleteAfterDays"] == 35
    assert [p["RetentionInDays"] for name, p in aws.items() if name.endswith("LogGroup")] == [90, 90]   # A2 section 8.5
    for bucket in ("ImportsBucketPolicy", "TrailBucketPolicy"):
        assert any(s["Effect"] == "Deny" and s["Condition"] == {"Bool": {"aws:SecureTransport": False}}
                   for s in aws[bucket]["PolicyDocument"]["Statement"])


def test_tc129_a_broken_server_is_found_quickly(aws):
    group = aws["AppTargetGroup"]
    assert group["HealthCheckIntervalSeconds"] * group["UnhealthyThresholdCount"] <= 10
    assert 3 < group["HealthCheckTimeoutSeconds"] < group["HealthCheckIntervalSeconds"]         # /health may wait 3 s for the database


def test_tc130_the_servers_get_a_supported_python_and_security_updates():
    for path in ("cfn/4-compute.yaml", "deploy/user-data.sh"):
        boot = open(path).read()
        assert "python3.13 -m venv" in boot and "dnf upgrade -y --security" in boot
        # the ALB must not use a connection that the app has just closed
        assert int(re.search(r"--keep-alive (\d+)", boot)[1]) > 120

"""What the design audit of the live app on 25 December 2026 found."""
from datetime import timedelta

import pytest

from app import services, views
from app.models import Milestone, Shipment, db, utcnow
from tests.test_app import SHIP, make


def test_tc135_the_search_takes_every_character_as_it_is(client):
    for destination in ("Ipoh Distribution", "100% Retail_Hub"):
        assert client.post("/api/shipments", json=dict(SHIP, destination=destination)).status_code == 201
    for q, found in (("%", 1), ("_", 1), ("0% r", 1), ("I_oh", 0), ("ipoh", 1)):
        assert len(client.get("/api/shipments", query_string={"q": q}).get_json()) == found, q
        assert (f"{found} shipment" + ("s" if found != 1 else "") + "<") in client.get("/shipments", query_string={"q": q}).text, q


@pytest.mark.parametrize("typed,found", [
    ("SHP-000001", True), ("shp000001", True), (" SHP 000001 ", True), ("000001", True), ("1", True), ("SHP\u2013000001", True),
    ("SHP-1000001", False), ("SHP-", False), ("-1", False), ("SHP-000002", False), ("", False)])
def test_tc136_customers_may_type_the_parcel_number_in_their_own_way(app, client, typed, found):
    assert make(client) == "SHP-000001"
    r = app.test_client().post("/track", data={"ref": typed, "name": SHIP["customer_name"]})
    assert (r.status_code, "Getting ready" in r.text) == ((200, True) if found else (404, False))
    assert app.test_client().post("/track", data={"ref": typed, "name": "Somebody Else"}).status_code == 404


def test_tc137_the_change_against_last_week_stays_readable(client):
    make(client)
    page = client.get("/shipments").text
    assert "100.0%" not in page and page.count("new") >= 1                   # there was nothing to compare with
    s = Shipment.query.one()
    for i in range(13):                                                      # 1 in the week before, 12 now: 1,100% more
        db.session.add(Milestone(shipment_id=s.id, status="ARRIVED", depot="DEP-A", idempotency_key=f"k{i}",
                                 event_time=utcnow() - timedelta(days=10 if i == 0 else 1)))
    db.session.commit()
    page = client.get("/shipments").text
    assert "&gt; 999%" in page and "1100" not in page


@pytest.mark.parametrize("largest,ticks", [
    (0, [0, 1]), (3, [0, 1, 2, 3]), (9, [0, 2, 4, 6, 8, 10]), (24, [0, 5, 10, 15, 20, 25]), (16270, [0, 5000, 10000, 15000, 20000])])
def test_tc138_the_chart_has_round_numbers(largest, ticks):
    assert views.axis(largest) == ticks


def test_tc139_other_websites_cannot_show_the_app_in_a_frame(app, client):
    for c, url in ((client, "/"), (client, "/api/shipments"), (client, "/nothing"), (app.test_client(), "/login"),
                   (app.test_client(), "/track"), (app.test_client(), "/static/css/style.css")):
        h = c.get(url).headers
        assert (h["X-Frame-Options"], h["X-Content-Type-Options"], h["Referrer-Policy"]) == ("DENY", "nosniff", "same-origin"), url


def test_tc140_the_menu_can_be_skipped_and_messages_are_announced(client):
    page = client.get("/shipments").text
    assert page.index('href="#content"') < page.index("<nav") < page.index('id="content"') < page.index("<h1")
    ref = make(client)
    page = client.post(f"/shipments/{ref}/milestones", data={"status": "DELIVERED", "depot": "DEP-A"}, follow_redirects=True).text
    assert '<div class="flash error" role="alert">' in page
    page = client.post(f"/shipments/{ref}/milestones", data={"status": "DISPATCHED", "depot": "DEP-A"}, follow_redirects=True).text
    assert '<div class="flash ok" role="status">' in page


def test_tc141_staff_read_plain_words_for_the_way_an_update_came_in(app, client, login_as):
    ref = make(client)
    s = Shipment.query.one()
    for i, (status, source) in enumerate((("DISPATCHED", "ui-sqs"), ("ARRIVED", "sqs"), ("DISPATCHED", "retry"))):
        services.record_milestone(s, status, "DEP-A" if i != 1 else "DEP-B", event_time=utcnow() + timedelta(seconds=i), source=source)
    db.session.commit()
    boss, staff = client.get(f"/shipments/{ref}").text, login_as("cs").get(f"/shipments/{ref}").text
    assert all(f">{word}</span>" in boss for word in ("api", "ui-sqs", "sqs", "retry"))
    assert all(f">{word}</span>" in staff for word in ("other system", "by hand", "depot file", "sent again")) and "sqs" not in staff


def test_tc142_dates_in_the_wrong_order_are_explained(client):
    make(client)
    hint = "is later than the date in"
    assert hint in client.get("/audit?from=2026-12-25&to=2026-12-20").text
    for query in ("from=2020-01-01&to=2020-01-01", "from=2099-01-01", "to=2020-01-01"):
        page = client.get(f"/audit?{query}").text
        assert "No entries match." in page and hint not in page, query

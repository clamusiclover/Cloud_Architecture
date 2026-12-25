"""JSON API used by depot systems, the burst test script and the ALB health check."""
import os

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import text

from . import services
from .auth import roles
from .models import Shipment, db
from .views import filtered_shipments

bp = Blueprint("api", __name__)


def json_body():
    data = request.get_json(force=True, silent=True)
    if not isinstance(data, dict):
        raise services.ValidationError("the body must be a JSON object")
    return data


@bp.route("/health")
def health():
    if os.path.exists(current_app.config["LEAVING_FILE"]):      # the ALB then sends the next requests to another server
        return jsonify(status="leaving"), 503
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok", database="ok")
    except Exception as exc:  # noqa: BLE001 - any database error. Details go to the log: this page is public
        current_app.logger.error("health check failed: %s", exc)
        return jsonify(status="degraded", database="unavailable"), 503


@bp.route("/api/shipments", methods=["GET"])
def list_shipments():
    """?status= &origin_depot= &category= &from= &to= &q= &sort=, the same filters as the Shipments page. At most 200."""
    return jsonify([s.to_dict() for s in filtered_shipments().limit(200)])


@bp.route("/api/shipments/<ref>", methods=["GET"])
def get_shipment(ref):
    s = Shipment.query.filter_by(shipment_ref=ref).first()
    if not s:
        return jsonify(error="not found"), 404
    return jsonify(s.to_dict(history=True))


@bp.route("/api/shipments", methods=["POST"])
@roles("operator", "admin")
def create_shipment():
    try:
        s = services.add_shipment(json_body(), source="api")
        return jsonify(s.to_dict()), 201
    except services.ValidationError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400


@bp.route("/api/shipments/<ref>", methods=["DELETE"])
@roles("admin")
def delete_shipment(ref):
    s = Shipment.query.filter_by(shipment_ref=ref).first()
    if not s:
        return jsonify(error="not found"), 404
    try:
        services.delete_shipment(s)
        db.session.commit()
        return "", 204
    except services.TransitionError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 409


@bp.route("/api/milestones", methods=["POST"])
@roles("operator", "admin")
def add_milestone():
    """Body: {shipment_ref, status, depot, note?, event_time?}.

    201 recorded, 200 duplicate (idempotent), 202 sent to SQS (flow 4), held in SQS while the
    database is down or queued for retry, 400/409 invalid. Times are in Malaysian time.
    A PROBLEM needs a note that starts with its reason, e.g. "Lost" or "Damaged: box is wet".
    """
    try:
        data = json_body()
        event_time = services.parse_local_time(data["event_time"]) if data.get("event_time") else None
        result = services.submit_milestone(data.get("shipment_ref", ""), data.get("status"),
                                           data.get("depot"), data.get("note"), event_time, source="api")
        code = {"recorded": 201, "duplicate": 200, "sent": 202, "held": 202, "queued": 202}[result]
        return jsonify(result=result), code
    except services.ValidationError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 400
    except services.TransitionError as exc:
        db.session.rollback()
        return jsonify(error=str(exc)), 409

"""JSON API used by depot systems, the burst test script and the ALB health check."""
from flask import Blueprint, jsonify, request
from sqlalchemy import text

from . import services
from .auth import roles
from .models import Shipment, db

bp = Blueprint("api", __name__)


@bp.route("/health")
def health():
    try:
        db.session.execute(text("SELECT 1"))
        return jsonify(status="ok", database="ok")
    except Exception as exc:  # noqa: BLE001 - health check reports any DB error
        return jsonify(status="degraded", database=str(exc)[:200]), 503


@bp.route("/api/shipments", methods=["GET"])
def list_shipments():
    status = request.args.get("status")
    q = Shipment.query
    if status:
        q = q.filter_by(current_status=status.upper())
    return jsonify([s.to_dict() for s in q.order_by(Shipment.updated_at.desc()).limit(200)])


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
        s = services.add_shipment(request.get_json(force=True) or {}, source="api")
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
    database is down or queued for retry, 400/409 invalid. Times are in UTC.
    """
    data = request.get_json(force=True) or {}
    try:
        event_time = services.parse_time(data["event_time"]) if data.get("event_time") else None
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

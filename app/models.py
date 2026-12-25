import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import event, inspect, text
from sqlalchemy.exc import InterfaceError, OperationalError
from sqlalchemy.schema import CreateColumn

db = SQLAlchemy()

STATUSES = ["CREATED", "DISPATCHED", "IN_TRANSIT", "ARRIVED", "DELIVERED", "PROBLEM"]
# A problem needs a reason, and it is the first word(s) of the note. Depot files have no column for it,
# so they can only use the five statuses of A1 Figure 2.
PROBLEM_REASONS = ["Lost", "Damaged", "Returned", "Not delivered"]
FILE_STATUSES = [s for s in STATUSES if s != "PROBLEM"]

# What SQLAlchemy raises when the database cannot be reached
DB_DOWN = (OperationalError, InterfaceError)

ROLES = ["operator", "cs", "admin"]

# Allowed status transitions (a shipment can arrive at a depot and be dispatched onward).
TRANSITIONS = {
    "CREATED": {"DISPATCHED", "PROBLEM"},
    "DISPATCHED": {"IN_TRANSIT", "ARRIVED", "PROBLEM"},
    "IN_TRANSIT": {"ARRIVED", "PROBLEM"},
    "ARRIVED": {"DISPATCHED", "DELIVERED", "PROBLEM"},
    "DELIVERED": set(),
    "PROBLEM": {"DISPATCHED", "ARRIVED", "PROBLEM"},   # found or sent again, or the reason changes
}

SLOW_SECONDS = 1    # a try to connect that fails after more than this has kept a request waiting
REST_SECONDS = 10   # then do not try again for this long


def rest_after_slow_failure(engine):
    """A stopped database does not answer at all, so each try to connect waits until it times out. If every
    request tries, a few requests keep all workers busy and even the sign-in page hangs. So after one
    slow failure the next tries fail at once for some seconds. Then one request tries again."""
    rest_until = 0.0

    @event.listens_for(engine, "do_connect")
    def connect(dialect, record, args, options):
        nonlocal rest_until
        started = time.monotonic()
        if started < rest_until:
            raise dialect.loaded_dbapi.OperationalError(2003, "not tried, the database did not answer just now")
        try:
            return dialect.connect(*args, **options)
        except dialect.loaded_dbapi.Error:
            failed = time.monotonic()
            if failed - started > SLOW_SECONDS:   # a quick "no" costs nothing, so the next request may ask again
                rest_until = failed + REST_SECONDS
            raise


LOCAL_OFFSET = timedelta(hours=8)  # Malaysian time. Only the database, the queue and the audit log hold UTC.


@contextmanager
def one_server_at_a_time():
    """Auto Scaling starts two servers at once. Only one may create the tables or the demo data, the
    other waits up to 25 seconds (less than the read timeout) and then finds them ready."""
    if db.engine.dialect.name != "mysql":
        yield
        return
    with db.engine.connect() as conn:       # MySQL frees the lock by itself if this server stops
        conn.execute(text("SELECT GET_LOCK(CONCAT('setup-', DATABASE()), 25)"))
        try:
            yield
        finally:
            conn.execute(text("SELECT RELEASE_LOCK(CONCAT('setup-', DATABASE()))"))


def add_new_columns():
    """create_all() makes missing tables but never changes one that exists, like the users table on AWS."""
    there = {c["name"] for c in inspect(db.engine).get_columns("users")}
    for column in User.__table__.columns:
        if column.name not in there:
            with db.engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE users ADD COLUMN {CreateColumn(column).compile(db.engine)}"))


def utcnow():
    # Whole seconds: MySQL DATETIME rounds fractions, which would break idempotency keys and retries.
    return datetime.now(timezone.utc).replace(microsecond=0, tzinfo=None)


def local_iso(value):
    """A stored UTC time as text in Malaysian time, for the API and the exported file."""
    return (value + LOCAL_OFFSET).isoformat(timespec="seconds") + "+08:00"


class Shipment(db.Model):
    __tablename__ = "shipments"
    id = db.Column(db.Integer, primary_key=True)
    shipment_ref = db.Column(db.String(20), unique=True, nullable=False, index=True)
    customer_name = db.Column(db.String(120), nullable=False)
    customer_phone = db.Column(db.String(30))
    origin_depot = db.Column(db.String(20), nullable=False)
    destination = db.Column(db.String(120), nullable=False)
    category = db.Column(db.String(30), nullable=False)
    weight_kg = db.Column(db.Numeric(10, 2), nullable=False)
    current_status = db.Column(db.String(20), nullable=False, default="CREATED", index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    milestones = db.relationship(
        "Milestone", backref="shipment", cascade="all, delete-orphan",
        order_by="Milestone.id.desc()",   # newest step first. Each step is saved after the one before it
    )

    @property
    def next_statuses(self):
        return [s for s in STATUSES if s in TRANSITIONS[self.current_status]]

    @property
    def can_delete(self):
        # Only shipments that never left the depot may be deleted (keeps the audit trail).
        return self.current_status == "CREATED"

    def to_dict(self, history=False):
        d = {
            "shipment_ref": self.shipment_ref,
            "customer_name": self.customer_name,
            "origin_depot": self.origin_depot,
            "destination": self.destination,
            "category": self.category,
            "weight_kg": float(self.weight_kg),
            "current_status": self.current_status,
            "updated_at": local_iso(self.updated_at),
        }
        if history:
            d["history"] = [m.to_dict() for m in self.milestones]
        return d


class Milestone(db.Model):
    __tablename__ = "milestones"
    __table_args__ = (db.Index("ix_milestones_shipment_event_time", "shipment_id", "event_time"),)
    id = db.Column(db.Integer, primary_key=True)
    shipment_id = db.Column(db.Integer, db.ForeignKey("shipments.id"), nullable=False)
    status = db.Column(db.String(20), nullable=False)
    depot = db.Column(db.String(20), nullable=False)
    note = db.Column(db.String(255))
    event_time = db.Column(db.DateTime, nullable=False, index=True)
    source = db.Column(db.String(20), nullable=False, default="ui")  # ui | import | api | retry | sqs | ui-sqs | api-sqs
    idempotency_key = db.Column(db.String(120), unique=True, nullable=False)
    recorded_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def to_dict(self):
        return {
            "status": self.status,
            "depot": self.depot,
            "note": self.note,
            "event_time": local_iso(self.event_time),
            "source": self.source,
        }


class ImportBatch(db.Model):
    __tablename__ = "import_batches"
    __table_args__ = (db.Index("ix_import_batches_depot_uploaded_at", "depot", "uploaded_at"),)
    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False)
    depot = db.Column(db.String(20), nullable=False)
    uploaded_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    total_rows = db.Column(db.Integer, nullable=False, default=0)
    accepted = db.Column(db.Integer, nullable=False, default=0)
    rejected = db.Column(db.Integer, nullable=False, default=0)
    rejected_rows = db.relationship("RejectedRow", backref="batch", cascade="all, delete-orphan")


class RejectedRow(db.Model):
    __tablename__ = "rejected_rows"
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("import_batches.id"), nullable=False, index=True)
    row_number = db.Column(db.Integer, nullable=False)
    raw = db.Column(db.Text, nullable=False)
    reason = db.Column(db.String(255), nullable=False)


class RetryItem(db.Model):
    """Updates that wait because SQS cannot be reached, and every update that failed, for the Retry page."""
    __tablename__ = "retry_queue"
    id = db.Column(db.Integer, primary_key=True)
    payload = db.Column(db.JSON, nullable=False)
    attempts = db.Column(db.Integer, nullable=False, default=0)
    state = db.Column(db.String(10), nullable=False, default="PENDING", index=True)  # PENDING|DONE|FAILED|CLOSED
    last_error = db.Column(db.String(255))
    next_attempt_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)


class User(db.Model):
    """One account per person (R19). Passwords are stored only as a salted hash."""
    __tablename__ = "users"
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(60), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(10), nullable=False)  # operator | cs | admin
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    switched_off_at = db.Column(db.DateTime)         # empty = the person can sign in
    wrong_tries = db.Column(db.Integer, nullable=False, default=0, server_default="0")   # in a row
    locked_until = db.Column(db.DateTime)            # after too many wrong tries
    code_secret = db.Column(db.String(32))           # shared with the authenticator app, only for administrators
    code_step = db.Column(db.Integer)                # the 30-second step of the last code, so no code works twice

    @property
    def locked(self):
        return bool(self.locked_until and self.locked_until > utcnow())


class AuditLog(db.Model):
    """Who changed what, and when (R21). Rows are only ever added."""
    __tablename__ = "audit_log"
    id = db.Column(db.Integer, primary_key=True)
    at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
    who = db.Column(db.String(60), nullable=False)     # username, "file:<name>" for depot files, or "system"
    action = db.Column(db.String(30), nullable=False)  # create | update | delete | milestone | not saved | upload | import | setting | user | migrate
    entity = db.Column(db.String(60), nullable=False, index=True)  # shipment_ref, batch:<id>, file:<name>, user:<name> or a setting
    before_data = db.Column(db.JSON(none_as_null=True))
    after_data = db.Column(db.JSON(none_as_null=True))


@event.listens_for(AuditLog, "before_update")
@event.listens_for(AuditLog, "before_delete")
def _audit_is_append_only(mapper, connection, target):
    raise RuntimeError("audit_log is append-only")


class AppSetting(db.Model):
    """Small key/value table so settings are shared by every EC2 instance behind the ALB."""
    __tablename__ = "app_settings"
    key = db.Column(db.String(50), primary_key=True)
    value = db.Column(db.String(255), nullable=False)

    @staticmethod
    def get(key, default=None):
        row = db.session.get(AppSetting, key)
        return row.value if row else default

    @staticmethod
    def set(key, value):
        row = db.session.get(AppSetting, key)
        if row:
            row.value = value
        else:
            db.session.add(AppSetting(key=key, value=value))

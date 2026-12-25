import time

import click
from sqlalchemy import create_engine, text

from . import auth, services
from .models import ROLES, User, db, one_server_at_a_time

HISTORY = {"milestones": "recorded_at", "audit_log": "at"}     # tables whose rows are only added, with their time


def compare_copy(copy, until):
    """Compare the history up to `until` (UTC) in the live database with a copy that was restored to that time.
    "missing" rows are lost, and "newer" rows are later than the chosen time. Both must be 0 (R24)."""
    result = {}
    for table, column in HISTORY.items():
        with db.engine.connect() as live, copy.connect() as restored:
            expected = {tuple(r) for r in live.execute(text(f"SELECT * FROM {table} WHERE {column} <= :t"), {"t": until})}
            found = {tuple(r) for r in restored.execute(text(f"SELECT * FROM {table}"))}
            newer = restored.execute(text(f"SELECT COUNT(*) FROM {table} WHERE {column} > :t"), {"t": until}).scalar()
        result[table] = {"rows": len(expected), "missing": len(expected - found), "newer": newer}
    return result


def register(app):
    @app.cli.command("retry-worker")
    @click.option("--loop", is_flag=True, help="Keep running, checking every 60 seconds.")
    def retry_worker(loop):
        """Replay updates waiting in the retry_queue table (run from cron or systemd)."""
        while True:
            stats = services.run_retry_worker()
            click.echo(f"retry-worker: {stats}")
            if not loop:
                break
            time.sleep(60)

    @app.cli.command("sqs-worker")
    @click.option("--queue-url", envvar="SQS_QUEUE_URL", required=True,
                  help="Status-updates queue URL (default: SQS_QUEUE_URL from .env).")
    @click.option("--once", is_flag=True, help="Process one batch and exit.")
    def sqs_worker(queue_url, once):
        """Apply status updates from the SQS FIFO queue (runs as a systemd service on EC2)."""
        from . import sqs_worker as worker
        worker.run(queue_url, once=once, log=lambda line: click.echo(line, err=False))

    @app.cli.command("seed")
    @click.option("--shipments", default=60, show_default=True)
    def seed(shipments):
        """Create the demo users and load synthetic data (only what is missing)."""
        from scripts.seed import seed_database
        with one_server_at_a_time():
            click.echo(auth.seed_users())
            click.echo(seed_database(shipments))

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--role", type=click.Choice(ROLES), required=True)
    @click.password_option()
    def create_user(username, role, password):
        """Add a user, or give an existing user a new role and password."""
        try:
            user = auth.save_user(username, role, password)
        except ValueError as exc:
            raise click.ClickException(str(exc))
        click.echo(f"Saved {user.username} ({user.role})")

    @app.cli.command("reset-second-step")
    @click.argument("username")
    def reset_second_step(username):
        """For an administrator who lost the phone, when no other administrator can sign in."""
        user = User.query.filter_by(username=username.lower()).first()
        if not user:
            raise click.ClickException(f"there is no user {username}")
        auth.reset_second_step(user)
        click.echo(f"{user.username} connects a new authenticator app at the next sign-in")

    @app.cli.command("check-restore")
    @click.argument("host")
    @click.argument("until", type=click.DateTime(["%Y-%m-%dT%H:%M:%SZ"]))
    def check_restore(host, until):
        """Compare the copy of the database on HOST with the live one (cfn/restore-test.sh runs this)."""
        copy = create_engine(db.engine.url.set(host=host), connect_args={"connect_timeout": 10})
        result = compare_copy(copy, until)
        for table, n in result.items():
            click.echo(f"{table}: {n['rows']} rows up to {until} UTC, {n['missing']} missing, {n['newer']} newer")
        if any(n["missing"] or n["newer"] for n in result.values()):
            raise click.ClickException("the copy is not the same")
        click.echo("PASSED: the copy holds everything up to that time and nothing after it")

    @app.cli.command("migrate-legacy")
    @click.option("--archive-bucket", help="Also copy the legacy files to this S3 bucket and check them.")
    def migrate_legacy(archive_bucket):
        """Migrate the synthetic legacy export and reconcile it (A3 migration demo)."""
        from scripts import migration_demo
        try:
            migration_demo.migrate(bucket=archive_bucket, log=click.echo)
        except migration_demo.MigrationError as exc:
            raise click.ClickException(str(exc))

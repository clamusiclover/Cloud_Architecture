import time

import click

from . import auth, services
from .models import ROLES, one_server_at_a_time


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

    @app.cli.command("migrate-legacy")
    @click.option("--archive-bucket", help="Also copy the legacy files to this S3 bucket and check them.")
    def migrate_legacy(archive_bucket):
        """Migrate the synthetic legacy export and reconcile it (A3 migration demo)."""
        from scripts import migration_demo
        try:
            migration_demo.migrate(bucket=archive_bucket, log=click.echo)
        except migration_demo.MigrationError as exc:
            raise click.ClickException(str(exc))

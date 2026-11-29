import time

import click

from . import services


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
        """Load synthetic demo data (only if the database is empty)."""
        from scripts.seed import seed_database
        click.echo(seed_database(shipments))

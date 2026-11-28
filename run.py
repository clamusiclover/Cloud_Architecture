"""Entry point.  Local:  flask --app run run --debug      Production (EC2):  gunicorn -w 2 -b 0.0.0.0:80 run:app"""
from dotenv import load_dotenv

load_dotenv()

from app import create_app  # noqa: E402

app = create_app()

if __name__ == "__main__":
    app.run(debug=True)

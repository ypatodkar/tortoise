"""Local tunnel origin exposing only the GitHub webhook receiver."""
import os

from dotenv import load_dotenv
from flask import Flask

from . import PROJECT_ROOT
from .gateway import database_path, gateway

load_dotenv(PROJECT_ROOT / ".env")
app = Flask(__name__, static_folder=None)
app.config.update(
    GITHUB_WEBHOOK_SECRET=os.getenv("GITHUB_WEBHOOK_SECRET"),
    QUEUE_DB=database_path(),
    MAX_CONTENT_LENGTH=25 * 1024 * 1024,
)
app.register_blueprint(gateway)

if __name__ == "__main__":
    if not app.config["GITHUB_WEBHOOK_SECRET"]:
        raise SystemExit("Set GITHUB_WEBHOOK_SECRET before starting the tunnel origin.")
    app.run(host="127.0.0.1", port=4182, debug=False)

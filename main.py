"""Development entry point for the SmartWare Flask app."""
import os

from api.app import app


if __name__ == "__main__":
    app.run(
        debug=app.config["DEBUG"],
        host=os.environ.get("SMARTWARE_HOST", "127.0.0.1"),
        port=int(os.environ.get("SMARTWARE_PORT", "5000")),
    )

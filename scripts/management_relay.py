"""Standalone relay: imports neither NoneBot plugins nor the bot's database."""
import argparse
import os
from pathlib import Path

from arcade_helper.web.protocol import MAX_PACKET
from arcade_helper.web.relay import create_app as editor_app
from src.management_web.app import attach_management


def create_app(*, token, public_url, db_url=None):
    app = editor_app(token=token, public_url=public_url)
    directory = Path(__file__).resolve().parents[1] / "web" / "management"
    attach_management(
        app,
        token=token,
        public_url=public_url,
        db_url=(
            db_url
            or os.environ.get("MANAGEMENT_WEB_DB_URL")
            or "sqlite+aiosqlite:///data/management-web.db"
        ),
        static_dir=directory,
    )
    return app


if __name__ == "__main__":
    import uvicorn
    parser = argparse.ArgumentParser(description="DreamRain management relay")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    app = create_app(token=os.environ.get("ARCADE_RELAY_TOKEN"), public_url=os.environ.get("ARCADE_RELAY_ORIGIN", f"http://127.0.0.1:{args.port}"))
    uvicorn.run(app, host=args.host, port=args.port, ws_max_size=MAX_PACKET,
                forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))

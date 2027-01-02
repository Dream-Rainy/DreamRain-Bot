"""Standalone management web backend: imports neither NoneBot plugins nor the bot's database."""
import argparse
import os
from pathlib import Path
from urllib.parse import urlsplit

from src.management_web.app import create_management_app

WS_MAX_SIZE = 4 * 1024 * 1024


def _validate_origin(url: str) -> str:
    parsed = urlsplit(str(url or ""))
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError(
            "Management public_url must be an HTTP(S) origin without a path or credentials"
        )
    if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise ValueError("Public management connections require HTTPS")
    port = parsed.port
    host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
    suffix = f":{port}" if port and port != {"http": 80, "https": 443}[parsed.scheme] else ""
    return f"{parsed.scheme}://{host}{suffix}"


def create_app(*, token, public_url, db_url=None):
    if not isinstance(token, str) or len(token) < 32 or not token.isascii():
        raise ValueError("ARCADE_RELAY_TOKEN must contain at least 32 ASCII characters")
    origin = _validate_origin(public_url)
    directory = Path(__file__).resolve().parents[1] / "web" / "management"
    return create_management_app(
        token=token,
        public_url=origin,
        db_url=(
            db_url
            or os.environ.get("MANAGEMENT_WEB_DB_URL")
            or "sqlite+aiosqlite:///data/management-web.db"
        ),
        static_dir=directory,
    )


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description="DreamRain management web backend")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    app = create_app(
        token=os.environ.get("ARCADE_RELAY_TOKEN"),
        public_url=os.environ.get("ARCADE_RELAY_ORIGIN", f"http://127.0.0.1:{args.port}"),
    )
    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        ws_max_size=WS_MAX_SIZE,
        forwarded_allow_ips=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"),
    )

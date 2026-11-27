"""Start the packaged Linux service directly."""

import json
import os
import ssl
import sys
import time
from pathlib import Path
from urllib.request import ProxyHandler, build_opener


def wait_ready() -> None:
    from app.settings import LISTEN_HOST, LISTEN_PORT, VERSION

    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(LISTEN_HOST, LISTEN_HOST)
    if ":" in host:
        host = f"[{host}]"
    url = f"http://{host}:{LISTEN_PORT}/api/health"
    opener = build_opener(ProxyHandler({}))
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with opener.open(url, timeout=2) as response:
                health = json.load(response)
            if health == {"status": "ok", "version": VERSION}:
                return
        except (OSError, ValueError):
            pass
        time.sleep(0.5)
    raise SystemExit(f"服务启动后未能通过健康检查 {url}")


def main() -> None:
    if not os.environ.get("CDT_DATA_DIR"):
        os.environ["CDT_DATA_DIR"] = str(Path(sys.executable).resolve().with_name("data"))
    os.environ.setdefault("CDT_LISTEN_PORT", "8282")
    if sys.argv[1:] == ["--wait-ready"]:
        wait_ready()
        return

    # Minimal Linux installations may have no system CA store for SMTP TLS.
    trust = ssl.get_default_verify_paths()
    if not (trust.cafile or trust.capath):
        from certifi import where

        os.environ.setdefault("SSL_CERT_FILE", where())

    # app.main initializes the database at import time.
    from app.main import run

    run()


if __name__ == "__main__":
    main()

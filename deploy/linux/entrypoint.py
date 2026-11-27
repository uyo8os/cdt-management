"""Start the packaged Linux service directly."""

import os
import ssl
import sys
from pathlib import Path


def main() -> None:
    if not os.environ.get("CDT_DATA_DIR"):
        os.environ["CDT_DATA_DIR"] = str(Path(sys.executable).resolve().with_name("data"))
    os.environ.setdefault("CDT_LISTEN_PORT", "8282")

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

from __future__ import annotations

import logging
import os
import sys
import threading

import uvicorn

from sora.api.app import create_app
from sora.config import Settings


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = Settings()
    managed = os.environ.get("SORA_MANAGED_CORE") == "1"
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings), host=settings.host, port=settings.port, access_log=not managed)
    )
    if managed:
        # The shell owns the write end. EOF also arrives if the shell crashes.
        def exit_on_owner_disconnect() -> None:
            try:
                if sys.stdin is not None:
                    sys.stdin.buffer.read(1)
            finally:
                server.should_exit = True

        threading.Thread(target=exit_on_owner_disconnect, name="shell-lifetime", daemon=True).start()
    server.run()


if __name__ == "__main__":
    main()

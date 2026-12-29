"""The production entry point: `python -m precourier.serve`.

Refuses to start on settings that would be unsafe in production. Run exactly one
instance: the database is SQLite and writes are serialised in this process.
"""

from __future__ import annotations

import logging
import os
from typing import Mapping


def check(env: Mapping[str, str]) -> None:
    problems = []
    if len(env.get("PRECOURIER_PEPPER", "")) < 32:
        problems.append("PRECOURIER_PEPPER must be at least 32 random characters")
    if not os.path.isabs(env.get("PRECOURIER_DB", "")):
        problems.append("PRECOURIER_DB must be an absolute path on a disk "
                        "that survives restarts")
    if not env.get("PRECOURIER_PUBLIC_URL", "").startswith("https://"):
        problems.append("PRECOURIER_PUBLIC_URL must be this site's https address")
    if env.get("SMTP_HOST", "") == "" \
            and env.get("PRECOURIER_SIGNUP", "open") == "open":
        problems.append("open sign-up needs SMTP_HOST, to confirm addresses; "
                        "or set PRECOURIER_SIGNUP=closed")
    if env.get("PRECOURIER_ALLOW_LOCAL_WEBHOOKS") == "1":
        problems.append("PRECOURIER_ALLOW_LOCAL_WEBHOOKS must not be set")
    if problems:
        raise SystemExit("not starting:\n- " + "\n- ".join(problems))


def main() -> int:
    check(os.environ)
    import uvicorn

    from .api import create_app
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    os.makedirs(os.path.dirname(os.environ["PRECOURIER_DB"]), exist_ok=True)
    os.environ.setdefault("PRECOURIER_RATE_LIMIT_PER_MINUTE", "600")
    uvicorn.run(create_app(), host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8000")),
                # Access logs would record paths carrying order ids.
                access_log=False, server_header=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Operator commands: `python -m precourier.admin --help`."""

from __future__ import annotations

import argparse
import os
import sqlite3
from typing import Optional, Sequence

from .domain import Mode
from .runtime import Runtime
from .store.db import Database
from .tenancy import (ROLES, issue_api_key, list_api_keys, load_tenant,
                      provision_merchant, revoke_api_key)


def backup(source: str, target: str) -> None:
    """A consistent copy while the server keeps running, then checked."""
    if not os.path.exists(source):
        raise SystemExit("no database at %s" % source)
    if os.path.exists(target):
        raise SystemExit("%s already exists" % target)
    os.makedirs(os.path.dirname(os.path.abspath(target)), exist_ok=True)
    src, dst = sqlite3.connect(source), sqlite3.connect(target)
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        src.close()
        dst.close()
    os.chmod(target, 0o600)
    if result != "ok":
        raise SystemExit("backup failed its integrity check: %s" % result)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    add = commands.add_parser("create-merchant")
    add.add_argument("merchant_id")
    add.add_argument("name")
    for name in ("issue-key", "list-keys", "revoke-key"):
        command = commands.add_parser(name)
        command.add_argument("merchant_id")
        if name == "issue-key":
            command.add_argument("--mode", choices=("test", "live"), default="test")
            command.add_argument("--role", choices=ROLES, default="owner")
            command.add_argument("--label", default="")
        if name == "revoke-key":
            command.add_argument("key_id")
    copy = commands.add_parser("backup")
    copy.add_argument("target")
    args = parser.parse_args(argv)

    path = os.environ.get("PRECOURIER_DB", "var/precourier.db")
    if args.command == "backup":
        backup(path, args.target)
        print("backed up to %s" % args.target)
        return 0
    pepper = os.environ.get("PRECOURIER_PEPPER", "")
    if not pepper:
        raise SystemExit("PRECOURIER_PEPPER must be set, the same as the server's")
    db = Database.connect(path)
    runtime = Runtime.live(pepper=pepper)
    try:
        if args.command == "create-merchant":
            # Shadow: it records decisions and contacts nobody until changed.
            provision_merchant(db, runtime, args.name,
                               merchant_id=args.merchant_id, mode=Mode.SHADOW)
            print("created %s in shadow mode. Its costs and margin are example "
                  "values: set the real ones before trusting any figure."
                  % args.merchant_id)
            return 0
        tenant = load_tenant(db, runtime, args.merchant_id)
        if args.command == "issue-key":
            key, record = issue_api_key(tenant, mode=args.mode, role=args.role,
                                        label=args.label)
            print("%s\n(shown once; id %s)" % (key, record.id))
        elif args.command == "list-keys":
            for k in list_api_keys(tenant):
                print(k.id, k.key_prefix, k.mode, k.role,
                      "active" if k.active else "revoked", k.label)
        else:
            revoke_api_key(tenant, args.key_id)
            print("revoked")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

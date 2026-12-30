"""Operator commands: `python -m precourier.admin --help`."""

from __future__ import annotations

import argparse
import getpass
import os
from typing import Optional, Sequence

from .accounts import AccountError, Accounts
from .domain import Mode
from .jobs import restore_backup, write_backup
from .runtime import Runtime
from .store.db import Database
from .tenancy import (ROLES, issue_api_key, list_api_keys, load_tenant,
                      provision_merchant, revoke_api_key)
from .vault import Vault, VaultError


def _vault() -> Vault:
    key = (os.environ.get("PRECOURIER_ENCRYPTION_KEY")
           or os.environ.get("PRECOURIER_PEPPER", ""))
    if not key:
        raise SystemExit("PRECOURIER_PEPPER must be set, the same as the server's")
    return Vault(key)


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
    user = commands.add_parser("create-user", help="asks for a password")
    user.add_argument("email")
    user.add_argument("store")
    commands.add_parser("backup", help="encrypted, while the server runs"
                        ).add_argument("target")
    restore = commands.add_parser("restore", help="decrypt into a new file")
    restore.add_argument("source")
    restore.add_argument("target")
    args = parser.parse_args(argv)

    path = os.environ.get("PRECOURIER_DB", "var/precourier.db")
    if args.command == "backup":
        try:
            write_backup(path, args.target, _vault())
        except (FileNotFoundError, FileExistsError, RuntimeError) as exc:
            raise SystemExit("not backed up: %s" % exc)
        print("backed up to %s" % args.target)
        return 0
    if args.command == "restore":
        try:
            restore_backup(args.source, args.target, _vault())
        except (FileNotFoundError, FileExistsError, RuntimeError,
                VaultError) as exc:
            raise SystemExit("not restored: %s" % exc)
        print("restored to %s" % args.target)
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
        if args.command == "create-user":
            try:
                token, email = Accounts(db, runtime, _vault()).sign_up(
                    args.email, getpass.getpass("Password: "), args.store,
                    verified=True)
            except AccountError as exc:
                raise SystemExit(str(exc))
            if token is None:
                raise SystemExit("%s already has an account" % email)
            print("created; sign in at /login")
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

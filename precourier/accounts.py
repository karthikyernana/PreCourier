"""Sign-up, sign-in, two-step login and teams."""

from __future__ import annotations

import base64
import collections
import dataclasses
import hashlib
import hmac
import json
import re
import secrets
import struct
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Tuple

from .audit import AuditLog
from .domain import Mode
from .runtime import Runtime
from .store.accounts import AccountRepo
from .store.db import Database
from .tenancy import ROLES, AuthError, Tenant, load_tenant, provision_merchant
from .vault import Vault

SESSION_HOURS = 24 * 7
MIN_PASSWORD = 10
_EMAIL = re.compile(r"[^@\s\"<>,;]+@[^@\s\"<>,;]+\.[^@\s\"<>,;]+")


class AccountError(Exception):
    """Safe to show to the person."""


class SecondStepNeeded(AccountError):
    pass


def clean_email(email: str) -> str:
    email = email.strip().lower()
    if len(email) > 254 or not _EMAIL.fullmatch(email):
        raise AccountError("enter a valid email address")
    return email


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 15, r=8, p=1,
                            maxmem=2 ** 26, dklen=32)
    return "scrypt$%s$%s" % (salt.hex(), digest.hex())


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, digest = stored.split("$")
    except ValueError:
        # Spend the same time, so a missing account is not measurable.
        salt, digest = "00" * 16, ""
    found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt),
                           n=2 ** 15, r=8, p=1, maxmem=2 ** 26, dklen=32)
    return hmac.compare_digest(found.hex(), digest)


def _acceptable(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise AccountError("use a password of at least %d characters"
                           % MIN_PASSWORD)
    if len(password) > 200:
        raise AccountError("that password is too long")
    return hash_password(password)


def totp(secret: str, step: int) -> str:
    key = base64.b32decode(secret)
    digest = hmac.new(key, struct.pack(">Q", step), hashlib.sha1).digest()
    at = digest[-1] & 15
    return "%06d" % ((struct.unpack(">I", digest[at:at + 4])[0]
                      & 0x7FFFFFFF) % 1_000_000)


class Throttle:
    """At most `limit` tries per name in `seconds`. In memory: one instance."""

    def __init__(self, limit: int, seconds: int) -> None:
        self._limit, self._seconds = limit, seconds
        self._tries: Dict[str, Deque[float]] = {}
        self._lock = threading.Lock()

    def hit(self, name: str) -> None:
        now = time.monotonic()
        with self._lock:
            if len(self._tries) > 10_000:
                self._tries = {k: v for k, v in self._tries.items()
                               if v and v[-1] > now - self._seconds}
            tries = self._tries.setdefault(name, collections.deque())
            while tries and tries[0] < now - self._seconds:
                tries.popleft()
            if len(tries) >= self._limit:
                raise AccountError("too many attempts; wait a few minutes")
            tries.append(now)


@dataclasses.dataclass(frozen=True)
class SignedIn:
    account_id: str
    email: str
    token: str
    merchant_id: Optional[str]


class _PersonalAudit(AuditLog):
    """Names the person where the code only knows "the merchant"."""

    def __init__(self, db: Database, runtime: Runtime, account_id: str) -> None:
        super().__init__(db, runtime)
        self._person = "user:" + account_id

    def append(self, merchant_id: str, kind: str, payload: Dict[str, Any], *,
               order_id: Optional[str] = None, actor: str = "agent") -> Any:
        return super().append(
            merchant_id, kind, payload, order_id=order_id,
            actor=self._person if actor == "merchant" else actor)


class Accounts:
    def __init__(self, db: Database, runtime: Runtime, vault: Vault) -> None:
        self._db, self._rt, self._vault = db, runtime, vault
        self.repo = AccountRepo(db, runtime)
        self._by_email = Throttle(10, 900)
        self._by_address = Throttle(50, 900)

    # ---- signing up

    def sign_up(self, email: str, password: str, store: str, *,
                verified: bool = False) -> Tuple[Optional[str], str]:
        """`(verification token, email)`. The token is None for a known email,
        so the caller can answer both cases identically."""
        email = clean_email(email)
        store = store.strip()
        if not 2 <= len(store) <= 80:
            raise AccountError("enter your store's name")
        hashed = _acceptable(password)
        with self._db.tx():
            if self.repo.by_email(email) is not None:
                return None, email
            self.repo.create(email, hashed, verified=verified)
            self.create_store(email, store)
            return self.issue(email, "verify", hours=48), email

    def create_store(self, email: str, name: str) -> Tenant:
        tenant = provision_merchant(self._db, self._rt, name.strip(),
                                    mode=Mode.SHADOW)
        self.repo.add_member(tenant.merchant_id, email, "owner")
        return tenant

    def issue(self, email: str, kind: str, *, hours: int,
              merchant_id: Optional[str] = None, role: str = "") -> str:
        token = secrets.token_urlsafe(32)
        self.repo.add_token(token, kind, email,
                            self._rt.clock.plus_hours(hours),
                            merchant_id=merchant_id, role=role)
        return token

    def verify(self, token: str) -> None:
        found = self.repo.use_token(token, "verify")
        account = self.repo.by_email(found["email"]) if found else None
        if account is None:
            raise AccountError("this link has expired or was already used")
        self.repo.set(account["id"], verified_at=self._rt.stamp())

    def request_reset(self, email: str, address: str = "") -> Optional[str]:
        email = clean_email(email)
        self._by_address.hit(address)
        self._by_email.hit("reset:" + email)
        if self.repo.by_email(email) is None:
            return None
        return self.issue(email, "reset", hours=1)

    def reset(self, token: str, password: str) -> None:
        hashed = _acceptable(password)
        found = self.repo.use_token(token, "reset")
        account = self.repo.by_email(found["email"]) if found else None
        if account is None:
            raise AccountError("this link has expired or was already used")
        # The link arrived by email, which also proves the address.
        self.repo.set(account["id"], password_hash=hashed,
                      verified_at=account["verified_at"] or self._rt.stamp())
        self.repo.end_all_sessions(account["id"])

    # ---- signing in

    def sign_in(self, email: str, password: str, code: str = "", *,
                address: str = "", need_verified: bool = False) -> SignedIn:
        email = email.strip().lower()
        self._by_address.hit(address)
        self._by_email.hit(email)
        account = self.repo.by_email(email)
        stored = account["password_hash"] if account else ""
        if not check_password(password, stored) or account is None:
            raise AccountError("wrong email or password")
        if need_verified and not account["verified_at"]:
            raise AccountError("open the link in our email to confirm your "
                               "address first, or reset your password")
        self._second_step(account, code)
        return self.start(account)

    def sign_in_verified(self, email: str, code: str = "") -> SignedIn:
        """After an identity provider has proved the address."""
        email = clean_email(email)
        with self._db.tx():
            account = self.repo.by_email(email)
            if account is None:
                self.repo.create(email, "", verified=True)
                account = self.repo.by_email(email)
                assert account is not None
            elif not account["verified_at"]:
                # Whoever registered this address never proved it was theirs.
                self.repo.set(account["id"], password_hash="",
                              verified_at=self._rt.stamp())
                self.repo.end_all_sessions(account["id"])
        self._second_step(account, code)
        return self.start(account)

    def start(self, account: Dict[str, Any]) -> SignedIn:
        stores = self.repo.memberships(account["email"])
        merchant_id = stores[0]["merchant_id"] if stores else None
        token = secrets.token_urlsafe(32)
        self.repo.add_session(token, account["id"], merchant_id,
                              self._rt.clock.plus_hours(SESSION_HOURS))
        return SignedIn(account["id"], account["email"], token, merchant_id)

    def current(self, token: str) -> SignedIn:
        found = self.repo.session(token) if token else None
        if found is None:
            raise AuthError("invalid credentials")
        return SignedIn(found["account_id"], found["email"], token,
                        found["merchant_id"])

    def tenant(self, token: str) -> Tenant:
        """The store this session is looking at, with the person's role there.

        Membership is read each time, so removing someone takes effect at once.
        """
        person = self.current(token)
        for store in self.repo.memberships(person.email):
            if store["merchant_id"] == person.merchant_id:
                return dataclasses.replace(
                    load_tenant(self._db, self._rt, store["merchant_id"]),
                    role=store["role"], key_mode="live",
                    audit=_PersonalAudit(self._db, self._rt, person.account_id))
        raise AuthError("invalid credentials")

    def switch(self, person: SignedIn, merchant_id: str) -> None:
        if merchant_id not in {s["merchant_id"] for s in
                               self.repo.memberships(person.email)}:
            raise AccountError("you do not belong to that store")
        self.repo.switch_session(person.token, merchant_id)

    # ---- two-step login

    def _second_step(self, account: Dict[str, Any], code: str) -> None:
        if not account["totp_enabled"]:
            return
        code = code.replace(" ", "").strip().lower()
        if not code:
            raise SecondStepNeeded("enter the code from your authenticator app")
        self._by_email.hit("code:" + account["email"])
        if self._code_ok(account, code):
            return
        used = self._rt.hash_secret("recovery:" + code)
        left: List[str] = json.loads(account["recovery_json"])
        if used in left:
            left.remove(used)
            self.repo.set(account["id"], recovery_json=json.dumps(left))
            return
        raise AccountError("wrong code")

    def _code_ok(self, account: Dict[str, Any], code: str) -> bool:
        secret = self._vault.open(account["totp_secret"].encode()).decode()
        now = int(self._rt.clock.now().timestamp()) // 30
        for step in (now, now - 1, now + 1):
            # A code works once, even inside its half minute.
            if step > int(account["totp_last_step"]) and hmac.compare_digest(
                    totp(secret, step).encode(), code.encode()):
                self.repo.set(account["id"], totp_last_step=step)
                return True
        return False

    def begin_two_step(self, person: SignedIn) -> Tuple[str, str]:
        if self.repo.get(person.account_id)["totp_enabled"]:
            raise AccountError("two-step login is already on")
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        self.repo.set(person.account_id, totp_last_step=0,
                      totp_secret=self._vault.seal(secret.encode()).decode())
        return secret, ("otpauth://totp/PreCourier:%s?secret=%s"
                        "&issuer=PreCourier" % (person.email, secret))

    def confirm_two_step(self, person: SignedIn, code: str) -> List[str]:
        account = self.repo.get(person.account_id)
        self._by_email.hit("code:" + person.email)
        if not account["totp_secret"] or not self._code_ok(account, code.strip()):
            raise AccountError("wrong code")
        codes = [secrets.token_hex(5) for _ in range(8)]
        self.repo.set(person.account_id, totp_enabled=1, recovery_json=json.dumps(
            [self._rt.hash_secret("recovery:" + c) for c in codes]))
        self.repo.end_all_sessions(person.account_id, keep=person.token)
        return codes

    def end_two_step(self, person: SignedIn, code: str) -> None:
        account = self.repo.get(person.account_id)
        if account["totp_enabled"]:
            self._second_step(account, code)
        self.repo.set(person.account_id, totp_enabled=0, totp_secret="",
                      recovery_json="[]")

    # ---- the team

    def invite(self, tenant: Tenant, email: str, role: str) -> str:
        email = clean_email(email)
        if role not in ROLES:
            raise AccountError("role must be one of %s" % ", ".join(ROLES))
        if email in {m["email"] for m in self.repo.members(tenant.merchant_id)}:
            raise AccountError("they are already in this store")
        self.repo.cancel_invitation(tenant.merchant_id, email)
        token = self.issue(email, "invite", hours=24 * 7,
                           merchant_id=tenant.merchant_id, role=role)
        tenant.audit.append(tenant.merchant_id, "team.invited",
                            {"role": role}, actor="merchant")
        return token

    def accept_invite(self, token: str, password: str) -> str:
        """Join a store. An existing account proves itself with its password."""
        found = self.repo.peek_token(token, "invite")
        if found is None:
            raise AccountError("this invitation has expired or was already used")
        self._by_email.hit("invite:" + found["email"])
        account = self.repo.by_email(found["email"])
        if account is None:
            hashed = _acceptable(password)
        elif account["password_hash"] and not check_password(
                password, account["password_hash"]):
            raise AccountError("you already have an account: use its password")
        with self._db.tx():
            if self.repo.use_token(token, "invite") is None:
                raise AccountError("this invitation was already used")
            if account is None:
                self.repo.create(found["email"], hashed, verified=True)
            self.repo.add_member(found["merchant_id"], found["email"],
                                 found["role"])
        return str(found["email"])

    def change_member(self, tenant: Tenant, user_id: str,
                      role: Optional[str]) -> None:
        """Change a role, or remove the person when `role` is None."""
        members = {m["id"]: m for m in self.repo.members(tenant.merchant_id)}
        target = members.get(user_id)
        if target is None:
            raise AccountError("no such team member")
        if role is not None and role not in ROLES:
            raise AccountError("role must be one of %s" % ", ".join(ROLES))
        owners = [m for m in members.values() if m["role"] == "owner"]
        if target["role"] == "owner" and role != "owner" and len(owners) == 1:
            raise AccountError("a store needs at least one owner")
        if role is None:
            self.repo.remove_member(tenant.merchant_id, user_id)
        else:
            self.repo.add_member(tenant.merchant_id, target["email"], role)
        tenant.audit.append(tenant.merchant_id, "team.changed",
                            {"user_id": user_id, "role": role or "removed"},
                            actor="merchant")

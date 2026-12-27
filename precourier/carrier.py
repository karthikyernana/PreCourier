"""A simulated carrier: no network, no vendor, clearly labelled.

A PIN is serviceable unless it is malformed, unassigned in form, or listed in
`blocked`. A live aggregator adapter implements the same two methods.
"""

from __future__ import annotations

import re
from typing import Iterable

from .adapters import CarrierAddressResult, ServiceabilityResult
from .domain import Address

_PIN = re.compile(r"[1-9]\d{5}")


class SimulatedCarrier:
    provider = "simulated"

    def __init__(self, blocked: Iterable[str] = ()) -> None:
        self._blocked = frozenset(blocked)

    def check_serviceability(self, address: Address, *, payment_method: str
                             ) -> ServiceabilityResult:
        ok = (bool(_PIN.fullmatch(address.pincode))
              and address.pincode not in self._blocked)
        return ServiceabilityResult(ok, self.provider,
                                    reason="" if ok else "PIN not served")

    def validate_address(self, address: Address) -> CarrierAddressResult:
        ok = bool(_PIN.fullmatch(address.pincode))
        return CarrierAddressResult(ok, self.provider,
                                    reason="" if ok else "invalid PIN")

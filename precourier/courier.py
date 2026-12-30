"""Courier tracking updates, turned into the outcomes the model learns from.

Shiprocket and Delhivery each post their own shape. Any other courier or
aggregator can post `{"order_id": ..., "status": ...}`.
"""

from __future__ import annotations

from typing import Any, List, Mapping, Optional, Tuple

from .domain import OutcomeKind


def parse(event: Mapping[str, Any]) -> Tuple[List[str], str]:
    """`(names the order may go by, the status in capitals)`."""
    shipment = event.get("Shipment")
    if isinstance(shipment, dict):                     # Delhivery
        status = shipment.get("Status") or {}
        text = str(status.get("Status") or "")
        if str(status.get("StatusType") or "").upper() == "DL" \
                and text.upper().startswith(("RTO", "RETURN")):
            text = "RTO DELIVERED"
        names = [shipment.get("ReferenceNo"), shipment.get("AWB")]
    else:                                              # Shiprocket, or generic
        text = str(event.get("current_status") or event.get("status") or "")
        names = [event.get("order_id"), event.get("awb")]
    return ([str(n) for n in names if n],
            " ".join(text.replace("_", " ").replace("-", " ").upper().split()))


def outcome(status: str) -> Optional[OutcomeKind]:
    """Only a final status counts. "RTO INITIATED" can still be reversed."""
    if status == "DELIVERED":
        return OutcomeKind.DELIVERED
    if status in ("RTO DELIVERED", "RTO ACKNOWLEDGED", "RETURNED TO ORIGIN",
                  "RTO"):
        return OutcomeKind.RTO
    return None

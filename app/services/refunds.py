"""Refund bookkeeping.

When a booking is cancelled a refund is calculated from its price and the
applicable notice tier, then written to the refund ledger with a processed
status. Amounts are stored in whole cents.
"""
from datetime import datetime

from sqlalchemy.orm import Session

from ..models import Booking, RefundLog


def calculate_refund_amount_cents(price_cents: int, percent: int) -> int:
    """Whole cents, rounded to the nearest cent with half-cents rounding up."""
    numerator = price_cents * percent
    quotient, remainder = divmod(numerator, 100)
    if remainder * 2 >= 100:
        quotient += 1
    return quotient


def log_refund(db: Session, booking: Booking, percent: int) -> RefundLog:
    amount_cents = calculate_refund_amount_cents(booking.price_cents, percent)
    entry = RefundLog(
        booking_id=booking.id,
        amount_cents=amount_cents,
        status="processed",
        processed_at=datetime.utcnow(),
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)
    return entry

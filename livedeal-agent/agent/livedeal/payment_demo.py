"""Simulated MoMo Wallet demo payment provider (local demo only — never charges real money).

Idempotent by `operation_id`: once a payment succeeds (`PAID`), retries for the same operation_id
return the existing transaction_id and NEVER charge a second time.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import text
from livedeal.db import Database, DemoPayment

PaymentOutcome = Literal["pending", "paid", "failed", "expired", "cancelled"]
PaymentState = Literal["PENDING", "PAID", "FAILED", "EXPIRED", "CANCELLED"]


def _utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


@dataclass
class _PaymentRecord:
    operation_id: str
    payment_id: str
    card_id: str | None
    amount: int
    status: PaymentState
    created_at: datetime
    expires_at: datetime
    transaction_id: str | None = None
    paid_at: datetime | None = None
    message: str = ""
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "method": "MoMo",
            "is_demo": True,
            "operation_id": self.operation_id,
            "payment_id": self.payment_id,
            "card_id": self.card_id,
            "amount": self.amount,
            "status": self.status,
            "transaction_id": self.transaction_id,
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "paid_at": self.paid_at.isoformat() if self.paid_at else None,
            "message": self.message,
            "error_code": self.error_code,
        }


class MoMoDemoPaymentProvider:
    """In-process MoMo Wallet demo simulator strictly keyed by operation_id.

    Repo audit confirmed `PaymentService` has no MoMo sandbox (`PaymentMethod.MoMo` is commented out
    and only SePay BankTransfer QR exists). This provider simulates the full MoMo payment lifecycle
    (PENDING -> PAID / CANCELLED / FAILED / EXPIRED) safely with zero real money movement.
    """

    def __init__(
        self,
        *,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        auto_outcome: PaymentOutcome = "pending",
        ttl_seconds: int = 180,
        delegated_demo_paid: bool = False,
        db: Database | None = None,
    ) -> None:
        self._now = now
        self._db = db
        self.auto_outcome: PaymentOutcome = auto_outcome
        self.delegated_demo_paid = delegated_demo_paid
        self.ttl_seconds = max(5, int(ttl_seconds))
        self._records: dict[str, _PaymentRecord] = {}
        self.initiate_calls: int = 0
        self.charge_count: int = 0

    async def _stored(self, operation_id: str, transition: str, **kwargs):
        # The simulated charge is the receipt transition itself, committed under one DB lock.
        async with self._db.session.begin() as session:
            await session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:op, 0))"), {"op": operation_id})
            row = await session.get(DemoPayment, operation_id)
            local = MoMoDemoPaymentProvider(now=self._now, auto_outcome=self.auto_outcome, ttl_seconds=self.ttl_seconds)
            if row:
                fields = {k: v for k, v in row.receipt.items() if k in _PaymentRecord.__dataclass_fields__}
                for key in ("created_at", "expires_at", "paid_at"):
                    if fields.get(key):
                        fields[key] = datetime.fromisoformat(fields[key])
                local._records[operation_id] = _PaymentRecord(**fields)
            elif transition != "initiate":
                return None
            result = await getattr(local, transition)(operation_id=operation_id, **kwargs)
            if result:
                if row:
                    row.receipt = result
                else:
                    session.add(DemoPayment(operation_id=operation_id, receipt=result))
        self.charge_count += local.charge_count
        self.initiate_calls += local.initiate_calls
        return result

    def _refresh_expiry(self, rec: _PaymentRecord) -> None:
        if rec.status == "PENDING" and _utc(self._now()) >= _utc(rec.expires_at):
            rec.status = "EXPIRED"
            rec.error_code = "MOMO_EXPIRED"
            rec.message = "Giao dịch Ví MoMo đã hết hạn | chưa tạo đơn, chưa thu tiền."

    async def initiate(
        self,
        *,
        operation_id: str,
        amount: int,
        card_id: str | None = None,
        description: str = "",
        can_charge: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        del description
        if self._db is not None:
            return await self._stored(operation_id, "initiate", amount=amount, card_id=card_id, can_charge=can_charge)
        self.initiate_calls += 1
        existing = self._records.get(operation_id)
        if existing is not None:
            self._refresh_expiry(existing)
            return existing.to_dict()

        ts = _utc(self._now())
        rec = _PaymentRecord(
            operation_id=operation_id,
            payment_id=f"momo_pay_{uuid.uuid4().hex[:10]}",
            card_id=card_id,
            amount=int(amount),
            status="PENDING",
            created_at=ts,
            expires_at=ts + timedelta(seconds=self.ttl_seconds),
            message="Đang chờ xác nhận thanh toán qua Ví MoMo.",
        )
        self._records[operation_id] = rec
        if self.auto_outcome != "pending":
            return await self.complete(operation_id, self.auto_outcome, can_charge=can_charge)
        return rec.to_dict()

    async def initiate_delegated(self, *, operation_id: str, amount: int, card_id: str | None = None,
                                 can_charge: Callable[[], bool] | None = None) -> dict[str, Any]:
        result = await self.initiate(operation_id=operation_id, amount=amount, card_id=card_id, can_charge=can_charge)
        if self.delegated_demo_paid and result["status"] == "PENDING":
            return await self.complete(operation_id, "paid", can_charge=can_charge)
        return result

    async def complete(
        self,
        operation_id: str,
        outcome: Literal["paid", "failed", "expired", "cancelled"],
        *,
        reason: str | None = None,
        amount: int | None = None,
        card_id: str | None = None,
        can_charge: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        if self._db is not None:
            result = await self._stored(operation_id, "complete", outcome=outcome, reason=reason, amount=amount,
                                        card_id=card_id, can_charge=can_charge)
            if result is None:
                raise ValueError("Unknown payment operation")
            return result
        rec = self._records.get(operation_id)
        if rec is None:
            ts = _utc(self._now())
            rec = _PaymentRecord(
                operation_id=operation_id,
                payment_id=f"momo_pay_{uuid.uuid4().hex[:10]}",
                card_id=card_id,
                amount=int(amount or 0),
                status="PENDING",
                created_at=ts,
                expires_at=ts + timedelta(seconds=self.ttl_seconds),
            )
            self._records[operation_id] = rec

        self._refresh_expiry(rec)
        # Terminal states are immutable & idempotent: never charge twice or flip a terminal payment.
        if rec.status == "PAID":
            return rec.to_dict()
        if rec.status in ("FAILED", "EXPIRED", "CANCELLED"):
            return rec.to_dict()

        ts = _utc(self._now())
        if outcome == "paid":
            # With PostgreSQL this check runs after acquiring the operation lock.
            if can_charge is not None and not can_charge():
                return rec.to_dict()
            rec.status = "PAID"
            rec.transaction_id = f"MOMO-{ts.strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
            rec.paid_at = ts
            rec.error_code = None
            rec.message = f"Thanh toán MoMo thành công | Mã GD {rec.transaction_id}"
            self.charge_count += 1
        elif outcome == "cancelled":
            rec.status = "CANCELLED"
            rec.error_code = "MOMO_CANCELLED"
            rec.message = reason or "Người mua đã hủy thanh toán Ví MoMo | chưa tạo đơn, chưa thu tiền."
        elif outcome == "expired":
            rec.status = "EXPIRED"
            rec.error_code = "MOMO_EXPIRED"
            rec.message = reason or "Giao dịch Ví MoMo đã hết hạn | chưa tạo đơn, chưa thu tiền."
        else:
            rec.status = "FAILED"
            rec.error_code = "MOMO_FAILED"
            rec.message = reason or "Thanh toán Ví MoMo thất bại | chưa tạo đơn, chưa thu tiền."
        return rec.to_dict()

    async def get_status(self, operation_id: str) -> dict[str, Any] | None:
        if self._db is not None:
            return await self._stored(operation_id, "get_status")
        rec = self._records.get(operation_id)
        if rec is None:
            return None
        self._refresh_expiry(rec)
        return rec.to_dict()

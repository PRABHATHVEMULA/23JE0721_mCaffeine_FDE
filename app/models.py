"""SQLAlchemy ORM models for users, purchase orders, line items, and action history."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_creator: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_approver: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    @property
    def role_label(self) -> str:
        if self.is_creator and self.is_approver:
            return "Creator + Approver"
        if self.is_creator:
            return "Creator"
        if self.is_approver:
            return "Approver"
        return "Viewer"


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Unique constraint enforced directly at the database level
    po_number: Mapped[str | None] = mapped_column(String(100), unique=True, nullable=True, index=True)
    po_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    vendor_name: Mapped[str | None] = mapped_column(String(255), nullable=True)

    # Monetary amounts stored strictly as integer paise (1 INR = 100 paise)
    document_total_paise: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    calculated_total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    totals_match: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    extraction_method: Mapped[str] = mapped_column(String(50), nullable=False, default="manual")
    extraction_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    status: Mapped[str] = mapped_column(String(20), nullable=False, default="DRAFT", index=True)
    creator_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    rejection_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    pdf_storage_key: Mapped[str | None] = mapped_column(String(500), nullable=True)
    pdf_original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    pdf_size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    creator: Mapped[User] = relationship("User", foreign_keys=[creator_id])
    approver: Mapped[User | None] = relationship("User", foreign_keys=[approver_id])
    line_items: Mapped[list["PurchaseOrderLineItem"]] = relationship(
        "PurchaseOrderLineItem",
        back_populates="purchase_order",
        cascade="all, delete-orphan",
        order_by="PurchaseOrderLineItem.line_order",
    )
    actions: Mapped[list["POAction"]] = relationship(
        "POAction",
        back_populates="purchase_order",
        cascade="all, delete-orphan",
        order_by="POAction.created_at, POAction.id",
    )


class PurchaseOrderLineItem(Base):
    __tablename__ = "purchase_order_line_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    line_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sku: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False, default=Decimal("0"))
    unit_price_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    line_total_paise: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    purchase_order: Mapped[PurchaseOrder] = relationship("PurchaseOrder", back_populates="line_items")


class POAction(Base):
    """Append-only audit trail for every PO lifecycle action."""

    __tablename__ = "po_actions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    po_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_orders.id", ondelete="CASCADE"), nullable=False, index=True
    )
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False)
    actor_username: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    remark: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)

    purchase_order: Mapped[PurchaseOrder] = relationship("PurchaseOrder", back_populates="actions")

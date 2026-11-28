"""Authentication, password hashing, and server-side RBAC enforcement."""

from __future__ import annotations

import bcrypt
from fastapi import Depends, HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import load_settings
from app.database import get_db
from app.models import PurchaseOrder, User

SESSION_COOKIE_NAME = "pep_po_session"
SESSION_MAX_AGE_SECONDS = 7 * 24 * 60 * 60  # 7 days


def _get_serializer() -> URLSafeTimedSerializer:
    settings = load_settings()
    return URLSafeTimedSerializer(settings.secret_key, salt="pep-po-auth-v1")


def hash_password(plain_password: str) -> str:
    hashed = bcrypt.hashpw(plain_password.encode("utf-8"), bcrypt.gensalt())
    return hashed.decode("utf-8")


def verify_password(plain_password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(plain_password.encode("utf-8"), password_hash.encode("utf-8"))
    except Exception:
        return False


def create_session_token(user: User) -> str:
    return _get_serializer().dumps({"uid": user.id, "uname": user.username})


def decode_session_token(token: str) -> int | None:
    try:
        payload = _get_serializer().loads(token, max_age=SESSION_MAX_AGE_SECONDS)
        uid = payload.get("uid")
        return int(uid) if uid is not None else None
    except (BadSignature, SignatureExpired, ValueError, TypeError):
        return None


def set_session_cookie(response: Response, token: str) -> None:
    settings = load_settings()
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=settings.is_production,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def authenticate_user(db: Session, identifier: str, password: str) -> User | None:
    clean_id = identifier.strip().lower()
    if not clean_id or not password:
        return None
    user = db.scalar(
        select(User).where(
            or_(User.username == clean_id, User.email == clean_id)
        )
    )
    if not user or not verify_password(password, user.password_hash):
        return None
    return user


def _extract_token(request: Request) -> str | None:
    auth_header = request.headers.get("Authorization", "")
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return request.cookies.get(SESSION_COOKIE_NAME)


def get_optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    token = _extract_token(request)
    if not token:
        return None
    user_id = decode_session_token(token)
    if user_id is None:
        return None
    return db.get(User, user_id)


def get_current_user(user: User | None = Depends(get_optional_user)) -> User:
    """Enforce authentication (Rule 1: unauthenticated -> 401)."""
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in.",
        )
    return user


# --- Explicit Server-Side Authorization Guards (Core A Rules 1-7) ---

def ensure_can_create_po(user: User) -> None:
    if not user.is_creator:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Creators can upload or create Purchase Orders.",
        )


def ensure_can_view_po(user: User, po: PurchaseOrder) -> None:
    """
    Rule 4 & Rule 7:
    - Creators can open only their own POs.
    - Approvers can view SUBMITTED, APPROVED, and REJECTED POs from any creator (not others' DRAFTs).
    - Opening someone else's inaccessible PO returns 403 Forbidden.
    """
    if po.creator_id == user.id:
        return
    if user.is_approver and po.status in {"SUBMITTED", "APPROVED", "REJECTED"}:
        return
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="You are not authorized to view this Purchase Order.",
    )


def ensure_can_edit_po(user: User, po: PurchaseOrder) -> None:
    """Rule 4 & 7: Only the PO's creator can edit it, and only while DRAFT or REJECTED."""
    if not user.is_creator or po.creator_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the creator of this Purchase Order can edit it.",
        )
    if po.status not in {"DRAFT", "REJECTED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Purchase Order cannot be edited while status is {po.status}.",
        )


def ensure_can_submit_po(user: User, po: PurchaseOrder) -> None:
    """Rule 4: Only the PO's creator can submit/resubmit while DRAFT or REJECTED."""
    if not user.is_creator or po.creator_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the creator of this Purchase Order can submit it.",
        )
    if po.status not in {"DRAFT", "REJECTED"}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Purchase Order cannot be submitted from status {po.status}.",
        )


def ensure_can_decide_po(user: User, po: PurchaseOrder) -> None:
    """
    Rules 2, 3, 5:
    - Only Approvers can approve or reject (403).
    - Nobody can approve or reject a PO they created, regardless of roles (403).
    - Only a SUBMITTED PO can be approved or rejected (409).
    """
    if not user.is_approver:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Approvers can approve or reject Purchase Orders.",
        )
    if po.creator_id == user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Separation of duties violation: you cannot approve or reject a Purchase Order you created.",
        )
    if po.status != "SUBMITTED":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Only SUBMITTED Purchase Orders can be decided (current status: {po.status}).",
        )

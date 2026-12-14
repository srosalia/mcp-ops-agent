from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import Boolean, DateTime, Float, Integer, String, Text, create_engine, desc, select, update
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from app.models import (
    ApprovalRecordView,
    ApprovalStatus,
    AuditLogView,
    RiskLevel,
    utc_now,
)


class Base(DeclarativeBase):
    pass


class SessionMessageRow(Base):
    __tablename__ = "session_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    session_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class ApprovalRequestRow(Base):
    __tablename__ = "approval_requests"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    arguments_json: Mapped[str] = mapped_column(Text, nullable=False)
    args_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    status: Mapped[str] = mapped_column(String(32), index=True, nullable=False, default="pending")
    requested_by: Mapped[str] = mapped_column(String(128), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    token_used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    execution_result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AuditLogRow(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    session_id: Mapped[str] = mapped_column(String(128), index=True, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)
    actor_role: Mapped[str] = mapped_column(String(32), nullable=False)
    tool_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class PublicSourceCacheRow(Base):
    __tablename__ = "public_source_cache"

    source_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_url: Mapped[str] = mapped_column(String(512), nullable=False)
    raw_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    items_json: Mapped[str] = mapped_column(Text, nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


def canonical_args_hash(tool_name: str, arguments: dict[str, Any]) -> str:
    canonical = json.dumps({"tool": tool_name, "args": arguments}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def sign_approval_token(approval_id: str, args_hash: str, secret: str) -> str:
    msg = f"{approval_id}:{args_hash}".encode("utf-8")
    digest = hmac.new(secret.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    return f"apr_{approval_id[:8]}_{digest[:32]}"


class OpsDatabase:
    """SQLite-by-default, Postgres-ready persistence for memory, HITL approvals, and audit logs."""

    def __init__(self, database_url: str, approval_secret: str) -> None:
        self.database_url = database_url
        self.approval_secret = approval_secret

        if database_url.startswith("sqlite:///") and not database_url.endswith(":memory:"):
            raw_path = database_url.replace("sqlite:///", "", 1)
            Path(raw_path).parent.mkdir(parents=True, exist_ok=True)

        connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
        self.engine = create_engine(database_url, connect_args=connect_args, future=True)
        Base.metadata.create_all(self.engine)
        self._session_factory = sessionmaker(bind=self.engine, expire_on_commit=False)

    def _session(self) -> Session:
        return self._session_factory()

    # --- Session Memory ---
    def append_message(self, session_id: str, role: str, content: str) -> None:
        with self._session() as db:
            db.add(SessionMessageRow(session_id=session_id, role=role, content=content))
            db.commit()

    def get_session_messages(self, session_id: str, limit: int = 12) -> list[dict[str, Any]]:
        with self._session() as db:
            stmt = (
                select(SessionMessageRow)
                .where(SessionMessageRow.session_id == session_id)
                .order_by(desc(SessionMessageRow.id))
                .limit(limit)
            )
            rows = list(reversed(db.scalars(stmt).all()))
            return [
                {
                    "id": row.id,
                    "role": row.role,
                    "content": row.content,
                    "created_at": row.created_at.isoformat() if row.created_at else None,
                }
                for row in rows
            ]

    # --- HITL Approval Queue ---
    def create_approval_request(
        self,
        *,
        run_id: str,
        session_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        reason: str,
        risk_level: RiskLevel,
        requested_by: str,
    ) -> ApprovalRecordView:
        approval_id = str(uuid.uuid4())
        args_hash = canonical_args_hash(tool_name, arguments)
        now = utc_now()
        row = ApprovalRequestRow(
            id=approval_id,
            run_id=run_id,
            session_id=session_id,
            tool_name=tool_name,
            arguments_json=json.dumps(arguments, sort_keys=True),
            args_hash=args_hash,
            reason=reason,
            risk_level=risk_level.value,
            status=ApprovalStatus.PENDING.value,
            requested_by=requested_by,
            created_at=now,
            updated_at=now,
        )
        with self._session() as db:
            db.add(row)
            db.commit()
            db.refresh(row)
            return self._to_approval_view(row)

    def get_approval(self, approval_id: str) -> ApprovalRecordView | None:
        with self._session() as db:
            row = db.get(ApprovalRequestRow, approval_id)
            return self._to_approval_view(row) if row else None

    def list_approvals(self, status: str | None = None, limit: int = 50) -> list[ApprovalRecordView]:
        with self._session() as db:
            stmt = select(ApprovalRequestRow).order_by(desc(ApprovalRequestRow.created_at)).limit(limit)
            if status:
                stmt = stmt.where(ApprovalRequestRow.status == status)
            rows = db.scalars(stmt).all()
            return [self._to_approval_view(r) for r in rows]

    def decide_approval(
        self,
        *,
        approval_id: str,
        approve: bool,
        reviewer_id: str,
        note: str = "",
    ) -> tuple[ApprovalRecordView, str | None]:
        """Mark an approval as approved (issuing a single-use HMAC token) or rejected."""
        with self._session() as db:
            row = db.get(ApprovalRequestRow, approval_id)
            if row is None:
                raise KeyError(f"Approval {approval_id} not found")
            if row.status != ApprovalStatus.PENDING.value:
                raise ValueError(f"Approval {approval_id} is already '{row.status}'")

            row.decided_by = reviewer_id
            row.decision_note = note
            row.updated_at = utc_now()
            token: str | None = None
            if approve:
                row.status = ApprovalStatus.APPROVED.value
                token = sign_approval_token(row.id, row.args_hash, self.approval_secret)
                row.approval_token = token
                row.token_expires_at = utc_now() + timedelta(minutes=15)
            else:
                row.status = ApprovalStatus.REJECTED.value
            db.commit()
            db.refresh(row)
            return self._to_approval_view(row), token

    def verify_and_consume_token(
        self,
        *,
        approval_token: str,
        tool_name: str,
        arguments: dict[str, Any],
    ) -> ApprovalRecordView:
        """Atomically verify and consume a single-use, time-bounded approval token."""
        expected_hash = canonical_args_hash(tool_name, arguments)
        now = utc_now()
        with self._session() as db:
            stmt = select(ApprovalRequestRow).where(ApprovalRequestRow.approval_token == approval_token)
            row = db.scalars(stmt).first()
            if row is None:
                raise PermissionError("Invalid or unknown approval token")
            if row.status != ApprovalStatus.APPROVED.value:
                raise PermissionError(f"Approval token is not in approved state (status={row.status})")
            if row.token_used:
                raise PermissionError("Approval token has already been consumed (replay blocked)")
            if row.token_expires_at is not None:
                expires = (
                    row.token_expires_at.replace(tzinfo=timezone.utc)
                    if row.token_expires_at.tzinfo is None
                    else row.token_expires_at
                )
                if now > expires:
                    raise PermissionError("Approval token has expired (TTL exceeded)")
            if row.tool_name != tool_name or row.args_hash != expected_hash:
                raise PermissionError("Approval token does not match requested tool or arguments")
            expected_sig = sign_approval_token(row.id, row.args_hash, self.approval_secret)
            if not hmac.compare_digest(expected_sig, approval_token):
                raise PermissionError("Approval token signature verification failed")

            # Atomic conditional consume prevents concurrent double-execution (TOCTOU safe)
            consume_stmt = (
                update(ApprovalRequestRow)
                .where(
                    ApprovalRequestRow.id == row.id,
                    ApprovalRequestRow.status == ApprovalStatus.APPROVED.value,
                    ApprovalRequestRow.token_used.is_(False),
                )
                .values(token_used=True, updated_at=now)
            )
            res = db.execute(consume_stmt)
            if res.rowcount != 1:
                db.rollback()
                raise PermissionError("Approval token has already been consumed (replay blocked)")
            db.commit()
            db.refresh(row)
            return self._to_approval_view(row)

    def mark_approval_executed(
        self,
        approval_id: str,
        *,
        success: bool,
        result: dict[str, Any],
    ) -> ApprovalRecordView:
        with self._session() as db:
            row = db.get(ApprovalRequestRow, approval_id)
            if row is None:
                raise KeyError(f"Approval {approval_id} not found")
            row.status = ApprovalStatus.EXECUTED.value if success else ApprovalStatus.FAILED.value
            row.execution_result_json = json.dumps(result, default=str)
            row.updated_at = utc_now()
            db.commit()
            db.refresh(row)
            return self._to_approval_view(row)

    # --- Audit Logs ---
    def record_audit(
        self,
        *,
        run_id: str,
        session_id: str,
        event_type: str,
        actor_id: str,
        actor_role: str,
        status: str,
        tool_name: str | None = None,
        payload: dict[str, Any] | None = None,
        input_tokens: int = 0,
        output_tokens: int = 0,
        latency_ms: float = 0.0,
        estimated_cost_usd: float = 0.0,
    ) -> AuditLogView:
        row = AuditLogRow(
            run_id=run_id,
            session_id=session_id,
            event_type=event_type,
            actor_id=actor_id,
            actor_role=actor_role,
            tool_name=tool_name,
            status=status,
            payload_json=json.dumps(payload or {}, default=str),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            latency_ms=latency_ms,
            estimated_cost_usd=estimated_cost_usd,
        )
        with self._session() as db:
            db.add(row)
            db.commit()
            db.refresh(row)
            return self._to_audit_view(row)

    def list_audit_logs(self, limit: int = 50, run_id: str | None = None) -> list[AuditLogView]:
        with self._session() as db:
            stmt = select(AuditLogRow).order_by(desc(AuditLogRow.id)).limit(limit)
            if run_id:
                stmt = stmt.where(AuditLogRow.run_id == run_id)
            rows = db.scalars(stmt).all()
            return [self._to_audit_view(r) for r in rows]

    # --- Public Source Normalization Cache ---
    def get_cached_public_source(self, source_key: str) -> dict[str, Any] | None:
        with self._session() as db:
            row = db.get(PublicSourceCacheRow, source_key)
            if row is None:
                return None
            return {
                "source_key": row.source_key,
                "source_url": row.source_url,
                "raw_sha256": row.raw_sha256,
                "items": json.loads(row.items_json),
                "fetched_at": row.fetched_at,
            }

    def upsert_cached_public_source(
        self,
        *,
        source_key: str,
        source_url: str,
        raw_sha256: str,
        items: list[dict[str, Any]],
    ) -> datetime:
        now = utc_now()
        with self._session() as db:
            row = db.get(PublicSourceCacheRow, source_key)
            if row is None:
                row = PublicSourceCacheRow(
                    source_key=source_key,
                    source_url=source_url,
                    raw_sha256=raw_sha256,
                    items_json=json.dumps(items, default=str),
                    fetched_at=now,
                )
                db.add(row)
            else:
                row.source_url = source_url
                row.raw_sha256 = raw_sha256
                row.items_json = json.dumps(items, default=str)
                row.fetched_at = now
            db.commit()
            return now

    def summary_metrics(self) -> dict[str, Any]:
        with self._session() as db:
            logs = db.scalars(select(AuditLogRow)).all()
            approvals = db.scalars(select(ApprovalRequestRow)).all()
            runs = [r for r in logs if r.event_type == "run_completed"]
            guardrail_blocks = [r for r in logs if r.event_type == "guardrail_triggered"]
            total_cost = round(sum(r.estimated_cost_usd for r in runs), 6)
            total_tokens = sum(r.input_tokens + r.output_tokens for r in runs)
            avg_latency = (
                round(sum(r.latency_ms for r in runs) / len(runs), 2) if runs else 0.0
            )
            return {
                "total_runs": len(runs),
                "total_tokens": total_tokens,
                "total_estimated_cost_usd": total_cost,
                "avg_latency_ms": avg_latency,
                "guardrail_blocks": len(guardrail_blocks),
                "approvals_pending": sum(1 for a in approvals if a.status == "pending"),
                "approvals_executed": sum(1 for a in approvals if a.status == "executed"),
                "approvals_rejected": sum(1 for a in approvals if a.status == "rejected"),
            }

    @staticmethod
    def _to_approval_view(row: ApprovalRequestRow) -> ApprovalRecordView:
        return ApprovalRecordView(
            id=row.id,
            run_id=row.run_id,
            session_id=row.session_id,
            tool_name=row.tool_name,
            arguments=json.loads(row.arguments_json),
            reason=row.reason,
            risk_level=RiskLevel(row.risk_level),
            status=ApprovalStatus(row.status),
            requested_by=row.requested_by,
            decided_by=row.decided_by,
            decision_note=row.decision_note,
            execution_result=(
                json.loads(row.execution_result_json) if row.execution_result_json else None
            ),
            created_at=row.created_at or datetime.now(timezone.utc),
            updated_at=row.updated_at or datetime.now(timezone.utc),
        )

    @staticmethod
    def _to_audit_view(row: AuditLogRow) -> AuditLogView:
        return AuditLogView(
            id=row.id,
            run_id=row.run_id,
            session_id=row.session_id,
            event_type=row.event_type,
            actor_id=row.actor_id,
            actor_role=row.actor_role,
            tool_name=row.tool_name,
            status=row.status,
            payload=json.loads(row.payload_json),
            input_tokens=row.input_tokens,
            output_tokens=row.output_tokens,
            latency_ms=row.latency_ms,
            estimated_cost_usd=row.estimated_cost_usd,
            created_at=row.created_at or datetime.now(timezone.utc),
        )

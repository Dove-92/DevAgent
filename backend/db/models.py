"""Three business tables; UUIDs are generated in Python, not by an extension."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, MetaData, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, validates


class Base(DeclarativeBase):
    metadata = MetaData(schema="public")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("username", name="uq_users_username"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    username: Mapped[str] = mapped_column(String(64))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    repositories: Mapped[list[Repository]] = relationship(back_populates="owner", passive_deletes=True, lazy="raise")
    reports: Mapped[list[Report]] = relationship(back_populates="user", passive_deletes=True, lazy="raise")


class Repository(Base):
    __tablename__ = "repositories"
    __table_args__ = (
        UniqueConstraint("owner_id", "alias", name="uq_repositories_owner_alias"),
        CheckConstraint("index_status IN ('not_indexed','indexing','ready','failed')", name="ck_repositories_index_status"),
        CheckConstraint("index_status <> 'ready' OR (indexed_commit IS NOT NULL AND length(indexed_commit) > 0)", name="ck_repositories_ready_commit"),
        CheckConstraint("jsonb_typeof(source_metadata) = 'object'", name="ck_repositories_source_metadata"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", name="fk_repositories_owner", ondelete="RESTRICT"))
    alias: Mapped[str] = mapped_column(String(80))
    root_path: Mapped[str] = mapped_column(Text)
    source_url: Mapped[str | None] = mapped_column(Text)
    source_metadata: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    index_status: Mapped[str] = mapped_column(Text, server_default=text("'not_indexed'"))
    indexed_commit: Mapped[str | None] = mapped_column(String(64))
    indexed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())

    owner: Mapped[User] = relationship(back_populates="repositories", lazy="raise")
    reports: Mapped[list[Report]] = relationship(back_populates="repository", passive_deletes=True, lazy="raise")

    @validates("root_path")
    def normalize_root_path(self, key: str, value: str) -> str:
        path = Path(value)
        if not path.is_absolute():
            raise ValueError("repository root must be an absolute path")
        return str(path.resolve())


class Report(Base):
    __tablename__ = "reports"
    __table_args__ = (
        CheckConstraint("task_type IN ('auto','code_review','repo_qa','test_gen','bug_locator','clarify','general')", name="ck_reports_task_type"),
        CheckConstraint("status IN ('processing','done','partial','failed','interrupted')", name="ck_reports_status"),
        CheckConstraint("(status = 'processing' AND finished_at IS NULL) OR (status <> 'processing' AND finished_at IS NOT NULL)", name="ck_reports_finished_at"),
        CheckConstraint("status NOT IN ('done','partial') OR result IS NOT NULL", name="ck_reports_result_required"),
        CheckConstraint("status NOT IN ('failed','interrupted') OR (error_code IS NOT NULL AND length(trim(error_code)) > 0)", name="ck_reports_error_required"),
        CheckConstraint("jsonb_typeof(input) = 'object'", name="ck_reports_input_object"),
        CheckConstraint("result IS NULL OR jsonb_typeof(result) = 'object'", name="ck_reports_result_object"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("public.users.id", name="fk_reports_user", ondelete="RESTRICT"))
    repo_id: Mapped[UUID | None] = mapped_column(ForeignKey("public.repositories.id", name="fk_reports_repository", ondelete="RESTRICT"))
    session_id: Mapped[UUID] = mapped_column(default=uuid4)
    task_type: Mapped[str] = mapped_column(Text, server_default=text("'auto'"))
    status: Mapped[str] = mapped_column(Text, server_default=text("'processing'"))
    input: Mapped[dict] = mapped_column(JSONB(none_as_null=True), default=dict, server_default=text("'{}'::jsonb"))
    result: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="reports", lazy="raise")
    repository: Mapped[Repository | None] = relationship(back_populates="reports", lazy="raise")


Index("idx_reports_user_created", Report.user_id, Report.created_at.desc())
Index("idx_reports_repo_created", Report.repo_id, Report.created_at.desc())

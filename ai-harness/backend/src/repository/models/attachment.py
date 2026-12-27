"""Вложения задачи (СТ FNR-22 4.3.1): загруженный файл или путь на устройстве,
вне git. Версии — копии содержимого в хранилище конвейера
(.harness/attachments/<код>/<имя>/v<N>/); агенты и проверки читают только их."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    Text,
    UniqueConstraint,
    false,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from repository.models.base import Base

SOURCE_KINDS = ("upload", "path")
READABILITY = ("full", "partial", "none")


class TaskAttachment(Base):
    __tablename__ = "task_attachment"
    __table_args__ = (
        CheckConstraint("source_kind IN ('upload','path')", name="ck_task_attachment_source_kind"),
        CheckConstraint(
            "readability IN ('full','partial','none')", name="ck_task_attachment_readability"
        ),
        UniqueConstraint("task_id", "name", name="uq_task_attachment_task_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("task.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(Text)  # короткое имя для ссылок {att:<name>}
    description: Mapped[str] = mapped_column(Text)
    source_kind: Mapped[str] = mapped_column(Text)
    source_path: Mapped[str | None] = mapped_column(Text)
    include_mask: Mapped[str | None] = mapped_column(Text)  # JSON-список шаблонов
    is_reference: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    readability: Mapped[str] = mapped_column(Text)
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TaskAttachmentVersion(Base):
    __tablename__ = "task_attachment_version"
    __table_args__ = (
        UniqueConstraint(
            "attachment_id", "version", name="uq_task_attachment_version_attachment_version"
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("task_attachment.id", ondelete="CASCADE")
    )
    version: Mapped[int] = mapped_column(Integer)
    fingerprint: Mapped[str] = mapped_column(Text)
    stored_path: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

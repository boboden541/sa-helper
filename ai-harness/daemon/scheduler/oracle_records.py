"""Запись оракулов прогона в реестры (0021): доказательства (claims) и
неизвестности. Отдельный миксин — лимит 800 строк на файл (проверка длины
барьера)."""

from __future__ import annotations

from pathlib import Path

import sqlalchemy as sa
from domain.verification.citations import (
    STATUS_MISMATCH,
    STATUS_UNVERIFIED,
    STATUS_VERIFIED,
    record_refs,
    verify_claims,
)
from repository.models import TaskClaim, Unknown

from daemon.scheduler.helpers import _chronicle

# FNR-22 4.1.5: стадии, на которых утверждение «проверено» требует ссылки на
# результат проверки (отчёты ревью и тестирования)
STRICT_STAGE_KINDS = frozenset({"review", "acceptance"})
STRICT_ARTIFACTS = frozenset({"review_report", "qa_report"})


def strict_claims(stage_kind: str | None, artifact_kind: str | None = None) -> bool:
    return stage_kind in STRICT_STAGE_KINDS or artifact_kind in STRICT_ARTIFACTS


class OracleRecordsMixin:
    async def _record_claims(
        self, session, task, run_id, report, cwd: str | None, stage_kind: str | None = None
    ) -> dict:
        """Проверка доказательств отчёта программой: file:line по рабочей копии,
        check:/artifact: — по реестрам (FNR-22 4.1.5); на ревью и тестировании
        утверждение о выполненной проверке без ссылки на результат — расхождение."""
        if not report.claims:
            return {}
        from usecase.task.record_refs import resolve_record_refs

        records = await resolve_record_refs(session, task, record_refs(report.claims))
        strict = strict_claims(stage_kind, getattr(report, "artifact_kind", None))
        verifications = (
            verify_claims(report.claims, Path(cwd), records=records, strict=strict) if cwd else []
        )
        counts = {STATUS_VERIFIED: 0, STATUS_MISMATCH: 0, STATUS_UNVERIFIED: 0}
        if not verifications and report.claims:
            # каталога нет — проверить нельзя; честно: непроверено
            for raw in report.claims:
                counts[STATUS_UNVERIFIED] += 1
                session.add(
                    TaskClaim(
                        task_id=task.id,
                        run_id=run_id,
                        text=str(raw.get("text") or "")[:2000],
                        confidence=str(raw.get("confidence") or "inferred"),
                        evidence=raw.get("evidence") or [],
                        verification=[],
                        status=STATUS_UNVERIFIED,
                    )
                )
        for v in verifications:
            counts[v.status] += 1
            session.add(
                TaskClaim(
                    task_id=task.id,
                    run_id=run_id,
                    text=v.text,
                    confidence=v.confidence,
                    evidence=list(v.evidence),
                    verification=[{"ref": c.ref, "ok": c.ok, "detail": c.detail} for c in v.checks],
                    status=v.status,
                )
            )
        if counts[STATUS_MISMATCH]:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Доказательства: {counts[STATUS_MISMATCH]} утверждений с битыми ссылками "
                    f"(подтверждено {counts[STATUS_VERIFIED]}, без ссылок "
                    f"{counts[STATUS_UNVERIFIED]}) — переход вперёд заблокирован",
                )
            )
        elif counts[STATUS_VERIFIED]:
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Доказательства подтверждены программой: {counts[STATUS_VERIFIED]} "
                    "утверждений",
                )
            )
        return counts

    def _resolve_records_factory(self, task, stage_kind: str | None):
        """resolve_records(claims) для самопроверки verify_claims (FNR-22 4.1.5):
        резолв check:/artifact: по реестрам и строгий режим стадии — агент видит
        то же, что демон проверит после отчёта."""
        maker = self._maker

        async def resolve_records(claims: list) -> dict:
            from repository.models import Task
            from sqlalchemy import select
            from usecase.task.record_refs import resolve_record_refs

            async with maker() as s:
                fresh = (await s.execute(select(Task).where(Task.id == task.id))).scalar_one()
                records = await resolve_record_refs(s, fresh, record_refs(claims))
            return {"records": records, "strict": strict_claims(stage_kind)}

        return resolve_records

    async def _record_unknowns(self, session, task, run_id, report) -> int:
        """Реестр неизвестностей: upsert по нормализованному тексту вопроса."""
        if not report.unknowns:
            return 0
        changed = 0
        items = report.unknowns
        if any(not isinstance(i, dict) or "question_hash" not in i for i in items):
            # отчёт собран вручную (тест/легаси-раннер): нормализуем как контракт
            from domain.verification.citations import parse_unknowns

            items = parse_unknowns(items)
        for item in items:
            item_hash = item.get("question_hash") or ""
            if not item_hash and item.get("id"):
                if item.get("status") != "resolved":
                    continue  # id без закрытия — нечего применять
                # закрытие по короткому id (U-xxxxxxxx из контекста/отказа):
                # агент не мог воспроизвести полный текст записи для хэша
                # закрытие по короткому id (U-xxxxxxxx из контекста/отказа):
                # агент не мог воспроизвести полный текст записи для хэша
                prefix = str(item["id"]).removeprefix("U-")
                matches = (
                    (
                        await session.execute(
                            sa.select(Unknown)
                            .where(
                                Unknown.task_id == task.id,
                                Unknown.question_hash.like(prefix + "%"),
                            )
                            .limit(2)
                        )
                    )
                    .scalars()
                    .all()
                )
                if len(matches) == 1:
                    item = {**item, "question_hash": matches[0].question_hash}
                    item_hash = matches[0].question_hash
                else:
                    session.add(
                        _chronicle(
                            task.id,
                            "agent",
                            f"Неизвестность {item['id']}: "
                            + (
                                "id неоднозначен — закрой полным текстом"
                                if matches
                                else "id не найден"
                            ),
                        )
                    )
                    continue
            existing = (
                await session.execute(
                    sa.select(Unknown).where(
                        Unknown.task_id == task.id, Unknown.question_hash == item_hash
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    Unknown(
                        task_id=task.id,
                        run_id=run_id,
                        question=item["question"],
                        question_hash=item["question_hash"],
                        severity=item["severity"],
                        status=item["status"],
                        probes=item["probes"],
                        evidence_for=item["evidence_for"],
                        evidence_against=item["evidence_against"],
                        resolution=item["resolution"],
                    )
                )
                changed += 1
            else:
                existing.run_id = run_id
                existing.severity = item["severity"]
                existing.probes = item["probes"]
                existing.evidence_for = item["evidence_for"]
                existing.evidence_against = item["evidence_against"]
                if item["status"] == "resolved" and item["resolution"]:
                    existing.status = "resolved"
                    existing.resolution = item["resolution"]
                    changed += 1
        if changed:
            open_high = (
                await session.execute(
                    sa.select(sa.func.count())
                    .select_from(Unknown)
                    .where(
                        Unknown.task_id == task.id,
                        Unknown.status != "resolved",
                        Unknown.severity.in_(("high", "critical")),
                    )
                )
            ).scalar_one()
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Неизвестности: {changed} записей обновлено; открытых высокой "
                    f"важности — {open_high} (закрывают done, пока их не снимут)",
                )
            )
        return changed

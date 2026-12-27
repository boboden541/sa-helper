"""FNR-22 4.1.5: утверждения о проверках — только со ссылкой на результат.

Доказательство «check:<пачка>[/<проверка>]» и «artifact:<вид>/v<N>» резолвится по
реестрам (задача, её история, дети истории); красный результат — расхождение.
На ревью и тестировании «проверено/пройдено/валидна» со ссылкой на строку
документа — не доказательство. ПСИ не утверждает автоматическую проверку без
ссылки на зелёную пачку."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from domain.model.validators import DomainError
from domain.verification.citations import (
    STATUS_MISMATCH,
    STATUS_VERIFIED,
    is_verification_claim,
    parse_record_ref,
    record_refs,
    verify_claims,
)
from repository.models import Task, TaskArtifact, TaskCheck, User
from usecase.task.create_task import create_task
from usecase.task.record_refs import resolve_record_refs

from tests.backend.test_journal_stage5 import _inp, _task


async def _batch(session, task_id, rows: list[tuple[str, bool]]) -> uuid.UUID:
    batch = uuid.uuid4()
    for check, passed in rows:
        session.add(
            TaskCheck(
                task_id=task_id,
                batch_id=batch,
                origin="daemon",
                check=check,
                title=check,
                passed=passed,
            )
        )
    await session.flush()
    return batch


def _ref(batch: uuid.UUID, check: str | None = None) -> str:
    return f"check:{str(batch)[:8]}" + (f"/{check}" if check else "")


def test_record_ref_forms_and_markers():
    assert parse_record_ref("check:1a2b3c4d/lint") == {
        "kind": "check",
        "ref": "check:1a2b3c4d/lint",
        "batch": "1a2b3c4d",
        "check": "lint",
    }
    assert parse_record_ref("`artifact:qa_report/v2`")["version"] == 2
    assert parse_record_ref("backend/x.py:12") is None
    assert record_refs([{"text": "t", "evidence": ["a.py:1", "check:abcd1234"]}]) == [
        "check:abcd1234"
    ]
    assert is_verification_claim("ПСИ v3 актуальна и валидна")
    assert is_verification_claim("сверка стилей выполнена автоматом")
    assert is_verification_claim("гейты зелёные")
    assert not is_verification_claim("не проверено в браузере")
    assert not is_verification_claim("эндпоинт добавлен")


def test_psi_line_reference_is_not_proof(tmp_path: Path):
    """AC-4.1.5.1: «ПСИ валидна» со ссылкой на строку ПСИ — не доказательство
    проверки в строгом режиме (ревью/тестирование); вне строгого — как прежде."""
    (tmp_path / "psi.md").write_text("# ПСИ v3\n68 пунктов\n", encoding="utf-8")
    claim = [{"text": "ПСИ v3 актуальна и валидна: 68 пунктов", "evidence": ["psi.md:2"]}]
    [strict] = verify_claims(claim, tmp_path, strict=True)
    assert strict.status == STATUS_MISMATCH
    assert "check:" in strict.checks[-1].detail
    [loose] = verify_claims(claim, tmp_path)
    assert loose.status == STATUS_VERIFIED


async def test_check_and_artifact_refs_resolve(session, actor_id, tmp_path):
    """AC-4.1.5.2: ссылка на зелёную пачку подтверждается, на красную — расхождение;
    чужая пачка не находится; пачка истории видна ребёнку; артефакт — по версии."""
    actor = await session.get(User, actor_id)
    story = await create_task(session, actor, _inp(type_key="story", title="История"))
    story_row = (await session.execute(sa.select(Task).where(Task.code == story.code))).scalar_one()
    child = await _task(session, actor_id)
    child.story_id = story_row.id
    other = await _task(session, actor_id, title="Чужая")
    green = await _batch(session, child.id, [("lint", True), ("e2e", True)])
    red = await _batch(session, child.id, [("lint", True), ("e2e", False)])
    story_batch = await _batch(session, story_row.id, [("visual", True)])
    foreign = await _batch(session, other.id, [("lint", True)])
    session.add(
        TaskArtifact(
            task_id=child.id, kind="qa_report", version=1, body_md="x", created_by=actor.id
        )
    )
    await session.flush()

    claims = [
        {"text": "проверки пройдены", "evidence": [_ref(green)]},
        {"text": "e2e пройдены", "evidence": [_ref(red)]},
        {"text": "lint пройден", "evidence": [_ref(red, "lint")]},
        {"text": "нет такой проверки — пройдена", "evidence": [_ref(green, "nope")]},
        {"text": "чужая пачка зелёная", "evidence": [_ref(foreign)]},
        {"text": "вид истории проверен", "evidence": [_ref(story_batch)]},
        {"text": "отчёт QA есть — проверено", "evidence": ["artifact:qa_report/v1"]},
        {"text": "отчёт v9 проверен", "evidence": ["artifact:qa_report/v9"]},
    ]
    records = await resolve_record_refs(session, child, record_refs(claims))
    result = {v.text: v for v in verify_claims(claims, tmp_path, records=records, strict=True)}
    assert result["проверки пройдены"].status == STATUS_VERIFIED
    assert result["e2e пройдены"].status == STATUS_MISMATCH
    assert "e2e" in result["e2e пройдены"].checks[0].detail
    assert result["lint пройден"].status == STATUS_VERIFIED
    assert result["нет такой проверки — пройдена"].status == STATUS_MISMATCH
    assert result["чужая пачка зелёная"].status == STATUS_MISMATCH
    assert result["вид истории проверен"].status == STATUS_VERIFIED
    assert result["отчёт QA есть — проверено"].status == STATUS_VERIFIED
    assert result["отчёт v9 проверен"].status == STATUS_MISMATCH


def _psi(expected: str) -> list[dict]:
    return [{"heading": "Вид", "items": [{"action": "Сверить экраны", "expected": expected}]}]


async def test_psi_rejects_unlinked_automated_claim(session, actor_id):
    """AC-4.1.5.3: «сверка выполнена автоматом» без ссылки на пачку истории —
    отказ регистрации; со ссылкой на зелёную пачку — принято; на красную — отказ."""
    from usecase.story.psi import create_version

    actor = await session.get(User, actor_id)
    story = await create_task(session, actor, _inp(type_key="story", title="История ПСИ"))
    story_row = (await session.execute(sa.select(Task).where(Task.code == story.code))).scalar_one()
    phrase = "Грубых расхождений нет (точная сверка вычисленными стилями выполнена автоматом)."
    with pytest.raises(DomainError, match="без ссылки на её результат"):
        await create_version(session, story.code, actor, _psi(phrase))
    red = await _batch(session, story_row.id, [("visual", False)])
    with pytest.raises(DomainError, match="не пройдено"):
        await create_version(
            session, story.code, actor, _psi(phrase.replace(").", f", {_ref(red)})."))
        )
    green = await _batch(session, story_row.id, [("visual", True)])
    version = await create_version(
        session, story.code, actor, _psi(phrase.replace(").", f", {_ref(green)})."))
    )
    assert version == 1
    # обычный шаг ПСИ без утверждений об автоматической проверке — как прежде
    assert await create_version(session, story.code, actor, _psi("Появилась плашка")) == 2

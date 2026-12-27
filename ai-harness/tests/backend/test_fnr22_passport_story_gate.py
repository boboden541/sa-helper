"""FNR-22 4.2.1 (паспорт проверки проекта) и 4.2.5 (гейт истории перед ПСИ,
блок «Автоматические проверки истории» в ПСИ) — бэкенд-часть."""

from __future__ import annotations

import json
import uuid

import pytest
import sqlalchemy as sa
from infrastructure.passport import (
    NO_PASSPORT,
    PassportError,
    load_passport,
    parse_passport,
    passport_problem,
    passport_state,
    render,
    stand_values,
)
from repository.models import Chronicle, Task, TaskCheck, User
from usecase.story.mirror import recompute_story_mirroring
from usecase.story.story_pack import (
    PENDING_CHECK,
    STORY_BRANCH_LABEL,
    premerge_label,
    story_pack_state,
    strip_pack_block,
)
from usecase.task.create_task import create_task

from tests.backend.test_mirroring import _inp, _refresh, _status, _story

BASE = {"start": "true", "stop": "true", "health": "", "urls": {"web": "http://w"}}


def _write_passport(root, data) -> None:
    (root / ".harness").mkdir(parents=True, exist_ok=True)
    (root / ".harness" / "passport.json").write_text(json.dumps(data), encoding="utf-8")


# ---------- паспорт ----------


def test_passport_defaults_and_required_fields():
    p = parse_passport(BASE)
    assert p.viewports == (1440, 980) and p.themes == ("light",)
    assert p.start_timeout_sec == 300 and p.auth_mode == "none" and p.ui_mask is None
    for key in ("start", "stop", "health", "urls"):
        broken = {k: v for k, v in BASE.items() if k != key}
        with pytest.raises(PassportError, match=key):
            parse_passport(broken)
    with pytest.raises(PassportError, match="secret_key"):
        parse_passport({**BASE, "auth": {"mode": "form"}})


@pytest.mark.parametrize(
    "extra",
    [
        {"auth": {"mode": "form", "secret_key": "stand.login", "password": "123"}},
        {"auth": {"mode": "token", "secret_key": "k", "token": "abc"}},
        {"urls": {"api": "http://admin:secret@host:8000"}},
        {"api_key": "sk-1"},
    ],
)
def test_passport_with_secret_value_is_rejected(tmp_path, extra):
    """AC-4.2.1.3: паспорт со значением учётных данных отклоняется."""
    _write_passport(tmp_path, {**BASE, **extra})
    with pytest.raises(PassportError, match="секрет в паспорте"):
        load_passport(tmp_path)
    assert "секрет в паспорте" in passport_problem(tmp_path)
    assert passport_state(tmp_path)["state"] == "error"


def test_passport_secret_key_name_is_allowed(tmp_path):
    _write_passport(tmp_path, {**BASE, "auth": {"mode": "form", "secret_key": "stand.login"}})
    p = load_passport(tmp_path)
    assert p.auth_mode == "form" and p.auth_secret_key == "stand.login"
    assert passport_problem(tmp_path) is None
    assert passport_state(tmp_path) == {
        "state": "filled",
        "start": "true",
        "auth": "form",
        "seed": None,
        "urls": {"web": "http://w"},
        "viewports": [1440, 980],
        "themes": ["light"],
    }


def test_missing_passport_state(tmp_path):
    assert load_passport(tmp_path) is None
    assert passport_problem(tmp_path) == NO_PASSPORT
    assert passport_state(tmp_path)["state"] == "missing"


def test_placeholders_from_stand_profile(tmp_path):
    (tmp_path / ".env.stand.ah12").write_text("AH_BACKEND_PORT=21500\n", encoding="utf-8")
    p = parse_passport(
        {
            **BASE,
            "env_file": ".env.stand.{code_lc}",
            "urls": {"api": "http://h:{env.AH_BACKEND_PORT}"},
            "health": "{api}/healthz",
        }
    )
    values = stand_values(p, tmp_path, "AH-12")
    assert values["api"] == "http://h:21500"
    assert render(p.health, values) == "http://h:21500/healthz"
    assert render("{unknown} {code}", values) == "{unknown} AH-12"


def test_repo_passport_of_ai_harness_is_valid():
    """Паспорт AI-Harness в репозитории принимается (Т6 п. 6)."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    p = load_passport(root)
    assert p is not None and "sandbox.sh stand up {code}" in p.start
    assert p.themes == ("light", "dark") and p.ui_mask == ("ai-harness/frontend/**",)


async def test_ui_mask_from_passport_overrides_setting(session, tmp_path):
    from usecase.task.verify_stamp import UI_MASK_DEFAULT, ui_mask

    assert await ui_mask(session, str(tmp_path)) == UI_MASK_DEFAULT
    _write_passport(tmp_path, {**BASE, "ui_mask": ["web/**"]})
    assert await ui_mask(session, str(tmp_path)) == ("web/**",)


# ---------- гейт истории перед ПСИ ----------


async def _pack(session, story_id, label, rows, meta=None) -> uuid.UUID:
    batch = uuid.uuid4()
    for check, passed, unknowns in rows:
        session.add(
            TaskCheck(
                task_id=story_id,
                batch_id=batch,
                origin="daemon",
                check=check,
                title=check,
                passed=passed,
                unknowns=unknowns,
                artifacts=meta,
                batch_label=label,
            )
        )
    await session.commit()
    return batch


async def _story_with_done_child(session, actor_id) -> Task:
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    child = await create_task(session, actor, _inp(story_code=story.code))
    await _status(session, child.code, "in_progress")
    assert await recompute_story_mirroring(session, story) == "M1"
    story = await _refresh(session, story)
    await _status(session, child.code, "done")
    return story


async def test_red_story_pack_holds_transition_to_psi(session, actor_id):
    """AC-4.2.5.2: история с красной последней пачкой не переходит к ПСИ; зелёная
    пачка ветки истории открывает M2. Неизвестность и «исполняется» — не зелёные."""
    story = await _story_with_done_child(session, actor_id)
    await _pack(session, story.id, STORY_BRANCH_LABEL, [("a", True, None), ("b", False, None)])
    assert (await story_pack_state(session, story.id)).startswith("red:")
    assert await recompute_story_mirroring(session, story) is None
    story = await _refresh(session, story)
    assert story.status_key == "in_progress"
    await _pack(session, story.id, STORY_BRANCH_LABEL, [("a", True, None), ("b", True, ["стенд"])])
    assert await recompute_story_mirroring(session, story) is None, "неизвестность не зелёная"
    await _pack(
        session,
        story.id,
        STORY_BRANCH_LABEL,
        [(PENDING_CHECK, False, ["исполняется"])],
        {"pending": True, "head": "x"},
    )
    assert (await story_pack_state(session, story.id)).startswith("pending:")
    assert await recompute_story_mirroring(session, story) is None
    # зелёная пачка предварительного слияния гейт не открывает — только ветка истории
    await _pack(session, story.id, premerge_label("AH-9"), [("a", True, None)])
    assert await recompute_story_mirroring(session, story) is None
    await _pack(session, story.id, STORY_BRANCH_LABEL, [("a", True, None), ("b", True, None)])
    assert await recompute_story_mirroring(session, story) == "M2"
    story = await _refresh(session, story)
    assert story.status_key == "qa_ready"


async def test_story_without_pack_moves_as_before_with_note(session, actor_id):
    """4.2.5 п. 7: истории без пакета приёмки — гейт как раньше + запись в хронику."""
    story = await _story_with_done_child(session, actor_id)
    assert await story_pack_state(session, story.id) == "absent"
    assert await recompute_story_mirroring(session, story) == "M2"
    notes = (
        (
            await session.execute(
                sa.select(Chronicle.message).where(
                    Chronicle.task_id == story.id, Chronicle.rule_code == "STORY_PACK"
                )
            )
        )
        .scalars()
        .all()
    )
    assert notes and "отсутствует" in notes[0]


async def test_premerge_batches_do_not_feed_story_gates(session, actor_id):
    """Пачки предварительного слияния — про вливание ребёнка, не про саму историю."""
    from usecase.task.gates import latest_batch_verdict, load_oracle_gate_data

    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    await _pack(session, story.id, STORY_BRANCH_LABEL, [("a", True, None)])
    await _pack(session, story.id, premerge_label("AH-7"), [("a", False, None)])
    failed, *_rest = await load_oracle_gate_data(session, story)
    assert failed == ()
    assert (await latest_batch_verdict(session, story.id))[0] == "green"


# ---------- блок ПСИ ----------


async def test_psi_gets_daemon_block_from_latest_story_pack(session, actor_id, monkeypatch):
    """AC-4.2.5.3: зарегистрированная ПСИ содержит блок результатов пакета,
    вставленный конвейером; блок, написанный составителем, заменяется."""
    from usecase.story import psi as psi_uc

    saved: list[str] = []

    async def fake_save(_session, _story, md):
        saved.append(md)
        return "psi.md"

    monkeypatch.setattr(psi_uc, "save_psi_file", fake_save)
    actor = await session.get(User, actor_id)
    story = await _story(session, actor)
    batch = await _pack(
        session,
        story.id,
        STORY_BRANCH_LABEL,
        [("board", True, None), ("card", False, None)],
        {"criterion": "AC истории 1"},
    )
    preamble = (
        "Вступление составителя.\n\n## Автоматические проверки истории\n\n"
        "Все проверки пройдены (сверка выполнена автоматом)."
    )
    sections = [{"heading": "Вид", "items": [{"action": "Открыть доску", "expected": "Доска"}]}]
    await psi_uc.create_version(session, story.code, actor, sections, preamble)
    md = saved[-1]
    assert "Вступление составителя." in md
    assert "сверка выполнена автоматом" not in md, "блок составителя снят"
    assert "## Автоматические проверки истории" in md
    assert f"check:{str(batch)[:8]}" in md and "пройдено 1 из 2" in md
    assert "- ✓ board — AC истории 1" in md and "- ✗ card" in md


def test_strip_pack_block_keeps_other_sections():
    text = "A\n\n## Автоматические проверки истории\nx\ny\n## Дальше\nz"
    assert strip_pack_block(text) == "A\n\n## Дальше\nz"
    assert strip_pack_block(None) is None


# ---------- публикация схемы истории ----------


async def test_publish_story_flow_adds_pack_gate_idempotently(session):
    """Скрипт выкатки: снимает предикат с текущей версии (как в живой базе до
    FNR-22), устаревший черновик удаляется, новая версия публикуется с гейтом;
    повтор — ничего не делает."""
    from domain.transition.graph import invalidate_cache
    from repository.models import FlowTransition, FlowVersion, TaskType
    from usecase.settings import flow as flow_uc

    from db.seeds.fnr22_story_flow import PREDICATE, apply

    current = await flow_uc.get_current(session, "story")
    for edge in (
        await session.execute(
            sa.select(FlowTransition).where(
                FlowTransition.flow_version_id == current.id, FlowTransition.rule_code == "M2"
            )
        )
    ).scalars():
        edge.when = [w for w in edge.when if w != PREDICATE]
    ttype = (await session.execute(sa.select(TaskType).where(TaskType.key == "story"))).scalar_one()
    old_draft = (
        await session.execute(
            sa.select(FlowVersion).where(
                FlowVersion.task_type_id == ttype.id, FlowVersion.is_published.is_(False)
            )
        )
    ).scalar_one_or_none()
    if old_draft is None:
        session.add(
            FlowVersion(
                task_type_id=ttype.id,
                version=0,
                is_current=False,
                is_published=False,
                created_by=current.created_by,
            )
        )
    await session.commit()
    invalidate_cache()
    note = await apply(session, dry_run=True)
    assert "будет опубликована" in note
    note = await apply(session)
    assert "опубликована" in note and "устаревший черновик" in note
    invalidate_cache()
    new = await flow_uc.get_current(session, "story")
    assert new.version > current.version
    whens = (
        (
            await session.execute(
                sa.select(FlowTransition.when).where(
                    FlowTransition.flow_version_id == new.id, FlowTransition.rule_code == "M2"
                )
            )
        )
        .scalars()
        .all()
    )
    assert whens and all(PREDICATE in w for w in whens)
    assert "ничего не делаю" in await apply(session)

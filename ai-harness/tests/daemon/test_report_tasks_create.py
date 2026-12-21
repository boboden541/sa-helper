"""AH-195: применение блока tasks_create отчёта — дети истории создаются демоном.

AC-T2-1 — дети сразу todo (минуя pending), коды — очередные номера проекта;
AC-T2-2 — повторное применение не создаёт дублей (пропуск по нормализованному title);
AC-T2-3 — ref_version истории растёт на число созданных детей, события REF в хронике;
AC-T2-4 — не-история игнорирует блок с записью в хронику;
изоляция отказов элементов (битый priority, неизвестный type_key); длинный
title обрезается (фикс AH-278); вердикт ПСИ-ревизии применяется из отчёта.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Chronicle, Project, Task, User
from sqlalchemy.dialects.postgresql import insert as pg_insert

from daemon.runner import agent_runner as ar
from daemon.scheduler.scheduler import Daemon
from tests.daemon.test_heartbeat_retry import _maker, _ready_task


async def _ready_story(_test_db, status: str = "todo", priority: str = "medium"):
    """История прогона по образцу _ready_task (t.key='story'); операционные
    таблицы чистятся, next_number проекта сбрасывается в 1 (код истории AH-1)."""
    async with _maker(_test_db)() as s:
        await s.execute(
            sa.text(
                "TRUNCATE task, task_run, task_tag, tag, chronicle, notification, "
                "task_relation, checklist, checklist_item, task_assignee RESTART IDENTITY CASCADE"
            )
        )
        await s.execute(sa.text("UPDATE project SET next_number = 1"))
        await s.commit()
        agent = (
            await s.execute(sa.select(User).where(User.name == "Разработчик"))
        ).scalar_one_or_none()
        if agent is None:
            agent = (
                await s.execute(
                    pg_insert(User).values(name="Разработчик", user_type="agent").returning(User)
                )
            ).scalar_one()
        await s.execute(
            sa.text(
                "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                "status_key, flow_version_id, priority, author_id) "
                "SELECT gen_random_uuid(), p.id, 'AH-' || next_number, t.id, "
                "'История декомпозиции', '', :st, fv.id, :prio, u.id "
                'FROM project p, task_type t, flow_version fv, "user" u '
                "WHERE p.mnemonic='AH' AND t.key='story' AND fv.task_type_id = t.id "
                "AND fv.is_current AND u.name='Алексей' RETURNING code"
            ),
            {"st": status, "prio": priority},
        )
        code = (
            await s.execute(sa.text("SELECT code FROM task ORDER BY created_at DESC LIMIT 1"))
        ).scalar_one()
        await s.execute(
            sa.text("UPDATE project SET next_number = next_number + 1 WHERE mnemonic='AH'")
        )
        await s.commit()
        return agent.id, code


def _daemon(maker):
    return Daemon(maker, runner=None)


async def _apply(_test_db, code, agent_id, tasks_create):
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success", summary_md="декомпозиция готова", tasks_create=tasks_create
        )
        await _daemon(maker)._apply_report(s, story, agent, report, {})


async def _children(_test_db, story_code):
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        return (
            (await s.execute(sa.select(Task).where(Task.story_id == story.id).order_by(Task.code)))
            .scalars()
            .all()
        )


async def test_report_tasks_create_creates_children(_test_db):
    """AC-T2-1: отчёт с tasks_create у истории создаёт детей — сразу todo,
    коды из очередных номеров проекта, дефолты priority/type_key."""
    agent_id, code = await _ready_story(_test_db)
    await _apply(
        _test_db,
        code,
        agent_id,
        [
            {
                "title": "Подзадача А",
                "description_md": "Сделать А",
                "priority": "high",
                "type_key": "common_task",
            },
            {"title": "Подзадача Б"},
        ],
    )
    children = await _children(_test_db, code)
    assert [c.code for c in children] == ["AH-2", "AH-3"], "коды — очередные номера проекта"
    assert all(c.status_key == "todo" for c in children), "дети минуют pending"
    by_title = {c.title: c for c in children}
    assert by_title["Подзадача А"].priority == "high"
    assert by_title["Подзадача Б"].priority == "medium", "без priority — приоритет истории"
    assert by_title["Подзадача Б"].description_md == ""
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert (await s.get(Project, story.project_id)).next_number == 4, "номера выделены"
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == story.id)))
            .scalars()
            .all()
        )
        assert any(
            "Задачи декомпозиции созданы агентом (2 шт., пропущено дублей 0)" in m for m in messages
        ), "хроника истории считает созданных и пропущенных"


async def test_report_tasks_create_idempotent(_test_db):
    """AC-T2-2: повторное применение не создаёт дублей — сверка по
    нормализованному title (strip + схлопывание пробелов), счётчик в хронике."""
    agent_id, code = await _ready_story(_test_db)
    first = [{"title": "Подзадача А", "priority": "high"}, {"title": "Подзадача Б"}]
    await _apply(_test_db, code, agent_id, first)
    assert len(await _children(_test_db, code)) == 2
    # второй прогон повторяет список (вариации пробелов) + одна новая задача
    second = [
        {"title": "Подзадача  А"},  # двойной пробел — нормализуется в дубль
        {"title": "  Подзадача Б  "},
        {"title": "Подзадача В"},
    ]
    await _apply(_test_db, code, agent_id, second)
    children = await _children(_test_db, code)
    assert [c.code for c in children] == ["AH-2", "AH-3", "AH-4"], "дубли не созданы"
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        messages = (
            (
                await s.execute(
                    sa.select(Chronicle.message)
                    .where(Chronicle.task_id == story.id)
                    .order_by(Chronicle.created_at)
                )
            )
            .scalars()
            .all()
        )
        assert any(
            "Задачи декомпозиции созданы агентом (1 шт., пропущено дублей 2)" in m for m in messages
        ), "счётчик пропущенных дублей в хронике истории"


async def test_report_tasks_create_bumps_story_ref(_test_db):
    """AC-T2-3: ref_version истории увеличен на число созданных детей,
    в хронике истории — события эталона (rule REF) на каждого ребёнка."""
    agent_id, code = await _ready_story(_test_db)
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert story.ref_version == 1
    await _apply(
        _test_db,
        code,
        agent_id,
        [{"title": "Подзадача А"}, {"title": "Подзадача Б"}],
    )
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert story.ref_version == 3, "эталон истории +1 на каждого созданного ребёнка"
        rules = (
            (
                await s.execute(
                    sa.select(Chronicle.rule_code).where(
                        Chronicle.task_id == story.id, Chronicle.rule_code == "REF"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert len(rules) == 2, "событие REF на каждого ребёнка"


async def test_report_tasks_create_ignored_for_non_story(_test_db):
    """AC-T2-4: задача прогона не история — блок игнорируется, дети не создаются,
    в хронике запись о проигнорированном блоке (защита от сирот без story_id)."""
    agent_id, code = await _ready_task(_test_db)  # common_task
    await _apply(
        _test_db,
        code,
        agent_id,
        [{"title": "Сирота без истории", "priority": "high"}],
    )
    async with _maker(_test_db)() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        orphans = (
            await s.execute(
                sa.select(sa.func.count()).select_from(Task).where(Task.story_id == task.id)
            )
        ).scalar_one()
        assert orphans == 0, "дети не созданы"
        assert (await s.get(Project, task.project_id)).next_number == 2, "номер не выделен"
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
            .scalars()
            .all()
        )
        assert any("не история" in m for m in messages), "запись в хронике об игноре"


async def test_report_tasks_create_element_failures_isolated(_test_db):
    """Отказ одного элемента не роняет остальные: неизвестный type_key —
    элемент в хронику с причиной; битый priority — дефолт приоритета
    истории; длинный title (>64) обрезается с «…», полный текст — в начало
    описания (фикс AH-278: замечания ревизии не теряются)."""
    agent_id, code = await _ready_story(_test_db)
    long_title = "Т" * 80
    await _apply(
        _test_db,
        code,
        agent_id,
        [
            {"title": long_title, "priority": "high"},  # >64 — обрезка, а не отказ
            {"title": "Валидная подзадача", "priority": "urgent"},  # битый priority → дефолт
            {"title": "Чужой тип", "type_key": "alien_type"},  # неизвестный type_key → отказ
        ],
    )
    children = await _children(_test_db, code)
    assert [c.title for c in children] == ["Т" * 63 + "…", "Валидная подзадача"]
    assert children[0].priority == "high", "обрезанный title создаётся с приоритетом элемента"
    assert children[0].description_md.startswith(f"Полное название: {long_title}")
    assert children[1].priority == "medium", "битый priority заменён приоритетом истории"
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == story.id)))
            .scalars()
            .all()
        )
        failures = [m for m in messages if "Не созданы подзадачи" in m]
        assert failures, "неудачные элементы — в хронику с причинами"
        joined = " ".join(failures)
        assert "Чужой тип" in joined and "alien_type" in joined
        assert "Т" * 40 not in joined, "длинный title больше не отказ — обрезка"


async def test_psi_verdict_applied_from_report(_test_db):
    """Фикс AH-278 (16.12): вердикт ПСИ-ревизии доставляется отчётом прогона —
    демон применяет вердикт сам (state=rejected), POST агента в живой контур
    больше не нужен; авто-рёбра M3b/M3c открываются флагом."""
    from repository.models import Checklist, PsiDocument

    agent_id, code = await _ready_story(_test_db, status="psi_review")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(Checklist(task_id=story.id, kind="psi"))
        s.add(PsiDocument(story_id=story.id, version=1, author_id=agent_id))
        await s.commit()

    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="ревизия ПСИ v1: невоспроизводимые пункты",
            psi_verdict=False,
            psi_note="$TRK не определена; PSI278 не создаётся ни одним шагом",
        )
        await _daemon(maker)._apply_report(s, story, agent, report, {})

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        chk = (
            await s.execute(
                sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
            )
        ).scalar_one()
        assert chk.manager_review_state == "rejected"
        assert chk.manager_review_version == 1
        messages = (
            (await s.execute(sa.select(Chronicle.message).where(Chronicle.task_id == story.id)))
            .scalars()
            .all()
        )
        assert any("ОТКЛОНИЛ" in m for m in messages), "вердикт — в хронику с причиной"


async def test_psi_verdict_ignored_off_psi_review(_test_db):
    """Вердикт в отчёте не на статусе psi_review не применяется — поля отчёта
    других этапов не задевают вердиктную логику."""
    from repository.models import Checklist, PsiDocument

    agent_id, code = await _ready_story(_test_db, status="qa_ready")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(Checklist(task_id=story.id, kind="psi"))
        s.add(PsiDocument(story_id=story.id, version=1, author_id=agent_id))
        await s.commit()

    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(status="success", summary_md="не ревизия", psi_verdict=True)
        await _daemon(maker)._apply_report(s, story, agent, report, {})

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        chk = (
            await s.execute(
                sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
            )
        ).scalar_one()
        assert chk.manager_review_state is None


async def test_report_comments_reach_card(_test_db):
    """Фикс AH-278 (16.12): комментарии отчёта попадают в карточку задачи —
    раньше поле comments парсилось, но нигде не применялось, и карточка
    теряла голос тестировщика. Пустые строки фильтруются, лимит 8 × 2000."""
    from repository.models import TaskComment

    agent_id, code = await _ready_story(_test_db, status="in_testing")
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="тестирование завершено",
            comments=["Прогнал ПСИ по шагам, 2 пункта не пройдены", "   ", "х" * 2100],
        )
        await _daemon(maker)._apply_report(s, story, agent, report, {})

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        comments = (
            (
                await s.execute(
                    sa.select(TaskComment)
                    .where(TaskComment.task_id == story.id)
                    .order_by(TaskComment.created_at)
                )
            )
            .scalars()
            .all()
        )
        assert [c.body for c in comments] == [
            "Прогнал ПСИ по шагам, 2 пункта не пройдены",
            "х" * 2000,
        ], "пустая строка отфильтрована, длинная обрезана до 2000"
        assert all(str(c.author_id) == str(agent_id) for c in comments), "автор — агент прогона"


async def test_empty_comments_get_auto_summary_comment(_test_db):
    """AH-380: страховка демона — отчёт применился, а комментариев нет (пустой
    массив или одни пробельные): демон сам публикует [итог прогона] из
    summary_md от имени агента — молчаливых переходов больше нет."""
    from repository.models import TaskComment

    agent_id, code = await _ready_story(_test_db, status="in_progress")
    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        daemon = _daemon(maker)
        await daemon._apply_report(
            s,
            story,
            agent,
            ar.RunReport(status="success", summary_md="Этап закрыт: гейт и страховка зелёные"),
            {},
        )
        await daemon._apply_report(
            s,
            story,
            agent,
            ar.RunReport(
                status="blocked", summary_md="Упёрся: стенд недоступен", comments=["   "]
            ),
            {},
        )

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        comments = (
            (
                await s.execute(
                    sa.select(TaskComment)
                    .where(TaskComment.task_id == story.id)
                    .order_by(TaskComment.created_at)
                )
            )
            .scalars()
            .all()
        )
        assert len(comments) == 2, "ровно один авто-комментарий на отчёт, без дублей"
        assert all(str(c.author_id) == str(agent_id) for c in comments), "автор — агент прогона"
        assert all(c.body.startswith("[итог прогона]") for c in comments)
        assert "Этап закрыт" in comments[0].body, "итог — выжимка summary_md отчёта"
        assert "стенд недоступен" in comments[1].body, "blocked тоже не молчит"


async def test_psi_verdict_fallback_from_artifact_text(_test_db):
    """Фикс AH-278 (17.12): resumed-сессии ревизора теряют JSON-поле
    psi_verdict — вердикт читается из текста артефакта («Вердикт: false»),
    который ревизор пишет стабильно. Без поля и без текста — не применяется."""
    from repository.models import Checklist, PsiDocument

    agent_id, code = await _ready_story(_test_db, status="psi_review")
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        s.add(Checklist(task_id=story.id, kind="psi"))
        s.add(PsiDocument(story_id=story.id, version=1, author_id=agent_id))
        await s.commit()

    maker = _maker(_test_db)
    async with maker() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        artifact = (
            "## 1. Вердикт\n\n"
            "**Вердикт: false** — один невоспроизводимый пункт: "
            "П.5 — скрипт не приведён"
        )
        report = ar.RunReport(
            status="success",
            summary_md="Ревизия ПСИ v1 завершена",
            artifact_md=artifact,
        )
        await _daemon(maker)._apply_report(s, story, agent, report, {})

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        chk = (
            await s.execute(
                sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
            )
        ).scalar_one()
        assert chk.manager_review_state == "rejected", "вердикт из текста артефакта применён"

    # без поля и без текста вердикта — не применяется (честное отсутствие)
    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        agent = await s.get(User, agent_id)
        report = ar.RunReport(status="success", summary_md="ревизия продолжается")
        await _daemon(maker)._apply_report(s, story, agent, report, {})

    async with _maker(_test_db)() as s:
        story = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        chk = (
            await s.execute(
                sa.select(Checklist).where(Checklist.task_id == story.id, Checklist.kind == "psi")
            )
        ).scalar_one()
        assert chk.manager_review_state == "rejected", "прошлая пачка не перекрыта пустым отчётом"

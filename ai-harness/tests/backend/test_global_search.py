"""AH-383 / AH-381: глобальный поиск GET /api/v1/search — три группы, ранги, сниппеты.

Фактические значения pg_trgm 1.6 / PostgreSQL 16 (замер 23.12.2026 на стенде):
    word_similarity('канвеер', 'конвейер') = 0.214 — НИЖЕ авторского фолбэка 0.25,
        поэтому порог FUZZY_THRESHOLD = 0.2 (решение отражено в отчёте AH-383,
        вопрос владельцу выставлен на карточку — recommended 0.2);
    word_similarity('конвеер', 'конвейер') = 0.625 — такая опечатка ловится и на 0.3;
    word_similarity('канвеер', '…конвейера…') = 0.182 — слово с суффиксом не ловится
        даже на 0.2, поэтому в тесте AC-2 тело содержит слово в чистой форме.

Важно: сервер стенда держит pg_trgm.word_similarity_threshold = 0.6 (не дефолтные
0.3) — usecase выставляет порог сам (SET), без этого нечёткая ветка мертва.
"""

from __future__ import annotations

import sqlalchemy as sa
from repository.models import Task, TaskArtifact, TaskComment, User
from usecase.task.create_task import CreateTaskInput, create_task

TOKEN = "конвейер"

# «конвейера» (0.182) не ловится на пороге 0.2 — слово в чистой форме обязательна
BODY_WITH_TOKEN = "Настройка выгрузки: слово конвейер упомянуто в тексте отчёта"
COMMENT_WITH_TOKEN = "Движок конвейер запущен, прогон зелёный"


def _inp(**kw):
    base = dict(
        project_mnemonic="AH",
        type_key="common_task",
        title="Выгрузка данных",
        priority="high",
        author_tag="by_human",
    )
    base.update(kw)
    return CreateTaskInput(**base)


async def _task(session, actor_id, **kw) -> Task:
    actor = await session.get(User, actor_id)
    created = await create_task(session, actor, _inp(**kw))
    return (await session.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()


async def _artifact(
    session, task_id, actor_id, body: str, kind: str = "dev_report", version: int = 1
):
    session.add(
        TaskArtifact(
            task_id=task_id, kind=kind, version=version, body_md=body, created_by=actor_id
        )
    )
    await session.commit()


async def _comment(session, task_id, actor_id, body: str):
    session.add(TaskComment(task_id=task_id, author_id=actor_id, body=body))
    await session.commit()


# ---------- AC-1: три группы и «точный код бьёт название» ----------


async def test_search_hits_all_three_groups(client, session, actor_id):
    """Задача, отчёт и комментарий с общим токеном находятся — все группы непусты."""
    # tasks ищет код + название (тела — другие группы): токен в названии
    task = await _task(session, actor_id, title=f"Настройка {TOKEN}")
    await _artifact(session, task.id, actor_id, f"Отчёт разработчика: {BODY_WITH_TOKEN}")
    await _comment(session, task.id, actor_id, COMMENT_WITH_TOKEN)

    res = await client.get("/api/v1/search", params={"q": TOKEN})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data["tasks"], "группа tasks пуста"
    assert data["artifacts"], "группа artifacts пуста"
    assert data["comments"], "группа comments пуста"

    hit = next(t for t in data["tasks"] if t["code"] == task.code)
    assert hit["title"] == f"Настройка {TOKEN}"
    assert hit["statusKey"] == task.status_key
    assert hit["statusLabel"], "statusLabel не заполнен по flow-версии"
    # statusLabel — метка статуса по АКТУАЛЬНОЙ flow-версии типа задачи
    label = (
        await session.execute(
            sa.text(
                "SELECT fs.label FROM flow_status fs "
                "JOIN flow_version fv ON fv.id = fs.flow_version_id "
                "WHERE fv.is_current AND fv.is_published "
                "AND fs.status_key = :sk LIMIT 1"
            ),
            {"sk": task.status_key},
        )
    ).scalar_one()
    assert hit["statusLabel"] == label, (hit["statusLabel"], label)
    assert hit["project"] == "AH"
    assert hit["type"] == "common_task"

    art = data["artifacts"][0]
    assert art["taskCode"] == task.code and art["taskTitle"] == task.title
    assert art["kind"] == "dev_report" and art["version"] == 1
    assert art["statusKey"] == task.status_key and art["statusLabel"]
    assert TOKEN in art["snippet"]["hit"].lower()

    com = data["comments"][0]
    assert com["taskCode"] == task.code
    assert com["author"] == "Алексей" and com["authorType"] == "human"
    assert com["createdAt"]
    assert TOKEN in com["snippet"]["hit"].lower()
    assert isinstance(data["tookMs"], int)


async def test_search_by_code_first(client, session, actor_id):
    """Поиск по коду: задача с точным кодом — первая строка группы tasks."""
    target = await _task(session, actor_id, title="Обычная задача")
    # другая задача с кодом первой в СВОЁМ названии — название не должно бить точный код
    await _task(session, actor_id, title=f"Ссылка на {target.code} внутри названия")

    res = await client.get("/api/v1/search", params={"q": target.code})
    assert res.status_code == 200, res.text
    tasks = res.json()["tasks"]
    assert tasks, "поиск по коду не нашёл ни одной задачи"
    assert tasks[0]["code"] == target.code, tasks


# ---------- AC-2: опечатка в том же алфавите ----------


async def test_typo_same_script_finds(session, actor_id):
    """«канвеер» находит тела с «конвейер» (триграммы, порог 0.2).

    Замер (pg_trgm 1.6, PG16): word_similarity('канвеер','конвейер') = 0.214 —
    порог 0.25 из постановки не хватает, зафиксирован 0.2 (вопрос владельцу —
    recommended 0.2). Опечатка «конвеер» (word_similarity 0.625) ловится и на 0.3.
    """
    from usecase.task.search import FUZZY_THRESHOLD, global_search

    task = await _task(session, actor_id, title="Отчёт о выгрузке")
    await _artifact(session, task.id, actor_id, f"Разбор инцидента: {BODY_WITH_TOKEN}")
    await _comment(session, task.id, actor_id, COMMENT_WITH_TOKEN)

    result = await global_search(session, "канвеер")
    assert FUZZY_THRESHOLD == 0.2
    assert result.artifacts, "нечёткий поиск не нашёл отчёт по «канвеер»"
    assert result.comments, "нечёткий поиск не нашёл комментарий по «канвеер»"

    # регистр нечёткой ветки: оператор pg_trgm НЕчувствителен к регистру —
    # word_similarity('КАНВЕЕР','конвейер') = 0.214 = значению нижнего регистра
    # (проба dev_perf_diag.py). Наблюдение QA о «регистрочувствительности»
    # было артефактом серверного порога 0.6, а не регистра
    result_upper = await global_search(session, "КАНВЕЕР")
    assert result_upper.artifacts, "«КАНВЕЕР» (верхний регистр) не найден нечёткой веткой"
    assert result_upper.comments, "«КАНВЕЕР» (верхний регистр): комментарии не найдены"


# ---------- AC-3: лимиты и короткий запрос ----------


async def test_limits_per_group_and_total(client, session, actor_id):
    """7 вхождений в одну группу → ≤5 на группу; суммарно ≤15."""
    task = await _task(session, actor_id, title=f"План по {TOKEN}")
    for version in range(1, 8):  # 7 версий отчёта с вхождением в теле
        await _artifact(
            session, task.id, actor_id, f"Версия {version}: {BODY_WITH_TOKEN}", version=version
        )
    await _comment(session, task.id, actor_id, COMMENT_WITH_TOKEN)

    res = await client.get("/api/v1/search", params={"q": TOKEN})
    assert res.status_code == 200, res.text
    data = res.json()
    assert len(data["artifacts"]) == 5, data["artifacts"]
    assert len(data["tasks"]) <= 5 and len(data["comments"]) <= 5
    assert len(data["tasks"]) + len(data["artifacts"]) + len(data["comments"]) <= 15


async def test_short_query_empty_200(client, session, actor_id):
    """q после trim короче 2 символов → 200 с пустыми группами и заполненным tookMs."""
    for q in ("д", "", "   "):
        res = await client.get("/api/v1/search", params={"q": q})
        assert res.status_code == 200, res.text
        data = res.json()
        assert data["tasks"] == [] and data["artifacts"] == [] and data["comments"] == []
        assert isinstance(data["tookMs"], int)


# ---------- AC-4: сниппет режется по символам кириллицы ----------


async def test_snippet_cyrillic_offsets(session, actor_id):
    """Сниппет ±60 символов вокруг вхождения; hit содержит вхождение; склейка
    before+hit+after — подстрока тела (без байтового мусора)."""
    from usecase.task.search import global_search

    task = await _task(session, actor_id)
    body = "А" * 100 + "триграммный поиск по базе" + "Б" * 100
    await _comment(session, task.id, actor_id, body)

    result = await global_search(session, "поиск")
    assert len(result.comments) == 1
    snippet = result.comments[0].snippet
    assert len(snippet.before) <= 60 and len(snippet.after) <= 60
    assert snippet.hit.lower() == "поиск"
    joined = snippet.before + snippet.hit + snippet.after
    assert joined in body, joined
    assert len(snippet.before) == 60  # слева вхождения есть 100 символов — срез полный


# ---------- AC-6: handoff не ищется ----------


async def test_artifacts_exclude_handoff(client, session, actor_id):
    """handoff-отчёт не попадает в выдачу: ищутся только 3 вида отчётов."""
    task = await _task(session, actor_id)
    await _artifact(
        session, task.id, actor_id, f"Ручной отчёт с {TOKEN}", kind="handoff", version=1
    )
    await _artifact(session, task.id, actor_id, f"Обычный отчёт с {TOKEN}", kind="dev_report")

    res = await client.get("/api/v1/search", params={"q": TOKEN})
    assert res.status_code == 200, res.text
    kinds = [a["kind"] for a in res.json()["artifacts"]]
    assert "handoff" not in kinds, kinds
    assert kinds == ["dev_report"], kinds


# ---------- Advisory A1: экранирование ILIKE-wildcard ----------


async def test_search_wildcard_chars_escaped(client, session, actor_id):
    """`%` и `_` в q — литералы, а не ILIKE-wildcard (advisory A1 ревью AH-383).

    До фикса q='__' матччит все тела (underscore = любой символ), q с '%'
    превращался в шаблон. Экранированный q ищется как подстрока; обычный поиск
    со служебными символами в тексте (task_search_token) продолжает работать.
    """
    task = await _task(session, actor_id)
    await _comment(session, task.id, actor_id, "Успеваемость 100% готово, проверено")
    await _comment(session, task.id, actor_id, "Смотри таблицу task_search_token в схеме")
    await _comment(session, task.id, actor_id, "Двойное подчёркивание __ в тексте")

    # '__' — литеральное двойное подчёркивание: ровно один комментарий,
    # «обычные» тела не подтягиваются wildcard-семантикой
    res = await client.get("/api/v1/search", params={"q": "__"})
    assert res.status_code == 200, res.text
    comments = res.json()["comments"]
    assert len(comments) == 1, comments
    assert comments[0]["snippet"]["hit"] == "__"
    assert "Двойное подчёркивание" in (
        comments[0]["snippet"]["before"] + comments[0]["snippet"]["after"]
    )

    # '%' в q — литеральный процент (не короткий q: длина ≥ 2)
    res = await client.get("/api/v1/search", params={"q": "100%"})
    assert res.status_code == 200, res.text
    hits = [c["snippet"]["hit"] for c in res.json()["comments"]]
    assert "100%" in hits and len(hits) == 1, hits

    # подчёркивания в обычном запросе работают как литералы
    res = await client.get("/api/v1/search", params={"q": "task_search_token"})
    assert res.status_code == 200, res.text
    comments = res.json()["comments"]
    assert len(comments) == 1, comments
    assert comments[0]["snippet"]["hit"] == "task_search_token"


# ---------- Миграция 0035: токен-таблица — источник кандидатов AC-3 ----------


async def _entity_tokens(session, etype: str, eid) -> set[str]:
    rows = await session.execute(
        sa.text("SELECT token FROM task_search_token WHERE etype = :e AND eid = :id"),
        {"e": etype, "id": str(eid)},
    )
    return {r[0] for r in rows}


async def test_search_token_table_syncs_with_bodies(session, actor_id):
    """Слова тел в task_search_token синхронизируются триггерами 0035:
    INSERT добавляет токены, UPDATE пересобирает, DELETE убирает —
    по этому набору работает кандидатский подзапрос нечёткой ветки."""
    from repository.models import TaskArtifact

    task = await _task(session, actor_id)
    art = TaskArtifact(
        task_id=task.id,
        kind="dev_report",
        version=1,
        body_md="Разбор инцидента: слово конвейер упомянуто в тексте",
        created_by=actor_id,
    )
    session.add(art)
    await session.commit()

    tokens = await _entity_tokens(session, "artifact", art.id)
    assert "конвейер" in tokens, tokens
    assert "инцидента" in tokens, tokens

    # UPDATE: тело переписали — старые слова ушли, новые появились
    art.body_md = "Другой отчёт про pipeline после правки"
    await session.commit()
    tokens = await _entity_tokens(session, "artifact", art.id)
    assert "конвейер" not in tokens and "pipeline" in tokens, tokens

    # DELETE: токены строки сняты
    await session.delete(art)
    await session.commit()
    assert await _entity_tokens(session, "artifact", art.id) == set()

    # комментарий — вторая ветка триггера (etype='comment')
    await _comment(session, task.id, actor_id, COMMENT_WITH_TOKEN)
    rows = await session.execute(
        sa.text(
            "SELECT DISTINCT t.token FROM task_search_token t "
            "WHERE t.etype = 'comment' AND t.token = 'конвейер'"
        )
    )
    assert rows.scalars().all(), "токены комментария не появились"

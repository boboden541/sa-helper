"""Глобальный поиск по задачам, отчётам и комментариям (AH-383, история AH-381).

Один вход GET /api/v1/search?q=<строка> — три группы ответа со сниппетами
(before/hit/after — машинная разметка подсветки для FE, задача AH-382):

    tasks     — код + название; ранг: точный код → ILIKE-вхождение (код/название)
                → нечёткое word_similarity по названию;
    artifacts — body_md отчётов dev_report|review_report|qa_report (handoff
                пишет демон и поиску не подлежит, СТ FNR_17 4.3.3);
    comments  — body комментариев.

Ранжирование artifacts/comments («название бьёт тело»): выше — результат, у
которого с q совпадает ещё и код/название ЕГО задачи, ниже — совпадение только
в теле; внутри уровня — по позиции первого вхождения. Для нечётких совпадений
без буквального вхождения hit = слово с максимальным similarity.

Нечёткая ветка — оператор `q <% body` (word_similarity): сравнение идёт с
лучшим СЛОВОМ тела, поэтому значение не разбавляется длиной тела — в отличие
от similarity(длинное_тело, q), который здесь не используется. Оператор
ускоряется GIN trgm-индексами (0002 — task.title, 0034 — task_artifact.body_md
и task_comment.body).

Порог FUZZY_THRESHOLD = 0.2 — решение по замеру pg_trgm 1.6 / PostgreSQL 16 на
стенде: word_similarity('канвеер','конвейер') = 0.214, что ниже и стартовых
0.3, и авторского фолбэка 0.25 из постановки (замер зафиксирован в
tests/backend/test_global_search.py, вопрос владельцу выставлен на карточку,
recommended 0.2). Внимание: сервер стенда держит
pg_trgm.word_similarity_threshold = 0.6 (не дефолтные 0.3), поэтому порог
выставляется SET-ом в сессии перед запросами — без этого нечёткая ветка мертва.
SET живёт на соединении пула до следующего SET: этим GUC больше никто в проекте
не пользуется, повторный вызов перезатирает значение.
"""

from __future__ import annotations

from dataclasses import dataclass
from time import perf_counter
from typing import Any

import sqlalchemy as sa
from repository.flow_queries import current_flow_version_sq
from repository.models import FlowStatus, Project, Task, TaskArtifact, TaskComment, TaskType, User
from sqlalchemy.ext.asyncio import AsyncSession

# Порог нечёткого ветки поиска (word_similarity); см. докстринг модуля
FUZZY_THRESHOLD = 0.2
# Лимиты выдачи: ≤5 на группу, общий кап 15 (постановка AH-383)
PER_GROUP_LIMIT = 5
TOTAL_CAP = 15
# Сниппет: ±60 СИМВОЛОВ вокруг первого вхождения (кириллица режется по
# символам, не по байтам — Python-срезы по code points)
SNIPPET_RADIUS = 60
# Короче (после trim) — пустые группы и заполненный tookMs, не ошибка
MIN_QUERY_LEN = 2
# Виды отчётов, тела которых участвуют в поиске (handoff НЕ ищем)
SEARCH_ARTIFACT_KINDS = ("dev_report", "review_report", "qa_report")


@dataclass
class Snippet:
    before: str
    hit: str
    after: str


@dataclass
class TaskHit:
    code: str
    title: str
    status_key: str
    status_label: str
    project: str = ""
    story_code: str | None = None
    type: str = ""


@dataclass
class ArtifactHit:
    task_code: str
    task_title: str
    status_key: str
    status_label: str
    kind: str
    version: int
    snippet: Snippet


@dataclass
class CommentHit:
    task_code: str
    task_title: str
    status_key: str
    status_label: str
    author: str
    author_type: str
    created_at: Any
    snippet: Snippet


@dataclass
class SearchResult:
    tasks: list[TaskHit]
    artifacts: list[ArtifactHit]
    comments: list[CommentHit]
    took_ms: int


async def _set_fuzzy_threshold(session: AsyncSession) -> None:
    """Порог оператора `<%` — GUC сессии: сервер стенда держит 0.6 (см. докстринг)."""
    await session.execute(sa.text(f"SET pg_trgm.word_similarity_threshold = {FUZZY_THRESHOLD}"))


def _status_label_join():
    """Таблица flow_status и условие присоединения по АКТУАЛЬНОЙ flow-версии
    типа задачи (current+published, current_flow_version_sq) — образец
    usecase/task/list_tasks.py:103-108."""
    fs_t = FlowStatus.__table__
    cur_fv = current_flow_version_sq(Task.task_type_id)
    return fs_t, sa.and_(fs_t.c.flow_version_id == cur_fv, fs_t.c.status_key == Task.status_key)


def _story_code_sq():
    story_t = sa.alias(Task.__table__)
    return (
        sa.select(story_t.c.code)
        .where(story_t.c.id == Task.story_id)
        .correlate(Task)
        .scalar_subquery()
    )


def _snippet(body: str, needle: str, best_word: str | None = None) -> Snippet:
    """±60 символов вокруг первого вхождения (по символам); hit содержит
    вхождение целиком. Для нечётких совпадений без буквального вхождения
    вхождением считается слово с максимальным similarity."""
    low = body.lower()
    qlow = needle.lower()
    idx = low.find(qlow)
    if idx >= 0:
        start, end = idx, idx + len(qlow)
    elif best_word:
        wlow = best_word.lower()
        widx = low.find(wlow)
        start, end = (widx, widx + len(wlow)) if widx >= 0 else (0, min(len(best_word), len(body)))
    else:
        start, end = 0, 0
    return Snippet(
        before=body[max(0, start - SNIPPET_RADIUS) : start],
        hit=body[start:end],
        after=body[end : end + SNIPPET_RADIUS],
    )


async def _best_word(session: AsyncSession, body: str, needle: str) -> str | None:
    """Слово тела с максимальным word_similarity к запросу (та же метрика, что
    у оператора `q <% body`); вызывается только для нечётких попаданий без
    буквального вхождения — не чаще PER_GROUP_LIMIT раз на группу."""
    row = (
        await session.execute(
            sa.text(
                "SELECT w FROM regexp_split_to_table(:body, '[^[:alnum:]_]+') AS w "
                "WHERE w <> '' ORDER BY word_similarity(:q, w) DESC LIMIT 1"
            ),
            {"body": body, "q": needle},
        )
    ).scalar()
    return row


async def _search_tasks(session: AsyncSession, needle: str) -> list[TaskHit]:
    """Задачи: точный код → ILIKE-вхождение в код/название → нечёткое по названию."""
    type_t = TaskType.__table__
    proj_t = Project.__table__
    fs_t, fs_on = _status_label_join()

    exact_code = Task.code == needle.upper()
    ilike_code = Task.code.ilike(f"%{needle}%")
    ilike_title = Task.title.ilike(f"%{needle}%")
    fuzzy_title = sa.literal(needle).op("<%")(Task.title)
    word_sim = sa.func.word_similarity(sa.literal(needle), Task.title)
    rank = sa.case((exact_code, 0), (sa.or_(ilike_code, ilike_title), 1), else_=2)

    rows = (
        await session.execute(
            sa.select(
                Task,
                type_t.c.key.label("type_key"),
                proj_t.c.mnemonic.label("project_mnemonic"),
                _story_code_sq().label("story_code"),
                fs_t.c.label.label("status_label"),
                word_sim.label("word_sim"),
                rank.label("match_rank"),
            )
            .join(type_t, type_t.c.id == Task.task_type_id)
            .outerjoin(proj_t, proj_t.c.id == Task.project_id)
            .outerjoin(fs_t, fs_on)
            .where(sa.or_(exact_code, ilike_code, ilike_title, fuzzy_title))
            .order_by(rank.asc(), word_sim.desc(), Task.code.asc())
            .limit(PER_GROUP_LIMIT)
        )
    ).all()
    return [
        TaskHit(
            code=row.Task.code,
            title=row.Task.title,
            status_key=row.Task.status_key,
            status_label=row.status_label or row.Task.status_key,
            project=row.project_mnemonic or "",
            story_code=row.story_code,
            type=row.type_key,
        )
        for row in rows
    ]


async def _search_bodies(
    session: AsyncSession,
    needle: str,
    body_col,
    task_join,
    extra_cols=(),
    extra_where=None,
    author_join=None,
) -> list[Any]:
    """Общая механика группы «тело» (отчёты/комментарии): совпадение в теле
    (ILIKE или нечёткий `<%`), уровень «название бьёт тело», позиция первого
    вхождения, сниппет. Возвращает строки запроса до сборки в DTO-хиты."""
    fs_t, fs_on = _status_label_join()
    pos = sa.func.strpos(sa.func.lower(body_col), sa.literal(needle.lower()))
    title_hit = sa.or_(Task.code.ilike(f"%{needle}%"), Task.title.ilike(f"%{needle}%"))
    body_ilike = body_col.ilike(f"%{needle}%")
    body_fuzzy = sa.literal(needle).op("<%")(body_col)
    word_sim = sa.func.word_similarity(sa.literal(needle), body_col)
    # «название бьёт тело»: уровень 0 — совпадает и код/название задачи
    level = sa.case((title_hit, 0), else_=1)
    literal_first = sa.case((pos > 0, 0), else_=1)

    query = (
        sa.select(
            Task.code.label("task_code"),
            Task.title.label("task_title"),
            Task.status_key.label("status_key"),
            fs_t.c.label.label("status_label"),
            body_col.label("body"),
            pos.label("pos"),
            word_sim.label("word_sim"),
        )
        .select_from(task_join)
        .outerjoin(fs_t, fs_on)
        .where(
            sa.and_(
                sa.or_(body_ilike, body_fuzzy),
                *([extra_where] if extra_where is not None else []),
            )
        )
        .order_by(
            level.asc(),
            literal_first.asc(),
            pos.asc(),
            word_sim.desc(),
        )
        .limit(PER_GROUP_LIMIT)
    )
    if extra_cols:
        query = query.add_columns(*extra_cols)
    if author_join is not None:
        query = query.add_columns(
            author_join.c.name.label("author"), author_join.c.user_type.label("user_type")
        )
    rows = (await session.execute(query)).all()

    hits: list[Any] = []
    for row in rows:
        body = row.body or ""
        idx = body.lower().find(needle.lower())
        if idx < 0 and row.pos > 0:
            # расхождение lower() PG и Python — срезаем по позиции SQL
            idx = int(row.pos) - 1
        best_word = None
        if idx < 0:
            best_word = await _best_word(session, body, needle)
        hits.append((row, _snippet(body, needle, best_word)))
    return hits


async def _search_artifacts(session: AsyncSession, needle: str) -> list[ArtifactHit]:
    task_join = Task.__table__.join(TaskArtifact.__table__, Task.id == TaskArtifact.task_id)
    hits = await _search_bodies(
        session,
        needle,
        TaskArtifact.body_md,
        task_join,
        extra_cols=(TaskArtifact.kind.label("kind"), TaskArtifact.version.label("version")),
        extra_where=TaskArtifact.kind.in_(SEARCH_ARTIFACT_KINDS),
    )
    return [
        ArtifactHit(
            task_code=row.task_code,
            task_title=row.task_title,
            status_key=row.status_key,
            status_label=row.status_label or row.status_key,
            kind=row.kind,
            version=int(row.version),
            snippet=snippet,
        )
        for row, snippet in hits
    ]


async def _search_comments(session: AsyncSession, needle: str) -> list[CommentHit]:
    # author_id — FK без ondelete: пользователь с комментариями не удаляется
    task_join = Task.__table__.join(TaskComment.__table__, Task.id == TaskComment.task_id).join(
        User, User.id == TaskComment.author_id
    )
    hits = await _search_bodies(
        session,
        needle,
        TaskComment.body,
        task_join,
        extra_cols=(TaskComment.created_at.label("created_at"),),
        author_join=User.__table__,
    )
    return [
        CommentHit(
            task_code=row.task_code,
            task_title=row.task_title,
            status_key=row.status_key,
            status_label=row.status_label or row.status_key,
            author=row.author,
            author_type=row.user_type,
            created_at=row.created_at,
            snippet=snippet,
        )
        for row, snippet in hits
    ]


def _cap(groups: list[list[Any]]) -> None:
    """Общий кап 15: группы уже срезаны до 5; если суммарно больше (защита от
    будущего числа групп >3) — срезаем хвостовые группы по остатку бюджета."""
    budget = TOTAL_CAP
    for group in groups:
        del group[budget:]
        budget -= len(group)


async def global_search(session: AsyncSession, q: str | None) -> SearchResult:
    """Три группы результатов + tookMs (perf_counter); q короче 2 символов
    после trim → пустые группы, не ошибка (постановка AH-383)."""
    started = perf_counter()
    needle = (q or "").strip()
    tasks: list[TaskHit] = []
    artifacts: list[ArtifactHit] = []
    comments: list[CommentHit] = []
    if len(needle) >= MIN_QUERY_LEN:
        await _set_fuzzy_threshold(session)
        tasks = await _search_tasks(session, needle)
        artifacts = await _search_artifacts(session, needle)
        comments = await _search_comments(session, needle)
        _cap([tasks, artifacts, comments])
    took_ms = int((perf_counter() - started) * 1000)
    return SearchResult(tasks=tasks, artifacts=artifacts, comments=comments, took_ms=took_ms)

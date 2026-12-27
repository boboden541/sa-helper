"""Документ передачи (СТ FNR_17 §4.3.3): приём остановленного прогона.

Прогон остановлен по запросу остановки (4.3.1 ставит task_run.stop_requested_at):
документ агента handoff_md сохраняется (1) файлом `.harness/handoffs/<код>.md`
в корне целевого репозитория (место файла — решение владельца, зафиксировано
в СТ), (2) записью вида handoff в отчётах задачи (лимит 20000 знаков с обрезкой
и пометкой — CHECK ck_task_artifact_handoff_len). Прогон закрывается исходом
«прерван» с кодом handoff|paused; статус задачи и попытки НЕ меняются, переход
и связи/подзадачи из отчёта не применяются — только обновления чеклиста.

Агент не оставил документ — демон составляет запасной из фактов прогона:
время работы, открытые пункты чеклиста, состояние рабочей копии, последние
действия (пометка «Составлен демоном», код причины paused). То же делает
принудительная остановка (свип тика §4.3.1, AH-326): сопрограмма отменена,
приёма отчёта не будет — документ составляет демон (stops.py), сохранение
в оба места — общий _save_handoff_document этого модуля.

Границы: запрос на остановку и принудительная остановка — §4.3.1 (AH-286);
жёсткая отмена asyncio-задачи (ручной перехват, ФТ-ah-32) минует приём —
CancelledError проходит мимо except Exception в run.py, стоп-запроса нет,
документа нет.
"""

from __future__ import annotations

import asyncio
import datetime as dt
from pathlib import Path

import sqlalchemy as sa
from repository.models import Project, Task, TaskRun

from daemon.runner.reservation import release_reservation
from daemon.scheduler.helpers import HANDOFF_CONTEXT_CODES, _chronicle, handoff_lines

# лимит записи вида handoff (CHECK ck_task_artifact_handoff_len, миграция 0025)
HANDOFF_BODY_LIMIT = 20000
# пометка обрезки обязана уместиться В ЛИМИТ: body = текст[:лимит-len(пометка)] + пометка
TRUNCATE_MARK = (
    "\n\n> …обрезано до 20000 знаков при сохранении записи; полный текст — в файле документа"
)
# документ: полный текст всегда — файл перезаписывается при повторной остановке
HANDOFF_SUBDIR = Path(".harness") / "handoffs"

# FNR-21 FR-6.3: жёсткий формат Handoff-капсулы (mcp__harness__save_handoff).
# Лимит секций в символах; сумма — не больше CAPSULE_TOTAL: капсула должна
# «освежать» новую сессию, а не переносить в неё старый контекст.
CAPSULE_SECTIONS: tuple[tuple[str, int], ...] = (
    ("goal_and_constraints", 600),
    ("done_and_verified", 1500),
    ("next_step", 1200),
    ("pitfalls_and_dead_ends", 1200),
    ("workspace_state", 500),
)
CAPSULE_TOTAL = 6000
# B-5.3 (25.12.2026, AH-384: 887 перечитываний тех же файлов следующими
# сессиями): необязательная карта кода — «файл:строки — что там» — передаёт
# знание кода, а не только «что сделано»; у неё свой бюджет сверх 6000
CAPSULE_OPTIONAL: tuple[tuple[str, int], ...] = (("code_map", 2500),)
_CAPSULE_TITLES = {
    "goal_and_constraints": "Цель и инварианты",
    "done_and_verified": "Сделано и проверено (коммиты, зелёные проверки)",
    "next_step": "Следующий шаг (файл:строка)",
    "pitfalls_and_dead_ends": "Тупики и грабли (что не сработало)",
    "workspace_state": "Состояние workspace (ветка, статус, ресурсы)",
    "code_map": "Карта кода (файл:строки — что там; не перечитывай целиком)",
}
# СТ FNR-22 4.1.4: необязательный раздел «Решения» — в пределах общей суммы
# 6000; решения владельца (каждая строка с источником) отдельно от решений сессии
CAPSULE_DECISIONS_LIMIT = 1000


def _decision_lines(text: str) -> list[str]:
    return [ln.strip().lstrip("-*•").strip() for ln in text.splitlines() if ln.strip()]


def capsule_owner_lines(sections) -> list[str]:
    """Строки подрубрики «владельца» раздела decisions — для проверки источников."""
    dec = sections.get("decisions") if isinstance(sections, dict) else None
    if isinstance(dec, dict) and isinstance(dec.get("owner"), str):
        return _decision_lines(dec["owner"])
    return []


def _decisions_block(dec) -> tuple[list[str], list[str], int]:
    """(строки markdown, ошибки, длина) раздела «Решения» капсулы."""
    from daemon.scheduler.owner_source import FORMAT_HINT, has_ref

    if dec is None or (isinstance(dec, str) and not dec.strip()):
        return [], [], 0
    if isinstance(dec, str):
        owner, session = "", dec.strip()
    elif isinstance(dec, dict):
        owner = str(dec.get("owner") or "").strip()
        session = str(dec.get("session") or "").strip()
    else:
        return [], ["decisions: строка или объект {owner, session}"], 0
    errors: list[str] = []
    size = len(owner) + len(session)
    if size > CAPSULE_DECISIONS_LIMIT:
        errors.append(f"decisions: {size} симв. — лимит {CAPSULE_DECISIONS_LIMIT}, сократи")
    bare = [ln for ln in _decision_lines(owner) if not has_ref(ln)]
    if bare:
        errors.append(f"decisions.owner: «{bare[0][:80]}» без источника. {FORMAT_HINT}")
    if not owner and not session:
        return [], errors, 0
    md = ["", "## Решения", "### Владельца (с источником)", owner or "—"]
    md += ["### Сессии (обоснование)", session or "—"]
    return md, errors, size


def build_capsule_md(sections: dict) -> str:
    """Валидирует секции капсулы (тип/лимиты/сумма) и собирает markdown.
    ValueError с точным перечнем нарушений — агент исправляет за 1 ход."""
    if not isinstance(sections, dict):
        raise ValueError("sections должен быть объектом с 5 секциями капсулы")
    errors: list[str] = []
    clean: dict[str, str] = {}
    for key, limit in CAPSULE_SECTIONS:
        val = sections.get(key)
        if val is None:
            errors.append(f"{key}: секция обязательна")
            continue
        if not isinstance(val, str):
            errors.append(f"{key}: должна быть строкой")
            continue
        text = val.strip()
        if not text:
            errors.append(f"{key}: пустая секция")
            continue
        if len(text) > limit:
            errors.append(f"{key}: {len(text)} симв. — лимит {limit}, сократи")
            continue
        clean[key] = text
    decisions_md, dec_errors, dec_size = _decisions_block(sections.get("decisions"))
    errors += dec_errors
    total = sum(len(t) for t in clean.values()) + dec_size
    if total > CAPSULE_TOTAL:
        errors.append(f"сумма секций {total} симв. — лимит {CAPSULE_TOTAL}")
    optional: dict[str, str] = {}
    for key, limit in CAPSULE_OPTIONAL:
        val = sections.get(key)
        if isinstance(val, str) and val.strip():
            if len(val.strip()) > limit:
                errors.append(f"{key}: {len(val.strip())} симв. — лимит {limit}, сократи")
            else:
                optional[key] = val.strip()
    if errors:
        raise ValueError("капсула не принята: " + "; ".join(errors))
    lines = ["# Handoff-капсула (миграция контекста, FNR-21)"]
    for key, _limit in CAPSULE_SECTIONS:
        lines += ["", f"## {_CAPSULE_TITLES[key]}", clean[key]]
    lines += decisions_md
    for key, text in optional.items():
        lines += ["", f"## {_CAPSULE_TITLES[key]}", text]
    return "\n".join(lines)


def _record_body(text: str) -> str:
    """Текст записи handoff: до 20000 знаков ВМЕСТЕ с пометкой обрезки —
    иначе CHECK базы отклонял бы саму запись о длинном документе (AC-4.3.3.3)."""
    if len(text) <= HANDOFF_BODY_LIMIT:
        return text
    return text[: HANDOFF_BODY_LIMIT - len(TRUNCATE_MARK)] + TRUNCATE_MARK


def _document_path(project_path: str, repo_path: str | None, task_code: str) -> Path:
    """Контейнерный путь файла документа: корень целевого репозитория задачи
    (мультирепозиторий — одна формула task_repo_root с cwd прогона и слиянием)."""
    from infrastructure.paths import host_to_container, task_repo_root

    root = host_to_container(task_repo_root(project_path, repo_path))
    return Path(root) / HANDOFF_SUBDIR / f"{task_code}.md"


async def _worktree_state(cwd: str | None) -> str:
    """Сводка состояния рабочей копии для запасного документа (git status
    --porcelain): категории изменений + до 10 путей. Образец обращения —
    daemon/checks.py (worktree_fingerprint); сбой git не роняет документ."""
    if not cwd:
        return "рабочая копия недоступна (прогон без каталога репозитория)"
    try:
        proc = await asyncio.create_subprocess_exec(
            "git",
            "status",
            "--porcelain",
            cwd=str(cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
    except (OSError, asyncio.TimeoutError):
        return "состояние рабочей копии неизвестно (git недоступен)"
    if proc.returncode != 0:
        return f"git недоступен: {(err.decode(errors='replace').strip() or 'не репозиторий')[:200]}"
    entries = [line for line in out.decode(errors="replace").splitlines() if line.strip()]
    if not entries:
        return "чисто — незафиксированных изменений нет"
    staged = [e for e in entries if e[0] not in (" ", "?")]
    unstaged = [e for e in entries if e[0] == " " and e[1] != " "]
    untracked = [e for e in entries if e.startswith("??")]
    parts = [f"изменений: {len(entries)}"]
    if staged:
        parts.append(f"в индексе {len(staged)}")
    if unstaged:
        parts.append(f"не в индексе {len(unstaged)}")
    if untracked:
        parts.append(f"не отслеживаются {len(untracked)}")
    lines = ["; ".join(parts), *entries[:10]]
    if len(entries) > 10:
        lines.append(f"… и ещё {len(entries) - 10}")
    return "\n".join(f"- {line}" for line in lines)


async def _open_checklist_items(session, task_id) -> list[dict]:
    """Открытые пункты чеклиста (не done/closed) по всем видам — тот же
    источник истины «с чего продолжить», что у targeted-retry (run.py)."""
    rows = (
        (
            await session.execute(
                sa.text(
                    "SELECT c.kind AS kind, ci.position AS position, ci.text AS text, "
                    "ci.status AS status FROM checklist_item ci "
                    "JOIN checklist c ON c.id = ci.checklist_id "
                    "WHERE c.task_id = :t AND ci.status NOT IN ('done', 'closed') "
                    "ORDER BY c.kind, ci.position"
                ),
                {"t": str(task_id)},
            )
        )
        .mappings()
        .all()
    )
    return [dict(r) for r in rows]


async def _fallback_document(session, task: Task, run: TaskRun, cwd: str | None, report) -> str:
    """Запасной документ демона из фактов прогона (агент не оставил handoff_md,
    в т.ч. исход без отчёта — no_report/timeout_*): пометка «Составлен демоном»,
    время работы, открытые пункты, состояние рабочей копии, последние действия."""
    now = dt.datetime.now(dt.timezone.utc)
    started = run.started_at or now
    stopped = run.stopped_at or now
    if started.tzinfo is None:
        started = started.replace(tzinfo=dt.timezone.utc)
    if stopped.tzinfo is None:
        stopped = stopped.replace(tzinfo=dt.timezone.utc)
    minutes = max(0, int((stopped - started).total_seconds() // 60))

    lines: list[str] = [
        f"# Документ передачи — {task.code}",
        "",
        "> **Составлен демоном** — агент не оставил документ передачи; факты прогона.",
        "",
        "## Время работы",
        f"- прогон запущен: {started:%Y-%m-%d %H:%M} UTC",
        f"- остановлен по запросу: {(run.stop_requested_at or now):%Y-%m-%d %H:%M} UTC",
        f"- работа заняла около {minutes} мин",
        "",
        "## Открытые пункты чеклиста (с чего продолжить)",
    ]
    items = await _open_checklist_items(session, task.id)
    if items:
        lines += [f"- [{i['kind']} #{i['position']}] {i['text']} ({i['status']})" for i in items]
    else:
        lines.append("- открытых пунктов нет")
    lines += ["", "## Состояние рабочей копии", await _worktree_state(cwd), ""]
    lines.append("## Последние действия")
    acts = await handoff_lines(session, str(run.id), limit=8)
    if acts:
        lines += acts
    else:
        lines.append("- лог прогона пуст — агент не успел начать работать")
    if report is not None and report.outcome_code:
        lines += ["", f"Исход раннера: {report.outcome_code}"]
    if report is not None and report.summary_md.strip():
        lines += ["", "Резюме агента:", report.summary_md.strip()[:1000]]
    return "\n".join(lines) + "\n"


# коды причин определены в helpers.py (HANDOFF_CONTEXT_CODES) — реэкспорт
# здесь сохраняет прежний путь импорта для читателей handoff-модуля

# заголовок секции контекста — формулировка СТ §4.3.4
CONTEXT_SECTION_TITLE = "## Handoff — документ предыдущего агента"


async def last_interrupt_run_id(session, task_id, agent_id, status_key) -> str | None:
    """id обрыва, с которого продолжать: последний закрытый прогон ЭТОГО ЖЕ
    статуса, если он оборван (failed/interrupted); иначе None (§4.3.4)."""
    # решает ПОСЛЕДНИЙ закрытый прогон этапа (AC-4.3.4.6): успех после обрыва
    # гасит старую капсулу. Раньше success пропускался, а фолбэк брал обрыв
    # любого этапа — ПСИ-редактор получал капсулу составителя, составитель —
    # устаревшую «ждём ревизию» (AH-384, 26.12.2026)
    del agent_id  # статус определяет этап; агент этапа может смениться
    row = (
        await session.execute(
            sa.text(
                "SELECT id, outcome FROM task_run WHERE task_id = :t "
                "AND finished_at IS NOT NULL AND status_key = :sk "
                "ORDER BY started_at DESC LIMIT 1"
            ),
            {"t": str(task_id), "sk": status_key},
        )
    ).first()
    if row is None or row[1] not in ("failed", "interrupted"):
        return None
    return str(row[0])


async def handoff_document_block(session, task_id, run_id) -> str | None:
    """Готовая секция «Handoff — документ предыдущего агента» для контекста
    следующего прогона (СТ FNR_17 §4.3.4) — или None, когда секции не должно быть.

    Прогон run_id закрыт с кодом handoff|paused → ПОЛНЫЙ текст последней записи
    task_artifact (kind='handoff', ORDER BY version DESC LIMIT 1) ИЗ БАЗЫ:
    файл .harness/handoffs не читается (папка может быть недоступна вместе с
    рабочей копией), текст не усекается — лимит записи §4.3.3 контекст не
    повторяет. Иная причина закрытия или записи нет — None: вызывающий
    остаётся на прежнем запасном блоке последних действий (§4.3.4.3);
    решает причина ПОСЛЕДНЕГО прогона, а не свежесть документа (§4.3.4.6).
    """
    reason = (
        await session.execute(
            sa.text("SELECT reason_code FROM task_run WHERE id = :r"), {"r": str(run_id)}
        )
    ).scalar_one_or_none()
    if (reason or "") not in HANDOFF_CONTEXT_CODES:
        return None
    body = (
        await session.execute(
            sa.text(
                "SELECT body_md FROM task_artifact WHERE task_id = :t AND kind = 'handoff' "
                "ORDER BY version DESC LIMIT 1"
            ),
            {"t": str(task_id)},
        )
    ).scalar_one_or_none()
    if not (body or "").strip():
        return None
    return f"{CONTEXT_SECTION_TITLE}\n\n{body}"


class HandoffMixin:
    """Приём остановленного прогона (СТ FNR_17 §4.3.3); подключается в Daemon."""

    async def _pause_zone_reason(self, session, task) -> str | None:
        """Активная пауза для гейта приёма (AH-290, AC-4.4.1.2): конкретная
        зона раньше общей (как в stops.py) — «пауза проекта X» при
        project.paused, иначе «пауза конвейера» при daemon.paused=true.
        Пауз нет — None. Провайдерные паузы (paused_connections) — не зона
        приёма: обрыв провайдера не передача работы, отчёт применяется по
        обычным правилам (dossier §5.2)."""
        project = await session.get(Project, task.project_id)
        if project is not None and project.paused:
            return f"пауза проекта {project.mnemonic}"
        paused = (
            await session.execute(
                sa.text("SELECT value FROM app_setting WHERE key = 'daemon.paused'")
            )
        ).scalar_one_or_none()
        if paused == "true":
            return "пауза конвейера"
        return None

    async def _save_handoff_document(
        self, session, task, text: str, created_by
    ) -> tuple[Path | None, int, str | None]:
        """Общий сохранитель документа передачи (СТ FNR_17 §4.3.3.2 п.8–11),
        один для обоих путей приёма — ветки отчёта агента (_accept_stopped_run)
        и принудительной остановки (stops.py, AH-326): файл
        `.harness/handoffs/<код>.md` — полный текст, перезапись при повторной
        остановке; запись task_artifact kind=handoff версии max+1 — текст через
        _record_body (лимит 20000 с пометкой обрезки, CHECK базы). Возвращает
        (путь файла, версия записи, пометка о файле). Каталог недоступен (п.9)
        или у проекта нет пути (п.10) — файла нет, запись есть, пометка —
        для хроники вызывающего."""
        from repository.models import TaskArtifact

        project = await session.get(Project, task.project_id)
        file_note: str | None = None
        file_path: Path | None = None
        if not project or not project.path:
            file_note = (
                "Файл документа передачи не записан: у проекта нет пути — "
                "текст только в записи артефакта"
            )
        else:
            file_path = _document_path(project.path, task.repo_path, task.code)
            try:
                file_path.parent.mkdir(parents=True, exist_ok=True)
                file_path.write_text(text, encoding="utf-8")
            except OSError as err:
                file_note = (
                    f"Файл документа передачи не записан ({str(err)[:200]}) — "
                    "текст только в записи артефакта"
                )
                file_path = None
        ver = (
            await session.execute(
                sa.text(
                    "SELECT coalesce(max(version),0)+1 FROM task_artifact "
                    "WHERE task_id = :t AND kind = 'handoff'"
                ),
                {"t": str(task.id)},
            )
        ).scalar_one()
        session.add(
            TaskArtifact(
                task_id=task.id,
                kind="handoff",
                version=ver,
                body_md=_record_body(text),
                created_by=created_by,
            )
        )
        return file_path, ver, file_note

    async def _accept_stopped_run(
        self, task, agent, report, cfg, run_id: str | None, run_cwd: str | None
    ) -> bool:
        """Точка приёма из run.py (после _after_run, до circuit-breaker и
        _apply_report): fresh-чтение строки прогона. Отчёт применяется
        полностью только по ОТКРЫТОМУ прогону без запроса на остановку и вне
        паузы (СТ FNR_17 §4.4.1, AH-290) — три гейта до обычного применения:

        1. прогон ЗАКРЫТ до применения (ручной перехват ФТ-ah-32, свип) —
           отчёт не применяется вовсе: статус/чеклист/связи/подзадачи не
           меняются, остаётся запись хроники о неприменённом отчёте
           (AC-4.4.1.1); проверяется первым — у перехвата стоп-запроса нет;
        2. стоп-запрос установлен (AH-288) — передача работы, как прежде;
        3. пауза активна (конвейера/проекта) — та же передача работы, зонная
           причина в хронике и детали прогона (AC-4.4.1.2).

        True — отчёт применён не будет (передача работы или закрытый прогон).
        False — обычное применение отчёта ИЛИ задача сошла со статуса
        прогона: работает прежняя ветка [незавершённый отчёт]
        (_apply_report_txn) — документ не составляется (решение dossier §5.5).
        Сбой приёма не роняет прогон: возврат False отдаёт отчёт обычному пути.
        """
        if not run_id:
            return False
        try:
            async with self._maker() as session:
                run = (
                    await session.execute(sa.select(TaskRun).where(TaskRun.id == str(run_id)))
                ).scalar_one_or_none()
                if run is None:
                    return False
                fresh = (
                    await session.execute(sa.select(Task).where(Task.code == task.code))
                ).scalar_one()
                if fresh.status_key != run.status_key:
                    # гвард stale: задача ушла со статуса прогона — прежняя ветка
                    return False

                # гейт 1: прогон закрыт ДО применения — отчёт не применяется
                if run.finished_at is not None:
                    from repository.models import Chronicle

                    summary = (report.summary_md or "").strip() if report is not None else ""
                    session.add(
                        Chronicle(
                            task_id=fresh.id,
                            event_type="agent",
                            author_id=agent.id,
                            author_kind="agent",
                            message=(
                                "Отчёт не применён: прогон закрыт до применения "
                                "(перехват человека или освобождение резерва) — "
                                + (summary[:300] or "текст отчёта пуст")
                            ),
                        )
                    )
                    await session.commit()
                    return True

                # гейты 2/3: стоп-запрос (AH-288) либо активная пауза (AH-290)
                zone: str | None = None
                if run.stop_requested_at is None:
                    zone = await self._pause_zone_reason(session, fresh)
                    if zone is None:
                        return False

                handoff_md = report.handoff_md if report is not None else None
                fallback = not (handoff_md or "").strip()
                # стоп-кран окна контекста (явный маркер watermark в логе) — перенос
                # работы, не остановка человеком (25.12.2026): честная причина и
                # код context_migration; ручная остановка человеком — как прежде
                from daemon.scheduler.helpers import is_context_stop

                ctx_stop = (
                    zone is None
                    and not run.project_deleting
                    and await self._pause_zone_reason(session, fresh) is None
                    and await is_context_stop(session, run_id)
                )
                if fallback:
                    text = await _fallback_document(session, fresh, run, run_cwd, report)
                    reason_code = "context_migration" if ctx_stop else "paused"
                else:
                    # документ сохраняется как есть: файл — точная копия отчёта
                    text = handoff_md
                    reason_code = "context_migration" if ctx_stop else "handoff"

                # прогон закончился: его открытые вопросы закрываются —
                # человек не отвечает в пустоту (как в _apply_report_txn)
                from daemon.questions import close_open_questions

                await close_open_questions(session, run_id)
                # комментарии агента сохраняются (решение dossier §5.4):
                # обычный блок комментариев в run.py не выполняется — ветка
                # возвращается до него, чтобы [handoff]-комментарий не
                # дублировал документ
                if report is not None and report.comments:
                    from repository.models import TaskComment

                    for body in report.comments[:5]:
                        session.add(
                            TaskComment(task_id=fresh.id, author_id=agent.id, body=body[:4000])
                        )

                # файл + запись вида handoff — общий сохранитель (СТ §4.3.3.2
                # п.8–11): файл — полный текст с перезаписью при повторной
                # остановке, запись — версия max+1 (повторная остановка даёт v2);
                # недоступный каталог / нет пути — файла нет, запись есть
                file_path, ver, file_note = await self._save_handoff_document(
                    session, fresh, text, agent.id
                )
                where = f", файл {file_path}" if file_path else ""
                zone_note = f"; {zone}" if zone else ""
                if fallback:
                    session.add(
                        _chronicle(
                            fresh.id,
                            "agent",
                            f"Документ передачи составлен демоном (агент не оставил документ) — "
                            f"запись handoff v{ver}{where}, причина paused{zone_note}",
                        )
                    )
                else:
                    session.add(
                        _chronicle(
                            fresh.id,
                            "agent",
                            f"Документ передачи принят от агента — запись handoff v{ver}{where}"
                            f"{zone_note}",
                        )
                    )
                if file_note:
                    session.add(_chronicle(fresh.id, "agent", file_note))

                # обновления чеклиста применяются; переход, связи и подзадачи —
                # НЕ применяются (СТ молчит — решение dossier §5.4, следующий
                # прогон переотчитается)
                if report is not None and report.checklist_updates:
                    await self._apply_checklist_updates(session, fresh, report)

                # закрытие: «прерван» + код handoff|paused, stopped_at (CHECK
                # требует stop_requested_at — при паузе без запроса условный
                # UPDATE ниже остаётся честным no-op); статус задачи и
                # retry_count НЕ меняются
                if ctx_stop:
                    head = "окно контекста переполнено — перенос в новую сессию"
                else:
                    head = f"работа остановлена ({zone})" if zone else "остановлен по запросу"
                detail = (
                    f"{head} — агент не оставил документ, составлен демоном"
                    if fallback
                    else f"{head} — документ передачи принят"
                )
                await release_reservation(
                    session,
                    fresh.id,
                    run_id,
                    "interrupted",
                    detail,
                    reason_code=reason_code,
                    commit=False,
                )
                await session.execute(
                    sa.text(
                        "UPDATE task_run SET stopped_at = :n "
                        "WHERE id = :r AND stop_requested_at IS NOT NULL"
                    ),
                    {"n": dt.datetime.now(dt.timezone.utc), "r": str(run_id)},
                )
                await session.commit()
                return True
        except Exception:  # noqa: BLE001 — приём не должен ронять прогон
            import logging

            logging.getLogger("daemon").warning(
                "приём остановленного прогона не удался: %s", task.code, exc_info=True
            )
            return False

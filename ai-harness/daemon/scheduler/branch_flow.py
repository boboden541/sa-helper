"""Ветки задач по релизной политике 24.12.2026 (infrastructure/git/branches.py):
рабочие копии, догон родителя перед прогоном, слияние перед done. Агент
никогда не пишет в базовую ветку: задача истории вливается в ветку истории,
история и одиночная задача ждут PR человека.

Миксин BranchFlowMixin подключается в Daemon (core).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import sqlalchemy as sa
from domain.model.enums import GIT_TASK_TYPES
from infrastructure.paths import host_to_container, task_repo_root
from repository.models import Project, Task, TaskBranch

from daemon.scheduler.base_sync import (
    merge_base_into_sync_task,
    on_story_sync,
    rerere_note,
    sync_merge_guard,
)
from daemon.scheduler.helpers import _chronicle, log


class BranchFlowMixin:
    async def _ensure_worktree(self, session, task):
        """worktree — поведение статуса (ensure_worktree, ФНР-16). Задача
        истории ответвляется от ветки истории (рабочая копия истории
        заводится здесь же), история и одиночная задача — от базовой ссылки."""
        from domain.flow.behaviors import ENSURE_WORKTREE, has_behavior
        from infrastructure.git.branches import branch_exists
        from infrastructure.git.worktree import ensure_task_worktree
        from usecase.task.git_refs import task_git_refs

        if not await has_behavior(session, task, ENSURE_WORKTREE):
            return None
        type_key = (
            await session.execute(
                sa.text("SELECT key FROM task_type WHERE id = :i"), {"i": str(task.task_type_id)}
            )
        ).scalar_one()
        if type_key not in GIT_TASK_TYPES:
            return None
        project = await session.get(Project, task.project_id)
        # ФТ-FNR15-09, сценарий А: корень-контейнер (не git) без repo_path —
        # ветки/worktree не заводим, прогон работает в корне
        if not project.path:
            return None
        if not task.repo_path and not (Path(host_to_container(project.path)) / ".git").exists():
            return None
        refs = await task_git_refs(session, task, fetch=True)
        if refs is None:
            return None
        if type_key == "story":
            # ветка истории появляется с первой дочерней задачей; история
            # без кода проходит ПСИ в корне, как раньше
            if not await branch_exists(Path(refs.root), refs.branch):
                return None
            wt = await ensure_task_worktree(
                project.path, task.code, refs.base, repo_path=task.repo_path, branch=refs.branch
            )
            await self._upsert_task_branch(session, project, task, str(wt), refs.branch)
            return wt
        if refs.story_code and refs.story_branch:
            story = await session.get(Task, task.story_id)
            swt = await ensure_task_worktree(
                project.path,
                story.code,
                refs.base,
                repo_path=task.repo_path,
                branch=refs.story_branch,
            )
            await self._upsert_task_branch(session, project, story, str(swt), refs.story_branch)
        wt = await ensure_task_worktree(
            project.path, task.code, refs.parent, repo_path=task.repo_path, branch=refs.branch
        )
        await self._upsert_task_branch(session, project, task, str(wt), refs.branch)
        return wt

    async def _upsert_task_branch(
        self, session, project, task, wt_path: str | None = None, branch: str | None = None
    ) -> None:
        """Writer строки task_branch (ФТ-FNR14-03): пишем при создании worktree
        и добиваем при слиянии; idempotent по uq task_branch.task_id. Имя
        ветки фиксируется первой записью и дальше не меняется."""
        import uuid

        from infrastructure.git.worktree import worktree_path_for
        from sqlalchemy.dialects.postgresql import insert as pg_insert

        root = host_to_container(task_repo_root(project.path, task.repo_path))
        path = (wt_path or str(worktree_path_for(root, task.code)))[:500]
        # INSERT … ON CONFLICT: дети одной истории стартуют одним тиком и
        # заводят строку ветки истории одновременно — SELECT-then-INSERT
        # ронял подготовку UniqueViolation (AH-385/386 24.12)
        await session.execute(
            pg_insert(TaskBranch.__table__)
            .values(
                id=uuid.uuid4(),
                task_id=task.id,
                branch_name=(branch or f"task/{task.code}")[:64],
                worktree_path=path,
            )
            .on_conflict_do_update(index_elements=["task_id"], set_={"worktree_path": path})
        )
        # коммит делает вызывающий (тиковая транзакция/merge-блок уже с ним)

    async def _sync_before_run(self, session, task, worktree, kind) -> tuple[str, list[str]]:
        """Догон родителя перед прогоном (решение владельца 11.12.2026): задача
        истории — сперва базовая ссылка → ветка истории (в её рабочей копии),
        затем ветка истории → ветка задачи; остальные — база → своя ветка.
        Возвращает (родительская ссылка, конфликтные файлы для агента)."""
        from infrastructure.git.worktree import sync_task_branch
        from usecase.task.git_refs import task_git_refs

        project = await session.get(Project, task.project_id)
        refs = await task_git_refs(session, task) if project and project.path else None
        parent = refs.parent if refs else ((project.base_branch if project else None) or "main")
        if not (worktree and refs and kind in ("work", "review", "acceptance")):
            return parent, []
        proj = host_to_container(project.path)
        if refs.story_code and refs.story_branch:
            st = await sync_task_branch(
                proj, refs.story_code, refs.base, task.repo_path, branch=refs.story_branch
            )
            # СТ FNR-22 4.6.1: конфликт догона базы — сразу задача догона истории
            await on_story_sync(session, task, refs, st)
        sync = await sync_task_branch(proj, task.code, parent, task.repo_path, branch=refs.branch)
        conflict: list[str] = []
        if sync.get("synced"):
            session.add(
                _chronicle(
                    task.id,
                    "auto",
                    f"Ветка задачи синхронизирована с «{parent}» "
                    f"(auto-sync, {str(sync.get('commit'))[:10]})"
                    + (f"; {rerere_note(sync['rerere'])}" if sync.get("rerere") else ""),
                )
            )
        elif sync.get("reason") == "conflict":
            conflict = sync.get("files") or []
            session.add(
                _chronicle(
                    task.id,
                    "auto",
                    f"Догон «{parent}» в ветку задачи: конфликт — разрешение передано агенту "
                    f"({', '.join(conflict[:5]) or 'файлы недоступны'})",
                )
            )
        elif sync.get("reason") == "dirty":
            # пересекающаяся грязь — тоже поручение агенту (коммит + merge):
            # тихий пропуск оставлял ветку на устаревшем срезе, вливание
            # конфликтовало, дозор блокировал NO_PROGRESS (AH-388, 26.12.2026)
            conflict = [f for f in sync.get("files") or [] if not f.startswith(".claude/")]
            session.add(
                _chronicle(
                    task.id,
                    "auto",
                    f"Догон «{parent}» не выполнен: незакоммиченные изменения копии "
                    f"пересекаются с {parent} ({', '.join(conflict[:5]) or 'файлы недоступны'})"
                    + (" — поручено агенту: коммит, затем git merge" if conflict else ""),
                )
            )
        if not conflict and refs.story_code:
            # задача догона: база вливается в её ветку, конфликт — агенту
            override = await merge_base_into_sync_task(session, task, refs, proj)
            if override is not None:
                return override
        return parent, conflict

    async def _merge_before_done(self, session, task) -> None:
        """Перед done (ФТ-ah-37, политика 24.12.2026): задача истории вливается
        в ветку истории; история и одиночная задача не вливаются никуда —
        ветка готова к PR, в базовую вливает человек. GitError (конфликт,
        грязная копия истории) уходит вызывающему — очередь отложенных слияний."""
        from infrastructure.git.branches import branch_exists
        from infrastructure.git.worktree import cleanup_task_worktree
        from usecase.task.git_refs import task_git_refs

        project = await session.get(Project, task.project_id)
        if not project.path:
            return  # seed-задачи тестов без проекта-пути: слияния нет по определению
        # ФТ-FNR15-09, сценарий А: корень проекта — контейнер репозиториев (не git)
        if not task.repo_path and not (Path(host_to_container(project.path)) / ".git").exists():
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    "Слияние не требуется: корень проекта не git-репозиторий "
                    "(документация и задачи без repo_path живут без веток)",
                )
            )
            await session.commit()
            return
        refs = await task_git_refs(session, task)
        if refs is None or not await branch_exists(Path(refs.root), refs.branch):
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Слияние не требуется: репозиторий {task.repo_path} не git"
                    if refs is None
                    else "Слияние не требуется: у задачи нет ветки — работа в основной ветке",
                )
            )
            await session.commit()
            return
        if refs.story_code and refs.story_branch:
            await self._merge_into_story(session, project, task, refs)
        else:
            await self._mark_pr_ready(session, project, task, refs)
        # уборка: чистый worktree больше не нужен (ветка сохраняется)
        try:
            await cleanup_task_worktree(
                host_to_container(project.path), task.code, repo_path=task.repo_path
            )
        except Exception:  # noqa: BLE001 - неуспешная уборка не роняет переход
            log.info("worktree cleanup skipped for %s", task.code, exc_info=True)

    async def _branch_row(self, session, project, task, branch: str) -> TaskBranch:
        await self._upsert_task_branch(session, project, task, branch=branch)
        return (
            await session.execute(sa.select(TaskBranch).where(TaskBranch.task_id == task.id))
        ).scalar_one()

    async def _merge_into_story(self, session, project, task, refs) -> None:
        from infrastructure.git.merge_guard import (
            MergeGuardConfig,
            SiblingWorkLoss,
            loss_listing,
            superseded_siblings,
        )
        from infrastructure.git.protected_paths import allowed_deletions
        from infrastructure.git.worktree import _git, ensure_task_worktree

        from daemon.config import load_daemon_settings

        story = await session.get(Task, task.story_id)
        await ensure_task_worktree(
            project.path, story.code, refs.base, repo_path=task.repo_path, branch=refs.story_branch
        )
        # СТ FNR-22 4.1.2: соседи — дети той же истории (база); их сданная
        # работа — коммиты, влитые в ветку истории (git)
        siblings = (
            await session.execute(
                sa.select(Task.code).where(Task.story_id == task.story_id, Task.id != task.id)
            )
        ).scalars()
        replaced = superseded_siblings(task.description_md)  # «Заменяет работу:»
        cfg = await load_daemon_settings(session)
        guard = MergeGuardConfig.from_settings(
            cfg.get("daemon.merge_guard_max_lines"),
            cfg.get("daemon.merge_guard_exclude"),
            [c for c in siblings if c.upper() not in replaced],
            protected=cfg.get("merge.protected_paths"),
            allowed=allowed_deletions(task.description_md),  # СТ FNR-22 4.6.6 п.5
        )
        from daemon.scheduler.acceptance_merge import acceptance_freeze, note_acceptance_merge

        guard = await acceptance_freeze(session, task, guard, refs.base)  # FNR-22 4.2.4 п.4
        guard = await sync_merge_guard(session, task, refs, guard)  # FNR-22 4.6.1 п.4
        # СТ FNR-22 4.2.5: пакет приёмки истории на предварительном слиянии —
        # пачка не готова → StoryPackPending (очередь), регрессия → возврат
        await self._merge_prechecks(refs, guard)  # дешёвые отказы — до дорогого пакета
        pack = await self._story_pack_gate(session, story, task, refs)
        try:
            git_info = await self._merge_story_child(project, task, refs, story, guard)
        except SiblingWorkLoss as loss:
            # 4.1.2 п. 7: удаление допускается, если проверки соседа зелёные
            allowed = await self._sibling_checks_green(session, story, pack, loss.violations)
            if not allowed:
                raise
            codes = (guard.sibling_codes or frozenset()) - allowed
            git_info = await self._merge_story_child(
                project, task, refs, story, dataclasses.replace(guard, sibling_codes=codes)
            )
            session.add(
                _chronicle(
                    story.id,
                    "MERGE_GUARD",
                    f"{task.code}: удаление сданной работы {', '.join(sorted(allowed))} допущено "
                    f"— проверки соседа зелёные на предварительном слиянии "
                    f"(check:{str(pack.batch_id)[:8]}):\n{loss_listing(loss.violations)}",
                )
            )
        tb = await self._branch_row(session, project, task, refs.branch)
        tb.head_commit = git_info.get("head_commit") or tb.head_commit
        tb.diff_stats = git_info.get("diff_stats") or tb.diff_stats
        merge_commit = git_info.get("merge_commit")
        # None = «уже смёржено» — метаданные прошлого слияния не перезаписываем
        if merge_commit:
            tb.merge_commit = merge_commit
            tb.merged_at = sa.func.now()
            await note_acceptance_merge(session, task, story, refs.root, merge_commit)
            if replaced:
                session.add(
                    _chronicle(
                        story.id,
                        "MERGE_GUARD",
                        f"{task.code}: замена влитой работы {', '.join(sorted(replaced))} задумана "
                        "постановкой (строка «Заменяет работу:») — защита вливания её не считала",
                    )
                )
            if pack is not None:  # 4.2.5 п. 4: тот же пакет — на вершине ветки истории
                head = await _git(["rev-parse", f"refs/heads/{refs.story_branch}"], cwd=refs.root)
                self._mark_story_branch_pending(session, story, head)
                self._schedule_story_branch_pack(story, str(refs.root), refs.story_branch, head)
            session.add(
                _chronicle(
                    task.id,
                    "agent",
                    f"Ветка {refs.branch} влита в ветку истории {refs.story_branch} "
                    f"({str(merge_commit)[:10]}); в базовую ветку историю вливает человек через PR",
                )
            )
        elif tb.merged_at is None:
            # ветка уже в истории (нечего вливать) — факт вливания для соседей (FNR-22 4.2.3)
            tb.merged_at = sa.func.now()
        if git_info.get("rerere"):  # СТ FNR-22 4.6.7 п.2
            session.add(_chronicle(task.id, "auto", rerere_note(git_info["rerere"])))
        await session.commit()

    async def _merge_prechecks(self, refs, guard) -> None:
        """Детерминированные отказы вливания без стенда: удаление защищённых
        файлов (4.6.6) и правка каталога приёмки (4.2.4) — пакет истории не
        поднимается ради вливания, которое всё равно будет остановлено."""
        from infrastructure.git.branches import branch_exists
        from infrastructure.git.frozen_paths import check_frozen_paths
        from infrastructure.git.protected_paths import check_protected_deletions

        root = Path(refs.root)
        if not await branch_exists(root, refs.branch):
            return
        await check_protected_deletions(
            root,
            refs.branch,
            refs.story_branch,
            guard.protected_paths,
            guard.allowed_deletions,
            guard.base_deletions_ref,
        )
        await check_frozen_paths(root, refs.branch, refs.story_branch, guard)

    async def _merge_story_child(self, project, task, refs, story, guard):
        from infrastructure.git.worktree import merge_into_branch

        return await merge_into_branch(
            host_to_container(project.path),
            task.code,
            refs.story_branch,
            story.code,
            repo_path=task.repo_path,
            keep_paths=[story.psi_path or "", ".harness"],
            guard=guard,
        )

    async def _mark_pr_ready(self, session, project, task, refs) -> None:
        from infrastructure.git.branches import branch_summary

        summary = await branch_summary(Path(refs.root), refs.branch, refs.base)
        tb = await self._branch_row(session, project, task, refs.branch)
        tb.head_commit = summary.head_commit or tb.head_commit
        if summary.diff_stat:
            tb.diff_stats = {"stat": summary.diff_stat}
        base_name = project.base_branch or "main"
        session.add(
            _chronicle(
                task.id,
                "agent",
                f"Ветка {refs.branch} готова к PR в {base_name}: коммитов поверх {refs.base} — "
                f"{summary.ahead}. В {base_name} вливает человек: "
                f"git push -u origin {refs.branch} → Pull Request",
            )
        )
        await session.commit()

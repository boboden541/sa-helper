"""Защита ветки истории от удаления сданной работы соседей (СТ FNR-22 4.1.2).

Инцидент AH-384 (26.12.2026): задача основы AH-385 подтянула ветку истории с
влитым редизайном настроек AH-389, своим коммитом удалила его (2746 строк) —
и вливание прошло чисто: git видит обычную правку, а не конфликт."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import sqlalchemy as sa
from infrastructure.git import merge_guard as mg
from infrastructure.git.merge_guard import MergeGuardConfig, SiblingWorkLoss
from infrastructure.git.worktree import GitError, _merge_locked

STORY = "story/S-1-redizayn"


def _git(cwd: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert res.returncode == 0, (args, res.stderr)
    return res.stdout


def _write(path: Path, lines: int, prefix: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(f"{prefix} строка {i}\n" for i in range(lines)), encoding="utf-8")


def _commit_all(cwd: Path, msg: str) -> None:
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-qm", msg)


def _repo(tmp_path: Path, story: str = STORY, sibling: str = "S-2", own: str = "S-3") -> Path:
    """main → ветка истории; сосед добавил файл настроек и 20 строк в общий
    файл и влит в историю; своя задача подтянула историю (как AH-385)."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "t")
    _write(root / "app" / "shared.ts", 5, "база")
    _write(root / "pkg" / "package-lock.json", 5, "lock")
    _commit_all(root, "base")
    _git(root, "branch", story)
    _git(root, "checkout", "-qb", f"task/{own}", story)
    _write(root / "app" / "board.ts", 8, "доска")
    _commit_all(root, "own: доска")
    _git(root, "checkout", "-qb", f"task/{sibling}", story)
    _write(root / "settings" / "flowModel.ts", 30, "граф")
    with (root / "app" / "shared.ts").open("a", encoding="utf-8") as fh:
        fh.write("".join(f"настройки {i}\n" for i in range(20)))
    with (root / "pkg" / "package-lock.json").open("a", encoding="utf-8") as fh:
        fh.write("".join(f"dep {i}\n" for i in range(30)))
    _commit_all(root, "sibling: редизайн настроек")
    _git(root, "checkout", "-q", story)
    _git(root, "merge", "--no-ff", "-qm", f"Merge task/{sibling} into {story}", f"task/{sibling}")
    _git(root, "checkout", "-q", f"task/{own}")
    _git(root, "merge", "--no-ff", "-qm", f"Merge {story} into task/{own}", story)
    return root


def _story_wt(root: Path, tmp_path: Path, story: str = STORY) -> Path:
    _git(root, "checkout", "-q", "main")
    wt = tmp_path / "story-wt"
    _git(root, "worktree", "add", "-q", str(wt), story)
    return wt


def _cfg(**kw) -> MergeGuardConfig:
    return MergeGuardConfig(sibling_codes=frozenset({"S-2"}), **kw)


async def test_ah385_deleting_sibling_work_is_rejected(tmp_path):
    """AC-4.1.2.1: своим коммитом после догона задача удаляет файл соседа и его
    строки в общем файле — вливание не выполняется, перечень содержит файлы."""
    root = _repo(tmp_path)
    (root / "settings" / "flowModel.ts").unlink()
    _write(root / "app" / "shared.ts", 5, "база")
    _commit_all(root, "Доска: definite-размещение")  # заголовок не про настройки — как 99317a5
    wt = _story_wt(root, tmp_path)
    tip = _git(wt, "rev-parse", "HEAD").strip()
    with pytest.raises(SiblingWorkLoss) as exc:
        await _merge_locked(root, "task/S-3", STORY, wt, None, _cfg())
    found = {(v.sibling, v.path): v for v in exc.value.violations}
    assert found[("S-2", "settings/flowModel.ts")].file_deleted
    assert found[("S-2", "settings/flowModel.ts")].lines == 30
    assert found[("S-2", "app/shared.ts")].lines == 20
    assert found[("S-2", "app/shared.ts")].sample[0].startswith("настройки")
    assert "pkg/package-lock.json" not in exc.value.files, "lock-файл вне проверки"
    assert "S-2" in str(exc.value) and "Вливание остановлено" in str(exc.value)
    assert _git(wt, "rev-parse", "HEAD").strip() == tip, "ветка истории не тронута"
    listing = mg.loss_listing(exc.value.violations)
    assert "S-2 → settings/flowModel.ts → удалён файл, строк соседа: 30" in listing


async def test_rename_of_sibling_file_is_not_a_violation(tmp_path):
    """AC-4.1.2.2: перенос файла соседа без изменения содержимого — не удаление."""
    root = _repo(tmp_path)
    _git(root, "mv", "settings/flowModel.ts", "settings/flow_model.ts")
    _git(root, "commit", "-qm", "own: переименование")
    wt = _story_wt(root, tmp_path)
    info = await _merge_locked(root, "task/S-3", STORY, wt, None, _cfg())
    assert info["merge_commit"], "вливание выполнено"


async def test_lockfile_regeneration_is_not_a_violation(tmp_path):
    """AC-4.1.2.3: перегенерация lock-файла убирает строки соседа — не нарушение."""
    root = _repo(tmp_path)
    _write(root / "pkg" / "package-lock.json", 5, "lock")
    _commit_all(root, "own: npm install")
    wt = _story_wt(root, tmp_path)
    info = await _merge_locked(root, "task/S-3", STORY, wt, None, _cfg())
    assert info["merge_commit"]


async def test_small_edit_within_threshold_passes_and_threshold_is_configurable(tmp_path):
    root = _repo(tmp_path)
    text = (root / "app" / "shared.ts").read_text(encoding="utf-8").splitlines(keepends=True)
    (root / "app" / "shared.ts").write_text("".join(text[:-5]), encoding="utf-8")
    _commit_all(root, "own: убрал 5 строк соседа")
    found = await mg.find_sibling_work_loss(root, "task/S-3", STORY, _cfg())
    assert found == [], "5 строк ≤ порога 10"
    strict = await mg.find_sibling_work_loss(root, "task/S-3", STORY, _cfg(max_sibling_lines=3))
    assert strict and strict[0].lines == 5
    off = MergeGuardConfig.from_settings("off", "", ["S-2"])
    assert await mg.find_sibling_work_loss(root, "task/S-3", STORY, off) == []


async def test_without_db_codes_old_main_task_merges_are_not_siblings(tmp_path):
    """Слияния задач прямо в main до политики веток (24.12) — не соседи истории."""
    root = _repo(tmp_path)
    (root / "settings" / "flowModel.ts").unlink()
    _commit_all(root, "own: удалил файл")
    found = await mg.find_sibling_work_loss(root, "task/S-3", STORY, MergeGuardConfig())
    assert {v.path for v in found} == {"settings/flowModel.ts"}, "по имени ветки в сообщении"
    other = MergeGuardConfig(sibling_codes=frozenset({"S-9"}))
    assert await mg.find_sibling_work_loss(root, "task/S-3", STORY, other) == []


async def test_own_earlier_work_is_not_protected_from_itself(tmp_path):
    root = _repo(tmp_path)
    (root / "app" / "board.ts").unlink()
    _commit_all(root, "own: убрал свою доску")
    assert await mg.find_sibling_work_loss(root, "task/S-3", STORY, _cfg()) == []


async def test_prediction_failure_defers_instead_of_silent_pass(tmp_path, monkeypatch):
    """Ветвление «предсказание не удалось»: неизвестность — GitError (очередь
    отложенных слияний), а не молчаливый пропуск."""
    root = _repo(tmp_path)
    real = mg._git_rc

    async def fake(args, cwd):
        if args[:1] == ["merge-tree"]:
            return 129, "", "error: unknown option `write-tree'"
        return await real(args, cwd)

    monkeypatch.setattr(mg, "_git_rc", fake)
    with pytest.raises(GitError) as exc:
        await mg.check_sibling_work_loss(root, "task/S-3", STORY, _cfg())
    assert not isinstance(exc.value, SiblingWorkLoss)
    assert "предсказать" in str(exc.value)


def test_settings_parsing():
    cfg = MergeGuardConfig.from_settings("25", "docs/*, *.svg\ngen/*", ["ah-2"])
    assert cfg.enabled and cfg.max_sibling_lines == 25
    assert cfg.extra_exclude == ("docs/*", "*.svg", "gen/*")
    assert cfg.sibling_codes == frozenset({"AH-2"})
    assert MergeGuardConfig.from_settings("мусор", None).max_sibling_lines == 10
    assert not MergeGuardConfig.from_settings("off", None).enabled


async def _merge_case(_test_db, tmp_path, description: str = ""):
    """VERIFIED-отчёт задачи, удалившей файл влитого соседа.

    Возвращает (maker, code, story_branch, sib_code, root, tip)."""
    from infrastructure.git.worktree import ensure_task_worktree
    from repository.models import Project, Task, User
    from usecase.journal.checklists import put_checklist

    from daemon.runner import agent_runner as ar
    from daemon.scheduler.scheduler import Daemon
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task
    from tests.daemon.test_stale_and_merge import _run_row

    agent_id, code = await _ready_task(_test_db, status="in_testing")
    prefix = code.split("-")[0]
    story_code, sib_code = f"{prefix}-981", f"{prefix}-982"
    story_branch = f"story/{story_code}"
    root = _repo(tmp_path, story=story_branch, sibling=sib_code, own=code)
    (root / "settings" / "flowModel.ts").unlink()
    _commit_all(root, "Доска: definite-размещение")
    _git(root, "checkout", "-q", "main")
    tip = _git(root, "rev-parse", story_branch).strip()
    maker = _maker(_test_db)
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        project = await s.get(Project, task.project_id)
        project.path = str(root)
        for new_code, type_key, status in (
            (story_code, "story", "in_progress"),
            (sib_code, "common_task", "done"),
        ):
            await s.execute(
                sa.text(
                    "INSERT INTO task (id, project_id, code, task_type_id, title, description_md, "
                    "status_key, flow_version_id, priority, author_id) "
                    "SELECT gen_random_uuid(), t.project_id, :nc, tt.id, 'Т', '', :st, "
                    "fv.id, 'medium', t.author_id FROM task t, task_type tt, flow_version fv "
                    "WHERE t.code = :c AND tt.key = :tk AND fv.task_type_id = tt.id "
                    "AND fv.is_current LIMIT 1"
                ),
                {"nc": new_code, "c": code, "tk": type_key, "st": status},
            )
        story = (await s.execute(sa.select(Task).where(Task.code == story_code))).scalar_one()
        sibling = (await s.execute(sa.select(Task).where(Task.code == sib_code))).scalar_one()
        task.story_id = story.id
        if description:
            task.description_md = (
                (task.description_md or "") + "\n\n" + description.format(sib=sib_code)
            )
        sibling.story_id = story.id
        human = (await s.execute(sa.select(User).where(User.name == "Алексей"))).scalar_one()
        await put_checklist(s, human, task, "developer", "# План\nx реализовано")
        await s.execute(
            sa.text(
                "UPDATE flow_transition SET cond_checklist = false "
                "WHERE flow_version_id = :fv AND from_status = 'in_testing' "
                "AND to_status = 'done'"
            ),
            {"fv": str(task.flow_version_id)},
        )
        await s.commit()
        from domain.transition.graph import invalidate_cache

        invalidate_cache()
        await ensure_task_worktree(str(root), story_code, "main", branch=story_branch)
        run = await _run_row(s, task, agent_id, "in_testing")
        agent = await s.get(User, agent_id)
        report = ar.RunReport(
            status="success",
            summary_md="тесты зелёные",
            artifact_md="# qa_report\nok",
            artifact_kind="qa_report",
            proposed_transition={"to": "done", "reason": "приёмка пройдена"},
        )
        assert await daemon._apply_report_txn(s, task, agent, report, {}, str(run.id)) is True
    return maker, code, story_branch, sib_code, root, tip


async def test_violation_returns_task_with_listing_in_context(_test_db, tmp_path):
    """Сквозной путь: VERIFIED-отчёт → вливание остановлено → задача в «В работе»,
    перечень в хронике задачи и истории, комментарии и контексте следующего
    прогона (AC-4.1.2.4); ветка истории не получила merge-коммит задачи."""
    from repository.models import Chronicle, Task, TaskComment
    from usecase.task.context_bundle import build_context_md

    maker, code, story_branch, sib_code, root, tip = await _merge_case(_test_db, tmp_path)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "in_progress", "удаление сданной работы — разработчику"
        assert task.merge_pending_since is None
        own = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(
                        Chronicle.task_id == task.id, Chronicle.rule_code == "MERGE_GUARD"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert own and own[0].startswith("Вливание остановлено:")
        assert f"{sib_code} → settings/flowModel.ts" in own[0]
        story_note = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(
                        Chronicle.task_id == task.story_id, Chronicle.rule_code == "MERGE_GUARD"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert story_note and code in story_note[0]
        comments = (
            (await s.execute(sa.select(TaskComment.body).where(TaskComment.task_id == task.id)))
            .scalars()
            .all()
        )
        assert any("settings/flowModel.ts" in c for c in comments)
        ctx = await build_context_md(s, task)
        assert "## Остановленное вливание" in ctx and "settings/flowModel.ts" in ctx
    assert _git(root, "rev-parse", story_branch).strip() == tip, "в историю ничего не влито"


async def test_declared_supersede_lets_task_replace_sibling_work(_test_db, tmp_path):
    """Переделка влитой работы соседа (редизайн поверх неудачной попытки) —
    строкой постановки «Заменяет работу: <код>»: вливание проходит, в хронике
    истории — запись, что замена задумана постановкой."""
    from repository.models import Chronicle, Task

    maker, code, story_branch, sib_code, root, tip = await _merge_case(
        _test_db, tmp_path, description="Заменяет работу: {sib}"
    )
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        assert task.status_key == "done"
        notes = (
            (
                await s.execute(
                    sa.select(Chronicle.message).where(
                        Chronicle.task_id == task.story_id, Chronicle.rule_code == "MERGE_GUARD"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert any(sib_code in n and "Заменяет работу" in n for n in notes)
    assert _git(root, "rev-parse", story_branch).strip() != tip, "задача влита в историю"


def test_superseded_siblings_parsing():
    text = (
        "Постановка\n- **Заменяет работу:** AH-385, ah-387; AH-390\nЗаменяет сданную работу: AH-1"
    )
    assert mg.superseded_siblings(text, None) == frozenset({"AH-385", "AH-387", "AH-390", "AH-1"})
    assert mg.superseded_siblings("заменяет работу AH-2 без двоеточия") == frozenset()

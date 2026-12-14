"""AC-4.3.2.1–3: ветки задач, worktree, слияние перед done."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from infrastructure.git.worktree import (
    GitError,
    ensure_task_worktree,
    merge_task_branch,
    sync_task_branch,
    worktree_path_for,
)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    # identity локально в репо: merge через production-код создаёт коммит,
    # per-command -c на него не действует (CI-раннер без global identity)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "t@t"], cwd=root, check=True, capture_output=True
    )
    (root / "README.md").write_text("demo\n", encoding="utf-8")
    git("add", ".")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "init")
    return root


async def test_branch_created_once_and_reused(repo):
    """AC-4.3.2.1: первый вход создаёт ветку, повторный не дублирует."""
    wt = await ensure_task_worktree(str(repo), "AH-7", "main")
    assert (wt / ".git").exists()
    assert worktree_path_for(str(repo), "AH-7") == wt
    # файл агента в worktree живёт на ветке задачи
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    # повторный вход возвращает тот же worktree, изменений ветки нет
    wt2 = await ensure_task_worktree(str(repo), "AH-7", "main")
    assert wt2 == wt


async def test_merge_before_done(repo):
    wt = await ensure_task_worktree(str(repo), "AH-8", "main")
    (wt / "feature.txt").write_text("изменение\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "work"],
        cwd=wt,
        check=True,
        capture_output=True,
    )
    first = await merge_task_branch(str(repo), "AH-8", "main")
    _readme = (repo / "README.md").read_text(encoding="utf-8")
    assert (repo / "feature.txt").exists()  # слияние попало в базовую
    assert first["merge_commit"], "первое слияние возвращает merge_commit"

    # повторное слияние смёрженной ветки: merge_commit=None = «нового слияния
    # не было» — демон сохранит прежние метаданные, не перезапишет их чужим
    # HEAD базы (анализ 06.11: «Already up to date» отдавал tip базы)
    second = await merge_task_branch(str(repo), "AH-8", "main")
    assert second["merge_commit"] is None
    assert second["head_commit"] == first["head_commit"]


async def test_merge_conflict_raises(repo):
    """AC-4.3.2.2: конфликт → GitError (демон переводит в blocked)."""
    wt = await ensure_task_worktree(str(repo), "AH-9", "main")
    (wt / "README.md").write_text("task version\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "task edit"],
        cwd=wt,
        check=True,
        capture_output=True,
    )
    # базовая ушла вперёд с конфликтом
    subprocess.run(["git", "checkout", "main"], cwd=repo, check=True, capture_output=True)
    (repo / "README.md").write_text("base version\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "base edit"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    with pytest.raises(GitError):
        await merge_task_branch(str(repo), "AH-9", "main")


def test_task_repo_root_formula():
    """Единая формула корня целевого репозитория (анализ 30.10.2026): cwd
    прогона без worktree, worktree и слияние считали корень по-разному —
    cwd прогона терял repo_path (мультирепозиторий 29.10.2026)."""
    from infrastructure.paths import task_repo_root

    assert task_repo_root("/ws/proj", None) == "/ws/proj"
    assert task_repo_root("/ws/proj", "tc-admin") == "/ws/proj/tc-admin"
    assert task_repo_root("/ws/proj/", "a/b") == "/ws/proj/a/b"
    assert task_repo_root("", "x") == "/x"


async def test_merge_refuses_dirty_checkout(repo):
    """Слияние не трогает грязную рабочую копию человека (анализ 30.10.2026):
    раньше checkout базовой в грязном репо давал ложный «конфликт слияния»
    и сжигал попытки без вины агента."""
    from infrastructure.git.worktree import merge_task_branch

    subprocess.run(
        ["git", "checkout", "-b", "task/AH-10", "main"], cwd=repo, check=True, capture_output=True
    )
    # грязь = изменение отслеживаемого файла; untracked (.harness и пр.) не считаем
    (repo / "README.md").write_text("human edits\n", encoding="utf-8")
    with pytest.raises(GitError, match="не чиста"):
        await merge_task_branch(str(repo), "AH-10", "main")


async def test_merge_ignores_untracked_files(repo):
    """Untracked-файлы в живой копии (например .harness/worktrees) слиянию
    не мешают — проверка чистоты смотрит только отслеживаемые файлы."""
    (repo / "notes.txt").write_text("untracked\n", encoding="utf-8")
    wt = await ensure_task_worktree(str(repo), "AH-11", "main")
    (wt / "feature.txt").write_text("x\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "work"],
        cwd=wt,
        check=True,
        capture_output=True,
    )
    await merge_task_branch(str(repo), "AH-11", "main")
    assert (repo / "feature.txt").exists()


async def test_merge_non_repo_clear_error(tmp_path):
    """Каталог без .git — честная диагностика, а не «копия не чиста»
    (разбор 06.11.2026: vitrina-проект без репозитория маскировался
    под грязную рабочую копию)."""
    empty = tmp_path / "not-a-repo"
    empty.mkdir()
    with pytest.raises(GitError) as ei:
        await merge_task_branch(str(empty), "AH-99", "main")
    assert "не является git-репозиторием" in str(ei.value)
    assert "не чиста" not in str(ei.value)


async def test_merge_without_branch_is_skipped(repo):
    """Ветки задачи нет (разработка велась в основной ветке общего checkout):
    слияние честно пропускается — раньше отсутствие ветки падало
    «not something we can merge» и сжигало попытку тестирования."""
    result = await merge_task_branch(str(repo), "AH-77", "main")
    assert result.get("skipped") == "no_branch"
    # грязная копия при отсутствии ветки: решает ветка, грязь не мешает пропуску
    (repo / "README.md").write_text("human edits\n", encoding="utf-8")
    result = await merge_task_branch(str(repo), "AH-77", "main")
    assert result.get("skipped") == "no_branch"


def _commit_all(wt: Path, msg: str) -> None:
    subprocess.run(["git", "add", "."], cwd=wt, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", msg],
        cwd=wt,
        check=True,
        capture_output=True,
    )


def _main_moves(repo: Path) -> None:
    (repo / "other.txt").write_text("main side\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "main moves"],
        cwd=repo,
        check=True,
        capture_output=True,
    )


async def test_sync_merges_despite_nonintersecting_dirty(repo):
    """Догон не блокируется грязью, не пересекающейся с дельтой main:
    инструментарий (.claude-удаления, node_modules) раньше молча отключал
    автодогон на все раунды задачи — AH-301 14.12 не узнала про 9853c11."""
    wt = await ensure_task_worktree(str(repo), "AH-23", "main")
    (wt / "feature.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    # мусор инструментов: незакоммиченное удаление трекаемого файла + untracked
    (wt / "feature.txt").unlink()
    (wt / "node_modules").mkdir()
    (wt / "node_modules" / "lib.js").write_text("x\n", encoding="utf-8")
    _main_moves(repo)
    sync = await sync_task_branch(str(repo), "AH-23", "main")
    assert sync.get("synced") is True and sync.get("commit")
    assert (wt / "other.txt").read_text(encoding="utf-8") == "main side\n"
    # незакоммиченный след сессии сохранён (удаление feature.txt на месте)
    assert not (wt / "feature.txt").exists()


async def test_sync_dirty_intersection_reports_dirty(repo):
    """Грязь, ПЕРЕСЕКАЮЩАЯСЯ с дельтой main: git отказывает слиянию —
    классифицируется как dirty (без попытки abort), разрешение агенту."""
    wt = await ensure_task_worktree(str(repo), "AH-24", "main")
    (wt / "shared.txt").write_text("task committed\n", encoding="utf-8")
    _commit_all(wt, "work")
    (wt / "shared.txt").write_text("task UNCOMMITTED edit\n", encoding="utf-8")
    (repo / "shared.txt").write_text("main side\n", encoding="utf-8")
    _main_moves(repo)
    sync = await sync_task_branch(str(repo), "AH-24", "main")
    assert sync.get("reason") == "dirty"
    assert sync.get("synced") is False
    # слияние не началось: никакого MERGE_HEAD, правка агента не тронута
    merge_head = wt / ".git" / "MERGE_HEAD"
    if not merge_head.exists():  # worktree: .git — файл-ссылка
        gitdir = (wt / ".git").read_text(encoding="utf-8").split("gitdir:", 1)[1].strip()
        merge_head = Path(gitdir) / "MERGE_HEAD"
    assert not merge_head.exists()
    assert (wt / "shared.txt").read_text(encoding="utf-8") == "task UNCOMMITTED edit\n"


async def test_sync_task_branch_merges_base(repo):
    """Ветка задачи отстала от main: sync вливает main в ветку (свежий код
    для ревьюера/тестировщика), возвращает commit и обновляет worktree."""
    wt = await ensure_task_worktree(str(repo), "AH-21", "main")
    (wt / "feature.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    # main движется вперёд другим слиянием
    (repo / "other.txt").write_text("main side\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "main moves"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    sync = await sync_task_branch(str(repo), "AH-21", "main")
    assert sync.get("synced") is True and sync.get("commit")
    assert (wt / "other.txt").read_text(encoding="utf-8") == "main side\n"
    assert (wt / "feature.txt").read_text(encoding="utf-8") == "task side\n"
    # повторный sync — up_to_date
    sync2 = await sync_task_branch(str(repo), "AH-21", "main")
    assert sync2.get("reason") == "up_to_date"


async def test_sync_task_branch_reports_conflict(repo):
    """Конфликт синхронизации не ломает worktree: слияние отменяется,
    возвращается перечень конфликтных файлов — разрешение отдаётся агенту."""
    wt = await ensure_task_worktree(str(repo), "AH-22", "main")
    (wt / "shared.txt").write_text("task side\n", encoding="utf-8")
    _commit_all(wt, "work")
    (repo / "shared.txt").write_text("main side\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-m", "main moves"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    sync = await sync_task_branch(str(repo), "AH-22", "main")
    assert sync.get("reason") == "conflict"
    assert "shared.txt" in (sync.get("files") or [])
    # слияние отменено: ветка не в конфликтном состоянии, worktree чист
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=wt, check=True, capture_output=True, text=True
    ).stdout
    assert status.strip() == ""

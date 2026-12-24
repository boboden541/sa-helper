"""Ветка задачи создаётся конвейером ДО реализации (ensure_worktree на всех
рабочих статусах common_task/bug, решение владельца 09.12.2026) и карточка
показывает ссылку на GitHub-репозиторий проекта."""

from __future__ import annotations

import subprocess

import sqlalchemy as sa
from repository.models import Project, Task, TaskBranch, User
from usecase.task.create_task import CreateTaskInput, create_task


def _git_repo(tmp_path, origin: str | None = None):
    root = tmp_path / "proj"
    root.mkdir()

    def git(*args, cwd=root):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    git("config", "user.name", "t")
    git("config", "user.email", "t@t")
    (root / "f.txt").write_text("base\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", "init")
    if origin:
        git("remote", "add", "origin", origin)
    (root / "node_modules").mkdir()
    return root


async def test_migration_adds_worktree_behavior_to_working_statuses(session, actor_id):
    """0024: у common_task/bug все рабочие статусы получили ensure_worktree;
    0036: у истории — статусы ПСИ (код истории живёт в её ветке), кроме
    изолированной ревизии psi_review."""
    rows = (
        await session.execute(
            sa.text(
                "SELECT tt.key, fs.status_key, fs.behaviors FROM flow_status fs "
                "JOIN flow_version fv ON fv.id = fs.flow_version_id "
                "JOIN task_type tt ON tt.id = fv.task_type_id "
                "WHERE fv.is_current AND tt.key IN ('story', 'common_task', 'bug') "
                "AND fs.status_key IN ('todo', 'in_progress', 'review_ready', "
                "'in_review', 'qa_ready', 'in_testing')"
            )
        )
    ).all()
    for type_key, status_key, behaviors in rows:
        if type_key in ("common_task", "bug"):
            assert "ensure_worktree" in (behaviors or []), f"{type_key}/{status_key}"
    story_review = (
        (
            await session.execute(
                sa.text(
                    "SELECT fs.status_key FROM flow_status fs "
                    "JOIN flow_version fv ON fv.id = fs.flow_version_id "
                    "JOIN task_type tt ON tt.id = fv.task_type_id "
                    "WHERE fv.is_current AND tt.key = 'story' "
                    "AND fs.behaviors @> '[\"ensure_worktree\"]'::jsonb"
                )
            )
        )
        .scalars()
        .all()
    )
    assert {"qa_ready", "in_testing"} <= set(story_review)
    assert "psi_review" not in story_review, "ревизия «на дурака» без кода"


async def test_common_task_gets_branch_and_worktree_before_dev(_test_db, tmp_path, actor_id):
    """Ветка task/<код> + worktree существуют к моменту входа разработчика,
    node_modules приходит симлинком из главного checkout."""
    from daemon.scheduler.scheduler import Daemon

    root = _git_repo(tmp_path)
    async with __import__("database").get_sessionmaker()() as s:
        project = await s.get(
            Project,
            (await s.execute(sa.text("SELECT id FROM project WHERE mnemonic='AH'"))).scalar_one(),
        )
        project.path = str(root)
        await s.commit()
        human = await s.get(User, actor_id)
        created = await create_task(
            s,
            human,
            CreateTaskInput(
                project_mnemonic="AH",
                type_key="common_task",
                title="Ветка до реализации",
                priority="medium",
                author_tag="by_human",
            ),
        )
        task = (await s.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()

    maker = __import__("database").get_sessionmaker()
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == created.code))).scalar_one()
        # ветка нужна к моменту входа в РАБОЧИЙ статус (у pending её быть и не должно)
        await s.execute(
            sa.text("UPDATE task SET status_key='in_progress' WHERE code = :c"), {"c": created.code}
        )
        await s.commit()
        # expire_on_commit=False: identity map не перезагружает объект повторным
        # SELECT — без refresh статус остался бы pending и has_behavior вернул бы False
        await s.refresh(task)
        wt = await daemon._ensure_worktree(s, task)
        assert wt is not None and (wt / ".git").exists()
        # ветка существует и указывает на базу
        head = (
            subprocess.run(
                ["git", "rev-parse", f"task/{created.code}"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            .stdout.decode()
            .strip()
        )
        base = (
            subprocess.run(["git", "rev-parse", "main"], cwd=root, check=True, capture_output=True)
            .stdout.decode()
            .strip()
        )
        assert head == base, "ветка создана от базовой до реализации"
        # node_modules — симлинк из главного checkout
        assert (wt / "node_modules").is_symlink()
        # task_branch записан — карточка увидит ветку
        tb = (
            await s.execute(sa.select(TaskBranch).where(TaskBranch.task_id == task.id))
        ).scalar_one()
        assert tb.branch_name == f"task/{created.code}"


async def test_card_shows_github_link(client, _test_db, actor_id, tmp_path):
    """Карточка git-проекта с origin отдаёт веб-ссылку (git@ → https);
    у не-git проекта ссылки нет."""
    root = _git_repo(tmp_path, origin="git@github.com:owner/repo.git")
    async with __import__("database").get_sessionmaker()() as s:
        project = await s.get(
            Project,
            (await s.execute(sa.text("SELECT id FROM project WHERE mnemonic='AH'"))).scalar_one(),
        )
        project.path = str(root)
        await s.commit()
        human = await s.get(User, actor_id)
        created = await create_task(
            s,
            human,
            CreateTaskInput(
                project_mnemonic="AH",
                type_key="common_task",
                title="Карточка с GitHub",
                priority="low",
                author_tag="by_human",
            ),
        )
        await s.commit()

    r = await client.get(f"/api/v1/tasks/{created.code}")
    assert r.status_code == 200
    body = r.json()
    assert body["repoUrl"] == "https://github.com/owner/repo"
    assert body["branch"] is None, "ветки ещё нет — worktree не создавался"


def test_web_url_conversion():
    from infrastructure.git.remote import web_url

    assert web_url("git@github.com:owner/repo.git") == "https://github.com/owner/repo"
    assert web_url("https://github.com/owner/repo") == "https://github.com/owner/repo"
    assert web_url("ssh://git@gitlab.corp/team/app.git") == "https://gitlab.corp/team/app"
    assert web_url("") is None and web_url(None) is None

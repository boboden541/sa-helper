"""FNR-22 4.3.1 (Т11): вложения задачи — файлы и пути на устройстве вне git,
версии в хранилище конвейера, наследование детьми истории, охрана от агентов."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import AppSetting, Chronicle, Project, Task, Unknown, User
from repository.models.attachment import TaskAttachment, TaskAttachmentVersion
from usecase.attachment import service
from usecase.attachment.refresh import prepare_for_check, refresh_for_task
from usecase.attachment.refs import current_attachment_refs
from usecase.attachment.staleness import stale_attachment_versions
from usecase.task.context_bundle import build_context_md
from usecase.task.create_task import CreateTaskInput, create_task

ROOT = Path(__file__).resolve().parents[2]
# свой заголовок интерфейса трекера: без него изменяющие запросы — 403 (CSRF)
TRACKER = {"X-Harness-Request": "1"}


@pytest.fixture
async def env(session, tmp_path):
    """Корень проекта AH — временный git-репозиторий; «домашний каталог»
    (смонтированный корень) — отдельный временный каталог с материалами."""
    home = tmp_path / "home"
    proto = home / "design" / "prototype"
    (proto / "shots").mkdir(parents=True)
    (proto / "index.html").write_text("<div class='tk-head'>Карточка</div>", encoding="utf-8")
    (proto / "styles.css").write_text(".tk-head { color: red }", encoding="utf-8")
    (proto / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    (proto / "blob.bin").write_bytes(b"\x00\x01\x02")
    (proto / "shots" / "s1.png").write_bytes(b"\x89PNGshot")
    project_root = tmp_path / "project"
    project_root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=project_root, check=True)
    (project_root / ".gitignore").write_text(".harness/*\n!.harness/checks.json\n")
    project = (
        await session.execute(sa.select(Project).where(Project.mnemonic == "AH"))
    ).scalar_one()
    old_path = project.path
    project.path = str(project_root)
    session.add(AppSetting(key=service.ROOTS_KEY, value=str(home)))
    await session.commit()
    yield {"home": home, "proto": proto, "root": project_root}
    project.path = old_path
    await session.execute(
        sa.delete(AppSetting).where(AppSetting.key.in_([service.ROOTS_KEY, service.MAX_MB_KEY]))
    )
    await session.commit()


async def _task(session, actor_id, type_key="common_task", story_code=None, title="Задача"):
    human = await session.get(User, actor_id)
    created = await create_task(
        session,
        human,
        CreateTaskInput(
            project_mnemonic="AH",
            type_key=type_key,
            title=title,
            priority="medium",
            author_tag="by_human",
            story_code=story_code,
            description_md="Постановка задачи для проверки вложений.",
        ),
    )
    return human, (
        await session.execute(sa.select(Task).where(Task.code == created.code))
    ).scalar_one()


async def _agent(session) -> User:
    agent = User(name="агент-вложений", user_type="agent")
    session.add(agent)
    await session.commit()
    return agent


def _pdf() -> bytes:
    return b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


# --- AC-4.3.1.1: два вложения истории видны ребёнку, в git их нет ---


async def test_ac_4_3_1_1_story_attachments_visible_to_child_and_not_in_git(
    session, client, env, actor_id
):
    client.headers.update(TRACKER)
    _, story = await _task(session, actor_id, "story", title="История с эталоном")
    _, child = await _task(session, actor_id, story_code=story.code, title="Ребёнок истории")

    res = await client.post(
        f"/api/v1/tasks/{story.code}/attachments",
        json={
            "name": "prototype",
            "description": "Прототип «Диспетчерская», эталон вёрстки",
            "sourcePath": str(env["proto"].parent),
            "includeMask": ["prototype/**"],
            "isReference": True,
        },
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["version"] == 1 and body["isReference"] and body["isFolder"]
    # маска + каталоги по умолчанию: shots/ не копируется даже под prototype/**? —
    # явная маска берёт всё под prototype/, кроме .git/node_modules
    assert "prototype/index.html" in body["files"]
    res = await client.post(
        f"/api/v1/tasks/{story.code}/attachments",
        data={"name": "spec", "description": "Техническое задание на редизайн (PDF)"},
        files={"file": ("ТЗ.pdf", io.BytesIO(_pdf()), "application/pdf")},
    )
    assert res.status_code == 201, res.text
    assert res.json()["readability"] == "full" and res.json()["sourceKind"] == "upload"

    listed = (await client.get(f"/api/v1/tasks/{child.code}/attachments")).json()["items"]
    assert {i["name"]: i["inheritedFrom"] for i in listed} == {
        "prototype": story.code,
        "spec": story.code,
    }
    md = await build_context_md(session, child)
    assert "## Вложения" in md and "ЭТАЛОН" in md and f"из истории {story.code}" in md
    store_dir = env["root"] / ".harness" / "attachments" / story.code
    assert str(store_dir / "prototype" / "v1") in md
    assert str(store_dir / "spec" / "v1" / "ТЗ.pdf") in md
    assert str(env["proto"]) not in md, "оригинал на устройстве агенту не показывается"
    refs = await current_attachment_refs(session, child)
    assert refs["prototype"].is_reference and refs["prototype"].version == 1
    assert (Path(refs["prototype"].path) / "prototype" / "index.html").is_file()
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=env["root"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert ".harness" not in status, status
    # и без правила в .gitignore проекта: хранилище — в .git/info/exclude
    (env["root"] / ".gitignore").write_text("")
    status = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        cwd=env["root"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert ".harness/attachments" not in status, status


async def test_child_name_clash_with_story_and_inherited_is_read_only(
    session, client, env, actor_id
):
    client.headers.update(TRACKER)
    _, story = await _task(session, actor_id, "story", title="История")
    _, child = await _task(session, actor_id, story_code=story.code, title="Ребёнок")
    ok = await client.post(
        f"/api/v1/tasks/{story.code}/attachments",
        json={
            "name": "concept",
            "description": "Концепция редизайна",
            "sourcePath": str(env["proto"] / "index.html"),
        },
    )
    assert ok.status_code == 201, ok.text
    clash = await client.post(
        f"/api/v1/tasks/{child.code}/attachments",
        json={
            "name": "concept",
            "description": "Своя концепция ребёнка",
            "sourcePath": str(env["proto"] / "styles.css"),
        },
    )
    assert clash.status_code == 400 and clash.json()["message"] == "имя занято в истории"
    patch = await client.patch(
        f"/api/v1/tasks/{child.code}/attachments/concept", json={"isReference": True}
    )
    assert patch.status_code == 403, "унаследованное вложение не редактируется у ребёнка"


# --- AC-4.3.1.2: путь вне корней и не скачанный iCloud — отказ при прикреплении ---


async def test_ac_4_3_1_2_outside_roots_and_icloud_stub_rejected(
    session, client, env, actor_id, tmp_path
):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "a.md").write_text("x")
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={"name": "outside", "description": "Материал вне корней", "sourcePath": str(outside)},
    )
    assert (
        res.status_code == 400
        and res.json()["message"] == "путь не виден конвейеру — загрузите файл"
    )

    cloud = env["home"] / "cloud"
    cloud.mkdir()
    (cloud / ".report.pdf.icloud").write_bytes(b"bplist00")
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={
            "name": "report",
            "description": "Отчёт из облака",
            "sourcePath": str(cloud / "report.pdf"),
        },
    )
    assert (
        res.status_code == 400 and res.json()["message"] == "файл в iCloud не скачан на устройство"
    )
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={"name": "cloud", "description": "Папка с облачным файлом", "sourcePath": str(cloud)},
    )
    assert (
        res.status_code == 400 and res.json()["message"] == "файл в iCloud не скачан на устройство"
    )

    # сразу при прикреплении: «проверка пути» диалога создания — тот же отказ
    res = await client.post("/api/v1/attachments/check", json={"sourcePath": str(outside)})
    assert res.status_code == 400
    ok = await client.post("/api/v1/attachments/check", json={"sourcePath": str(env["proto"])})
    assert ok.status_code == 200 and ok.json()["files"] == 4, ok.json()  # shots/ — вне маски


async def test_size_limit_and_single_source(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    session.add(AppSetting(key=service.MAX_MB_KEY, value="1"))
    await session.commit()
    big = env["home"] / "big.txt"
    big.write_bytes(b"a" * (1024 * 1024 + 10))
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={"name": "big", "description": "Слишком большой файл", "sourcePath": str(big)},
    )
    assert res.status_code == 400 and res.json()["message"] == "превышен размер"
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        data={"name": "two", "description": "Два источника сразу", "sourcePath": str(big)},
        files={"file": ("a.txt", io.BytesIO(b"x"), "text/plain")},
    )
    assert (
        res.status_code == 400
        and res.json()["message"] == "нужен ровно один источник: файл или путь"
    )


# --- AC-4.3.1.3: изменение источника — новая версия и запись в хронике ---


async def test_ac_4_3_1_3_source_change_makes_new_version_with_chronicle(session, env, actor_id):
    human, task = await _task(session, actor_id)
    await service.attach_path(
        session,
        human,
        task,
        name="prototype",
        description="Прототип, эталон вёрстки",
        source_path=str(env["proto"]),
        is_reference=True,
    )
    first = await refresh_for_task(session, task)
    assert not first.updated, "без изменений источника новой версии нет"

    (env["proto"] / "styles.css").write_text(".tk-head { color: blue }", encoding="utf-8")
    result = await refresh_for_task(session, task)
    assert result.updated == ["prototype"]
    refs = await current_attachment_refs(session, task)
    assert refs["prototype"].version == 2
    assert "blue" in (Path(refs["prototype"].path) / "styles.css").read_text()
    messages = (
        (await session.execute(sa.select(Chronicle.message).where(Chronicle.task_id == task.id)))
        .scalars()
        .all()
    )
    assert any("prototype обновлено: v1 → v2" in m and "styles.css" in m for m in messages), (
        messages
    )

    # проверка-команда по {att:} идёт по новой версии и пишет её в результат
    from daemon.checks import CheckDef, run_check

    out = await run_check(
        CheckDef(id="ref", title="Эталон на месте", cmd="test -f {att:prototype}/index.html"),
        env["root"],
        att_refs=refs,
    )
    assert out.passed, out
    assert out.artifacts == {"attachments": {"prototype": 2}}
    assert stale_attachment_versions(out.artifacts, refs) == []
    assert stale_attachment_versions({"attachments": {"prototype": 1}}, refs) == [
        "prototype: v1 → v2"
    ]
    missing = await run_check(
        CheckDef(id="m", title="Нет вложения", cmd="cat {att:nothing}/x"),
        env["root"],
        att_refs=refs,
    )
    assert not missing.passed and "вложение не найдено: nothing" in missing.unknowns[0]


async def test_source_unavailable_keeps_last_version_with_warning(session, env, actor_id):
    human, task = await _task(session, actor_id)
    src = env["home"] / "notes.md"
    src.write_text("# заметки")
    await service.attach_path(
        session,
        human,
        task,
        name="notes",
        description="Заметки владельца к задаче",
        source_path=str(src),
    )
    src.unlink()
    result = await refresh_for_task(session, task)
    assert result.warnings and "работа идёт по версии v1" in result.warnings[0]
    await refresh_for_task(session, task)
    count = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Chronicle)
            .where(
                Chronicle.task_id == task.id, Chronicle.message.like("%работа идёт по версии v1%")
            )
        )
    ).scalar_one()
    assert count == 1, "предупреждение — один раз на версию"
    listed = await service.list_attachments(session, task)
    assert listed[0]["warning"] == "источник недоступен — работа идёт по версии 1"


# --- AC-4.3.1.4: агент не создаёт и не меняет вложения; копия в обход — неизвестность ---


async def test_ac_4_3_1_4_agent_cannot_create_or_change(
    session, client, env, actor_id, monkeypatch
):
    client.headers.update(TRACKER)
    human, task = await _task(session, actor_id)
    agent = await _agent(session)
    with pytest.raises(service.AttachmentDenied) as denied:
        await service.attach_path(
            session,
            agent,
            task,
            name="fake",
            description="Подмена эталона агентом",
            source_path=str(env["proto"]),
        )
    assert denied.value.status == 403

    import api.middleware.live_guard as lg

    monkeypatch.setattr(lg, "agent_addresses", lambda: frozenset({"127.0.0.1", "testclient"}))
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={
            "name": "fake",
            "description": "Подмена эталона агентом",
            "sourcePath": str(env["proto"]),
        },
    )
    assert res.status_code == 403
    for method, url in (
        ("PATCH", f"/api/v1/tasks/{task.code}/attachments/x"),
        ("POST", f"/api/v1/tasks/{task.code}/attachments/x/refresh"),
        ("DELETE", f"/api/v1/tasks/{task.code}/attachments/x"),
    ):
        assert (await client.request(method, url, json={})).status_code == 403
    # чтение агенту доступно
    assert (await client.get(f"/api/v1/tasks/{task.code}/attachments")).status_code == 200


async def test_store_tampering_detected_and_repaired_from_source(session, env, actor_id):
    human, task = await _task(session, actor_id)
    await service.attach_path(
        session,
        human,
        task,
        name="prototype",
        description="Прототип, эталон вёрстки",
        source_path=str(env["proto"]),
    )
    refs = await current_attachment_refs(session, task)
    stored = Path(refs["prototype"].path) / "styles.css"
    stored.chmod(0o644)
    stored.write_text("взломано", encoding="utf-8")
    refs_after, problems = await prepare_for_check(session, task)
    assert problems == [], "источник не менялся — копия восстановлена"
    assert "color: red" in stored.read_text()
    unknown = (
        await session.execute(sa.select(Unknown).where(Unknown.task_id == task.id))
    ).scalar_one()
    assert "изменено в обход" in unknown.question and unknown.status == "resolved"

    # загруженный файл восстановить нечем — неизвестность открыта
    await service.attach_upload(
        session,
        human,
        task,
        name="spec",
        description="Техническое задание (PDF)",
        filename="spec.pdf",
        data=_pdf(),
    )
    refs = await current_attachment_refs(session, task)
    pdf = Path(refs["spec"].path) / "spec.pdf"
    pdf.chmod(0o644)
    pdf.write_bytes(b"%PDF-tampered")
    _refs, problems = await prepare_for_check(session, task)
    assert problems == ["вложение spec изменено в обход (v1)"]
    open_unknowns = (
        await session.execute(
            sa.select(sa.func.count())
            .select_from(Unknown)
            .where(Unknown.task_id == task.id, Unknown.status == "open")
        )
    ).scalar_one()
    assert open_unknowns == 1


# --- AC-4.3.1.5: docx и xlsx получают текстовые представления ---


async def test_ac_4_3_1_5_docx_and_xlsx_text_representations(session, client, env, actor_id):
    client.headers.update(TRACKER)
    import docx
    import openpyxl

    _, task = await _task(session, actor_id)
    doc = docx.Document()
    doc.add_heading("Требования", level=1)
    doc.add_paragraph("Карточка задачи повторяет прототип.")
    table = doc.add_table(rows=2, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Экран", "Ширина"
    table.cell(1, 0).text, table.cell(1, 1).text = "Доска", "1440"
    folder = env["home"] / "docs"
    folder.mkdir()
    doc.save(str(folder / "ТЗ.docx"))
    wb = openpyxl.Workbook()
    wb.active.title = "Функции"
    wb.active.append(["№", "Функция"])
    wb.active.append([8, "Пауза конвейера"])
    wb.save(str(folder / "опись.xlsx"))

    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={"name": "docs", "description": "ТЗ и опись функций", "sourcePath": str(folder)},
    )
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["readability"] == "full"
    assert set(body["derived"]) == {"ТЗ.docx.md", "опись.xlsx.Функции.csv"}
    vdir = Path(body["storedPath"])
    md = (vdir / "ТЗ.docx.md").read_text(encoding="utf-8")
    assert "# Требования" in md and "| Доска | 1440 |" in md
    csv_text = (vdir / "опись.xlsx.Функции.csv").read_text(encoding="utf-8")
    assert "Пауза конвейера" in csv_text
    ctx = await build_context_md(session, task)
    assert "текстовое представление" in ctx


# --- AC-4.3.1.6: резервная копия содержит хранилище вложений ---


@pytest.mark.skipif(sys.platform == "win32", reason="bash-скрипт резервной копии")
async def test_ac_4_3_1_6_backup_archives_attachment_store(session, env, actor_id, tmp_path):
    human, task = await _task(session, actor_id)
    await service.attach_path(
        session,
        human,
        task,
        name="notes",
        description="Заметки владельца к задаче",
        source_path=str(env["proto"] / "index.html"),
    )
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "docker").write_text(
        "#!/usr/bin/env bash\n"
        'case "$*" in\n'
        '  *pg_dump*) echo "-- dump" ;;\n'
        f'  *psql*) echo "{env["root"]}" ;;\n'
        "esac\n"
    )
    (shim / "docker").chmod(0o755)
    out = tmp_path / "bk" / "ai_harness_test.sql.gz"
    run = subprocess.run(
        ["bash", str(ROOT / "scripts" / "backup.sh"), str(out)],
        env={**os.environ, "PATH": f"{shim}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    archive = tmp_path / "bk" / "ai_harness_test_attachments.tar.gz"
    listing = subprocess.run(
        ["tar", "-tzf", str(archive)], capture_output=True, text=True, check=True
    ).stdout
    assert f".harness/attachments/{task.code}/notes/v1/index.html" in listing


# --- просмотр файлов, убрать/вернуть, удаление проекта ---


async def test_file_view_listing_and_traversal(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={
            "name": "prototype",
            "description": "Прототип, эталон вёрстки",
            "sourcePath": str(env["proto"]),
        },
    )
    assert res.status_code == 201
    base = f"/api/v1/tasks/{task.code}/attachments/prototype/versions/1/file"
    listing = (await client.get(base)).json()
    paths = {f["path"]: f["readability"] for f in listing["files"]}
    assert paths == {
        "index.html": "full",
        "styles.css": "full",
        "logo.png": "partial",
        "blob.bin": "none",
    }
    html = await client.get(base, params={"path": "index.html"})
    assert html.status_code == 200 and html.headers["content-type"].startswith("text/plain")
    assert html.headers["content-security-policy"] == "sandbox"
    assert (await client.get(base, params={"path": "../../../../etc/passwd"})).status_code == 404
    assert (await client.get(base.replace("/1/", "/9/"))).status_code == 404


async def test_remove_then_reattach_continues_versions(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    url = f"/api/v1/tasks/{task.code}/attachments"
    payload = {
        "name": "notes",
        "description": "Заметки владельца к задаче",
        "sourcePath": str(env["proto"] / "index.html"),
    }
    assert (await client.post(url, json=payload)).status_code == 201
    assert (await client.delete(f"{url}/notes")).status_code == 204
    assert (await client.get(url)).json()["items"] == []
    versions = (
        await session.execute(sa.select(sa.func.count()).select_from(TaskAttachmentVersion))
    ).scalar_one()
    assert versions == 1, "версии остаются для истории проверок"
    again = await client.post(url, json={**payload, "sourcePath": str(env["proto"] / "styles.css")})
    assert again.status_code == 201 and again.json()["version"] == 2


async def test_refresh_endpoint_and_patch_mask(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    url = f"/api/v1/tasks/{task.code}/attachments"
    assert (
        await client.post(
            url,
            json={
                "name": "prototype",
                "description": "Прототип, эталон вёрстки",
                "sourcePath": str(env["proto"]),
            },
        )
    ).status_code == 201
    (env["proto"] / "index.html").write_text("<div>новая разметка</div>", encoding="utf-8")
    res = await client.post(f"{url}/prototype/refresh", json={})
    assert res.status_code == 200 and res.json()["version"] == 2
    res = await client.patch(
        f"{url}/prototype", json={"includeMask": ["*.css"], "isReference": True}
    )
    assert res.status_code == 200, res.text
    assert (
        res.json()["files"] == ["styles.css"]
        and res.json()["version"] == 3
        and res.json()["isReference"]
    )
    upload = await client.post(
        url,
        data={"name": "spec", "description": "Техническое задание (PDF)"},
        files={"file": ("spec.pdf", io.BytesIO(_pdf()), "application/pdf")},
    )
    assert upload.status_code == 201
    no_file = await client.post(f"{url}/spec/refresh", json={})
    assert no_file.status_code == 400
    replaced = await client.post(
        f"{url}/spec/refresh",
        files={"file": ("spec-v2.pdf", io.BytesIO(_pdf() + b"%2"), "application/pdf")},
    )
    assert replaced.status_code == 200 and replaced.json()["version"] == 2


async def test_project_delete_removes_store(env):
    store_dir = env["root"] / ".harness" / "attachments" / "AH-1" / "x" / "v1"
    store_dir.mkdir(parents=True)
    (store_dir / "a.txt").write_text("a")
    (store_dir / "a.txt").chmod(0o444)
    service.remove_project_store(str(env["root"]))
    assert not (env["root"] / ".harness" / "attachments").exists()


async def test_attachment_rows_cascade_with_task(session, env, actor_id):
    human, task = await _task(session, actor_id)
    await service.attach_path(
        session,
        human,
        task,
        name="notes",
        description="Заметки владельца к задаче",
        source_path=str(env["proto"] / "index.html"),
    )
    await session.execute(sa.delete(Task).where(Task.id == task.id))
    await session.commit()
    assert (
        await session.execute(sa.select(sa.func.count()).select_from(TaskAttachment))
    ).scalar_one() == 0


async def test_refresh_for_run_entrypoint_and_stale_checks(session, env, actor_id):
    """Точка вызова демона перед прогоном и недействительность пачек по версии."""
    import uuid

    from repository.models import TaskCheck
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from usecase.attachment.refresh import refresh_for_run
    from usecase.attachment.staleness import stale_check_ids

    human, task = await _task(session, actor_id)
    await service.attach_path(
        session,
        human,
        task,
        name="prototype",
        description="Прототип, эталон вёрстки",
        source_path=str(env["proto"]),
        is_reference=True,
    )
    batch = uuid.uuid4()
    session.add_all(
        [
            TaskCheck(
                task_id=task.id,
                batch_id=batch,
                origin="daemon",
                check="visual",
                title="Сверка",
                passed=True,
                artifacts={"attachments": {"prototype": 1}},
            ),
            TaskCheck(
                task_id=task.id,
                batch_id=batch,
                origin="daemon",
                check="lint",
                title="Линт",
                passed=True,
            ),
        ]
    )
    await session.commit()
    assert await stale_check_ids(session, task) == set()

    (env["proto"] / "index.html").write_text("<div>v2</div>", encoding="utf-8")
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    result = await refresh_for_run(maker, task.id)
    assert result is not None and result.updated == ["prototype"]
    assert await stale_check_ids(session, task) == {"visual"}
    assert await refresh_for_run(maker, uuid.uuid4()) is None

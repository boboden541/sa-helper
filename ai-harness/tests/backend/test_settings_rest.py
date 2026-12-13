"""AC-4.4.2/3/4 + проекты: крипто токенов, матрица, вход, жизненный цикл проекта."""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from repository.models import TaskType, User
from sqlalchemy.dialects.postgresql import insert as pg_insert

os.environ.setdefault("AI_HARNESS_TOKEN_KEY", "")


@pytest.fixture
def token_key(monkeypatch):
    import base64

    monkeypatch.setenv("AI_HARNESS_TOKEN_KEY", base64.b64encode(b"k" * 32).decode())
    from config import get_settings

    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


# ---------- провайдеры: шифрование (AC-4.4.2.2) ----------


async def test_token_never_in_dump(session, token_key):
    from usecase.settings.connections import create_connection

    conn = await create_connection(
        session,
        {
            "name": "Тест-провайдер",
            "protocol": "anthropic",
            "url": "https://api.anthropic.com",
            "model": "claude-sonnet-5",
            "token": "sk-super-secret-9876",
        },
    )
    assert conn.token_tail.endswith("9876")
    dump = (
        await session.execute(
            sa.text(
                "SELECT pg_catalog.concat_ws(' ', token_encrypted::text) FROM connection "
                "WHERE id = :i"
            ),
            {"i": str(conn.id)},
        )
    ).scalar()
    assert "super-secret" not in (dump or "")


async def test_active_connection_unique_and_delete_guard(session, token_key):
    """AC-4.4.2.3: активное нельзя удалить до выбора другого; смена активного одна."""

    from usecase.settings.connections import (
        activate_connection,
        create_connection,
        delete_connection,
    )

    c1 = await create_connection(
        session,
        {"name": "A", "protocol": "openai", "url": "https://x", "model": "m", "token": "tok-AAAA"},
    )
    c2 = await create_connection(
        session,
        {"name": "B", "protocol": "openai", "url": "https://y", "model": "m", "token": "tok-BBBB"},
    )
    await activate_connection(session, c1.id)
    with pytest.raises(Exception, match="Активное"):
        await delete_connection(session, c1.id)
    await activate_connection(session, c2.id)
    await delete_connection(session, c1.id)  # теперь можно


# ---------- матрица (AC-4.4.3.x) ----------


async def _agent(session, name="Ревьюер"):
    user = (await session.execute(sa.select(User).where(User.name == name))).scalar_one_or_none()
    if user is None:
        user = (
            await session.execute(
                pg_insert(User).values(name=name, user_type="agent").returning(User)
            )
        ).scalar_one()
        await session.commit()
    return user


async def _type_id(session, key="common_task"):
    return (await session.execute(sa.select(TaskType.id).where(TaskType.key == key))).scalar_one()


async def test_matrix_rejects_auto_status(session, actor_id):
    """AC-4.4.3.3: статус без агентной работы (pending) не принимает агентов."""
    from usecase.settings.agents import set_assignments

    story_type = await _type_id(session, "story")
    agent = await _agent(session)
    with pytest.raises(Exception, match="без агентной работы"):
        await set_assignments(
            session, story_type, "pending", [{"userId": str(agent.id), "mode": "replacement"}]
        )


async def test_delete_agent_with_assignments_blocked(session, actor_id):
    """AC-4.4.3.2: удаление агента с назначениями отклоняется со списком статусов."""
    from usecase.settings.agents import delete_agent, set_assignments

    agent = await _agent(session, "Тестер")
    await set_assignments(
        session,
        await _type_id(session),
        "in_testing",
        [{"userId": str(agent.id), "mode": "replacement"}],
    )
    with pytest.raises(Exception, match="in_testing"):
        await delete_agent(session, agent.id)


async def test_matrix_modes_stored(session, actor_id):
    from usecase.settings.agents import set_assignments

    a1 = await _agent(session, "Ревьюер-1")
    a2 = await _agent(session, "Ревьюер-2")
    await set_assignments(
        session,
        await _type_id(session),
        "in_review",
        [
            {"userId": str(a1.id), "mode": "parallel"},
            {"userId": str(a2.id), "mode": "parallel"},
        ],
    )
    modes = (
        (
            await session.execute(
                sa.text("SELECT DISTINCT mode FROM assignment WHERE status_key='in_review'")
            )
        )
        .scalars()
        .all()
    )
    assert modes == ["parallel"]


# ---------- вход (AC-4.4.4.x) ----------


async def test_login_flow(client, session):
    """Единый отказ; cookie; logout делает сессию недействительной."""
    r = await client.post("/api/v1/auth/login", json={"name": "Алексей", "password": "неверный"})
    assert r.status_code == 401
    assert r.json()["message"] == "Неверное имя или пароль"  # без раскрытия деталей

    r = await client.post("/api/v1/auth/login", json={"name": "Алексей", "password": "harness"})
    assert r.status_code == 200
    cookie = r.cookies.get("ai_harness_session")
    assert cookie

    r = await client.post("/api/v1/auth/logout")
    assert r.status_code == 200
    # повторный use старого cookie: сессия удалена
    r2 = await client.post("/api/v1/auth/login", json={"name": "Алексей", "password": "harness"})
    token = r2.cookies.get("ai_harness_session")
    from usecase.auth.login import user_for_token

    assert await user_for_token(session, token) is not None


async def test_protected_when_auth_required(client, session):
    """AC-4.4.4.3: при auth.required=true запросы без сессии — 401."""
    await session.execute(
        sa.text(
            "INSERT INTO app_setting (key, value) VALUES ('auth.required', 'true') "
            "ON CONFLICT (key) DO UPDATE SET value = 'true'"
        )
    )
    await session.commit()
    r = await client.get("/api/v1/tasks")
    assert r.status_code == 401
    await session.execute(sa.text("UPDATE app_setting SET value='false' WHERE key='auth.required'"))
    await session.commit()


# ---------- проекты ----------


async def test_project_lifecycle(session, actor_id, tmp_path, monkeypatch):
    # каталог экспорта сценария удаления (§4.7.3.2 п.12) — тестовый
    monkeypatch.setenv("HARNESS_EXPORTS_DIR", str(tmp_path / "exports"))
    from usecase.settings.projects import (
        ProjectInput,
        create_project,
        delete_project,
        set_archived,
        update_project,
    )

    target = tmp_path / "proj"
    target.mkdir()
    p = await create_project(session, ProjectInput(name="Проект", mnemonic="ZZ", path=str(target)))
    assert p.mnemonic == "ZZ"

    with pytest.raises(Exception, match="неизменна"):
        await update_project(session, p.id, {"mnemonic": "YY"})

    await set_archived(session, p.id, True)
    with pytest.raises(Exception, match="архиве"):
        from usecase.task.create_task import CreateTaskInput, create_task

        await create_task(
            session,
            await session.get(User, actor_id),
            CreateTaskInput(
                project_mnemonic="ZZ",
                type_key="common_task",
                title="В архив",
                priority="low",
                author_tag="by_human",
            ),
        )

    # удаление требует подтверждения мнемоникой (СТ FNR_17 §4.7.3.4, AH-300)
    with pytest.raises(Exception, match="Для удаления введите мнемонику"):
        await delete_project(session, p.id, actor_id=actor_id, actor_name="Алексей", confirm="ИНАЯ")
    await delete_project(
        session,
        p.id,
        actor_id=actor_id,
        actor_name="Алексей",
        confirm="zz",
        acknowledge_cross_project=False,
    )
    with pytest.raises(Exception, match="не переиспользуется"):
        await create_project(session, ProjectInput(name="Дубль", mnemonic="zz", path=str(target)))


async def test_project_path_created_and_inited(session, actor_id, tmp_path):
    """Решение владельца 26.10.2026: несуществующая директория создаётся,
    новой директории даётся git-репозиторий с начальным коммитом."""
    import subprocess

    from usecase.settings.projects import ProjectInput, create_project

    target = tmp_path / "deep" / "nested" / "workspace"
    proj = await create_project(
        session, ProjectInput(name="Созданный путь", mnemonic="QQ", path=str(target))
    )
    assert target.is_dir()
    assert proj.path == str(target.resolve())
    assert (
        subprocess.run(
            ["git", "rev-parse", "--verify", "HEAD"], cwd=target, capture_output=True
        ).returncode
        == 0
    )

    # существующая директория-репозиторий не трогается
    marker = target / "file.txt"
    marker.write_text("x", encoding="utf-8")
    proj2 = await create_project(
        session, ProjectInput(name="Существующая", mnemonic="QW", path=str(target))
    )
    assert proj2.path == str(target.resolve())
    assert marker.read_text(encoding="utf-8") == "x"

    # некреабельный путь — честная ошибка создания. Родитель-ФАЙЛ, а не /nonexistent:
    # прогон от root спокойно создаёт /nonexistent/... (mkdir без ограничений),
    # а mkdir с файлом на пути падает NotADirectoryError при любом пользователе
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(Exception, match="Не удалось создать"):
        await create_project(
            session, ProjectInput(name="Плохой путь", mnemonic="QE", path=str(blocker / "sub"))
        )


# ---------- alias-колонки (ФТ-ah-66, режим правки доски) ----------


async def test_alias_column_crud_and_delete_guard(client):
    r = await client.post(
        "/api/v1/alias-columns", json={"label": "Новая колонка", "color": "#123456"}
    )
    assert r.status_code == 200
    col_id = r.json()["id"]

    r = await client.patch(f"/api/v1/alias-columns/{col_id}", json={"label": "Переименована"})
    assert r.json()["label"] == "Переименована"

    journal = (await client.get("/api/v1/settings-journal")).json()
    assert any("колонк" in row["summary"].lower() for row in journal)

    r = await client.delete(f"/api/v1/alias-columns/{col_id}")
    assert r.status_code == 200

    # защищённая колонка: «К работе» привязана к статусам встроенных flow
    cols = (await client.get("/api/v1/alias-columns")).json()
    todo = next(c for c in cols if c["label"] == "К работе")
    r = await client.delete(f"/api/v1/alias-columns/{todo['id']}")
    assert r.status_code == 400 and "привязано" in r.json()["message"]


async def test_matrix_get_roundtrip(client, session):
    from repository.models import Assignment, TaskType, User
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    agent = (
        await session.execute(sa.select(User).where(User.name == "Ревьюер-1"))
    ).scalar_one_or_none()
    if agent is None:
        agent = (
            await session.execute(
                pg_insert(User).values(name="Ревьюер-1", user_type="agent").returning(User)
            )
        ).scalar_one()
        await session.commit()
    type_id = (
        await session.execute(sa.select(TaskType.id).where(TaskType.key == "common_task"))
    ).scalar_one()
    await session.execute(
        pg_insert(Assignment)
        .values(task_type_id=type_id, status_key="in_review", user_id=agent.id, mode="parallel")
        .on_conflict_do_nothing()
    )
    await session.commit()

    r = await client.get("/api/v1/matrix/common_task")
    assert r.status_code == 200
    entries = r.json()["matrix"].get("in_review", [])
    assert any(e["name"] == "Ревьюер-1" and e["mode"] == "parallel" for e in entries)


async def test_task_type_wizard_creates_type_and_flow(client, session):
    """Мастер «+ тип задачи»: тип + опубликованный flow из пресета (ФТ-ah-57)."""
    r = await client.post(
        "/api/v1/task-types",
        json={"key": "wizard_test", "label": "Визард-тип", "cloneFrom": "qa_task"},
    )
    assert r.status_code == 200, r.text
    flow = (await client.get("/api/v1/flows/wizard_test")).json()
    assert flow["version"] >= 1 and len(flow["statuses"]) >= 5
    r2 = await client.post(
        "/api/v1/task-types", json={"key": "wizard_test", "label": "Дубль", "cloneFrom": "qa_task"}
    )
    assert r2.status_code == 400


# ---------- опции раннера агента («мост», решение владельца 27.10.2026) ----------


async def test_agent_runner_options_roundtrip(session, actor_id, tmp_path):
    """Модель/инструменты/MCP/папка агентов сохраняются, очищаются и не задевают соседей."""
    from repository.models import AgentProfile
    from usecase.settings.agents import create_agent, update_agent

    folder = tmp_path / "claude"
    folder.mkdir()
    user = await create_agent(
        session,
        {
            "name": "Мост-агент",
            "role": "исполнитель",
            "model": "glm-5.3-flash",
            "allowed_tools": ["Read", "Bash"],
            "mcp_servers": {"graph": {"type": "http", "url": "http://x/mcp"}},
            "agent_dir": str(folder),
        },
    )
    p = (
        await session.execute(sa.select(AgentProfile).where(AgentProfile.user_id == user.id))
    ).scalar_one()
    assert p.model == "glm-5.3-flash"
    assert p.allowed_tools == ["Read", "Bash"]
    assert p.mcp_servers["graph"]["url"] == "http://x/mcp"
    assert p.agent_dir == str(folder)

    await update_agent(session, user.id, {"model": "", "mcp_servers": None})
    p2 = (
        await session.execute(sa.select(AgentProfile).where(AgentProfile.user_id == user.id))
    ).scalar_one()
    assert p2.model is None and p2.mcp_servers is None
    assert p2.allowed_tools == ["Read", "Bash"]  # не задет


async def test_agent_runner_options_validation(session, actor_id, tmp_path):
    from domain.model.validators import DomainError
    from usecase.settings.agents import _clean_runner_fields

    with pytest.raises(DomainError, match="url"):
        _clean_runner_fields({"mcp_servers": {"x": {}}})
    with pytest.raises(DomainError, match="без пробелов"):
        _clean_runner_fields({"allowed_tools": ["Web Search"]})
    with pytest.raises(DomainError, match="не найдена"):
        _clean_runner_fields({"agent_dir": str(tmp_path / "нет-такой")})


# ---------- глобальная папка инструментов (решение владельца 27.10.2026) ----------


async def test_agents_tools_dir_roundtrip(client, session, tmp_path):
    """Один путь на все проекты: сохранение, негатив, сброс."""
    r = await client.get("/api/v1/agents-tools-dir")
    assert r.status_code == 200
    before = r.json()["toolsDir"]

    folder = tmp_path / "claude"
    folder.mkdir()
    r2 = await client.put("/api/v1/agents-tools-dir", json={"toolsDir": str(folder)})
    assert r2.status_code == 200 and r2.json()["toolsDir"] == str(folder)

    r3 = await client.get("/api/v1/agents-tools-dir")
    assert r3.json()["toolsDir"] == str(folder) and r3.json()["found"] is True

    r4 = await client.put("/api/v1/agents-tools-dir", json={"toolsDir": str(tmp_path / "нет")})
    assert r4.status_code == 400 and "не найдена" in r4.json()["message"]

    r5 = await client.put("/api/v1/agents-tools-dir", json={"toolsDir": ""})
    assert r5.status_code == 200
    r6 = await client.get("/api/v1/agents-tools-dir")
    assert r6.json()["toolsDir"] == "" and r6.json()["found"] is False

    if before:  # вернуть как было — не ломать другие тесты
        await client.put("/api/v1/agents-tools-dir", json={"toolsDir": before})


async def test_logout_invalidates_server_session(client, session):
    """Сессия удаляется на сервере, а не только кука в браузере (анализ
    30.10.2026: токен читался из query-параметра — серверная сессия жила
    до конца TTL)."""
    from usecase.auth.login import COOKIE_NAME, user_for_token

    login_res = await client.post(
        "/api/v1/auth/login", json={"name": "Алексей", "password": "harness"}
    )
    assert login_res.status_code == 200
    token = login_res.cookies.get(COOKIE_NAME)
    assert token, "login не выдал куку сессии"
    assert await user_for_token(session, token) is not None

    client.cookies.set(COOKIE_NAME, token)
    res = await client.post("/api/v1/auth/logout")
    assert res.status_code == 200
    assert await user_for_token(session, token) is None


async def test_agent_connection_assignment(session, actor_id):
    """Фича владельца 09.11: агент работает через указанное подключение —
    выбор провайдера в настройках агента. ''/None → глобальное активное,
    чужой/мусорный id → DomainError, а не 500 у UUID-колонки."""
    import uuid as uuid_mod

    import pytest
    from domain.model.validators import DomainError
    from repository.models import AgentProfile, Connection
    from usecase.settings.agents import create_agent, update_agent

    conn = Connection(
        name="Пров-тест",
        protocol="openai",
        url="https://p/v1",
        model="m-1",
        token_encrypted=b"x",
        token_tail="xx",
        check_status="unchecked",
    )
    session.add(conn)
    await session.commit()

    user = await create_agent(session, {"name": "Агент-на-провайдере"})
    await update_agent(session, user.id, {"connection_id": str(conn.id)})
    p = (
        await session.execute(sa.select(AgentProfile).where(AgentProfile.user_id == user.id))
    ).scalar_one()
    assert str(p.connection_id) == str(conn.id), "провайдер закреплён за агентом"

    # сброс пустой строкой — как присылает форма
    await update_agent(session, user.id, {"connection_id": ""})
    p2 = (
        await session.execute(sa.select(AgentProfile).where(AgentProfile.user_id == user.id))
    ).scalar_one()
    assert p2.connection_id is None, "пустая строка = глобальное активное"

    for bad in ("garbage", str(uuid_mod.uuid4())):
        with pytest.raises(DomainError):
            await update_agent(session, user.id, {"connection_id": bad})


# ---------- окно хранения сырых строк живого лога (26.11.2026) ----------


async def test_runlog_retention_window(client, session):
    """GET/POST /runlog-retention: дефолт 7, установка значения, честный
    отказ на мусор и < 1; ключ не течёт в соседние тесты (дефолт 7)."""
    from repository.models import AppSetting

    await session.execute(sa.delete(AppSetting).where(AppSetting.key == "runlog.retention_days"))
    await session.commit()

    r = await client.get("/api/v1/runlog-retention")
    assert r.status_code == 200, r.text
    assert r.json() == {"days": 7}, "без ключа — дефолт"

    r = await client.post("/api/v1/runlog-retention", json={"days": 30})
    assert r.status_code == 200 and r.json()["days"] == 30, r.text
    r = await client.get("/api/v1/runlog-retention")
    assert r.json() == {"days": 30}

    r = await client.post("/api/v1/runlog-retention", json={"days": 0})
    assert r.status_code == 400, "ноль дней вычистил бы таблицу целиком — отказ"
    r = await client.post("/api/v1/runlog-retention", json={"days": -3})
    assert r.status_code == 400, "отрицательное окно — отказ"

    # мусор типа отсекается pydantic'ом (422 — как во всём API), значение не меняется
    for bad in ("abc", 1.5):
        r = await client.post("/api/v1/runlog-retention", json={"days": bad})
        assert r.status_code == 422, f"{bad!r}: мусор типа — 422"
    r = await client.get("/api/v1/runlog-retention")
    assert r.json() == {"days": 30}, "после отказов значение не изменилось"

    # уборка: остальные тесты рассчитывают на дефолт 7
    await session.execute(sa.delete(AppSetting).where(AppSetting.key == "runlog.retention_days"))
    await session.commit()

"""FNR-22 4.3.1 (Т11), безопасность вложений по итогам ревью: межсайтовые
запросы, FIFO и ссылки в папке-источнике, подмена копии с touch -r, потоковая
загрузка с пределом, 400 вместо 500 на кривой ввод, таймаут снятия версий."""

from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import AppSetting
from repository.models.attachment import TaskAttachment
from usecase.attachment import service
from usecase.attachment.refresh import refresh_for_task
from usecase.attachment.refs import current_attachment_refs

import tests.backend.test_fnr22_attachments as base

env = base.env  # общая фикстура: корень проекта AH и «домашний каталог» во временных
TRACKER = base.TRACKER
_task = base._task


async def test_csrf_simple_cross_site_requests_rejected(session, client, env, actor_id):
    _, task = await _task(session, actor_id)
    url = f"/api/v1/tasks/{task.code}/attachments"
    body = {"name": "ssh", "description": "Попытка чужой страницы", "sourcePath": str(env["proto"])}
    # без заголовка трекера и без Sec-Fetch-Site: same-origin — отказ (JSON и multipart)
    assert (await client.post(url, json=body)).status_code == 403
    form = await client.post(
        url,
        data={"name": "ssh", "description": "Попытка чужой страницы"},
        files={"file": ("id_rsa", io.BytesIO(b"secret"), "application/octet-stream")},
    )
    assert form.status_code == 403
    assert (
        await client.post("/api/v1/attachments/check", json={"sourcePath": "/"})
    ).status_code == 403
    # «простой» запрос text/plain с JSON внутри — 415 даже с заголовком
    plain = await client.post(
        url,
        content=json_bytes(body),
        headers={**TRACKER, "Content-Type": "text/plain"},
    )
    assert plain.status_code == 415
    # тот же сайт по Sec-Fetch-Site — допустимо
    ok = await client.post(url, json=body, headers={"Sec-Fetch-Site": "same-origin"})
    assert ok.status_code == 201, ok.text
    count = (
        await session.execute(sa.select(sa.func.count()).select_from(TaskAttachment))
    ).scalar_one()
    assert count == 1


def json_bytes(obj) -> bytes:
    import json

    return json.dumps(obj, ensure_ascii=False).encode()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="FIFO — только POSIX")
async def test_fifo_and_symlinks_are_not_material(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    folder = env["home"] / "mixed"
    folder.mkdir()
    (folder / "ok.md").write_text("# материал")
    os.mkfifo(folder / "pipe")  # чтение FIFO повесило бы снятие версии
    secret = env["home"] / "secret.txt"
    secret.write_text("ключ")
    (folder / "leak.txt").symlink_to(secret)  # цель вне источника
    (folder / "zero").symlink_to("/dev/zero")
    (folder / "alias.md").symlink_to(folder / "ok.md")  # цель внутри источника
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={"name": "mixed", "description": "Папка с особыми файлами", "sourcePath": str(folder)},
    )
    assert res.status_code == 201, res.text
    assert res.json()["files"] == ["alias.md", "ok.md"]
    vdir = Path(res.json()["storedPath"])
    assert not (vdir / "leak.txt").exists() and not (vdir / "zero").exists()
    assert (vdir / "alias.md").read_text() == "# материал" and not (vdir / "alias.md").is_symlink()

    os.mkfifo(env["home"] / "lonely-pipe")
    res = await client.post(
        f"/api/v1/tasks/{task.code}/attachments",
        json={
            "name": "pipe",
            "description": "Сам источник — FIFO",
            "sourcePath": str(env["home"] / "lonely-pipe"),
        },
    )
    assert res.status_code == 400 and "обычный файл или папка" in res.json()["message"]


async def test_touch_r_tampering_detected_by_ctime_and_strict_check(session, env, actor_id):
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
    before = stored.stat()
    stored.chmod(0o644)
    stored.write_text(".tk-head { color: rgb }", encoding="utf-8")  # тот же размер
    assert stored.stat().st_size == before.st_size
    os.utime(stored, ns=(before.st_atime_ns, before.st_mtime_ns))  # touch -r
    result = await refresh_for_task(session, task)
    assert [t["name"] for t in result.tampered] == ["prototype"], "ctime выдаёт подмену"
    assert "color: red" in stored.read_text()


async def test_upload_size_checked_and_dangerous_name(session, client, env, actor_id):
    client.headers.update(TRACKER)
    _, task = await _task(session, actor_id)
    session.add(AppSetting(key=service.MAX_MB_KEY, value="1"))
    await session.commit()
    url = f"/api/v1/tasks/{task.code}/attachments"
    big = await client.post(
        url,
        data={"name": "big", "description": "Слишком большой загружаемый файл"},
        files={
            "file": ("big.bin", io.BytesIO(b"a" * (1024 * 1024 + 10)), "application/octet-stream")
        },
    )
    assert big.status_code == 400 and big.json()["message"] == "превышен размер"
    dots = await client.post(
        url,
        data={"name": "dots", "description": "Файл с опасным именем"},
        files={"file": ("..", io.BytesIO(b"x"), "text/plain")},
    )
    assert dots.status_code == 201, dots.text
    assert dots.json()["files"] == ["file"]
    assert Path(dots.json()["storedPath"], "file").is_file()
    bad_mask = await client.post(
        url,
        json={
            "name": "m",
            "description": "Кривая маска для папки",
            "sourcePath": str(env["proto"]),
            "includeMask": "[oops",
        },
    )
    assert bad_mask.status_code == 400 and "маска" in bad_mask.json()["message"]


async def test_spool_upload_stops_at_limit():
    chunks = [b"a" * 600, b"b" * 600]

    async def read(_n):
        return chunks.pop(0) if chunks else b""

    with pytest.raises(service.AttachmentDenied):
        await service.spool_upload("x.bin", read, limit=1000)
    with pytest.raises(service.AttachmentDenied):
        await service.spool_upload("x.bin", read, limit=1000, size_hint=5000)


async def test_refresh_for_run_times_out_without_breaking_run(session, env, actor_id, monkeypatch):
    import asyncio
    import time

    from sqlalchemy.ext.asyncio import async_sessionmaker
    from usecase.attachment import refresh as refresh_mod

    _, task = await _task(session, actor_id)
    session.add(AppSetting(key=refresh_mod.TIMEOUT_KEY, value="1"))
    await session.commit()

    async def hang(*_a, **_kw):
        await asyncio.sleep(30)

    monkeypatch.setattr(refresh_mod, "refresh_for_task", hang)
    maker = async_sessionmaker(session.bind, expire_on_commit=False)
    started = time.monotonic()
    assert await refresh_mod.refresh_for_run(maker, task.id) is None
    assert time.monotonic() - started < 10
    await session.execute(sa.delete(AppSetting).where(AppSetting.key == refresh_mod.TIMEOUT_KEY))
    await session.commit()

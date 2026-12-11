"""Проверка пути проекта для тика демона (СТ FNR_17 §4.2.1).

Состояние пути проекта пишет ТОЛЬКО демон (до сих пор о пропавшей/недоступной
папке система узнавала только при открытии экрана — usecase/settings/pipeline.py).
Формула та же, что у проверки бэкенда: каталог существует, является папкой и
доступен для записи, по пути, переведённому «как на компьютере → как в
контейнере» тем же правилом host_to_container, что рабочие копии и слияния
(СТ §4.2.1.2.2). Бэкенд сброс в unknown при смене пути — 4.5.2 (AH-285).
"""

from __future__ import annotations

import os

# Общий предел на ВСЕ проекты за тик (СТ §4.2.1.2.4-5): число зафиксировано
# СТ константой — ключа в app_setting не вводим (решение досье AH-282 §9).
CHECK_TIMEOUT_SECONDS = 5.0

# Деталь по таймауту (СТ §4.2.1.2.3d)
UNKNOWN_TIMEOUT_DETAIL = "Проверка не завершилась за 5 секунд"


def check_directory(host_path: str) -> tuple[str, str]:
    """Проверка одного проекта — ровно один вызов на тик (НФТ §4.2.1.5.4).

    Возвращает (status, detail) строго по СТ §4.2.1.2.3: ok — деталь пустая;
    missing — «Каталог не существует: <путь как на компьютере>»; readonly —
    «Нет права записи: <путь как на компьютере>»; неожиданный отказ ОС —
    unknown с текстом отказа. os подменяется в тестах: от root os.access
    на каталоге 0500 возвращает True, readonly иначе не воспроизвести
    (досье AH-282 §7).
    """
    from infrastructure.paths import host_to_container

    try:
        real = host_to_container(host_path)
        if not os.path.isdir(real):
            return "missing", f"Каталог не существует: {host_path}"
        if not os.access(real, os.W_OK):
            return "readonly", f"Нет права записи: {host_path}"
        return "ok", ""
    except OSError as err:
        return "unknown", str(err)

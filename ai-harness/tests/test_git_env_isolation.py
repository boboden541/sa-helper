"""Тесты не наследуют окружение git: унаследованный GIT_DIR (хук pre-push из
связанной рабочей копии) направлял команды временных репозиториев в настоящий
репозиторий — 27.12.2026 сдвинут main и испорчен конфиг."""

from __future__ import annotations

import os

from tests.conftest import GIT_ENV_VARS


def test_inherited_git_env_cleared():
    leaked = [v for v in GIT_ENV_VARS if v in os.environ]
    assert leaked == []

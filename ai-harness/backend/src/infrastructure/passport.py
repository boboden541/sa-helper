"""Паспорт проверки проекта (СТ FNR-22 4.2.1): `.harness/passport.json` в
репозитории проекта — как конвейеру поднять, открыть и наполнить приложение.

Точка истины — основная копия проекта (как декларация проверок): правка
паспорта в ветке задачи не действует до вливания. Секретов в паспорте нет —
учётные данные лежат в настройках конвейера, паспорт называет только ключ.
Локальные адреса разработчика остаются в `.harness/stand.json` вне git.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

PASSPORT_FILE = ".harness/passport.json"
NO_PASSPORT = "нет паспорта проверки проекта"
AUTH_MODES = ("none", "form", "token")
DEFAULT_VIEWPORTS = (1440, 980)
DEFAULT_THEMES = ("light",)
DEFAULT_START_TIMEOUT = 300
# области проверок, которым нужен поднятый стенд: без паспорта — неизвестность
PASSPORT_SCOPES = frozenset({"e2e", "visual", "story"})

_AUTH_KEYS = frozenset({"mode", "secret_key", "login_path"})
_SECRET_NAME = re.compile(
    r"(pass(word)?|passwd|token|secret|api[_-]?key|credential|private[_-]?key)", re.I
)
_URL_CREDS = re.compile(r"://[^/@\s:]+:[^/@\s]+@")
_PLACEHOLDER = re.compile(r"\{(env\.[A-Za-z_][A-Za-z0-9_]*|[a-z_]+)\}")


class PassportError(Exception):
    """Паспорт есть, но не принят: не читается, неполон или содержит секрет."""


@dataclass(frozen=True)
class Passport:
    start: str
    stop: str
    health: str
    urls: dict[str, str]
    start_timeout_sec: int = DEFAULT_START_TIMEOUT
    auth_mode: str = "none"
    auth_secret_key: str | None = None
    auth_login_path: str | None = None
    seed: str | None = None
    viewports: tuple[int, ...] = DEFAULT_VIEWPORTS
    themes: tuple[str, ...] = DEFAULT_THEMES
    ui_mask: tuple[str, ...] | None = None
    env_file: str | None = None
    notes: tuple[str, ...] = field(default_factory=tuple)


def passport_path(project_root: str | Path) -> Path:
    return Path(project_root) / PASSPORT_FILE


def _secret_problem(data: dict) -> str | None:
    """Значение учётных данных в паспорте — отказ (п. 4): ключи с именами
    секретов (кроме auth.secret_key — это ИМЯ настройки) и логины в адресах."""
    auth = data.get("auth")
    if isinstance(auth, dict):
        extra = sorted(k for k in auth if k not in _AUTH_KEYS)
        if extra:
            return f"секрет в паспорте: auth.{extra[0]} — учётные данные хранятся в настройках"

    def walk(node, path: str) -> str | None:
        if isinstance(node, dict):
            for key, val in node.items():
                here = f"{path}.{key}" if path else str(key)
                if here != "auth.secret_key" and _SECRET_NAME.search(str(key)) and val:
                    return f"секрет в паспорте: {here}"
                found = walk(val, here)
                if found:
                    return found
        elif isinstance(node, list):
            for i, val in enumerate(node):
                found = walk(val, f"{path}[{i}]")
                if found:
                    return found
        elif isinstance(node, str) and _URL_CREDS.search(node):
            return f"секрет в паспорте: учётные данные в адресе ({path})"
        return None

    return walk(data, "")


def _str_list(raw, name: str, cast=str) -> tuple | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise PassportError(f"{PASSPORT_FILE}: {name} — ожидается непустой список")
    try:
        return tuple(cast(x) for x in raw)
    except (TypeError, ValueError) as err:
        raise PassportError(f"{PASSPORT_FILE}: {name} — {err}") from err


def parse_passport(data) -> Passport:
    if not isinstance(data, dict):
        raise PassportError(f"{PASSPORT_FILE}: ожидается объект")
    secret = _secret_problem(data)
    if secret:
        raise PassportError(secret)
    missing = [k for k in ("start", "stop", "health", "urls") if k not in data]
    if missing:
        raise PassportError(f"{PASSPORT_FILE}: нет обязательных полей: {', '.join(missing)}")
    for key in ("start", "stop"):
        if not isinstance(data[key], str) or not data[key].strip():
            raise PassportError(f"{PASSPORT_FILE}: {key} — нужна команда")
    if not isinstance(data["health"], str):
        raise PassportError(f"{PASSPORT_FILE}: health — нужен адрес проверки готовности")
    urls = data["urls"]
    if not isinstance(urls, dict) or not any(
        isinstance(urls.get(k), str) and urls[k].strip() for k in ("web", "api")
    ):
        raise PassportError(f"{PASSPORT_FILE}: urls — нужен хотя бы один адрес web или api")
    auth = data.get("auth") or {"mode": "none"}
    if not isinstance(auth, dict):
        raise PassportError(f"{PASSPORT_FILE}: auth — ожидается объект")
    mode = str(auth.get("mode") or "none")
    if mode not in AUTH_MODES:
        raise PassportError(f"{PASSPORT_FILE}: auth.mode — одно из {', '.join(AUTH_MODES)}")
    secret_key = auth.get("secret_key")
    if mode != "none" and not secret_key:
        raise PassportError(
            f"{PASSPORT_FILE}: auth.secret_key — ключ настройки конвейера с учётными данными"
        )
    try:
        timeout = int(data.get("start_timeout_sec") or DEFAULT_START_TIMEOUT)
    except (TypeError, ValueError) as err:
        raise PassportError(f"{PASSPORT_FILE}: start_timeout_sec — {err}") from err
    seed = data.get("seed")
    if seed is not None and not isinstance(seed, str):
        raise PassportError(f"{PASSPORT_FILE}: seed — команда или null")
    return Passport(
        start=data["start"].strip(),
        stop=data["stop"].strip(),
        health=data["health"].strip(),
        urls={k: str(v).strip() for k, v in urls.items() if k in ("web", "api") and v},
        start_timeout_sec=max(10, min(timeout, 3600)),
        auth_mode=mode,
        auth_secret_key=str(secret_key) if secret_key else None,
        auth_login_path=str(auth["login_path"]) if auth.get("login_path") else None,
        seed=seed.strip() if isinstance(seed, str) and seed.strip() else None,
        viewports=_str_list(data.get("viewports"), "viewports", int) or DEFAULT_VIEWPORTS,
        themes=_str_list(data.get("themes"), "themes") or DEFAULT_THEMES,
        ui_mask=_str_list(data.get("ui_mask"), "ui_mask"),
        env_file=str(data["env_file"]).strip() if data.get("env_file") else None,
        notes=_str_list(data.get("notes"), "notes") or (),
    )


def load_passport(project_root: str | Path | None) -> Passport | None:
    """Паспорт основной копии проекта; None — файла нет; PassportError — не принят."""
    if not project_root:
        return None
    path = passport_path(project_root)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise PassportError(f"{PASSPORT_FILE} не читается: {err}") from err
    return parse_passport(data)


def passport_problem(project_root: str | Path | None) -> str | None:
    """Причина неизвестности для проверок, которым нужен стенд; None — паспорт принят."""
    try:
        return None if load_passport(project_root) else NO_PASSPORT
    except PassportError as err:
        return f"паспорт проверки проекта не принят: {err}"


def code_vars(code: str, cwd: str | None = None) -> dict[str, str]:
    """Плейсхолдеры кода задачи: {code} — как есть, {code_lc} — строчными без
    разделителей (имена профилей и compose-проектов стендов); {cwd} — копия
    проверяемого кода (пакет истории — копия предварительного слияния)."""
    out = {"code": code, "code_lc": re.sub(r"[^a-z0-9]", "", code.lower())}
    if cwd:
        out["cwd"] = cwd
    return out


def render(template: str | None, values: dict[str, str]) -> str:
    """Подстановка {code}, {code_lc}, {cwd}, {web}, {api}, {env.X}; неизвестные
    плейсхолдеры остаются как есть (видно в выводе команды)."""
    if not template:
        return ""

    def repl(m: re.Match) -> str:
        return values.get(m.group(1), m.group(0))

    return _PLACEHOLDER.sub(repl, template)


def read_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            key, sep, val = line.partition("=")
            if sep and key.strip() and not key.strip().startswith("#"):
                out[key.strip()] = val.strip()
    except OSError:
        return {}
    return out


def stand_values(passport: Passport, project_root: str | Path, code: str) -> dict[str, str]:
    """Значения плейсхолдеров стенда: код, переменные профиля стенда (env_file),
    затем адреса urls и health с уже подставленными портами."""
    values = code_vars(code, str(project_root))
    if passport.env_file:
        env = read_env_file(Path(project_root) / render(passport.env_file, values))
        values.update({f"env.{k}": v for k, v in env.items()})
    for key in ("web", "api"):
        if passport.urls.get(key):
            values[key] = render(passport.urls[key], values)
    return values


def passport_state(project_root: str | Path | None) -> dict:
    """Состояние паспорта для карточки проекта (UI 5.3): filled | missing | error."""
    try:
        passport = load_passport(project_root)
    except PassportError as err:
        return {"state": "error", "reason": str(err)}
    if passport is None:
        return {
            "state": "missing",
            "reason": "без паспорта браузерные и визуальные проверки дают «неизвестность»",
        }
    return {
        "state": "filled",
        "start": passport.start,
        "auth": passport.auth_mode,
        "seed": passport.seed,
        "urls": dict(passport.urls),
        "viewports": list(passport.viewports),
        "themes": list(passport.themes),
    }

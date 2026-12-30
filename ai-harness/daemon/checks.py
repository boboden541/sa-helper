"""Программные проверки задачи: проект описывает их в .harness/checks.json,
демон запускает после каждого прогона (и агент — инструментом harness_check).

Идея заимствована у craft-anything: работу агента проверяет программа, а не его
отчёт. Проверка «пройдена» только если процесс завершился с кодом 0 и ничего
не осталось неизвестным (таймаут, нечитаемый конфиг — неизвестное, не успех).

Формат .harness/checks.json (в корне целевого репозитория проекта):
    {"checks": [
      {"id": "build", "title": "Сборка", "cmd": "npm run build", "timeout_sec": 600},
      {"id": "tests", "title": "Тесты", "cmd": "pytest -q", "cwd": "backend",
       "statuses": ["in_progress", "in_testing"]}
    ]}
    Необязательные: cwd (относительно корня репозитория), timeout_sec (по
    умолчанию daemon.check_timeout_seconds), statuses — ключи статусов, где
    проверка запускается; без них — статусы классов work и acceptance, а в flow
    без классов — статусы с чеклист-гейтом (работа, ревью, тестирование).
    FNR-21 FR-5.1: scope — профиль тяжести fast|full|e2e (проверка без scope
    выполняется всегда; со scope — только в совпадающем профиле: fast на
    рабочих статусах, full на приёмке, e2e — только на приёмке); paths —
    glob-фильтры по дельте ветки задачи (проверка пропускается, если ни один
    изменённый путь не подошёл; дельту вычислить не удалось — ничего не
    отсекается).
    FNR-22 4.1.3: scope visual (визуальная сверка) — как e2e, только на
    приёмке; scope story — пакет приёмки истории, в прогонах задач не
    исполняется. Проверки областей e2e/visual/story не пере-используются
    никогда — исполняются перед каждым переходом заново (NO_REUSE_SCOPES).
    FNR-22 4.2.4: scope acceptance — проверки приёмки истории на ветках её
    детей (daemon/acceptance.py), как e2e: только на приёмке, без переноса.
    FNR-22 4.3.2/4.3.3: kind — вид проверки: cmd (команда, по умолчанию),
    visual (сверка с эталоном, исполнитель daemon/visual), design_review
    (дизайн-ревью после сверки, daemon/scheduler/design_review.py). Для них
    cmd не нужен, поля описания — в spec; область по умолчанию visual, фильтр
    paths не применяется, пере-использования нет.
    Решение владельца 30.12: сверка с макетом (visual, design_review) живёт
    только в проверках приёмки истории — там она закреплена за задачами (tasks).
    В общем списке проекта такая запись не исполняется: вместо неё в пачке
    красная строка с причиной (вид rejected), остальные проверки идут как обычно.
    Решение владельца 30.12 (2а): результат командной проверки — список случаев.
    Команда получает HARNESS_REPORT_DIR и HARNESS_CASES, пишет туда cases.json или
    JUnit XML; полный вывод — log.txt (daemon/check_cases.py).
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import json
import os
import signal
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from daemon.check_cases import CASES_FILE, REPORTS_DIR
from daemon.check_cases import collect as collect_cases
from daemon.check_cases import run_dir as case_run_dir

DEFAULT_KINDS = ("work", "acceptance")
# меньше этого остатка бюджета проверку не начинаем: не успеет ничего показать
MIN_SLOT_SEC = 30
CHECKS_FILE = ".harness/checks.json"
MAX_CHECKS = 20
MAX_CMD_LEN = 2000
OUTPUT_TAIL = 1500
CONFIG_CHECK = "checks-config"
SCOPES = ("", "fast", "full", "e2e", "visual", "story", "acceptance")
# FNR-22 4.1.3: результат этих областей зависит от чужих изменений (общие стили,
# вливания соседей) — зелёная пачка по ним не переносится
NO_REUSE_SCOPES = frozenset({"e2e", "visual", "story", "acceptance"})
_ACCEPTANCE_SCOPES = ("e2e", "visual", "acceptance")
KINDS = ("cmd", "visual", "design_review")
COMPARISON_KINDS = frozenset({"visual", "design_review"})
REJECTED_KIND = "rejected"
COMPARISON_IN_PROJECT = (
    "Сверка с макетом в общем списке проверок проекта не поддерживается: её закрепляют "
    "за задачами в проверках приёмки истории"
)
# строки дизайн-ревью в пачке: dr-<id визуальной сверки> (состав пачки для пере-использования)
DESIGN_REVIEW_PREFIX = "dr-"


class CheckConfigError(Exception):
    """Файл проверок есть, но не читается — это неизвестность, а не успех."""


@dataclass(frozen=True)
class CheckDef:
    id: str
    title: str
    cmd: str
    cwd: str | None = None
    timeout_sec: int = 600
    statuses: tuple[str, ...] = ()
    kinds: tuple[str, ...] = ()
    env: dict = field(default_factory=dict)
    # FNR-21 FR-5.1: scope — профиль тяжести (fast|full|e2e; FNR-22: visual|story); без
    # scope выполняется всегда, со scope — только в совпадающем профиле
    # (fast = рабочие статусы, full = приёмка; e2e — только на приёмке);
    # paths — glob-фильтры: проверка запускается, только если дельта ветки
    # задачи затронула хотя бы один подходящий путь
    scope: str = ""
    paths: tuple[str, ...] = ()
    kind: str = "cmd"
    spec: dict = field(default_factory=dict)  # описание visual/design_review


@dataclass(frozen=True)
class CheckOutcome:
    check: str
    title: str
    passed: bool
    detail: str = ""
    unknowns: list[str] = field(default_factory=list)
    claims: list[dict] = field(default_factory=list)
    duration_ms: int | None = None
    # FNR-22 4.3.1 п.8 и 4.3.2: версии вложений ({"attachments": {...}}), отчёт и
    # снимки визуальной сверки (task_check.artifacts)
    artifacts: dict | None = None


@dataclass
class CheckBudget:
    """Бюджет пачки внутри сессии агента (harness_check): вызов не длится дольше
    seconds. Не начатые и оборванные бюджетом проверки откладываются — их
    исполняет демон пачкой после прогона, вне сессии."""

    seconds: int
    started: float = field(default_factory=time.monotonic)
    deferred: list[dict] = field(default_factory=list)

    def left(self) -> float:
        return self.seconds - (time.monotonic() - self.started)

    def slot(self, limit: int) -> int | None:
        left = self.left()
        return None if left < MIN_SLOT_SEC else max(1, int(min(limit, left)))

    def defer(self, defn: CheckDef, why: str) -> None:
        self.deferred.append({"id": defn.id, "title": defn.title, "reason": why})


def spawn_group() -> dict:
    """Своя группа процессов: таймаут и отмена гасят и потомков проверки
    (npx → node → chromium), а не одну оболочку."""
    return {"start_new_session": True} if os.name == "posix" else {}


def kill_group(proc) -> None:
    if proc.returncode is not None:
        return
    try:
        if os.name == "posix":
            os.killpg(proc.pid, signal.SIGKILL)
        else:
            proc.kill()
    except (ProcessLookupError, PermissionError):
        pass


def load_checks(project_root: Path, *, allow_comparison: bool = False) -> list[CheckDef]:
    """Список проверок проекта; [] — файла нет (проверки не настроены).
    CheckConfigError — файл есть, но не разбирается. allow_comparison — сверку
    с макетом принимает только разбор проверок приёмки истории; в общем списке
    проекта она становится строкой вида rejected (см. COMPARISON_IN_PROJECT)."""
    path = Path(project_root) / CHECKS_FILE
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise CheckConfigError(f"{CHECKS_FILE} не читается: {err}") from err
    items = data.get("checks") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise CheckConfigError(f"{CHECKS_FILE}: ожидается список checks")
    out: list[CheckDef] = []
    seen: set[str] = set()
    for raw in items[:MAX_CHECKS]:
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("id") or "").strip()
        cmd = str(raw.get("cmd") or raw.get("command") or "").strip()
        kind = str(raw.get("kind") or "cmd").strip().lower()
        if kind not in KINDS:
            continue
        if kind != "cmd":
            cmd = cmd or f"<{kind}>"
        if not cid or not cmd or cid in seen:
            continue
        seen.add(cid)
        statuses = raw.get("statuses") or []
        kinds = raw.get("kinds") or []
        try:
            timeout = int(raw.get("timeout_sec") or 600)
        except (TypeError, ValueError):
            timeout = 600
        scope = str(raw.get("scope") or "").strip().lower()
        if scope not in SCOPES:
            scope = ""
        if kind != "cmd" and scope in ("", "fast", "full"):
            scope = "visual"  # сверка зависит от чужих стилей — не пере-используется
        rejected = kind in COMPARISON_KINDS and not allow_comparison
        raw_paths = raw.get("paths")
        paths = (
            tuple(str(g).strip()[:200] for g in raw_paths if isinstance(g, str) and str(g).strip())[
                :10
            ]
            if isinstance(raw_paths, list)
            else ()
        )
        out.append(
            CheckDef(
                id=cid[:32],
                title=str(raw.get("title") or cid)[:200],
                cmd=cmd[:MAX_CMD_LEN],
                cwd=(str(raw["cwd"]).strip()[:500] or None) if raw.get("cwd") else None,
                timeout_sec=max(1, min(timeout, 24 * 3600)),
                statuses=tuple(str(s) for s in statuses if s)[:40]
                if isinstance(statuses, list)
                else (),
                kinds=tuple(str(k) for k in kinds if k)[:20] if isinstance(kinds, list) else (),
                env={str(k): str(v) for k, v in (raw.get("env") or {}).items()}
                if isinstance(raw.get("env"), dict)
                else {},
                scope=scope,
                paths=paths,
                kind=REJECTED_KIND if rejected else kind,
                spec=(
                    {"reason": COMPARISON_IN_PROJECT, "declared_kind": kind}
                    if rejected
                    else _kind_spec(raw)
                    if kind != "cmd"
                    else {}
                ),
            )
        )
    return out


def _kind_spec(raw: dict) -> dict:
    from daemon.visual.runner import SPEC_KEYS

    return {k: raw[k] for k in SPEC_KEYS if k in raw}


def select_checks(
    defs: list[CheckDef],
    status_key: str,
    status_kind: str | None,
    default_timeout: int = 600,
    has_gate: bool = False,
    profile: str | None = None,
    changed: set[str] | None = None,
) -> list[tuple[CheckDef, int]]:
    """Проверки, применимые к статусу прогона: явные statuses, иначе классы
    стадии (по умолчанию work/acceptance; у flow без классов — статусы с
    чеклист-гейтом: работа, ревью, тестирование). FNR-21 FR-5.1: profile
    (fast|full) режет проверки чужого scope (e2e — только на приёмке);
    changed — множество путей дельты ветки: проверки с paths без совпадений
    пропускаются (None — дельту вычислить не удалось, ничего не отсекается).
    Возвращает пары (определение, таймаут): у определения без timeout_sec —
    общий лимит демона."""
    chosen: list[tuple[CheckDef, int]] = []
    for d in defs:
        if d.statuses:
            applies = status_key in d.statuses
        elif d.kinds:
            applies = bool(status_kind) and status_kind in d.kinds
        elif status_kind is None:
            applies = has_gate
        else:
            applies = status_kind in DEFAULT_KINDS
        if applies and d.scope == "story":
            applies = profile == "story"  # пакет приёмки истории, не прогон задачи
        elif applies and d.scope and profile:
            applies = d.scope == profile or (
                d.scope in _ACCEPTANCE_SCOPES and status_kind == "acceptance"
            )
        if applies and d.paths and changed is not None and d.kind == "cmd":
            applies = any(fnmatch.fnmatch(f, g) for f in changed for g in d.paths)
        if applies:
            chosen.append((d, d.timeout_sec if d.timeout_sec != 600 else default_timeout))
    return chosen


async def run_check(
    defn: CheckDef,
    cwd: Path,
    timeout_sec: int | None = None,
    att_refs: dict | None = None,
    kind_ctx=None,
) -> CheckOutcome:
    """Запускает одну проверку в cwd (или defn.cwd под ним) с таймаутом.
    Код 0 — пройдено; иначе — не пройдено с хвостом вывода; таймаут/запуск
    невозможен — неизвестность (не засчитывается ни как успех, ни как провал).
    Плейсхолдер {cwd} в команде подставляется каталогом работы задачи
    (СТ FNR-19 4.1.1.2 п.6): команда типа docker exec -w {cwd} … исполняется
    в контейнере окружения над кодом ветки задачи.
    kind_ctx (задача и корень проекта) включает формат «случаи»: команда получает
    HARNESS_REPORT_DIR и HARNESS_CASES, вывод сохраняется в log.txt (daemon/check_cases)."""
    if defn.kind == REJECTED_KIND:
        return rejected_outcome(defn)
    limit = int(timeout_sec or defn.timeout_sec or 600)
    workdir = Path(cwd)
    if defn.cwd:
        workdir = workdir / defn.cwd
    if not workdir.is_dir():
        return CheckOutcome(
            check=defn.id,
            title=defn.title,
            passed=False,
            unknowns=[f"каталог проверки не существует: {workdir}"],
        )
    cmd = defn.cmd.replace("{cwd}", str(cwd))
    from usecase.attachment.refs import substitute_att, used_versions

    used = used_versions([defn.cmd], att_refs or {})
    cmd, missing_att = substitute_att(cmd, att_refs or {})
    artifacts = {"attachments": used} if used else None
    if missing_att:
        return CheckOutcome(
            check=defn.id,
            title=defn.title,
            passed=False,
            unknowns=[f"вложение не найдено: {', '.join(sorted(set(missing_att)))}"],
        )
    shell = ["/bin/sh", "-c", cmd] if sys.platform != "win32" else ["cmd", "/c", cmd]
    report = _report_dir(kind_ctx, defn.id)
    env = {k: v for k, v in _base_env().items() if k not in ("HARNESS_REPORT_DIR", "HARNESS_CASES")}
    env.update(defn.env)  # папка отчёта родителя не наследуется — только своя
    if report is not None:
        env.update(HARNESS_REPORT_DIR=str(report), HARNESS_CASES=str(report / CASES_FILE))
    started = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *shell,
            cwd=str(workdir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            **spawn_group(),
        )
    except OSError as err:
        return CheckOutcome(
            check=defn.id,
            title=defn.title,
            passed=False,
            unknowns=[f"не удалось запустить: {err}"],
        )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=limit)
    except asyncio.CancelledError:
        kill_group(proc)  # прогон оборван — браузеры проверки не живут сиротами
        raise
    except asyncio.TimeoutError:
        kill_group(proc)
        await proc.wait()
        return CheckOutcome(
            check=defn.id,
            title=defn.title,
            passed=False,
            unknowns=[f"превышено время проверки ({limit} с) — процесс остановлен"],
            duration_ms=int((time.monotonic() - started) * 1000),
            artifacts=artifacts,
        )
    text = out.decode("utf-8", errors="replace").strip()
    tail = text[-OUTPUT_TAIL:] if len(text) > OUTPUT_TAIL else text
    passed = proc.returncode == 0
    unknowns: list[str] = []
    if report is not None:
        extra, contradiction = collect_cases(report, kind_ctx.project_root, text, proc.returncode)
        artifacts = {**(artifacts or {}), **extra} or None
        unknowns = [contradiction] if contradiction else []
    return CheckOutcome(
        check=defn.id,
        title=defn.title,
        passed=passed,
        # FNR-21 FR-5.4: агенту — выжимка (упавшие тесты + хвост трейсбека),
        # не сырые сотни строк лога
        detail=(f"exit {proc.returncode}\n{compact_failure(text)}" if not passed else tail[-400:]),
        unknowns=unknowns,
        duration_ms=int((time.monotonic() - started) * 1000),
        artifacts=artifacts,
    )


def _report_dir(kind_ctx, check_id: str) -> Path | None:
    """Папка отчёта запуска; нет контекста задачи — формат «случаи» выключен."""
    if kind_ctx is None or not getattr(kind_ctx, "project_root", None):
        return None
    try:
        return case_run_dir(kind_ctx.project_root, kind_ctx.task_code, check_id)
    except OSError:
        return None


async def changed_files(cwd: Path, base_branch: str | None) -> set[str] | None:
    """Пути дельты ветки задачи (base...HEAD) и незафиксированного (FNR-21
    FR-5.1) — фильтр paths. None — git недоступен: ничего не отсекается."""
    cmds: list[list[str]] = []
    if base_branch:
        cmds.append(["diff", "--name-only", f"{base_branch}...HEAD"])
    # неотслеживаемое — по файлам: свёрнутый каталог (".harness/") не отделить от отчётов
    cmds += [["diff", "--name-only"], ["status", "--porcelain", "--untracked-files=all"]]
    files: set[str] = set()
    for args in cmds:
        try:
            code, out = await _git(args, cwd)
        except (OSError, asyncio.TimeoutError):
            return None
        if code != 0:
            return None
        for line in out.splitlines():
            line = line.strip()
            if not line:
                continue
            if args[0] == "status":
                line = line[3:].strip().strip('"')
                if line.startswith("?? "):
                    line = line[3:].strip().strip('"')
            if not _is_report(line):
                files.add(line)
    return files


def _is_report(path: str) -> bool:
    """Отчёты проверок (.harness/reports) — выход демона, не работа задачи: они не
    входят ни в дельту для paths, ни в отпечатки прогресса и пере-использования."""
    return path == REPORTS_DIR or path.startswith(REPORTS_DIR + "/")


_FAIL_MARKS = ("FAILED", "ERROR ", "ERROR:", "AssertionError", "Traceback", "✕", "FAIL")


def compact_failure(text: str, keep_tail: int = 30, cap: int = OUTPUT_TAIL) -> str:
    """Компактная подача красной проверки (FNR-21 FR-5.4): строки FAILED/ERROR
    (список упавших тестов) + последние 30 строк (итоги, трейсбек) вместо
    сырого хвоста на сотни строк. Повторы убираются, объём — до cap."""
    lines = text.splitlines()
    marked = [ln for ln in lines if any(m in ln for m in _FAIL_MARKS)]
    picked: list[str] = []
    seen: set[str] = set()
    for ln in marked + lines[-keep_tail:]:
        if ln.strip() and ln not in seen:
            seen.add(ln)
            picked.append(ln)
    return "\n".join(picked)[-cap:]


def _base_env() -> dict[str, str]:
    import os

    env = dict(os.environ)
    env.setdefault("CI", "1")  # без интерактивных вопросов и цвета в выводе
    env.setdefault("FORCE_COLOR", "0")
    return env


async def run_checks(
    defs: list[CheckDef],
    cwd: Path,
    status_key: str,
    status_kind: str | None,
    default_timeout: int,
    has_gate: bool = False,
    profile: str | None = None,
    base_branch: str | None = None,
    att_refs: dict | None = None,
    kind_ctx=None,
    budget: CheckBudget | None = None,
) -> list[CheckOutcome]:
    """Все применимые проверки по очереди; каждая — свой таймаут. Дельта
    ветки для paths-фильтра вычисляется один раз на пачку (FNR-21 FR-5.1).
    att_refs — вложения задачи для подстановки {att:<имя>} (FNR-22 4.3.1);
    kind_ctx — контекст задачи для визуальной сверки (daemon/visual);
    дизайн-ревью исполняет демон после пачки, здесь оно пропускается;
    budget — пачка в сессии агента: не уложившееся откладывается демону."""
    out: list[CheckOutcome] = []
    changed = await changed_files(Path(cwd), base_branch) if any(d.paths for d in defs) else None
    for defn, timeout in select_checks(
        defs, status_key, status_kind, default_timeout, has_gate, profile=profile, changed=changed
    ):
        if defn.kind == "design_review":
            continue
        got = await run_in_budget(defn, timeout, budget, Path(cwd), att_refs, kind_ctx)
        if got is not None:
            out.append(got)
    return out


async def run_one(
    defn: CheckDef, cwd: Path, timeout: int, att_refs: dict | None = None, kind_ctx=None
) -> CheckOutcome:
    if defn.kind == "visual":
        from daemon.visual.runner import run_visual_check

        return await run_visual_check(defn, Path(cwd), timeout, kind_ctx)
    return await run_check(defn, cwd, timeout, att_refs=att_refs, kind_ctx=kind_ctx)


async def run_in_budget(
    defn: CheckDef,
    timeout: int,
    budget: CheckBudget | None,
    cwd: Path,
    att_refs: dict | None = None,
    kind_ctx=None,
) -> CheckOutcome | None:
    """Проверка с учётом бюджета пачки; None — отложена демону."""
    if budget is None:
        return await run_one(defn, cwd, timeout, att_refs, kind_ctx)
    slot = budget.slot(timeout)
    if slot is None:
        budget.defer(defn, "не начата: бюджет сессии исчерпан")
        return None
    began = time.monotonic()
    got = await run_one(defn, cwd, slot, att_refs, kind_ctx)
    if slot < timeout and got.unknowns and time.monotonic() - began >= slot - 0.5:
        budget.defer(defn, f"оборвана бюджетом сессии ({slot} с)")
        return None
    return got


def rejected_outcome(defn: CheckDef) -> CheckOutcome:
    """Запись, которую общий список проекта не исполняет: красная строка с
    причиной вместо молчаливого пропуска — остальные проверки идут как обычно."""
    return CheckOutcome(
        check=defn.id,
        title=defn.title,
        passed=False,
        unknowns=[str((defn.spec or {}).get("reason") or COMPARISON_IN_PROJECT)],
    )


def config_error_outcome(err: CheckConfigError) -> CheckOutcome:
    return CheckOutcome(
        check=CONFIG_CHECK, title="Файл проверок", passed=False, unknowns=[str(err)]
    )


_GIT_FLAGS = ["-c", "core.quotepath=false"]


async def _git(args: list[str], cwd: Path) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *_GIT_FLAGS,
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _err = await asyncio.wait_for(proc.communicate(), timeout=120)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, ""
    return proc.returncode or 0, out.decode("utf-8", errors="replace")


async def _hash_status_entries(h, root: Path, status: str, skip=None) -> None:
    """Хэш содержимого изменённых/неследимых файлов (porcelain -z).
    skip(путь) — файл исключается из отпечатка (маска дельты, СТ FNR-19 4.2.1)."""
    skip_next = False
    for entry in status.split("\0"):
        if skip_next:  # porcelain -z: за R/C-записью следует исходный путь
            skip_next = False
            continue
        if not entry:
            continue
        xy, path_text = entry[:2], entry[3:]
        if xy[:1] in ("R", "C"):
            skip_next = True
        if _is_report(path_text) or (skip is not None and skip(path_text)):
            continue
        h.update(xy.encode("utf-8", errors="replace"))
        h.update(path_text.encode("utf-8", errors="replace"))
        target = root / path_text
        if "D" in xy:  # удалённый файл — содержимого нет
            continue
        try:
            if target.is_file() and target.stat().st_size <= 20_000_000:
                h.update(hashlib.sha256(target.read_bytes()).digest())
        except OSError:
            continue


async def _status_text(root: Path) -> str | None:
    code_s, status = await _git(["status", "--porcelain", "-z", "--untracked-files=all"], cwd=root)
    if code_s != 0:
        return None
    return status


async def worktree_fingerprint(cwd: Path | None, skip=None) -> str | None:
    """Отпечаток прогресса: HEAD + содержимое изменённых/неследимых файлов.
    None — каталог не git-репозиторий (стагнация считается только по изменениям
    состояния задачи). skip(путь) — маска: файл не входит в отпечаток."""
    if not cwd:
        return None
    root = Path(cwd)
    if not root.is_dir():
        return None
    code, head = await _git(["rev-parse", "HEAD"], cwd=root)
    status = await _status_text(root)
    if status is None:
        return None
    h = hashlib.sha256()
    h.update(head.strip().encode("utf-8", errors="replace"))
    if code != 0:
        h.update(b"no-commits")
    await _hash_status_entries(h, root, status, skip)
    return h.hexdigest()


async def dirty_fingerprint(cwd: Path | None, skip=None) -> str | None:
    """Отпечаток НЕЗАКОММИЧЕННОГО состояния: только изменённые/неследимые файлы
    (маскируемые — скип), без HEAD. Для пере-использования проверок (kept-checks,
    СТ FNR-19 4.2.1): коммиты сравниваются отдельно по маске продуктовой дельты,
    грязная часть — этим отпечатком. None — не git-репозиторий."""
    if not cwd:
        return None
    root = Path(cwd)
    if not root.is_dir():
        return None
    status = await _status_text(root)
    if status is None:
        return None
    h = hashlib.sha256()
    await _hash_status_entries(h, root, status, skip)
    return h.hexdigest()

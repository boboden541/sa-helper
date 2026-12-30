"""Проверки приёмки истории (СТ FNR-22 4.2.4).

Задача «Проверки приёмки» (тег acceptance) кладёт их в репозиторий проекта:
`.harness/acceptance/<код истории>/checks.json` — формат декларации проверок
(.harness/checks.json) плюс поле `criterion` («AC истории N») или `tasks`
(коды детей) у проверки и ключ `manual`: [{criterion, reason}] — критерии,
которые программой не проверить («ручной (ПСИ)»).

Источник истины — ветка истории: декларация читается оттуда (git show), а
каталог проверок перед исполнением выгружается из неё же, так что ребёнок не
может ослабить сценарий в своей рабочей копии. В команде проверки каталог
указывается плейсхолдером {acceptance} (или путём .harness/acceptance/<код>).
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import shutil
import tarfile
import tempfile
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from daemon.checks import CheckConfigError, CheckDef, load_checks

ACCEPTANCE_ROOT = ".harness/acceptance"
EXEC_ROOT = ".harness/acceptance-exec"
ACCEPTANCE_FILE = "checks.json"
ACC_ID_PREFIX = "acc-"
ACCEPTANCE_TAG = "acceptance"
_GIT_TIMEOUT = 60
_STORY_AC = re.compile(r"AC\s+истории\s*(\d+)", re.IGNORECASE)


@dataclass(frozen=True)
class ManualCriterion:
    criterion: str
    reason: str


@dataclass(frozen=True)
class StoryAcceptance:
    """Декларация проверок приёмки истории из её ветки. id проверок — с
    префиксом acc- (не смешиваются с проверками проекта в пачке)."""

    story_code: str
    checks: list[CheckDef]
    criteria: dict[str, str] = field(default_factory=dict)
    tasks: dict[str, tuple[str, ...]] = field(default_factory=dict)
    manual: list[ManualCriterion] = field(default_factory=list)


def acceptance_dir(story_code: str) -> str:
    return f"{ACCEPTANCE_ROOT}/{story_code}"


async def _git_bytes(args: list[str], cwd: Path) -> tuple[int, bytes]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        "-c",
        "core.quotepath=false",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, b""
    return proc.returncode or 0, out


def parse_story_acceptance(story_code: str, text: str) -> StoryAcceptance:
    try:
        data = json.loads(text)
    except ValueError as err:
        raise CheckConfigError(
            f"{acceptance_dir(story_code)}/{ACCEPTANCE_FILE} не читается: {err}"
        ) from err
    if not isinstance(data, dict):
        raise CheckConfigError(f"{acceptance_dir(story_code)}/{ACCEPTANCE_FILE}: ожидается объект")
    raw_checks = data.get("checks") or []
    # разбор полей — общим загрузчиком декларации (виды проверок, области, лимиты)
    with tempfile.TemporaryDirectory() as tmp:
        decl = Path(tmp) / ".harness"
        decl.mkdir()
        (decl / "checks.json").write_text(
            json.dumps({"checks": raw_checks}, ensure_ascii=False), encoding="utf-8"
        )
        defs = load_checks(Path(tmp), allow_comparison=True)  # сверка с макетом — только здесь
    raw_by_id = {str(r.get("id") or "").strip()[:32]: r for r in raw_checks if isinstance(r, dict)}
    checks: list[CheckDef] = []
    criteria: dict[str, str] = {}
    tasks: dict[str, tuple[str, ...]] = {}
    for d in defs:
        raw = raw_by_id.get(d.id, {})
        acc_id = (ACC_ID_PREFIX + d.id)[:32]
        scope = d.scope if d.scope in ("story", "visual", "e2e") else "acceptance"
        checks.append(replace(d, id=acc_id, title=f"Приёмка: {d.title}"[:200], scope=scope))
        if str(raw.get("criterion") or "").strip():
            criteria[acc_id] = str(raw["criterion"]).strip()[:200]
        raw_tasks = raw.get("tasks")
        if isinstance(raw_tasks, list):
            tasks[acc_id] = tuple(str(c).strip().upper() for c in raw_tasks if str(c).strip())
    manual = [
        ManualCriterion(str(m.get("criterion") or "").strip(), str(m.get("reason") or "").strip())
        for m in (data.get("manual") or [])
        if isinstance(m, dict) and str(m.get("criterion") or "").strip()
    ]
    return StoryAcceptance(story_code, checks, criteria, tasks, manual)


async def read_story_acceptance(
    project_root: str | Path, story_code: str, branch: str
) -> StoryAcceptance | None:
    """Декларация из ветки (обычно ветки истории). None — файла в ветке нет;
    CheckConfigError — файл есть, но не разбирается (неизвестность)."""
    rel = f"{acceptance_dir(story_code)}/{ACCEPTANCE_FILE}"
    rc, out = await _git_bytes(["show", f"{branch}:{rel}"], Path(project_root))
    if rc != 0:
        return None
    return parse_story_acceptance(story_code, out.decode("utf-8", errors="replace"))


def bind_dir(defs: list[CheckDef], story_code: str, target: str) -> list[CheckDef]:
    """{acceptance} и путь .harness/acceptance/<код> в команде → target."""
    literal = re.compile(
        r"(?:\{cwd\}/|\./)?" + re.escape(acceptance_dir(story_code)) + r"(?=/|\s|$|[\"'])"
    )
    out = []
    for d in defs:
        cmd = d.cmd.replace("{acceptance}", target)
        cmd = literal.sub(lambda _m: target, cmd)
        out.append(replace(d, cmd=cmd))
    return out


async def load_story_acceptance_checks(
    project_root: str | Path, story_code: str, story_branch: str
) -> list[CheckDef]:
    """Проверки приёмки истории для исполнения в копии ветки истории (пакет
    приёмки, предварительное слияние): каталог — {cwd}/.harness/acceptance/<код>.
    Для веток детей — prepare_child_run (выгрузка из ветки истории)."""
    spec = await read_story_acceptance(project_root, story_code, story_branch)
    if spec is None:
        return []
    return bind_dir(spec.checks, story_code, "{cwd}/" + acceptance_dir(story_code))


def checks_for_child(spec: StoryAcceptance, child_code: str, description: str) -> list[CheckDef]:
    """Проверки критериев ребёнка: по полю tasks или по ссылке «AC истории N»
    (или тексту критерия) в постановке ребёнка. Область story — не для детей."""
    text = (description or "").casefold()
    numbers = {m.group(1) for m in _STORY_AC.finditer(description or "")}
    chosen = []
    for d in spec.checks:
        if d.scope == "story":
            continue
        codes = spec.tasks.get(d.id)
        if codes and child_code.upper() in codes:
            chosen.append(d)
            continue
        crit = spec.criteria.get(d.id)
        if not crit:
            continue
        m = _STORY_AC.fullmatch(crit.strip())
        if (m and m.group(1) in numbers) or (not m and crit.casefold() in text):
            chosen.append(d)
    return chosen


async def export_dir(
    project_root: str | Path, story_code: str, branch: str, cwd: Path
) -> Path | None:
    """Выгружает каталог проверок из ветки в <cwd>/.harness/acceptance-exec/<код>
    (внутри копии — работает разрешение node_modules проекта). Каталог
    пересоздаётся на каждый прогон: правки агента в нём не переживают выгрузку.
    None — в ветке каталога нет или git недоступен."""
    prefix = acceptance_dir(story_code)
    rc, data = await _git_bytes(
        ["archive", "--format=tar", branch, "--", prefix], Path(project_root)
    )
    if rc != 0 or not data:
        return None
    dest = Path(cwd) / EXEC_ROOT / story_code
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        for member in tar.getmembers():
            name = PurePosixPath(member.name)
            try:
                rel = name.relative_to(prefix)
            except ValueError:
                continue
            if rel.is_absolute() or ".." in rel.parts or not rel.parts:
                continue
            target = dest.joinpath(*rel.parts)
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                if src is not None:
                    target.write_bytes(src.read())
                    if member.mode & 0o111:
                        target.chmod(0o755)
    return dest


_CRIT_HEAD = re.compile(r"^\s*(?:#{1,6}\s*|\*\*)?[^\n]*критерии\s+приёмки", re.IGNORECASE)
_ANY_HEAD = re.compile(r"^\s*(?:#{1,6}\s+\S|\*\*[^*]+\*\*\s*$)")
_NUMBERED = re.compile(r"^\s*(?:AC[-\s]*)?(\d+)[.)]\s+\S")


def story_criteria_numbers(description: str) -> list[str]:
    """Номера пунктов раздела «Критерии приёмки» постановки истории."""
    numbers: list[str] = []
    inside = False
    for line in (description or "").splitlines():
        if _CRIT_HEAD.match(line):
            inside = True
            continue
        if inside and _ANY_HEAD.match(line):
            break
        m = _NUMBERED.match(line) if inside else None
        if m and m.group(1) not in numbers:
            numbers.append(m.group(1))
    return numbers


def coverage_gaps(story_description: str, spec: StoryAcceptance | None) -> list[str]:
    """Критерии истории без проверки и без «ручной (ПСИ)» с обоснованием (AC-4.2.4.4)."""
    covered: set[str] = set()
    gaps: list[str] = []
    if spec is not None:
        for crit in spec.criteria.values():
            covered |= set(_STORY_AC.findall(crit))
        for m in spec.manual:
            nums = _STORY_AC.findall(m.criterion)
            if not m.reason:
                gaps.append(f"«{m.criterion}» помечен ручным без обоснования")
            else:
                covered |= set(nums)
    for n in story_criteria_numbers(story_description):
        if n not in covered:
            gaps.append(f"AC истории {n}: нет проверки и нет пометки «ручной (ПСИ)»")
    return gaps

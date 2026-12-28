"""Защита ветки истории от удаления сданной работы соседних задач (СТ FNR-22
4.1.2). Инцидент AH-384 (26.12.2026): задача основы подтянула ветку истории,
своим коммитом удалила 2746 строк сданного редизайна настроек соседней задачи,
и вливание прошло чисто — git видит в этом обычную правку, а не конфликт.

Перед вливанием результат слияния предсказывается без касания рабочих копий
(merge-tree), удаляемые строки и файлы сверяются с авторством на вершине
ветки истории (blame с учётом переносов). Строки, внесённые коммитами уже
влитых соседей той же истории, — их сданная работа.
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
from dataclasses import dataclass, field
from pathlib import Path

from infrastructure.git.protected_paths import (
    DEFAULT_PROTECTED,
    check_protected_deletions,
    parse_patterns,
)
from infrastructure.git.worktree import _GIT_FLAGS, _GIT_TIMEOUT, GitError, MergeConflict

# служебные и генерируемые файлы: их «удаление» — шум перегенерации, а не потеря работы
_LOCK_NAMES = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "uv.lock",
        "Cargo.lock",
        "Gemfile.lock",
        "composer.lock",
        "go.sum",
        "tsconfig.tsbuildinfo",
    }
)
_DEFAULT_EXCLUDE = (
    "*.min.js",
    "*.min.css",
    "*.map",
    "*.snap",
    "*/__snapshots__/*",
    "dist/*",
    "*/dist/*",
    "build/*",
    "*/build/*",
    ".harness/*",
)
_TASK_IN_SUBJECT = re.compile(r"task/([A-Za-z][A-Za-z0-9_]*-\d+)")
# строка постановки «Заменяет работу: AH-385, AH-387» — задуманная переделка
# влитой работы соседей (редизайн поверх неудачной попытки); пишет человек или
# планировщик, агенты постановку не меняют
_SUPERSEDES = re.compile(r"^[ \t>*_-]*Заменяет (?:сданную )?работу[*_]*:[*_ \t]*(.+)$", re.M)
_CODE = re.compile(r"\b([A-Za-z][A-Za-z0-9_]*-\d+)\b")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,\d+)? @@")
_BLAME_HEAD = re.compile(r"^([0-9a-f]{40}) \d+ \d+")
_MERGE_SCAN_LIMIT = 2000


@dataclass(frozen=True)
class MergeGuardConfig:
    """max_sibling_lines — порог строк соседа (больше — нарушение); удалённый
    файл, добавленный соседом, — нарушение всегда. sibling_codes — коды детей
    той же истории из базы (None — по имени ветки истории в сообщении слияния)."""

    enabled: bool = True
    max_sibling_lines: int = 10
    extra_exclude: tuple[str, ...] = ()
    sibling_codes: frozenset[str] | None = None
    # СТ FNR-22 4.6.6: защищённые пути (merge.protected_paths) и задуманные
    # удаления из строк постановки «Удаляет: <путь>»
    protected_paths: tuple[str, ...] = DEFAULT_PROTECTED
    allowed_deletions: tuple[str, ...] = ()
    # FNR-22 4.2.4: пути, которые вливаемая задача менять не может (каталог
    # приёмки своей истории); frozen_same_as — ссылка (база у задачи догона),
    # совпадение с которой правкой не считается
    frozen_paths: tuple[str, ...] = ()
    frozen_same_as: str | None = None
    # FNR-22 4.6.1: задача догона — удаление защищённого файла, которого нет и
    # в базе (ссылка), пришло из базы и нарушением не считается
    base_deletions_ref: str | None = None

    @classmethod
    def from_settings(
        cls,
        max_lines: str | None,
        exclude: str | None,
        sibling_codes=None,
        protected: str | None = None,
        allowed: tuple[str, ...] = (),
    ) -> MergeGuardConfig:
        raw = str(max_lines or "").strip().lower()
        enabled = raw not in ("off", "false", "no")
        try:
            limit = max(0, int(raw)) if enabled else 10
        except ValueError:
            limit = 10
        extra = tuple(p.strip() for p in re.split(r"[,\n]", exclude or "") if p.strip())
        codes = frozenset(c.upper() for c in sibling_codes) if sibling_codes is not None else None
        return cls(enabled, limit, extra, codes, parse_patterns(protected), tuple(allowed))


@dataclass
class SiblingFileLoss:
    sibling: str
    path: str
    lines: int = 0
    file_deleted: bool = False
    sample: list[str] = field(default_factory=list)


class SiblingWorkLoss(MergeConflict):
    """Вливание удаляет сданную работу соседа: повтор бессмыслен — решать
    разработчику задачи (наследник MergeConflict: все точки вливания уже
    возвращают задачу в работу)."""

    def __init__(self, message: str, violations: list[SiblingFileLoss]) -> None:
        super().__init__(message, sorted({v.path for v in violations}))
        self.violations = violations


async def _git_rc(args: list[str], cwd: Path) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *_GIT_FLAGS,
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=_GIT_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise GitError(f"git {' '.join(args[:2])}: таймаут {_GIT_TIMEOUT} с") from None
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


async def _git_ok(args: list[str], cwd: Path) -> str:
    rc, out, err = await _git_rc(args, cwd)
    if rc != 0:
        raise GitError(f"git {' '.join(args[:2])} failed", err)
    return out


def _excluded(path: str, patterns: tuple[str, ...], keep: tuple[str, ...]) -> bool:
    if Path(path).name in _LOCK_NAMES:
        return True
    if any(path == k or path.startswith(k + "/") for k in keep):
        return True
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


async def _sibling_merges(
    root: Path, target: str, own_code: str, cfg: MergeGuardConfig
) -> list[tuple[str, str, str, str]]:
    """(код соседа, merge-коммит, первый родитель, второй родитель) — слияния
    веток задач в ветку истории по её первой линии родителей."""
    out = await _git_ok(
        [
            "log",
            "--first-parent",
            "--merges",
            f"--max-count={_MERGE_SCAN_LIMIT}",
            "--format=%H%x00%P%x00%s",
            target,
        ],
        root,
    )
    found: list[tuple[str, str, str, str]] = []
    for line in out.splitlines():
        parts = line.split("\x00")
        if len(parts) != 3:
            continue
        sha, parents, subject = parts
        plist = parents.split()
        match = _TASK_IN_SUBJECT.search(subject)
        if len(plist) < 2 or not match:
            continue
        code = match.group(1).upper()
        if code == own_code.upper():
            continue
        if cfg.sibling_codes is not None:
            if code not in cfg.sibling_codes:
                continue
        elif target not in subject:
            continue  # старые слияния задач прямо в main до политики веток — не соседи
        found.append((code, sha, plist[0], plist[1]))
    return found


async def _predict_tree(root: Path, target: str, branch: str) -> str | None:
    """Дерево результата слияния; None — слияние даст конфликт (его ловит само
    вливание). Иная ошибка — неизвестность: вливание откладывается."""
    rc, out, err = await _git_rc(["merge-tree", "--write-tree", target, branch], root)
    if rc == 1:
        return None
    if rc != 0 or not out.strip():
        raise GitError(
            "Вливание отложено: не удалось предсказать результат слияния для проверки "
            "сданной работы соседних задач (нужен git 2.38+)",
            err,
        )
    return out.splitlines()[0].strip()


def _parse_name_status(raw: str) -> tuple[list[str], list[tuple[str, str]]]:
    """(удалённые файлы, пары «старый → новый путь» изменённых) из -z вывода.
    Переименование держит оба пути: diff по одному старому пути показал бы
    файл удалённым целиком — ложное нарушение на обычном переносе."""
    tokens = raw.split("\x00")
    deleted: list[str] = []
    changed: list[tuple[str, str]] = []
    i = 0
    while i + 1 < len(tokens) and tokens[i]:
        status = tokens[i]
        if status[0] in "RC" and i + 2 < len(tokens):
            changed.append((tokens[i + 1], tokens[i + 2]))
            i += 3
            continue
        path = tokens[i + 1]
        if status[0] == "D":
            deleted.append(path)
        elif status[0] == "M":
            changed.append((path, path))
        i += 2
    return deleted, changed


def _deleted_ranges(diff: str) -> dict[str, list[tuple[int, int]]]:
    """Старый путь → диапазоны удалённых строк (начало, число) из --unified=0."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    current: str | None = None
    for line in diff.splitlines():
        if line.startswith("--- "):
            name = line[4:].strip().strip('"')
            current = name[2:] if name.startswith("a/") else None
            continue
        match = _HUNK.match(line)
        if match and current:
            start, count = int(match.group(1)), int(match.group(2) or "1")
            if count > 0:
                ranges.setdefault(current, []).append((start, count))
    return ranges


async def _blame(root: Path, target: str, path: str, ranges) -> list[tuple[str, str]]:
    """(коммит, текст строки) для строк файла на вершине ветки истории."""
    args = ["blame", "-M", "-C", "--line-porcelain"]
    for start, count in ranges or ():
        args += ["-L", f"{start},+{count}"]
    rc, out, _err = await _git_rc([*args, target, "--", path], root)
    if rc != 0:
        return []  # двоичный файл или путь вне истории — построчного авторства нет
    result: list[tuple[str, str]] = []
    sha = ""
    for line in out.splitlines():
        head = _BLAME_HEAD.match(line)
        if head:
            sha = head.group(1)
        elif line.startswith("\t") and sha:
            result.append((sha, line[1:]))
    return result


async def find_sibling_work_loss(
    root: Path,
    branch: str,
    target: str,
    cfg: MergeGuardConfig,
    keep_paths: list[str] | None = None,
) -> list[SiblingFileLoss]:
    """Нарушения (по соседу и файлу) — пусто, если сданная работа не страдает."""
    if not cfg.enabled:
        return []
    own = branch.removeprefix("task/")
    siblings = await _sibling_merges(root, target, own, cfg)
    if not siblings:
        return []
    tree = await _predict_tree(root, target, branch)
    if tree is None:
        return []
    patterns = _DEFAULT_EXCLUDE + cfg.extra_exclude
    keep = tuple(p.rstrip("/") for p in (keep_paths or []) if p)

    owner: dict[str, str] = {}
    touched: set[str] = set()
    for code, merge, p1, p2 in siblings:
        for sha in (await _git_ok(["rev-list", p2, f"^{p1}"], root)).split():
            owner.setdefault(sha, code)
        names = await _git_ok(["diff", "--name-only", "-z", p1, merge], root)
        touched.update(n for n in names.split("\x00") if n)

    raw = await _git_ok(["diff", "-M", "--name-status", "-z", target, tree], root)
    deleted, changed = _parse_name_status(raw)
    losses: dict[tuple[str, str], SiblingFileLoss] = {}

    def _note(code: str, path: str) -> SiblingFileLoss:
        return losses.setdefault((code, path), SiblingFileLoss(code, path))

    for path in deleted:
        if _excluded(path, patterns, keep):
            continue
        added = await _git_ok(
            ["log", "--diff-filter=A", "--format=%H", "-1", target, "--", path], root
        )
        adder = owner.get(added.strip())
        if adder:
            _note(adder, path).file_deleted = True
        if path in touched or adder:
            for sha, text in await _blame(root, target, path, None):
                if sha in owner:
                    loss = _note(owner[sha], path)
                    loss.lines += 1
                    if len(loss.sample) < 3 and text.strip():
                        loss.sample.append(text.strip()[:100])

    pairs = [(o, n) for o, n in changed if o in touched and not _excluded(o, patterns, keep)]
    candidates = sorted({p for pair in pairs for p in pair})
    if candidates:
        diff = await _git_ok(
            [
                "diff",
                "-M",
                "--unified=0",
                "--no-color",
                "--no-ext-diff",
                "--src-prefix=a/",
                "--dst-prefix=b/",
                target,
                tree,
                "--",
                *candidates,
            ],
            root,
        )
        for path, ranges in _deleted_ranges(diff).items():
            for sha, text in await _blame(root, target, path, ranges):
                if sha in owner:
                    loss = _note(owner[sha], path)
                    loss.lines += 1
                    if len(loss.sample) < 3 and text.strip():
                        loss.sample.append(text.strip()[:100])

    per_sibling: dict[str, int] = {}
    deleted_by: set[str] = set()
    for loss in losses.values():
        per_sibling[loss.sibling] = per_sibling.get(loss.sibling, 0) + loss.lines
        if loss.file_deleted:
            deleted_by.add(loss.sibling)
    guilty = {c for c, n in per_sibling.items() if n > cfg.max_sibling_lines} | deleted_by
    return sorted(
        (v for v in losses.values() if v.sibling in guilty), key=lambda v: (v.sibling, v.path)
    )


def superseded_siblings(*texts: str | None) -> frozenset[str]:
    """Коды соседей из строк постановки «Заменяет работу: <код>[, <код>]»."""
    found: set[str] = set()
    for text in texts:
        for match in _SUPERSEDES.finditer(text or ""):
            found |= {c.upper() for c in _CODE.findall(match.group(1))}
    return frozenset(found)


def loss_summary(violations: list[SiblingFileLoss]) -> str:
    """«AH-389: 14 файлов, 2310 строк» — для причины отказа и хроники."""
    by: dict[str, list[SiblingFileLoss]] = {}
    for v in violations:
        by.setdefault(v.sibling, []).append(v)
    return "; ".join(
        f"{code}: файлов {len(items)}, строк {sum(i.lines for i in items)}"
        + (
            f", удалено файлов {sum(i.file_deleted for i in items)}"
            if any(i.file_deleted for i in items)
            else ""
        )
        for code, items in sorted(by.items())
    )


def loss_listing(violations: list[SiblingFileLoss], limit: int = 30) -> str:
    """Перечень «сосед → файл → строк → первые строки» (СТ 4.1.2.2 п. 6)."""
    rows = []
    for v in violations[:limit]:
        what = "удалён файл, " if v.file_deleted else ""
        sample = "; ".join(f"«{s}»" for s in v.sample[:2])
        rows.append(
            f"- {v.sibling} → {v.path} → {what}строк соседа: {v.lines}"
            + (f" → {sample}" if sample else "")
        )
    if len(violations) > limit:
        rows.append(f"- … и ещё {len(violations) - limit} файлов")
    return "\n".join(rows)


async def check_sibling_work_loss(
    root: Path,
    branch: str,
    target: str,
    cfg: MergeGuardConfig | None,
    keep_paths: list[str] | None = None,
) -> None:
    """Шаг вливания: удаление защищённых файлов → ProtectedPathDeletion (4.6.6);
    нарушение → SiblingWorkLoss; предсказание не удалось → GitError."""
    cfg = cfg or MergeGuardConfig()
    await check_protected_deletions(
        root, branch, target, cfg.protected_paths, cfg.allowed_deletions, cfg.base_deletions_ref
    )
    violations = await find_sibling_work_loss(root, branch, target, cfg, keep_paths)
    if violations:
        raise SiblingWorkLoss(
            f"Вливание остановлено: {branch} удаляет сданную работу соседних задач истории "
            f"({loss_summary(violations)})",
            violations,
        )

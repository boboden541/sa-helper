"""Результат проверки списком случаев (решение владельца 30.12): что проверяли,
прошёл ли, ожидали, получили, доказательство.

Команда проверки получает HARNESS_REPORT_DIR (папка отчёта этого запуска в
.harness/reports/<задача>/<проверка>/<время>/) и HARNESS_CASES (там же cases.json).
Случаи берутся из cases.json (свой формат) или из JUnit XML в папке отчёта —
его умеют pytest --junitxml, vitest и playwright (репортёр junit), ruff
--output-format junit. Полный вывод команды сохраняется в log.txt.

Код выхода остаётся истиной: случаи — подача результата, а не вердикт. Код 0
при проваленном случае — неизвестность (команда и её отчёт противоречат друг другу).
Доказательства — только файлы внутри папки отчёта, без перехода по символьным ссылкам.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path

REPORTS_DIR = ".harness/reports"
KEEP_RUNS = 5
CASES_FILE = "cases.json"
LOG_FILE = "log.txt"
MAX_CASES = 200
FIELD_CAP = 2000
TITLE_CAP = 300
MAX_EVIDENCE = 5
MAX_XML_FILES = 20
MAX_FILE_BYTES = 20_000_000
LOG_CAP = 2_000_000
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg")
TEXT_SUFFIXES = (".txt", ".json", ".md")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_EXPECTED = re.compile(r"^\s*(?:expected|ожидалось|ожидали)\b[^:\n]*:\s*(.+)$", re.I | re.M)
_ACTUAL = re.compile(r"^\s*(?:received|actual|получено|получили)\b[^:\n]*:\s*(.+)$", re.I | re.M)
_ATTACHMENT = re.compile(r"\[\[ATTACHMENT\|([^\]\n]+)\]\]")
_SAFE_PART = re.compile(r"[^A-Za-z0-9._-]")


def _part(name: str) -> str:
    """Компонент пути из кода задачи или id проверки — без выхода из каталога."""
    clean = _SAFE_PART.sub("_", name)[:64].strip(".")
    return clean or "_"


def run_dir(project_root: str | Path, task_code: str, check_id: str) -> Path:
    """Свежая папка отчёта запуска; старые запуски сверх KEEP_RUNS удаляются."""
    base = Path(project_root) / REPORTS_DIR / _part(task_code) / _part(check_id)
    base.mkdir(parents=True, exist_ok=True)
    runs = sorted(d for d in base.iterdir() if d.is_dir() and not d.is_symlink())
    for old in runs[: max(0, len(runs) - KEEP_RUNS + 1)]:
        shutil.rmtree(old, ignore_errors=True)
    stamp = time.strftime("%Y%m%dT%H%M%S")
    run = base / stamp
    n = 1
    while run.exists():
        n += 1
        run = base / f"{stamp}-{n}"
    run.mkdir(parents=True)
    return run


def collect(run: Path, project_root: str | Path, text: str, returncode: int):
    """После команды: log.txt и случаи. Возвращает (artifacts, неизвестность или None)."""
    root = Path(project_root).resolve()
    art: dict = {}
    log = run / LOG_FILE
    try:
        log.write_text(text[-LOG_CAP:], encoding="utf-8")
        art["log"] = str(log.resolve().relative_to(root))
    except (OSError, ValueError):
        pass
    found = read_cases(run, root)
    if found is None:
        return art, None
    cases, total, failed = found
    art.update(kind="cases", cases=cases, total=total, failed=failed)
    if returncode == 0 and failed:
        return art, (
            f"Команда проверки завершилась успешно, но {failed} из {total} её случаев "
            "не прошли — результат противоречив; проверьте саму проверку"
        )
    return art, None


def read_cases(run: Path, root: Path) -> tuple[list[dict], int, int] | None:
    """Случаи из cases.json или JUnit XML папки отчёта; None — команда их не писала."""
    run = run.resolve()
    native = run / CASES_FILE
    if native.is_file() and not native.is_symlink():
        raw = _load_json(native)
        items = raw.get("cases") if isinstance(raw, dict) else raw
        if not isinstance(items, list):
            return None
        parsed = [c for i, x in enumerate(items) if (c := _native_case(x, i, run, root))]
        return _capped(parsed)
    parsed = []
    for path in _xml_files(run):
        parsed += junit_cases(path, run, root)
    return _capped(parsed) if parsed else None


def junit_cases(path: Path, run: Path, root: Path) -> list[dict]:
    """Случаи JUnit XML: testcase → случай; failure/error — провал, skipped — пропуск."""
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return []
        data = path.read_bytes()
    except OSError:
        return []
    low = data.lower()
    if b"<!doctype" in low or b"<!entity" in low:
        return []  # внешние сущности и «бомбы» — не разбираем вовсе
    try:
        tree = ET.fromstring(data)
    except ET.ParseError:
        return []
    out = []
    for tc in tree.iter("testcase"):
        name, cls = tc.get("name") or "", tc.get("classname") or ""
        title = f"{cls} › {name}" if cls and name and cls not in name else name or cls
        bad = tc.find("failure")
        if bad is None:
            bad = tc.find("error")
        expected = actual = ""
        if bad is not None:
            passed: bool | None = False
            expected, actual = split_expected(f"{bad.get('message') or ''}\n{bad.text or ''}")
        else:
            passed = None if tc.find("skipped") is not None else True
        logs = "".join(x.text or "" for x in tc.iter() if x.tag in ("system-out", "system-err"))
        evidence = []
        for m in _ATTACHMENT.finditer(logs):
            item = _file_evidence("image", m.group(1).strip(), path.parent, run, root)
            if item:
                evidence.append(item)
        out.append(_case(title, passed, expected, actual, evidence))
    return out


def split_expected(text: str) -> tuple[str, str]:
    """«Expected/Received», «Ожидалось/Получено» — по полям; иначе всё — в «получили»."""
    clean = _ANSI.sub("", text).strip()
    exp, act = _EXPECTED.search(clean), _ACTUAL.search(clean)
    if exp and act:
        return exp.group(1).strip(), act.group(1).strip()
    return "", clean


def _xml_files(run: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, _dirs, files in os.walk(run):  # followlinks=False: каталоги-ссылки не обходим
        for name in sorted(files):
            p = Path(dirpath) / name
            if p.suffix.lower() == ".xml" and not p.is_symlink():
                found.append(p)
                if len(found) >= MAX_XML_FILES:
                    return found
    return found


def _load_json(path: Path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _native_case(x, i: int, run: Path, root: Path) -> dict | None:
    if not isinstance(x, dict):
        return None
    passed = x.get("passed") if isinstance(x.get("passed"), bool) else None
    evidence = []
    raw_ev = x.get("evidence") if isinstance(x.get("evidence"), list) else []
    for e in raw_ev[: MAX_EVIDENCE * 2]:
        if not isinstance(e, dict):
            continue
        kind = "image" if e.get("kind") == "image" else "text"
        if isinstance(e.get("path"), str):
            item = _file_evidence(kind, e["path"], run, run, root)
        elif kind == "text" and e.get("text") is not None:
            item = {"kind": "text", "text": _clip(_text(e["text"]))}
        else:
            item = None
        if item:
            evidence.append(item)
    title = _text(x.get("title")) or f"Случай {i + 1}"
    return _case(title, passed, _text(x.get("expected")), _text(x.get("actual")), evidence)


def _file_evidence(kind: str, rel: str, base: Path, run: Path, root: Path) -> dict | None:
    """Файл-доказательство: только внутри папки отчёта, не символьная ссылка."""
    allowed = IMAGE_SUFFIXES if kind == "image" else TEXT_SUFFIXES
    p = Path(rel)
    cand = p if p.is_absolute() else base / p
    if cand.suffix.lower() not in allowed or cand.is_symlink():
        return None
    try:
        full = cand.resolve()
    except OSError:
        return None
    if not full.is_relative_to(run) or not full.is_file():
        return None
    return {"kind": kind, "path": str(full.relative_to(root))}


def _case(title: str, passed, expected: str, actual: str, evidence: list) -> dict:
    return {
        "title": _clip(title, TITLE_CAP) or "Без названия",
        "passed": passed,
        "expected": _clip(expected),
        "actual": _clip(actual),
        "evidence": evidence[:MAX_EVIDENCE],
    }


def _capped(parsed: list[dict]) -> tuple[list[dict], int, int]:
    failed = [c for c in parsed if c["passed"] is False]
    rest = [c for c in parsed if c["passed"] is not False]
    return (failed + rest)[:MAX_CASES], len(parsed), len(failed)


def _text(v) -> str:
    if v is None:
        return ""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def _clip(s: str, cap: int = FIELD_CAP) -> str:
    s = _ANSI.sub("", s or "").strip()
    return s if len(s) <= cap else s[: cap - 1] + "…"

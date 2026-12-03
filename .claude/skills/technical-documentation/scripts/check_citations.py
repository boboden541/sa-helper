#!/usr/bin/env python3
"""Механическая проверка ссылок «файл:строка» в документации (_standalone_).

Принцип sa-helper — «каждый факт прослеживается до строки кода» — до сих пор
проверял только LLM в /validate-doc. Этот скрипт проверяет ссылки программой:
файл существует, строка в диапазоне, цитата (в кавычках после ссылки) есть в коде.
Идея — evidence-модель craft-anything: битая ссылка = mismatch, а не «наверное ок».

Использование (из корня репозитория-источника или с --root):
    python3 skills/technical-documentation/scripts/check_citations.py <документ.md> [--root ПУТЬ]
Выход: 0 — все ссылки сошлись; 1 — есть битые ссылки; 2 — ошибка использования.
Дополнительно считает маркеры [NEEDS_INVESTIGATION] — при наличии документ
не может получить ✅ (он не полон)."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

MAX_FILE_BYTES = 2_000_000
QUOTE_WINDOW = 3

# путь:строка[-строка] — путь без пробелов, строка — число; в конце может быть
# «#L12» (URL-вид) — отбрасывается. Не путать с временем (12:30) — путь обязан
# содержать "/" или "." (файл с расширением), иначе это не ссылка на файл.
REF_RE = re.compile(
    r"`?(?P<path>[\w./@\-\\]+(?:/[\w.@\-]+)+|[\w\-]+\.[A-Za-z]{1,12}(?:/[\w.@\-]+)*)"
    r":(?P<line>\d{1,6})(?:\s*[-–]\s*(?P<end>\d{1,6}))?`?"
    r"(?:\s*[«\"“(](?P<quote>[^»\"”)]{3,200})[»\"”)])?"
)
NEEDS_RE = re.compile(r"\[NEEDS_INVESTIGATION\]")
URL_RE = re.compile(r"https?://\S+")
# служебные пути, которые не надо проверять (URL, env, порты)
SKIP_PREFIXES = ("http://", "https://", "localhost", "127.0.0.1", "0.0.0.0")


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def read_lines(path: Path) -> list[str] | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace").splitlines()


def check_ref(ref: re.Match, root: Path, doc_dir: Path) -> tuple[bool, str]:
    path_text = ref.group("path").strip("`")
    line = int(ref.group("line"))
    end = int(ref.group("end")) if ref.group("end") else None
    quote = ref.group("quote")
    if path_text.startswith(SKIP_PREFIXES):
        return True, ""
    candidates = [root / path_text, doc_dir / path_text]
    if path_text.startswith(("\\", "/")):
        candidates = [Path(path_text)]
    target = next((c for c in candidates if c.is_file()), None)
    if target is None:
        return False, f"файл не найден: {path_text}"
    lines = read_lines(target)
    if lines is None:
        return False, f"файл не читается (бинарный/большой): {path_text}"
    if line > len(lines) or (end is not None and end > len(lines)):
        return False, f"строка {end or line} вне файла (всего {len(lines)}): {path_text}"
    if quote:
        lo, hi = max(1, line - QUOTE_WINDOW), min(len(lines), (end or line) + QUOTE_WINDOW)
        if _norm(quote) not in _norm(" ".join(lines[lo - 1 : hi])):
            return False, f"цитата не найдена в строках {lo}–{hi}: {path_text}:{line}"
    return True, ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Проверка ссылок файл:строка в документе")
    parser.add_argument("doc", help="путь к документу (.md)")
    parser.add_argument("--root", help="корень репозитория-источника (по умолчанию — cwd)")
    parser.add_argument("--max-refs", type=int, default=5000, help="лимит ссылок для проверки")
    args = parser.parse_args(argv)
    doc = Path(args.doc)
    if not doc.is_file():
        print(f"Документ не найден: {doc}", file=sys.stderr)
        return 2
    root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
    text = doc.read_text(encoding="utf-8", errors="replace")
    total = broken = 0
    rows: list[tuple[str, bool, str]] = []
    for n, line_text in enumerate(text.splitlines(), 1):
        for ref in REF_RE.finditer(URL_RE.sub(" ", line_text)):
            if total >= args.max_refs:
                break
            total += 1
            ok, detail = check_ref(ref, root, doc.parent)
            if not ok:
                broken += 1
            rows.append((f"{doc.name}:{n}", ok, detail or f"{ref.group('path')}:{ref.group('line')}"))
    needs = len(NEEDS_RE.findall(text))
    print(f"Документ: {doc}  (корень: {root})")
    print(f"Ссылок файл:строка: {total}; битых: {broken}; [NEEDS_INVESTIGATION]: {needs}")
    for where, ok, detail in rows:
        if not ok:
            print(f"  ❌ {where}: {detail}")
    if needs:
        print("  ⚠ документ содержит [NEEDS_INVESTIGATION] — он не полон: ✅ нельзя, максимум 🟡")
    if broken:
        print("Вердикт: 🔴 (битые ссылки — Hard Gate «Lineage»)")
        return 1
    print("Вердикт по ссылкам: 🟢")
    return 0


if __name__ == "__main__":
    sys.exit(main())

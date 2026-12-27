"""Файловый слой вложений (СТ FNR-22 4.3.1 пп.3–5, 9): маска, отпечаток,
копия-версия в хранилище, читаемость, текстовые представления, сверка копии.

Версия — каталог `<корень проекта>/.harness/attachments/<код>/<имя>/v<N>/`;
рядом лежит `v<N>.manifest.json`: исходные файлы (размер, mtime, sha256),
производные представления и отпечатки самой копии. Манифест служит кэшем
отпечатка источника (неизменённые по размеру и mtime файлы не перечитываются)
и эталоном для сверки копии с тем, что записал конвейер."""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import shutil
import stat as stat_mod
import uuid
from dataclasses import dataclass, field
from pathlib import Path

STORE_DIR = ".harness/attachments"
DEFAULT_EXCLUDE_DIRS = ("shots", "experiment", "node_modules", ".git")
# материалом не бывают никогда — даже при явной маске
ALWAYS_EXCLUDE_DIRS = (".git", "node_modules")
SF_DATALESS = 0x40000000  # macOS: облачный файл без локального содержимого
_PROBE_BYTES = 4096

TEXT_EXT = frozenset(
    "txt md markdown rst adoc py js mjs cjs ts tsx jsx html htm css scss sass less json "
    "jsonl csv tsv yaml yml sql xml svg toml ini cfg conf sh bash zsh go rs java kt rb php "
    "c h cpp hpp cs swift vue log puml plantuml graphql proto".split()
)
FULL_EXT = frozenset({"pdf", "docx", "xlsx"})
PARTIAL_EXT = frozenset({"png", "jpg", "jpeg", "gif", "webp"})


class AttachmentError(Exception):
    """Отказ с причиной для человека (тексты — из СТ 4.3.1 п.2)."""

    def __init__(self, message: str, tech: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.tech = tech


def glob_regex(pattern: str) -> re.Pattern:
    """Шаблон путей с ** (любая глубина), * и ? (в пределах сегмента)."""
    out, i = [], 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("^" + "".join(out) + "$")


def parse_mask(raw: str | list | None) -> list[str] | None:
    if raw is None or raw == "":
        return None
    items = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(items, list):
        return None
    mask = [str(x).strip().lstrip("./") for x in items if str(x).strip()]
    return mask or None


def _excluded_dir(rel: str, dirs: tuple[str, ...]) -> bool:
    return any(part in dirs for part in rel.split("/")[:-1])


def in_mask(rel: str, mask: list[str] | None) -> bool:
    if _excluded_dir(rel, ALWAYS_EXCLUDE_DIRS):
        return False
    if mask is None:
        return not _excluded_dir(rel, DEFAULT_EXCLUDE_DIRS)
    return any(glob_regex(p).match(rel) for p in mask)


def _icloud_name(name: str) -> str | None:
    """`.отчёт.pdf.icloud` — заглушка облачного файла без содержимого."""
    if name.startswith(".") and name.endswith(".icloud") and len(name) > len(".x.icloud"):
        return name[1 : -len(".icloud")]
    return None


def _within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def regular_target(path: Path, root: Path) -> Path | None:
    """Обычный файл источника: FIFO, сокеты и устройства вешают чтение и не
    материал; ссылка берётся, только если её цель — обычный файл внутри
    источника (ссылка на /dev/zero или ~/.ssh не копируется)."""
    try:
        st = os.lstat(path)
        if stat_mod.S_ISLNK(st.st_mode):
            real = path.resolve(strict=True)
            if not _within(real, root):
                return None
            st = os.stat(real)
            path = real
    except (OSError, RuntimeError):
        return None
    return path if stat_mod.S_ISREG(st.st_mode) else None


def list_source(src: Path, mask: list[str] | None) -> list[tuple[str, Path]]:
    """(относительный путь, абсолютный) обычных файлов источника после маски.
    Облачная заглушка внутри маски — отказ «файл в iCloud не скачан»."""
    try:
        root = src.resolve(strict=True)
        st = os.stat(root)
    except (OSError, RuntimeError) as err:
        raise AttachmentError("путь не виден конвейеру — загрузите файл", tech=str(err)) from err
    if stat_mod.S_ISREG(st.st_mode):
        stub = _icloud_name(src.name)
        if stub:
            raise AttachmentError("файл в iCloud не скачан на устройство", tech=str(src))
        return [(src.name, root)]
    if not stat_mod.S_ISDIR(st.st_mode):
        raise AttachmentError(
            "вложением может быть только обычный файл или папка", tech=f"{src}: {st.st_mode:o}"
        )
    found: list[tuple[str, Path]] = []
    for dirpath, dirnames, filenames in os.walk(root):  # по ссылкам на папки не ходит
        base = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if d not in ALWAYS_EXCLUDE_DIRS)
        for name in sorted(filenames):
            rel = (base / name).relative_to(root).as_posix()
            stub = _icloud_name(name)
            if stub:
                real_rel = (base / stub).relative_to(root).as_posix()
                if in_mask(real_rel, mask):
                    raise AttachmentError(
                        "файл в iCloud не скачан на устройство", tech=f"{real_rel} ({src})"
                    )
                continue
            if not in_mask(rel, mask):
                continue
            target = regular_target(base / name, root)
            if target is not None:
                found.append((rel, target))
    return found


def probe_readable(path: Path) -> None:
    """Первые байты читаются; облачная заглушка без содержимого — отказ."""
    try:
        st = path.stat()
    except OSError as err:
        raise AttachmentError("путь не виден конвейеру — загрузите файл", tech=str(err)) from err
    if getattr(st, "st_flags", 0) & SF_DATALESS:
        raise AttachmentError("файл в iCloud не скачан на устройство", tech=str(path))
    try:
        with path.open("rb") as fh:
            head = fh.read(_PROBE_BYTES)
    except OSError as err:
        if err.errno in (errno.EDEADLK, errno.ETIMEDOUT, errno.EIO):
            raise AttachmentError("файл в iCloud не скачан на устройство", tech=str(err)) from err
        raise AttachmentError("путь не виден конвейеру — загрузите файл", tech=str(err)) from err
    if st.st_size > 0 and not head:
        raise AttachmentError("файл в iCloud не скачан на устройство", tech=str(path))


def readability_of(rel: str, path: Path | None = None) -> str:
    ext = rel.rsplit(".", 1)[-1].lower() if "." in rel.rsplit("/", 1)[-1] else ""
    if ext in TEXT_EXT or ext in FULL_EXT:
        return "full"
    if ext in PARTIAL_EXT:
        return "partial"
    if path is not None and not ext:
        try:
            with path.open("rb") as fh:
                head = fh.read(_PROBE_BYTES)
            if b"\0" not in head:
                head.decode("utf-8")
                return "full"
        except (OSError, UnicodeDecodeError):
            pass
    return "none"


def overall_readability(per_file: dict[str, str]) -> str:
    values = set(per_file.values())
    if not values or values == {"full"}:
        return "full"
    if values == {"none"}:
        return "none"
    return "partial"


def readability_counts(per_file: dict[str, str]) -> dict[str, int]:
    counts = {"full": 0, "partial": 0, "none": 0}
    for v in per_file.values():
        counts[v] = counts.get(v, 0) + 1
    return counts


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fingerprint_of(files: dict[str, dict]) -> str:
    h = hashlib.sha256()
    for rel in sorted(files):
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(files[rel]["sha"].encode("ascii"))
        h.update(b"\n")
    return h.hexdigest()


@dataclass
class Scan:
    files: dict[str, dict] = field(default_factory=dict)  # rel -> {size, mtime_ns, sha}
    fingerprint: str = ""
    total_size: int = 0


def scan_source(
    src: Path, mask: list[str] | None, max_bytes: int, cache: dict[str, dict] | None = None
) -> tuple[list[tuple[str, Path]], Scan]:
    """Файлы и отпечаток источника по маске. cache — файлы манифеста прошлой
    версии: файл с тем же размером и mtime не перечитывается."""
    entries = list_source(src, mask)
    return entries, scan_entries(entries, max_bytes, cache)


def scan_entries(
    entries: list[tuple[str, Path]], max_bytes: int, cache: dict[str, dict] | None = None
) -> Scan:
    scan = Scan()
    for rel, path in entries:
        try:
            st = path.stat()
        except OSError as err:
            raise AttachmentError(
                "путь не виден конвейеру — загрузите файл", tech=f"{rel}: {err}"
            ) from err
        scan.total_size += st.st_size
        if scan.total_size > max_bytes:
            raise AttachmentError(
                "превышен размер", tech=f"больше {max_bytes // (1024 * 1024)} МБ после маски"
            )
        prev = (cache or {}).get(rel)
        if prev and prev.get("size") == st.st_size and prev.get("mtime_ns") == st.st_mtime_ns:
            sha = prev["sha"]
        else:
            probe_readable(path)
            sha = _sha(path)
        scan.files[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "sha": sha}
    scan.fingerprint = fingerprint_of(scan.files)
    return scan


def derive_text(version_dir: Path, rel: str) -> list[str]:
    """Текстовые представления: docx → <файл>.md, xlsx → <файл>.<лист>.csv.
    Возвращает относительные пути созданных файлов; сбой — пустой список."""
    ext = rel.rsplit(".", 1)[-1].lower()
    src = version_dir / rel
    try:
        if ext == "docx":
            out = version_dir / f"{rel}.md"
            out.write_text(docx_markdown(src), encoding="utf-8")
            return [f"{rel}.md"]
        if ext == "xlsx":
            return [
                (Path(rel).parent / name).as_posix() if "/" in rel else name
                for name in xlsx_csv(src, version_dir / Path(rel).parent, Path(rel).name)
            ]
    except Exception:  # noqa: BLE001 — битый документ: остаётся без представления
        return []
    return []


def docx_markdown(path: Path) -> str:
    import docx  # python-docx

    doc = docx.Document(str(path))
    lines: list[str] = []
    for block in doc.element.body.iterchildren():
        tag = block.tag.rsplit("}", 1)[-1]
        if tag == "p":
            para = docx.text.paragraph.Paragraph(block, doc)
            text = para.text.strip()
            if not text:
                continue
            style = (para.style.name if para.style is not None else "") or ""
            level = re.match(r"Heading (\d)", style)
            if level:
                lines.append("#" * int(level.group(1)) + " " + text)
            elif style.startswith("List"):
                lines.append("- " + text)
            else:
                lines.append(text)
            lines.append("")
        elif tag == "tbl":
            table = docx.table.Table(block, doc)
            rows = [[c.text.strip().replace("|", "\\|") for c in r.cells] for r in table.rows]
            if rows:
                lines.append("| " + " | ".join(rows[0]) + " |")
                lines.append("|" + "---|" * len(rows[0]))
                lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                lines.append("")
    return "\n".join(lines).strip() + "\n"


def xlsx_csv(path: Path, out_dir: Path, base_name: str) -> list[str]:
    import csv

    import openpyxl

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    names: list[str] = []
    try:
        for ws in wb.worksheets:
            safe = re.sub(r"[^\w.-]+", "_", ws.title).strip("_") or "sheet"
            name = f"{base_name}.{safe}.csv"
            with (out_dir / name).open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                for row in ws.iter_rows(values_only=True):
                    writer.writerow(["" if v is None else v for v in row])
            names.append(name)
    finally:
        wb.close()
    return names


def _stored_stats(version_dir: Path, rels: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for rel in rels:
        st = (version_dir / rel).stat()
        out[rel] = {"size": st.st_size, "mtime_ns": st.st_mtime_ns, "ctime_ns": st.st_ctime_ns}
    return out


def build_version(
    attachment_dir: Path,
    version: int,
    entries: list[tuple[str, Path]],
    scan: Scan,
    folder: bool = False,
) -> dict:
    """Копия-версия: во временный каталог, затем атомарное переименование в
    v<N>; манифест — рядом. Возвращает манифест."""
    attachment_dir.mkdir(parents=True, exist_ok=True)
    final = attachment_dir / f"v{version}"
    tmp = attachment_dir / f".tmp-v{version}-{uuid.uuid4().hex[:8]}"
    tmp.mkdir()
    try:
        for rel, path in entries:
            dest = tmp / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, dest)
        derived: dict[str, dict] = {}
        per_file: dict[str, str] = {}
        for rel in scan.files:
            kind = readability_of(rel, tmp / rel)
            if rel.lower().endswith((".docx", ".xlsx")):
                made = derive_text(tmp, rel)
                if not made:
                    kind = "none"
                for d in made:
                    derived[d] = {"size": (tmp / d).stat().st_size, "sha": _sha(tmp / d)}
            per_file[rel] = kind
        _make_readonly(tmp)
        if final.exists():  # след прерванной попытки той же версии
            _rmtree(final)
        tmp.rename(final)
    except BaseException:
        _rmtree(tmp)
        raise
    manifest = {
        "version": version,
        "folder": folder,
        "fingerprint": scan.fingerprint,
        "files": scan.files,
        "derived": derived,
        "readability": per_file,
        "stored": _stored_stats(final, [*scan.files, *derived]),
    }
    write_manifest(attachment_dir, version, manifest)
    return manifest


def _make_readonly(root: Path) -> None:
    """Копия — только для чтения: случайная запись падает сразу (агенты под root
    это не остановит — защищает охрана путей и сверка отпечатков)."""
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            p = Path(dirpath) / name
            p.chmod(p.stat().st_mode & ~(stat_mod.S_IWUSR | stat_mod.S_IWGRP | stat_mod.S_IWOTH))


def _rmtree(path: Path) -> None:
    def onerror(func, p, _exc):
        try:
            os.chmod(p, stat_mod.S_IWUSR | stat_mod.S_IRUSR | stat_mod.S_IXUSR)
            func(p)
        except OSError:
            pass

    if path.exists():
        shutil.rmtree(path, onerror=onerror)


def remove_tree(path: Path) -> None:
    _rmtree(path)


def manifest_path(attachment_dir: Path, version: int) -> Path:
    return attachment_dir / f"v{version}.manifest.json"


def write_manifest(attachment_dir: Path, version: int, manifest: dict) -> None:
    manifest_path(attachment_dir, version).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def read_manifest(attachment_dir: Path, version: int) -> dict | None:
    try:
        return json.loads(manifest_path(attachment_dir, version).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def verify_version(attachment_dir: Path, version: int, strict: bool = False) -> list[str]:
    """Файлы копии, расходящиеся с записанным конвейером (изменены, удалены,
    добавлены). Пустой список — копия цела. Быстрый путь — размер, mtime и
    ctime (ctime не подделать через touch -r); strict — sha каждого файла
    (перед визуальной сверкой)."""
    manifest = read_manifest(attachment_dir, version)
    vdir = attachment_dir / f"v{version}"
    if manifest is None or not vdir.is_dir():
        return ["(версия отсутствует в хранилище)"]
    expected = {**manifest.get("files", {}), **manifest.get("derived", {})}
    stored = manifest.get("stored", {})
    bad: list[str] = []
    for rel, meta in expected.items():
        p = vdir / rel
        try:
            st = p.stat()
        except OSError:
            bad.append(rel)
            continue
        known = stored.get(rel, {})
        if (
            not strict
            and known.get("size") == st.st_size
            and known.get("mtime_ns") == st.st_mtime_ns
            and known.get("ctime_ns") == st.st_ctime_ns
        ):
            continue
        if st.st_size != meta.get("size") or _sha(p) != meta.get("sha"):
            bad.append(rel)
    for dirpath, _dirs, files in os.walk(vdir):
        for name in files:
            rel = (Path(dirpath) / name).relative_to(vdir).as_posix()
            if rel not in expected:
                bad.append(rel)
    return sorted(set(bad))


def changed_files(old: dict[str, dict] | None, new: dict[str, dict]) -> list[str]:
    old = old or {}
    changed = [r for r in new if r not in old or old[r].get("sha") != new[r].get("sha")]
    removed = [f"{r} (удалён)" for r in old if r not in new]
    return sorted(changed) + sorted(removed)


def ensure_git_exclude(project_root: Path) -> None:
    """Хранилище — вне git и в проектах, где .harness не игнорируется:
    /.harness/attachments/ дописывается в .git/info/exclude корня проекта."""
    git_dir = project_root / ".git"
    if not git_dir.is_dir():
        return
    exclude = git_dir / "info" / "exclude"
    line = f"/{STORE_DIR}/"
    try:
        lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.exists() else []
        if line not in lines:
            exclude.parent.mkdir(parents=True, exist_ok=True)
            exclude.write_text("\n".join([*lines, line]) + "\n", encoding="utf-8")
    except OSError:
        pass


def safe_name(filename: str) -> str:
    name = re.sub(r"[\\/\x00]", "_", Path(filename or "file").name.strip())[:200]
    return "file" if name in ("", ".", "..") else name

"""Проверка утверждений агента против кода: каждая ссылка «file:line» резолвится.

Чистые функции без БД: демон передаёт корень воркtree и (в тестах) свой читатель.
Правила честности: утверждение без доказательств — «unverified» (не «verified»);
любая битая ссылка делает утверждение «mismatch»; «наблюдается» без ссылки на
файл не может считаться проверенным.

FNR-22 4.1.5: второй вид доказательства — ссылка на результат проверки
(«check:<пачка>[/<проверка>]», «artifact:<вид>/v<N>»). Её резолвит вызывающий
(нужна БД) и передаёт в records. Утверждение о выполненной проверке (маркеры
«проверено», «пройдено», «валидна», «зелёный», «автоматом», VERIFIED…) в строгом режиме
(отчёты ревью и тестирования) требует такой ссылки: ссылка на строку документа
доказывает, что строка существует, а не что проверка проведена.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

MAX_FILE_BYTES = 2_000_000
MAX_LINE_SPAN = 400
QUOTE_WINDOW = 3  # цитата ищется в диапазоне ±3 строки от указанной

CONFIDENCE_LEVELS = ("observed", "derived", "inferred")
STATUS_VERIFIED = "verified"
STATUS_MISMATCH = "mismatch"
STATUS_UNVERIFIED = "unverified"

Reader = Callable[[Path], "list[str] | None"]

_REF_RE = re.compile(r"^(?P<path>.+?):(?P<line>\d+)(?:\s*[-–]\s*(?P<end>\d+))?$")
_CHECK_REF_RE = re.compile(r"^check:(?P<batch>[0-9a-fA-F-]{4,36})(?:/(?P<check>[\w.:-]{1,32}))?$")
_ARTIFACT_REF_RE = re.compile(r"^artifact:(?P<kind>[a-z_]{2,16})/v(?P<version>\d{1,4})$")
RECORD_REF_FORMAT = "check:<пачка>[/<id проверки>] или artifact:<вид>/v<N>"
# утверждение о выполненной проверке; отрицания («не проверено») не считаются
_VERIFICATION_MARKERS = re.compile(
    r"(?<!не)(?<!не\s)(?:провер[её]н|сверен)\w*"
    r"|сверк\w*\s+(?:\w+\s+){0,3}выполнен"
    r"|(?<!не)(?<!не\s)пройден\w*"
    r"|(?<!не)(?<!не\s)валид\w*"
    r"|зел[её]н\w*"
    r"|автомат(?:ом|ически)"
    r"|\bverified\b|\bpassed\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class RefCheck:
    """Результат одной ссылки: как её понял агент и что оказалось в коде."""

    ref: str
    ok: bool
    detail: str = ""
    path: str = ""
    line: int | None = None
    end_line: int | None = None


@dataclass(frozen=True)
class ClaimVerification:
    text: str
    confidence: str
    status: str
    checks: tuple[RefCheck, ...] = field(default_factory=tuple)
    evidence: tuple = field(default_factory=tuple)  # ссылки как их дал агент


def normalize_confidence(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if text in CONFIDENCE_LEVELS else "inferred"


def parse_ref(ref: object) -> dict | None:
    """Ссылка → {path, line, end_line, quote}; None — не разобрать.

    Принимает строку «path», «path:12», «path:12-20» (с кавычками/бэктиками,
    с #L12 у URL-подобных путей) или словарь {path, line, end_line, quote}."""
    if isinstance(ref, dict):
        path = str(ref.get("path") or "").strip()
        line = ref.get("line")
        try:
            line = int(line) if line is not None else None
        except (TypeError, ValueError):
            line = None
        end = ref.get("end_line") or ref.get("end")
        try:
            end = int(end) if end is not None else None
        except (TypeError, ValueError):
            end = None
        quote = str(ref.get("quote") or ref.get("snippet") or "").strip() or None
        if not path:
            return None
        return {"path": path, "line": line, "end_line": end, "quote": quote}
    if not isinstance(ref, str):
        return None
    text = ref.strip().strip("`\"'").strip()
    if not text:
        return None
    if text.startswith("file://"):
        text = text[len("file://") :]
    text = re.sub(r"#L\d+(?:-L\d+)?$", "", text)
    m = _REF_RE.match(text)
    if m:
        path = m.group("path").strip()
        line = int(m.group("line"))
        end = int(m.group("end")) if m.group("end") else None
        if path:
            return {"path": path, "line": line, "end_line": end, "quote": None}
    return {"path": text, "line": None, "end_line": None, "quote": None}


def parse_record_ref(ref: object) -> dict | None:
    """Ссылка на результат проверки → {kind: check|artifact, …}; None — не она."""
    if not isinstance(ref, str):
        return None
    text = ref.strip().strip("`\"'").strip()
    m = _CHECK_REF_RE.match(text)
    if m:
        return {
            "kind": "check",
            "ref": text,
            "batch": m.group("batch").lower(),
            "check": m.group("check"),
        }
    m = _ARTIFACT_REF_RE.match(text)
    if m:
        return {
            "kind": "artifact",
            "ref": text,
            "artifact_kind": m.group("kind"),
            "version": int(m.group("version")),
        }
    return None


def record_refs(claims: list) -> list[str]:
    """Все ссылки на результаты в утверждениях (для резолвера с БД)."""
    out: list[str] = []
    for raw in claims or []:
        if not isinstance(raw, dict):
            continue
        evidence = raw.get("evidence") or []
        if isinstance(evidence, (str, dict)):
            evidence = [evidence]
        for e in evidence if isinstance(evidence, list) else []:
            parsed = parse_record_ref(e)
            if parsed and parsed["ref"] not in out:
                out.append(parsed["ref"])
    return out


def is_verification_claim(text: str) -> bool:
    return bool(_VERIFICATION_MARKERS.search(text or ""))


def ref_to_str(ref: dict) -> str:
    base = ref["path"]
    if ref.get("line") is not None:
        base += f":{ref['line']}"
        if ref.get("end_line") is not None:
            base += f"-{ref['end_line']}"
    return base


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def default_reader(path: Path) -> list[str] | None:
    """Читает текстовый файл (utf-8, с заменой битых байт); None — нет файла,
    каталог, бинарник или слишком большой файл."""
    try:
        if not path.is_file() or path.stat().st_size > MAX_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in raw[:4096]:
        return None
    return raw.decode("utf-8", errors="replace").splitlines()


def check_ref(ref: object, root: Path, reader: Reader = default_reader) -> RefCheck:
    parsed = parse_ref(ref)
    if parsed is None:
        return RefCheck(ref=str(ref)[:300], ok=False, detail="ссылка не разобрана")
    shown = ref_to_str(parsed)
    path_text = parsed["path"]
    candidate = Path(path_text)
    if not candidate.is_absolute():
        candidate = (root / path_text).resolve()
    try:
        candidate = candidate.resolve()
    except OSError:
        pass
    lines = reader(candidate)
    if lines is None:
        return RefCheck(ref=shown, ok=False, detail="файл не найден", path=path_text)
    line, end = parsed["line"], parsed["end_line"]
    if line is None:
        return RefCheck(ref=shown, ok=True, path=path_text)
    if line < 1 or (end is not None and end < line):
        return RefCheck(ref=shown, ok=False, detail="номера строк некорректны", path=path_text)
    if line > len(lines):
        return RefCheck(
            ref=shown,
            ok=False,
            detail=f"строка {line} вне файла (всего {len(lines)})",
            path=path_text,
            line=line,
            end_line=end,
        )
    if end is not None and end > len(lines):
        return RefCheck(
            ref=shown,
            ok=False,
            detail=f"строка {end} вне файла (всего {len(lines)})",
            path=path_text,
            line=line,
            end_line=end,
        )
    quote = parsed["quote"]
    if quote:
        lo = max(1, line - QUOTE_WINDOW)
        hi = min(len(lines), (end or line) + QUOTE_WINDOW)
        window = _norm(" ".join(lines[lo - 1 : hi]))
        if _norm(quote) not in window:
            return RefCheck(
                ref=shown,
                ok=False,
                detail=f"цитата не найдена в строках {lo}–{hi}",
                path=path_text,
                line=line,
                end_line=end,
            )
    return RefCheck(ref=shown, ok=True, path=path_text, line=line, end_line=end)


def _record_check(ref: object, records: dict | None) -> RefCheck:
    parsed = parse_record_ref(ref) or {}
    shown = parsed.get("ref") or str(ref)[:300]
    if records is None:
        return RefCheck(ref=shown, ok=False, detail="ссылку на результат проверить нечем")
    hit = records.get(shown)
    if hit is None:
        return RefCheck(ref=shown, ok=False, detail="результат не найден")
    if isinstance(hit, RefCheck):
        return hit
    return RefCheck(ref=shown, ok=bool(hit.get("ok")), detail=str(hit.get("detail") or ""))


def verify_claims(
    claims: list[dict],
    root: Path,
    reader: Reader = default_reader,
    max_claims: int = 60,
    records: dict | None = None,
    strict: bool = False,
) -> list[ClaimVerification]:
    """Утверждения отчёта → проверки. Без доказательств — unverified;
    все ссылки сошлись — verified; иначе mismatch. records — резолв ссылок на
    результаты ({ref: RefCheck|{ok, detail}}); strict — утверждение о
    выполненной проверке без ссылки на результат — mismatch (FNR-22 4.1.5)."""
    out: list[ClaimVerification] = []
    for raw in claims[:max_claims]:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        if not text:
            continue
        evidence = raw.get("evidence") or []
        if isinstance(evidence, (str, dict)):
            evidence = [evidence]
        if not isinstance(evidence, list):
            evidence = []
        checks = tuple(
            _record_check(e, records) if parse_record_ref(e) else check_ref(e, root, reader)
            for e in evidence[:20]
        )
        shown_evidence = tuple(e if isinstance(e, (str, dict)) else str(e) for e in evidence[:20])
        if (
            strict
            and is_verification_claim(text)
            and not any(parse_record_ref(e) for e in evidence[:20])
        ):
            checks = checks + (
                RefCheck(
                    ref="(нет ссылки на результат)",
                    ok=False,
                    detail="утверждение о выполненной проверке требует ссылки на результат: "
                    + RECORD_REF_FORMAT,
                ),
            )
        if not checks:
            status = STATUS_UNVERIFIED
        elif all(c.ok for c in checks):
            status = STATUS_VERIFIED
        else:
            status = STATUS_MISMATCH
        out.append(
            ClaimVerification(
                text=text[:2000],
                confidence=normalize_confidence(raw.get("confidence")),
                status=status,
                checks=checks,
                evidence=shown_evidence,
            )
        )
    return out


def normalize_unknown_question(text: object) -> str:
    """Ключ дедупликации вопроса: регистр, пробелы и пробелы перед знаками."""
    text = re.sub(r"\s+", " ", str(text or "")).strip().lower()
    return re.sub(r"\s+([?.,!;:])", r"\1", text)


def unknown_hash(text: object) -> str:
    return hashlib.sha256(normalize_unknown_question(text).encode("utf-8")).hexdigest()[:48]


def unknown_id(question_hash: str) -> str:
    """Короткий публичный id неизвестности («U-a1b2c3d4»): агент видит его в
    контексте и причине отказа и закрывает запись ПО ID — дословно
    воспроизвести полный текст для хэша (агенту показывались 240 знаков из
    500+) он не мог, и «открытых неизвестностей: N» висели вечно."""
    return "U-" + (question_hash or "")[:8]


def normalize_severity(value: object) -> str:
    text = str(value or "").strip().lower()
    return text if text in ("low", "medium", "high", "critical") else "medium"


def parse_unknowns(items: object, max_items: int = 40) -> list[dict]:
    """Поле unknowns отчёта → список {question, severity, probes, evidence_for,
    evidence_against, status, resolution, id} с нормализацией и без дублей.
    Закрытие по короткому id (U-xxxxxxxx из контекста/причины отказа):
    запись с id без вопроса — команда «закрой эту запись»."""
    if not isinstance(items, list):
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for raw in items[:max_items]:
        if isinstance(raw, str):
            raw = {"question": raw}
        if not isinstance(raw, dict):
            continue
        question = str(raw.get("question") or "").strip()
        by_id = str(raw.get("id") or raw.get("unknown_id") or "").strip()
        if not question and not by_id:
            continue
        h = unknown_hash(question) if question else ""
        if h and h in seen:
            continue
        if h:
            seen.add(h)
        status = str(raw.get("status") or "open").strip().lower()
        if status not in ("open", "investigating", "blocked", "resolved"):
            status = "open"
        resolution = str(raw.get("resolution") or "").strip() or None
        if status == "resolved" and not resolution:
            status = "open"  # «решено» без объяснения — не решено
        out.append(
            {
                "question": question[:2000],
                "question_hash": h,
                "id": by_id or (unknown_id(h) if h else ""),
                "severity": normalize_severity(raw.get("severity")),
                "status": status,
                "probes": _str_list(raw.get("probes")),
                "evidence_for": _str_list(raw.get("evidence_for")),
                "evidence_against": _str_list(raw.get("evidence_against")),
                "resolution": resolution,
            }
        )
    return out


def _str_list(value: object, limit: int = 20) -> list[str]:
    if isinstance(value, (str, dict)):
        value = [value]
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for v in value[:limit]:
        if isinstance(v, dict):
            shown = v.get("quote") or v.get("path") or v.get("ref")
            out.append(str(shown)[:300])
        elif v is not None and str(v).strip():
            out.append(str(v).strip()[:300])
    return out


def claims_summary(verifications: list[ClaimVerification]) -> dict:
    """Счётчики для хроники/кард: verified/mismatch/unverified."""
    counts = {STATUS_VERIFIED: 0, STATUS_MISMATCH: 0, STATUS_UNVERIFIED: 0}
    for v in verifications:
        counts[v.status] += 1
    return counts

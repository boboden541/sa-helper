"""Проверка вида `visual` (СТ FNR-22 4.3.2): описание из декларации → задание
node-скрипту visual_check.mjs → исход с отчётом и снимками.

Демон исполняет её вне сессий агентов. Ссылки {att:<имя>} указывают на версию
вложения в хранилище; ширины, темы и адрес сервиса — из паспорта проекта.
Стенд не поднят, эталон или данные недоступны — неизвестность, а не провал.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from usecase.attachment.refs import AttRef, att_names, substitute_att, used_versions

from daemon.checks import MIN_SLOT_SEC, CheckDef, CheckOutcome, kill_group, spawn_group

log = logging.getLogger("daemon.visual")

SCRIPT = Path(__file__).with_name("visual_check.mjs")
REPORTS_DIR = ".harness/reports"
KEEP_RUNS = 5
SPEC_KEYS = (
    "reference",
    "reference_data",
    "scenarios",
    "elements",
    "properties",
    "pixel_threshold",
    "size_tolerance_px",
    "service_url",
    "service_dist",
    "service_build",
    "ref_storage",
    "svc_storage",
    "ref_hide",
    "svc_hide",
    "now",
    "api_pattern",
    "height",
    "timezone",
    "locale",
    "retry_failed",
    "targets",
    "allowed_deviations",
)
_PLACEHOLDER = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")
_DETAIL_CAP = 1500
_PAGE_SUFFIXES = (".html", ".htm")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".svg")
_NEED_PROTOTYPE = (
    "сверка сравнивает две веб-страницы — нужен утверждённый прототип: картинку сначала "
    "превращают в прототип, человек утверждает его отметкой «Это эталон»"
)


def _not_marked(spec: dict, refs: dict[str, AttRef]) -> str | None:
    """Эталон — только вложение с отметкой «Это эталон» (её ставит человек)."""
    for name in sorted(att_names(spec.get("reference"))):
        ref = refs.get(name)
        if ref is not None and not ref.is_reference:
            return (
                f"Вложение «{name}» не отмечено как эталон — сверять не с чем. "
                "Отметку «Это эталон» ставит человек в форме вложения"
            )
    return None


def _not_a_page(reference: str) -> str | None:
    """Эталон сверки — веб-страница (файл .html или каталог с index.html)."""
    p = Path(reference)
    if p.is_dir():
        if (p / "index.html").is_file():
            return None
        pictures = [f.name for f in p.iterdir() if f.suffix.lower() in _IMAGE_SUFFIXES]
        if pictures:
            return f"Эталон — картинка ({pictures[0]}), а {_NEED_PROTOTYPE}"
        return f"В эталоне нет веб-страницы (index.html): {_NEED_PROTOTYPE}"
    if p.suffix.lower() in _PAGE_SUFFIXES:
        return None
    if p.suffix.lower() in _IMAGE_SUFFIXES:
        return f"Эталон — картинка ({p.name}), а {_NEED_PROTOTYPE}"
    return f"Эталон не веб-страница ({p.name}): {_NEED_PROTOTYPE}"


@dataclass(frozen=True)
class KindContext:
    """Что нужно проверкам не-командного вида: задача, корень проекта, вложения, паспорт."""

    task_code: str
    project_root: str
    att_refs: dict[str, AttRef] = field(default_factory=dict)
    passport: dict = field(default_factory=dict)
    # FNR-22 4.3.1 п.9: копии вложений, изменённые в обход и не восстановленные
    problems: tuple[str, ...] = ()


def passport_view(project_root: str | Path | None, code: str | None = None) -> dict:
    """Ширины, темы и адреса стенда из паспорта основной копии (Т6); адреса —
    с портами стенда задачи (code). Паспорт не принят — как будто его нет."""
    from infrastructure.passport import PassportError, load_passport, stand_values

    view = {"present": False, "viewports": [1440, 980], "themes": ["light"], "web": None}
    view["api"] = None
    try:
        passport = load_passport(project_root)
    except PassportError:
        return view
    if passport is None:
        return view
    values = stand_values(passport, project_root, code) if code else {}
    view["present"] = True
    view["viewports"] = list(passport.viewports)[:6] or view["viewports"]
    view["themes"] = list(passport.themes)[:4] or view["themes"]
    for key in ("web", "api"):
        view[key] = (values.get(key) or passport.urls.get(key) or "").strip() or None
    return view


async def visual_context(session, task, project_root: str | None) -> KindContext | None:
    """Контекст визуальной сверки задачи; None — нет корня проекта. Перед сверкой
    снимаются свежие версии вложений и сверяются копии в хранилище (4.3.1 п.5, п.9)."""
    if not project_root:
        return None
    from usecase.attachment.refresh import prepare_for_check
    from usecase.attachment.refs import current_attachment_refs

    code, task_id = task.code, task.id
    try:
        refs, problems = await prepare_for_check(session, task)
    except Exception as err:  # noqa: BLE001 — сбой вложений не срывает запись пачки
        log.warning("attachments prepare failed for %s", code, exc_info=True)
        await session.rollback()
        fresh = await session.get(type(task), task_id)
        refs = await current_attachment_refs(session, fresh) if fresh is not None else {}
        problems = [f"версии вложений не сняты перед сверкой: {err}"[:300]]
    view = passport_view(project_root, code)
    return KindContext(code, str(project_root), refs, view, tuple(problems))


def _unknown(defn: CheckDef, reason: str, started: float | None = None) -> CheckOutcome:
    return CheckOutcome(
        check=defn.id,
        title=defn.title,
        passed=False,
        unknowns=[reason[:500]],
        duration_ms=int((time.monotonic() - started) * 1000) if started else None,
        artifacts={"kind": "visual", "state": "unknown"},
    )


def _resolve(path: str, cwd: Path) -> str:
    p = Path(path)
    return str(p if p.is_absolute() else (cwd / p))


def _run_dir(ctx: KindContext, check_id: str) -> Path:
    base = Path(ctx.project_root) / REPORTS_DIR / ctx.task_code / check_id
    base.mkdir(parents=True, exist_ok=True)
    runs = sorted(d for d in base.iterdir() if d.is_dir())
    for old in runs[: max(0, len(runs) - KEEP_RUNS + 1)]:
        shutil.rmtree(old, ignore_errors=True)
    run = base / time.strftime("%Y%m%dT%H%M%S")
    n = 1
    while run.exists():
        n += 1
        run = base / f"{time.strftime('%Y%m%dT%H%M%S')}-{n}"
    run.mkdir(parents=True)
    return run


def _service(spec: dict, ctx: KindContext, cwd: Path) -> tuple[dict, str | None]:
    """(поля задания о сервисе, причина неизвестности)."""
    if spec.get("service_dist") or spec.get("service_build"):
        return {}, None  # сборка — отдельным шагом
    url = str(spec.get("service_url") or ctx.passport.get("web") or "").strip()
    if not url:
        if not ctx.passport.get("present"):
            return (
                {},
                "нет паспорта проверки проекта (.harness/passport.json) — адрес стенда неизвестен",
            )
        return {}, "в паспорте проверки проекта нет адреса urls.web"
    url = url.replace("{code}", ctx.task_code).replace("{cwd}", str(cwd))
    if _PLACEHOLDER.search(url):
        return {}, f"адрес стенда не определён: {url} — стенд задачи не поднят"
    return {"service_url": url}, None


async def _sh(cmd: str, cwd: Path, timeout: int) -> tuple[int | None, str]:
    proc = await asyncio.create_subprocess_exec(
        "/bin/sh",
        "-c",
        cmd,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        env={**os.environ, "CI": "1", "FORCE_COLOR": "0"},
        **spawn_group(),
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        kill_group(proc)
        raise
    except asyncio.TimeoutError:
        kill_group(proc)
        await proc.wait()
        return None, f"превышено время ({timeout} с)"
    return proc.returncode, out.decode("utf-8", errors="replace")


async def _node(job_path: Path, timeout: int) -> tuple[int | None, str]:
    node = shutil.which("node")
    if not node:
        return 3, "НЕИЗВЕСТНО: нет node для визуальной сверки"
    proc = await asyncio.create_subprocess_exec(
        node,
        str(SCRIPT),
        str(job_path),
        cwd=str(job_path.parent),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        env={**os.environ, "FORCE_COLOR": "0"},
        **spawn_group(),
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.CancelledError:
        kill_group(proc)  # node и его chromium не переживают оборванный прогон
        raise
    except asyncio.TimeoutError:
        kill_group(proc)
        await proc.wait()
        return None, f"превышено время визуальной сверки ({timeout} с)"
    return proc.returncode, out.decode("utf-8", errors="replace").strip()


def _rel(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def _compact(r: dict, run: Path, root: Path) -> dict:
    imgs = {k: _rel(run / v, root) for k, v in (r.get("images") or {}).items()}
    return {
        "id": r.get("id"),
        "title": r.get("title"),
        "theme": r.get("theme"),
        "width": r.get("width"),
        "pass": bool(r.get("pass")),
        "pixelRatio": r.get("pixelRatio"),
        "pixelApplied": r.get("pixelApplied"),
        "classRatio": r.get("classRatio"),
        "elements": r.get("elements"),
        "missing": list(r.get("missing") or [])[:30],
        "mismatches": [
            {"element": m.get("element"), "diffs": list(m.get("diffs") or [])[:10]}
            for m in (r.get("mismatches") or [])[:30]
        ],
        "notes": list(r.get("notes") or [])[:10],
        "images": imgs,
    }


def summary_text(report: dict) -> str:
    """Хвост для агента и хроники: итог и худшие расхождения сверху (до 1500 знаков)."""
    results = report.get("results") or []
    failed = [r for r in results if not r.get("pass")]
    pixel = report.get("pixelApplied")
    thr = float(report.get("pixelThreshold") or 0.01) * 100
    head = (
        f"{'РАСХОЖДЕНИЯ' if failed else 'СОВПАДАЕТ'}: {len(results) - len(failed)}/{len(results)} "
        f"сценариев совпали с эталоном (порог {thr:.1f}% пикселей"
        + ("" if pixel else " — не применяется: данные сервиса не подменены")
        + ")"
    )

    def score(r: dict) -> float:
        px = float(r.get("pixelRatio") or 0) if r.get("pixelApplied") else 0.0
        return (
            px
            + len(r.get("missing") or []) / max(1, int(r.get("elements") or 1))
            + len(r.get("mismatches") or []) / 50
        )

    lines = [head]
    for r in sorted(failed, key=score, reverse=True):
        miss = "; ".join((r.get("missing") or [])[:3])
        m = (r.get("mismatches") or [None])[0]
        st = ""
        if m and m.get("diffs"):
            d = m["diffs"][0]
            st = f"; {m.get('element')}: {d.get('prop')} {d.get('ref')} → {d.get('svc')}"
        px = f"{float(r.get('pixelRatio') or 0) * 100:.1f}%"
        line = (
            f"- {r.get('id')} {r.get('theme')}-{r.get('width')}: {px}, "
            f"нет {len(r.get('missing') or [])}/{r.get('elements')}"
            + (f" ({miss})" if miss else "")
            + f", стили {len(r.get('mismatches') or [])}{st}"
        )
        if sum(len(x) + 1 for x in lines) + len(line) > _DETAIL_CAP - 60:
            lines.append("… ещё сценарии с расхождениями — в отчёте сверки")
            break
        lines.append(line[:200])
    return "\n".join(lines)


def _merge_retry(first: dict, retry: dict | None) -> dict:
    """Провал — только при двух красных подряд (СТ FNR-22, раздел 7): сценарий,
    позеленевший при повторе, берётся из повтора."""
    if not retry:
        return first
    again = {(r["id"], r["theme"], r["width"]): r for r in retry.get("results") or []}
    merged = []
    for r in first.get("results") or []:
        alt = again.get((r["id"], r["theme"], r["width"]))
        if not r.get("pass") and alt is not None and alt.get("pass"):
            merged.append({**alt, "notes": [*(alt.get("notes") or []), "прошла при повторе"]})
        else:
            merged.append(r)
    out = dict(first)
    out["results"] = merged
    out["failed"] = sum(1 for r in merged if not r.get("pass"))
    return out


async def run_visual_check(
    defn: CheckDef, cwd: Path, timeout_sec: int | None, ctx: KindContext | None
) -> CheckOutcome:
    """Исполняет визуальную сверку; без контекста задачи — неизвестность."""
    started = time.monotonic()
    if ctx is None:
        return _unknown(defn, "визуальную сверку исполняет демон: нет контекста задачи")
    spec = defn.spec or {}
    if not spec.get("reference"):
        return _unknown(defn, "в описании визуальной сверки нет reference (эталон)")
    if not isinstance(spec.get("scenarios"), list) or not spec["scenarios"]:
        return _unknown(defn, "в описании визуальной сверки нет сценариев")
    if ctx.problems and (att_names(spec.get("reference")) | att_names(spec.get("reference_data"))):
        return _unknown(defn, "; ".join(ctx.problems))
    unmarked = _not_marked(spec, ctx.att_refs)
    if unmarked:
        return _unknown(defn, unmarked)
    texts: dict[str, str | None] = {}
    for key in ("reference", "reference_data"):
        raw = spec.get(key)
        if not raw:
            texts[key] = None
            continue
        value, missing = substitute_att(str(raw), ctx.att_refs)
        if missing:
            return _unknown(defn, f"эталон недоступен: у задачи нет вложения {{att:{missing[0]}}}")
        texts[key] = _resolve(value, cwd)
    if not Path(texts["reference"] or "").exists():
        return _unknown(defn, f"эталон недоступен: {texts['reference']}")
    not_page = _not_a_page(texts["reference"] or "")
    if not_page:
        return _unknown(defn, not_page)
    service, why = _service(spec, ctx, cwd)
    if why:
        return _unknown(defn, why, started)
    limit = int(timeout_sec or defn.timeout_sec or 600)
    end = started + limit  # лимит на всю сверку: сборку, прогон и повтор вместе

    def left() -> int:
        return max(1, int(end - time.monotonic()))

    run = _run_dir(ctx, defn.id)
    dist_tmp: str | None = None
    try:
        if spec.get("service_build"):
            dist_tmp = tempfile.mkdtemp(prefix=f"vc-dist-{ctx.task_code}-")
            code, out = await _sh(
                str(spec["service_build"]).replace("{out}", dist_tmp), cwd, left()
            )
            if code != 0:
                return _unknown(defn, f"сборка сервиса не удалась: {out[-300:]}", started)
            service = {"service_dist": dist_tmp}
        elif spec.get("service_dist"):
            service = {"service_dist": _resolve(str(spec["service_dist"]), cwd)}
        job = {
            k: spec[k]
            for k in SPEC_KEYS
            if k in spec and k not in ("reference", "reference_data", "service_build")
        }
        job.update(service)
        job.update(
            reference=texts["reference"],
            reference_data=texts["reference_data"],
            viewports=ctx.passport.get("viewports") or [1440, 980],
            themes=ctx.passport.get("themes") or ["light"],
            out=str(run),
        )
        job_path = run / "job.json"
        job_path.write_text(json.dumps(job, ensure_ascii=False, indent=1), encoding="utf-8")
        code, out = await _node(job_path, left())
        if code not in (0, 1):
            return _unknown(defn, (out.splitlines() or ["сверка не завершилась"])[0], started)
        report = json.loads((run / "report.json").read_text(encoding="utf-8"))
        if code == 1 and spec.get("retry_failed", True) and end - time.monotonic() >= MIN_SLOT_SEC:
            ids = sorted({r["id"] for r in report.get("results") or [] if not r.get("pass")})
            retry_dir = run / "retry"
            retry_dir.mkdir(exist_ok=True)
            again = dict(job, out=str(retry_dir))
            again["scenarios"] = [s for s in job["scenarios"] if s.get("id") in ids]
            rjob = retry_dir / "job.json"
            rjob.write_text(json.dumps(again, ensure_ascii=False, indent=1), encoding="utf-8")
            rcode, _rout = await _node(rjob, left())
            if rcode in (0, 1) and (retry_dir / "report.json").is_file():
                retry = json.loads((retry_dir / "report.json").read_text(encoding="utf-8"))
                for r in retry.get("results") or []:
                    r["images"] = {k: f"retry/{v}" for k, v in (r.get("images") or {}).items()}
                report = _merge_retry(report, retry)
                (run / "report.json").write_text(
                    json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8"
                )
                code = 1 if report.get("failed") else 0
    except (OSError, ValueError) as err:
        return _unknown(defn, f"отчёт визуальной сверки не читается: {err}", started)
    finally:
        if dist_tmp:
            shutil.rmtree(dist_tmp, ignore_errors=True)
    root = Path(ctx.project_root)
    results = report.get("results") or []
    scenarios = [_compact(r, run, root) for r in results]
    artifacts = {
        "kind": "visual",
        "state": "done",
        "report": _rel(run / "report.json", root),
        "images": [
            {
                "scenario": f"{s['id']} · {s['theme']} · {s['width']}",
                "ref": s["images"].get("ref"),
                "svc": s["images"].get("svc"),
                "diff": s["images"].get("diff"),
            }
            for s in scenarios
        ],
        "scenarios": scenarios,
        "pixelApplied": bool(report.get("pixelApplied")),
        "pixelThreshold": report.get("pixelThreshold"),
        "total": len(results),
        "failed": sum(1 for r in results if not r.get("pass")),
        "unmockedEndpoints": list(report.get("unmockedEndpoints") or [])[:40],
        "attachments": used_versions(
            [spec.get("reference"), spec.get("reference_data")], ctx.att_refs
        ),
    }
    passed = code == 0
    text = summary_text(report)
    return CheckOutcome(
        check=defn.id,
        title=defn.title,
        passed=passed,
        detail=text if not passed else text.splitlines()[0][:400],
        duration_ms=int((time.monotonic() - started) * 1000),
        artifacts=artifacts,
    )

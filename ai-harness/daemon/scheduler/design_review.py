"""Дизайн-ревью (СТ FNR-22 4.3.3): независимая оценка вида по снимкам.

Демон запускает его после визуальной сверки — при «пройдена» и при ветвлении
«подмена данных невозможна». Ревьюер видит только каталог отчёта сверки: пары
снимков, карты разницы, отчёт, описания эталона, концепцию и разрешённые
постановкой отклонения. Кода, диффа и отчётов исполнителя нет: рабочий
каталог — каталог отчёта, чтение за его пределами отклоняет хук.

Слой необязательный (решение владельца 26.12): включается, когда агенту
«Дизайн-ревьюер» в настройках назначено подключение (модель, понимающая
изображения). Без него проверка не запускается и переходы не держит — в пачке
остаётся пометка «дизайн-ревью не подключено».
"""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

import sqlalchemy as sa

from daemon.acceptance import ACC_ID_PREFIX, read_story_acceptance
from daemon.checks import DESIGN_REVIEW_PREFIX, CheckOutcome

REVIEWER = "Дизайн-ревьюер"
SKILL = "design-review-methodology"
ALLOWED_HEADING = "разрешённые отклонения"
OFF_ID = f"{DESIGN_REVIEW_PREFIX}off"
_BLOCK = re.compile(r"```design-review\s*(\{.*?\})\s*```", re.S)
_ITEM = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")
_HEADING = re.compile(r"^\s*(#{1,6}\s+|\*\*)(.+?)(\*\*)?\s*:?\s*$")
_TEXT_ATTACH = (".md", ".txt", ".pdf", ".html")


def allowed_deviations(*sources: tuple[str, str | None]) -> list[dict]:
    """Пункты раздела «Разрешённые отклонения» постановок (задача, история):
    [{id: РО-N, text, source}] — единственный источник «разрешено»."""
    out: list[dict] = []
    for code, text in sources:
        inside = False
        for line in (text or "").splitlines():
            head = _HEADING.match(line)
            if head:
                inside = ALLOWED_HEADING in head.group(2).strip().lower()
                continue
            if not inside:
                continue
            item = _ITEM.match(line)
            if item:
                out.append(
                    {"id": f"РО-{len(out) + 1}", "text": item.group(1)[:500], "source": code}
                )
    return out


def _qualifies(o: CheckOutcome) -> bool:
    art = o.artifacts or {}
    if art.get("kind") != "visual" or art.get("state") != "done" or o.unknowns:
        return False
    return o.passed or not art.get("pixelApplied", True)


def declared_from_spec(spec) -> dict[str, str] | None:
    """{id визуальной сверки (acc-…): заголовок ревью} из design_review проверок
    приёмки истории; None — не объявлены (ревью по всем подходящим сверкам).
    Цели пишутся id из декларации — в пачке у них префикс acc-."""
    defs = [d for d in (spec.checks if spec is not None else []) if d.kind == "design_review"]
    if not defs:
        return None
    out: dict[str, str] = {}
    for d in defs:
        for t in (d.spec or {}).get("targets") or ["*"]:
            t = str(t)
            key = t if t == "*" or t.startswith(ACC_ID_PREFIX) else (ACC_ID_PREFIX + t)[:32]
            out[key] = d.title
    return out


async def _declared_targets(daemon, task, project_root: str | None) -> dict[str, str] | None:
    """Объявления дизайн-ревью — в проверках приёмки истории задачи (решение
    владельца 30.12: сверка с макетом живёт только там)."""
    if not project_root:
        return None
    from usecase.task.git_refs import branch_names

    async with daemon._maker() as s:
        fresh = await s.get(type(task), task.id)
        names = await branch_names(s, fresh) if fresh is not None else None
    if names is None:
        return None
    story_code, branch = (
        (names.story_code, names.story_branch) if names.story_code else (fresh.code, names.branch)
    )
    try:
        spec = await read_story_acceptance(project_root, story_code, branch)
    except Exception:  # noqa: BLE001 — нечитаемая декларация видна строкой acc-config
        return None
    return declared_from_spec(spec)


def parse_verdict(text: str, allowed: list[dict]) -> list[dict] | None:
    """Отличия из блока ```design-review```; None — блок не найден. «Разрешено»
    без ссылки на пункт постановки — нарушение (запрет понижения)."""
    found = _BLOCK.findall(text or "")
    if not found:
        return None
    try:
        data = json.loads(found[-1])
    except ValueError:
        return None
    ids = {a["id"] for a in allowed}
    out: list[dict] = []
    for d in data.get("differences") or []:
        if not isinstance(d, dict):
            continue
        ref = str(d.get("ref") or "").strip()
        verdict = "allowed" if d.get("verdict") == "allowed" and ref in ids else "violation"
        item = {
            "screen": str(d.get("screen") or "")[:120],
            "place": str(d.get("place") or "")[:300],
            "reference": str(d.get("reference") or "")[:500],
            "service": str(d.get("service") or "")[:500],
            "verdict": verdict,
            "ref": ref if verdict == "allowed" else None,
        }
        if d.get("verdict") == "allowed" and verdict == "violation":
            item["note"] = "отклонение не найдено среди разрешённых постановкой — нарушение"
        out.append(item)
    return out


async def _reviewer(session) -> tuple[str, str] | None:
    """(id агента, id подключения) — None, если слой не подключён."""
    row = (
        await session.execute(
            sa.text(
                'SELECT u.id, p.connection_id FROM "user" u JOIN agent_profile p '
                "ON p.user_id = u.id WHERE u.name = :n"
            ),
            {"n": REVIEWER},
        )
    ).first()
    if not row or not row[1]:
        return None
    return str(row[0]), str(row[1])


async def _attachments(session, task) -> list[dict]:
    from repository.models import TaskAttachment

    ids = [task.id] + ([task.story_id] if task.story_id else [])
    rows = (
        (
            await session.execute(
                sa.select(TaskAttachment).where(
                    TaskAttachment.task_id.in_(ids), TaskAttachment.removed_at.is_(None)
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        {"name": a.name, "description": a.description, "is_reference": a.is_reference} for a in rows
    ]


def _copy_concept(atts: list[dict], refs: dict, run_dir: Path) -> list[str]:
    """Концепция — вложение с именем concept или «концепц» в описании: копия в
    каталог отчёта (чтение за его пределами закрыто)."""
    copied: list[str] = []
    dest = run_dir / "input"
    for a in atts:
        if a["name"] != "concept" and "концепц" not in (a["description"] or "").lower():
            continue
        ref = refs.get(a["name"])
        src = Path(ref.path) if ref else None
        if src is None or not src.exists():
            continue
        files = [src] if src.is_file() else sorted(src.rglob("*"))
        for f in files:
            if len(copied) >= 3:
                break
            if not f.is_file() or f.suffix.lower() not in _TEXT_ATTACH:
                continue
            if f.stat().st_size > 2_000_000:
                continue
            dest.mkdir(exist_ok=True)
            target = dest / f"{a['name']}-{f.name}"
            shutil.copyfile(f, target)
            copied.append(str(target.relative_to(run_dir)))
    return copied


def _input_md(outcome, art, run_dir, root, atts, concept, allowed, code) -> str:
    lines = [
        f"# Дизайн-ревью: {outcome.title} (задача {code})",
        "Рабочий каталог — каталог отчёта визуальной сверки. Ты видишь только его: "
        "код, дифф и отчёты исполнителя недоступны и не нужны. Снимки читай инструментом Read.",
        "",
        "## Сценарии (эталон / сервис / разница)",
    ]
    for s in art.get("scenarios") or []:
        rel = {}
        for k, v in (s.get("images") or {}).items():
            try:
                rel[k] = str((root / v).relative_to(run_dir))
            except ValueError:
                rel[k] = v
        px = f"{float(s.get('pixelRatio') or 0) * 100:.2f}%"
        px += "" if s.get("pixelApplied") else " (справочно: данные не подменены)"
        lines.append(
            f"- {s.get('id')} · {s.get('theme')} · {s.get('width')}: эталон `{rel.get('ref')}`, "
            f"сервис `{rel.get('svc')}`, разница `{rel.get('diff')}`; пиксели {px}; "
            f"нет элементов: {len(s.get('missing') or [])}; расхождений стилей: "
            f"{len(s.get('mismatches') or [])}"
        )
    lines += ["", "Полный отчёт сверки — `report.json`.", "", "## Эталон и материалы"]
    for a in atts:
        mark = " — эталон" if a["is_reference"] else ""
        lines.append(f"- {a['name']}{mark}: {a['description']}")
    if not atts:
        lines.append("- описаний вложений нет")
    if concept:
        lines.append("Концепция: " + ", ".join(f"`{c}`" for c in concept))
    lines += ["", "## Разрешённые отклонения (только из постановки)"]
    if allowed:
        lines += [f"- {a['id']} ({a['source']}): {a['text']}" for a in allowed]
    else:
        lines.append("- в постановке их нет: любое отличие от эталона — нарушение")
    lines += [
        "",
        "## Что сдать",
        "Перечень всех отличий сервиса от эталона одним блоком:",
        "```design-review",
        '{"differences": [{"screen": "<сценарий>", "place": "<где>", "reference": "<как в '
        'эталоне>", "service": "<как в сервисе>", "verdict": "violation", "ref": null}]}',
        "```",
        "verdict — только violation или allowed; allowed — только со ссылкой ref на пункт "
        "РО-N выше. «Мелочей» нет: неразрешённое отличие — нарушение. Отличий нет — пустой "
        "список. Отчёт этапа сдавать не нужно.",
    ]
    return "\n".join(lines)


def _off(reason: str) -> CheckOutcome:
    return CheckOutcome(
        check=OFF_ID,
        title="Дизайн-ревью",
        passed=True,
        detail=reason,
        artifacts={"kind": "design_review", "state": "not_connected"},
    )


async def run_design_reviews(daemon, task, outcomes, project_root, cfg) -> list[CheckOutcome]:
    """Строки дизайн-ревью к свежей пачке; [] — визуальных сверок для ревью нет."""
    targets = [o for o in outcomes if _qualifies(o)]
    if not targets or not project_root:
        return []
    declared = await _declared_targets(daemon, task, project_root)
    if declared is not None and "*" not in declared:
        targets = [o for o in targets if o.check in declared]
    if not targets:
        return []
    from usecase.attachment.refs import current_attachment_refs

    async with daemon._maker() as s:
        reviewer = await _reviewer(s)
        if reviewer is None or getattr(daemon, "runner", None) is None:
            return [
                _off(
                    "дизайн-ревью не подключено: агенту «Дизайн-ревьюер» не назначено "
                    "подключение с моделью, понимающей изображения"
                )
            ]
        provider = await daemon._provider_for(s, reviewer[0])
        skill_md = await daemon._registry_skills_md(s, [SKILL])
        fresh = (
            await s.execute(sa.select(type(task)).where(type(task).id == task.id))
        ).scalar_one()
        story = await s.get(type(task), fresh.story_id) if fresh.story_id else None
        atts = await _attachments(s, fresh)
        refs = await current_attachment_refs(s, fresh)
    allowed = allowed_deviations(
        (fresh.code, fresh.description_md), *([(story.code, story.description_md)] if story else [])
    )
    out: list[CheckOutcome] = []
    for o in targets:
        out.append(
            await _review_one(
                daemon,
                fresh,
                o,
                Path(project_root),
                provider,
                skill_md,
                atts,
                refs,
                allowed,
                cfg,
                declared,
            )
        )
    return out


async def _review_one(
    daemon, task, o, root, provider, skill_md, atts, refs, allowed, cfg, declared
) -> CheckOutcome:
    from daemon.runner.agent_runner import RunRequest

    started = time.monotonic()
    art = o.artifacts or {}
    run_dir = (root / art.get("report", "")).parent
    check_id = f"{DESIGN_REVIEW_PREFIX}{o.check}"[:32]
    title = (declared or {}).get(o.check) or (declared or {}).get("*") or f"Дизайн-ревью: {o.title}"
    concept = _copy_concept(atts, refs, run_dir)
    md = _input_md(o, art, run_dir, root, atts, concept, allowed, task.code)
    (run_dir / "design-review-input.md").write_text(md, encoding="utf-8")
    log: list[dict] = []
    texts: list[str] = []
    usage: dict = {}

    async def on_event(kind, text=None, data=None):
        if kind == "usage" and data:
            usage.update({k: int(data.get(k, 0) or 0) for k in ("input", "output", "cache")})
        elif kind == "thinking" and text:
            texts.append(text)
        elif kind == "tool":
            log.append({"tool": text, "input": (data or {}).get("input")})

    async def never_stop() -> bool:
        return False

    req = RunRequest(
        task_code=task.code,
        context_md=md,
        persona=f"{REVIEWER} — оценка вида по снимкам",
        cwd_path=str(run_dir),
        provider=provider,
        allowed_tools=("Read",),
        skills_md=tuple(skill_md),
        max_turns=int(cfg.get("design_review.max_turns") or 60),
        timeouts={
            "start": int(cfg.get("daemon.timeout_start_seconds") or 300),
            "work": int(cfg.get("design_review.timeout_seconds") or 900),
        },
        read_full_max_lines=100_000,  # крепит хук чтения: за пределы каталога отчёта нельзя
        on_event=on_event,
        stop_requested=never_stop,
    )
    req.read_root = str(run_dir)  # type: ignore[attr-defined]
    try:
        report = await daemon.runner.run(req)
        text = "\n".join(texts + [report.raw or "", report.summary_md or ""])
    except Exception as err:  # noqa: BLE001 — сбой ревью — неизвестность, не падение пачки
        text, report = "", None
        log.append({"error": str(err)[:300]})
    (run_dir / "design-review-log.json").write_text(
        json.dumps({"tools": log, "usage": usage}, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    diffs = parse_verdict(text, allowed)
    base_art = {
        "kind": "design_review",
        "target": o.check,
        "log": str((run_dir / "design-review-log.json").relative_to(root)),
        "input": str((run_dir / "design-review-input.md").relative_to(root)),
        "allowed": allowed,
        "tokens": usage,
    }
    duration = int((time.monotonic() - started) * 1000)
    if diffs is None:
        return CheckOutcome(
            check=check_id,
            title=title,
            passed=False,
            unknowns=["дизайн-ревью: ответ не разобран — нет блока design-review"],
            duration_ms=duration,
            artifacts={**base_art, "state": "error"},
        )
    violations = [d for d in diffs if d["verdict"] == "violation"]
    lines = [f"Нарушений: {len(violations)}, разрешено постановкой: {len(diffs) - len(violations)}"]
    lines += [
        f"- {d['screen']}: {d['place']} — эталон: {d['reference']}; сервис: {d['service']}"
        for d in violations[:12]
    ]
    return CheckOutcome(
        check=check_id,
        title=title,
        passed=not violations,
        detail="\n".join(lines)[:1500],
        duration_ms=duration,
        artifacts={**base_art, "state": "done", "differences": diffs},
    )

"""Проверки, которым нужен стенд, без паспорта проверки проекта (СТ FNR-22
4.2.1 п. 5): области e2e/visual/story дают неизвестность «нет паспорта
проверки проекта» — переход по ним не проходит молча."""

from __future__ import annotations

from pathlib import Path

from infrastructure.passport import PASSPORT_SCOPES, passport_problem

from daemon.checks import CheckDef, CheckOutcome, changed_files, run_checks, select_checks


def passport_unknown(defn: CheckDef, problem: str) -> CheckOutcome:
    return CheckOutcome(check=defn.id, title=defn.title, passed=False, unknowns=[problem])


async def run_checks_with_passport(
    defs: list[CheckDef],
    project_root: str | Path | None,
    cwd: Path,
    status_key: str,
    status_kind: str | None,
    default_timeout: int,
    has_gate: bool = False,
    profile: str | None = None,
    base_branch: str | None = None,
    att_refs: dict | None = None,
    kind_ctx=None,
    budget=None,
) -> list[CheckOutcome]:
    needs_stand = [d for d in defs if d.scope in PASSPORT_SCOPES]
    problem = passport_problem(project_root) if needs_stand else None
    runnable = [d for d in defs if not problem or d.scope not in PASSPORT_SCOPES]
    out = (
        await run_checks(
            runnable,
            cwd,
            status_key,
            status_kind,
            default_timeout,
            has_gate,
            profile=profile,
            base_branch=base_branch,
            att_refs=att_refs,
            kind_ctx=kind_ctx,
            budget=budget,
        )
        if runnable
        else []
    )
    if not problem:
        return out
    changed = await changed_files(cwd, base_branch) if any(d.paths for d in needs_stand) else None
    chosen = select_checks(
        needs_stand,
        status_key,
        status_kind,
        default_timeout,
        has_gate,
        profile=profile,
        changed=changed,
    )
    return out + [passport_unknown(d, problem) for d, _timeout in chosen]

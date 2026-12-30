"""FNR-22 4.3.2 (Т12): вид проверки «визуальная сверка» — декларация, исполнитель
node вне сессий агентов, неизвестности, отчёт со снимками, без пере-использования.

Браузерные сценарии (AC-4.3.2.1 самопроверка, провал на изменённой копии)
требуют node + playwright + браузер: без них — skip с причиной."""

from __future__ import annotations

import json
import os
import shutil
import socket
from pathlib import Path

import pytest
import sqlalchemy as sa
from repository.models import TaskCheck
from usecase.attachment.refs import AttRef
from usecase.task.gates import latest_batch_verdict

from daemon.acceptance import parse_story_acceptance
from daemon.checks import (
    COMPARISON_IN_PROJECT,
    NO_REUSE_SCOPES,
    REJECTED_KIND,
    CheckDef,
    load_checks,
    run_checks,
    select_checks,
)
from daemon.visual.runner import KindContext, passport_view, run_visual_check, summary_text

ROOT = Path(__file__).resolve().parents[2]
PW_LOCAL = ROOT / "frontend" / "node_modules" / "playwright-core"
MAC_CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

PAGE = """<!doctype html><html><head><meta charset="utf-8"><style>
body{font-family:Arial;margin:0;background:#fff}.head{padding:12px 16px;background:#dde;color:#123}
.title{font-size:20px;font-weight:600}.card{margin:16px;padding:8px;border-radius:6px;
background:#cfe;width:300px}</style></head><body><div class="head"><span class="title">
Задача AH-1</span></div><div class="card" data-role="card">Карточка <button>Подтвердить</button>
</div></body></html>"""


def _browser_ready() -> str | None:
    if not shutil.which("node"):
        return "нет node"
    if not (os.environ.get("VC_PLAYWRIGHT") or PW_LOCAL.is_dir()):
        return "нет playwright-core (frontend/node_modules или VC_PLAYWRIGHT)"
    if not (
        os.environ.get("VC_CHROME")
        or MAC_CHROME.exists()
        or Path("/root/.cache/ms-playwright").is_dir()
    ):
        return "нет браузера (VC_CHROME, Google Chrome или кэш playwright)"
    return None


@pytest.fixture
def pw_env(monkeypatch):
    why = _browser_ready()
    if why:
        pytest.skip(f"браузерная сверка недоступна в окружении теста: {why}")
    if not os.environ.get("VC_PLAYWRIGHT") and PW_LOCAL.is_dir():
        monkeypatch.setenv("VC_PLAYWRIGHT", str(PW_LOCAL))


def _ref_site(tmp_path: Path, html: str = PAGE, name: str = "ref") -> Path:
    d = tmp_path / name
    d.mkdir()
    (d / "index.html").write_text(html, "utf-8")
    return d


def _visual_def(**spec) -> CheckDef:
    base = {
        "scenarios": [{"id": "main", "ref": "#m", "svc": "#m", "wait": ".card"}],
        "elements": [{"name": "заголовок", "ref": ".title"}, {"name": "карточка", "ref": ".card"}],
    }
    base.update(spec)
    return CheckDef(
        id="visual-main",
        title="Сверка с эталоном",
        cmd="<visual>",
        kind="visual",
        scope="visual",
        spec=base,
        timeout_sec=180,
    )


def _ctx(tmp_path: Path, refs=None, passport=None) -> KindContext:
    return KindContext(
        task_code="AH-9",
        project_root=str(tmp_path),
        att_refs=refs or {},
        passport=passport
        or {"present": True, "viewports": [800], "themes": ["light"], "web": None},
    )


def _comparison_decl(tmp_path: Path) -> None:
    (tmp_path / ".harness").mkdir()
    (tmp_path / ".harness" / "checks.json").write_text(
        json.dumps(
            {
                "checks": [
                    {"id": "build", "cmd": "true"},
                    {
                        "id": "vis",
                        "kind": "visual",
                        "title": "Сверка с прототипом",
                        "reference": "{att:proto}/index.html",
                        "scenarios": [{"id": "board", "ref": "#board"}],
                        "paths": ["src/**"],
                        "pixel_threshold": 0.02,
                        "statuses": ["in_testing"],
                    },
                    {"id": "dr", "kind": "design_review", "targets": ["vis"]},
                    {"id": "odd", "kind": "telepathy", "cmd": "true"},
                ]
            }
        ),
        "utf-8",
    )


def test_project_list_rejects_comparison_kinds(tmp_path):
    """Решение владельца 30.12: сверка с макетом в общем списке проекта не
    исполняется — запись становится строкой rejected с понятной причиной."""
    _comparison_decl(tmp_path)
    defs = {d.id: d for d in load_checks(tmp_path)}
    assert set(defs) == {"build", "vis", "dr"}
    assert defs["build"].kind == "cmd"
    for cid in ("vis", "dr"):
        d = defs[cid]
        assert d.kind == REJECTED_KIND and d.spec["reason"] == COMPARISON_IN_PROJECT
        assert "reference" not in d.spec
    assert defs["vis"].scope == "visual" and defs["vis"].statuses == ("in_testing",)
    assert defs["vis"].spec["declared_kind"] == "visual"


async def test_rejected_row_is_red_and_other_checks_still_run(tmp_path):
    _comparison_decl(tmp_path)
    out = await run_checks(load_checks(tmp_path), tmp_path, "in_testing", "acceptance", 60)
    by_id = {o.check: o for o in out}
    assert set(by_id) == {"build", "vis", "dr"}
    assert by_id["build"].passed
    for cid in ("vis", "dr"):
        assert not by_id[cid].passed and by_id[cid].unknowns == [COMPARISON_IN_PROJECT]
    assert by_id["vis"].title == "Сверка с прототипом"
    assert not (tmp_path / ".harness" / "reports").exists(), "сверка не запускалась"


def test_acceptance_loader_keeps_comparison_kinds(tmp_path):
    _comparison_decl(tmp_path)
    defs = {d.id: d for d in load_checks(tmp_path, allow_comparison=True)}
    assert set(defs) == {"build", "vis", "dr"}
    assert defs["build"].kind == "cmd" and defs["build"].spec == {}
    vis = defs["vis"]
    assert vis.kind == "visual" and vis.scope == "visual" and vis.scope in NO_REUSE_SCOPES
    assert vis.spec["reference"] == "{att:proto}/index.html" and vis.spec["pixel_threshold"] == 0.02
    assert defs["dr"].spec["targets"] == ["vis"]


def test_story_acceptance_keeps_comparison_kinds():
    spec = parse_story_acceptance(
        "AH-9",
        json.dumps(
            {
                "checks": [
                    {
                        "id": "vis",
                        "kind": "visual",
                        "reference": "{att:proto}/index.html",
                        "scenarios": [{"id": "a"}],
                        "tasks": ["AH-10"],
                    }
                ]
            }
        ),
    )
    (vis,) = spec.checks
    assert vis.id == "acc-vis" and vis.kind == "visual" and spec.tasks["acc-vis"] == ("AH-10",)


def test_paths_filter_does_not_skip_visual():
    """AC-4.3.2.4 / п.6: фильтр изменённых путей к визуальной сверке не применяется."""
    vis = CheckDef(
        id="v",
        title="v",
        cmd="<visual>",
        kind="visual",
        scope="visual",
        paths=("frontend/**",),
        statuses=("in_testing",),
    )
    cmd = CheckDef(id="c", title="c", cmd="true", paths=("frontend/**",), statuses=("in_testing",))
    chosen = select_checks([vis, cmd], "in_testing", "acceptance", changed={"backend/x.py"})
    assert [d.id for d, _t in chosen] == ["v"]


async def test_run_checks_visual_without_context_is_unknown(tmp_path):
    out = await run_checks([_visual_def(reference="x")], tmp_path, "in_testing", "acceptance", 60)
    assert len(out) == 1 and not out[0].passed
    assert "нет контекста" in out[0].unknowns[0]


async def test_design_review_defs_are_not_run_in_batch(tmp_path):
    dr = CheckDef(
        id="dr",
        title="dr",
        cmd="<design_review>",
        kind="design_review",
        scope="visual",
        statuses=("in_testing",),
    )
    assert await run_checks([dr], tmp_path, "in_testing", "acceptance", 60) == []


async def test_missing_attachment_and_reference_unknown(tmp_path):
    out = await run_visual_check(
        _visual_def(reference="{att:proto}/index.html"), tmp_path, 60, _ctx(tmp_path)
    )
    assert not out.passed and "нет вложения {att:proto}" in out.unknowns[0]
    out = await run_visual_check(
        _visual_def(reference="nope/index.html"), tmp_path, 60, _ctx(tmp_path)
    )
    assert "эталон недоступен" in out.unknowns[0]


async def test_reference_attachment_must_be_marked(tmp_path):
    """Эталон — только вложение с отметкой «Это эталон» (её ставит человек)."""
    site = _ref_site(tmp_path)
    refs = {"proto": AttRef(name="proto", path=str(site), version=1, is_reference=False)}
    out = await run_visual_check(
        _visual_def(reference="{att:proto}/index.html"), tmp_path, 60, _ctx(tmp_path, refs)
    )
    assert not out.passed and out.artifacts == {"kind": "visual", "state": "unknown"}
    assert "«proto» не отмечено как эталон" in out.unknowns[0]


async def test_picture_reference_needs_prototype(tmp_path):
    """Макет-картинка не эталон сверки: нужен утверждённый веб-прототип."""
    pic_dir = tmp_path / "mock"
    pic_dir.mkdir()
    (pic_dir / "mock.png").write_bytes(b"\x89PNG\r\n")
    refs = {"mock": AttRef(name="mock", path=str(pic_dir), version=1, is_reference=True)}
    for reference in ("{att:mock}", "{att:mock}/mock.png"):
        out = await run_visual_check(
            _visual_def(reference=reference), tmp_path, 60, _ctx(tmp_path, refs)
        )
        assert not out.passed and "Эталон — картинка (mock.png)" in out.unknowns[0]
        assert "нужен утверждённый прототип" in out.unknowns[0]
    (pic_dir / "notes.txt").write_text("x", "utf-8")
    (pic_dir / "mock.png").unlink()
    out = await run_visual_check(
        _visual_def(reference="{att:mock}"), tmp_path, 60, _ctx(tmp_path, refs)
    )
    assert "нет веб-страницы (index.html)" in out.unknowns[0]


async def test_no_passport_is_unknown(tmp_path):
    """Ветвление 4.2.1 п.5: без паспорта визуальная сверка — неизвестность с причиной."""
    ref = _ref_site(tmp_path)
    ctx = _ctx(tmp_path, passport=passport_view(tmp_path))
    out = await run_visual_check(_visual_def(reference=str(ref)), tmp_path, 60, ctx)
    assert not out.passed and "нет паспорта проверки проекта" in out.unknowns[0]


def test_passport_view_reads_viewports_themes_and_web(tmp_path):
    (tmp_path / ".harness").mkdir()
    passport = {
        "start": "scripts/stand.sh up {code}",
        "stop": "scripts/stand.sh down {code}",
        "health": "",
        "viewports": [1280],
        "themes": ["light", "dark"],
        "env_file": ".env.stand.{code_lc}",
        "urls": {"web": "http://127.0.0.1:{env.WEB_PORT}", "api": "x"},
    }
    (tmp_path / ".harness" / "passport.json").write_text(json.dumps(passport), "utf-8")
    view = passport_view(tmp_path)
    assert view["present"] and view["viewports"] == [1280] and view["themes"] == ["light", "dark"]
    assert view["web"] == "http://127.0.0.1:{env.WEB_PORT}"  # без кода стенда порт неизвестен
    (tmp_path / ".env.stand.ah1").write_text("WEB_PORT=21014\n", "utf-8")
    assert passport_view(tmp_path, "AH-1")["web"] == "http://127.0.0.1:21014"
    (tmp_path / ".harness" / "passport.json").write_text(
        json.dumps({**passport, "auth": {"mode": "form", "password": "x"}}), "utf-8"
    )
    assert not passport_view(tmp_path, "AH-1")["present"]  # паспорт с секретом не принят


async def test_unresolved_stand_address_is_unknown(tmp_path):
    ref = _ref_site(tmp_path)
    ctx = _ctx(tmp_path, passport={"present": True, "web": "http://127.0.0.1:{web_port}"})
    out = await run_visual_check(_visual_def(reference=str(ref)), tmp_path, 60, ctx)
    assert "стенд задачи не поднят" in out.unknowns[0]


@pytest.mark.skipif(not shutil.which("node"), reason="нет node")
async def test_stand_down_is_unknown(tmp_path):
    """AC-4.3.2.3: стенд не поднят — неизвестность, а не провал и не успех."""
    ref = _ref_site(tmp_path)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    ctx = _ctx(tmp_path, passport={"present": True, "web": f"http://127.0.0.1:{port}"})
    out = await run_visual_check(_visual_def(reference=str(ref)), tmp_path, 60, ctx)
    assert not out.passed and out.unknowns, out
    assert "стенд не поднят" in out.unknowns[0]


async def test_attachment_reference_resolves_to_version(tmp_path, pw_env):
    """AC-4.3.2.1: сверка эталона с самим собой — 0% и «пройдена»; {att:} — путь версии,
    версия записана в артефакты; отчёт и три снимка на сценарий лежат в .harness/reports."""
    ref = _ref_site(tmp_path)
    data = tmp_path / "data.json"
    data.write_text(json.dumps({"routes": []}), "utf-8")
    refs = {"proto": AttRef(name="proto", path=str(ref), version=3, is_reference=True)}
    ctx = _ctx(tmp_path, refs=refs)
    defn = _visual_def(
        reference="{att:proto}/index.html", reference_data=str(data), service_dist=str(ref)
    )
    out = await run_visual_check(defn, tmp_path, 180, ctx)
    assert out.passed, (out.detail, out.unknowns)
    art = out.artifacts
    assert art["kind"] == "visual" and art["failed"] == 0 and art["pixelApplied"] is True
    assert art["attachments"] == {"proto": 3}
    sc = art["scenarios"][0]
    assert sc["pixelRatio"] == 0 and sc["pass"] and not sc["missing"] and not sc["mismatches"]
    for img in art["images"]:
        for key in ("ref", "svc", "diff"):
            assert img[key].startswith(".harness/reports/AH-9/visual-main/")
            assert (tmp_path / img[key]).is_file()
    assert (tmp_path / art["report"]).is_file()


async def test_changed_service_fails_with_discrepancies(tmp_path, pw_env):
    ref = _ref_site(tmp_path)
    svc = _ref_site(
        tmp_path,
        PAGE.replace("font-size:20px", "font-size:24px").replace("width:300px", "width:480px"),
        name="svc",
    )
    data = tmp_path / "data.json"
    data.write_text(json.dumps({"routes": []}), "utf-8")
    defn = _visual_def(reference=str(ref), reference_data=str(data), service_dist=str(svc))
    out = await run_visual_check(defn, tmp_path, 180, _ctx(tmp_path))
    assert not out.passed and not out.unknowns
    assert "РАСХОЖДЕНИЯ" in out.detail and "заголовок: font-size 20px → 24px" in out.detail
    sc = out.artifacts["scenarios"][0]
    assert {m["element"] for m in sc["mismatches"]} == {"заголовок", "карточка"}
    run_dir = (tmp_path / out.artifacts["report"]).parent
    assert (run_dir / "retry" / "report.json").is_file()  # провал — только при двух красных


def test_summary_text_names_worst_scenarios():
    report = {
        "pixelApplied": True,
        "pixelThreshold": 0.01,
        "results": [
            {
                "id": "a",
                "theme": "light",
                "width": 1440,
                "pass": True,
                "pixelRatio": 0,
                "missing": [],
                "mismatches": [],
                "elements": 3,
                "pixelApplied": True,
            },
            {
                "id": "card",
                "theme": "light",
                "width": 1440,
                "pass": False,
                "pixelRatio": 0.2,
                "pixelApplied": True,
                "elements": 4,
                "missing": [".tk-head"],
                "mismatches": [
                    {
                        "element": ".tk-title",
                        "diffs": [{"prop": "width", "ref": "852px", "svc": "220px"}],
                    }
                ],
            },
        ],
    }
    text = summary_text(report)
    assert text.startswith("РАСХОЖДЕНИЯ: 1/2")
    assert (
        "card light-1440: 20.0%, нет 1/4 (.tk-head), стили 1; .tk-title: width 852px → 220px"
        in text
    )


async def test_daemon_reruns_story_visual_each_transition_and_records_artifacts(
    _test_db, tmp_path, pw_env
):
    """AC-4.3.2.4 (сверка — из проверок приёмки истории, решение 30.12): повторный
    переход без изменений кода исполняет сверку заново; строка пачки несёт
    artifacts; дизайн-ревью без подключения — пометка, которая не держит переход."""
    from repository.models import Task, User

    from daemon.runner import agent_runner as ar
    from daemon.runner.reservation import release_reservation
    from daemon.scheduler.scheduler import Daemon
    from tests.daemon.test_fnr22_acceptance import _commit_all, _git
    from tests.daemon.test_fnr22_acceptance_flow import _story_setup
    from tests.daemon.test_fnr22_reuse import _latest_batch
    from tests.daemon.test_oracles_flow import _reserve

    maker, agent_id, code, story_code, story_branch, root = await _story_setup(
        _test_db, tmp_path, "in_testing"
    )
    site = _ref_site(tmp_path, name="site")
    data = tmp_path / "data.json"
    data.write_text(json.dumps({"routes": []}), "utf-8")
    decl = {
        "checks": [
            {
                "id": "vis",
                "kind": "visual",
                "title": "Вид",
                "tasks": [code],
                "reference": str(site),
                "reference_data": str(data),
                "service_dist": str(site),
                "timeout_sec": 180,
                "scenarios": [{"id": "main", "ref": "#m", "wait": ".card"}],
                "elements": [{"ref": ".title"}],
            }
        ]
    }
    _git(root, "checkout", "-q", story_branch)
    (root / ".harness" / "acceptance" / story_code / "checks.json").write_text(
        json.dumps(decl, ensure_ascii=False), "utf-8"
    )
    _commit_all(root, "сверка с макетом — в проверках приёмки")
    _git(root, "checkout", "-q", "main")
    (root / ".harness").mkdir(exist_ok=True)
    (root / ".harness" / "passport.json").write_text(
        json.dumps(
            {
                "start": "true",
                "stop": "true",
                "health": "",
                "urls": {"web": "http://127.0.0.1:9"},
                "viewports": [800],
                "themes": ["light"],
            }
        ),
        "utf-8",
    )
    child_wt = tmp_path / "child-wt"
    _git(root, "worktree", "add", "-q", str(child_wt), f"task/{code}")
    daemon = Daemon(maker, runner=None)
    async with maker() as s:
        await s.execute(sa.text("UPDATE agent_profile SET connection_id = NULL"))
        await s.commit()
    for _ in range(2):
        async with maker() as s:
            task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
            run_id = await _reserve(s, task, agent_id)
            agent = await s.get(User, agent_id)
        report = ar.RunReport(status="success", summary_md="проверено")
        await daemon._after_run(task, agent, report, run_id, str(child_wt), "in_testing", {})
        async with maker() as s:
            await release_reservation(s, task.id, run_id)
    runs = list((root / ".harness" / "reports" / code / "acc-vis").iterdir())
    assert len(runs) == 2  # сверка исполнена на каждом переходе
    batch = dict(await _latest_batch(maker, code))
    assert set(batch) == {"acc-vis", "dr-off"}
    async with maker() as s:
        row = (
            await s.execute(
                sa.select(TaskCheck)
                .where(TaskCheck.check == "acc-vis")
                .order_by(TaskCheck.created_at.desc())
                .limit(1)
            )
        ).scalar_one()
        assert row.passed and row.artifacts["kind"] == "visual"
        assert row.artifacts["images"][0]["diff"].endswith("-diff.png")
        verdict, _ids = await latest_batch_verdict(s, row.task_id)
        assert verdict == "green"


async def test_visual_context_survives_attachment_refresh_failure(_test_db, monkeypatch):
    """Сбой снятия версий вложений не срывает пачку: контекст с проблемой-неизвестностью."""
    import usecase.attachment.refresh as refresh
    from repository.models import Task

    from daemon.visual.runner import visual_context
    from tests.daemon.test_heartbeat_retry import _maker, _ready_task

    async def boom(session, task):
        raise OSError("диск недоступен")

    monkeypatch.setattr(refresh, "prepare_for_check", boom)
    _agent, code = await _ready_task(_test_db, status="in_testing")
    async with _maker(_test_db)() as s:
        task = (await s.execute(sa.select(Task).where(Task.code == code))).scalar_one()
        ctx = await visual_context(s, task, "/tmp")
    assert ctx is not None and ctx.att_refs == {}
    assert "версии вложений не сняты" in ctx.problems[0]

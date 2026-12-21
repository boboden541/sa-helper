"""FNR-21 Волна 2: упрощение flow (удаление этапов-подготовщиков с сохранением
обязательного in_testing), чистка матрицы назначений и порядка alias-колонок.

Идемпотентная миграция данных:
- На пустой БД (до seed_dev) является безопасным no-op (свежий seed публикует
  уже обновлённые пресеты common_task/bug/qa_task).
- На действующей БД (живой стенд):
  1. Для common_task/bug/qa_task публикует новую текущую flow_version без
     статусов review_ready и qa_ready, сохраняя любые пользовательские статусы
     и рёбра (например common_task.zaversheno / done → zaversheno), с прямыми
     рёбрами in_progress → in_review → in_testing → done (common_task),
     in_progress → in_testing → done (bug) и безусловным auto-входом из todo.
  2. Если в review_ready/qa_ready остались открытые задачи — мягко переводит
     их в in_review / in_testing с записью в хронику и обновляет flow_version_id
     открытых задач.
  3. Снимает устаревшие назначения подготовщиков из assignment для common_task,
     bug и qa_task (story и analyse_task НЕ трогаются).
  4. Наводит порядок в alias_column: привязывает todo у common_task/bug/qa_task
     к колонке «К работе», удаляет осиротевшие колонки без ссылок и выстраивает
     монотонные позиции 1..N без дублей.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-21
"""

from __future__ import annotations

import json
import uuid

import sqlalchemy as sa
from alembic import op

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

# Канонический порядок колонок доски (FNR-21 FR-1.2): без дублей позиций
_COLUMN_ORDER = [
    "Бэклог",
    "На рассмотрении",
    "К работе",
    "Декомпозиция",
    "В работе",
    "На ревью",
    "На тестировании",
    "Готово",
    "Отменено",
    "Заблокировано",
    "Завершено",
    "Постановка задачи",
    "Аудит кода",
    "Концепты решения",
    "Дебаты",
    "Системные требования",
    "Ревью спецификации",
    "На утверждении",
]


def _ensure_todo_column(conn) -> str:
    row = conn.execute(
        sa.text("SELECT id FROM alias_column WHERE label = 'К работе' LIMIT 1")
    ).first()
    if row is not None:
        return str(row[0])
    cid = str(uuid.uuid4())
    conn.execute(
        sa.text(
            "INSERT INTO alias_column (id, label, color, position) "
            "VALUES (:id, 'К работе', '#4c8dff', 3)"
        ),
        {"id": cid},
    )
    return cid


def _simplify_type_flow(conn, type_key: str, todo_col_id: str) -> None:
    """Публикует новую версию flow для common_task / bug / qa_task, если
    текущая версия ещё содержит review_ready/qa_ready или agent-подготовку на todo."""
    tt = conn.execute(
        sa.text("SELECT id FROM task_type WHERE key = :k LIMIT 1"), {"k": type_key}
    ).first()
    if tt is None:
        return
    tt_id = str(tt[0])

    fv = conn.execute(
        sa.text(
            "SELECT id, version, created_by FROM flow_version "
            "WHERE task_type_id = :t AND is_current = true AND is_published = true "
            "ORDER BY version DESC LIMIT 1"
        ),
        {"t": tt_id},
    ).first()
    if fv is None:
        return
    old_fv_id, created_by = str(fv[0]), fv[2]

    statuses = (
        conn.execute(
            sa.text(
                "SELECT status_key, label, stage_desc, checklist_gate, is_entry, "
                "is_terminal, is_blocking, alias_column_id, kind, behaviors, position "
                "FROM flow_status WHERE flow_version_id = :fv "
                "ORDER BY position NULLS LAST, status_key"
            ),
            {"fv": old_fv_id},
        )
        .mappings()
        .all()
    )
    transitions = (
        conn.execute(
            sa.text(
                "SELECT from_status, to_status, runner, display, cond_checklist, "
                'cond_links, cond_artifact, rule_code, "when" '
                "FROM flow_transition WHERE flow_version_id = :fv"
            ),
            {"fv": old_fv_id},
        )
        .mappings()
        .all()
    )

    status_keys = {s["status_key"] for s in statuses}
    todo_target = "in_testing" if type_key == "qa_task" else "in_progress"
    has_old_prep = bool(status_keys & {"review_ready", "qa_ready"})
    has_agent_todo = any(
        tr["from_status"] == "todo"
        and tr["to_status"] == todo_target
        and tr["runner"] not in ("auto", "auto_or_agent")
        for tr in transitions
    )
    if not has_old_prep and not has_agent_todo:
        return

    remove_keys = (
        {"review_ready", "qa_ready"}
        if type_key == "common_task"
        else ({"qa_ready"} if type_key == "bug" else set())
    )
    new_fv_id = str(uuid.uuid4())
    # Новая версия = max по ВСЕМ версиям типа + 1: неопубликованные черновики
    # (is_published=false) тоже занимают номер по uq_flow_version.
    next_ver = conn.execute(
        sa.text("SELECT coalesce(max(version), 0) + 1 FROM flow_version WHERE task_type_id = :t"),
        {"t": tt_id},
    ).scalar_one()
    conn.execute(
        sa.text(
            "UPDATE flow_version SET is_current = false "
            "WHERE task_type_id = :t AND is_current = true"
        ),
        {"t": tt_id},
    )
    conn.execute(
        sa.text(
            "INSERT INTO flow_version (id, task_type_id, version, is_current, "
            "is_published, created_by) "
            "VALUES (:id, :t, :v, true, true, :cb)"
        ),
        {"id": new_fv_id, "t": tt_id, "v": next_ver, "cb": created_by},
    )

    pos = 0
    for st in statuses:
        sk = st["status_key"]
        if sk in remove_keys:
            continue
        alias_id = todo_col_id if sk == "todo" else st["alias_column_id"]
        label = "К работе" if sk == "todo" else st["label"]
        conn.execute(
            sa.text(
                "INSERT INTO flow_status (id, flow_version_id, status_key, label, "
                "stage_desc, checklist_gate, is_entry, is_terminal, is_blocking, "
                "alias_column_id, kind, behaviors, position) "
                "VALUES (:id, :fv, :sk, :lb, :sd, :cg, :en, :tm, :bl, :ac, :kd, "
                "CAST(:bh AS jsonb), :pos)"
            ),
            {
                "id": str(uuid.uuid4()),
                "fv": new_fv_id,
                "sk": sk,
                "lb": label,
                "sd": st["stage_desc"],
                "cg": st["checklist_gate"],
                "en": st["is_entry"],
                "tm": st["is_terminal"],
                "bl": st["is_blocking"],
                "ac": str(alias_id) if alias_id else None,
                "kd": st["kind"],
                "bh": json.dumps(list(st["behaviors"] or [])),
                "pos": pos,
            },
        )
        pos += 1

    # Перестраиваем рёбра, сохраняя все пользовательские (например done → zaversheno)
    seen_edges: set[tuple[str, str]] = set()
    for tr in transitions:
        frm, to = tr["from_status"], tr["to_status"]
        if frm in remove_keys:
            continue
        if to == "review_ready" and "in_review" in status_keys:
            to = "in_review"
        elif to == "qa_ready" and "in_testing" in status_keys:
            to = "in_testing"
        if to in remove_keys or (frm, to) in seen_edges:
            continue
        seen_edges.add((frm, to))
        runner = tr["runner"]
        cond_cl = tr["cond_checklist"]
        display = tr["display"]
        if frm == "todo" and to == todo_target:
            runner = "auto_or_agent"
            cond_cl = False
            display = "Автоматически (взятие в работу)"
        conn.execute(
            sa.text(
                "INSERT INTO flow_transition (id, flow_version_id, from_status, to_status, "
                'runner, display, cond_checklist, cond_links, cond_artifact, rule_code, "when") '
                "VALUES (:id, :fv, :fr, :to, :rn, :dp, :cc, :cl, :ca, :rc, CAST(:wh AS jsonb))"
            ),
            {
                "id": str(uuid.uuid4()),
                "fv": new_fv_id,
                "fr": frm,
                "to": to,
                "rn": runner,
                "dp": display,
                "cc": cond_cl,
                "cl": tr["cond_links"],
                "ca": tr["cond_artifact"],
                "rc": tr["rule_code"],
                "wh": json.dumps(list(tr["when"] or [])),
            },
        )

    # Переводим открытые задачи, если какие-то оказались в удалённых prep-статусах
    for old_st, new_st in (("review_ready", "in_review"), ("qa_ready", "in_testing")):
        if old_st not in remove_keys:
            continue
        moved = conn.execute(
            sa.text(
                "UPDATE task SET status_key = :ns, flow_version_id = :fv "
                "WHERE task_type_id = :t AND status_key = :os RETURNING id"
            ),
            {"ns": new_st, "fv": new_fv_id, "t": tt_id, "os": old_st},
        ).all()
        for (tid,) in moved:
            conn.execute(
                sa.text(
                    "INSERT INTO chronicle (id, task_id, event_type, author_kind, "
                    "rule_code, message) "
                    "VALUES (:id, :tid, 'transition', 'auto', 'FNR21_FLOW', :msg)"
                ),
                {
                    "id": str(uuid.uuid4()),
                    "tid": str(tid),
                    "msg": f"Миграция FNR-21: статус «{old_st}» убран → «{new_st}»",
                },
            )

    # Нетерминальные задачи этого типа получают новую версию flow
    conn.execute(
        sa.text(
            "UPDATE task SET flow_version_id = :fv "
            "WHERE task_type_id = :t AND status_key NOT IN ('done', 'canceled', 'zaversheno')"
        ),
        {"fv": new_fv_id, "t": tt_id},
    )


def _clean_assignments(conn) -> None:
    """Снимает устаревшие назначения подготовщиков для common_task/bug/qa_task."""
    removals = [
        ("common_task", ("todo", "review_ready", "qa_ready")),
        ("bug", ("todo", "qa_ready")),
        ("qa_task", ("todo",)),
    ]
    for type_key, statuses in removals:
        conn.execute(
            sa.text(
                "DELETE FROM assignment a USING task_type tt "
                "WHERE a.task_type_id = tt.id AND tt.key = :k "
                "AND a.status_key = ANY(:sts)"
            ),
            {"k": type_key, "sts": list(statuses)},
        )


def _tidy_alias_columns(conn) -> None:
    """Удаляет колонки с 0 ссылок и перенумеровывает позиции 1..N без дублей."""
    conn.execute(
        sa.text(
            "DELETE FROM alias_column ac WHERE NOT EXISTS ("
            "SELECT 1 FROM flow_status fs WHERE fs.alias_column_id = ac.id)"
        )
    )
    cols = conn.execute(
        sa.text("SELECT id, label, position FROM alias_column ORDER BY position, label")
    ).all()
    if not cols:
        return
    rank = {lbl: idx for idx, lbl in enumerate(_COLUMN_ORDER)}
    ordered = sorted(cols, key=lambda r: (rank.get(r[1], 1000 + int(r[2] or 0)), r[1]))
    for pos, (cid, _label, _old_pos) in enumerate(ordered, start=1):
        conn.execute(
            sa.text("UPDATE alias_column SET position = :p WHERE id = :id"),
            {"p": pos, "id": str(cid)},
        )


def upgrade() -> None:
    conn = op.get_bind()
    has_types = conn.execute(sa.text("SELECT count(*) FROM task_type")).scalar_one()
    if not has_types:
        return  # чистая БД до seed_dev: пресеты уже актуальны
    todo_col_id = _ensure_todo_column(conn)
    for tk in ("common_task", "bug", "qa_task"):
        _simplify_type_flow(conn, tk, todo_col_id)
    _clean_assignments(conn)
    _tidy_alias_columns(conn)


def downgrade() -> None:
    # Миграция данных (публикация новой flow_version): откат схемы не требуется,
    # прежние flow_version сохранены в БД.
    pass

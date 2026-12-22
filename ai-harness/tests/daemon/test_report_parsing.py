"""Парсер отчёта агента: скобки в тексте, невалидный JSON, неизвестный статус."""

from __future__ import annotations

import json

from daemon.runner.agent_runner import parse_report


def test_valid_report_at_end_with_braces_in_prose():
    text = "Погоди {не парси это}\nИтог: готово. Summary mentions {odd braces}\n" + json.dumps(
        {
            "status": "success",
            "summary_md": "готово",
            "proposed_transition": {"to": "review", "reason": "ok"},
            "comments": ["коммит 1", ""],
        }
    )
    report = parse_report(text)
    assert report.status == "success"
    assert report.proposed_transition == {"to": "review", "reason": "ok"}
    assert report.comments == ["коммит 1"]


def test_nested_json_and_checklist_updates():
    raw = {
        "status": "failed",
        "summary_md": "тесты упали",
        "checklist_updates": [
            {"checklist_kind": "developer", "item_position": 1, "new_status": "failed"},
            {"checklist_kind": "developer", "text": "новый пункт", "new_status": "todo"},
            "мусор",
        ],
        "questions": ["что делать?", 42],
    }
    report = parse_report("до отчёта {скобка\n" + json.dumps(raw))
    assert report.status == "failed"
    assert len(report.checklist_updates) == 2
    assert report.questions == ["что делать?"]


def test_invalid_json_falls_back_to_failed():
    report = parse_report("тут нет JSON вообще")
    assert report.status == "failed"
    assert "контракт" in report.summary_md


def test_unknown_status_rejected():
    text = json.dumps({"status": "victory", "summary_md": "я молодец"})
    report = parse_report(text)
    assert report.status == "failed"


def test_bad_transition_type_dropped():
    text = json.dumps({"status": "success", "summary_md": "ok", "proposed_transition": "review"})
    report = parse_report(text)
    assert report.status == "success"
    assert report.proposed_transition is None


def test_report_kind_outside_registry_dropped():
    """Чеклист-обновления с kind вне реестра отбрасываются уже в парсере
    (анализ 30.10.2026: произвольный kind влиял на чеклист-гейты)."""
    from daemon.runner.agent_runner import parse_report

    report = parse_report(
        '{"status": "success", "summary_md": "ок", '
        '"checklist_updates": ['
        '{"checklist_kind": "hacker", "item_position": 1, "new_status": "closed"},'
        '{"checklist_kind": "developer", "item_position": 2, "new_status": "closed"}]}'
    )
    kinds = [u["checklist_kind"] for u in report.checklist_updates]
    assert kinds == ["developer"]


def test_parse_report_tasks_create_valid():
    """tasks_create: валидные элементы сохраняются с полями
    title/description_md/priority/type_key (AH-194, AC-T1-1)."""
    raw = {
        "status": "success",
        "summary_md": "декомпозиция готова",
        "tasks_create": [
            {
                "title": "Правка доски: сохранить порядок колонок",
                "description_md": "## Что сделать\n- persist порядок в БД",
                "priority": "high",
                "type_key": "common_task",
            },
            # необязательные поля допустимо опускать
            {
                "title": "Проанализировать инцидент AH-185",
                "priority": "medium",
                "type_key": "analyse_task",
            },
        ],
    }
    report = parse_report(json.dumps(raw))
    assert len(report.tasks_create) == 2
    first, second = report.tasks_create
    assert first["title"] == "Правка доски: сохранить порядок колонок"
    assert first["description_md"] == "## Что сделать\n- persist порядок в БД"
    assert first["priority"] == "high"
    assert first["type_key"] == "common_task"
    assert second["title"] == "Проанализировать инцидент AH-185"
    assert "description_md" not in second
    assert second["priority"] == "medium"
    assert second["type_key"] == "analyse_task"


def test_parse_report_tasks_create_filters_garbage():
    """Мусор (строки, dict без title, пустой title) отфильтрован; лимит 20;
    строки обрезаются (title 200, description_md 8000)."""
    items: list = [
        "строка-мусор",
        42,
        {"description_md": "нет title"},
        {"title": ""},
        {"title": "   "},
    ]
    items += [{"title": f"Задача {i}"} for i in range(20)]
    items.append({"title": "за лимитом"})
    report = parse_report(
        json.dumps({"status": "success", "summary_md": "ок", "tasks_create": items})
    )
    assert len(report.tasks_create) == 20
    assert all(i["title"].startswith("Задача") for i in report.tasks_create)

    long = parse_report(
        json.dumps(
            {
                "status": "success",
                "summary_md": "ок",
                "tasks_create": [{"title": "Т" * 300, "description_md": "Д" * 9000}],
            }
        )
    )
    assert long.tasks_create[0]["title"] == "Т" * 200
    assert long.tasks_create[0]["description_md"] == "Д" * 8000

    # tasks_create не список (агент написал строку) — пусто, разбор не роняем
    broken = parse_report(
        json.dumps({"status": "success", "summary_md": "ок", "tasks_create": "создам позже"})
    )
    assert broken.tasks_create == []


def test_parse_report_tasks_create_tags():
    """AH-378: tags[] подзадачи — парсер сохраняет форму (список или голая
    строка), чужие типы отбрасывает; нормализацию (строки, дедуп, лимит 8)
    делает применяющая сторона — по образцу priority/type_key (AH-195)."""
    raw = {
        "status": "success",
        "summary_md": "декомпозиция готова",
        "tasks_create": [
            {"title": "Со списком", "tags": ["needs_e2e", "ui"]},
            {"title": "С голой строкой", "tags": "backend"},
            {"title": "С мусором", "tags": {"x": 1}},
            {"title": "Без тегов"},
        ],
    }
    report = parse_report(json.dumps(raw))
    assert report.tasks_create[0]["tags"] == ["needs_e2e", "ui"]
    assert report.tasks_create[1]["tags"] == "backend", "голая строка сохраняется формой"
    assert "tags" not in report.tasks_create[2], "tags не список и не строка — поле отброшено"
    assert "tags" not in report.tasks_create[3], "нет tags — ключ не появляется"


def test_report_contract_forbids_auto_edge_proposals():
    """Контракт описывает tasks_create и семантику auto-ребра: предложение
    перехода по `runner=auto` не нужно — автозеркало выполнит его после
    отчёта, предложение принимается без отказа и без сжигания попытки
    (AH-194, AC-T1-2; решения владельца 22.12 — тупик AH-374)."""
    from daemon.runner.agent_runner import REPORT_CONTRACT

    assert "tasks_create" in REPORT_CONTRACT
    assert "runner=auto" in REPORT_CONTRACT
    assert "Автоматически" in REPORT_CONTRACT
    assert "автозеркало" in REPORT_CONTRACT
    assert "проигнорировано" in REPORT_CONTRACT


def test_handoff_md_field_parsed_and_bad_type_dropped():
    """Поле handoff_md (СТ FNR_17 §4.3.3): непустая строка разбирается строгим
    парсером; битое значение (не строка/пустая) отбрасывается без падения."""
    report = parse_report(
        json.dumps(
            {"status": "success", "summary_md": "ок", "handoff_md": "# Передача\n- что осталось"}
        )
    )
    assert report.handoff_md == "# Передача\n- что осталось"

    for bad in (42, "", "   ", None):
        report = parse_report(
            json.dumps({"status": "failed", "summary_md": "ок", "handoff_md": bad})
        )
        assert report.handoff_md is None


def test_lenient_parser_does_not_extract_handoff_md():
    """Мягкий парсер поле handoff_md НЕ извлекает — тот же принцип, что для
    claims/tasks_create: при регэксп-разборе битого JSON документ целиком
    лучше составить демону из фактов, чем сохранить обрывок."""
    broken = (
        '{"status": "failed", "summary_md": "обрыв", "handoff_md": "# Документ\\nнезакрытая кавычка'
    )
    report = parse_report(broken)
    assert report.status == "failed"
    assert report.handoff_md is None


def test_report_contract_documents_handoff_md_rule():
    """Контракт описывает handoff_md и правило: заполнять только при остановке
    прогона по запросу остановки — иначе поле не включать (§4.3.3)."""
    from daemon.runner.agent_runner import REPORT_CONTRACT

    assert "handoff_md" in REPORT_CONTRACT
    assert "запросу остановки" in REPORT_CONTRACT


def test_psi_verdict_fields_parsing():
    """Фикс AH-278 (16.12): вердикт ПСИ-ревизии в отчёте — psi_verdict/psi_note."""
    text = json.dumps(
        {
            "status": "success",
            "summary_md": "ревизия ПСИ v1 завершена",
            "psi_verdict": False,
            "psi_note": "$TRK не определена; PSI278 не создаётся ни одним шагом",
        }
    )
    report = parse_report(text)
    assert report.psi_verdict is False
    assert report.psi_note == "$TRK не определена; PSI278 не создаётся ни одним шагом"

    # не-bool и пустая нота — None (честное отсутствие вердикта)
    raw = {"status": "success", "summary_md": "", "psi_verdict": "false", "psi_note": "  "}
    report = parse_report(json.dumps(raw))
    assert report.psi_verdict is None and report.psi_note is None

    # вердикт без полей — None (остальные этапы не задевает)
    report = parse_report(json.dumps({"status": "success", "summary_md": "ок"}))
    assert report.psi_verdict is None and report.psi_note is None


def test_report_contract_mentions_psi_verdict_and_title_fit():
    """Контракт говорит агенту о доставке вердикта отчётом и обрезке title."""
    from daemon.runner.agent_runner import REPORT_CONTRACT

    assert "psi_verdict" in REPORT_CONTRACT
    assert "запрещены" in REPORT_CONTRACT, "POST в живой контур явно запрещён контрактом"
    assert "64 символов" in REPORT_CONTRACT


def test_blocked_reason_field_parsing():
    """AH-379 (инцидент AH-377): blocked_reason разбирается строгим парсером —
    связная причина «что мешает и что нужно»; обрезка только у перебора 500."""
    reason = "Нет доступа к БД стенда: нужен пароль от postgres и разблокировка порта 5433."
    raw = {"status": "blocked", "summary_md": "работа остановлена", "blocked_reason": reason}
    report = parse_report(json.dumps(raw))
    assert report.blocked_reason == reason

    # перебор лимита — хвост обрезан, НАЧАЛО причины цело (не повтор AH-377,
    # где обрывалось начало выжимки из summary)
    long = parse_report(
        json.dumps({"status": "blocked", "summary_md": "стоп", "blocked_reason": "М" * 600})
    )
    assert long.blocked_reason == "М" * 500

    # битое значение (не строка/пустая) — None, разбор не роняем
    for bad in (42, {"why": "нет"}, "", "   ", None):
        report = parse_report(
            json.dumps({"status": "blocked", "summary_md": "стоп", "blocked_reason": bad})
        )
        assert report.blocked_reason is None


def test_lenient_parser_extracts_blocked_reason():
    """Битый JSON: blocked_reason — простая строка, извлекаем мягким парсером,
    как dossier_path (потерять причину = повторить инцидент AH-377)."""
    broken = (
        '{"status": "blocked", "summary_md": "обрыв", '
        '"blocked_reason": "Ждём доступ к очереди задач, незакрытая кавычка "ещё"'
    )
    report = parse_report(broken)
    assert report.status == "blocked"
    assert report.blocked_reason == "Ждём доступ к очереди задач, незакрытая кавычка"


def test_report_contract_documents_blocked_reason_rule():
    """Канон harness-contract: blocked = причина в blocked_reason (AH-379).

    Опираемся на зеркало скилла (коммитится вместе с кодом). Workspace-копия
    .claude/skills/harness-contract/SKILL.md — симлинк общего чекаута, она
    синхронизируется при слиянии ветки, поэтому на её содержимое тест
    завязываться не должен (иначе падает в средах со старой копией).
    """
    from pathlib import Path

    import daemon.runner.report_contract as report_contract

    mirror = Path(report_contract.__file__).parent / "harness_contract_skill.md"
    skill = mirror.read_text(encoding="utf-8")
    assert "blocked_reason" in skill
    assert "Канон блокировки" in skill
    # краткая памятка REPORT_CONTRACT_BRIEF видна агенту всегда — правило и в ней
    assert "blocked_reason" in report_contract.REPORT_CONTRACT_BRIEF

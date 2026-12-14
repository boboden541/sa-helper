# AH-294 — лог проб конфирмации №24 (вход in_testing, 14.12.2026)

Команды выполнены тестировщиком в worktree `task/AH-294` @ `bbf2f2c`; полный регресс
не повторялся (предписание прицельного перепрогона — раунд №7 VERIFIED 23/23 на том
же коде), песок не поднимался. Пробы — только чтение (git/grep/GET API).

## Проба 1 — дерево и гвард «приостановлен»

    $ git diff 0a77aac..HEAD -- ai-harness | wc -l
    0

    $ git diff --stat 0a77aac..HEAD | tail -5
     .harness/plans/AH-294/qa_prep.md       | 152 +++++++++++++++------------------
     .harness/plans/AH-294/review_prep.md   | 118 +++++++++++++++++++++++++
     .harness/plans/AH-294/review_report.md |  60 +++++++++++++
     3 files changed, 247 insertions(+), 83 deletions(-)

    $ grep -rn "приостановлен" ai-harness/frontend/src | wc -l
    7

    $ grep -rn "приостановлен" ai-harness/frontend/src --exclude='*test*' | wc -l
    0

    $ grep -rln "приостановлен" ai-harness/frontend/src
    ai-harness/frontend/src/tests/warnings.test.tsx

Вывод: код фичи не менялся с `0a77aac` (дельта — 3 файла досье); «приостановлен»
в runtime frontend отсутствует (7 вхождений — только негативные ассерты теста).

## Проба 2 — досье: вердикты v7 и v9

    qa_report.md v7 (строка 35): «Вердикт: **VERIFIED — №19–№23 закрыты,
    чеклист тестировщика 23/23**»
    review_report.md v9 (строка 6): «**Вердикт: APPROVED (дельта, advisory №1–3
    без изменений)** — вердикт ревью v2/v4/v6/v8 распространяется на текущий HEAD»

## Проба 3 — живой гейт и связи (GET /api/v1/tasks, только чтение)

    $ curl -s http://host.docker.internal:8000/api/v1/tasks/AH-294
    statusKey: in_testing
    gate.allowed: ['blocked', 'canceled', 'in_progress']
    gate.denied: [{"to": "done", "reason": "чек-лист тестировщика: не закрыто 1 пункт", "code": "checklist_not_closed"}]

    $ статусы связей (GET /api/v1/tasks/<код>)
    AH-282 done
    AH-285 done
    AH-279 done
    AH-306 done
    AH-297 todo   (ребро «AH-297 заблокирован AH-294» — направление в пользу задачи)

Вывод: из `in_testing` рёбра ровно четыре — blocked/canceled/done/in_progress
(allowed+denied исчерпывают список рёбер flow-версии); ребра
`in_testing → review_ready` НЕ существует. Единственное препятствие гейта
`done` — открытый пункт №24 (todo-ветка «не закрыто 1 пункт»); failed-пунктов
нет. После закрытия №24 гейты done: чеклист 24/24 ✓, артефакт qa_report ✓,
связи ✓ (AH-282/285/279/306 — done).

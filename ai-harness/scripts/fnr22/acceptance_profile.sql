-- FNR-22 4.2.4 (Т9): профиль «Подготовщик приёмки» и его место в матрице живой базы.
-- Сид заводит матрицу только пустым типам и не трогает непустые поля профилей,
-- поэтому на живой базе — этот скрипт. Идемпотентен: повторный запуск ничего не меняет.
-- Запуск: docker exec -i ai-harness-postgres psql -U harness -d ai_harness \
--           -v ON_ERROR_STOP=1 < ai-harness/scripts/fnr22/acceptance_profile.sql
BEGIN;

INSERT INTO "user" (id, name, user_type)
SELECT gen_random_uuid(), 'Подготовщик приёмки', 'agent'
WHERE NOT EXISTS (SELECT 1 FROM "user" WHERE name = 'Подготовщик приёмки');

INSERT INTO agent_profile (user_id, role, is_preset, preset_source, skills)
SELECT u.id,
       'до старта разработки превращает критерии приёмки истории в исполняемые проверки '
       || '(.harness/acceptance/<код истории>/); ведёт задачи с тегом acceptance',
       true,
       jsonb_build_object(
         'role', 'до старта разработки превращает критерии приёмки истории в исполняемые '
                 || 'проверки (.harness/acceptance/<код истории>/); ведёт задачи с тегом acceptance',
         'skills', jsonb_build_array('acceptance-preparation')),
       jsonb_build_array('acceptance-preparation')
FROM "user" u
WHERE u.name = 'Подготовщик приёмки'
  AND NOT EXISTS (SELECT 1 FROM agent_profile p WHERE p.user_id = u.id);

-- рядом с разработчиком на «В работе» у типов, где он назначен (common_task, bug):
-- задачу с тегом acceptance ведёт подготовщик, остальные — разработчик
INSERT INTO assignment (id, task_type_id, status_key, user_id, mode, position)
SELECT gen_random_uuid(), a.task_type_id, a.status_key, prep.id, 'replacement',
       (SELECT coalesce(max(b.position), 0) + 1 FROM assignment b
         WHERE b.task_type_id = a.task_type_id AND b.status_key = a.status_key)
FROM assignment a
JOIN "user" dev ON dev.id = a.user_id AND dev.name = 'Разработчик'
JOIN "user" prep ON prep.name = 'Подготовщик приёмки'
WHERE a.status_key = 'in_progress'
  AND NOT EXISTS (
    SELECT 1 FROM assignment c
    WHERE c.task_type_id = a.task_type_id AND c.status_key = a.status_key
      AND c.user_id = prep.id
  );

COMMIT;

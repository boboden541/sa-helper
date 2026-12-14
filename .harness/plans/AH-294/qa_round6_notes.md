# AH-294 · раунд №6 (пере-тест №12/№18б) — чекпоинт 1, 13.12.2026

Вход: переход отклонён гейтом (чеклист тестировщика: №12 failed). Задача координатора —
верифицировать только №12, закрыть, предложить переход.

## Ключевые факты на старт раунда

1. **AH-306 = done** (GET /api/v1/tasks/AH-306, 13.12): `"statusKey":"done"`. Авто-синк
   81f622e принёс merge task/AH-306 (634ef6f) — предусловие пере-теста №12/№18б ВЫПОЛНЕНО.
2. **Фикс в дереве**: `ai-harness/daemon/scheduler/ticks.py:416` —
   `elif row["path_status"] in ("missing", "readonly", "unknown") and status == "ok":`
   с комментарием «unknown → ok тоже восстановление (AH-306)» (строки 417-419).
3. **Фронтенд не менялся**: `git diff 08e4449..HEAD -- ai-harness/frontend/src` — ПУСТО
   (код фичи = одобренное ревью v2/v6).
4. **Дельта дерева 97bc4bd..HEAD**: 8 файлов backend/daemon, 733+/322- — AH-306
   (ticks.py unknown→ok, CHILD_BLOCKED-канон d2b4f04, слои command_policy c6f77a3,
   новые ключи настроек daemon.command_trusted_hosts/protected_ports/protected_dbs).
5. **НОВАЯ ПОЛИТИКА КОМАНД** (пришла с merge AH-306, живой стек перезапущен ~26 мин):
   `ai-harness/backend/src/domain/verification/command_policy.py:137` —
   `docker build|tag` с именем `ai-harness-(daemon|backend|frontend)` = REFUSE
   (защита живых образов, «отказ даже с согласия»). Прошлые раунды строили
   ai-harness-*:ah-294rN — БОЛЬШЕ НЕЛЬЗЯ. Хук отклонил сборку :ah-294r4.
6. **Пробы образов**: `ai-harness-backend:ah-306` = дереву (projects.py 4396d2a9…,
   pipeline.py 18a0da04… — СОВПАЛИ). `ai-harness-daemon:ah-306` ≠ дереву
   (ticks.py 7b91a382… vs ea7ad064…) — образ от промежуточного коммита AH-306
   (без CHILD_BLOCKED-канона). Фикс unknown→ok в образе ЕСТЬ (строка 412), но
   вердикт даём по ТЕКУЩЕМУ дереву.
7. **Решение**: строим daemon+backend из дерева HEAD 81f622e под именами ПЕСКА
   `harness-ah294-daemon:ah-294r4` / `harness-ah294-backend:ah-294r4` (имена
   ai-harness-* не трогаем — политика; harness-ah294-* — своя рабочая зона,
   command_zones.py:107-110). Контекст: дерево → тест состояния HEAD.

## Сценарий пере-теста №12 (по семантике projects.py:137-146)

PATCH меняет path_status=unknown ТОЛЬКО при фактической смене пути → в сценарии
правка ведёт на ДРУГОЙ валидный каталог:
1. создать валидный каталог A в контейнере демона песка → проект с path=A → тик →
   path_status=ok, уведомления нет;
2. сломать (mv A → A.bak) → тик → path_status=missing, уведомление kind=
   project_path_unavailable поднято;
3. создать каталог B, PATCH path=B → path_status=unknown немедленно (API);
4. тик → НОВОЕ: unknown+ok → resolve → path_status=ok, уведомление СНЯТО.
Песок: postgres+backend+litellm+daemon, порты 21100/21334 (21188 не нужен —
проверка API-уровня; UI-механизм плашки закрыт №18а раунда 5).

## Статус работ

- [x] чекпоинт 1 записан
- [ ] сборка harness-ah294-{backend,daemon}:ah-294r4 из дерева (фоном)
- [ ] подъём песка + регистрация ресурсов
- [ ] пробы №12 (4 шага)
- [ ] qa_report v6, гейты, verify_claims, коммит, отчёт

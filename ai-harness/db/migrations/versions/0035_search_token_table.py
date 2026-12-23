"""Глобальный поиск (AH-383, доработка AC-3): токен-таблица слов тел.

Зачем: предикат нечёткой ветки `q <% body` по ДЛИННЫМ телам при пороге 0.2
неразборчив (471 из 550 отчётов стенда матчатся) — GIN-индексы 0034 этой
формой запроса не используются (Seq Scan ~220 мс только на task_artifact),
поэтому глобальный поиск не укладывался в AC-3 (≤300 мс на объёме стенда).

Решение (направление «токен-таблица» из отчёта QA): слова тел материализуются
в task_search_token, нечёткий кандидатский запрос `q <% token` идёт по КОРОТКИМ
токенам — GIN trgm работает (Bitmap Index Scan), замер на копии объёма стенда:
4–11 мс (замер в .harness/plans/AH-383/dev_perf_diag.py). Сами тела по-прежнему
покрыты GIN-индексами 0034 — ILIKE-ветка поиска по подстроке не трогается.

Наполнение: AFTER-триггеры на task_artifact (body_md) и task_comment (body)
синхронизируют слова при INSERT/UPDATE/DELETE; бэкфилл в upgrade покрывает
существующие строки. Down снимает ТОЛЬКО объекты этой миграции (таблицу,
триггеры, функции); GIN-индексы 0034 и расширение pg_trgm не трогаются.

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0035"
down_revision: Union[str, None] = "0034"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Токенизация лока́льно-независима: сплит по пробельным (chr(9)/10/12/13 тоже
# пробельные), с краёв слова снимается пунктуация ([^[:alnum:]_]), само слово
# не обрезается в середине (snake_case остаётся целым). Локаль БД en_US.utf8 —
# [:alnum:] покрывает кириллицу (проверено пробой).
# Токен: 2..64 символа — короче бесполезны для word_similarity(q длиной ≥2),
# длиннее — мусор (id, хэши).
_TOKEN_FN = """
CREATE OR REPLACE FUNCTION fn_search_tokens(p_body text) RETURNS SETOF text
LANGUAGE sql STABLE AS $fn$
    SELECT DISTINCT t FROM (
        SELECT regexp_replace(w, '^[^[:alnum:]_]+|[^[:alnum:]_]+$', '') AS t
        FROM regexp_split_to_table(
            replace(replace(replace(replace(coalesce(p_body, ''),
                chr(9), ' '), chr(10), ' '), chr(12), ' '), chr(13), ' '),
            '\\s+') AS w
        WHERE w <> '' AND length(w) <= 256
    ) s
    WHERE length(t) BETWEEN 2 AND 64
$fn$
"""

_SYNC_FN = """
CREATE OR REPLACE FUNCTION fn_task_search_token_sync() RETURNS trigger
LANGUAGE plpgsql AS $fn$
BEGIN
    IF TG_OP = 'DELETE' THEN
        DELETE FROM task_search_token WHERE etype = TG_ARGV[0] AND eid = OLD.id;
        RETURN NULL;
    END IF;
    IF TG_OP = 'UPDATE' THEN
        DELETE FROM task_search_token WHERE etype = TG_ARGV[0] AND eid = OLD.id;
    END IF;
    INSERT INTO task_search_token (etype, eid, token)
    SELECT TG_ARGV[0], NEW.id, t FROM fn_search_tokens(to_jsonb(NEW) ->> TG_ARGV[1]) AS t;
    RETURN NULL;
END
$fn$
"""


def upgrade() -> None:
    op.execute(
        "CREATE TABLE IF NOT EXISTS task_search_token ("
        " etype varchar(16) NOT NULL CHECK (etype IN ('artifact', 'comment')), "
        " eid uuid NOT NULL, "
        " token varchar(64) NOT NULL, "
        " PRIMARY KEY (etype, eid, token))"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_search_token_trgm "
        "ON task_search_token USING gin (token gin_trgm_ops)"
    )
    op.execute(_TOKEN_FN)
    op.execute(_SYNC_FN)
    op.execute(
        "CREATE TRIGGER trg_artifact_search_tokens "
        "AFTER INSERT OR UPDATE OF body_md OR DELETE ON task_artifact "
        "FOR EACH ROW EXECUTE FUNCTION fn_task_search_token_sync('artifact', 'body_md')"
    )
    op.execute(
        "CREATE TRIGGER trg_comment_search_tokens "
        "AFTER INSERT OR UPDATE OF body OR DELETE ON task_comment "
        "FOR EACH ROW EXECUTE FUNCTION fn_task_search_token_sync('comment', 'body')"
    )
    # бэкфилл существующих тел (handoff тоже: триггер не знает про виды отчётов,
    # вид фильтруется на стороне поиска — search.SEARCH_ARTIFACT_KINDS)
    op.execute(
        "INSERT INTO task_search_token (etype, eid, token) "
        "SELECT 'artifact', a.id, t FROM task_artifact a, fn_search_tokens(a.body_md) AS t "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "INSERT INTO task_search_token (etype, eid, token) "
        "SELECT 'comment', c.id, t FROM task_comment c, fn_search_tokens(c.body) AS t "
        "ON CONFLICT DO NOTHING"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_artifact_search_tokens ON task_artifact")
    op.execute("DROP TRIGGER IF EXISTS trg_comment_search_tokens ON task_comment")
    op.execute("DROP FUNCTION IF EXISTS fn_task_search_token_sync()")
    op.execute("DROP FUNCTION IF EXISTS fn_search_tokens(text)")
    op.execute("DROP TABLE IF EXISTS task_search_token")

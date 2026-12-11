"""Одноразовый SQL-запрос к живой БД трекера (read-only по умолчанию).
Использование: python3 dbq.py 'SQL' [--json]
"""
import asyncio, sys, json
import asyncpg

DSN = "postgresql://harness:harness@postgres:5432/ai_harness"

async def main():
    sql = sys.argv[1]
    as_json = "--json" in sys.argv
    conn = await asyncpg.connect(DSN)
    try:
        stmt = await conn.prepare(sql)
        rows = await stmt.fetch()
        cols = [f.name for f in stmt.get_attributes()]
        if as_json:
            out = []
            for r in rows:
                d = {}
                for c in cols:
                    v = r[c]
                    if hasattr(v, "isoformat"):
                        v = v.isoformat()
                    d[c] = v
                out.append(d)
            print(json.dumps(out, ensure_ascii=False, indent=1))
        else:
            print("\t".join(cols))
            for r in rows:
                vals = []
                for c in cols:
                    v = r[c]
                    if hasattr(v, "isoformat"):
                        v = v.isoformat()
                    vals.append("NULL" if v is None else str(v))
                print("\t".join(vals))
        print(f"-- {len(rows)} row(s)", file=sys.stderr)
    finally:
        await conn.close()

asyncio.run(main())

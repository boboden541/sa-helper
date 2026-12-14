#!/bin/bash
# AH-294 · раунд №6 v2 — прицельный пере-тест №12 (resolve unknown→ok, фикс AH-306)
# v1 (34ecdb1) упиралась в форму ответов API: GET /api/v1/projects — ГОЛЫЙ список,
# а jqp звал .get на списке → тихая ошибка (2>/dev/null), пустые чтения pathStatus,
# PATCH в пустой id. v2: вся HTTP-логика и парсинг в python (urllib), MN параметром.
# Песок harness-ah294 (up-ah294r4-imp.sh), backend :21100, тик демона 30 c.
# Сценарий (семантика projects.py:137-146 — PATCH ставит path_status=unknown
# только при фактической смене пути; ticks.py:412-418 — resolve unknown→ok):
#   шаг 1: валидный каталог A → проект (path=A) → тик → pathStatus=ok, уведомлений нет
#   шаг 2: mv A → A.bak → тик → missing, уведомление provider_or_path_down ОТКРЫТО
#   шаг 3: mkdir B → PATCH path=B → НЕМЕДЛЕННО pathStatus=unknown (projects.py:145)
#   шаг 4: тик → unknown+ok → resolve → уведомление СНЯТО, pathStatus=ok,
#          pipeline-status без warning по проекту
# Аргумент: мнемоника проекта (по умолчанию TQD — чистый цикл на новом проекте).
set -euo pipefail
export API=http://host.docker.internal:21100/api/v1  # сессия агента в контейнере (127.0.0.1 — её собственный lo)
export DAEMON=harness-ah294-daemon
export MN="${1:-TQD}"

python3 << 'PY_EOF'
import json, os, subprocess, sys, time, urllib.request

API, DAEMON, MN = os.environ["API"], os.environ["DAEMON"], os.environ["MN"]
fails = []

def http(method, path, body=None):
    req = urllib.request.Request(API + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode() or "null")

def dexec(*args):
    return subprocess.run(["docker", "exec", DAEMON] + list(args),
                          capture_output=True, text=True)

def proj(mn):
    items = http("GET", "/projects")
    items = items if isinstance(items, list) else items.get("items", items.get("projects", []))
    for p in items:
        if p.get("mnemonic") == mn:
            return p
    return None

def wait_path(mn, want, max_ticks):
    deadline = time.time() + max_ticks * 35
    last = None
    while time.time() < deadline:
        p = proj(mn)
        last = (p or {}).get("pathStatus")
        if last == want:
            return True
        time.sleep(10)
    print(f"  ✗ pathStatus={last} (ЖДАЛИ {want})")
    return False

def open_notifs(mn):
    d = http("GET", "/notifications")
    items = d if isinstance(d, list) else d.get("items", d.get("notifications", []))
    return [n for n in items
            if n.get("resolvedAt") is None
            and mn in str(n.get("code", "")) + str(n.get("eventKey", ""))]

def warn_for(mn):
    d = http("GET", "/pipeline-status")
    return [w for w in d.get("warnings", []) if mn in json.dumps(w)]

def check(cond, label):
    print(f"  {'✓' if cond else '✗'} {label}")
    if not cond:
        fails.append(label)

A, AB, B = "/tmp/ah294r6-dirA2", "/tmp/ah294r6-dirA2.bak", "/tmp/ah294r6-dirB2"

print(f"=== ШАГ 1: валидный путь → ok, уведомлений нет ({MN}) ===")
r = dexec("mkdir", "-p", A); assert r.returncode == 0, r.stderr
p = http("POST", "/projects", {"name": f"AH-294 r6 {MN}", "mnemonic": MN, "path": A})
pid = p["id"]; print(f"  создан проект {MN} id={pid}")
check(wait_path(MN, "ok", 2), "после тика pathStatus=ok")
check(not open_notifs(MN), "уведомлений нет")

print("=== ШАГ 2: ломаем путь → missing, уведомление ОТКРЫТО ===")
r = dexec("mv", A, AB); assert r.returncode == 0, r.stderr
check(wait_path(MN, "missing", 3), "после тика pathStatus=missing")
op = open_notifs(MN)
check(len(op) == 1 and op[0].get("eventKey") == "provider_or_path_down",
      f"открыто уведомление provider_or_path_down: {op and op[0].get('eventKey')}")

print("=== ШАГ 3: правка пути на другой валидный → unknown НЕМЕДЛЕННО ===")
r = dexec("mkdir", "-p", B); assert r.returncode == 0, r.stderr
http("PATCH", f"/projects/{pid}", {"path": B})
p = proj(MN)
check(p.get("pathStatus") == "unknown",
      f"сразу после PATCH pathStatus=unknown (projects.py:145), факт: {p.get('pathStatus')}")

print("=== ШАГ 4 (ФИКС AH-306): тик → unknown+ok → resolve → уведомление СНЯТО ===")
check(wait_path(MN, "ok", 3), "после тика pathStatus=ok")
check(not open_notifs(MN), "уведомление СНЯТО (resolvedAt проставлен)")
check(not warn_for(MN), "pipeline-status без warning по проекту")
ps = http("GET", "/pipeline-status")
pentry = [x for x in ps.get("projects", []) if x.get("mnemonic") == MN]
check(bool(pentry) and pentry[0].get("pathStatus") == "ok",
      f"pipeline-status projects entry ok: {pentry}")

print("=== ИТОГ ===")
print("PROBE PASS" if not fails else f"PROBE FAIL: {fails}")
sys.exit(1 if fails else 0)
PY_EOF

#!/bin/bash
# AH-294 · раунд №6 — прицельный пере-тест №12 (unknown→ok resolve, AH-306)
# Песок harness-ah294 поднят (up-ah294r4-imp.sh), backend :21100, тик демона 30 c.
# Сценарий (семантика projects.py:137-146 — PATCH меняет path_status=unknown
# только при фактической смене пути):
#   шаг 1: валидный каталог A → проект TQC(path=A) → тик → ok, уведомлений нет
#   шаг 2: mv A → A.bak → тик → missing, уведомление provider_or_path_down ОТКРЫТО
#   шаг 3: mkdir B → PATCH path=B → НЕМЕДЛЕННО pathStatus=unknown (projects.py:145)
#   шаг 4: тик → НОВОЕ (ticks.py:416): unknown+ok → resolve → уведомление СНЯТО,
#          pathStatus=ok, pipeline-status без warning по TQC
set -uo pipefail
# сессия агента живёт в контейнере: хост-порт песка доступен только через
# host.docker.internal (127.0.0.1 — собственный lo сессии, как в раундах 4-5)
API=http://host.docker.internal:21100/api/v1
DAEMON=harness-ah294-daemon
MN=TQC

jqp() { python3 -c "import json,sys;d=json.load(sys.stdin);print(eval(sys.argv[1]))" "$1" 2>/dev/null; }

wait_tick() { # $1 = ожидаемый pathStatus, $2 = максимум тиков
  for _ in $(seq 1 $(( ${2:-3} * 3 ))); do
    st=$(curl -s -m 5 "$API/projects" | jqp "[p['pathStatus'] for p in d.get('projects',d) if p['mnemonic']=='$MN'][0]" 2>/dev/null)
    [ "$st" = "$1" ] && { echo "pathStatus=$st (ждано)"; return 0; }
    sleep 10
  done
  echo "pathStatus=$st (ЖДАЛИ $1)"; return 1
}

echo "=== ШАГ 1: валидный путь → ok, уведомлений нет ==="
docker exec "$DAEMON" mkdir -p /tmp/ah294r6-dirA
curl -s -m 8 -X POST "$API/projects" -H 'Content-Type: application/json' \
  -d "{\"name\":\"AH-294 r6 TQC\",\"mnemonic\":\"$MN\",\"path\":\"/tmp/ah294r6-dirA\"}" | head -c 200; echo
wait_tick ok 2
PID=$(curl -s -m 5 "$API/projects" | jqp "[p['id'] for p in d.get('projects',d) if p['mnemonic']=='$MN'][0]")
echo "project id=$PID"
curl -s -m 5 "$API/notifications" | python3 -m json.tool | grep -c "$MN" || echo "0 (уведомлений по $MN нет)"
curl -s -m 5 "$API/pipeline-status" | python3 -c "import json,sys;d=json.load(sys.stdin);print('warnings:',[w.get('kind') for w in d.get('warnings',[])])"

echo "=== ШАГ 2: ломаем путь → missing, уведомление ОТКРЫТО ==="
docker exec "$DAEMON" mv /tmp/ah294r6-dirA /tmp/ah294r6-dirA.bak
wait_tick missing 3
curl -s -m 5 "$API/notifications" | python3 -c "
import json,sys
d=json.load(sys.stdin)
items=d if isinstance(d,list) else d.get('items',d.get('notifications',[]))
for n in items:
    if '$MN' in str(n.get('code',''))+str(n.get('eventKey','')):
        print('OPEN:',n.get('code'),n.get('eventKey'),'| resolvedAt:',n.get('resolvedAt'),'|',str(n.get('message'))[:60])
" 2>/dev/null || echo "парс уведомлений не удался — сырой ответ выше"
curl -s -m 5 "$API/notifications" | head -c 400; echo

echo "=== ШАГ 3: правка пути на другой валидный → unknown НЕМЕДЛЕННО ==="
docker exec "$DAEMON" mkdir -p /tmp/ah294r6-dirB
curl -s -m 8 -X PATCH "$API/projects/$PID" -H 'Content-Type: application/json' \
  -d '{"path":"/tmp/ah294r6-dirB"}' | head -c 200; echo
curl -s -m 5 "$API/projects" | jqp "[ (p['pathStatus'],p.get('pathCheckedAt')) for p in d.get('projects',d) if p['mnemonic']=='$MN'][0]"

echo "=== ШАГ 4 (ФИКС AH-306): тик → unknown+ok → resolve → уведомление СНЯТО ==="
wait_tick ok 3
curl -s -m 5 "$API/notifications" > /tmp/ah294r6-notifs-after.json
python3 -c "
import json
d=json.load(open('/tmp/ah294r6-notifs-after.json'))
items=d if isinstance(d,list) else d.get('items',d.get('notifications',[]))
open_n=[n for n in items if n.get('resolvedAt') is None and '$MN' in str(n.get('code',''))+str(n.get('eventKey',''))]
print('ОТКРЫТЫХ уведомлений по $MN:',len(open_n),open_n if open_n else '— СНЯТО демоном (фикс работает)')
"
curl -s -m 5 "$API/pipeline-status" | python3 -c "
import json,sys
d=json.load(sys.stdin)
w=[x for x in d.get('warnings',[]) if '$MN' in json.dumps(x)]
p=[x for x in d.get('projects',[]) if x.get('mnemonic')=='$MN']
print('warnings по $MN:',w if w else 'НЕТ')
print('projects entry:',p)
"

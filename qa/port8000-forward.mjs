// AH-293: TCP-форвардер 127.0.0.1:8000 и ::1:8000 → host.docker.internal:24000.
//
// Зачем: витрина preview :4173 проксирует /api на http://localhost:8000
// (ai-harness/frontend/vite.config.ts, блок preview), а на 127.0.0.1:8000
// при изолированном прогоне должен отвечать ПЕСОК harness-ah293
// (backend :24000), а не живой стек (qa_prep.md §1, схема маршрута).
//
// Сырой TCP-туннель (node:net), байт в байт: SSE/стриминг не буферизуются.
// Отказ цели (песок поднят не был / снесён) = мгновенный обрыв соединения —
// штатный сценарий «нет связи» (qa_prep.md п.13). Останов форвардера
// (Ctrl-C / SIGTERM) — тот же сценарий.
//
// Запуск: node qa/port8000-forward.mjs   (из корня worktree)
// Переопределение цели: FORWARD_TARGET_HOST / FORWARD_TARGET_PORT (по умолчанию
// host.docker.internal:24000 — как в qa_prep_v2.md §1 и qa_progress_v3.md §№19).
import net from 'node:net'

const TARGET_HOST = process.env.FORWARD_TARGET_HOST ?? 'host.docker.internal'
const TARGET_PORT = Number(process.env.FORWARD_TARGET_PORT ?? 24000)
const BINDS = [
  { host: '127.0.0.1', port: 8000 },
  { host: '::1', port: 8000 },
]

const servers = []
let closing = false

function tunnel(client) {
    const upstream = net.connect(TARGET_PORT, TARGET_HOST)
    // байт в байт в обе стороны; ошибка/закрытие любой стороны гасит обе
    client.pipe(upstream)
    upstream.pipe(client)
    const kill = () => {
        client.destroy()
        upstream.destroy()
    }
    client.on('error', kill)
    upstream.on('error', kill)
    client.on('close', kill)
    upstream.on('close', kill)
}

for (const bind of BINDS) {
    const server = net.createServer(tunnel)
    server.on('error', (err) => {
        // занятый порт или недоступный bind не роняют второй слушатель
        console.error(`[port8000-forward] ${bind.host}:${bind.port} — ${err.message}`)
    })
    server.listen(bind.port, bind.host, () => {
        console.log(`[port8000-forward] ${bind.host}:${bind.port} → ${TARGET_HOST}:${TARGET_PORT}`)
    })
    servers.push(server)
}

function shutdown() {
    if (closing) return
    closing = true
    let open = servers.length
    if (open === 0) process.exit(0)
    for (const server of servers) {
        server.close(() => {
            open -= 1
            if (open === 0) process.exit(0)
        })
    }
    // зависшие соединения не держат процесс вечно
    setTimeout(() => process.exit(0), 1000).unref()
}

process.on('SIGINT', shutdown)
process.on('SIGTERM', shutdown)

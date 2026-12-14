// Preview свежего dist для e2e (AH-301, СТ FNR_17 §5.4.1): образ :8088 собирается
// вручную и может отставать (примечание stand.json), а бэкенд :8000 — до контракта
// удаления 4.7.3 (найдено 13.12.2026: DELETE старого образца принимал неверный
// confirm). Этот конфиг поднимает отдельный preview со свежим dist и прокси /api
// на нужный бэкенд:
//   npx vite preview --config vite.preview.e2e.mjs
//   E2E_API_TARGET=http://192.168.65.254:21800 E2E_PREVIEW_PORT=4174 \
//   PLAYWRIGHT_BASE_URL=http://localhost:4174 npx playwright test full-sweep -g "14"
// E2E_API_TARGET — бэкенд с контрактом 4.7.3 (свой песок задачи или свежий стенд);
// IPv4-адрес хост-шлюза надёжнее имени host.docker.internal (node берёт IPv6-резолв).
// Порт 4174, а не 4173: его может занимать preview ПАРАЛЛЕЛЬНОЙ сессии другого
// worktree (найдено 13.12.2026 — «npm run preview» из worktree AH-293 сидел на 4173).
import { defineConfig } from 'vite'

const target = process.env.E2E_API_TARGET ?? 'http://host.docker.internal:8000'
const port = Number(process.env.E2E_PREVIEW_PORT ?? 4174)

export default defineConfig({
  preview: {
    port,
    host: '127.0.0.1',
    proxy: { '/api': target },
  },
})

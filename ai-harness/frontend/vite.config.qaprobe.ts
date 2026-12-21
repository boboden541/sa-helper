// ВРЕМЕННЫЙ конфиг QA-пробы AH-376 (не коммитится, удаляется после прогона).
// Отличие от vite.config.ts: порт 5199 и прокси на бэкенд СТЕНДА
// (host.docker.internal:8000) — из контейнера агента localhost:8000 пуст.
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  define: { __APP_BUILD__: JSON.stringify('qa-probe-AH-376') },
  server: {
    port: 5199,
    strictPort: true,
    proxy: { '/api': 'http://host.docker.internal:8000' },
  },
})

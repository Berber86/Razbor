import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// tsc проверяет и этот файл, а @types/node в проекте нет — объявляем только то, что нужно.
declare const process: { env: Record<string, string | undefined> }

// Локально собранный фронтенд кладётся в backend/app/static и раздаётся тем же uvicorn-процессом.
// На Vercel (VERCEL=1) сборка идёт в web/dist — статикой занимается платформа, см. vercel.json.
const outDir = process.env.RAZBOR_OUT_DIR ?? (process.env.VERCEL ? 'dist' : '../backend/app/static')

export default defineConfig({
  plugins: [react()],
  build: {
    outDir,
    emptyOutDir: true,
  },
  server: {
    host: '0.0.0.0',
    port: 5173,
    strictPort: true,
    allowedHosts: true,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
})

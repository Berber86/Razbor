import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Собранный фронтенд кладётся в backend/app/static и раздаётся тем же uvicorn-процессом.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: '../backend/app/static',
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

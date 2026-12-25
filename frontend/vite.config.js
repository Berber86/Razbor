import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// Dev-режим: фронт на :5173, API проксируется на FastAPI (:8000).
// Продакшн: собранный dist отдаёт сам FastAPI (см. backend/main.py),
// поэтому запросы к API идут относительными путями с того же origin.
export default defineConfig({
  plugins: [react()],
  server: {
    host: '0.0.0.0',
    port: 5173,
    proxy: {
      '/api': 'http://127.0.0.1:8000',
    },
  },
  preview: {
    host: '0.0.0.0',
    port: 4173,
  },
});

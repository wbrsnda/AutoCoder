import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发时 Vite 代理 /api 到 FastAPI（端口 8000）
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://localhost:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})

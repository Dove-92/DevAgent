// Vite/Vue proxy and alias for local DevAgent development.
import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolve } from 'path'
export default defineConfig({ plugins: [vue()], resolve: { alias: { '@': resolve(__dirname, 'src') } },
  server: { host: '127.0.0.1', port: 3001, strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8010', changeOrigin: true } } },
  preview: { host: '127.0.0.1', port: 3001, strictPort: true } })

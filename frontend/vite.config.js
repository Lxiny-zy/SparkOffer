import path from "path";
import process from "node:process";
import { fileURLToPath } from "url";
import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const backendTarget = process.env.VITE_BACKEND_PROXY_TARGET || "http://127.0.0.1:8000";
const apiProxy = {
  "/api": backendTarget,
  // /version sits outside /api on the backend; without this the dev/preview server
  // answers it from the SPA fallback (index.html) instead of proxying.
  "/version": backendTarget,
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
    },
  },
  server: {
    proxy: apiProxy,
  },
  preview: {
    proxy: apiProxy,
  },
  build: {
    // 与 tsconfig 的 ES2020 对齐，避免 Vite 默认 target 输出更新语法
    target: "es2020",
    // gzip 体积统计在 syntax-highlighter/three 这类大依赖上又慢又吃内存，仅用于日志，关掉
    reportCompressedSize: false,
    chunkSizeWarningLimit: 1500,
    // Vite 8's graph-aware splitting keeps shared runtime separate. Forcing
    // whole dependency subgraphs into named chunks made the app import chart
    // and Markdown chunks merely to access their shared React dependencies.
  },
})

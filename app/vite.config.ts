import path from 'path'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'
import { VitePWA } from 'vite-plugin-pwa'
import { inspectAttr } from 'kimi-plugin-inspect-react'

export default defineConfig({
  base: './',
  // Local dev/preview become same-origin with the API. Production uses Nginx.
  server: {
    port: 3000,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8001',
        changeOrigin: true,
      },
    },
  },
  plugins: [
    inspectAttr(),
    react(),
    VitePWA({
      registerType: 'autoUpdate',
      includeAssets: ['icons/icon-192.png', 'icons/icon-512.png'],
      manifest: {
        id: './',
        name: '一寸 · 聊天式个人记录',
        short_name: '一寸',
        description: '把今天的事说给一寸听：一句话记录、统计与提醒，都在同一个聊天框里。',
        lang: 'zh-CN',
        start_url: './#/',
        scope: './',
        display: 'standalone',
        background_color: '#f5f6f1',
        theme_color: '#24503f',
        icons: [
          { src: 'icons/icon-192.png', sizes: '192x192', type: 'image/png', purpose: 'any' },
          { src: 'icons/icon-512.png', sizes: '512x512', type: 'image/png', purpose: 'any maskable' },
        ],
      },
      workbox: {
        // 在 Workbox 生成的 sw.js 中加载 public/push-sw.js（push / notificationclick）。
        // 该脚本不注册 fetch 处理器，不缓存 API；precache 与 NetworkOnly 行为保持不变。
        importScripts: ['push-sw.js'],
        // 只缓存应用壳与静态资源；需鉴权的 API 响应不进 Service Worker 缓存，避免跨账号回放。
        navigateFallback: 'index.html',
        navigateFallbackDenylist: [/^\/api\//],
        maximumFileSizeToCacheInBytes: 2_000_000,
        runtimeCaching: [
          {
            urlPattern: ({ url }) => url.pathname.startsWith('/api/'),
            handler: 'NetworkOnly',
          },
        ],
      },
    }),
  ],
  resolve: {
    alias: {
      '@': path.resolve(__dirname, './src'),
    },
  },
})

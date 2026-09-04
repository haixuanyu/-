import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'
import { viteStaticCopy } from 'vite-plugin-static-copy'

const configuredBackendPort = process.env.BACKEND_PORT || process.env.SERVER_PORT
const configuredFrontendPort = Number(process.env.FRONTEND_PORT || 3000)
const backendProxyTarget = process.env.BACKEND_PROXY_TARGET
  || (configuredBackendPort ? `http://127.0.0.1:${configuredBackendPort}` : 'http://127.0.0.1:8765')

export default defineConfig({
  plugins: [
    vue(),
    viteStaticCopy({
      targets: [
        { src: 'node_modules/cesium/Build/Cesium/Workers', dest: 'cesium' },
        { src: 'node_modules/cesium/Build/Cesium/ThirdParty', dest: 'cesium' },
        { src: 'node_modules/cesium/Build/Cesium/Assets', dest: 'cesium' },
        { src: 'node_modules/cesium/Build/Cesium/Widgets', dest: 'cesium' },
      ],
    }),
  ],
  define: {
    CESIUM_BASE_URL: JSON.stringify('/cesium'),
  },
  server: {
    host: process.env.VITE_DEV_HOST || '127.0.0.1',
    port: configuredFrontendPort,
    watch: {
      // The in-app browser keeps a locked Chromium profile under tmp; it is
      // not source code and must not be registered with Vite's file watcher.
      ignored: ['**/tmp/**'],
    },
    // Keep the dev WebSocket on the same loopback address used by Edge.
    // Otherwise Vite may serve HTTP from 127.0.0.1 but advertise HMR on
    // localhost, leaving the browser with stale component modules.
    hmr: {
      host: process.env.VITE_HMR_HOST || '127.0.0.1',
      clientPort: configuredFrontendPort,
    },
    proxy: {
      '/api/geojson': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/reports': {
        target: process.env.REPORTS_PROXY_TARGET || backendProxyTarget,
        changeOrigin: true,
      },
      '/api/map': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/dashboard': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/health': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/data': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/minerals': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/countries': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/industry-locations': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
      '/api/news': {
        target: backendProxyTarget,
        changeOrigin: true,
      },
    },
  },
  build: {
    rollupOptions: {
      output: {
        manualChunks(id) {
          const normalized = id.replace(/\\/g, '/')
          if (normalized.includes('node_modules/echarts') || normalized.includes('node_modules/zrender')) return 'echarts'
          if (normalized.includes('node_modules/cesium')) return 'cesium'
        },
      },
    },
  },
})

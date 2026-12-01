import fs from 'fs'
import path from 'path'
import react from '@vitejs/plugin-react'
import basicSsl from '@vitejs/plugin-basic-ssl'
import { defineConfig } from 'vite'

const certsDir = path.resolve(import.meta.dirname, '../certs')
const keyPath = path.join(certsDir, 'server.key')
const certPath = path.join(certsDir, 'server.crt')
const hasCustomCert = fs.existsSync(keyPath) && fs.existsSync(certPath)

const plugins = [react()]
if (!hasCustomCert) {
  plugins.push(basicSsl())
}

// https://vite.dev/config/
export default defineConfig({
  plugins,
  server: {
    host: '0.0.0.0',
    port: 5174,
    allowedHosts: true,
    ...(hasCustomCert
      ? {
          https: {
            key: fs.readFileSync(keyPath),
            cert: fs.readFileSync(certPath)
          }
        }
      : {}),
    proxy: {
      '/api': {
        target: 'http://localhost:5000',
        changeOrigin: true,
        secure: false
      },
      '/cv': {
        target: 'http://localhost:5005',
        changeOrigin: true,
        secure: false
      }
    }
  }
})

import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// En desarrollo la interfaz se sirve en /; compilada, la sirve el servicio en /app/.
export default defineConfig(({ command }) => ({
  base: command === 'build' ? '/app/' : '/',
  plugins: [react()],
  // PostCSS en línea y vacío: sin esto, Vite busca postcss.config.* en las
  // carpetas superiores y toma el del sitio Next.js de la raíz (Tailwind),
  // que no es de esta interfaz.
  css: { postcss: { plugins: [] } },
  server: {
    port: 5173,
    proxy: { '/v1': { target: 'http://localhost:8000', changeOrigin: true } },
  },
}));

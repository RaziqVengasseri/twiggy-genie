import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// In development the Vite server proxies API and MCP calls to FastAPI, so the browser sees one origin
// and the httpOnly session cookie just works.
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    proxy: {
      "/api": { target: "http://localhost:8000", changeOrigin: false },
      "/mcp": { target: "http://localhost:8000", changeOrigin: false },
    },
  },
  build: { outDir: "dist", sourcemap: false },
});

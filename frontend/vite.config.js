import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
// The SPA is served as static assets by the local FastAPI server at the site
// root, so it is built with a root base path. In production the API client
// uses a same-origin relative "/api" base URL, which always resolves to the
// local server that served the SPA (Requirement 13.5).
//
// During `vite dev` the SPA runs on its own dev server, so requests to "/api"
// are proxied to the local FastAPI server bound to 127.0.0.1 only. This keeps
// development consistent with production: the SPA only ever talks to the local
// API server.
export default defineConfig({
    plugins: [react()],
    base: "/",
    build: {
        outDir: "dist",
        emptyOutDir: true,
    },
    server: {
        port: 5173,
        proxy: {
            "/api": {
                target: "http://127.0.0.1:8000",
                changeOrigin: false,
            },
        },
    },
});

# Frontend (Web_UI)

React + Vite single-page application (TypeScript) for the Superstar Investor
Tracker. It is served as static assets by the local FastAPI server and
communicates **only** with the local API server (Requirement 13.5).

## Local-only API access

The API client (`src/api/client.ts`) uses a same-origin relative base URL of
`/api`. Because the FastAPI process serves this SPA as static assets, the origin
that served the SPA *is* the local API server (bound to `127.0.0.1`). A relative
`/api` base URL can therefore only ever reach the local server.

## Develop

```bash
npm install
npm run dev      # Vite dev server on http://127.0.0.1:5173, proxies /api -> 127.0.0.1:8000
```

Run the local API server (FastAPI) separately; the dev server proxies `/api`
requests to it (see `vite.config.ts`).

## Build

```bash
npm run build    # emits static assets to frontend/dist/
```

When `frontend/dist/` exists, the FastAPI app mounts it at `/` and serves
`index.html` for unknown non-`/api` routes (SPA fallback). The `/api` routes
always take precedence. In tests (and before a build), `dist/` is absent and the
mount is skipped, so the backend behaves exactly as before.

## Structure

- `src/api/client.ts` — typed client for every API endpoint (collect, run
  status, holdings/deals/funds, enrich, config, analyses, AI, health).
- `src/api/types.ts` — TypeScript types mirroring the API JSON payloads.
- `src/App.tsx` — app shell with navigation stubs for Collection / Data /
  Analysis / Settings (full views land in tasks 15.2–15.5).

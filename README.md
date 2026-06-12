# Superstar Investor Tracker

A local-first, full-stack application that collects, stores, enriches, and
analyzes Indian stock-market investment data published by "superstar" investors
and institutions (via Trendlyne), supplemented with Yahoo Finance data.

## Requirements

- Python 3.11 or newer
- `git`, a C toolchain, and Python development headers (needed by some
  dependencies' native wheels)
- For advanced data collection: Playwright and a Chromium browser binary
  (see [Installing local tooling for advanced collection](#installing-local-tooling-for-advanced-collection))
- For the frontend: Node.js 18+ and npm (only required to build/serve the Web UI)

The application is local-first: the API server binds to the loopback interface
(`127.0.0.1`) by default.

## Setup and run instructions

The steps are the same on every platform once the system prerequisites are in
place: create a virtual environment, install the package in editable mode, then
run the server. Platform-specific prerequisite commands are given for
[Ubuntu](#ubuntu) and [CentOS](#centos) below.

### Ubuntu

Tested on Ubuntu 22.04 LTS (and compatible Debian-based distributions).

1. Install system prerequisites with `apt`:

   ```bash
   sudo apt update
   sudo apt install -y python3.11 python3.11-venv python3-pip build-essential git
   ```

   If `python3.11` is not available in your release, enable the deadsnakes PPA
   first:

   ```bash
   sudo add-apt-repository ppa:deadsnakes/ppa
   sudo apt update
   sudo apt install -y python3.11 python3.11-venv
   ```

2. Create and activate a virtual environment (from the project root):

   ```bash
   python3.11 -m venv .venv
   source .venv/bin/activate
   ```

3. Install the project (with development extras) in editable mode:

   ```bash
   pip install --upgrade pip
   pip install -e ".[dev]"
   ```

4. (Optional, for advanced collection) install Playwright's browser — see
   [Installing local tooling for advanced collection](#installing-local-tooling-for-advanced-collection).

5. Run the server:

   ```bash
   python -m tracker          # or: tracker
   ```

   The API server binds to `127.0.0.1:8000` by default. Override with
   `--host` / `--port` if needed, for example:

   ```bash
   python -m tracker --host 127.0.0.1 --port 8080
   ```

   `python -m tracker` launches uvicorn internally (bound to the loopback
   interface). The `tracker` console script is equivalent.

6. (Optional) build and serve the frontend. Install Node.js and npm, then from
   the `frontend/` directory:

   ```bash
   sudo apt install -y nodejs npm
   cd frontend
   npm install
   npm run build       # produces the production bundle
   npm run dev         # or serve a dev build during development
   ```

### CentOS

Tested on CentOS Stream 9 / RHEL 9 (and compatible distributions using `dnf`).
On CentOS 7 use `yum` in place of `dnf`.

1. Install system prerequisites with `dnf`:

   ```bash
   sudo dnf install -y python3.11 python3.11-pip git
   sudo dnf groupinstall -y "Development Tools"
   ```

   If `python3.11` is not packaged for your release, install it from source or
   via the EPEL/IUS repositories, then ensure `python3.11` is on your `PATH`.

2. Create and activate a virtual environment (from the project root):

   ```bash
   python3.11 -m venv .venv
   source .venv/bin/activate
   ```

3. Install the project (with development extras) in editable mode:

   ```bash
   pip install --upgrade pip
   pip install -e ".[dev]"
   ```

4. (Optional, for advanced collection) install Playwright's browser — see
   [Installing local tooling for advanced collection](#installing-local-tooling-for-advanced-collection).

5. Run the server:

   ```bash
   python -m tracker          # or: tracker
   ```

   The API server binds to `127.0.0.1:8000` by default. Override the bind
   address with `--host` / `--port`:

   ```bash
   python -m tracker --host 127.0.0.1 --port 8080
   ```

   `python -m tracker` launches uvicorn internally (bound to the loopback
   interface). The `tracker` console script is equivalent.

6. (Optional) build and serve the frontend. Install Node.js and npm, then from
   the `frontend/` directory:

   ```bash
   sudo dnf install -y nodejs npm
   cd frontend
   npm install
   npm run build
   npm run dev
   ```

### Installing local tooling for advanced collection

Advanced data collection drives a real browser through Playwright. This tooling
is optional for running the API, but it must be installed for advanced
collection to work. The `GET /api/health` endpoint reports whether this tooling
is present and points back to this section when a tool is missing.

Two pieces are required, in order:

1. Install the Playwright Python package (already included when you run
   `pip install -e ".[dev]"`, but it can also be installed on its own):

   ```bash
   pip install playwright
   ```

2. Install the Chromium browser binary that Playwright drives:

   ```bash
   python -m playwright install chromium
   ```

On a minimal server you may also need Playwright's OS-level browser
dependencies. Playwright can install them for you:

```bash
# Ubuntu / Debian
python -m playwright install-deps chromium

# CentOS / RHEL: install the equivalent libraries via dnf if the browser
# fails to launch (e.g. nss, atk, at-spi2-atk, cups-libs, libdrm, libXcomposite,
# libXdamage, libXrandr, libgbm, pango, alsa-lib).
```

Verify the tooling is detected by starting the server and requesting the health
endpoint:

```bash
curl http://127.0.0.1:8000/api/health
```

When everything is installed the status is `"ok"`. If Playwright or its browser
is missing, the status is `"degraded"`, the missing tool is named, and the
response references this section so you know how to install it.

## Testing

```bash
pytest
```

Property-based tests use Hypothesis with a minimum of 100 examples per property.

## Project layout

```
src/tracker/        backend package
  config/           Config Manager
  retry/            Retry_Handler
  store/            Data_Store (SQLite + SQLAlchemy)
  schema/           Schema_Manager
  scheduler/        Collection_Scheduler
  scraper/          Scraper (Playwright)
  enrichment/       Enrichment_Service (Yahoo Finance)
  analysis/         Analysis_Engine
  ai/               AI_Adapter (pluggable)
  api/              API_Server (FastAPI)
frontend/           Web_UI placeholder (React + Vite, added later)
tests/              pytest + Hypothesis tests
```

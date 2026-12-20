---
name: my-view-on-stocks
description: >-
  Install, run, and update the local My View on Stocks dashboard (Yahoo Finance
  charts with earnings, CPI, PPI, NFP, and ADP markers). Use when the user asks
  to install, start, run, or update My View on Stocks, 股票看板, or this dashboard.
---

# My View on Stocks

Local dashboard. Do not put proxy URLs, usernames, or tokens into the repo, logs you commit, or the README.

## Install and run

1. Require Python 3.11 or newer (`python3 --version`).
2. From the project root:

```bash
./run.sh
```

`run.sh` creates `.venv`, installs `requirements.txt`, and starts the app at http://localhost:8000.

3. Optional: `PORT=8000` changes the port.
4. Yahoo Finance blocks mainland China IPs. If quotes fail with 403 or SSL errors, set a proxy the user already has. Do not invent or hard-code a port:

```bash
MVS_PROXY=http://127.0.0.1:<port> ./run.sh
```

Leave `MVS_PROXY` unset to use `HTTPS_PROXY` or the macOS system proxy. `MVS_PROXY=` forces a direct connection.

5. Confirm: `curl --noproxy '*' http://localhost:8000/api/health` returns `"ok": true`. `proxy` is only true or false, never an address.

## Update

Pull the repo, then run `./run.sh` again. Macro dates live in `backend/macro_calendar.json` and reload without a restart. See the README for the yearly BLS update.

## Do not ship

- `.venv/`, `__pycache__/`, `.env`, `dist/`, `*.zip`
- A real proxy host or port
- Yahoo login cookies

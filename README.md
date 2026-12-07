# SentinelSol

Autonomous Solana long-tail pool & anomaly research agent built for the **Long Tail Hackathon (AI Agents Track)**.

SentinelSol continuously discovers emerging and trending Solana DEX pools, enriches top flagged targets with token metadata, recent swap trades, and live Solana mainnet SPL Token / Token-2022 mint verification, and emits strictly grounded intelligence briefs with zero fabricated numbers.

---

## Architecture

- **`app/config.py`** — Loads runtime settings from `.env` and supports `COINGECKO_API_MODE=pro|demo|public`.
- **`app/clients.py`** — Async `CoinGeckoOnchainClient` (Pro, Demo, and public GeckoTerminal v2 fallback) and read-only `SolanaRpcClient` (`getAccountInfo` with `jsonParsed` + `getTokenSupply`).
- **`app/scanner.py`** — Autonomous `asyncio` background scanner (`SCAN_INTERVAL_SECONDS`) and on-demand scan runner (`POST /api/scan`) with lock protection.
- **`app/analyzer.py`** — Strictly grounded anomaly & signal classifier emitting `WASH_VOLUME_RISK`, `THIN_LIQUIDITY_TRAP`, `CONTROL_RISK`, and `VERIFIED_MOMENTUM` briefs citing exact `pool_address`, `reserve_usd`, `volume_24h_usd`, `age_hours`, and `timestamp`.
- **`app/db.py`** — SQLite persistence (`data/sentinel.db`) with deterministic fingerprint deduplication and scan-run telemetry.
- **`app/main.py` & `app/static/`** — FastAPI REST API + Dark Obsidian (`#09090b`) Live Agent Feed UI with strict security headers and XSS-safe DOM rendering.

---

## Setup

1. **Create and activate a virtual environment (optional):**
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1
   ```

2. **Install dependencies:**
   ```powershell
   pip install -r requirements.txt
   ```

3. **Configure environment variables:**
   Copy `.env.example` to `.env` (if `.env` does not already exist) and set your values:
   - `COINGECKO_API_KEY` — Your CoinGecko Analyst Pro or Demo API key (leave blank or use `COINGECKO_API_MODE=public` for keyless GeckoTerminal fallback).
   - `COINGECKO_API_MODE` — `pro`, `demo`, or `public`.
   - `SOLANA_RPC_URL` — Solana mainnet RPC endpoint (defaults to `https://api.mainnet-beta.solana.com`).
   - `SCAN_INTERVAL_SECONDS` — Autonomous loop interval in seconds (default `300`).

   > **Note:** Never commit `.env` or hardcode API keys in source files. Refer to `.env.example` for required environment keys.

4. **Run the server:**
   ```powershell
   uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
   ```
   Open [http://127.0.0.1:8000](http://127.0.0.1:8000) to view the Live Agent Feed UI.

5. **Run unit & API tests:**
   ```powershell
   python -m pytest
   ```

---

## API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/` | `GET` | Dark Obsidian Live Agent Feed UI |
| `/api/briefs` | `GET` | Query persisted intelligence briefs (`signal_type`, `search`, `limit`, `offset`) |
| `/api/scan` | `POST` | Trigger an immediate autonomous scan cycle |
| `/health` | `GET` | Agent runtime health, active CoinGecko mode, RPC host, and last scan telemetry |

---

## How CoinGecko API is used

SentinelSol supports three configurable CoinGecko Onchain API modes via `COINGECKO_API_MODE`:
- **`pro`**: Uses `https://pro-api.coingecko.com/api/v3/onchain` with `x-cg-pro-api-key`
- **`demo`**: Uses `https://api.coingecko.com/api/v3/onchain` with `x-cg-demo-api-key`
- **`public`**: Uses `https://api.geckoterminal.com/api/v2` (no API key required)

During each scan cycle, SentinelSol queries:
1. `/networks/solana/trending_pools` — Active Solana pools gaining on-chain momentum.
2. `/networks/solana/new_pools` — Newly created Solana liquidity pools.
3. `/pools/megafilter?networks=solana` — Multi-condition Solana pool screening (Pro tier; gracefully skipped in Demo/Public fallback).
4. `/networks/solana/tokens/{address}/info` — Token metadata, GT Score, and holder distribution for top flagged candidates.
5. `/networks/solana/pools/{pool_address}/trades?per_page=30` — Recent swap executions and anomalous trade flags.

*Powered by [CoinGecko API](https://www.coingecko.com/en/api/) & on-chain data provided by [GeckoTerminal](https://www.geckoterminal.com/).*

---

## How Solana is used

For every prioritized pool candidate, SentinelSol performs read-only JSON-RPC 2.0 verification against `SOLANA_RPC_URL` (mainnet-beta by default):
1. **`getAccountInfo` (`encoding: "jsonParsed"`)** on the base token's mint address:
   - Validates that the account owner is a canonical Solana token program: SPL Token (`TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA`) or Token-2022 (`TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb`).
   - Reads live `mintAuthority` and `freezeAuthority` fields, plus Token-2022 extensions (such as `permanentDelegate` and `mintCloseAuthority`).
2. **`getTokenSupply`** on the mint address:
   - Fetches live circulating token supply (`uiAmountString`) and decimals directly from the Solana cluster.

Pools with active mint/freeze authorities or high-risk Token-2022 extensions are classified as `CONTROL_RISK`, whereas mature, deep-liquidity pools with RPC-verified revoked authorities qualify for `VERIFIED_MOMENTUM`.

---

## Screenshots

### 1. Autonomous Agent Feed & Telemetry
![SentinelSol Agent Feed](docs/screenshots/01-agent-feed-telemetry.png)

### 2. Grounded Wash-Volume Anomaly Briefs
![SentinelSol Wash Volume Briefs](docs/screenshots/02-wash-volume-briefs.png)

### 3. Thin-Liquidity Traps & CoinGecko Attribution
![SentinelSol Thin Liquidity and Attribution](docs/screenshots/03-thin-liquidity-attribution.png)


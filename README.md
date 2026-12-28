# Mental Models V3

Zero-API, self-learning sports intelligence dashboard built for **Polymarket US** on **Cloudflare Workers + D1**.

## Active & Plug-In Models (`src/models/`)
- **NBA (Active — Model #1):** Bottom-up Game Lines (`ML`, `Spread`, `Total`), Player Props (`PTS`, `REB`, `AST`, `3PM`), and ESPN Injury Shock redistribution.
- **MCBB, NHL, NFL, CFB, Tennis (`ML`):** Plug-in ready slots in `src/models/registry.js`.

## Zero-Secret Architecture
- Uses Polymarket US's public, key-free data gateway (`https://gateway.polymarket.us`) and free ESPN public endpoints.
- Auto-initializes all Cloudflare D1 tables on first visit.
- Automated Crons: refreshes today's slate every 15 minutes (`*/15 * * * *`) and grades finished games + retrains weights hourly (`10 * * * *`).

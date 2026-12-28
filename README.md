# Mental Models V3.2

Zero-API, self-learning sports intelligence dashboard built for **Polymarket US** on **Cloudflare Workers + D1**.

## Active & Plug-In Models (`src/models/`)
- **NBA (Active — Model #1):** Bottom-up Game Lines (`ML`, `Spread`, `Total`), Full-Roster Player Props (`PTS`, `REB`, `AST`, `3PM`, `PRA`, `DD`, `TD`), ESPN Injury Shock redistribution, and Automated Boxscore Grading.
- **MCBB, NHL, NFL, CFB, Tennis (`ML`):** Plug-in ready slots in `src/models/registry.js` with sport-specific lock-in policies in `src/lockEngine.js`.

## Zero-Secret Architecture
- Reads live public Polymarket US odds & per-game market groups from `https://gateway.polymarket.us` (zero API keys).
- Adaptive Cron Cadence: 5-minute hot-window polling before official lineup deadlines; 15-minute idle polling when games are hours away; hourly grading & regularized Ridge self-learning.

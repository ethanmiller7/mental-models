# Mental Models

Mental Models is a read-only dashboard for NFL, NBA, CFB, CBB, and WCBB. It uses Polymarket US prices and updates without account sign-in or an open browser tab. Wayumsin is the optional matchup assistant.

## First launch

1. Create a new **public** GitHub repository.
2. Open **Settings → Pages**. Under **Build and deployment**, select **GitHub Actions** as the source.
3. For enhanced CFB coverage, add the free CollegeFootballData key as the repository secret **`CFBD_API_KEY`** under **Settings → Secrets and variables → Actions**. The pipeline uses cached, budgeted requests when a key is configured.
4. Push this project to `main`. The workflow runs ingestion, pregame refresh, grading, and deployment. If Pages was enabled after that push, use **Actions → Mental Models Autopilot → Run workflow** with **full** to deploy immediately. The successful Pages deployment displays the live URL.

The workflow uses the repository’s automatic `GITHUB_TOKEN`. The generation job can write the `data-ledger` branch. The deployment job publishes through the `github-pages` environment. A final job records the published checksum after Pages reports success. Use an environment without required reviewers to keep scheduled publishing automatic.

## Central Time schedule

| Trigger | Operation |
| --- | --- |
| 6:17 a.m. every day | Morning slate and history ingestion, followed by a broad refresh |
| Every hour at :02, :17, :32, :47 | Update schedules and projections, then reconcile verified finals and available official settlements |
| Every five minutes between broad refreshes | Check games in the final pregame hour and collect price, freeze, and closing evidence |
| Tuesday at 6:47 a.m. | Broad refresh and walk-forward model audit |

The workflow uses UTC cron and routes its morning and weekly jobs using Central Time. The morning run and the weekly audit replace their coincident broad refreshes. GitHub Actions can delay or skip scheduled runs. A pregame check refreshes the whole slate when 20 minutes have passed since the last broad check. The 15-minute freeze is a data cutoff, and each receipt records the actual observation and freeze timestamps. If there is no eligible pre-cutoff forecast, the site reports a missed freeze. An open, visible dashboard checks for new data every five minutes and moves started games to Results on the game clock.

The slate shows games for the current Central Time date. Results includes the frozen tracked contracts, settlement details, and the Model Health audit when outcomes are available.

## Data and forecasts

- The site displays projected scores and winner probabilities alongside Polymarket US main lines.
- The projected total is the mean combined score across simulations. The Over and Under probabilities come from each simulated score compared with the Polymarket line.
- Interactive Visuals shows how simulated final scores settle the main lines, adds a marker for a verified final score, and charts the pregame model and Polymarket observations collected since the chart was introduced.
- Expand a player prop to see the model stat forecast and the player's recent verified results against the same line. The Results calibration chart compares forecast rates with outcomes by market on matched pregame records.
- NFL and NBA props use verified Polymarket US contracts and follow the source's stat order. The board shows the higher-edge side of each player's main line, with players sorted by edge within each stat. Props without an edge appear last. College sports use game lines.
- Edge is the displayed model probability minus the displayed Polymarket probability. Paper results use the settlement value of the contract, including fractional payouts where supported.
- Results counts one outright winner call when a frozen model win probability exceeds 50% and one selected side per qualified spread, total, or player prop. The market ledger lists both contract sides.
- Coverage varies by sport, game, and market. Incomplete official settlement evidence can leave a grade pending until the source appears.
- Broadcast Nuggets queries historical evidence separately from the modeling inputs.
- Forecast input tests compare recent pace and verified availability with the live forecast and the same-time Polymarket quote. The first 50 paired settled games by sport and market form the initial evaluation cohort.
- Paper execution grades one contract per qualified side at the frozen buy price, with documented app/web fees. A limited pregame order book check can verify size when the exact price matches before the cutoff. Older records and quotes without a matching size check appear as quote-only estimates.

The models refresh their team and player inputs as verified results arrive. Each weekly calibration audit uses at least 50 earlier settled games and a fresh set of 20 later games per sport and market family. An update has to improve Brier score by more than the paired game-level uncertainty margin and improve log loss against both the frozen forecasts and the Polymarket midpoint. Passing coefficients apply to future forecasts. The audit keeps a record of which games it has already evaluated.

## Wayumsin

Open Wayumsin from a matchup to ask about the forecast, a player prop, pregame movement, or the settled results. Guided answers use the published data directly. Free-form questions can use the hosted Worker or supported on-device Chrome AI. Replies show which mode answered and link to the relevant records.

The source for the optional Cloudflare Worker is in `wayumsin/`. `node --test wayumsin/worker.test.mjs` checks the endpoint and its public-data resolver. Deploy the Worker with its Workers AI binding and set the public `endpoint` in `site/data/wayumsin.json` to its HTTPS `/ask` URL. The endpoint URL is public configuration.

## Archive and operation

The `data-ledger` branch holds frozen forecasts, grades, closing evidence, and the normalized working state needed between scheduled runs. Each update is a fast-forward commit. The workflow rejects edits or deletions to existing ledger files. State under `state/cache/` is eligible for the Actions cache and is excluded from ledger commits and Pages uploads. The default branch contains the application source.

Pages receives the generated `dist/` directory after validation. The workflow skips publishing when those files match the last successful deployment. A publication error leaves committed receipts available for a later run. Check the Model Health drawer for forecasting metrics and the workflow run for operational status.

The deployment uses GitHub’s current free standard Linux runners and public Pages hosting. GitHub Pages caps the published site at one gigabyte. [GitHub Pages limits](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits)

## Local checks

Use Python 3.12. Install Poppler when running live NBA injury and game-book ingestion.

```bash
python -m pip install --requirement requirements.lock
python -m unittest discover -s tests -v
python -m pipeline.run publish --state state --site dist
python -m pipeline.run validate --state state --site dist
python -m http.server 8000 --directory dist
```

Open [localhost:8000](http://localhost:8000) for the generated site. Add `python -m pipeline.run morning --state state --site dist` before publication to load available live data. The local `state/` and `dist/` directories are generated.

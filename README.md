# Mental Models

Mental Models is a read-only dashboard for NFL, NBA, CFB, CBB, and WCBB. It uses Polymarket US prices and updates without account sign-in or an open browser tab.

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

The workflow uses UTC cron and routes its morning and weekly jobs using Central Time. The morning run and the weekly audit replace their coincident broad refreshes. GitHub Actions can delay or skip scheduled runs. A pregame check refreshes the whole slate when 20 minutes have passed since the last broad check. A scheduled run can wait up to eight minutes for an upcoming forecast window to open, then retry only games that still need a fresh candidate. The 15-minute freeze is a data cutoff, and each receipt records the actual observation and freeze timestamps. If there is no eligible pre-cutoff forecast, the site reports a missed freeze. An open, visible dashboard checks for new data every five minutes and moves started games to Results on the game clock.

The slate shows games for the current Central Time date. Results includes the frozen tracked contracts, settlement details, and the Model Health audit when outcomes are available.

## Data and forecasts

- The site displays projected scores and winner probabilities alongside Polymarket US main lines.
- Official game lines combine a sports-only simulator, a drive or possession efficiency fit, and a separate margin and total fit. Weights are learned per sport from chronological forecasts of historical games and regularized toward an even blend. The available members share one joint distribution for scores and all main lines. Polymarket prices enter the comparison after the distribution has been computed.
- Official pro props blend the sports-only player simulation, similar-role histories, and fitted workload forecasts where the data and contract support them. Specialist weights are learned by prop category. Member coverage depends on the player's history and the settlement terms.
- Matchup cards display overall team records when ESPN supplies them. Upcoming men's and women's college basketball matchups use the AP Top 25, with the matchup scoreboard rank when the poll feed is unavailable. Recent completed matchups use the team details saved for that game.
- The projected total is the mean combined score across simulations. The Over and Under probabilities come from each simulated score compared with the Polymarket line.
- Interactive Visuals shows how simulated final scores settle the main lines, adds a marker for a verified final score, and charts the pregame model and Polymarket observations collected since the chart was introduced.
- Expand a player prop to see the model stat forecast and the player's recent verified results against the same line. The Results calibration chart compares forecast rates with outcomes by market on matched pregame records.
- NFL and NBA props use verified Polymarket US contracts and follow the source's stat order. The board shows the higher-edge side of each player's main line, with players sorted by edge within each stat. Props without an edge appear last. College sports use game lines.
- Edge is the displayed model probability minus the displayed Polymarket probability. Paper results use the settlement value of the contract, including fractional payouts where supported.
- Results tracks Moneyline, Spread, and Total separately. Each track scores one side of the exact frozen main contract when the model has a clear side above 50%. The outright winner record also covers games with a verified final score and a standalone model winner. The market ledger lists both contract sides and marks the tracked forecast.
- Player Prop Results opens to the Main record. It counts props with a verified pregame Polymarket price below 90% and excludes first, team first, and anytime touchdown scorer contracts. All props shows the complete record with the original grades.
- When a tracked side above 50% was a frozen Pass or Caution, Results labels a loss **Good skip** and a win **Would have hit** alongside the official grade. This applies to main game lines across all five sports and to the higher-probability NFL and NBA prop side.
- Coverage varies by sport, game, and market. Incomplete official settlement evidence can leave a grade pending until the source appears.
- Broadcast Nuggets queries historical evidence separately from the modeling inputs.
- Forecast input tests log independent and conservatively market-adjusted trials for pace, availability, and sport-specific inputs. They compare the same pregame contract with the live model and the Polymarket midpoint. The original 50-game scorecard remains available as an early evaluation cohort.
- The independent forecast comparison evaluates opponent-adjusted game lines and opportunity-based pro props. It saves eligible forecasts before the existing cutoff and publishes the results in `data/results.json` under `independent_trials`. Each market family reports distinct games, settled contracts, and paired Brier and log-loss scores against the live model and the same frozen Polymarket midpoint. The 50-game mark starts a review. A separate subset tracks gaps of at least 10 percentage points.
- The NFL confirmed starter workload trial compares pass-attempt forecasts for quarterbacks with limited starting history. Matched official team announcements and past starter workloads feed the pregame experiment. Results lists it under Player prop experiments when eligible forecasts freeze.
- The separate NFL confirmed-active trial uses explicit official game-day confirmations for players with uncertain injury designations. It tests the existing simulated workload conditional on playing on the exact frozen contracts. Results compares the trial with the current model and Polymarket on settled binary outcomes.
- Pregame coverage shows the quote and availability observations collected near 60, 30, 15, and 5 minutes before start. Each observation has its actual recorded time. Late observations supplement the 15-minute freeze.
- After-cost paper results track one side per qualifying exact contract, including moneylines when available. The paper rule compares expected settlement payout with the buy price and standard app/web fee, with a one-cent buffer. Quote-only estimates and entries with verified order size have separate returns. Earlier paper selections remain in their historical report.

The official ensemble refreshes team and player inputs as verified results arrive. Frozen forecasts carry model versions for grading. The weekly calibration audit still maintains legacy market-adjusted comparison coefficients from their matching receipts. Official ensemble weights come from the point-in-time sports data fits.

## Sportsbook betting splits

For the free DraftKings feed, create a [PropLine API key](https://prop-line.com/) and set the Actions repository secret `MM_PROPLINE_API_KEY`. The collector polls the league board on broad refreshes and near approaching cutoffs, with one shared per-sport request interval. It encrypts the snapshots and test forecasts before writing ledger records. The Results page shows counts for stale splits, different lines, missing prices, missed freezes, and other capture outcomes.

The public matchup tab shows the split direction and can retrieve DraftKings’ reported percentages for the selected fixture from the [display Worker](workers/propline-display/worker.mjs). The Worker keeps a temporary private cache populated by Autopilot using signed GitHub identity tokens. `MM_PROPLINE_DISPLAY_URL` overrides the public Worker origin. Set `PROPLINE_DISPLAY_AUDIENCE` to that same HTTPS origin in [the Worker configuration](workers/propline-display/wrangler.toml). The exact shares stay out of the Pages release. The matchup links to the official board when the Worker has no reading.

A higher share of money than tickets reflects a larger average wager on that side. The splits-only test and a separate splits-plus-price-movement test learn per sport and market from verified, exact-contract results. The combined test compares the two adjustments on the same future games, alongside the frozen live model and Polymarket. It reports major model–market disagreements separately. Both tests have zero official model weight pending review.

An optional `MM_PROPLINE_ARCHIVE_KEY` can hold an independent, randomly generated secret to preserve archived evidence across PropLine API key rotations. Set it before the first collection if using it. Keep the archival secret consistent for the life of the captures. Without an independent archival secret, rotating the API key will make earlier PropLine snapshots unreadable.

An optional sportsbook feed can supply ticket and money percentages for main moneylines, spreads, and totals. Use a source with permission to publish the percentages on a public dashboard and to retain the normalized observations in the public forecast ledger. Configure the normalized HTTPS endpoint in the repository secret `MM_SPORTSBOOK_SPLITS_URL` and its optional bearer token in `MM_SPORTSBOOK_SPLITS_TOKEN`.

The endpoint returns the following data. IDs and scheduled time identify an exact ESPN fixture. `book` identifies a single sportsbook, and `aggregate` identifies an aggregate provided by a licensed source.

```json
{
  "version": 1,
  "source": "Licensed provider",
  "fixtures": [
    {
      "sport": "NBA",
      "game_id": "401000000",
      "away_id": "1",
      "home_id": "2",
      "start": "2026-12-14T00:00:00Z",
      "markets": [
        {
          "family": "spread",
          "line": -3.5,
          "kind": "book",
          "provider": "Example sportsbook",
          "provider_id": "example-book",
          "as_of": "2026-12-13T23:34:00Z",
          "scope": "full_game",
          "includes_overtime": true,
          "settlement": "binary",
          "sides": [
            {"key": "home", "tickets": 0.41, "handle": 0.65},
            {"key": "away", "tickets": 0.59, "handle": 0.35}
          ]
        }
      ]
    }
  ]
}
```

Use the signed home handicap for a spread, a positive line for a total, or `null` for moneyline. Total sides are `over` and `under`. Both percentages are fractions. Preserve the source timestamp. The snapshot must be observed before the forecast to enter a test. Consensus prefers the supplied aggregate, or gives each distinct book reporting the same line equal weight. The tab shows different lines with their source thresholds. Only an exact, fresh match enters the sportsbook test. It learns from verified outcomes, can shift test forecasts by up to 3 percentage points, and has zero official weight pending review. The dashboard shows unavailable splits when a feed has no verified rows.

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

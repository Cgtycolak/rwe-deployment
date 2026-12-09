# PTF model (shadow)

Day-ahead PTF forecast for D+1, 24 hours with P10/P50/P90, issued at 10:00 Istanbul
time on D-1. Runs in shadow: nothing in the Flask app imports this folder, and no
dashboard tab shows it until, over 14 live days, it has the lowest WMAPE of the
dashboard's D+1 forecasts ("Our model", `public.model_forecast_ptf`, and Meteologica)
and is the closest forecast on more days than any other.

A D+2 forecast (issued at 10:00 on D-2) runs the same way, with its own two models and
tables, against "Our model" D+2 (`public.model_forecast_sfc`) and Meteologica D+2
(`public."meteologica_forecast_d+2"`). Its trial is 28 live days: two days ahead every
forecast is the closest on fewer days, and over 14 days the rule failed a better model too
often in the backtest (55% of 14-day windows passed, 73% of 28-day ones).

## Rules the code keeps

- **What was known at the time.** Every input for day D is the value from the latest
  issue made before D-1 10:00. Meteologica forecasts come from the xTraders archive,
  which keeps every issue with its issue time; the `meteologica.*` tables in Supabase
  keep only the last issue per hour and would leak.
- **Prices**: PTF of D-1 (published D-2 ~14:00) and earlier. Gas reference price of D-3
  (the D-2 price may not be published by 10:00 on D-1). USD/TRY from D-1's PTF in TL and USD.
  For D+2 everything moves one day back (`horizon=2` in `build.py`): PTF of D-2 and earlier,
  gas price of D-4, and training and band calibration stop at D-2.
- **Cap**: `PRICE_CAPS` in `settings.py`. Add a row when EPDK changes the limit.
- All timestamps are naive Istanbul time (UTC+3 all year since 2016).

## Running it

Own venv, so the dashboard's `requirements.txt` is untouched:

```bash
/opt/homebrew/bin/python3.12 -m venv ptf_model/.venv
ptf_model/.venv/bin/pip install -r ptf_model/requirements.txt

ptf_model/.venv/bin/python -m ptf_model.xtraders download   # ~2 GB of month ZIPs, resumable
ptf_model/.venv/bin/python -m ptf_model.sources             # PTF, gas price, stored benchmarks
ptf_model/.venv/bin/python -m ptf_model.build               # features_c10 / features_c07
ptf_model/.venv/bin/python -m ptf_model.backtest sweep      # pick variants on Jun-Aug 2026
ptf_model/.venv/bin/python -m ptf_model.backtest gate       # score them on Sep-Nov 2026
```

The same with `--horizon 2` (build: `--horizon 2 --cutoff 10`) does D+2; its files start with
`h2_` (`features_h2_c10.parquet`, `benchmarks_h2.parquet`, `backtest/h2_*`). On a laptop
set `PTF_WORKERS=1` (a fanless laptop stays cool that way): build, sweep, gate and safety run
for D+2 then take about 70 minutes.

Credentials come from the repo's `.env`: `XTRADERS_USERNAME`/`XTRADERS_PASSWORD`,
`USERNAME`/`PASSWORD` (EPIAS), `SUPABASE_USER`/`SUPABASE_PASSWORD`. Data lives in
`ptf_model/data/` (git-ignored).

## Live shadow job (Modal)

`modal_app.py` deploys the app `rwe-ptf-shadow`: runs at 06:50 (cut-off 07:00) and 09:50
(cut-off 10:00, the official forecast), Istanbul time, about 2 minutes on 2 CPUs. Each run saves
the latest Meteologica issue of every product (the current month's archive appears only
after some days), refreshes PTF and gas prices, retrains both models (`main` with
Meteologica's price forecast, `no_meteo` as the fallback) and inserts D+1 into Render
Postgres. If Meteologica's price forecast is missing or stale, `no_meteo` becomes the
official forecast.

Right after D+1, the 09:50 run forecasts D+2 in the same container from the inputs it has
just fetched (no second refresh, so the cost stays small and every input was issued before
10:00). A D+2 failure is logged in `ptf_shadow_run_d2` and does not make Modal retry D+1.

```bash
ptf_model/.venv/bin/modal deploy -m ptf_model.modal_app                    # after any code change
ptf_model/.venv/bin/modal run -m ptf_model.modal_app::dry_run              # tomorrow, no writes
ptf_model/.venv/bin/modal run -m ptf_model.modal_app::dry_run --horizon 2  # the day after
ptf_model/.venv/bin/python -m ptf_model.live --cutoff 10 --replay 2026-11-30   # local replay
ptf_model/.venv/bin/python -m ptf_model.live --cutoff 10 --horizon 2 --replay 2026-11-30
```

- Modal secret `rwe-ptf-model`: the credentials above plus `PTF_DB_URL` (Render Postgres URL).
- Modal volume `rwe-ptf-model-data`: `vintages/`, `live_issues/`, `ptf.parquet`, `grf.parquet`.
- Render tables, created and only inserted into by the job: `ptf_shadow_forecast` (one row per
  delivery hour, cut-off and model; `source='backtest'` rows for November 2026 seed the band
  calibration) and `ptf_shadow_run` (status, degraded inputs, whether "Our model" was already
  stored at run time).
- D+2 has its own pair, `ptf_shadow_forecast_d2` and `ptf_shadow_run_d2` (`store.TABLES`), seeded
  with the November 2026 D+2 backtest (`source='backtest'`). The first live D+2 forecast, for
  2026-12-11, was issued at 11:20 on 2026-12-09 by a one-off run after the 10:00 cut-off, from the
  inputs on the volume (`build()` keeps only those issued before the cut-off); "Our model" had not
  stored its D+2 for that day yet. The scheduled runs take over from 2026-12-10.
- Scoreboard: `/shadow/ptf` on the dashboard (login, not in the sidebar), with a D+1 / D+2
  switch (`/shadow/ptf#d2` opens D+2). D+1 scoring starts on 2026-12-05; the 2026-12-04
  forecast was issued with empty price-history inputs (fixed in `build.price_history`) and is
  kept but not scored. D+2 scoring starts on 2026-12-11.
- A replay must reproduce the backtest for that day exactly; `build(..., as_of_day=D)` drops
  every price from D on so a replay sees what the live job sees.

## Backtest results (v1, chosen on Jun-Aug 2026, scored on later data)

| Window | New main | New no_meteo | Meteologica | "Our model" | Days won vs "Our model" |
|---|---|---|---|---|---|
| Sep-Nov 2026, daily retrain | 11.0% WMAPE | 11.3% | 12.8% | 13.3% | 68/91 |
| Dec 2025-Nov 2026, weekly retrain | 13.2% | 14.4% | 14.8% | 16.9% | 288/365 |

Weak spot: zero-price hours (MAE 67 TL against 59 for "Our model" over 416 such hours).

D+2 (main: rel, Meteologica's price, half-life 120 days, mean of trees and ridge; no_meteo:
TL, half-life 120 days, trees), against the stored D+2 forecasts:

| Window | New main | New no_meteo | Meteologica D+2 | "Our model" D+2 | Days closest (new / ours / Meteologica) |
|---|---|---|---|---|---|
| Sep-Nov 2026, daily retrain | 11.9% WMAPE | 12.4% | 14.0% | 13.6% | 45 / 26 / 20 |
| Jan-Nov 2026, weekly retrain | 15.8% | 16.8% | 17.4% | 18.4% | 165 / 82 / 87 |

Meteologica D+2 was lower in April and May 2026 (zero-price hours again); Meteologica's
stored D+2 starts in January 2026, so there is no December 2025.

## Files

- `xtraders.py`: archive download and parsing into (issue, target, value) rows
- `sources.py`: EPIAS PTF and gas reference price, stored benchmark forecasts from Supabase
- `build.py`: the hourly feature table as known at the cut-off
- `model.py`: LightGBM quantiles plus ridge; `Variant` sets scale, inputs, recency weighting
- `backtest.py`: walk-forward retraining, band calibration and the scoreboard
- `live.py`: one scheduled run (refresh, retrain, forecast, store), D+1 or D+2
- `store.py`: the Render tables, one pair per horizon
- `modal_app.py`: Modal image, volume, secret and schedules

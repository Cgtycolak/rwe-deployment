# PTF model (shadow)

Day-ahead PTF forecast for D+1, 24 hours with P10/P50/P90, issued at 10:00 Istanbul
time on D-1. Runs in shadow: nothing in the Flask app imports this folder, and no
dashboard tab shows it until, over 14 live days, it has the lowest WMAPE of the
dashboard's D+1 forecasts ("Our model", `public.model_forecast_ptf`, and Meteologica)
and is the closest forecast on more days than any other.

A D+2 forecast runs the same way, with a 13:00 cut-off on D-2, written at about 13:20
once the day-ahead auction has published D-1's price (by about 13:15), with its own two
models and tables, against "Our model" D+2 (`public.model_forecast_sfc`) and Meteologica
D+2 (`public."meteologica_forecast_d+2"`). Its trial is 28 live days, set when D+2 ran at
10:00, where the rule passed only 55% of 14-day backtest windows.

## Rules the code keeps

- **What was known at the time.** Every input for day D is the value from the latest
  issue made before D-1 10:00. Meteologica forecasts come from the xTraders archive,
  which keeps every issue with its issue time; the `meteologica.*` tables in Supabase
  keep only the last issue per hour and would leak.
- **Prices**: PTF of D-1 (published D-2 ~14:00) and earlier. Gas reference price of D-3
  (the D-2 price may not be published by 10:00 on D-1). USD/TRY from D-1's PTF in TL and USD.
  For D+2 (`horizon=2`, cut-off 13 in `build.py`): Meteologica issues from before D-2 13:00,
  the same PTF days as D+1 (D-1's comes from the day-ahead auction, which EPIAS publishes as
  the interim PTF, `interim-mcp`, by about 13:15 and as the final one at about 14:00),
  USD/TRY from D-2 (the interim PTF has no USD price), and the gas price of D-4.
  `settings.price_lag()` and `settings.fx_lag()` give the last known PTF and USD/TRY days
  for a horizon and cut-off. Earlier D+2 setups: at 10:00 on D-2, knowing only D-2's
  price (files `h2_`), and on 2026-12-09 at 14:00, waiting for the final PTF (`h2_c14_`).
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

The same with `--horizon 2 --cutoff 13` does D+2; its files are `features_h2_c13.parquet`,
`benchmarks_h2.parquet` and `backtest/h2_c13_*`. On a laptop set `PTF_WORKERS=1` (a fanless
laptop stays cool that way): build, sweep, gate and safety run for D+2 then take about 70
minutes.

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

D+2 (cut-off 13:00) has two scheduled functions. At 12:58 `issues_1300` saves the latest
Meteologica issues on the smallest container (Meteologica issues demand, wind and solar
again at about 13:15, after the cut-off). At 13:15 `run_1300`, on 1 CPU, takes D-1's
price as EPIAS's interim PTF (the final one, with the USD price, appears only at about
14:00); if it is not out yet, it re-fetches every minute with one login for up to 40
minutes, then goes ahead and notes it. Its Modal timeout is 60 minutes for that reason.
Modal bills the reserved CPU and memory while a run waits, which is why the waiting is
not done before the cut-off. The interim price is saved without its USD price, and the
next run's refresh replaces it with the final one.

```bash
ptf_model/.venv/bin/modal deploy -m ptf_model.modal_app                    # after any code change
ptf_model/.venv/bin/modal run -m ptf_model.modal_app::dry_run              # tomorrow, no writes
ptf_model/.venv/bin/modal run -m ptf_model.modal_app::dry_run --horizon 2  # the day after, 13:00
ptf_model/.venv/bin/python -m ptf_model.live --cutoff 10 --replay 2026-11-30   # local replay
ptf_model/.venv/bin/python -m ptf_model.live --cutoff 13 --horizon 2 --replay 2026-11-30
```

- Modal secret `rwe-ptf-model`: the credentials above plus `PTF_DB_URL` (Render Postgres URL).
- Modal volume `rwe-ptf-model-data`: `vintages/`, `live_issues/`, `ptf.parquet`, `grf.parquet`.
- Render tables, created and only inserted into by the job: `ptf_shadow_forecast` (one row per
  delivery hour, cut-off and model; `source='backtest'` rows for November 2026 seed the band
  calibration) and `ptf_shadow_run` (status, degraded inputs, whether "Our model" was already
  stored at run time).
- D+2 has its own pair, `ptf_shadow_forecast_d2` and `ptf_shadow_run_d2` (`store.TABLES`), seeded
  with the November 2026 D+2 backtest at each cut-off (`source='backtest'`). Two D+2 forecasts
  for 2026-12-11 were made at earlier cut-offs on 2026-12-09, at 10:00 (issued 11:20) and at
  14:00 (written 14:01 after waiting for the final price); they stay in the table but are not
  scored. Scored D+2 starts with the 13:00 run of 2026-12-10, for 2026-12-12.
- Scoreboard: `/shadow/ptf` on the dashboard (login; "PTF Shadow Model" in the sidebar), with a D+1 / D+2
  switch (`/shadow/ptf#d2` opens D+2). D+1 scoring starts on 2026-12-05; the 2026-12-04
  forecast was issued with empty price-history inputs (fixed in `build.price_history`) and is
  kept but not scored. D+2 scoring starts on 2026-12-12.
- A replay must reproduce the backtest for that day exactly; `build(..., as_of_day=D)` drops
  every price from D on so a replay sees what the live job sees.

## Backtest results (v1, chosen on Jun-Aug 2026, scored on later data)

| Window | New main | New no_meteo | Meteologica | "Our model" | Days won vs "Our model" |
|---|---|---|---|---|---|
| Sep-Nov 2026, daily retrain | 11.0% WMAPE | 11.3% | 12.8% | 13.3% | 68/91 |
| Dec 2025-Nov 2026, weekly retrain | 13.2% | 14.4% | 14.8% | 16.9% | 288/365 |

Weak spot: zero-price hours (MAE 67 TL against 59 for "Our model" over 416 such hours).

D+2 at 13:00 (main: rel, Meteologica's price, half-life 240 days, mean of trees and ridge;
no_meteo: TL, half-life 240 days, trees), against the stored D+2 forecasts:

| Window | New main | New no_meteo | Meteologica D+2 | "Our model" D+2 | Days won vs "Our model" |
|---|---|---|---|---|---|
| Sep-Nov 2026, daily retrain | 11.5% WMAPE | 11.8% | 14.0% | 13.6% | 65/91 |
| Jan-Nov 2026, weekly retrain | 15.0% | 15.5% | 17.4% | 18.4% | 253/334 |

Lowest every month of 2026 except May (40.5% against Meteologica's 40.1%); the closest
forecast on 201 of 334 days ("Our model" D+2 65, Meteologica 68); P10-P90 band 82%. The
neutral rule passes 85% of 14-day and 93% of 28-day windows. Meteologica's stored D+2
starts in January 2026, so there is no December 2025.

Earlier D+2 setups: at 14:00 (with Meteologica's 13:13-13:50 issues and D-1's USD/TRY) the
main model scored the same, 11.5% and 15.0%, so the later issues add nothing measurable;
at 10:00 on D-2, without D-1's price, it scored 11.9% on Sep-Nov 2026 and 15.8% on Jan-Nov
2026 (weekly retrain), and lost April and May to Meteologica.

## Files

- `xtraders.py`: archive download and parsing into (issue, target, value) rows
- `sources.py`: EPIAS PTF and gas reference price, stored benchmark forecasts from Supabase
- `build.py`: the hourly feature table as known at the cut-off
- `model.py`: LightGBM quantiles plus ridge; `Variant` sets scale, inputs, recency weighting
- `backtest.py`: walk-forward retraining, band calibration and the scoreboard
- `live.py`: one scheduled run (refresh, retrain, forecast, store), D+1 or D+2
- `store.py`: the Render tables, one pair per horizon
- `modal_app.py`: Modal image, volume, secret and schedules

"""The daily shadow run: refresh inputs, retrain, forecast D+1 (or D+2), store.

Scheduled on Modal (modal_app.py) shortly before 07:00 and 10:00 Istanbul time.
Each run:
1. saves the latest Meteologica issue of every product, and refreshes the current
   and previous month archives when Meteologica has them;
2. refreshes recent PTF and gas reference prices from EPIAS;
3. rebuilds the feature table for its cut-off and retrains both models on every
   day whose price was out (the main model with Meteologica's price forecast, and
   the standalone fallback without it);
4. widens or narrows the P10/P90 band by the misses of the last 28 days;
5. inserts the 24 hours of the delivery day for both models, never overwriting
   earlier rows.

D+2 has a 13:00 cut-off (settings.D2_CUTOFF): Meteologica's issues are saved at 12:58
(modal_app.issues_1300), and the run at 13:15 takes D-1's price from the day-ahead
auction, which EPIAS publishes as the interim PTF by about 13:15 (final at about
14:00), so it knows the same TL prices as D+1 does at 10:00. If neither is out yet, it
checks every minute for up to 40 minutes. D+2 has its own models and tables
(store.TABLES), kept apart from D+1's.

    python -m ptf_model.live --cutoff 10 --dry-run               # everything except the DB writes
    python -m ptf_model.live --cutoff 13 --horizon 2 --replay 2026-11-30
"""
import argparse
import os
import sys
import time
import traceback
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptf_model import build, sources, store, xtraders
from ptf_model.backtest import CALIBRATION_DAYS, calibrate
from ptf_model.model import PtfModel, Variant
from ptf_model.settings import D2_CUTOFF, LIVE_ISSUES, UTC_OFFSET_HOURS, VINTAGES, XTRADERS_CONTENTS, price_lag

# 'v1-d2-2026-12' was D+2 at the 10:00 cut-off and 'v2-d2-c14-2026-12' at 14:00 (one
# forecast each, for 2026-12-11)
MODEL_VERSION = {1: 'v1-2026-12', 2: 'v3-d2-c13-2026-12'}
# Wait for D-1's price this long when a cut-off after the auction finds it missing
PTF_WAIT_TRIES, PTF_WAIT_S = 40, 60
# Per horizon: chosen on the Jun-Aug 2026 validation window, passed the Sep-Nov 2026 gate
# (D+2 at its 13:00 cut-off)
MODELS = {
    1: {'main': Variant(scale='rel', meteo=True, half_life=120.0, point='avg'),
        'no_meteo': Variant(scale='rel', meteo=False, half_life=60.0, point='lgb')},
    2: {'main': Variant(scale='rel', meteo=True, half_life=240.0, point='avg'),
        'no_meteo': Variant(scale='tl', meteo=False, half_life=240.0, point='lgb')},
}
CORE_INPUTS = ['demand', 'wind', 'pv_licensed', 'pv_unlicensed', 'hydro_dam', 'hydro_ror']
# An input older than this at the cut-off marks the forecast as degraded
STALE_HOURS = 12
# Meteologica's price forecast is issued about twice a day
PRICE_STALE_HOURS = 30


def istanbul_now():
    return datetime.utcnow() + timedelta(hours=UTC_OFFSET_HOURS)


def refresh_meteologica(log, archives=True):
    """Save the latest issue of every product; refresh month archives that exist."""
    client = xtraders.Client()
    today = istanbul_now().date()
    first = today.replace(day=1)
    prev = (first - timedelta(days=1)).replace(day=1)
    for product, cid in XTRADERS_CONTENTS.items():
        try:
            doc = client.latest(cid)
            df = xtraders.read_issue(doc)
            path = LIVE_ISSUES / str(cid) / f"{doc.get('update_id', 'unknown')}.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(path, index=False)
        except Exception as e:  # one product failing must not stop the run
            log.append(f'{product}: latest issue failed ({e})')
        for month in (prev, first) if archives else ():
            cache = VINTAGES / str(cid) / f'{month.year}-{month.month:02d}.parquet'
            fetched = datetime.fromtimestamp(cache.stat().st_mtime) if cache.exists() else None
            if month == prev:
                # Refetched until a copy from a few days after the month's end is held
                if fetched and fetched.date() >= first + timedelta(days=3):
                    continue
            elif fetched and datetime.now() - fetched < timedelta(hours=20):
                # The current month's archive grows all month; once a day is enough
                continue
            try:
                blob = client.month_archive(cid, month.year, month.month)
            except Exception as e:
                log.append(f'{product} {month:%Y-%m} archive failed ({e})')
                continue
            if blob:
                cache.parent.mkdir(parents=True, exist_ok=True)
                xtraders.read_archive(blob).to_parquet(cache, index=False)


def ours_present(day, horizon=1):
    """Whether "Our model" had already stored its forecast for `day` (fairness check)."""
    try:
        from sqlalchemy import text
        eng = sources_supabase_engine()
        ours_table = sources.BENCHMARK_TABLES[horizon][0]
        with eng.connect() as c:
            n = c.execute(text(f'SELECT count(*) FROM {ours_table} WHERE date >= :a AND date < :b'),
                          {'a': day, 'b': day + timedelta(days=1)}).scalar()
        eng.dispose()
        return n >= 24
    except Exception:
        return None


def sources_supabase_engine():
    from sqlalchemy import create_engine
    from sqlalchemy.engine import URL
    return create_engine(URL.create('postgresql+psycopg2', os.getenv('SUPABASE_USER'), os.getenv('SUPABASE_PASSWORD'),
                                    'aws-0-us-east-2.pooler.supabase.com', 5432, 'postgres'),
                         connect_args={'options': '-c default_transaction_read_only=on', 'connect_timeout': 15})


def wait_for_ptf(day, notes):
    """Re-fetch prices until all 24 hours of `day` are out, final or else interim, for up
    to 40 minutes. An interim price is saved without its USD price; the next run's
    refresh replaces it with the final one. One EPIAS login for the whole wait: logging
    in on every try risks its login limit."""
    from ptf_model.settings import DATA
    session = sources.epias_session()
    for i in range(PTF_WAIT_TRIES + 1):
        recent = sources.fetch_ptf(session, start=date.today() - timedelta(days=2))
        interim = (recent['time'].dt.normalize() == pd.Timestamp(day)).sum() < 24
        if interim:
            recent = pd.concat([recent, sources.fetch_interim_ptf(session, day)], ignore_index=True)
        ptf = sources._merge(DATA / 'ptf.parquet', recent, 'time')
        if (ptf['time'].dt.normalize() == pd.Timestamp(day)).sum() >= 24:
            if i:
                notes.append(f'waited {i * PTF_WAIT_S // 60} min for the PTF of {day}')
            if interim:
                notes.append(f'interim PTF of {day}')
            return True
        if i < PTF_WAIT_TRIES:
            time.sleep(PTF_WAIT_S)
    notes.append(f'PTF of {day} not published by {istanbul_now():%H:%M}')
    return False


def forecast(df, day, eng=None, horizon=1, cutoff_hour=10):
    """Train both models on the days whose price was out and forecast `day`.

    Same split as backtest.walk_forward. Returns {model: DataFrame}.
    """
    day = pd.Timestamp(day)
    lag = price_lag(horizon, cutoff_hour)
    known = day - timedelta(days=lag - 1)
    train = df[(df['day'] < known) & df['ptf'].notna() & (df['day'] >= '2023-01-08')]
    rows = df[df['day'] == day]
    if len(rows) != 24:
        raise RuntimeError(f'{len(rows)} feature rows for {day}, expected 24')
    out = {}
    for name, v in MODELS[horizon].items():
        p = PtfModel(v).fit(train, pd.Timestamp(day)).predict(rows)
        p['time'] = rows['time'].to_numpy()
        raw = p[['time', 'p10', 'p50', 'p90']].copy()
        if eng is not None:
            past = store.past_forecasts(eng, name, known - timedelta(days=CALIBRATION_DAYS), day, horizon,
                                        cutoff_hour)
            both = pd.concat([past, raw], ignore_index=True)
        else:
            both = raw
        cal = calibrate(both, df, lag=lag)
        cal = cal[cal['time'].isin(raw['time'])].reset_index(drop=True)
        cal['p10_raw'] = raw['p10'].to_numpy()
        cal['p90_raw'] = raw['p90'].to_numpy()
        out[name] = cal
    return out


def input_health(rows):
    """(degraded, notes, max age) for the delivery day's inputs."""
    notes = []
    ages = {c: rows[f'{c}_age_h'].max() for c in CORE_INPUTS + ['price_meteo']}
    for c in CORE_INPUTS:
        if rows[c].isna().any():
            notes.append(f'{c} missing')
        elif ages[c] > STALE_HOURS:
            notes.append(f'{c} {ages[c]:.0f} h old')
    meteo_ok = rows['price_meteo'].notna().all() and ages['price_meteo'] <= PRICE_STALE_HOURS
    if not meteo_ok:
        notes.append('Meteologica price forecast missing or stale: fallback model is official')
    for c in ['ptf_lag24', 'gas_cost', 'res_ror_d24', 'res_ror_d168']:
        if rows[c].isna().any():
            notes.append(f'{c} missing')
    age_max = float(np.nanmax(list(ages.values()))) if ages else None
    return bool(notes), notes, meteo_ok, age_max


def run(cutoff_hour, dry_run=False, replay_day=None, horizon=1, refresh=True):
    """Forecast `horizon` days ahead. replay_day (dry runs only) forecasts a past day as of
    its cut-off. refresh=False reuses the inputs an earlier run of the same job fetched."""
    started = istanbul_now()
    day = replay_day or started.date() + timedelta(days=horizon)
    t0 = time.time()
    notes = []
    eng = None if dry_run else store.engine()
    if eng is not None:
        store.ensure_tables(eng, horizon)
    status, official, age_max, present = 'failed', None, None, None
    try:
        if replay_day is None and refresh:
            refresh_meteologica(notes)
            sources.refresh_recent()
            if price_lag(horizon, cutoff_hour) < horizon:
                # A cut-off after the auction: D-1's price is an input, wait for it
                wait_for_ptf(day - timedelta(days=1), notes)
        present = ours_present(day, horizon)
        df = build.build(cutoff_hour, as_of_day=day, horizon=horizon)
        rows = df[df['day'] == pd.Timestamp(day)]
        degraded, health, meteo_ok, age_max = input_health(rows)
        notes += health
        preds = forecast(df, day, eng, horizon, cutoff_hour)
        official = 'main' if meteo_ok else 'no_meteo'
        status = 'dry_run' if dry_run else ('degraded' if degraded else 'ok')
        records = []
        issued = istanbul_now()   # after any wait for prices: when the forecast was made
        for name, p in preds.items():
            for r in p.itertuples():
                records.append({
                    'target_time': r.time.to_pydatetime(), 'cutoff_hour': cutoff_hour, 'model': name,
                    'official': name == official, 'issue_time': issued,
                    'p10': float(r.p10), 'p50': float(r.p50), 'p90': float(r.p90),
                    'p10_raw': float(r.p10_raw), 'p90_raw': float(r.p90_raw),
                    'degraded': degraded, 'source': 'live', 'model_version': MODEL_VERSION[horizon]})
        if dry_run:
            show = preds[official][['time', 'p10', 'p50', 'p90']].round(0)
            print(show.to_string(index=False))
        else:
            written = store.insert_forecasts(eng, records, horizon)
            notes.append(f'{written} rows written')
    except Exception:
        notes.append(traceback.format_exc(limit=5))
        raise
    finally:
        summary = dict(started_at=started, delivery_day=day, cutoff_hour=cutoff_hour, status=status,
                       official_model=official, notes='; '.join(notes)[:4000], input_age_max_h=age_max,
                       ours_present=present, duration_s=round(time.time() - t0, 1))
        print({'horizon': horizon, **summary}, flush=True)
        if eng is not None:
            store.log_run(eng, horizon, **summary)
    return status


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--cutoff', type=int, choices=[7, 10, D2_CUTOFF], required=True)
    ap.add_argument('--horizon', type=int, choices=[1, 2], default=1)
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--replay', help='YYYY-MM-DD: forecast this past day as of its cut-off (implies --dry-run)')
    args = ap.parse_args()
    if (args.horizon == 2) != (args.cutoff == D2_CUTOFF):
        ap.error(f'D+2 is forecast at the {D2_CUTOFF}:00 cut-off, D+1 at 07:00 or 10:00')
    from dotenv import load_dotenv
    from ptf_model.settings import ENV_FILE
    load_dotenv(ENV_FILE)
    replay = date.fromisoformat(args.replay) if args.replay else None
    run(args.cutoff, dry_run=args.dry_run or replay is not None, replay_day=replay, horizon=args.horizon)

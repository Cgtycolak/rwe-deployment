"""The shadow forecast tables in the dashboard's Render Postgres.

The job owns these tables: it creates them if missing and only ever inserts.
A forecast row is never updated once written, so what is stored is what was
issued. The dashboard reads them for the private scoreboard page.

    ptf_shadow_forecast  one row per delivery hour, cut-off and model
    ptf_shadow_run       one row per job run (status, degraded inputs, timings)

The D+2 forecast has its own pair, ptf_shadow_forecast_d2 and ptf_shadow_run_d2, with
the same columns, so a D+2 row never meets a D+1 row for the same delivery hour.
"""
import os

import pandas as pd
from sqlalchemy import column, create_engine, table, text
from sqlalchemy.dialects.postgresql import insert as pg_insert

# (forecast table, run table) per horizon in days
TABLES = {1: ('ptf_shadow_forecast', 'ptf_shadow_run'),
          2: ('ptf_shadow_forecast_d2', 'ptf_shadow_run_d2')}

DDL = """
CREATE TABLE IF NOT EXISTS {forecast} (
    target_time   timestamp        NOT NULL,  -- delivery hour, Istanbul time
    cutoff_hour   smallint         NOT NULL,  -- inputs issued before this hour on D-horizon
    model         text             NOT NULL,  -- 'main' or 'no_meteo'
    official      boolean          NOT NULL,  -- the model this run stood behind
    issue_time    timestamp        NOT NULL,  -- when the job wrote it, Istanbul time
    p10           double precision,
    p50           double precision,
    p90           double precision,
    p10_raw       double precision,           -- before the band calibration
    p90_raw       double precision,
    degraded      boolean          NOT NULL DEFAULT false,
    source        text             NOT NULL DEFAULT 'live',  -- 'live' or 'backtest' (seed)
    model_version text             NOT NULL,
    PRIMARY KEY (target_time, cutoff_hour, model)
);
CREATE TABLE IF NOT EXISTS {run} (
    id              serial PRIMARY KEY,
    started_at      timestamp NOT NULL,
    delivery_day    date      NOT NULL,
    cutoff_hour     smallint  NOT NULL,
    status          text      NOT NULL,      -- 'ok', 'degraded', 'failed', 'dry_run'
    official_model  text,
    notes           text,
    input_age_max_h double precision,
    ours_present    boolean,                 -- "Our model" rows for the day existed at run time
    duration_s      double precision
);
"""


def engine(url=None):
    url = url or os.getenv('PTF_DB_URL') or os.getenv('PRODUCTION_DATABASE_URL')
    if not url:
        raise RuntimeError('PTF_DB_URL is not set')
    for prefix in ('postgres://', 'postgresql://'):
        if url.startswith(prefix):
            url = 'postgresql+psycopg2://' + url[len(prefix):]
    return create_engine(url, pool_pre_ping=True, connect_args={'connect_timeout': 15})


def ensure_tables(eng, horizon=1):
    forecast, run = TABLES[horizon]
    with eng.begin() as c:
        for stmt in DDL.format(forecast=forecast, run=run).split(';'):
            if stmt.strip():
                c.execute(text(stmt))


def _forecast_table(horizon):
    return table(TABLES[horizon][0], *[column(c) for c in (
        'target_time', 'cutoff_hour', 'model', 'official', 'issue_time', 'p10', 'p50', 'p90',
        'p10_raw', 'p90_raw', 'degraded', 'source', 'model_version')])


def insert_forecasts(eng, rows, horizon=1):
    """rows: list of dicts. Existing rows are left as they are. Returns rows written.

    One multi-row INSERT per 500 rows: the database is in Oregon, and a round trip
    per row makes even a small seed take minutes.
    """
    written = 0
    forecast = _forecast_table(horizon)
    with eng.begin() as c:
        for i in range(0, len(rows), 500):
            stmt = pg_insert(forecast).values(rows[i:i + 500]).on_conflict_do_nothing(
                index_elements=['target_time', 'cutoff_hour', 'model'])
            written += c.execute(stmt).rowcount
    return written


def log_run(eng, horizon=1, **run):
    with eng.begin() as c:
        c.execute(text(f"""
            INSERT INTO {TABLES[horizon][1]} (started_at, delivery_day, cutoff_hour, status, official_model,
                                              notes, input_age_max_h, ours_present, duration_s)
            VALUES (:started_at, :delivery_day, :cutoff_hour, :status, :official_model, :notes,
                    :input_age_max_h, :ours_present, :duration_s)"""), run)


def past_forecasts(eng, model, start, end, horizon=1, cutoff_hour=10):
    """Stored forecasts of one model at one cut-off for delivery hours in [start, end).

    D+1 calibrates on its 10:00 forecasts, also for the 07:00 run; D+2 on those of its run's
    own cut-off (13:00, settings.D2_CUTOFF).
    """
    cutoff_hour = 10 if horizon == 1 else cutoff_hour
    with eng.connect() as c:
        return pd.read_sql(text(f"""
            SELECT target_time AS time, p10_raw AS p10, p50, p90_raw AS p90
            FROM {TABLES[horizon][0]}
            WHERE model = :model AND cutoff_hour = :cutoff AND target_time >= :start AND target_time < :end
            ORDER BY target_time"""), c, params={'model': model, 'cutoff': cutoff_hour, 'start': start, 'end': end})

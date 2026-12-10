"""Actuals and benchmarks: EPIAS (PTF with its USD price, gas reference price) and the
stored competitor forecasts in Supabase. Everything is saved as small parquet files.

    python -m ptf_model.sources            # refresh all of them
"""
import os
import sys
import time
from datetime import date, timedelta

import pandas as pd
import requests
from dotenv import load_dotenv
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

if __package__ in (None, ''):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptf_model.settings import DATA, ENV_FILE

EPIAS = 'https://seffaflik.epias.com.tr/'
MCP = EPIAS + 'electricity-service/v1/markets/dam/data/mcp'
# The day-ahead auction's price before EPIAS makes it final: out by about 13:15 instead of
# about 14:00, in TL only, one day per request
INTERIM_MCP = EPIAS + 'electricity-service/v1/markets/dam/data/interim-mcp'
GRF = EPIAS + 'natural-gas-service/v1/markets/sgp/data/daily-reference-price'
START = date(2022, 12, 1)


def epias_session():
    """One login per run: EPIAS throttles repeated logins."""
    load_dotenv(ENV_FILE)
    r = requests.post('https://giris.epias.com.tr/cas/v1/tickets',
                      data={'username': os.getenv('USERNAME'), 'password': os.getenv('PASSWORD')},
                      headers={'Accept': 'text/plain'}, timeout=60)
    r.raise_for_status()
    s = requests.Session()
    s.mount('https://', HTTPAdapter(max_retries=Retry(total=5, backoff_factor=2, status_forcelist=[429, 502, 503, 504],
                                                      allowed_methods=['GET', 'POST'])))
    s.headers.update({'TGT': r.text.strip(), 'Accept': 'application/json'})
    return s


def _month_chunks(start, end):
    d = start.replace(day=1)
    while d <= end:
        nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
        yield max(d, start), min(nxt - timedelta(days=1), end)
        d = nxt


def _fetch(session, url, start, end, pause=1.0):
    items = []
    for a, b in _month_chunks(start, end):
        body = {'startDate': f'{a}T00:00:00+03:00', 'endDate': f'{b}T00:00:00+03:00'}
        r = session.post(url, json=body, timeout=120)
        if r.status_code == 400 and b > date.today() and a <= date.today():
            # Tomorrow is not published yet (PTF appears ~14:00): EPIAS rejects the whole range
            body['endDate'] = f'{date.today()}T00:00:00+03:00'
            r = session.post(url, json=body, timeout=120)
        r.raise_for_status()
        items += r.json().get('items', [])
        time.sleep(pause)
    return items


def _local(series):
    """'2026-11-01T00:00:00+03:00' -> naive Istanbul time."""
    return pd.to_datetime(series.str[:19])


def fetch_ptf(session, start=START, end=None):
    """Hourly PTF in TL and USD, through tomorrow when it is already published."""
    end = end or date.today() + timedelta(days=1)
    df = pd.DataFrame(_fetch(session, MCP, start, end))
    df['time'] = _local(df['date'])
    df = df.rename(columns={'price': 'ptf', 'priceUsd': 'ptf_usd'})[['time', 'ptf', 'ptf_usd']]
    return df.drop_duplicates('time').sort_values('time').reset_index(drop=True)


def fetch_interim_ptf(session, day):
    """The interim PTF of one day, as fetch_ptf's columns; ptf_usd stays empty, so
    build.fuel() never takes USD/TRY from it (settings.fx_lag)."""
    stamp = f'{day}T00:00:00+03:00'
    r = session.post(INTERIM_MCP, json={'startDate': stamp, 'endDate': stamp}, timeout=60)
    r.raise_for_status()
    items = r.json().get('items', [])
    if not items:
        return pd.DataFrame({'time': pd.Series(dtype='datetime64[ns]'), 'ptf': pd.Series(dtype=float),
                             'ptf_usd': pd.Series(dtype=float)})
    df = pd.DataFrame(items)
    df['time'] = _local(df['date'])
    df = df.rename(columns={'marketTradePrice': 'ptf'}).assign(ptf_usd=float('nan'))[['time', 'ptf', 'ptf_usd']]
    return df.drop_duplicates('time').sort_values('time').reset_index(drop=True)


def fetch_grf(session, start=START, end=None):
    """Daily gas reference price (TL per 1000 Sm3 and USD/MMBtu)."""
    end = end or date.today() + timedelta(days=1)
    df = pd.DataFrame(_fetch(session, GRF, start, end))
    df['day'] = _local(df['date']).dt.normalize()
    df = df.rename(columns={'grfTl': 'grf_tl', 'grfUsdMmBtu': 'grf_usd_mmbtu'})[['day', 'grf_tl', 'grf_usd_mmbtu']]
    return df.drop_duplicates('day').sort_values('day').reset_index(drop=True)


BENCHMARK_TABLES = {
    # horizon: ("Our model" table, Meteologica table), as the Forecast Performance tab reads them
    1: ('public.model_forecast_ptf', 'public.meteologica_forecast'),
    2: ('public.model_forecast_sfc', 'public."meteologica_forecast_d+2"'),
}


def fetch_benchmarks(horizon=1):
    """Stored PTF forecasts already on the dashboard: "Our model" and Meteologica."""
    ours_table, meteo_table = BENCHMARK_TABLES[horizon]
    from sqlalchemy import create_engine, text
    from sqlalchemy.engine import URL
    load_dotenv(ENV_FILE)
    eng = create_engine(URL.create('postgresql+psycopg2', os.getenv('SUPABASE_USER'), os.getenv('SUPABASE_PASSWORD'),
                                   'aws-0-us-east-2.pooler.supabase.com', 5432, 'postgres'),
                        connect_args={'options': '-c default_transaction_read_only=on'})
    with eng.connect() as c:
        ours = pd.read_sql(text('select date as time, low_price as ours_p_low, best_price as ours, '
                                f'high_price as ours_p_high from {ours_table}'), c)
        meteo = pd.read_sql(text('select date as time, min_price as meteo_min, avg_price as meteo_avg, '
                                 f'max_price as meteo_max from {meteo_table}'), c)
    eng.dispose()
    return ours.merge(meteo, on='time', how='outer').sort_values('time').reset_index(drop=True)


def _merge(path, new, key):
    old = pd.read_parquet(path) if path.exists() else new.iloc[:0]
    out = pd.concat([old, new], ignore_index=True).drop_duplicates(key, keep='last')
    out.sort_values(key).reset_index(drop=True).to_parquet(path, index=False)
    return out


def refresh_recent(days=20):
    """Re-fetch the last `days` days of PTF and gas reference price and merge them in."""
    s = epias_session()
    start = date.today() - timedelta(days=days)
    ptf = _merge(DATA / 'ptf.parquet', fetch_ptf(s, start=start), 'time')
    grf = _merge(DATA / 'grf.parquet', fetch_grf(s, start=start), 'day')
    return ptf, grf


def refresh_all():
    DATA.mkdir(parents=True, exist_ok=True)
    s = epias_session()
    ptf = fetch_ptf(s)
    ptf.to_parquet(DATA / 'ptf.parquet', index=False)
    print(f'ptf: {len(ptf)} hours {ptf.time.min()} .. {ptf.time.max()}')
    grf = fetch_grf(s)
    grf.to_parquet(DATA / 'grf.parquet', index=False)
    print(f'grf: {len(grf)} days {grf.day.min().date()} .. {grf.day.max().date()}')
    bench = fetch_benchmarks()
    bench.to_parquet(DATA / 'benchmarks.parquet', index=False)
    print(f'benchmarks: {len(bench)} hours {bench.time.min()} .. {bench.time.max()}')


if __name__ == '__main__':
    refresh_all()

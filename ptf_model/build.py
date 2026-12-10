"""Turn the raw archives and actuals into one hourly feature table per cut-off hour.

Each row is one delivery hour of day D. Every forecast input is the value from the
latest Meteologica issue made before D-1 at the cut-off hour (Istanbul time), so
the table holds only what was known when the forecast would have been made.

    python -m ptf_model.build              # writes data/features_c10.parquet and _c07
"""
import os
import sys
from datetime import date, timedelta

import holidays
import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptf_model.settings import (CCGT_EFFICIENCY, CUTOFF_HOURS, D2_CUTOFF, DATA, GAS_MWH_PER_1000SM3, LIVE_ISSUES,
                                PRICE_CAPS, RAW_XTRADERS, UTC_OFFSET_HOURS, VINTAGES, XTRADERS_CONTENTS, fx_lag,
                                price_lag)
from ptf_model.xtraders import read_archive


# --- forecast vintages ----------------------------------------------------------

def product_vintages(product):
    """All issues of one product as [issue, target, value, p10, p90] in Istanbul time.

    Month archives are read from their parsed parquet (VINTAGES); a raw ZIP is
    parsed only when it is newer than its parquet. Issues the live job saved one
    by one (LIVE_ISSUES) are added; where both hold an issue, the archive wins.
    """
    cid = XTRADERS_CONTENTS[product]
    raw_dir, cache_dir = RAW_XTRADERS / str(cid), VINTAGES / str(cid)
    stems = {p.stem for p in raw_dir.glob('*.zip')} | {p.stem for p in cache_dir.glob('*.parquet')}
    frames = []
    for stem in sorted(stems):
        zpath, cache = raw_dir / f'{stem}.zip', cache_dir / f'{stem}.parquet'
        if zpath.exists() and (not cache.exists() or cache.stat().st_mtime < zpath.stat().st_mtime):
            df = read_archive(zpath.read_bytes())
            cache.parent.mkdir(parents=True, exist_ok=True)
            df.to_parquet(cache, index=False)
        else:
            df = pd.read_parquet(cache)
        frames.append(df)
    frames += [pd.read_parquet(p) for p in sorted((LIVE_ISSUES / str(cid)).glob('*.parquet'))]
    if not frames:
        raise RuntimeError(f'No archives for {product} ({cid}); run the download first')
    df = pd.concat(frames, ignore_index=True).drop_duplicates(['issue_utc', 'target_utc'], keep='first')
    shift = pd.Timedelta(hours=UTC_OFFSET_HOURS)
    df['issue'] = df.pop('issue_utc') + shift
    df['target'] = df.pop('target_utc') + shift
    return df


def at_cutoff(vint, cutoff_hour, horizon=1):
    """For every target hour, the value from the latest issue made before its cut-off.

    The cut-off of a target hour on day D is D-horizon at cutoff_hour. Returns
    [target, value, p10, p90, age_h] where age_h is how old that issue was at the cut-off.
    """
    cutoff = vint['target'].dt.normalize() - pd.Timedelta(days=horizon) + pd.Timedelta(hours=cutoff_hour)
    ok = vint[vint['issue'] <= cutoff].copy()
    ok['cutoff'] = cutoff[vint['issue'] <= cutoff]
    ok = ok.sort_values(['target', 'issue']).drop_duplicates('target', keep='last')
    ok['age_h'] = (ok['cutoff'] - ok['issue']).dt.total_seconds() / 3600
    return ok[['target', 'value', 'p10', 'p90', 'age_h']].rename(columns={'target': 'time'})


def forecast_inputs(cutoff_hour, horizon=1):
    """Hourly table of every Meteologica input as known at the cut-off."""
    out = None
    for product in XTRADERS_CONTENTS:
        v = at_cutoff(product_vintages(product), cutoff_hour, horizon)
        cols = {'value': product, 'age_h': f'{product}_age_h'}
        keep = ['time', 'value', 'age_h']
        if v['p10'].notna().any():
            cols.update({'p10': f'{product}_p10', 'p90': f'{product}_p90'})
            keep += ['p10', 'p90']
        v = v[keep].rename(columns=cols)
        out = v if out is None else out.merge(v, on='time', how='outer')
    return out.sort_values('time').reset_index(drop=True)


# --- calendar ---------------------------------------------------------------------

def calendar(times):
    days = times.dt.normalize()
    years = range(times.dt.year.min() - 1, times.dt.year.max() + 2)
    public = holidays.Turkey(years=years)
    half = holidays.Turkey(years=years, categories=('half_day',))
    eid_fitr = sorted({d for d, n in public.items() if 'Fitr' in n and (d - timedelta(days=1)) not in public})
    ramadan = set()
    for start in eid_fitr:
        ramadan.update(start - timedelta(days=k) for k in range(1, 31))
    hol_days = np.array(sorted(public), dtype='datetime64[D]')

    d = days.dt.date
    out = pd.DataFrame({'time': times})
    out['hour'] = times.dt.hour
    out['dow'] = times.dt.dayofweek
    out['is_weekend'] = (out['dow'] >= 5).astype(int)
    out['month'] = times.dt.month
    doy = times.dt.dayofyear
    out['doy_sin'] = np.sin(2 * np.pi * doy / 365.25)
    out['doy_cos'] = np.cos(2 * np.pi * doy / 365.25)
    out['is_holiday'] = d.map(lambda x: x in public).astype(int)
    # A half-day eve counts from 13:00
    out['is_half_holiday'] = (d.map(lambda x: x in half) & (out['hour'] >= 13)).astype(int)
    out['is_ramadan'] = d.map(lambda x: x in ramadan).astype(int)
    dd = days.values.astype('datetime64[D]')
    nxt = np.searchsorted(hol_days, dd, side='left')
    prv = np.searchsorted(hol_days, dd, side='right') - 1
    to_next = (hol_days[np.minimum(nxt, len(hol_days) - 1)] - dd).astype(int)
    from_prev = (dd - hol_days[np.maximum(prv, 0)]).astype(int)
    out['days_to_holiday'] = np.clip(to_next, 0, 7)
    out['days_from_holiday'] = np.clip(from_prev, 0, 7)
    return out


def cap_series(times):
    caps = pd.Series([c for _, c in PRICE_CAPS], index=pd.to_datetime([d for d, _ in PRICE_CAPS]))
    idx = caps.index.searchsorted(times.dt.normalize(), side='right') - 1
    return pd.Series(caps.values[np.maximum(idx, 0)], index=times.index)


# --- price and fuel history ---------------------------------------------------------

def price_history(ptf, lag=1):
    """Lagged PTF features. At D-1 10:00 the PTF of D-1 is known (published D-2 ~14:00).

    The hourly index runs two days past the last published price, so the day being
    forecast (whose own price is not known yet) still gets its lags. lag is
    settings.price_lag(): with lag 2 (D+2 made at D-2 10:00, when D-1's price is not
    out yet) every feature moves back a further day: 'ptf_lag24' is then the price
    48 hours earlier, 'd1_*' describe D-2.
    """
    p = ptf.set_index('time')['ptf'].asfreq('h')
    p = p.reindex(pd.date_range(p.index.min(), p.index.max().normalize() + pd.Timedelta(days=3), freq='h',
                                inclusive='left'))
    cap = cap_series(pd.Series(p.index, index=p.index))
    out = pd.DataFrame(index=p.index)
    out['ptf_lag24'] = p.shift(24)
    out['ptf_lag48'] = p.shift(48)
    out['ptf_lag168'] = p.shift(168)
    out['ptf_lag24_rel'] = (p / cap).shift(24)
    out['ptf_lag168_rel'] = (p / cap).shift(168)
    day = p.groupby(p.index.normalize())
    capd = cap.groupby(cap.index.normalize()).first()
    daily = pd.DataFrame({
        'd1_mean': day.mean(), 'd1_max': day.max(), 'd1_min': day.min(), 'd1_std': day.std(),
        'd1_zero_hours': day.apply(lambda s: (s <= 1).sum()),
        'd1_cap_hours': (p >= cap - 0.5).groupby(p.index.normalize()).sum(),
    })
    for c in ['d1_mean', 'd1_max', 'd1_min', 'd1_std']:
        daily[c + '_rel'] = daily[c] / capd
    daily['w1_mean'] = daily['d1_mean'].rolling(7, min_periods=5).mean()
    daily['w1_mean_rel'] = (daily['d1_mean'] / capd).rolling(7, min_periods=5).mean()
    daily = daily.shift(1)  # values of D-1 attached to D
    out = out.join(daily, on=out.index.normalize())
    # Same hour over D-7..D-1: the shift inside each hour's series leaves out day D itself
    same_hour_week = p.groupby(p.index.hour).transform(lambda s: s.shift(1).rolling(7, min_periods=5).mean())
    out['ptf_hour_w1_mean'] = same_hour_week
    out['ptf_hour_w1_mean_rel'] = same_hour_week / cap
    if lag > 1:
        out = out.shift(24 * (lag - 1))
    return out.reset_index(names='time')


def _attach_to_later_day(daily, days):
    """Re-index a daily series so the value of day X sits on day X + days."""
    daily = daily.asfreq('D').ffill()
    daily.index = daily.index + pd.Timedelta(days=days)
    return daily


def fuel(grf, ptf, horizon=1, lag=None):
    """Gas cost from the gas reference price of D-3 (one day earlier for each further
    day of horizon), and USD/TRY from the last PTF day whose USD price is out
    (D-`lag`, settings.fx_lag()).

    The reference price of gas day X was seen published by 11:10 on X+1, so at
    the D-1 10:00 cut-off the price for D-2 may not be out yet; D-3 always is.
    """
    lag = horizon if lag is None else lag
    g = grf.set_index('day')[['grf_tl', 'grf_usd_mmbtu']]
    g['gas_cost'] = g['grf_tl'] / GAS_MWH_PER_1000SM3 / CCGT_EFFICIENCY
    g = _attach_to_later_day(g[['gas_cost', 'grf_usd_mmbtu']], 2 + horizon)
    p = ptf[(ptf['ptf'] > 10) & (ptf['ptf_usd'] > 0)]
    fx = (p['ptf'] / p['ptf_usd']).groupby(p['time'].dt.normalize()).median()
    fx = _attach_to_later_day(fx.rename('usd_try'), lag)
    return g.join(fx, how='outer').reset_index(names='day')


# --- assembly -----------------------------------------------------------------------

def features_path(cutoff_hour, horizon=1):
    return DATA / (f'features_c{cutoff_hour:02d}.parquet' if horizon == 1
                   else f'features_h{horizon}_c{cutoff_hour:02d}.parquet')


def build(cutoff_hour, as_of_day=None, horizon=1):
    """The feature table for forecasts made `horizon` days ahead. as_of_day: the day
    being forecast; drops every price not yet published at its cut-off, as the live
    job sees them (also keeps replays honest)."""
    known_lag = price_lag(horizon, cutoff_hour)
    ptf = pd.read_parquet(DATA / 'ptf.parquet')
    grf = pd.read_parquet(DATA / 'grf.parquet')
    if as_of_day is not None:
        d = pd.Timestamp(as_of_day)
        ptf = ptf[ptf['time'] < d - pd.Timedelta(days=known_lag - 1)]
        grf = grf[grf['day'] < d - pd.Timedelta(days=horizon)]

    fc = forecast_inputs(cutoff_hour, horizon)
    df = fc.merge(ptf[['time', 'ptf']], on='time', how='left')
    df = df[df['time'] >= '2023-01-01'].reset_index(drop=True)

    pv = df['pv_licensed'] + df['pv_unlicensed']
    df['pv'] = pv
    df['res_load'] = df['demand'] - df['wind'] - pv
    df['res_ror'] = df['res_load'] - df['hydro_ror']
    df['res_thermal'] = df['res_ror'] - df['hydro_dam']
    df['wind_spread'] = df['wind_p90'] - df['wind_p10']
    df['pv_spread'] = (df['pv_licensed_p90'] - df['pv_licensed_p10']) + (df['pv_unlicensed_p90'] - df['pv_unlicensed_p10'])
    day = df['time'].dt.normalize()
    for c in ['res_load', 'res_ror', 'res_thermal', 'demand', 'wind', 'pv']:
        g = df.groupby(day)[c]
        df[f'{c}_dmean'] = g.transform('mean')
        if c.startswith('res'):
            df[f'{c}_dmin'] = g.transform('min')
            df[f'{c}_dmax'] = g.transform('max')
            df[f'{c}_vs_dmean'] = df[c] - df[f'{c}_dmean']
    # Tightness against the days whose price is already known
    s = df.set_index('time')[['res_ror', 'res_thermal']].asfreq('h')
    for lag in (24, 168):
        for c in ('res_ror', 'res_thermal'):
            df[f'{c}_d{lag}'] = (s[c] - s[c].shift(lag)).reindex(df['time']).values

    df = df.merge(calendar(df['time']), on='time', how='left')
    df['cap'] = cap_series(df['time']).values
    df = df.merge(price_history(ptf, known_lag), on='time', how='left')
    df['day'] = day
    df = df.merge(fuel(grf, ptf, horizon, fx_lag(horizon, cutoff_hour)), on='day', how='left')
    df['gas_cost_rel'] = df['gas_cost'] / df['cap']
    df['price_meteo_rel'] = df['price_meteo'] / df['cap']
    df['ptf_rel'] = df['ptf'] / df['cap']
    df['input_age_max_h'] = df[[c for c in df.columns if c.endswith('_age_h')]].max(axis=1)
    return df


def main(horizon=1, cutoffs=CUTOFF_HOURS):
    for c in cutoffs:
        df = build(c, horizon=horizon)
        path = features_path(c, horizon)
        df.to_parquet(path, index=False)
        stale = (df['input_age_max_h'] > 30).mean() * 100
        print(f'D+{horizon} cut-off {c:02d}:00 -> {path.name}: {len(df)} rows, {df.shape[1]} columns, '
              f'{df.time.min()} .. {df.time.max()}, {stale:.1f}% rows with an input older than 30 h')


if __name__ == '__main__':
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--horizon', type=int, default=1, choices=(1, 2))
    ap.add_argument('--cutoff', type=int, choices=CUTOFF_HOURS + (D2_CUTOFF, 14),
                    help='only this cut-off (default: all); D+2 runs at 13:00, 14 was its setup on 2026-12-09')
    a = ap.parse_args()
    main(a.horizon, (a.cutoff,) if a.cutoff else CUTOFF_HOURS)

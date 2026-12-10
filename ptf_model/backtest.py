"""Walk-forward backtest: retrain as the live job would, forecast the next day(s), score.

For every forecast day D the model is trained only on days before D, with inputs
as known at D-1 10:00. Scores use the Forecast Performance tab's WMAPE (actual
prices at or below 0 count as 1), plus MAE, RMSE, P10-P90 coverage, and splits
for capped hours, zero-price hours and the rest.

    python -m ptf_model.backtest sweep     # choose the variant on the validation window
    python -m ptf_model.backtest gate      # score the chosen variants on the gate window
"""
import argparse
import json
import os
import sys
import time

import numpy as np
import pandas as pd

if __package__ in (None, ''):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptf_model.build import features_path
from ptf_model.model import PtfModel, Variant
from ptf_model.settings import DATA, OFFICIAL_CUTOFF, price_lag

VALIDATION = ('2026-06-01', '2026-08-31')
GATE = ('2026-09-01', '2026-11-30')
SAFETY = ('2025-12-01', '2026-11-30')
RESULTS = DATA / 'backtest'


def benchmarks_path(horizon=1):
    return DATA / ('benchmarks.parquet' if horizon == 1 else f'benchmarks_h{horizon}.parquet')


def load(cutoff=OFFICIAL_CUTOFF, horizon=1):
    df = pd.read_parquet(features_path(cutoff, horizon))
    bench = pd.read_parquet(benchmarks_path(horizon))
    return df.merge(bench, on='time', how='left')


def walk_forward(df, variant, start, end, retrain_every=1, quantiles=(0.1, 0.5, 0.9), lag=1):
    """Forecast days start..end. A day D trains on the days whose price was out at its
    cut-off, up to D-`lag` (settings.price_lag): D-1 for D+1, and for D+2 at 13:00 or
    14:00; D-2 for D+2 at 10:00."""
    days = pd.date_range(start, end, freq='D')
    preds = []
    for i in range(0, len(days), retrain_every):
        as_of = days[i]
        block = days[i:i + retrain_every]
        known = as_of - pd.Timedelta(days=lag - 1)
        train = df[(df['day'] < known) & df['ptf'].notna() & (df['day'] >= '2023-01-08')]
        test = df[df['day'].isin(block)]
        if test.empty:
            continue
        model = PtfModel(variant, quantiles=quantiles).fit(train, as_of)
        p = model.predict(test)
        p['time'] = test['time'].to_numpy()
        preds.append(p)
    return pd.concat(preds, ignore_index=True)


CALIBRATION_DAYS = 28


def calibrate(preds, actuals, days=CALIBRATION_DAYS, lag=1):
    """Shift each day's P10/P90 by how far the bands of the previous `days` days missed.

    For day D: lower shift = 90th percentile of (p10 - actual) over D-days..D-1,
    upper shift = 90th percentile of (actual - p90). Only past forecasts and
    published prices are used, so the live job can do the same each morning
    (with lag 2 the window ends a day earlier, at the last published price).
    """
    p = preds.merge(actuals[['time', 'ptf', 'cap']], on='time', how='left')
    p['day'] = p['time'].dt.normalize()
    p['lo_err'] = p['p10'] - p['ptf']
    p['hi_err'] = p['ptf'] - p['p90']
    daily_days = sorted(p['day'].unique())
    shifts = {}
    for d in daily_days:
        end = d - pd.Timedelta(days=lag - 1)
        past = p[(p['day'] < end) & (p['day'] >= end - pd.Timedelta(days=days))].dropna(subset=['ptf'])
        if past['day'].nunique() < days // 2:
            continue
        shifts[d] = (np.quantile(past['lo_err'], 0.9), np.quantile(past['hi_err'], 0.9))
    out = preds.copy()
    day = out['time'].dt.normalize()
    lo = day.map(lambda d: shifts.get(d, (np.nan, np.nan))[0])
    hi = day.map(lambda d: shifts.get(d, (np.nan, np.nan))[1])
    cap = p['cap'].to_numpy()
    out['p10'] = np.clip(out['p10'] - lo.fillna(0), 0, cap)
    out['p90'] = np.clip(out['p90'] + hi.fillna(0), 0, cap)
    out['p10'] = np.minimum(out['p10'], out['p50'])
    out['p90'] = np.maximum(out['p90'], out['p50'])
    return out


def _wmape(a, f):
    a = np.where(a <= 0, 1.0, a)
    return float(np.abs(a - f).sum() / np.abs(a).sum() * 100)


def score(actual, forecast, cap, p10=None, p90=None):
    m = ~(np.isnan(actual) | np.isnan(forecast))
    a, f, c = actual[m], forecast[m], cap[m]
    capped = a >= c - 0.5
    zero = a <= 1
    normal = ~(capped | zero)
    out = {
        'hours': int(m.sum()),
        'wmape': _wmape(a, f),
        'mae': float(np.abs(a - f).mean()),
        'rmse': float(np.sqrt(((a - f) ** 2).mean())),
        'mae_normal': float(np.abs(a - f)[normal].mean()) if normal.any() else None,
        'mae_cap': float(np.abs(a - f)[capped].mean()) if capped.any() else None,
        'mae_zero': float(np.abs(a - f)[zero].mean()) if zero.any() else None,
        'n_cap': int(capped.sum()), 'n_zero': int(zero.sum()),
    }
    if p10 is not None:
        lo, hi = p10[m], p90[m]
        out['coverage_80'] = float(((a >= lo - 0.5) & (a <= hi + 0.5)).mean() * 100)
    return out


def scoreboard(df, preds, start, end):
    """Score each forecast column on the hours where every compared series exists."""
    w = df[(df['day'] >= start) & (df['day'] <= end)][
        ['time', 'day', 'ptf', 'cap', 'ours', 'ours_p_low', 'ours_p_high', 'meteo_avg', 'price_meteo', 'ptf_lag24', 'ptf_lag168']]
    for name, p in preds.items():
        w = w.merge(p[['time', 'p10', 'p50', 'p90']].rename(columns={'p10': f'{name}|p10', 'p50': name, 'p90': f'{name}|p90'}),
                    on='time', how='left')
    series = {'Our model (stored)': 'ours', 'Meteologica (stored avg)': 'meteo_avg',
              'Meteologica at 10:00 (archive)': 'price_meteo', 'Naive: same hour yesterday': 'ptf_lag24',
              'Naive: same hour last week': 'ptf_lag168', **{n: n for n in preds}}
    common = w['ptf'].notna()
    for col in series.values():
        common &= w[col].notna()
    c = w[common]
    rows = {}
    for label, col in series.items():
        lo = c.get(f'{col}|p10') if f'{col}|p10' in c else (c['ours_p_low'] if col == 'ours' else None)
        hi = c.get(f'{col}|p90') if f'{col}|p90' in c else (c['ours_p_high'] if col == 'ours' else None)
        rows[label] = score(c['ptf'].to_numpy(), c[col].to_numpy(), c['cap'].to_numpy(),
                            None if lo is None else lo.to_numpy(), None if hi is None else hi.to_numpy())
    # Day-by-day duel against the stored "Our model"
    for name in preds:
        daily = c.assign(e_new=(c['ptf'] - c[name]).abs(), e_ours=(c['ptf'] - c['ours']).abs()).groupby('day')[['e_new', 'e_ours']].mean()
        rows[name]['days_won_vs_ours'] = f"{int((daily['e_new'] < daily['e_ours']).sum())}/{len(daily)}"
    return pd.DataFrame(rows).T, c


# Parallel variant runs. 4 x 2 threads keeps an 8-core laptop at ~5 busy cores and
# runs hot; PTF_WORKERS=2 halves that at twice the wall time.
WORKERS = int(os.getenv('PTF_WORKERS', '2'))
THREADS_PER_WORKER = 2


def _in_worker(fn, setup, *args):
    """Run one variant in a worker process; LightGBM scales poorly past 2 threads on ~35k rows.
    setup: (horizon, cut-off hour)."""
    import ptf_model.model as model_mod
    model_mod.LGB_PARAMS['n_jobs'] = THREADS_PER_WORKER
    t0 = time.time()
    horizon, cutoff = setup
    out = fn(load(cutoff, horizon), *args, lag=price_lag(horizon, cutoff))
    print(f'{args[0].name}: {time.time() - t0:.0f}s', flush=True)
    return out


def _sweep_one(df, v, lag=1):
    # 'avg' fits both models, so the tree-only and ridge-only answers come from the same run
    p = walk_forward(df, v, *VALIDATION, retrain_every=7, quantiles=(0.5,), lag=lag)
    m = df[['time', 'ptf', 'cap']].merge(p, on='time')
    rows = []
    for vv, col in ((v, 'p50'), (v.with_(point='lgb'), 'lgb50'), (v.with_(point='ridge'), 'ridge50')):
        s = score(m['ptf'].to_numpy(), m[col].to_numpy(), m['cap'].to_numpy())
        rows.append({'variant': vv.name, 'scale': vv.scale, 'meteo': vv.meteo, 'half_life': vv.half_life,
                     'point': vv.point, **s})
    return rows


def _parallel(fn, variants, *args, setup=(1, OFFICIAL_CUTOFF)):
    from concurrent.futures import ProcessPoolExecutor
    n = len(variants)
    with ProcessPoolExecutor(WORKERS) as ex:
        return list(ex.map(_in_worker, [fn] * n, [setup] * n, variants, *[[a] * n for a in args]))


def _prefix(setup):
    """Result files of D+1 at 10:00 keep their original names; others get 'h2_', 'h2_c14_' etc."""
    horizon, cutoff = setup
    return ('' if horizon == 1 else f'h{horizon}_') + ('' if cutoff == OFFICIAL_CUTOFF else f'c{cutoff}_')


def sweep(df, setup=(1, OFFICIAL_CUTOFF)):
    """Every variant on the validation window, weekly retrain, median only (fast)."""
    variants = []
    for scale in ('tl', 'rel'):
        for meteo in (False, True):
            for hl in (60.0, 120.0, 240.0, np.inf):
                variants.append(Variant(scale=scale, meteo=meteo, half_life=hl, point='avg'))
    rows = [r for rs in _parallel(_sweep_one, variants, setup=setup) for r in rs]
    res = pd.DataFrame(rows).sort_values('wmape')
    RESULTS.mkdir(parents=True, exist_ok=True)
    res.to_csv(RESULTS / f'{_prefix(setup)}sweep_validation.csv', index=False)
    print(res[['variant', 'wmape', 'mae', 'rmse', 'mae_normal', 'mae_cap', 'mae_zero']].to_string(index=False))
    return res


def best_per_family(sweep_res):
    """The best half-life and point rule for each (scale, meteo) family, from the validation sweep."""
    out = []
    for (scale, meteo), g in sweep_res.groupby(['scale', 'meteo']):
        b = g.sort_values('wmape').iloc[0]
        out.append(Variant(scale=scale, meteo=bool(meteo), half_life=float(b['half_life']), point=b['point']))
    return out


def best_per_meteo(sweep_res):
    """The best variant with Meteologica's price as an input, and the best without (the fallback)."""
    out = []
    for meteo in (True, False):
        b = sweep_res[sweep_res['meteo'] == meteo].sort_values('wmape').iloc[0]
        out.append(Variant(scale=b['scale'], meteo=meteo, half_life=float(b['half_life']), point=b['point']))
    return out


def gate(df, variants, window=GATE, retrain_every=1, tag='gate', setup=(1, OFFICIAL_CUTOFF)):
    RESULTS.mkdir(parents=True, exist_ok=True)
    tag = _prefix(setup) + tag
    lag = price_lag(*setup)
    preds = {}
    # The band calibration needs the previous weeks' forecasts, so start that much earlier
    warm = (pd.Timestamp(window[0]) - pd.Timedelta(days=CALIBRATION_DAYS + lag - 1)).strftime('%Y-%m-%d')
    raws = _parallel(walk_forward, variants, warm, window[1], retrain_every, setup=setup)
    for v, p in zip(variants, raws):
        p.to_parquet(RESULTS / f'{tag}_raw_{v.name.replace(" ", "_").replace("=", "")}.parquet', index=False)
        p = calibrate(p, df, lag=lag)
        preds[f'NEW {v.name}'] = p[p['time'] >= window[0]]
    board, common = scoreboard(df, preds, *window)
    RESULTS.mkdir(parents=True, exist_ok=True)
    board.to_csv(RESULTS / f'{tag}_scoreboard.csv')
    common.to_parquet(RESULTS / f'{tag}_hourly.parquet', index=False)
    cols = ['hours', 'wmape', 'mae', 'rmse', 'mae_normal', 'mae_cap', 'mae_zero', 'coverage_80', 'days_won_vs_ours']
    print(board[[c for c in cols if c in board]].to_string())
    return board


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['sweep', 'gate', 'safety'])
    ap.add_argument('--horizon', type=int, default=1, choices=(1, 2))
    ap.add_argument('--cutoff', type=int, default=OFFICIAL_CUTOFF, choices=(10, 13, 14),
                    help='D+2 runs at 13:00 (settings.D2_CUTOFF); 10 and 14 are earlier D+2 setups')
    args = ap.parse_args()
    setup = (args.horizon, args.cutoff)
    price_lag(*setup)   # refuses a setup that would know its own price
    data = load(args.cutoff, args.horizon)
    if args.cmd == 'sweep':
        sweep(data, setup)
    else:
        res = pd.read_csv(RESULTS / f'{_prefix(setup)}sweep_validation.csv')
        # D+1 scored one variant per family; D+2 scores the best with and without
        # Meteologica's price, which is what the live job runs
        chosen = best_per_family(res) if args.horizon == 1 else best_per_meteo(res)
        print('chosen on validation:', [v.name for v in chosen])
        (RESULTS / f'{_prefix(setup)}chosen.json').write_text(json.dumps([v.__dict__ for v in chosen], default=str))
        if args.cmd == 'gate':
            gate(data, chosen, setup=setup)
        else:
            gate(data, chosen, window=SAFETY, retrain_every=7, tag='safety', setup=setup)

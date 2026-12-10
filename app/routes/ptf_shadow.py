"""Private scoreboard for the shadow PTF model (ptf_model/, run on Modal).

A page of its own behind the login, linked from the sidebar (nav.py, Forecasting)
rather than a dashboard tab. It scores the model's official forecasts next to the dashboard's other forecasts for the same
horizon, "Our model" and Meteologica (D+1: public.model_forecast_ptf and
public.meteologica_forecast; D+2: public.model_forecast_sfc and
public."meteologica_forecast_d+2"), on the hours all of them have, using the
Forecast Performance tab's WMAPE (actual prices at or below 0 count as 1). Every
forecast is treated alike: the page ranks them and counts the days each one was
the closest.
"""
from datetime import timedelta

import numpy as np
import pandas as pd
from flask import Blueprint, current_app, jsonify, render_template, request
from sqlalchemy import text

from ..database.config import db
from ..database.supabase import get_supabase_engine
from ..functions import login_required
from .common import api_error

ptf_shadow_bp = Blueprint('ptf_shadow', __name__)

# Promotion rule, per horizon: over `days` live days, the lowest WMAPE of all forecasts
# and the closest forecast on more days than any other one. D+2's 28 days were set when
# it ran at 10:00 (the 14-day rule passed only 55% of backtest windows then).
# `cutoff` is the run that is scored: D+1 at 10:00 on D-1, D+2 at 13:00 on D-2 (it waits
# for the day-ahead auction's price of D-1, out by about 13:15); `written` is about when
# that run writes its forecast. `start` is the first delivery day scored. The 2026-12-04
# D+1 rows were issued with empty price-history inputs (a feature-building bug fixed on
# 2026-12-03); they stay in the table as issued but are not scored. D+2 forecasts made
# at the earlier 10:00 and 14:00 cut-offs (for 2026-12-11) stay in the table but are not
# scored either.
# Table names are fixed here, never from a request.
HORIZONS = {
    1: {'forecast': 'ptf_shadow_forecast', 'run': 'ptf_shadow_run',
        'ours': 'public.model_forecast_ptf', 'meteo': 'public.meteologica_forecast',
        'cutoff': 10, 'written': '09:55', 'days': 14, 'start': pd.Timestamp('2026-12-05')},
    2: {'forecast': 'ptf_shadow_forecast_d2', 'run': 'ptf_shadow_run_d2',
        'ours': 'public.model_forecast_sfc', 'meteo': 'public."meteologica_forecast_d+2"',
        'cutoff': 13, 'written': '13:20', 'days': 28, 'start': pd.Timestamp('2026-12-12')},
}
FORECASTS = {'new': 'p50', 'ours': 'ours', 'meteo': 'meteo'}


@ptf_shadow_bp.route('/shadow/ptf')
@login_required
def page():
    return render_template('shadow/ptf.html')


def _wmape(actual, forecast):
    a = np.where(actual <= 0, 1.0, actual)
    return float(np.abs(a - forecast).sum() / np.abs(a).sum() * 100)


def _metrics(df, col, lo=None, hi=None):
    a, f = df['actual'].to_numpy(), df[col].to_numpy()
    out = {'wmape': _wmape(a, f), 'mae': float(np.abs(a - f).mean()),
           'rmse': float(np.sqrt(((a - f) ** 2).mean()))}
    if lo is not None:
        inside = (a >= df[lo].to_numpy() - 0.5) & (a <= df[hi].to_numpy() + 0.5)
        out['coverage'] = float(inside.mean() * 100)
    return out


def _exists(c, name):
    """Whether the job has created this table yet (it creates them on its first run)."""
    return c.execute(text('SELECT to_regclass(:name) IS NOT NULL'), {'name': f'public.{name}'}).scalar()


def _shadow_rows(h, start, end):
    """Official live forecasts at the scored cut-off for delivery hours in [start, end)."""
    with db.engine.connect() as c:
        if not _exists(c, h['forecast']):
            return pd.DataFrame(columns=['time', 'p10', 'p50', 'p90', 'degraded', 'model'])
        return pd.read_sql(text(f"""
            SELECT target_time AS time, p10, p50, p90, degraded, model
            FROM {h['forecast']}
            WHERE cutoff_hour = :cutoff AND official AND source = 'live'
              AND target_time >= :start AND target_time < :end
            ORDER BY target_time"""), c, params={'cutoff': h['cutoff'], 'start': start, 'end': end})


def _latest_rows(h, today):
    """Official forecasts for today and later, every cut-off; the route keeps the newest day."""
    with db.engine.connect() as c:
        if not _exists(c, h['forecast']):
            return pd.DataFrame(columns=['time', 'cutoff_hour', 'issue_time', 'p10', 'p50', 'p90', 'degraded', 'model'])
        return pd.read_sql(text(f"""
            SELECT target_time AS time, cutoff_hour, issue_time, p10, p50, p90, degraded, model
            FROM {h['forecast']}
            WHERE official AND source = 'live' AND target_time >= :today
            ORDER BY target_time"""), c, params={'today': today})


def _latest(h, today, actual, ours, meteo):
    """The newest delivery day's forecast, from the 10:00 run when it has run, else the 07:00 one."""
    rows = _latest_rows(h, today)
    if rows.empty:
        return None
    rows['time'] = pd.to_datetime(rows['time'])
    day = rows['time'].dt.normalize().max()
    rows = rows[rows['time'].dt.normalize() == day]
    rows = rows[rows['cutoff_hour'] == rows['cutoff_hour'].max()]
    rows = rows.merge(actual, on='time', how='left').merge(ours, on='time', how='left') \
               .merge(meteo, on='time', how='left').sort_values('time')
    cols = ['p10', 'p50', 'p90', 'ours', 'meteo', 'actual']

    def num(v):
        return None if pd.isna(v) else round(float(v), 2)

    return {
        'day': day.strftime('%Y-%m-%d'),
        'cutoff_hour': int(rows['cutoff_hour'].iloc[0]),
        'issued': pd.Timestamp(rows['issue_time'].max()).strftime('%Y-%m-%d %H:%M'),
        'degraded': bool(rows['degraded'].any()),
        'fallback': bool((rows['model'] != 'main').any()),
        'rows': [{'hour': int(r.time.hour), **{k: num(getattr(r, k)) for k in cols}} for r in rows.itertuples()],
        # Daily average, only when every hour of the column is there
        'mean': {k: (num(rows[k].mean()) if rows[k].notna().all() and len(rows) == 24 else None) for k in cols},
    }


def _runs(h, limit=14):
    with db.engine.connect() as c:
        if not _exists(c, h['run']):
            return []
        rows = c.execute(text(f"""
            SELECT started_at, delivery_day, cutoff_hour, status, official_model, ours_present,
                   duration_s, notes
            FROM {h['run']} ORDER BY started_at DESC LIMIT :n"""), {'n': limit}).mappings().all()
    return [{**r, 'started_at': r['started_at'].strftime('%Y-%m-%d %H:%M'),
             'delivery_day': r['delivery_day'].isoformat(),
             'notes': (r['notes'] or '')[:300]} for r in rows]


def _benchmarks(h, start, end):
    with get_supabase_engine().connect() as c:
        params = {'start': start, 'end': end}
        actual = pd.read_sql(text('SELECT date AS time, price AS actual FROM epias.ptf '
                                  'WHERE date >= :start AND date < :end'), c, params=params)
        ours = pd.read_sql(text(f"SELECT date AS time, best_price AS ours FROM {h['ours']} "
                                'WHERE date >= :start AND date < :end'), c, params=params)
        meteo = pd.read_sql(text(f"SELECT date AS time, avg_price AS meteo FROM {h['meteo']} "
                                 'WHERE date >= :start AND date < :end'), c, params=params)
    for df in (actual, ours, meteo):
        df['time'] = pd.to_datetime(df['time'])
    return actual, ours, meteo


@ptf_shadow_bp.route('/shadow/ptf/data')
@login_required
def data():
    try:
        horizon = request.args.get('horizon', 1, type=int)
        if horizon not in HORIZONS:
            horizon = 1
        h = HORIZONS[horizon]
        days = request.args.get('days', h['days'], type=int)
        days = max(1, min(days, 120))
        today = pd.Timestamp.now(tz='Europe/Istanbul').tz_localize(None).normalize()
        end = today + timedelta(days=1 + horizon)   # includes the forecasts not yet scored
        start = max(today + timedelta(days=1) - timedelta(days=days), h['start'])

        shadow = _shadow_rows(h, start, end)
        actual, ours, meteo = _benchmarks(h, start, end)
        shadow['time'] = pd.to_datetime(shadow['time'])
        df = shadow.merge(actual, on='time', how='left').merge(ours, on='time', how='left') \
                   .merge(meteo, on='time', how='left')
        df['day'] = df['time'].dt.normalize()

        scored = df.dropna(subset=['actual', 'p50', 'ours', 'meteo'])
        summary, daily, promotion = {}, [], None
        if not scored.empty:
            summary = {
                'new': _metrics(scored, 'p50', 'p10', 'p90'),
                'ours': _metrics(scored, 'ours'),
                'meteo': _metrics(scored, 'meteo'),
            }
            for day, g in scored.groupby('day'):
                mae = {k: float(np.abs(g['actual'] - g[col]).mean()) for k, col in FORECASTS.items()}
                daily.append({'day': day.strftime('%Y-%m-%d'), 'hours': len(g),
                              **{f'mae_{k}': v for k, v in mae.items()}, 'best': min(mae, key=mae.get),
                              'degraded': bool(g['degraded'].any()),
                              'fallback': bool((g['model'] != 'main').any())})
            best_days = {k: sum(d['best'] == k for d in daily) for k in FORECASTS}
            lowest_error = summary['new']['wmape'] < min(summary['ours']['wmape'], summary['meteo']['wmape'])
            most_days_best = best_days['new'] > max(best_days['ours'], best_days['meteo'])
            promotion = {
                'days': len(daily), 'needed_days': h['days'], 'best_days': best_days,
                'lowest_error': lowest_error, 'most_days_best': most_days_best,
                'met': len(daily) >= h['days'] and lowest_error and most_days_best,
            }

        def col(name):
            return [None if pd.isna(v) else round(float(v), 2) for v in df[name]]

        return jsonify({
            'horizon': horizon, 'scored_cutoff': h['cutoff'], 'scored_written': h['written'],
            'start': start.strftime('%Y-%m-%d'), 'end': (end - timedelta(days=1)).strftime('%Y-%m-%d'),
            'summary': summary, 'daily': daily, 'promotion': promotion,
            'latest': _latest(h, today, actual, ours, meteo),
            'hourly': {'time': df['time'].dt.strftime('%Y-%m-%d %H:%M').tolist(), 'actual': col('actual'),
                       'p10': col('p10'), 'p50': col('p50'), 'p90': col('p90'),
                       'ours': col('ours'), 'meteo': col('meteo')},
            'runs': _runs(h),
        })
    except Exception as e:
        return api_error('ptf_shadow.data', e)

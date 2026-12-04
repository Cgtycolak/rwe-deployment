"""The PTF model: LightGBM quantiles (P10/P50/P90) plus a ridge regression on the same inputs.

A Variant fixes the scale of the target (plain TL or relative to the price cap),
whether Meteologica's own price forecast is an input, how fast old days lose
weight, and how the point forecast is formed (tree median, ridge, or their mean).
"""
from dataclasses import dataclass, replace

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

CALENDAR = ['hour', 'dow', 'is_weekend', 'month', 'doy_sin', 'doy_cos', 'is_holiday', 'is_half_holiday',
            'is_ramadan', 'days_to_holiday', 'days_from_holiday']
FUNDAMENTALS = ['demand', 'wind', 'pv', 'pv_licensed', 'pv_unlicensed', 'hydro_dam', 'hydro_ror',
                'res_load', 'res_ror', 'res_thermal', 'wind_spread', 'pv_spread',
                'res_load_dmean', 'res_load_dmin', 'res_load_dmax', 'res_load_vs_dmean',
                'res_ror_dmean', 'res_ror_dmin', 'res_ror_dmax', 'res_ror_vs_dmean',
                'res_thermal_dmean', 'res_thermal_dmin', 'res_thermal_dmax', 'res_thermal_vs_dmean',
                'demand_dmean', 'wind_dmean', 'pv_dmean',
                'res_ror_d24', 'res_thermal_d24', 'res_ror_d168', 'res_thermal_d168',
                'd1_zero_hours', 'd1_cap_hours', 'grf_usd_mmbtu']
PRICES_TL = ['ptf_lag24', 'ptf_lag48', 'ptf_lag168', 'd1_mean', 'd1_max', 'd1_min', 'd1_std', 'w1_mean',
             'ptf_hour_w1_mean', 'gas_cost', 'usd_try', 'cap']
PRICES_REL = ['ptf_lag24_rel', 'ptf_lag168_rel', 'd1_mean_rel', 'd1_max_rel', 'd1_min_rel', 'd1_std_rel',
              'w1_mean_rel', 'ptf_hour_w1_mean_rel', 'gas_cost_rel']

QUANTILES = (0.1, 0.5, 0.9)
LGB_PARAMS = dict(n_estimators=500, learning_rate=0.04, num_leaves=31, min_child_samples=40,
                  subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
                  verbose=-1, n_jobs=8)


@dataclass(frozen=True)
class Variant:
    scale: str = 'tl'          # 'tl' or 'rel' (target divided by the cap in force)
    meteo: bool = False        # Meteologica's PTF forecast as an input
    half_life: float = 180.0   # days; a day this old counts half as much. inf = equal weights
    point: str = 'lgb'         # 'lgb', 'ridge' or 'avg'

    @property
    def name(self):
        hl = 'all' if np.isinf(self.half_life) else f'{self.half_life:g}d'
        return f"{self.scale}{'+meteo' if self.meteo else ''} hl={hl} {self.point}"

    def features(self):
        cols = CALENDAR + FUNDAMENTALS + (PRICES_TL if self.scale == 'tl' else PRICES_REL)
        if self.meteo:
            cols.append('price_meteo' if self.scale == 'tl' else 'price_meteo_rel')
        return cols

    def target(self):
        return 'ptf' if self.scale == 'tl' else 'ptf_rel'

    def with_(self, **kw):
        return replace(self, **kw)


def weights(days, as_of, half_life):
    if np.isinf(half_life):
        return np.ones(len(days))
    age = (as_of - days).dt.days.to_numpy()
    return 0.5 ** (age / half_life)


class PtfModel:
    def __init__(self, variant, quantiles=QUANTILES):
        self.v = variant
        self.quantiles = quantiles
        self.models = {}
        self.ridge = None
        self.fill = None

    def fit(self, train, as_of):
        cols = self.v.features()
        y = train[self.v.target()].to_numpy()
        w = weights(train['day'], as_of, self.v.half_life)
        X = train[cols]
        if self.v.point != 'ridge':
            for q in self.quantiles:
                m = lgb.LGBMRegressor(objective='quantile', alpha=q, **LGB_PARAMS)
                m.fit(X, y, sample_weight=w)
                self.models[q] = m
        if self.v.point in ('ridge', 'avg') or not self.models:
            self.fill = X.median()
            Xr = self._ridge_matrix(X.fillna(self.fill))
            self.ridge = make_pipeline(StandardScaler(), Ridge(alpha=10.0))
            self.ridge.fit(Xr, y, ridge__sample_weight=w)
        return self

    @staticmethod
    def _ridge_matrix(X):
        """Hour and weekday as one-hot for the linear model; trees use them as numbers."""
        hours = pd.get_dummies(X['hour'].astype(int), prefix='h').reindex(columns=[f'h_{i}' for i in range(24)], fill_value=0)
        dows = pd.get_dummies(X['dow'].astype(int), prefix='d').reindex(columns=[f'd_{i}' for i in range(7)], fill_value=0)
        return pd.concat([X.drop(columns=['hour', 'dow']), hours, dows], axis=1).astype(float)

    def predict(self, rows):
        """DataFrame [p10, p50, p90] in TL/MWh, clipped to [0, cap] and non-crossing."""
        cols = self.v.features()
        X = rows[cols]
        out = pd.DataFrame(index=rows.index)
        if self.models:
            for q, m in self.models.items():
                out[f'p{int(q * 100)}'] = m.predict(X)
        if self.ridge is not None:
            r = self.ridge.predict(self._ridge_matrix(X.fillna(self.fill)))
            out['ridge50'] = r
            if 'p50' in out:
                out['lgb50'] = out['p50']
            if self.v.point == 'ridge':
                out['p50'] = r
            elif self.v.point == 'avg':
                out['p50'] = (out['p50'] + r) / 2
        scale = rows['cap'].to_numpy() if self.v.scale == 'rel' else 1.0
        for c in out:
            out[c] = np.clip(out[c].to_numpy() * scale, 0, rows['cap'].to_numpy())
        if {'p10', 'p90'} <= set(out):
            q = np.sort(out[['p10', 'p50', 'p90']].to_numpy(), axis=1)
            out[['p10', 'p50', 'p90']] = q
        return out

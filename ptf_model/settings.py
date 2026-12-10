"""Shared constants for the PTF model. Nothing here is imported by the Flask app."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = Path(os.getenv('PTF_MODEL_DATA', ROOT / 'data'))
RAW_XTRADERS = DATA / 'raw' / 'xtraders'
# Parsed month archives, one parquet per content and month (the live job keeps only these)
VINTAGES = DATA / 'vintages'
# Single issues the live job saved from the latest-issue endpoint, for months whose
# archive Meteologica has not published yet
LIVE_ISSUES = DATA / 'live_issues'
ENV_FILE = ROOT.parent / '.env'

# Meteologica xTraders contents used by the first version (all hourly, Turkey total)
XTRADERS_CONTENTS = {
    'demand': 1455,
    'wind': 1446,
    'pv_licensed': 1429,
    'pv_unlicensed': 1430,
    'hydro_dam': 1459,
    'hydro_ror': 1463,
    'price_meteo': 4687,
}

# The first issues needed are the ones made on 2022-12-31 for 2023-01-01
HISTORY_START = (2022, 12)

# Every input for delivery day D is limited to what was issued before this hour
# on D-1, Istanbul time. 10:00 is the official run, 07:00 the early one.
CUTOFF_HOURS = (7, 10)
OFFICIAL_CUTOFF = 10
# D+2 uses Meteologica's issues from before 13:00 on D-2 and D-1's PTF from the day-ahead
# auction. EPIAS publishes that price as the interim PTF (`interim-mcp`, in TL only) by
# about 13:15, and as the final PTF, with its USD price, at about 14:00. The D+2 run
# waits for the interim one, so D+2 knows the same TL prices as D+1 does at 10:00, and
# USD/TRY one day earlier. (D+2 ran at 14:00 on 2026-12-09 and at 10:00 before that.)
D2_CUTOFF = 13
PTF_OUT_HOUR = 13
PTF_FINAL_HOUR = 14


def price_lag(horizon, cutoff_hour):
    """Days from the delivery day back to the last PTF day published at the cut-off.

    1 for D+1 at 10:00 and for D+2 at 13:00 (D-1's price is out), 2 for D+2 at 10:00.
    """
    lag = horizon - (1 if cutoff_hour >= PTF_OUT_HOUR else 0)
    if lag < 1:
        raise ValueError(f'D+{horizon} at {cutoff_hour}:00 would know its own price')
    return lag


def fx_lag(horizon, cutoff_hour):
    """Days back to the last PTF day whose USD price, and so USD/TRY, is out at the cut-off.

    Equal to price_lag() except between the interim and the final PTF (D+2 at 13:00: 2).
    """
    return max(price_lag(horizon, cutoff_hour), horizon - (1 if cutoff_hour >= PTF_FINAL_HOUR else 0))

# Maximum settlement price in force, TL/MWh, as (first delivery day, cap).
# Read off epias.ptf: the days PTF first cleared at each new limit. Early 2023
# limits were set month by month. Add a row when EPDK changes the limit; the
# daily job flags any PTF above the cap it knows.
PRICE_CAPS = [
    ('2023-01-01', 4200),
    ('2023-02-01', 3650),
    ('2023-03-01', 3050),
    ('2023-04-01', 2600),
    ('2023-07-01', 2700),
    ('2024-07-01', 3000),
    ('2025-04-05', 3400),
    ('2026-04-04', 4500),
]

# Turkey has been on UTC+3 all year since September 2016, so every timestamp in
# this package is naive Istanbul wall-clock time, and UTC converts with +3 h.
UTC_OFFSET_HOURS = 3

# Energy in 1000 Sm3 of pipeline gas, MWh, from BOTAS's reference gross calorific
# value of 9155 kcal/Sm3. Only scales a feature, so the exact figure is not critical.
GAS_MWH_PER_1000SM3 = 10.64
# Efficiency of the gas plant assumed to set the price, for the marginal-cost feature
CCGT_EFFICIENCY = 0.52

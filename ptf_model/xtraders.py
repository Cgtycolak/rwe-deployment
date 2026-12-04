"""Meteologica xTraders archive: download month ZIPs and read them back as forecast vintages.

Every ZIP holds one JSON file per forecast update issued in that month. Each file
carries its issue time (`issue_date`, UTC) and ~14 days of hourly entries whose
target hour is the `From` field (local time plus a UTC offset). The file name is
not trusted for either: `*_post_<MODEL>` files are issued hours after their name.

    python -m ptf_model.xtraders download          # all products, newest month first, resumable
    python -m ptf_model.xtraders download --pause 3
"""
import argparse
import io
import json
import os
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests
from dotenv import load_dotenv

if __package__ in (None, ''):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from ptf_model.settings import ENV_FILE, HISTORY_START, RAW_XTRADERS, XTRADERS_CONTENTS

API = 'https://api-markets.meteologica.com/api/v1'


class QuotaError(RuntimeError):
    """Meteologica answered 429 repeatedly; stop and resume later."""


class Client:
    def __init__(self):
        load_dotenv(ENV_FILE)
        self.user = os.getenv('XTRADERS_USERNAME')
        self.password = os.getenv('XTRADERS_PASSWORD')
        if not self.user or not self.password:
            raise RuntimeError('XTRADERS_USERNAME / XTRADERS_PASSWORD are not set')
        self.token = self._login()

    def _login(self):
        r = requests.post(f'{API}/login', json={'user': self.user, 'password': self.password}, timeout=30)
        r.raise_for_status()
        return r.json()['token']

    def _get(self, path, timeout=180):
        for attempt in range(4):
            r = requests.get(f'{API}/{path}', params={'token': self.token}, timeout=timeout)
            if r.status_code == 401:
                self.token = self._login()
                continue
            if r.status_code == 429:
                if attempt >= 1:
                    raise QuotaError(f'429 on {path}')
                time.sleep(60)
                continue
            if r.status_code in (500, 502, 503, 504):
                time.sleep(10 * (attempt + 1))
                continue
            return r
        r.raise_for_status()
        return r

    def month_archive(self, content_id, year, month):
        """Raw ZIP bytes for one month of issues, or None when there is none."""
        r = self._get(f'contents/{content_id}/historical_data/{year}/{month}')
        if r.status_code == 404 or not r.content.startswith(b'PK'):
            return None
        r.raise_for_status()
        return r.content

    def latest(self, content_id):
        """The most recent issue as parsed JSON."""
        r = self._get(f'contents/{content_id}/data', timeout=60)
        r.raise_for_status()
        return r.json()


def months(start=HISTORY_START, end=None):
    end = end or (date.today().year, date.today().month)
    y, m = start
    out = []
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def archive_path(content_id, year, month):
    return RAW_XTRADERS / str(content_id) / f'{year}-{month:02d}.zip'


def download(pause=2.0, products=None):
    """Fetch every missing month ZIP, newest month first. The current month is always refetched."""
    client = Client()
    today = date.today()
    ids = [XTRADERS_CONTENTS[p] for p in (products or XTRADERS_CONTENTS)]
    total = fetched = 0
    for y, m in reversed(months()):
        for cid in ids:
            path = archive_path(cid, y, m)
            current = (y, m) == (today.year, today.month)
            if path.exists() and not current:
                continue
            total += 1
            try:
                blob = client.month_archive(cid, y, m)
            except QuotaError as e:
                print(f'Stopping on quota error: {e}. Rerun later to resume.', flush=True)
                return False
            if blob is None:
                print(f'{cid} {y}-{m:02d}: no archive', flush=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix('.part')
                tmp.write_bytes(blob)
                tmp.rename(path)
                fetched += 1
                print(f'{cid} {y}-{m:02d}: {len(blob) / 1e6:.1f} MB', flush=True)
            time.sleep(pause)
    print(f'Done: {fetched} archives fetched of {total} requested.', flush=True)
    return True


# --- parsing -----------------------------------------------------------------

def _utc(local, offset):
    """'2026-09-02 23:00' + 'UTC+0300' -> naive UTC datetime."""
    sign, hh, mm = 1, 3, 0
    if offset and offset.startswith('UTC') and len(offset) == 8:
        sign = -1 if offset[3] == '-' else 1
        hh, mm = int(offset[4:6]), int(offset[6:8])
    return datetime.strptime(local, '%Y-%m-%d %H:%M') - sign * timedelta(hours=hh, minutes=mm)


def _issue_utc(name, doc):
    issued = doc.get('issue_date')
    if issued:
        return datetime.strptime(issued[:19], '%Y-%m-%d %H:%M:%S')
    # Older files without issue_date: update_id / file name are Istanbul time
    stamp = str(doc.get('update_id') or name.split('_')[1][:12])
    return datetime.strptime(stamp[:12], '%Y%m%d%H%M') - timedelta(hours=3)


def _value_keys(entry):
    """Forecast, p10 and p90 column names; the price product names them differently."""
    keys = list(entry)
    main = 'forecast' if 'forecast' in entry else next(
        (k for k in keys if k not in ('From yyyy-mm-dd hh:mm', 'To yyyy-mm-dd hh:mm', 'UTC offset from (UTC+/-hhmm)',
                                      'UTC offset to (UTC+/-hhmm)') and 'perc' not in k and 'capacity' not in k
         and 'ARPEGE' not in k and 'ECMWF' not in k and 'GFS' not in k), None)
    p10 = next((k for k in keys if 'perc10' in k), None)
    p90 = next((k for k in keys if 'perc90' in k), None)
    return main, p10, p90


COLUMNS = ['issue_utc', 'target_utc', 'value', 'p10', 'p90']
# The D+1 model never needs entries further ahead than this; it keeps the tables small
MAX_LEAD_HOURS = 72


def _doc_rows(name, doc, max_lead_hours=MAX_LEAD_HOURS):
    """One issue (parsed JSON) -> rows of COLUMNS."""
    try:
        issued = _issue_utc(name, doc)
    except (ValueError, KeyError, IndexError):
        return []
    data = doc.get('data') or []
    if not data:
        return []
    main, p10, p90 = _value_keys(data[0])
    if main is None:
        return []
    horizon = issued + timedelta(hours=max_lead_hours)
    rows = []
    for e in data:
        try:
            target = _utc(e['From yyyy-mm-dd hh:mm'], e.get('UTC offset from (UTC+/-hhmm)'))
        except (KeyError, ValueError):
            continue
        if target > horizon:
            break
        if target < issued - timedelta(hours=1):
            continue
        rows.append((issued, target, _num(e.get(main)), _num(e.get(p10)) if p10 else None,
                     _num(e.get(p90)) if p90 else None))
    return rows


def _frame(rows):
    return pd.DataFrame(rows, columns=COLUMNS).dropna(subset=['value'])


def read_archive(blob):
    """One month ZIP -> DataFrame [issue_utc, target_utc, value, p10, p90] (naive UTC)."""
    rows = []
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        for name in z.namelist():
            if not name.endswith('.json'):
                continue
            try:
                doc = json.loads(z.read(name))
            except ValueError:
                continue
            rows += _doc_rows(name, doc)
    return _frame(rows)


def read_issue(doc):
    """The latest-issue endpoint's JSON -> the same columns as read_archive."""
    name = f"x_{doc.get('update_id', '')}.json"
    return _frame(_doc_rows(name, doc))


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['download'])
    ap.add_argument('--pause', type=float, default=2.0)
    ap.add_argument('--products', nargs='*')
    args = ap.parse_args()
    ok = download(pause=args.pause, products=args.products)
    sys.exit(0 if ok else 2)

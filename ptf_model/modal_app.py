"""Modal deployment of the shadow PTF job. Runs on Modal, not on Render.

Scheduled runs, shortly before each cut-off, so every input they fetch was issued
before it: 06:50 (D+1, cut-off 07:00) and 09:50 (D+1, cut-off 10:00, the official D+1
forecast). D+2 has a 13:00 cut-off: Meteologica's issues are saved at 12:58 on a small
container, and the forecast runs at 13:15, once the day-ahead auction's price of D-1
is out (live.wait_for_ptf). Each run takes a minute or two.

    modal deploy -m ptf_model.modal_app                     # from the repo root, ptf_model venv
    modal run -m ptf_model.modal_app::dry_run               # tomorrow, no DB writes
    modal run -m ptf_model.modal_app::dry_run --horizon 2   # the day after tomorrow (cut-off 13:00)
    modal run -m ptf_model.modal_app::dry_run --replay 2026-11-30

Needs the Modal secret `rwe-ptf-model` (XTRADERS_USERNAME/PASSWORD, USERNAME/PASSWORD
for EPIAS, SUPABASE_USER/PASSWORD, PTF_DB_URL = the Render Postgres URL) and the
volume `rwe-ptf-model-data` holding vintages/, ptf.parquet and grf.parquet.
"""
from pathlib import Path

import modal

from ptf_model.settings import D2_CUTOFF

ROOT = Path(__file__).resolve().parent

app = modal.App('rwe-ptf-shadow')
volume = modal.Volume.from_name('rwe-ptf-model-data', create_if_missing=True)
secret = modal.Secret.from_name('rwe-ptf-model')


def _skip(path: Path) -> bool:
    """Ship only the package's own .py files, never its venv or data."""
    parts = set(Path(path).parts)
    return bool(parts & {'.venv', 'data', '__pycache__'}) or Path(path).suffix != '.py'


image = (
    modal.Image.debian_slim(python_version='3.12')
    .pip_install_from_requirements(str(ROOT / 'requirements.txt'))
    .env({'PTF_MODEL_DATA': '/data'})
    .add_local_python_source('ptf_model', ignore=_skip)
)

# include_source=False: by default Modal also uploads the whole ptf_model folder,
# data/ included (~2 GB of archives); the image already carries the .py files.
BASE = dict(image=image, secrets=[secret], volumes={'/data': volume}, cpu=2.0, memory=6144,
            timeout=1200, include_source=False)
RUN = dict(BASE, max_containers=1, retries=modal.Retries(max_retries=2, initial_delay=60.0))


def _run(cutoff, dry_run=False, replay=None, horizon=1, refresh=True):
    from datetime import date

    from ptf_model import live
    volume.reload()
    try:
        return live.run(cutoff, dry_run=dry_run, replay_day=date.fromisoformat(replay) if replay else None,
                        horizon=horizon, refresh=refresh)
    finally:
        volume.commit()


@app.function(schedule=modal.Cron('50 6 * * *', timezone='Europe/Istanbul'), **RUN)
def run_0700():
    return _run(7)


@app.function(schedule=modal.Cron('50 9 * * *', timezone='Europe/Istanbul'), **RUN)
def run_1000():
    return _run(10)


# D+2. Meteologica issues demand, wind, solar and hydro forecasts again at about 13:15, so
# the issues from before the 13:00 cut-off are saved just before it, on the smallest
# container (only the latest issues, no month archives).
@app.function(schedule=modal.Cron('58 12 * * *', timezone='Europe/Istanbul'),
              **dict(RUN, cpu=0.125, memory=1024, timeout=600))
def issues_1300():
    from ptf_model import live
    volume.reload()
    notes = []
    try:
        live.refresh_meteologica(notes, archives=False)
    finally:
        volume.commit()
    print(notes or 'latest issues saved', flush=True)
    return notes


# The forecast runs once D-1's price is out as EPIAS's interim PTF (by about 13:15) and
# waits for it for up to 40 minutes if it is late, hence the longer timeout. One CPU:
# Modal bills the reserved cores while it waits, and two would only save seconds.
@app.function(schedule=modal.Cron('15 13 * * *', timezone='Europe/Istanbul'),
              **dict(RUN, timeout=3600, cpu=1.0))
def run_1300():
    return _run(D2_CUTOFF, horizon=2)


@app.function(**BASE)
def dry_run_remote(cutoff: int = 10, replay: str = '', horizon: int = 1):
    return _run(cutoff, dry_run=True, replay=replay or None, horizon=horizon)


@app.local_entrypoint()
def dry_run(cutoff: int = 0, replay: str = '', horizon: int = 1):
    """cutoff defaults to 10 for D+1 and 14 for D+2."""
    print(dry_run_remote.remote(cutoff or (10 if horizon == 1 else D2_CUTOFF), replay, horizon))

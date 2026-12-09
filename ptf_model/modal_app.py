"""Modal deployment of the shadow PTF job. Runs on Modal, not on Render.

Three scheduled runs a day, shortly before each cut-off, so every input they fetch
was issued before it: 06:50 (D+1, cut-off 07:00), 09:50 (D+1, cut-off 10:00, the
official D+1 forecast) and 13:58 (D+2, cut-off 14:00, after the day-ahead auction;
it waits for D-1's price). Each run takes a minute or two.

    modal deploy -m ptf_model.modal_app                     # from the repo root, ptf_model venv
    modal run -m ptf_model.modal_app::dry_run               # tomorrow, no DB writes
    modal run -m ptf_model.modal_app::dry_run --horizon 2   # the day after tomorrow (cut-off 14:00)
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


# D+2, after the day-ahead auction. It fetches Meteologica's issues just before the 14:00
# cut-off, then waits for D-1's price to reach EPIAS's transparency service (about 14:00
# on 2026-12-09), for up to 40 minutes, hence the longer timeout. One CPU: Modal bills
# the reserved cores while it waits, and two would only save some seconds of training.
@app.function(schedule=modal.Cron('58 13 * * *', timezone='Europe/Istanbul'),
              **dict(RUN, timeout=3600, cpu=1.0))
def run_1400():
    return _run(D2_CUTOFF, horizon=2)


@app.function(**BASE)
def dry_run_remote(cutoff: int = 10, replay: str = '', horizon: int = 1):
    return _run(cutoff, dry_run=True, replay=replay or None, horizon=horizon)


@app.local_entrypoint()
def dry_run(cutoff: int = 0, replay: str = '', horizon: int = 1):
    """cutoff defaults to 10 for D+1 and 14 for D+2."""
    print(dry_run_remote.remote(cutoff or (10 if horizon == 1 else D2_CUTOFF), replay, horizon))

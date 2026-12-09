"""Modal deployment of the shadow PTF job. Runs on Modal, not on Render.

Two scheduled runs a day, 10 minutes before each cut-off, so every input they
fetch was issued before it: 06:50 (cut-off 07:00) and 09:50 (cut-off 10:00,
the official forecast). Each run takes a few minutes on 2 CPUs. The 09:50 run
also forecasts D+2 right after D+1, from the inputs it has just fetched.

    modal deploy -m ptf_model.modal_app                     # from the repo root, ptf_model venv
    modal run -m ptf_model.modal_app::dry_run               # tomorrow, no DB writes
    modal run -m ptf_model.modal_app::dry_run --horizon 2   # the day after tomorrow
    modal run -m ptf_model.modal_app::dry_run --replay 2026-11-30

Needs the Modal secret `rwe-ptf-model` (XTRADERS_USERNAME/PASSWORD, USERNAME/PASSWORD
for EPIAS, SUPABASE_USER/PASSWORD, PTF_DB_URL = the Render Postgres URL) and the
volume `rwe-ptf-model-data` holding vintages/, ptf.parquet and grf.parquet.
"""
import traceback
from pathlib import Path

import modal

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
    status = _run(10)
    # D+2 in the same container: no second refresh, so it stays cheap and its inputs are
    # the ones fetched before 10:00. Its failure is logged in ptf_shadow_run_d2 and must
    # not make Modal retry the D+1 run.
    try:
        _run(10, horizon=2, refresh=False)
    except Exception:
        traceback.print_exc()
    return status


@app.function(**BASE)
def dry_run_remote(cutoff: int = 10, replay: str = '', horizon: int = 1):
    return _run(cutoff, dry_run=True, replay=replay or None, horizon=horizon)


@app.local_entrypoint()
def dry_run(cutoff: int = 10, replay: str = '', horizon: int = 1):
    print(dry_run_remote.remote(cutoff, replay, horizon))

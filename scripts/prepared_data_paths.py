"""Publish completed raw-to-ML runs and resolve their training inputs."""
import hashlib
import json
from pathlib import Path


def manifest_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def new_preparation_run(root):
    """Reserve a readable run folder without replacing a previous preparation."""
    parent = Path(root).resolve()/'data/preparation_runs'
    parent.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        run = parent/f'run_{number:02d}'
        try:
            run.mkdir()
            return run
        except FileExistsError:
            number += 1


def publish_preparation(root, run, if_folder, ae_folder, *, publish_latest=True):
    """Switch latest only after verification of a fully rebuilt run."""
    root, run = Path(root).resolve(), Path(run).resolve()
    if not run.is_relative_to(root/'data/preparation_runs'):
        raise ValueError('Run directory must stay inside data/preparation_runs.')
    verification = json.loads((run/'pipeline_verification.json').read_text(encoding='utf-8'))
    if verification.get('status') != 'passed' or not verification.get('rebuilt_from_raw'):
        raise ValueError('Raw-to-ML verification has not passed.')
    if not verification.get('raw_sources_unchanged'):
        raise ValueError('Raw files changed during preparation.')
    state = dict(status='complete', run_id=run.name, run_root=run.relative_to(root).as_posix(),
                 preparation_notebook='notebooks/01_data_preparation.ipynb')
    for kind, folder in [('if', if_folder), ('ae', ae_folder)]:
        folder = Path(folder).resolve()
        if not folder.is_relative_to(run):
            raise ValueError('Prepared data must belong to this run.')
        checked = json.loads((folder/'verification.json').read_text(encoding='utf-8'))
        manifest = json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
        if checked.get('status') != 'passed' or manifest['scaling_applied'] is not (kind == 'ae'):
            raise ValueError(f'{kind} export has not passed verification.')
        if kind == 'ae' and manifest['parent_preparation_id'] != state['if_preparation_id']:
            raise ValueError('AE data was not transformed from this IF export.')
        state[f'{kind}_data_path'] = folder.relative_to(root).as_posix()
        state[f'{kind}_manifest_sha256'] = manifest_hash(folder/'manifest.json')
        state[f'{kind}_preparation_id'] = manifest['preparation_id']
    if publish_latest:
        pointer = root/'data/latest_preparation.json'
        temporary = pointer.with_name(f'latest_preparation.{run.name}.tmp')
        temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding='utf-8')
        temporary.replace(pointer)
    return state

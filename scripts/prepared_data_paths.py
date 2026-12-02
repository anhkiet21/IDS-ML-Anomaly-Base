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


def resolve_data_folder(root, folder, kind):
    from baseline_run import frozen_preparation
    root = Path(root).resolve()
    if kind not in {'if', 'ae'}:
        raise ValueError('kind must be if or ae')
    current = frozen_preparation(root)
    if folder != 'latest':
        requested = (root/'data'/folder).resolve()
        if requested != (root/current[f'{kind}_data_path']).resolve():
            raise ValueError('Không được nạp dữ liệu đã xử lý từ baseline trước.')
    pointer = root/'data/latest_preparation.json'
    if not pointer.is_file():
        raise FileNotFoundError('Chạy hết notebook 01 từ raw trước: thiếu data/latest_preparation.json')
    state = json.loads(pointer.read_text(encoding='utf-8'))
    if state != current:
        raise ValueError('Con trỏ latest không thuộc baseline mới đang hoạt động.')
    if state.get('status') != 'complete':
        raise ValueError('Lần chuẩn bị dữ liệu được chọn chưa hoàn tất.')
    run = (root/state['run_root']).resolve()
    if not run.is_relative_to(root/'data/preparation_runs'):
        raise ValueError('Run directory must stay inside data/preparation_runs.')
    target = (root/state[f'{kind}_data_path']).resolve()
    if not target.is_relative_to(run):
        raise ValueError('Prepared data path is outside the completed run.')
    path = target/'manifest.json'
    if not path.is_file() or manifest_hash(path) != state[f'{kind}_manifest_sha256']:
        raise ValueError('Manifest của dữ liệu đã thay đổi hoặc không còn tồn tại.')
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest['preparation_id'] != state[f'{kind}_preparation_id']:
        raise ValueError('Preparation identity differs from the completed run.')
    if manifest['scaling_applied'] is not (kind == 'ae'):
        raise ValueError('IF needs unscaled data; AE needs its own transformed data.')
    return target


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

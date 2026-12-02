"""Isolated raw-to-model baselines. Never fall back to historical artifacts."""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib
import json
import os
from pathlib import Path
import uuid
import sys

ROOT = Path(__file__).resolve().parents[1]
RUN_ENV = 'IDS_BASELINE_RUN_ID'
INITIAL_CONFIGS = {
    'IF': dict(n_estimators=100, max_samples='auto', max_features=1.0,
               contamination='auto', bootstrap=False, random_state=42, n_jobs=4),
    'AE': dict(hidden_dims=[64, 32, 8, 32, 64], batch_size=4096,
               max_epochs=30, patience=5, min_delta=0.0001,
               learning_rate=0.001, weight_decay=1e-5, loss='mse',
               seed=42, cpu_threads=4),
}


def _read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def _write(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def _digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _context(root=ROOT):
    root = Path(root).resolve()
    pointer = root / 'outputs/active_baseline.json'
    if not pointer.is_file():
        raise FileNotFoundError('Chạy notebook 01 để tạo baseline mới từ raw trước; không dùng kết quả cũ.')
    active = _read(pointer)
    folder = (root / active['run_root']).resolve()
    if not folder.is_relative_to(root / 'outputs/baseline_runs') or folder == root / 'outputs/baseline_runs':
        raise ValueError('Baseline output must stay inside outputs/baseline_runs.')
    context = _read(folder / 'run.json')
    if context['baseline_run_id'] != active['baseline_run_id'] or context['run_root'] != active['run_root']:
        raise RuntimeError('Active baseline identity changed.')
    token = os.environ.get(RUN_ENV)
    if token and token != context['baseline_run_id']:
        raise RuntimeError('Another baseline became active; refusing to mix runs.')
    return context


def baseline_run_id(root=ROOT):
    return _context(root)['baseline_run_id']


def active_run_root(root=ROOT, require_prepared=True):
    context = _context(root)
    if require_prepared and not context.get('preparation'):
        raise RuntimeError('Baseline mới chưa chuẩn bị xong dữ liệu raw; chạy hết notebook 01.')
    return (Path(root).resolve() / context['run_root']).resolve()


def assert_output_in_active_run(path, root=ROOT):
    path = Path(path).resolve()
    folder = active_run_root(root)
    if not path.is_relative_to(folder) or path == folder:
        raise ValueError('Refusing artifacts outside the active baseline run: ' + str(path))
    return path


def begin_baseline(root=ROOT):
    """Allocate an empty namespace before processing any raw file."""
    root = Path(root).resolve()
    parent = root / 'outputs/baseline_runs'
    parent.mkdir(parents=True, exist_ok=True)
    number = 1
    while True:
        folder = parent / f'baseline_{number:02d}'
        try:
            folder.mkdir()
            break
        except FileExistsError:
            number += 1
    context = dict(baseline_run_id=uuid.uuid4().hex, run_root=folder.relative_to(root).as_posix(),
                   created_utc=datetime.now(timezone.utc).isoformat(), status='preparing',
                   preparation=None, historical_reuse_allowed=False,
                   preparation_claimed=False)
    _write(folder / 'run.json', context)
    _write(root / 'outputs/active_baseline.json',
           {key: context[key] for key in ('baseline_run_id', 'run_root')})
    return context


def begin_preparation(root=ROOT):
    """Notebook 01 starts a new baseline; runner may preallocate its namespace."""
    from prepared_data_paths import new_preparation_run
    root = Path(root).resolve()
    context = _context(root) if os.environ.get(RUN_ENV) else begin_baseline(root)
    if context['status'] != 'preparing' or context['preparation_claimed']:
        raise RuntimeError('This baseline already started preparation. Start a new run instead of reusing it.')
    run = new_preparation_run(root)
    context.update(preparation_claimed=True, preparation_run_root=run.relative_to(root).as_posix())
    _write(root / context['run_root'] / 'run.json', context)
    _write(run / 'baseline_origin.json', dict(baseline_run_id=context['baseline_run_id'],
           created_utc=datetime.now(timezone.utc).isoformat(), rebuilt_from_raw=True,
           reused_existing_data=False))
    return run


def attach_preparation(state, root=ROOT):
    """Bind only the newly allocated raw preparation to the current baseline."""
    root = Path(root).resolve()
    context = _context(root)
    if context.get('preparation') is not None:
        raise RuntimeError('Prepared inputs are already locked for this baseline.')
    if state['run_root'] != context.get('preparation_run_root'):
        raise RuntimeError('Cannot attach a previous preparation to the new baseline.')
    run = (root / state['run_root']).resolve()
    origin = _read(run / 'baseline_origin.json')
    verification = _read(run / 'pipeline_verification.json')
    if (origin['baseline_run_id'] != context['baseline_run_id']
            or verification.get('baseline_run_id') != context['baseline_run_id']
            or verification.get('status') != 'passed'
            or not verification.get('rebuilt_from_raw')
            or verification.get('reused_existing_data') is not False
            or not verification.get('raw_sources_unchanged')):
        raise RuntimeError('Fresh raw preparation provenance did not pass.')
    state = dict(state, baseline_run_id=context['baseline_run_id'])
    context.update(preparation=state, status='prepared')
    folder = root / context['run_root']
    _write(folder / 'frozen_preparation.json', state)
    for child in ('experiments', 'ae_architecture_pilot', 'if_ae_comparison', 'if_ae_comparison/matched_ab'):
        _write(folder / child / 'frozen_preparation.json', state)
    _write(folder / 'run.json', context)
    verify_active_run(root)
    # Publish latest only after active-baseline binding and provenance succeeded.
    _write(root / 'data/latest_preparation.json', state)
    return state


def frozen_preparation(root=ROOT):
    context = verify_active_run(root)
    return deepcopy(context['preparation'])


def verify_active_run(root=ROOT):
    """Validate fresh-run provenance without opening any historical output."""
    root = Path(root).resolve()
    context = _context(root)
    state = context.get('preparation')
    if state is None:
        raise RuntimeError('Current baseline has no completed raw preparation.')
    if state.get('baseline_run_id') != context['baseline_run_id']:
        raise RuntimeError('Prepared inputs belong to another baseline.')
    run = (root / state['run_root']).resolve()
    if (state['run_root'] != context['preparation_run_root']
            or not run.is_relative_to(root / 'data/preparation_runs')):
        raise RuntimeError('Prepared inputs are outside the new preparation.')
    origin = _read(run / 'baseline_origin.json')
    verification = _read(run / 'pipeline_verification.json')
    if (origin['baseline_run_id'] != context['baseline_run_id']
            or verification.get('baseline_run_id') != context['baseline_run_id']
            or verification.get('status') != 'passed'
            or not verification.get('rebuilt_from_raw')
            or verification.get('reused_existing_data') is not False):
        raise RuntimeError('Baseline must be fully rebuilt from raw.')
    for kind in ('if', 'ae'):
        folder = (root / state[f'{kind}_data_path']).resolve()
        if not folder.is_relative_to(run):
            raise RuntimeError('Cannot load prepared data from an earlier run.')
        if _digest(folder / 'manifest.json') != state[f'{kind}_manifest_sha256']:
            raise RuntimeError('Fresh input manifest changed.')
        manifest = _read(folder / 'manifest.json')
        if manifest['preparation_id'] != state[f'{kind}_preparation_id']:
            raise RuntimeError('Fresh input identity changed.')
    return context


def initial_configs():
    """Initial model definitions are source constants, never old selections."""
    return deepcopy(INITIAL_CONFIGS)


def set_run_status(status, root=ROOT, **details):
    context = _context(root)
    context.update(status=status, **details)
    _write(Path(root).resolve() / context['run_root'] / 'run.json', context)
    return context


def reload_runtime_modules():
    """Discard code cached by notebook kernels before the fresh-baseline change."""
    for name in ('prepared_data_paths', 'experiment_paths', 'ae_training',
                 'controlled_experiments', 'ae_architecture_experiment',
                 'if_ae_workflow', 'matched_ab_evaluation', 'audit_matched_workflow'):
        if name in sys.modules:
            importlib.reload(sys.modules[name])

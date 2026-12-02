"""Fresh-baseline IF grid and matched IF/AE evaluation."""
from itertools import product
import importlib.util
import json
from pathlib import Path

import pandas as pd

from ae_architecture_experiment import digest, read_json, write_json
from baseline_run import (active_run_root, baseline_run_id, frozen_preparation,
                          verify_active_run)

ROOT = Path(__file__).resolve().parents[1]
TREES = [100, 300, 500]
SAMPLES = [256, 2048, 8192, 16384]
FEATURES = [0.5, 0.75, 1.0]
SEEDS = [7, 42, 2026]


def verify_historical_artifacts():
    """Compatibility entry point: validate ONLY the current fresh baseline."""
    return verify_active_run(ROOT)


def runner():
    verify_active_run(ROOT)
    out = active_run_root(ROOT) / 'if_ae_comparison'
    frozen = frozen_preparation(ROOT)
    if read_json(out / 'frozen_preparation.json') != frozen:
        raise RuntimeError('IF inputs differ from the active raw preparation.')
    protocol = dict(version=2, baseline_run_id=baseline_run_id(ROOT),
                    implementation_sha256={name: digest(ROOT / 'scripts' / name) for name in
                        ('if_ae_workflow.py', 'controlled_experiments.py', 'experiment_paths.py', 'baseline_run.py')},
                    historical_reuse_allowed=False, trees=TREES, max_samples=SAMPLES,
                    max_features=FEATURES, seed=42, dataset='B',
                    selection=['macro_attack_recall', 'f1'], target_fpr=.01,
                    preparation=frozen)
    path = out / 'protocol.json'
    if path.exists() and read_json(path) != protocol:
        raise RuntimeError('IF grid differs from this baseline protocol.')
    write_json(path, protocol)
    spec = importlib.util.spec_from_file_location('_fresh_if_training', ROOT / 'scripts/controlled_experiments.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.OUT = out
    return module


def search_if():
    training = runner()
    out = training.OUT
    rows, trials = [], []
    for index, (trees, samples, features) in enumerate(product(TREES, SAMPLES, FEATURES), 1):
        config = dict(n_estimators=trees, max_samples=samples, max_features=features,
                      contamination='auto', bootstrap=False, random_state=42, n_jobs=4)
        trial = training.train_trial('IF', 'B', config)
        trials.append(trial)
        rows.append(dict(n_estimators=trees, max_samples=samples, max_features=features,
                         key=trial['key'], **trial['development'], **trial['training']))
        pd.DataFrame(rows).to_csv(out / 'if_grid.csv', index=False)
        print(f'IF GRID {index}/36', flush=True)
    best = min(trials, key=training.selection_rank)
    write_json(out / 'if_selection.json', dict(baseline_run_id=baseline_run_id(ROOT),
               config=best['config'], key=best['key'], development=best['development'],
               grid_rows=len(rows), protocol_sha256=digest(out / 'protocol.json')))
    confirmations = []
    for seed in SEEDS:
        config = dict(best['config'], random_state=seed)
        trial = training.train_trial('IF', 'B', config)
        confirmations.append(dict(seed=seed, key=trial['key'], config=json.dumps(config),
                                  **trial['development'], **trial['training']))
        pd.DataFrame(confirmations).to_csv(out / 'if_seed_confirmation.csv', index=False)
    return pd.DataFrame(rows).sort_values(['macro_attack_recall', 'f1'], ascending=False).reset_index(drop=True)


def train_and_evaluate():
    from matched_ab_evaluation import evaluate
    return evaluate()

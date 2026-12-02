"""Matched A/B fits using the configurations selected on B Development."""
import importlib.util
import json
from pathlib import Path

import numpy as np
import pandas as pd
import torch

from ae_architecture_experiment import digest, read_json, write_json
from baseline_run import (active_run_root, assert_output_in_active_run, baseline_run_id,
                          frozen_preparation, initial_configs, verify_active_run)
from experiment_paths import trial_folder

ROOT = Path(__file__).resolve().parents[1]
REPORT = OUT = PILOT = None
SEEDS = [7, 42, 2026]
MODEL_NAMES = {'IF': 'Isolation Forest', 'AE': 'Autoencoder'}


def configure_paths():
    """Resolve paths when invoked, so importing this module never selects a run."""
    global REPORT, OUT, PILOT
    run = active_run_root(ROOT)
    REPORT = run / 'if_ae_comparison'
    OUT = REPORT / 'matched_ab'
    PILOT = run / 'ae_architecture_pilot'
    return run


def trainer(output):
    output = assert_output_in_active_run(output, ROOT)
    spec = importlib.util.spec_from_file_location('_matched_' + output.name,
                                                 ROOT / 'scripts/controlled_experiments.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.OUT = output
    return module


def locked_inputs():
    configure_paths()
    verify_active_run(ROOT)
    OUT.mkdir(parents=True, exist_ok=True)
    frozen = frozen_preparation(ROOT)
    if frozen != read_json(REPORT / 'frozen_preparation.json') or frozen != read_json(PILOT / 'frozen_preparation.json'):
        raise RuntimeError('IF, AE and matched A/B use different preparations.')
    if_selection = read_json(REPORT / 'if_selection.json')
    if if_selection['protocol_sha256'] != digest(REPORT / 'protocol.json'):
        raise RuntimeError('IF selection does not match its grid protocol.')
    ae_selection = read_json(PILOT / 'selection_development_locked.json')
    if ae_selection['status'] != 'development_complete':
        raise RuntimeError('AE Development selection is incomplete.')
    initial = initial_configs()
    configs = {family: {'initial': initial[family], 'selected': selected}
               for family, selected in [('IF', if_selection['config']), ('AE', ae_selection['selected_config'])]}
    protocol = dict(version=2, baseline_run_id=baseline_run_id(ROOT),
                    implementation_sha256={name: digest(ROOT / 'scripts' / name) for name in
                        ('matched_ab_evaluation.py', 'controlled_experiments.py', 'ae_training.py', 'baseline_run.py')},
                    purpose='Fresh matched A/B under identical selected hidden layers and hyperparameters',
                    preparation=frozen, selection_dataset='B', selection_partition='Development',
                    selection_applied_to=['A', 'B'], configs=configs, selected_seeds=SEEDS,
                    initial_seeds=[42], target_fpr=.01, quantile=.99, method='higher',
                    attack_rule='score > threshold', initial_config_source='baseline_run.initial_configs',
                    historical_artifacts_reused=False,
                    if_selection_sha256=digest(REPORT / 'if_selection.json'),
                    ae_selection_sha256=digest(PILOT / 'selection_development_locked.json'))
    for path, value in [(OUT / 'frozen_preparation.json', frozen), (OUT / 'protocol.json', protocol)]:
        if path.exists() and read_json(path) != value:
            raise RuntimeError(f'Matched evaluation input changed: {path.name}')
        write_json(path, value)
    return configs


def validate_trial(trial, config, family, variant, module):
    assert_output_in_active_run(module.OUT, ROOT)
    data = module.data(family, variant)
    if (trial['status'] != 'complete' or trial['config'] != config or trial['family'] != family
            or trial['variant'] != variant or trial['features'] != data['features']
            or trial['preparation_id'] != data['manifest']['preparation_id']
            or trial['protocol'] != digest(module.OUT / 'protocol.json')
            or trial.get('baseline_run_id') != baseline_run_id(ROOT)
            or trial.get('origin') != 'trained_in_baseline'):
        raise RuntimeError(f'Trial identity mismatch: {trial["key"]}')
    model_path = trial_folder(module.OUT, trial['key']) / ('model.joblib' if family == 'IF' else 'model.pt')
    if trial.get('checkpoint_sha256') != digest(model_path):
        raise RuntimeError('Trial checkpoint hash mismatch.')
    if family == 'AE':
        checkpoint = torch.load(model_path, map_location='cpu', weights_only=True)
        if (checkpoint['config'] != config or checkpoint['n_features'] != len(data['features'])
                or checkpoint.get('baseline_run_id') != baseline_run_id(ROOT)
                or checkpoint.get('preparation_id') != data['manifest']['preparation_id']):
            raise RuntimeError('AE checkpoint architecture/input size mismatch.')
    else:
        model = module.load_model(trial)
        if model.n_features_in_ != len(data['features']):
            raise RuntimeError('IF checkpoint input size mismatch.')
        for key, value in config.items():
            if model.get_params()[key] != value:
                raise RuntimeError('IF checkpoint parameter mismatch: ' + key)
    return model_path


def case_name(family, variant, condition, seed):
    return f'{family.lower()}_{variant.lower()}_{condition}_seed_{seed}'


def selected_b_trial(family, config):
    """Reuse only a matching Development checkpoint from this baseline run."""
    source = REPORT if family == 'IF' else PILOT
    table_name = 'if_seed_confirmation.csv' if family == 'IF' else 'stage4_seed_confirmation.csv'
    frame = pd.read_csv(source / table_name)
    seed_field = 'random_state' if family == 'IF' else 'seed'
    rows = frame[frame.seed.eq(config[seed_field])]
    matches = []
    for key in rows.key.unique():
        trial = read_json(trial_folder(source, key) / 'trial.json')
        if trial['config'] == config:
            matches.append(trial)
    if len(matches) != 1:
        raise RuntimeError(f'Expected one current-run {family} B Development checkpoint for seed {config[seed_field]}.')
    return source, matches[0]


def evaluate():
    configs = locked_inputs()
    if (not (OUT / 'data_audit.json').exists() or
            read_json(OUT / 'data_audit.json').get('baseline_run_id') != baseline_run_id(ROOT)):
        from audit_matched_workflow import audit_data
        audit_data()
    modules = {source: trainer(source) for source in [OUT, REPORT, PILOT]}
    tasks = []
    # Freeze choices first; finish all fits before scoring Calibration/Test.
    for family in ['IF', 'AE']:
        for variant in ['A', 'B']:
            for condition in ['initial', 'selected']:
                for seed in ([42] if condition == 'initial' else SEEDS):
                    config = dict(configs[family][condition], **{'random_state' if family == 'IF' else 'seed': seed})
                    if condition == 'selected' and variant == 'B':
                        source, trial = selected_b_trial(family, config)
                    else:
                        source = OUT
                        trial = modules[source].train_trial(family, variant, config)
                    model_path = validate_trial(trial, config, family, variant, modules[source])
                    tasks.append(dict(family=family, variant=variant, condition=condition, seed=seed,
                                      config=config, key=trial['key'], trial=trial,
                                      baseline_run_id=baseline_run_id(ROOT),
                                      source=source.relative_to(ROOT).as_posix(), checkpoint_sha256=digest(model_path)))
                    print('FIT READY', family, variant, condition, seed, trial['key'], flush=True)
    checkpoints = [{k: v for k, v in task.items() if k != 'trial'} for task in tasks]
    lock = dict(baseline_run_id=baseline_run_id(ROOT),
                protocol_sha256=digest(OUT / 'protocol.json'), checkpoints=checkpoints)
    lock_path = OUT / 'checkpoints_locked.json'
    if lock_path.exists() and read_json(lock_path) != lock:
        raise RuntimeError('Matched checkpoints differ from locked evaluation.')
    write_json(lock_path, lock)
    lock_hash = digest(lock_path)
    cache_path = OUT / 'evaluation_files.json'
    if cache_path.exists() and (OUT / 'audit.json').exists():
        cache = read_json(cache_path)
        audit = read_json(OUT / 'audit.json')
        if (audit.get('status') == 'passed' and cache['checkpoint_lock_sha256'] == lock_hash
                and all((OUT / name).is_file() and digest(OUT / name) == expected
                        for name, expected in cache['files'].items())):
            verify_active_run(ROOT)
            write_json(OUT / 'progress.json', dict(stage='complete', cases=16, audited_cache=True))
            print('MATCHED A/B: using audited evaluation cache (16 cases).', flush=True)
            return pd.read_csv(OUT / 'test_by_seed.csv')
    calibrated = []
    reference = None
    torch.set_num_threads(4)
    for task in tasks:
        module = modules[ROOT / task['source']]
        data = module.data(task['family'], task['variant'], final=True)
        test, cal = data['test'], data['calibration']
        identity = [test, data['row_ids'][test], data['y'][test], data['labels'][test]]
        if reference is None:
            reference = [part.copy() for part in identity]
        if not all(np.array_equal(a, b) for a, b in zip(reference, identity)):
            raise RuntimeError('Matched models use different Test rows/labels.')
        for field in ['train', 'dev', 'dev_benign']:
            if np.intersect1d(cal, data[field]).size or np.intersect1d(test, data[field]).size:
                raise RuntimeError('Calibration/Test overlap training or Development.')
        if np.any(data['y'][cal]) or np.intersect1d(cal, test).size:
            raise RuntimeError('Invalid Calibration partition.')
        model = module.load_model(task['trial'])
        scores = module.score(model, data, cal)
        threshold = float(np.quantile(scores, .99, method='higher'))
        calibration_fpr = float(np.mean(scores > threshold))
        if calibration_fpr > .01 + 1e-12:
            raise RuntimeError('Calibration exceeds target FPR.')
        slug = case_name(task['family'], task['variant'], task['condition'], task['seed'])
        folder = OUT / 'evaluation' / slug
        folder.mkdir(parents=True, exist_ok=True)
        np.savez_compressed(folder / 'calibration_scores.npz', row_position=cal,
                            row_id=data['row_ids'][cal], score=scores)
        calibrated.append((task, module, data, threshold, calibration_fpr, folder))
        write_json(OUT / 'progress.json', dict(stage='calibrating', completed=len(calibrated), total=len(tasks)))
        del model
    records, attack_records = [], []
    for task, module, data, threshold, calibration_fpr, folder in calibrated:
        model = module.load_model(task['trial'])
        test = data['test']
        scores = module.score(model, data, test)
        metrics, per_attack, predicted = module.metrics(data['y'][test], scores, threshold,
                                                       data['labels'][test], data['manifest']['original_labels'])
        record = dict(model=MODEL_NAMES[task['family']], family=task['family'], variant=task['variant'],
                      baseline_run_id=baseline_run_id(ROOT),
                      dataset=task['variant'], condition=task['condition'], seed=task['seed'],
                      key=task['key'], trial_key=task['key'], n_features=len(data['features']),
                      config=json.dumps(task['config']), source=task['source'],
                      checkpoint_sha256=task['checkpoint_sha256'], threshold=threshold,
                      calibration_fpr=calibration_fpr, calibration_rows=len(data['calibration']),
                      target_fpr=.01, test_rows=len(test), evaluation_lock_sha256=lock_hash,
                      **metrics, **task['trial']['training'])
        records.append(record)
        attack_records.extend(dict(family=task['family'], model=MODEL_NAMES[task['family']],
                                   variant=task['variant'], dataset=task['variant'], condition=task['condition'],
                                   seed=task['seed'], key=task['key'], **attack) for attack in per_attack)
        np.savez_compressed(folder / 'test_predictions.npz', row_position=test,
                            row_id=data['row_ids'][test], is_attack=data['y'][test],
                            label_code=data['labels'][test], score=scores, predicted_attack=predicted)
        write_json(folder / 'test_result.json', record)
        pd.DataFrame(per_attack).to_csv(folder / 'test_recall_by_attack.csv', index=False)
        write_json(OUT / 'progress.json', dict(stage='test_evaluation', completed=len(records), total=len(tasks)))
        print('TEST VERIFIED', task['family'], task['variant'], task['condition'], task['seed'],
              {key: metrics[key] for key in ['recall', 'macro_attack_recall', 'f1', 'fpr']}, flush=True)
        del model
    if digest(lock_path) != lock_hash:
        raise RuntimeError('Evaluation lock changed.')
    table, attacks = pd.DataFrame(records), pd.DataFrame(attack_records)
    table.to_csv(OUT / 'comparison_results.csv', index=False)
    attacks.to_csv(OUT / 'comparison_by_attack.csv', index=False)
    table[table.condition.eq('selected')].to_csv(OUT / 'test_by_seed.csv', index=False)
    attacks[attacks.condition.eq('selected')].to_csv(OUT / 'test_by_attack_and_seed.csv', index=False)
    verify_active_run(ROOT)
    write_json(OUT / 'progress.json', dict(stage='evaluation_complete', cases=len(table), audit_pending=True))
    print('MATCHED A/B COMPLETE', len(table), 'cases', flush=True)
    return table[table.condition.eq('selected')].reset_index(drop=True)


if __name__ == '__main__':
    evaluate()

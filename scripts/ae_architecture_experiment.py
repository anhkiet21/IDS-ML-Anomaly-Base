"""Fresh-run AE search: base LR/BS -> architecture -> retune -> seeds.

Only Train Benign and Development from the active baseline are exposed. Models
may be shared between search stages only inside that same baseline run.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import platform
import time

import numpy as np
import pandas as pd
import torch

from experiment_paths import resolve_preparation_path, trial_folder
from baseline_run import (
    active_run_root, assert_output_in_active_run, baseline_run_id,
    frozen_preparation,
)

ROOT = Path(__file__).resolve().parents[1]
ARCHITECTURES = ('minimal', 'compact', 'wide_shallow', 'base', 'wide_deep')
LEARNING_RATES = (0.0003, 0.001, 0.003)
BATCH_SIZES = (256, 512, 4096)
LATENTS = (4, 8, 16)
SEEDS = (7, 42, 2026)
FIXED = dict(batch_size=512, max_epochs=100, patience=5, min_delta=0.0001,
             learning_rate=0.001, weight_decay=1e-5, loss='mse', seed=42, cpu_threads=4)


def digest(path):
    with Path(path).open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def architecture_config(name, latent):
    if latent not in LATENTS:
        raise ValueError('Latent must be one of 4, 8, 16.')
    shapes = {
        'minimal': [latent],
        'compact': [32, latent, 32],
        'wide_shallow': [64, latent, 64],
        'base': [64, 32, latent, 32, 64],
        'wide_deep': [128, 64, latent, 64, 128],
    }
    if name not in shapes:
        raise ValueError('Unknown architecture: ' + str(name))
    return dict(hidden_dims=shapes[name])


def parameter_count(n_features, config):
    dimensions = [n_features, *config['hidden_dims'], n_features]
    return sum((left + 1) * right for left, right in zip(dimensions, dimensions[1:]))


def architecture_name(config):
    for name in ARCHITECTURES:
        for latent in LATENTS:
            if config['hidden_dims'] == architecture_config(name, latent)['hidden_dims']:
                return name, latent
    raise ValueError('Configuration is outside registered architecture search.')


def candidate_rank(trial):
    metrics = trial['development']
    count = trial['n_parameters'] if 'n_parameters' in trial else parameter_count(trial['n_features'], trial['config'])
    return (-metrics['macro_attack_recall'], -metrics['f1'], count, canonical(trial['config']))


class ArchitectureExperiment:
    def __init__(self, output_dir=None):
        self.run_root = active_run_root(ROOT)
        self.run_id = baseline_run_id(ROOT)
        current_pilot = self.run_root / 'ae_architecture_pilot'
        self.out = assert_output_in_active_run(Path(output_dir or current_pilot), ROOT)
        if self.out != current_pilot:
            raise ValueError('AE search must use ae_architecture_pilot inside the active baseline run.')
        self.out.mkdir(parents=True, exist_ok=True)
        self.source = ROOT / 'scripts' / 'controlled_experiments.py'
        spec = importlib.util.spec_from_file_location('_isolated_ae_architecture_trainer', self.source)
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)
        # This private module owns its globals; the shared imported module is untouched.
        self.runner.OUT = self.out
        self._original_data = self.runner.data
        self.runner.data = self._development_data
        self.runner.progress = self._training_progress
        self._dataset = None
        self._registered = None
        self._active_stage = None
        self.frozen = frozen_preparation(ROOT)
        if self.frozen['baseline_run_id'] != self.run_id:
            raise RuntimeError('AE inputs belong to another baseline run.')
        frozen_path = self.out / 'frozen_preparation.json'
        if frozen_path.exists() and read_json(frozen_path) != self.frozen:
            raise RuntimeError('AE inputs changed within the active baseline run.')
        if not frozen_path.exists():
            write_json(frozen_path, self.frozen)

    def protocol(self):
        if baseline_run_id(ROOT) != self.run_id or frozen_preparation(ROOT) != self.frozen:
            raise RuntimeError('The active baseline changed during AE search.')
        if self._registered is not None:
            return deepcopy(self._registered)
        folder = resolve_preparation_path(ROOT, self.frozen['ae_data_path'])
        if digest(folder / 'manifest.json') != self.frozen['ae_manifest_sha256']:
            raise RuntimeError('AE manifest does not match this baseline preparation.')
        files = ('manifest.json', 'X_B.npy', 'is_attack.npy', 'label_codes.npy', 'row_ids.npy', 'split_positions.npz')
        fingerprints = {name: digest(folder / name) for name in files}
        manifest = read_json(folder / 'manifest.json')
        for name in files:
            if name != 'manifest.json' and fingerprints[name] != manifest['file_hashes'][name]:
                raise RuntimeError('Frozen data file does not match manifest: ' + name)
        source_hashes = {name: digest(ROOT / 'scripts' / name) for name in (
            'ae_architecture_experiment.py', 'ae_training.py', 'controlled_experiments.py',
            'experiment_paths.py', 'baseline_run.py')}
        value = dict(
            version='2.0', kind='Fresh baseline AE search; DEVELOPMENT ONLY',
            baseline_run_id=self.run_id,
            source_preparation=self.frozen, data_files_sha256=fingerprints,
            implementation_sha256=source_hashes,
            fixed_training=FIXED, base_architecture=architecture_config('base', 8),
            learning_rates=list(LEARNING_RATES), batch_sizes=list(BATCH_SIZES),
            architectures={name: {str(z): architecture_config(name, z)['hidden_dims'] for z in LATENTS}
                           for name in ARCHITECTURES},
            latents=list(LATENTS), seeds=list(SEEDS), screening_seed=42, shortlist_size=3,
            selection=dict(partition='development_all', proxy_threshold_partition='development_benign',
                           target_fpr=0.01, threshold_quantile=0.99, threshold_method='higher',
                           attack_rule='score > threshold',
                           screening_rank=['maximum macro attack recall', 'maximum binary F1',
                                           'minimum parameter count', 'canonical config'],
                           confirmation_rank=['maximum mean macro attack recall over all seeds',
                                              'maximum mean F1', 'minimum parameter count', 'canonical config'],
                           checkpoint='minimum Development Benign MSE, fixed early-stopping rule',
                           calibration_used=False, test_used=False),
            stages=dict(stage1='9 LR/BS combinations on base latent 8; seed 42',
                        stage2='15 architectures/latents using stage1 LR/BS; seed 42',
                        stage3='same 9 LR/BS combinations on each of 3 shortlisted architectures; seed 42',
                        stage4='best combination for each shortlisted architecture, all 3 seeds'),
            planned_stage_rows=dict(stage1=9, stage2=15, stage3=27, stage4=9),
            cache='Only identical configurations from this baseline run may be shared across its search stages.',
            historical_reuse=False,
            limitation='Same Development used adaptively. Seeds measure training variability, not new-data uncertainty. A fresh run of the same raw dataset does not create a previously unseen Test population.',
            machine=dict(python=platform.python_version(), torch=torch.__version__, numpy=np.__version__,
                         pandas=pd.__version__, cpu_threads=4),
        )
        path = self.out / 'protocol.json'
        if path.exists():
            saved = read_json(path)
            comparable = {key: val for key, val in saved.items() if key != 'registered_utc'}
            if canonical(comparable) != canonical(value):
                raise RuntimeError('Pilot protocol/data/code changed. Use a new run directory.')
            value = saved
        else:
            value['registered_utc'] = datetime.now(timezone.utc).isoformat()
            write_json(path, value)
        self._registered = value
        self._snapshot_protected()
        return deepcopy(value)

    def _snapshot_protected(self):
        folder = resolve_preparation_path(ROOT, self.frozen['ae_data_path'])
        files = [folder / name for name in (
            'manifest.json', 'X_B.npy', 'is_attack.npy', 'label_codes.npy',
            'row_ids.npy', 'split_positions.npz')]
        files += [ROOT / 'scripts' / name for name in (
            'controlled_experiments.py', 'ae_training.py', 'experiment_paths.py',
            'ae_architecture_experiment.py', 'baseline_run.py')]
        files += [self.out / 'frozen_preparation.json']
        current = {path.relative_to(ROOT).as_posix(): digest(path) for path in files}
        path = self.out / 'protected_files_before.json'
        if path.exists():
            if read_json(path) != current:
                raise RuntimeError('Current baseline inputs or training source changed during AE search.')
        else:
            write_json(path, current)

    def _development_data(self, family='AE', variant='B', final=False):
        if family != 'AE' or variant != 'B' or final:
            raise ValueError('This pilot exposes only AE/B Train and Development, never Calibration/Test.')
        if self._dataset is None:
            self._dataset = self._original_data('AE', 'B', final=False)
            if self._dataset['manifest']['preparation_id'] != self.frozen['ae_preparation_id']:
                raise RuntimeError('Preparation identity mismatch.')
        return self._dataset

    def _training_progress(self, **values):
        write_json(self.out / 'training_progress.json', dict(values, pilot_stage=self._active_stage, updated=time.time()))

    def _trial(self, config):
        self.protocol()
        data = self._development_data()
        identity = dict(family='AE', variant='B', config=config,
                        preparation_id=data['manifest']['preparation_id'], protocol=digest(self.out / 'protocol.json'),
                        baseline_run_id=self.run_id)
        key = 'AE_B_' + hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:12]
        folder = trial_folder(self.out, key, identity)
        if not (folder / 'trial.json').exists():
            result = self.runner.train_trial('AE', 'B', config)
            result['pilot_fit_seconds'] = result['training']['fit_seconds']
            write_json(folder / 'trial.json', result)
        result = read_json(folder / 'trial.json')
        if result.get('origin') != 'trained_in_baseline':
            raise RuntimeError('AE search only accepts models trained inside this baseline run.')
        for field, expected in identity.items():
            if result[field] != expected:
                raise RuntimeError('Cached trial identity mismatch: ' + field)
        for name in ('model.pt', 'training_history.csv', 'development_scores.npz', 'development_recall_by_attack.csv'):
            if not (folder / name).is_file():
                raise RuntimeError('Incomplete cached trial: ' + str(folder / name))
        if result.get('checkpoint_sha256') != digest(folder / 'model.pt'):
            raise RuntimeError('Current baseline AE checkpoint changed.')
        if 'pilot_fit_seconds' not in result:
            result['pilot_fit_seconds'] = result['training']['fit_seconds']
            write_json(folder / 'trial.json', result)
        result['n_parameters'] = parameter_count(result['n_features'], config)
        result['architecture'], result['latent'] = architecture_name(config)
        return result

    def _stage(self, name, configs):
        self.protocol()
        self._active_stage = name
        records = []
        for index, config in enumerate(configs, 1):
            write_json(self.out / 'progress.json', dict(status='running', stage=name, completed=index - 1,
                                                       planned=len(configs), updated=time.time(), active_config=config))
            trial = self._trial(config)
            records.append(trial)
            self._table(records).to_csv(self.out / f'{name}.csv', index=False)
            print('STAGE TRIAL', name, index, '/', len(configs), trial['architecture'], trial['latent'],
                  'macro', round(trial['development']['macro_attack_recall'], 6), flush=True)
        state = dict(status='complete', trials=records, protocol_sha256=digest(self.out / 'protocol.json'))
        write_json(self.out / 'stages' / f'{name}.json', state)
        return records

    @staticmethod
    def _table(trials):
        return pd.DataFrame([dict(key=t['key'], architecture=t['architecture'], latent=t['latent'],
                                  hidden_dims=json.dumps(t['config']['hidden_dims']), learning_rate=t['config']['learning_rate'],
                                  batch_size=t['config']['batch_size'], seed=t['config']['seed'],
                                  n_parameters=t['n_parameters'], origin=t.get('origin', 'unknown'),
                                  **t['development'], **t['training']) for t in trials])

    def _state(self, stage):
        self.protocol()
        path = self.out / 'stages' / f'{stage}.json'
        if not path.exists():
            raise RuntimeError('Run ' + stage + ' first.')
        value = read_json(path)
        if value['protocol_sha256'] != digest(self.out / 'protocol.json'):
            raise RuntimeError('Stage belongs to another protocol.')
        return value

    def _save_state(self, stage, **extra):
        path = self.out / 'stages' / f'{stage}.json'
        value = self._state(stage)
        value.update(extra)
        write_json(path, value)

    def run_stage1(self):
        configs = [dict(FIXED, **architecture_config('base', 8), learning_rate=lr, batch_size=bs)
                   for lr in LEARNING_RATES for bs in BATCH_SIZES]
        trials = self._stage('stage1_lr_bs', configs)
        selected = min(trials, key=candidate_rank)
        self._save_state('stage1_lr_bs', selected_config=selected['config'], selected_key=selected['key'])
        return self._table(sorted(trials, key=candidate_rank))

    def run_stage2(self):
        anchor = self._state('stage1_lr_bs')['selected_config']
        configs = [dict(anchor, **architecture_config(name, z)) for name in ARCHITECTURES for z in LATENTS]
        trials = self._stage('stage2_architectures', configs)
        shortlist = sorted(trials, key=candidate_rank)[:3]
        self._save_state('stage2_architectures', shortlist=[t['config'] for t in shortlist])
        return self._table(sorted(trials, key=candidate_rank))

    def run_stage3(self):
        shortlist = self._state('stage2_architectures')['shortlist']
        configs = [dict(cfg, learning_rate=lr, batch_size=bs) for cfg in shortlist
                   for lr in LEARNING_RATES for bs in BATCH_SIZES]
        trials = self._stage('stage3_retuning', configs)
        selected = []
        for cfg in shortlist:
            group = [t for t in trials if t['config']['hidden_dims'] == cfg['hidden_dims']]
            selected.append(min(group, key=candidate_rank))
        self._save_state('stage3_retuning', shortlist=[t['config'] for t in selected])
        return self._table(sorted(trials, key=candidate_rank))

    def run_stage4(self):
        shortlist = self._state('stage3_retuning')['shortlist']
        configs = [dict(cfg, seed=seed) for cfg in shortlist for seed in SEEDS]
        trials = self._stage('stage4_seed_confirmation', configs)
        self._save_state('stage4_seed_confirmation', confirmed_configs=shortlist)
        self.write_report()
        return self._table(trials)

    def report(self):
        state = self._state('stage4_seed_confirmation')
        records = []
        for config in state['confirmed_configs']:
            signature = {k: v for k, v in config.items() if k != 'seed'}
            group = [t for t in state['trials'] if {k: v for k, v in t['config'].items() if k != 'seed'} == signature]
            if sorted(t['config']['seed'] for t in group) != sorted(SEEDS):
                raise RuntimeError('Incomplete or duplicated seed confirmation.')
            architecture, latent = architecture_name(config)
            records.append(dict(architecture=architecture, latent=latent, hidden_dims=json.dumps(config['hidden_dims']),
                                learning_rate=config['learning_rate'], batch_size=config['batch_size'],
                                seeds=len(group), n_parameters=group[0]['n_parameters'], config=canonical(config),
                                macro_attack_recall_mean=float(np.mean([t['development']['macro_attack_recall'] for t in group])),
                                macro_attack_recall_std=float(np.std([t['development']['macro_attack_recall'] for t in group], ddof=1)),
                                f1_mean=float(np.mean([t['development']['f1'] for t in group])),
                                f1_std=float(np.std([t['development']['f1'] for t in group], ddof=1)),
                                fpr_mean=float(np.mean([t['development']['fpr'] for t in group])),
                                score_seconds_mean=float(np.mean([t['development_score_seconds'] for t in group]))))
        return pd.DataFrame(records).sort_values(
            ['macro_attack_recall_mean', 'f1_mean', 'n_parameters', 'config'], ascending=[False, False, True, True]).reset_index(drop=True)

    def write_report(self):
        table = self.report()
        table.to_csv(self.out / 'architecture_summary.csv', index=False)
        selected = table.iloc[0].to_dict()
        config = json.loads(selected['config'])
        state = self._state('stage4_seed_confirmation')
        per_attack = []
        for trial in state['trials']:
            folder = trial_folder(self.out, trial['key'])
            frame = pd.read_csv(folder / 'development_recall_by_attack.csv')
            frame['architecture'] = trial['architecture']
            frame['latent'] = trial['latent']
            frame['seed'] = trial['config']['seed']
            per_attack.append(frame)
        attacks = pd.concat(per_attack, ignore_index=True)
        attacks.to_csv(self.out / 'development_recall_by_attack_seeds.csv', index=False)
        summary = attacks.groupby(['architecture', 'latent', 'attack_type'], sort=False, dropna=False).agg(
            support=('support', 'first'), recall_mean=('recall', 'mean'), recall_std=('recall', 'std')).reset_index()
        summary['selected'] = (summary['architecture'] == selected['architecture']) & (summary['latent'] == selected['latent'])
        summary.to_csv(self.out / 'development_attack_summary.csv', index=False)
        unique = [read_json(path) for path in (self.out / 'trials').glob('*/trial.json')]
        if any(t.get('baseline_run_id') != self.run_id or t.get('origin') != 'trained_in_baseline'
               for t in unique):
            raise RuntimeError('AE report contains a trial outside the current baseline.')
        result = dict(status='development_complete', baseline_run_id=self.run_id,
                      selected_architecture=selected['architecture'],
                      selected_latent=int(selected['latent']), selected_config=config, selected_metrics=selected,
                      report_csv=str(self.out / 'architecture_summary.csv'),
                      attack_recall_csv=str(self.out / 'development_attack_summary.csv'),
                      unique_trials=len(unique), newly_trained=len(unique),
                      historical_verified=0,
                      new_fit_seconds=sum(t['pilot_fit_seconds'] for t in unique),
                      selection='Development only; mean macro recall then mean F1 across 3 fixed seeds.',
                      calibration_accessed=False, test_accessed=False,
                      caution='Development search result, not an independent generalization estimate.')
        write_json(self.out / 'selection_development_locked.json', result)
        self._snapshot_protected()
        write_json(self.out / 'isolation_verification.json', dict(status='pass', baseline_run_id=self.run_id,
                                                                 cross_run_reuse=False, protected_files_unchanged=True,
                                                                 files=len(read_json(self.out / 'protected_files_before.json')),
                                                                 calibration_accessed=False, test_accessed=False))
        write_json(self.out / 'progress.json', dict(status='complete', stage='development_complete', updated=time.time(),
                                                   unique_trials=len(unique), selected_architecture=selected['architecture']))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir', type=Path,
                        help='Must be ae_architecture_pilot inside the active baseline run.')
    parser.add_argument('--stage', choices=['protocol', 'stage1', 'stage2', 'stage3', 'stage4', 'report', 'all'], default='all')
    args = parser.parse_args()
    experiment = ArchitectureExperiment(args.output_dir)
    experiment.protocol()
    if args.stage == 'protocol':
        print(json.dumps(experiment.protocol(), ensure_ascii=False, indent=2))
        return
    stages = ['stage1', 'stage2', 'stage3', 'stage4'] if args.stage == 'all' else [args.stage]
    for stage in stages:
        value = experiment.write_report() if stage == 'report' else getattr(experiment, 'run_' + stage)()
        print(value if isinstance(value, dict) else value.to_string(index=False), flush=True)


if __name__ == '__main__':
    main()

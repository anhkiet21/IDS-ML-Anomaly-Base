"""Recompute data provenance and all matched A/B evaluation checks."""
import argparse
import hashlib
import json
from itertools import product
from pathlib import Path

import joblib
import numpy as np
import pandas as pd

from ae_architecture_experiment import digest, read_json, write_json
from baseline_run import (assert_output_in_active_run, baseline_run_id,
                          frozen_preparation, initial_configs, verify_active_run)
from experiment_paths import resolve_preparation_path, trial_folder
import matched_ab_evaluation as matched
from matched_ab_evaluation import ROOT, SEEDS, case_name, trainer, validate_trial

OUT = REPORT = PILOT = None
BEHAVIOR_FEATURES = [
    'source_flows_per_minute', 'destination_flows_per_minute',
    'source_unique_destination_ports', 'source_unique_destination_hosts',
    'destination_unique_source_hosts', 'destination_unique_source_ports',
    'host_pair_flows_per_minute', 'source_service_flows_per_minute',
]


def configure_paths():
    global OUT, REPORT, PILOT
    run = matched.configure_paths()
    OUT, REPORT, PILOT = matched.OUT, matched.REPORT, matched.PILOT
    verify_active_run(ROOT)
    return run


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def check_hashes(folder, hashes):
    for name, expected in hashes.items():
        require(digest(folder / name) == expected, f'File hash mismatch: {folder / name}')
    return len(hashes)


def retained_behavior_features(manifest):
    """Validate actual survivors; correlation filtering can remove counters."""
    flow, combined = manifest['features_A'], manifest['features_B']
    require(bool(flow) and flow == combined[:len(flow)], 'A/B flow feature order differs')
    require(len(combined) == len(set(combined)), 'Duplicate feature names')
    require(not set(flow).intersection(BEHAVIOR_FEATURES), 'Behavioral counter included in A')
    retained = combined[len(flow):]
    require(retained == [name for name in BEHAVIOR_FEATURES if name in retained],
            'B has an unknown or reordered behavioral feature')
    return retained


def audit_data():
    configure_paths()
    frozen = frozen_preparation(ROOT)
    for folder in [REPORT, PILOT, OUT]:
        require(read_json(folder / 'frozen_preparation.json') == frozen, 'Frozen preparation mismatch')
    run = resolve_preparation_path(ROOT, frozen['run_root'])
    raw_check = read_json(run / 'pipeline_verification.json')
    require(raw_check.get('status') == 'passed' and raw_check.get('rebuilt_from_raw') is True
            and raw_check.get('raw_sources_unchanged') is True, 'Preparation was not rebuilt and verified from raw')
    raw_files = {file.name: digest(file) for file in (ROOT / 'data/raw').glob('*.csv')}
    require(bool(raw_files) and raw_files == raw_check['raw_file_hashes'], 'Raw CSV changed since preparation')
    if_folder = resolve_preparation_path(ROOT, frozen['if_data_path'])
    ae_folder = resolve_preparation_path(ROOT, frozen['ae_data_path'])
    manifests = {kind: read_json(folder / 'manifest.json')
                 for kind, folder in [('if', if_folder), ('ae', ae_folder)]}
    retained_behavior = retained_behavior_features(manifests['if'])
    verified_hashes = len(raw_files)
    for kind, folder in [('if', if_folder), ('ae', ae_folder)]:
        m = manifests[kind]
        require(digest(folder / 'manifest.json') == frozen[f'{kind}_manifest_sha256'], 'Frozen manifest mismatch')
        require(m['preparation_id'] == frozen[f'{kind}_preparation_id'], 'Frozen preparation ID mismatch')
        require(m['scaling_applied'] == (kind == 'ae'), 'Wrong preprocessing for model family')
        verified_hashes += check_hashes(folder, m['file_hashes'])
        source = resolve_preparation_path(ROOT, m['source_dataset'])
        verified_hashes += check_hashes(source, m['source_file_hashes'])
        require(retained_behavior_features(m) == retained_behavior, 'IF/AE behavioral features differ')
        require(not ({'Label', 'Is_Attack', 'Row_ID', 'Split', 'Timestamp', 'Source IP', 'Destination IP'}
                     & set(m['features_B'])), 'Target/metadata included as model feature')
    require(manifests['ae']['parent_preparation_id'] == manifests['if']['preparation_id'], 'AE has different IF parent')
    full_folder = resolve_preparation_path(ROOT, manifests['if']['source_dataset'])
    full_manifest = read_json(full_folder / 'manifest.json')
    require(full_manifest['behavior_features'] == BEHAVIOR_FEATURES and
            full_manifest['features_B'] == full_manifest['features_A'] + BEHAVIOR_FEATURES,
            'The source export does not contain the eight defined counters')
    for variant in ['A', 'B']:
        require(manifests['if'][f'source_features_{variant}'] == full_manifest[f'features_{variant}'],
                'Feature-selection source schema mismatch')
        selection = read_json(if_folder / f'selection_{variant}.json')
        selected = [full_manifest[f'features_{variant}'][index] for index in selection['selected_indices']]
        require(selected == selection['selected_features'] == manifests['if'][f'features_{variant}'],
                'Selected features do not match source-column indices')
    selected_behavior = read_json(if_folder / 'selection_B.json')
    require(selected_behavior['behavior_features_retained'] == retained_behavior and
            selected_behavior['behavior_features_dropped'] == [name for name in BEHAVIOR_FEATURES
                                                               if name not in retained_behavior],
            'Behavioral survivors differ from the correlation-selection record')
    for relative, expected in full_manifest['source_snapshot'].items():
        source_file = resolve_preparation_path(ROOT, relative)
        require(source_file.is_relative_to(run) and digest(source_file) == expected,
                'Fresh cleaning/context source changed: ' + relative)
        verified_hashes += 1
    context_schema = read_json(run / 'cleaned_source/context_schema.json')
    require(context_schema['features'] == BEHAVIOR_FEATURES and context_schema['uses_labels'] is False and
            context_schema['uses_ip_identity_as_model_input'] is False,
            'Behavioral context uses an invalid schema or target information')
    features = {variant: len(manifests['if'][f'features_{variant}']) for variant in ['A', 'B']}
    for variant in ['A', 'B']:
        require(manifests['ae'][f'features_{variant}'] == manifests['if'][f'features_{variant}'],
                'IF/AE feature order differs')
    ids = np.load(if_folder / 'row_ids.npy')
    y = np.load(if_folder / 'is_attack.npy')
    labels = np.load(if_folder / 'label_codes.npy')
    assignment = np.load(if_folder / 'assignment.npy')
    require(len(np.unique(ids)) == len(ids), 'Duplicate Row_ID')
    require(np.array_equal(y, (labels != 0).astype(y.dtype)), 'Binary labels disagree with attack labels')
    for name in ['row_ids.npy', 'is_attack.npy', 'label_codes.npy', 'assignment.npy', 'split_positions.npz']:
        require(digest(if_folder / name) == digest(ae_folder / name), 'IF/AE rows or splits differ: ' + name)
    with np.load(if_folder / 'split_positions.npz') as saved:
        splits = {key: saved[key] for key in saved.files}
    split_counts = {}
    for code, name in enumerate(['train', 'development', 'calibration', 'test']):
        all_idx = splits[name + '_all']
        np.testing.assert_array_equal(all_idx, np.flatnonzero(assignment == code))
        np.testing.assert_array_equal(splits[name + '_benign'], all_idx[y[all_idx] == 0])
        require(len(all_idx) > 0 and len(splits[name + '_benign']) > 0, 'Empty partition: ' + name)
        split_counts[name] = dict(rows=len(all_idx), benign=int(np.sum(y[all_idx] == 0)),
                                 attack=int(np.sum(y[all_idx] == 1)))
    require(sum(item['rows'] for item in split_counts.values()) == len(ids), 'Split does not cover all rows')
    train_ids = ids[splits['train_benign']]
    train_hash = hashlib.sha256(np.ascontiguousarray(train_ids).tobytes()).hexdigest()
    require(train_hash == manifests['if']['feature_selection_fit_row_ids_sha256'] ==
            manifests['ae']['fit_row_ids_sha256'], 'Preprocessing fit rows mismatch')
    for variant in ['A', 'B']:
        selection = read_json(if_folder / f'selection_{variant}.json')
        require(selection['fit_partition'] == 'train_benign' and selection['fit_row_ids_sha256'] == train_hash,
                'Feature selection used wrong fit partition')
        preprocessor = joblib.load(ae_folder / f'preprocessing_{variant}.joblib')
        require(preprocessor['fit_partition'] == 'train_benign' and
                preprocessor['fit_row_ids_sha256'] == train_hash and preprocessor['fit_rows'] == len(train_ids),
                'AE scaler used wrong fit partition')
        raw = np.load(if_folder / f'X_{variant}.npy', mmap_mode='r')
        transformed = np.load(ae_folder / f'X_{variant}.npy', mmap_mode='r')
        require(raw.shape == transformed.shape == (len(ids), len(manifests['if'][f'features_{variant}'])),
                'Matrix shape mismatch')
        for start in range(0, len(ids), 50000):
            values = np.array(raw[start:start + 50000], dtype=np.float32, copy=True)
            require(np.isfinite(values).all(), 'Nonfinite IF input')
            negative = values < 0
            np.abs(values, out=values)
            np.log1p(values, out=values)
            values[negative] *= -1
            expected = preprocessor['scaler'].transform(values)
            np.testing.assert_allclose(transformed[start:start + 50000], expected, rtol=1e-6, atol=1e-6)
        print('AUDIT transformed matrix', variant, raw.shape, flush=True)
    for kind, folder in [('if', if_folder), ('ae', ae_folder)]:
        a, b = (np.load(folder / f'X_{variant}.npy', mmap_mode='r') for variant in ['A', 'B'])
        for start in range(0, len(ids), 50000):
            np.testing.assert_array_equal(a[start:start + 50000], b[start:start + 50000, :features['A']])
    with np.load(run / 'cleaned_source/metadata.npz') as meta:
        minutes = meta['minute'][ids]
        np.testing.assert_array_equal(meta['label'][ids], labels)
    unique_minutes, first = np.unique(minutes, return_index=True)
    sort_idx = np.argsort(minutes, kind='stable')
    sorted_minutes, sorted_split = minutes[sort_idx], assignment[sort_idx]
    require(not np.any((sorted_minutes[1:] == sorted_minutes[:-1]) &
                       (sorted_split[1:] != sorted_split[:-1])), 'A completed minute crosses partitions')
    report = dict(status='passed', baseline_run_id=baseline_run_id(ROOT),
                  active_run=run.relative_to(ROOT).as_posix(), rebuilt_from_raw=True,
                  active_preparation_matches=True, historical_artifacts_reused=False,
                  rows=len(ids), features=features, splits=split_counts,
                  behavior_features_before_filter=BEHAVIOR_FEATURES,
                  behavior_features_retained=retained_behavior,
                  raw_files_verified=len(raw_files), provenance_hashes_verified=verified_hashes,
                  common_A_B_columns_identical=True, if_ae_rows_labels_splits_identical=True,
                  all_ae_transformed_values_verified=True, preprocessing_fit_partition='train_benign',
                  preprocessing_fit_rows=len(train_ids), fit_row_ids_sha256=train_hash,
                  completed_minutes=len(unique_minutes), complete_minutes_disjoint_between_partitions=True,
                  context_scope='Counters use complete minutes; delay until minute closure, not causal per-flow online detection.')
    write_json(OUT / 'data_audit.json', report)
    print('DATA AUDIT PASSED; fresh baseline:', report['baseline_run_id'], flush=True)
    return report


def audit_selection():
    """Check every grid/stage row against its trial and re-rank Development."""
    configure_paths()
    from ae_architecture_experiment import canonical, parameter_count, candidate_rank, architecture_name
    if_grid = pd.read_csv(REPORT / 'if_grid.csv', float_precision='round_trip')
    fields = ['n_estimators', 'max_samples', 'max_features']
    require(len(if_grid) == 36 and not if_grid.duplicated(fields).any(), 'IF grid incomplete')
    require(set(map(tuple, if_grid[fields].to_numpy())) == set(product(
        [100, 300, 500], [256, 2048, 8192, 16384], [.5, .75, 1.])), 'Wrong IF Cartesian grid')
    if_module = trainer(REPORT)
    if_trials = []
    stage_tables = [pd.read_csv(PILOT / name, float_precision='round_trip') for name in
                    ['stage1_lr_bs.csv', 'stage2_architectures.csv', 'stage3_retuning.csv', 'stage4_seed_confirmation.csv']]
    require([len(frame) for frame in stage_tables] == [9, 15, 27, 9], 'AE stage rows incomplete')
    checked_ae = {}
    n_features_b = len(trainer(PILOT).data('AE', 'B')['features'])
    for source, module, frame, family in [(REPORT, if_module, if_grid, 'IF')] + [
            (PILOT, trainer(PILOT), frame, 'AE') for frame in stage_tables]:
        data = module.data(family, 'B')
        for row in frame.itertuples():
            trial = read_json(trial_folder(source, row.key) / 'trial.json')
            require(trial['protocol'] == digest(source / 'protocol.json'), 'Trial uses another Development protocol')
            require(trial['preparation_id'] == data['manifest']['preparation_id'], 'Trial preparation mismatch')
            require(trial.get('baseline_run_id') == baseline_run_id(ROOT), 'Trial belongs to another baseline run')
            require(trial.get('origin') == 'trained_in_baseline', 'Development checkpoint was not trained in this baseline')
            require(trial['features'] == data['features'] and trial['variant'] == 'B', 'Trial feature mismatch')
            if family == 'IF':
                require(all(trial['config'][field] == getattr(row, field) for field in fields), 'IF row config mismatch')
                if_trials.append(trial)
            else:
                from ae_architecture_experiment import architecture_config
                require(trial['config']['hidden_dims'] == architecture_config(row.architecture, row.latent)['hidden_dims'],
                        'AE architecture label mismatch')
                require(trial['config']['learning_rate'] == row.learning_rate and
                        trial['config']['batch_size'] == row.batch_size and trial['config']['seed'] == row.seed,
                        'AE stage config mismatch')
            for metric in ['macro_attack_recall', 'f1', 'recall', 'precision', 'fpr']:
                require(abs(trial['development'][metric] - getattr(row, metric)) < 1e-12, 'Stage/trial metric mismatch')
            if family == 'AE' and row.key in checked_ae:
                continue
            with np.load(trial_folder(source, row.key) / 'development_scores.npz') as scores:
                np.testing.assert_array_equal(scores['row_position'], data['dev'])
                y = data['y'][data['dev']]
                threshold = float(np.quantile(scores['score'][y == 0], .99, method='higher'))
                metrics, _, _ = module.metrics(y, scores['score'], threshold, data['labels'][data['dev']],
                                                data['manifest']['original_labels'])
            require(threshold == trial['proxy_threshold'], 'Wrong Development proxy threshold')
            for metric in ['macro_attack_recall', 'f1', 'recall', 'precision', 'fpr']:
                require(abs(metrics[metric] - trial['development'][metric]) < 1e-12, 'Development scores/metric mismatch')
            if family == 'AE':
                checked_ae[row.key] = trial
    require(min(if_trials, key=if_module.selection_rank)['key'] == read_json(REPORT / 'if_selection.json')['key'],
            'IF selection is not highest-ranked Development config')
    first, second, third, confirmation = stage_tables
    require(set(zip(first.learning_rate, first.batch_size)) == set(product([.0003, .001, .003], [256, 512, 4096])),
            'AE LR/BS grid incomplete')
    anchor = min([checked_ae[key] for key in first.key], key=candidate_rank)['config']
    require(second.learning_rate.eq(anchor['learning_rate']).all() and second.batch_size.eq(anchor['batch_size']).all(),
            'AE architecture screening does not use stage-1 LR/BS')
    require(set(zip(second.architecture, second.latent)) == set(product(
        ['minimal', 'compact', 'wide_shallow', 'base', 'wide_deep'], [4, 8, 16])), 'AE architecture grid incomplete')
    shortlist = sorted([checked_ae[key] for key in second.key], key=candidate_rank)[:3]
    require(set(zip(third.architecture, third.latent)) == {architecture_name(trial['config']) for trial in shortlist},
            'AE retuning shortlist does not match stage-2 ranking')
    for (architecture, latent), group in third.groupby(['architecture', 'latent']):
        require(set(zip(group.learning_rate, group.batch_size)) == set(product([.0003, .001, .003], [256, 512, 4096])),
                'AE retuning grid incomplete')
        winner = min([checked_ae[key] for key in group.key], key=candidate_rank)['config']
        confirmed = confirmation[confirmation.architecture.eq(architecture) & confirmation.latent.eq(latent)]
        require(len(confirmed) == 3 and confirmed.learning_rate.eq(winner['learning_rate']).all()
                and confirmed.batch_size.eq(winner['batch_size']).all(), 'AE confirmation uses wrong retuned config')
    groups = confirmation.groupby(['architecture', 'latent', 'learning_rate', 'batch_size'])
    ranked = []
    for _, group in groups:
        require(sorted(group.seed.tolist()) == SEEDS, 'AE confirmation does not cover all seeds')
        base = dict(checked_ae[group.iloc[0].key]['config'], seed=42)
        ranked.append(((-group.macro_attack_recall.mean(), -group.f1.mean(),
                        parameter_count(n_features_b, base), canonical(base)), base))
    require(min(ranked, key=lambda item: item[0])[1] == read_json(PILOT / 'selection_development_locked.json')['selected_config'],
            'AE selection does not match three-seed Development ranking')
    result = dict(status='passed', baseline_run_id=baseline_run_id(ROOT),
                  if_grid_rows=36, ae_stage_rows=[9, 15, 27, 9],
                  unique_ae_trials=len(checked_ae), all_development_metrics_recomputed=True,
                  if_winner_recomputed=True, ae_three_seed_winner_recomputed=True)
    write_json(OUT / 'selection_audit.json', result)
    print('SELECTION AUDIT PASSED', result, flush=True)
    return result


def audit_results(data_report=None):
    configure_paths()
    selection_report = audit_selection()
    table = pd.read_csv(OUT / 'comparison_results.csv', float_precision='round_trip')
    per_attack = pd.read_csv(OUT / 'comparison_by_attack.csv', float_precision='round_trip')
    lock = read_json(OUT / 'checkpoints_locked.json')
    lock_hash = digest(OUT / 'checkpoints_locked.json')
    protocol = read_json(OUT / 'protocol.json')
    run_id = baseline_run_id(ROOT)
    require(lock.get('baseline_run_id') == protocol.get('baseline_run_id') == run_id,
            'Evaluation belongs to another baseline run')
    require(lock['protocol_sha256'] == digest(OUT / 'protocol.json'), 'Evaluation protocol changed')
    defaults = initial_configs()
    require(all(protocol['configs'][family]['initial'] == defaults[family] for family in ['IF', 'AE']),
            'Initial configurations differ from the source defaults')
    expected = {(f, v, c, s) for f in ['IF', 'AE'] for v in ['A', 'B'] for c in ['initial', 'selected']
                for s in ([42] if c == 'initial' else SEEDS)}
    identity_fields = ['family', 'variant', 'condition', 'seed']
    require(len(table) == 16 and set(map(tuple, table[identity_fields].to_numpy())) == expected,
            'Expected 16 matched cases')
    require(not table.duplicated(identity_fields).any(), 'Duplicate comparison cases')
    require(table.baseline_run_id.eq(run_id).all(), 'Exported result belongs to another baseline run')
    frozen = frozen_preparation(ROOT)
    manifest = read_json(resolve_preparation_path(ROOT, frozen['if_data_path']) / 'manifest.json')
    feature_counts = {variant: len(manifest[f'features_{variant}']) for variant in ['A', 'B']}
    for (family, condition, seed), group in table.groupby(['family', 'condition', 'seed']):
        require(len(group) == 2 and group.config.nunique() == 1, 'A/B hyperparameters differ')
        require(all(row.n_features == feature_counts[row.variant] for row in group.itertuples()),
                'Wrong A/B input feature count')
        config = dict(protocol['configs'][family][condition], **{'random_state' if family == 'IF' else 'seed': int(seed)})
        require(all(json.loads(value) == config for value in group.config), 'Exported config differs from lock')
    module = trainer(OUT)
    data = module.data('IF', 'B', final=True)
    test, cal = data['test'], data['calibration']
    metric_names = ['precision', 'recall', 'f1', 'fpr', 'macro_attack_recall', 'roc_auc', 'average_precision']
    output_hashes = {}
    checkpoint_modules = {source: trainer(source) for source in [OUT, REPORT, PILOT]}
    for row in table.itertuples():
        folder = OUT / 'evaluation' / case_name(row.family, row.variant, row.condition, row.seed)
        require(row.evaluation_lock_sha256 == lock_hash, 'Result is from another evaluation lock')
        locked = [item for item in lock['checkpoints'] if all(item[field] == getattr(row, field) for field in identity_fields)]
        require(len(locked) == 1 and locked[0]['key'] == row.key, 'Result checkpoint key mismatch')
        require(locked[0].get('baseline_run_id') == run_id and locked[0]['config'] == json.loads(row.config),
                'Result checkpoint configuration or baseline differs from its lock')
        source = assert_output_in_active_run(ROOT / row.source, ROOT)
        expected_source = ((REPORT if row.family == 'IF' else PILOT)
                           if row.condition == 'selected' and row.variant == 'B' else OUT)
        require(source == expected_source and row.source == locked[0]['source'], 'Unexpected checkpoint source')
        checkpoint_module = checkpoint_modules[source]
        trial = read_json(trial_folder(source, row.key) / 'trial.json')
        model_file = validate_trial(trial, json.loads(row.config), row.family, row.variant, checkpoint_module)
        require(digest(model_file) == row.checkpoint_sha256 == locked[0]['checkpoint_sha256'], 'Model checkpoint changed')
        own_data = checkpoint_module.data(row.family, row.variant, final=True)
        model = checkpoint_module.load_model(trial)
        with np.load(folder / 'calibration_scores.npz') as saved:
            np.testing.assert_array_equal(saved['row_position'], cal)
            np.testing.assert_array_equal(saved['row_id'], data['row_ids'][cal])
            require(np.isfinite(saved['score']).all(), 'Nonfinite Calibration score')
            np.testing.assert_allclose(saved['score'], checkpoint_module.score(model, own_data, cal), rtol=0, atol=1e-12)
            require(float(np.quantile(saved['score'], .99, method='higher')) == row.threshold, 'Wrong calibrated threshold')
            require(abs(np.mean(saved['score'] > row.threshold) - row.calibration_fpr) < 1e-12, 'Wrong calibration FPR')
            require(row.calibration_fpr <= .01 + 1e-12, 'Calibration exceeds target FPR')
        with np.load(folder / 'test_predictions.npz') as saved:
            np.testing.assert_array_equal(saved['row_position'], test)
            np.testing.assert_array_equal(saved['row_id'], data['row_ids'][test])
            np.testing.assert_array_equal(saved['is_attack'], data['y'][test])
            np.testing.assert_array_equal(saved['label_code'], data['labels'][test])
            require(np.isfinite(saved['score']).all(), 'Nonfinite Test score')
            np.testing.assert_allclose(saved['score'], checkpoint_module.score(model, own_data, test), rtol=0, atol=1e-12)
            metrics, attacks, predicted = module.metrics(saved['is_attack'], saved['score'], row.threshold,
                                                        saved['label_code'], data['manifest']['original_labels'])
            np.testing.assert_array_equal(predicted, saved['predicted_attack'])
        del model, own_data
        for field in metric_names + ['tp', 'fp', 'fn', 'tn']:
            require(abs(metrics[field] - getattr(row, field)) < 1e-12, f'Metric mismatch: {row.key} {field}')
        exported = per_attack[np.logical_and.reduce([per_attack[field].eq(getattr(row, field)) for field in identity_fields])]
        require(len(exported) == len(attacks) and not exported.attack_type.duplicated().any(), 'Missing per-attack rows')
        for item in attacks:
            observed = exported[exported.attack_type.eq(item['attack_type'])].iloc[0]
            for field in ['support', 'detected', 'missed', 'recall']:
                require((item[field] is None and pd.isna(observed[field])) or
                        (item[field] is not None and abs(observed[field] - item[field]) < 1e-12),
                        'Per-attack metric mismatch')
        require(sum(item['support'] for item in attacks) == row.tp + row.fn, 'Attack support mismatch')
        for file in folder.iterdir():
            if file.is_file():
                output_hashes[file.relative_to(OUT).as_posix()] = digest(file)
    for name in ['comparison_results.csv', 'comparison_by_attack.csv', 'test_by_seed.csv', 'test_by_attack_and_seed.csv']:
        output_hashes[name] = digest(OUT / name)
    selected = table[table.condition.eq('selected')].reset_index(drop=True)
    pd.testing.assert_frame_equal(selected, pd.read_csv(OUT / 'test_by_seed.csv', float_precision='round_trip'), check_dtype=False)
    verify_active_run(ROOT)
    report = dict(status='passed', baseline_run_id=run_id, fresh_baseline=True,
                  historical_artifacts_reused=False, initial_configs_from_source=True,
                  checkpoints_current_run_only=True, cases=16, primary_seed42_cases=8, adjusted_cases=12,
                  new_A_fits=6, fresh_initial_fits=4, selected_B_development_checkpoints=6,
                  same_hyperparameters_A_B=True, same_test_rows_labels_order=True,
                  all_thresholds_recomputed_from_calibration=True,
                  all_metrics_recomputed_from_predictions=True, all_per_attack_metrics_recomputed=True,
                  checkpoints_verified=True, all_scores_recomputed_from_current_checkpoints=True,
                  evaluator_sha256=digest(ROOT / 'scripts/matched_ab_evaluation.py'),
                  auditor_sha256=digest(Path(__file__)),
                  protocol_sha256=digest(OUT / 'protocol.json'), checkpoint_lock_sha256=lock_hash,
                  data=data_report or read_json(OUT / 'data_audit.json'),
                  selection=selection_report,
                  limitations=['Configurations selected on B Development and transferred to A; no independent A optimization.',
                               'Rebuilding from raw does not make a previously inspected public dataset an untouched holdout.',
                               'Development reused adaptively; three seeds measure training variability, not new-data uncertainty.',
                               'Minute counters require completed-minute observations.'])
    write_json(OUT / 'evaluation_files.json', dict(checkpoint_lock_sha256=lock_hash, files=output_hashes))
    write_json(OUT / 'audit.json', report)
    write_json(OUT / 'progress.json', dict(stage='complete', cases=16, audit_status='passed'))
    print('RESULT AUDIT PASSED', {key: report[key] for key in ['baseline_run_id', 'cases', 'fresh_initial_fits']}, flush=True)
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-only', action='store_true')
    parser.add_argument('--results-only', action='store_true')
    args = parser.parse_args()
    data_report = None if args.results_only else audit_data()
    if not args.data_only:
        audit_results(data_report)

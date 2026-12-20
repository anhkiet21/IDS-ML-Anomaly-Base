"""Readable artifact locations without changing registered experiment identities."""
import json
from pathlib import Path
import re




def _word(value):
    if isinstance(value, (list, tuple)):
        return '-'.join(_word(item) for item in value)
    if isinstance(value, bool):
        return str(value).lower()
    return re.sub(r'[^a-zA-Z0-9-]+', 'p', str(value)).strip('p') or 'none'


def readable_trial_name(family, variant, config):
    """Name the varying model parameters; full configuration stays in trial.json."""
    if family == 'IF':
        fields = [('n_estimators', 'trees'), ('max_samples', 'samples'),
                  ('max_features', 'features'), ('random_state', 'seed')]
        defaults = dict(contamination='auto', bootstrap=False, n_jobs=4)
    elif family == 'AE':
        fields = [('hidden_dims', 'latent'), ('batch_size', 'batch'),
                  ('learning_rate', 'lr'), ('max_epochs', 'epochs'), ('seed', 'seed')]
        defaults = dict(patience=5, min_delta=0.0001, weight_decay=1e-5,
                        loss='mse', cpu_threads=4)
    else:
        raise ValueError('Unknown model family: ' + str(family))
    if variant not in {'A', 'B'}:
        raise ValueError('Unknown feature variant: ' + str(variant))
    parts = [family.lower(), variant.lower()]
    consumed = set()
    for key, label in fields:
        if key in config:
            value = config[key]
            if key == 'hidden_dims':
                if len(value) == 5 and value[:2] == [64, 32] and value[3:] == [32, 64]:
                    value = value[2]
                else:
                    label = 'layers'
            parts.append(label + _word(value))
            consumed.add(key)
    for key in sorted(set(config) - consumed):
        if key not in defaults or config[key] != defaults[key]:
            parts.append(_word(key) + '-' + _word(config[key]))
    return '_'.join(parts)


def _write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def trial_folder(out, key, identity=None):
    """Resolve an immutable trial key through the readable folder index."""
    out = Path(out)
    index = out / 'trial_folders.json'
    mapping = json.loads(index.read_text(encoding='utf-8')) if index.exists() else {}
    if key not in mapping:
        if identity is None:
            raise KeyError(f'Trial {key} is missing from {index}')
        name = readable_trial_name(identity['family'], identity['variant'], identity['config'])
        candidate = name
        number = 2
        while candidate in mapping.values():
            candidate = f'{name}_run-{number:02d}'
            number += 1
        mapping[key] = candidate
        out.mkdir(parents=True, exist_ok=True)
        _write_json(index, mapping)
    name = mapping[key]
    if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', name):
        raise ValueError('Trial folder must be one readable directory name.')
    return out / 'trials' / name


def resolve_preparation_path(root, recorded_path):
    """Resolve only paths inside the active baseline's new raw preparation."""
    from baseline_run import frozen_preparation
    root = Path(root).resolve()
    preparation = (root / frozen_preparation(root)['run_root']).resolve()
    result = (root / recorded_path).resolve()
    if not result.is_relative_to(preparation):
        raise ValueError('Refusing prepared data from outside the active fresh baseline.')
    return result

"""Readable artifact locations without changing registered experiment identities."""
import ast
import hashlib
import json
from pathlib import Path
import re


CONTRACT = Path(__file__).with_name('experiment_layout_contract.json')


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


class _LayoutOnly(ast.NodeTransformer):
    """Undo only the permitted storage changes before comparing whole modules."""
    helper_names = {'registered_implementation_sha256', 'trial_folder', 'resolve_preparation_path'}

    def visit_Module(self, node):
        node.body = [item for item in node.body if not (
            isinstance(item, ast.ImportFrom) and item.module == 'experiment_paths'
            and all(alias.name in self.helper_names and alias.asname is None for alias in item.names))]
        return self.generic_visit(node)

    def visit_Assign(self, node):
        node = self.generic_visit(node)
        if (len(node.targets) == 1 and isinstance(node.targets[0], ast.Name)
                and node.targets[0].id == 'OUT' and isinstance(node.value, ast.BinOp)
                and isinstance(node.value.left, ast.Name) and node.value.left.id == 'ROOT'
                and isinstance(node.value.op, ast.Div) and isinstance(node.value.right, ast.Constant)
                and node.value.right.value == 'outputs/experiments'):
            node.value.right.value = 'outputs/controlled_20261108'
        return node

    def visit_Call(self, node):
        node = self.generic_visit(node)
        if not isinstance(node.func, ast.Name) or node.keywords:
            return node
        if node.func.id == 'registered_implementation_sha256':
            node.func.id = 'digest'
        elif (node.func.id == 'trial_folder' and len(node.args) in {2, 3}
                and isinstance(node.args[0], ast.Name) and node.args[0].id == 'OUT'
                and (len(node.args) == 2 or isinstance(node.args[2], ast.Name)
                     and node.args[2].id == 'identity')):
            return ast.BinOp(left=ast.BinOp(left=node.args[0], op=ast.Div(),
                             right=ast.Constant(value='trials')), op=ast.Div(), right=node.args[1])
        elif (node.func.id == 'resolve_preparation_path' and len(node.args) == 2
                and isinstance(node.args[0], ast.Name) and node.args[0].id == 'ROOT'):
            return ast.BinOp(left=node.args[0], op=ast.Div(), right=node.args[1])
        return node


def normalized_algorithm_sha256(source):
    tree = _LayoutOnly().visit(ast.parse(source))
    canonical = ast.dump(tree, annotate_fields=True, include_attributes=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def registered_implementation_sha256(path):
    """Register the current implementation; never impersonate old source hashes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

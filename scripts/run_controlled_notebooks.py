"""Execute notebooks in pipeline order, saving outputs and live progress."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import time
import traceback

import nbformat
from notebook_kernel import LocalNotebookClient
from baseline_run import (RUN_ENV, active_run_root, baseline_run_id, begin_baseline,
                          set_run_status, verify_active_run)

ROOT = Path(__file__).resolve().parents[1]
OUT = None
NOTEBOOKS = {
    'prepare': '01_data_preparation.ipynb',
    'development_if': '02a_if_model_development.ipynb',
    'development_ae': '02b_ae_architecture_search.ipynb',
    'final': '03_test_evaluation.ipynb',
    'analysis': '04_result_analysis.ipynb',
}


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


class ProgressNotebookClient(LocalNotebookClient):
    def process_message(self, msg, cell, cell_index):
        if msg['msg_type'] == 'stream':
            print(msg['content']['text'], end='', flush=True)
        return super().process_message(msg, cell, cell_index)


def execute(path):
    notebook = nbformat.read(path, as_version=4)
    for cell in notebook.cells:
        if cell.cell_type == 'code':
            cell.outputs = []
            cell.execution_count = None
            cell.metadata.pop('execution', None)
    started = time.perf_counter()
    print('EXECUTING', path.name, flush=True)

    def save_progress(cell=None, cell_index=None, **kwargs):
        nbformat.write(notebook, path)
        write_json(OUT / 'notebook_progress.json', {
            'notebook': path.name, 'last_cell': cell_index,
            'updated': time.time(), 'status': 'running',
        })
        print('CELL COMPLETE', path.name, cell_index, flush=True)

    def start_cell(cell=None, cell_index=None, **kwargs):
        if cell.cell_type == 'code':
            print('CELL START', path.name, cell_index,
                  cell.metadata.get('stage', ''), flush=True)

    client = ProgressNotebookClient(
        notebook, timeout=None, kernel_name='ids-7-1-ml',
        resources={'metadata': {'path': str(ROOT / 'notebooks')}},
        on_cell_start=start_cell, on_cell_executed=save_progress,
    )
    try:
        client.execute()
        code_cells = [c for c in notebook.cells if c.cell_type == 'code']
        assert all(c.execution_count is not None for c in code_cells)
        assert not any(o.output_type == 'error' for c in code_cells for o in c.outputs)
        nbformat.validate(notebook)
    finally:
        nbformat.write(notebook, path)
    result = {
        'notebook': path.name, 'status': 'complete',
        'code_cells_executed': len(code_cells),
        'elapsed_seconds': time.perf_counter() - started,
    }
    write_json(OUT / 'notebook_progress.json', dict(result, updated=time.time()))
    print('NOTEBOOK COMPLETE', path.name, flush=True)
    return result


def main():
    global OUT
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('stage', choices=[*NOTEBOOKS, 'development', 'all'])
    args = parser.parse_args()
    if args.stage == 'all':
        stages = list(NOTEBOOKS)
    elif args.stage == 'development':
        stages = ['development_if', 'development_ae']
    else:
        stages = [args.stage]
    if stages[0] == 'prepare':
        context = begin_baseline(ROOT)
        os.environ[RUN_ENV] = context['baseline_run_id']
        OUT = active_run_root(ROOT, require_prepared=False)
        print('NEW BASELINE', context['baseline_run_id'], OUT, flush=True)
    else:
        verify_active_run(ROOT)
        os.environ[RUN_ENV] = baseline_run_id(ROOT)
        OUT = active_run_root(ROOT)
    report = {
        'status': 'running', 'requested_stage': args.stage,
        'baseline_run_id': baseline_run_id(ROOT), 'historical_artifacts_reused': False,
        'started_utc': datetime.now(timezone.utc).isoformat(), 'notebooks': [],
    }
    report_path = OUT / 'notebook_run.json'
    write_json(report_path, report)
    try:
        for stage in stages:
            name = NOTEBOOKS[stage]
            report['active_notebook'] = name
            write_json(report_path, report)
            report['notebooks'].append(execute(ROOT / 'notebooks' / name))
            if stage == 'prepare':
                verify_active_run(ROOT)
                print('Fresh raw preparation bound to this baseline only.', flush=True)
            else:
                verify_active_run(ROOT)
            write_json(report_path, report)
        report['status'] = 'complete'
        set_run_status('complete' if stages[-1] == 'analysis' else stages[-1] + '_complete', ROOT)
    except BaseException:
        report['status'] = 'failed'
        report['error'] = traceback.format_exc()
        set_run_status('failed', ROOT, failed_notebook=report.get('active_notebook'))
        raise
    finally:
        report['finished_utc'] = datetime.now(timezone.utc).isoformat()
        write_json(report_path, report)


if __name__ == '__main__':
    main()

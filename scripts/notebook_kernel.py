"""Run notebook kernels with this process's Python, independent of installed specs."""
import sys

from jupyter_client import AsyncKernelManager
from jupyter_client.kernelspec import KernelSpec, KernelSpecManager
from nbclient import NotebookClient


class _LocalKernelSpecManager(KernelSpecManager):
    def get_kernel_spec(self, kernel_name):
        """Provide an in-memory local spec without reading a stale registration."""
        return KernelSpec(
            argv=[sys.executable, '-Xfrozen_modules=off', '-m', 'ipykernel_launcher',
                  '-f', '{connection_file}'],
            display_name='Python (IDS 7.1 ML)',
            language='python',
            env={},
            metadata={'kernel_provisioner': {'provisioner_name': 'local-provisioner'}},
        )


def local_kernel_manager(config=None):
    """Create a manager that uses the runner's exact executable and environment."""
    return AsyncKernelManager(
        kernel_name='ids-7-1-ml',
        kernel_spec_manager=_LocalKernelSpecManager(config=config),
        config=config,
    )


class LocalNotebookClient(NotebookClient):
    def create_kernel_manager(self):
        # Let NotebookClient create and own the manager so its normal success/error
        # cleanup also shuts down the process and closes its channels.
        self.km = local_kernel_manager(config=self.config)
        return self.km

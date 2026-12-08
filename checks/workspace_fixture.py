"""Copy source and activate bundled services only inside temporary test workspaces."""
from pathlib import Path
import shutil
import subprocess


def copy_workspace(repo, root, *, activate=True):
    names = subprocess.check_output(
        ['git', 'ls-files', '--cached', '--others', '--exclude-standard', '-z'], cwd=repo,
    ).decode().split('\0')
    for name in filter(None, names):
        source = repo / name
        if source.is_file():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            relative = Path(name)
            if activate and relative.parts[0] == 'builtin':
                target = root / 'services' / relative.relative_to('builtin')
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)

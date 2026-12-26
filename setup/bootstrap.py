"""Embedded by build_installers.py; materialize setup before invoking it."""
import base64
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zlib

BUNDLE = ''  # Replaced only in generated standalone installers.


def install(root, bundle):
    root = Path(root).resolve()
    pending = []
    for name, entry in bundle['files'].items():
        path = root / name
        if not path.is_relative_to(root) or any(parent.is_symlink() for parent in (path, *path.parents)):
            raise ValueError(f'Unsafe setup destination: {name}')
        content = entry['content'].encode('utf-8')
        if path.exists():
            existing = path.read_bytes()
            if existing == content:
                continue
            if hashlib.sha256(existing).hexdigest() != entry['previous_sha256']:
                tracked = subprocess.run(['git', 'show', f'HEAD:{name}'], cwd=root, capture_output=True)
                if tracked.returncode or tracked.stdout.replace(b'\r\n', b'\n') != existing.replace(b'\r\n', b'\n'):
                    raise ValueError(f'Setup will not overwrite local changes in {name}.')
                # A saved standalone installer can predate the checkout it
                # just cloned. Keep the clean tracked helper if its bundled
                # replacement already occurs in this checkout's history.
                blob = subprocess.run(['git', 'hash-object', '--stdin'], input=content,
                                      cwd=root, capture_output=True, check=True).stdout.decode('ascii').strip()
                history = subprocess.run(['git', 'log', '-1', '--format=%H',
                                          f'--find-object={blob}', 'HEAD', '--', name],
                                         cwd=root, capture_output=True, check=True)
                if tracked.stdout != content and history.stdout.strip():
                    continue
        pending.append((path, content))
    # Older upstream checkouts do not yet have first-account admission. Carry
    # that reviewed patch with the installer, and refuse incompatible sources.
    patch = bundle['start_code_patch'].encode('utf-8')
    command = ['git', '-c', 'apply.whitespace=nowarn', 'apply']
    reverse = subprocess.run([*command, '--reverse', '--check'], input=patch, cwd=root, capture_output=True)
    if reverse.returncode:
        check = subprocess.run([*command, '--check'], input=patch, cwd=root, capture_output=True)
        if check.returncode:
            legacy = bundle.get('upgrade_patch', '')
            windows = bundle.get('windows_patch', '')
            signup = bundle.get('redirect_patch', '')
            for candidate in (signup, windows + signup, legacy + windows + signup, legacy + signup, windows, legacy + windows, legacy):
                upgrade = candidate.encode('utf-8')
                if not upgrade:
                    continue
                check_upgrade = subprocess.run([*command, '--check'], input=upgrade, cwd=root, capture_output=True)
                if check_upgrade.returncode:
                    continue
                subprocess.run(command, input=upgrade, cwd=root, check=True)
                verify = subprocess.run([*command, '--reverse', '--check'], input=patch, cwd=root, capture_output=True)
                if not verify.returncode:
                    break
                subprocess.run([*command, '--reverse'], input=upgrade, cwd=root, check=True)
            else:
                raise ValueError('This checkout has incompatible signup changes. Use a fresh DodoStack checkout with this installer.')
        else:
            subprocess.run(command, input=patch, cwd=root, check=True)
    # Older checkouts may already have signup support but lack the renewal hook.
    renewal = bundle.get('certificate_patch', '').encode('utf-8')
    if renewal:
        reverse = subprocess.run([*command, '--reverse', '--check'], input=renewal, cwd=root, capture_output=True)
        if reverse.returncode:
            check = subprocess.run([*command, '--check'], input=renewal, cwd=root, capture_output=True)
            if check.returncode:
                raise ValueError('This checkout has incompatible certificate startup changes. Use a fresh checkout.')
            subprocess.run(command, input=renewal, cwd=root, check=True)
    for path, content in pending:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.setup-bootstrap-', dir=path.parent)
        try:
            with os.fdopen(descriptor, 'wb') as output:
                output.write(content)
            os.chmod(temporary, 0o755 if path.suffix == '.sh' else 0o644)
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    print('Bundled setup and first-account code support are ready.', flush=True)


if __name__ == '__main__':
    try:
        install(sys.argv[1], json.loads(zlib.decompress(base64.b64decode(BUNDLE))))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f'Could not prepare setup: {error}', file=sys.stderr)
        raise SystemExit(1)

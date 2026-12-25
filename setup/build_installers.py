"""Regenerate self-contained setup.sh/setup.bat after editing installer sources."""
import base64
import hashlib
import json
from pathlib import Path
import zlib

ROOT = Path(__file__).resolve().parents[1]
MARKER = '# BEGIN BUNDLED BOOTSTRAP\n'
FILES = ('setup/python_runtime.py', 'start.sh', 'setup/configure.py', 'setup/new_start_code.sh', 'setup/new_start_code.bat', 'start.bat', 'dodo/start_code.py', 'dodo/data_restore.py',
         'dodo/setup_wizard.py', 'static/setup-wizard.css', 'dodo/certificates.py')


def bootstrap_source():
    files = {}
    for name in FILES:
        # Preserve working bytes, especially tracked CRLF batch files. read_text
        # would silently normalize them and make a fresh checkout dirty.
        files[name] = dict(content=(ROOT / name).read_bytes().decode('utf-8'),
                           previous_sha256=hashlib.sha256(b'').hexdigest())
    bundle = dict(files=files, start_code_patch=(ROOT / 'setup/start_code.patch').read_text(encoding='utf-8'),
                  upgrade_patch=(ROOT / 'setup/wizard_account.patch').read_text(encoding='utf-8'),
                  windows_patch=(ROOT / 'setup/windows_batch.patch').read_text(encoding='utf-8'),
                  redirect_patch=(ROOT / 'setup/signup_redirect.patch').read_text(encoding='utf-8'))
    bundle['certificate_patch'] = (ROOT / 'setup/certificate_renewal.patch').read_text(encoding='utf-8')
    encoded = base64.b64encode(zlib.compress(json.dumps(bundle, sort_keys=True).encode(), 9)).decode('ascii')
    source = (ROOT / 'setup/bootstrap.py').read_text(encoding='utf-8')
    return source.replace("BUNDLE = ''", f"BUNDLE = {encoded!r}")


def rendered_installers():
    source = bootstrap_source()
    shell = (ROOT / 'setup/setup.sh').read_text(encoding='utf-8').split(MARKER)[0] + MARKER
    shell += '"$python_cmd" - "$install_dir" <<\'DODO_BOOTSTRAP_PYTHON\'\n'
    shell += source + '\nDODO_BOOTSTRAP_PYTHON\nexec "$python_cmd" setup/configure.py\n'
    batch = (ROOT / 'setup/batch_header.txt').read_text(encoding='utf-8')
    batch += source.replace("if __name__ == '__main__':", 'if False:')
    batch += '\n' + (ROOT / 'setup/windows_setup.py').read_text(encoding='utf-8')
    return {'setup/setup.sh': shell, 'setup/setup.bat': batch}



if __name__ == '__main__':
    for name, content in rendered_installers().items():
        (ROOT / name).write_text(content, encoding='utf-8', newline='\r\n' if name.endswith('.bat') else '\n')

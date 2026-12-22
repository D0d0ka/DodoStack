"""Regenerate self-contained setup.sh/setup.ps1 after editing installer sources."""
import base64
import hashlib
import json
from pathlib import Path
import zlib

ROOT = Path(__file__).resolve().parents[1]
MARKER = '# BEGIN BUNDLED BOOTSTRAP\n'
FILES = ('setup/configure.py', 'setup/new_start_code.sh', 'setup/new_start_code.ps1', 'dodo/start_code.py',
         'dodo/setup_wizard.py', 'static/setup-wizard.css')


def bootstrap_source():
    files = {}
    for name in FILES:
        files[name] = dict(content=(ROOT / name).read_text(encoding='utf-8'),
                           previous_sha256=hashlib.sha256(b'').hexdigest())
    bundle = dict(files=files, start_code_patch=(ROOT / 'setup/start_code.patch').read_text(encoding='utf-8'),
                  upgrade_patch=(ROOT / 'setup/wizard_account.patch').read_text(encoding='utf-8'))
    encoded = base64.b64encode(zlib.compress(json.dumps(bundle, sort_keys=True).encode(), 9)).decode('ascii')
    source = (ROOT / 'setup/bootstrap.py').read_text(encoding='utf-8')
    return source.replace("BUNDLE = ''", f"BUNDLE = {encoded!r}")


def rendered_installers():
    source = bootstrap_source()
    shell = (ROOT / 'setup/setup.sh').read_text(encoding='utf-8').split(MARKER)[0] + MARKER
    shell += '"$python_cmd" - "$install_dir" <<\'DODO_BOOTSTRAP_PYTHON\'\n'
    shell += source + '\nDODO_BOOTSTRAP_PYTHON\nexec "$python_cmd" setup/configure.py\n'
    powershell = (ROOT / 'setup/setup.ps1').read_text(encoding='utf-8').split(MARKER)[0] + MARKER
    powershell += "    $bootstrapSource = @'\n" + source + "\n'@\n"
    powershell += '''    $bootstrapFile = [IO.Path]::GetTempFileName()
    try {
        [IO.File]::WriteAllText($bootstrapFile, $bootstrapSource, [Text.UTF8Encoding]::new($false))
        & $pythonCommand @pythonArguments $bootstrapFile $installDirectory
        if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the bundled setup.' }
    } finally {
        Remove-Item -LiteralPath $bootstrapFile -ErrorAction SilentlyContinue
    }
    & $pythonCommand @pythonArguments setup/configure.py
    exit $LASTEXITCODE
} catch {
    Write-Error $_
    exit 1
}
'''
    return {'setup/setup.sh': shell, 'setup/setup.ps1': powershell}


if __name__ == '__main__':
    for name, content in rendered_installers().items():
        (ROOT / name).write_text(content, encoding='utf-8', newline='\n')

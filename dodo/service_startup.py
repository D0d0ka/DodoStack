"""Service startup checkpoints readable by the dependency-independent supervisor."""
import json
import os
from pathlib import Path
import re
import tempfile


def read_disabled(workspace):
    path = Path(workspace) / 'instance' / 'service-settings.json'
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return set()
    if (not isinstance(data, dict) or set(data) != {'disabled'} or not isinstance(data['disabled'], list)
            or any(not isinstance(value, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]*', value)
                   for value in data['disabled'])):
        raise ValueError('Invalid service activation settings')
    return set(data['disabled'])


def write_json(path, data):
    path.parent.mkdir(exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', prefix='.service-startup-',
                                         dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(data, stream)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


class ServiceStartup:
    def __init__(self, root):
        self.root = Path(root)
        self.marker = self.root / 'instance' / 'service-startup.json'

    def begin(self, service, phase):
        write_json(self.marker, dict(service=getattr(service, 'parent_id', None) or service.id,
                                    name=service.name[:256], phase=phase))

    def clear(self):
        self.marker.unlink(missing_ok=True)

    def recover(self):
        """Disable only the service whose startup was interrupted; preserve its data."""
        try:
            data = json.loads(self.marker.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        if (not isinstance(data, dict) or set(data) != {'service', 'name', 'phase'}
                or not isinstance(data['service'], str)
                or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,62}', data['service'])
                or not isinstance(data['name'], str) or len(data['name']) > 256
                or not isinstance(data['phase'], str)
                or data['phase'] not in {'import', 'bind'}):
            raise ValueError('Invalid service startup checkpoint')
        disabled = read_disabled(self.root)
        if data['service'] in disabled:
            return None
        disabled.add(data['service'])
        write_json(self.root / 'instance' / 'service-settings.json', {'disabled': sorted(disabled)})
        message = (f"Service {data['name']} ({data['service']}) failed to start and was automatically disabled. "
                   'Its files and data are preserved. Check error_logs/server.log and error_logs/supervisor.log, '
                   'fix the service and enable it again.')
        write_json(self.root / 'instance' / 'servicestore.json', {'message': message})
        self.clear()
        return data['service']

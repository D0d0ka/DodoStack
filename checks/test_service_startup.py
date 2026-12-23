"""Startup recovery touches only isolated activation metadata, never service data."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from dodo.service_startup import ServiceStartup, read_disabled


class ServiceStartupTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='dodo-startup-')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.guard = ServiceStartup(self.root)
        self.service = SimpleNamespace(id='example', name='Example')

    def test_completed_startup_never_disables_a_service(self):
        self.guard.clear()
        self.assertIsNone(self.guard.recover())
        self.guard.begin(self.service, 'import')
        self.guard.clear()
        self.assertIsNone(self.guard.recover())
        self.assertEqual(read_disabled(self.root), set())

    def test_failed_subservice_disables_its_installation(self):
        self.service.parent_id = 'parent'
        self.guard.begin(self.service, 'import')
        self.assertEqual(self.guard.recover(), 'parent')
        self.assertEqual(read_disabled(self.root), {'parent'})

    def test_failed_startup_preserves_other_settings_source_and_personal_data(self):
        source = self.root / 'services/example/app.py'
        source.parent.mkdir(parents=True)
        source.write_text('broken source fixture')
        data = source.parent / 'instance/data.txt'
        data.parent.mkdir()
        data.write_text('preserved personal data')
        self.guard.begin(self.service, 'bind')
        settings = self.root / 'instance/service-settings.json'
        settings.write_text(json.dumps({'disabled': ['previous']}))
        self.assertEqual(self.guard.recover(), 'example')
        self.assertEqual(read_disabled(self.root), {'example', 'previous'})
        message = json.loads((self.root / 'instance/servicestore.json').read_text())['message']
        self.assertIn('Example (example) failed to start and was automatically disabled', message)
        self.assertEqual(source.read_text(), 'broken source fixture')
        self.assertEqual(data.read_text(), 'preserved personal data')
        self.assertFalse(self.guard.marker.exists())
        self.assertEqual(settings.stat().st_mode & 0o777, 0o600)

    def test_invalid_activation_settings_fail_closed(self):
        self.guard.begin(self.service, 'import')
        settings = self.root / 'instance/service-settings.json'
        for value in ['invalid-json', '{}', '{"disabled": "example"}']:
            settings.write_text(value)
            with self.assertRaises(ValueError):
                self.guard.recover()
            self.assertEqual(settings.read_text(), value)
            self.assertTrue(self.guard.marker.exists())

    def test_no_retry_for_already_disabled_or_invalid_checkpoint(self):
        self.guard.begin(self.service, 'import')
        (self.root / 'instance/service-settings.json').write_text('{"disabled": ["example"]}')
        self.assertIsNone(self.guard.recover())
        for data in [dict(service='../escape', name='Example', phase='import'),
                     dict(service='example', name='Example', phase=[]), {}]:
            self.guard.marker.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                self.guard.recover()


if __name__ == '__main__':
    unittest.main()

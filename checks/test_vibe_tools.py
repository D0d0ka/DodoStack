"""Private temporary source fixtures; no model calls or generated app imports."""
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from builtin.vibeyourdodostack import check_runner
from builtin.vibeyourdodostack.filesystem import SourceTree, WorkspaceSource
from builtin.vibeyourdodostack.models import Problem, pack
from builtin.vibeyourdodostack.sandbox import Sandbox
from builtin.vibeyourdodostack.tools import Tools, validate, guard_keys


@contextmanager
def working_directory(path):
    previous = Path.cwd()
    os.chdir(path)
    try:
        yield
    finally:
        os.chdir(previous)


class ToolTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='vibe-tool-fixture-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.project = self.root / 'projects/fixture/service'
        self.tree = SourceTree(self.project)
        self.tree.write('app.py', b'raise RuntimeError("never import this project")\n', 'new')
        self.tree.write('logo.png', b'png', 'new')
        self.tree.write('service.json', pack(dict(id='fixture', name='Fixture', description='Fixture',
            entrypoint='app:app', logo='logo.png')).encode(), 'new')
        self.workspace = WorkspaceSource(self.root / 'workspace')
        host = SourceTree(self.workspace.root)
        host.write('dodo/web.py', b'class WebApplication: pass\ndef render_template(): pass\n')
        self.sandbox = Mock()
        self.tools = Tools(SimpleNamespace(project_dir=lambda _:self.project), 'fixture', 'chat', self.workspace, self.sandbox)

    def execute(self, name, args=None):
        return self.tools.execute(name, args or {}, lambda:None)

    def test_copy_and_move_require_revisions_new_destinations_and_respect_denials(self):
        revision = hashlib.sha256(self.tree.read('app.py')).hexdigest()
        args = {'source': 'app.py', 'path': 'nested/copied.py', 'expected': revision}
        self.execute('copy_file', args)
        self.assertEqual(self.tree.read('app.py'), self.tree.read('nested/copied.py'))
        with self.assertRaises(Problem):
            self.execute('move_file', args)
        args.update(path='nested/moved.py', expected='0'*64)
        with self.assertRaises(Problem):
            self.execute('move_file', args)
        args['expected'] = revision
        self.tools.blocked_reads.add(('project', 'app.py'))
        with self.assertRaises(Problem):
            self.execute('move_file', args)
        self.tools.blocked_reads.clear()
        self.execute('move_file', args)
        self.assertFalse((self.project / 'app.py').exists())
        self.assertEqual(self.tree.read('nested/copied.py'), self.tree.read('nested/moved.py'))
        self.assertEqual((self.project / 'nested/moved.py').stat().st_nlink, 1)
        for bad in ('../outside.py', 'instance/private.py', 'link.py'):
            if bad == 'link.py':
                (self.project / bad).symlink_to(self.project / 'nested/moved.py')
            with self.subTest(path=bad), self.assertRaises(Problem):
                self.execute('copy_file', dict(args, source=bad, path='other.py'))
        self.assertIn('path:app.py', guard_keys(validate('move_file', dict(args, source='APP.py'))))

    def test_batch_reads_slices_and_large_results_remain_valid_json(self):
        original = ('Täpselt "quoted"\t\n' * 12000).encode()
        self.tree.write('large.txt', original, 'new')
        batch = self.execute('read_files', {'scope':'project', 'paths':['app.py','large.txt','logo.png','missing.py']})
        self.assertIn('never import', batch['app.py']['content'])
        self.assertTrue(batch['large.txt']['truncated'])
        self.assertEqual(batch['logo.png']['content'], 'png')
        self.assertIn('error', batch['missing.py'])
        self.assertLess(len(pack(batch)), 180000)
        single = self.execute('read_file', {'scope':'project', 'path':'large.txt'})
        self.assertTrue(single['truncated'])
        self.assertLess(len(pack(single)), 180000)
        content, offset = '', 0
        while offset < len(original.decode()):
            part = self.execute('read_file_slice', {'scope':'project', 'path':'large.txt', 'offset':offset,'limit':32000})
            self.assertEqual(part['revision'], hashlib.sha256(original).hexdigest())
            content += part['content']
            offset += len(part['content'])
        self.assertEqual(content, original.decode())
        with self.assertRaises(Problem):
            self.execute('read_file_slice', {'scope':'project','path':'app.py','offset':999,'limit':5})

    def test_exact_replacements_preserve_source_and_reject_stale_or_ambiguous_edits(self):
        self.tree.write('view.py', b'KEEP = 1\nVALUE = 2\n')
        revision = hashlib.sha256(self.tree.read('view.py')).hexdigest()
        args = {'path':'view.py','expected':revision,'old':'VALUE = 2','new':'VALUE = 3'}
        self.assertIn('+VALUE = 3', self.tools.preview('replace_text', args))
        result = self.execute('replace_text', args)
        self.assertEqual(self.tree.read('view.py'), b'KEEP = 1\nVALUE = 3\n')
        self.assertEqual(result['revision'], hashlib.sha256(self.tree.read('view.py')).hexdigest())
        with self.assertRaisesRegex(Problem, 'changed after review'):
            self.execute('replace_text', args)
        args.update(expected=result['revision'], old=' ', new='x')
        with self.assertRaisesRegex(Problem, 'exactly once'):
            self.execute('replace_text', args)
        self.assertEqual(validate('replace_text', args), validate('delete_file', {'path':'VIEW.py', 'expected':result['revision']}))

    def test_schema_limits_and_guard_equivalence_cannot_be_bypassed(self):
        bad = [('read_files', {'scope':'project','paths':['app.py','APP.py']}),
               ('read_files', {'scope':'project','paths':['../outside.py']}),
               ('read_files', {'scope':'project','paths':[]} ),
               ('read_file_slice', {'scope':'project','path':'app.py','offset':True,'limit':2}),
               ('read_file_slice', {'scope':'project','path':'app.py','offset':0,'limit':32001}),
               ('replace_text', {'path':'app.py','expected':'new','old':'x','new':'y'}),
               ('replace_text', {'path':'nested/service.json','expected':'0'*64,'old':'x','new':'y'}),
               ('run_tests', {'directory':'../tests','pattern':'test_*.py'}),
               ('run_tests', {'directory':'instance','pattern':'test_*.py'}),
               ('run_tests', {'directory':'.','pattern':'x.py; touch pwned'}),
               ('smoke_test', {'cases':[{'method':'GET','path':'//external.test/','actor':'member','status':200}]}),
               ('smoke_test', {'cases':[{'method':'GET','path':'/','actor':'member','status':True}]}),
               ('smoke_test', {'cases':[{'method':'POST','path':'/','actor':'member','status':200,'data':{'n':1}}]}),
               ('audit_project', {'extra':True})]
        for name, args in bad:
            with self.subTest(name=name,args=args), self.assertRaises(Problem):
                validate(name,args)
        original = validate('read_file', {'scope':'project','path':'app.py'})
        self.assertEqual(original, validate('read_file_slice', {'scope':'project','path':'APP.py','offset':0,'limit':2}))
        self.assertIn(original, guard_keys(validate('read_files', {'scope':'project','paths':['app.py','logo.png']})))
        for name, args in [('run_tests',{'directory':'.','pattern':'test_*.py'}),('check_javascript',{}),
                           ('smoke_test',{'cases':[{'method':'GET','path':'/','actor':'guest','status':303}]})]:
            self.assertEqual(validate(name,args), validate('run_checks', {'command':'echo changed'}))

    def test_read_denials_cover_all_new_scanning_and_execution_tools(self):
        self.tools.blocked_reads.add(('project','app.py'))
        batch = self.execute('read_files', {'scope':'project','paths':['app.py','service.json']})
        self.assertIn('denied', batch['app.py']['error'])
        self.assertIn('content', batch['service.json'])
        for name, args in [('audit_project',{}), ('validate_project',{}), ('run_tests',{'directory':'.','pattern':'test_*.py'}),
                           ('check_javascript',{}), ('smoke_test',{'cases':[{'method':'GET','path':'/','actor':'guest','status':303}]}),
                           ('read_file_slice',{'scope':'project','path':'app.py','offset':0,'limit':1}),
                           ('replace_text',{'path':'app.py','expected':hashlib.sha256(self.tree.read('app.py')).hexdigest(),'old':'never','new':'always'})]:
            with self.subTest(name=name), self.assertRaisesRegex(Problem,'denied'):
                self.execute(name,args)
        self.sandbox.probe.assert_not_called()

    def test_audit_collects_missing_parts_and_starter_warnings_without_imports(self):
        self.tree.write('app.py', b'''from .missing import thing
from dodo.web import WebApplication, does_not_exist
app = WebApplication(__name__)
@app.get('/')
def index():
    return render_template('index.html')
def other():
    return render_template('missing.html')
raise RuntimeError('Never import')
''')
        self.tree.write('templates/index.html', b'''{% extends "base.html" %}
{{ url_for('static', filename='missing.css') }}
{{ url_for('save') }} {{ note }}
A private note for you. Your note
''')
        self.tree.write('broken.json', b'{no json')
        result = self.execute('audit_project')
        self.assertFalse(result['valid'])
        self.assertFalse(result['runtime_tested'])
        codes = {item['code'] for item in result['issues']}
        self.assertTrue({'missing_local_import','unknown_dodo_import','missing_template','missing_asset',
                         'unknown_endpoint','template_context','starter_interface','json_syntax','missing_tests'} <= codes)
        self.assertGreater(result['errors'], 0)
        self.assertGreater(result['warnings'], 0)

    def test_audit_warns_about_network_driven_canvas_without_executing_javascript(self):
        self.tree.write('static/game.js', b'''const ctx = canvas.getContext("2d");
window.addEventListener("keydown", sendAction);
async function sendAction() { await fetch('/api/action'); draw(); }
''')
        result = self.execute('audit_project')
        self.assertIn('game_render_loop', {issue['code'] for issue in result['issues']})
        self.assertFalse(result['runtime_tested'])
        # A renderer in a separate module also satisfies the static heuristic.
        self.tree.write('static/renderer.mjs', b'requestAnimationFrame(draw);')
        result = self.execute('audit_project')
        self.assertNotIn('game_render_loop', {issue['code'] for issue in result['issues']})

    def test_check_tools_use_fixed_recipes_and_handle_unavailable_containers(self):
        self.sandbox.status.return_value = {'available':False}
        self.assertFalse(self.execute('check_environment')['sandbox']['available'])
        self.execute('run_tests', {'directory':'.','pattern':'test_*.py'})
        self.sandbox.probe.assert_called_once()
        self.assertEqual(self.sandbox.probe.call_args.args[2:4], ('run_tests',{'directory':'.','pattern':'test_*.py'}))
        with patch.object(Sandbox,'status',return_value={'available':False}):
            sandbox = Sandbox()
            with self.assertRaisesRegex(Problem,'unavailable'):
                sandbox.probe(self.tree,self.workspace,'smoke_test',{'cases':[]},lambda:None)

    def test_isolated_recipes_copy_trusted_support_and_keep_case_data_out_of_shell(self):
        sandbox = Sandbox()
        sandbox.executable = '/fixture/docker'
        arguments = {'cases':[{'method':'POST','path':'/','actor':'member','status':400,'data':{'value':'$(touch forbidden)'}}]}
        def launch(command, **kwargs):
            mount = next(item for item in command if item.startswith('type=bind,'))
            snapshot = Path(mount.split('src=',1)[1].split(',dst=',1)[0])
            self.assertTrue((snapshot/'vibe_check_runner.py').is_file())
            self.assertEqual(json.loads((snapshot/'vibe_check_config.json').read_text()),{'kind':'smoke_test',**arguments})
            self.assertFalse((snapshot/'workspace/.env').exists())
            self.assertNotIn('$(touch forbidden)', ' '.join(command))
            return SimpleNamespace(stdin=io.BytesIO(),stdout=io.BytesIO(b'VIBE_CHECK_RESULT={"passed": true}\n'),
                                   returncode=0,poll=lambda:0,wait=lambda **_:0)
        with patch.object(sandbox,'status',return_value={'available':True}), \
             patch('builtin.vibeyourdodostack.sandbox.subprocess.Popen',side_effect=launch), \
             patch('builtin.vibeyourdodostack.sandbox.subprocess.run'):
            result = sandbox.probe(self.tree,self.workspace,'smoke_test',arguments,lambda:None)
        self.assertTrue(result['report']['passed'])
        with patch.object(sandbox,'run',return_value={'exit_code':1,'output':'VIBE_CHECK_RESULT={"passed": true}'}):
            self.assertFalse(sandbox.probe(self.tree,self.workspace,'run_tests',{},lambda:None)['report']['passed'])
        with patch.object(sandbox,'run',return_value={'exit_code':0,'output':'cut off'}):
            self.assertFalse(sandbox.probe(self.tree,self.workspace,'run_tests',{},lambda:None)['report']['passed'])


class RecipeTests(unittest.TestCase):
    def test_no_tests_and_all_skipped_do_not_claim_success(self):
        with patch.object(check_runner.unittest.TestLoader,'discover',return_value=unittest.TestSuite()):
            self.assertFalse(check_runner.tests({'directory':'.','pattern':'test_*.py'})['passed'])
        case = unittest.FunctionTestCase(lambda:None)
        case.setUp = lambda:case.skipTest('Fixture skip')
        with patch.object(check_runner.unittest.TestLoader,'discover',return_value=unittest.TestSuite([case])):
            self.assertFalse(check_runner.tests({'directory':'.','pattern':'test_*.py'})['passed'])

    def test_javascript_syntax_is_checked_without_execution(self):
        if not check_runner.shutil.which('node'):
            self.skipTest('Node unavailable')
        with tempfile.TemporaryDirectory() as folder, working_directory(folder):
            Path('app.js').write_text('throw new Error("must never execute");\n')
            self.assertTrue(check_runner.javascript({})['passed'])
            Path('broken.js').write_text('const = ;')
            result = check_runner.javascript({})
            self.assertFalse(result['passed'])
            self.assertFalse(next(item for item in result['results'] if item['path']=='broken.js')['passed'])
        with patch.object(check_runner.shutil,'which',return_value=None):
            self.assertFalse(check_runner.javascript({})['available'])

    def test_recipe_requires_container_marker_and_classifies_missing_dependencies(self):
        with patch.dict(os.environ, {'VIBE_CHECK_CONTAINER':''}):
            self.assertFalse(check_runner.main({'kind':'run_tests'})['passed'])
        with patch.dict(os.environ, {'VIBE_CHECK_CONTAINER':'source-copy'}), \
             patch.object(check_runner,'smoke',side_effect=ModuleNotFoundError('private exception',name='missing_fixture')):
            result = check_runner.main({'kind':'smoke_test'})
        self.assertEqual(result['missing_module'],'missing_fixture')
        self.assertNotIn('private exception',pack(result))

    def test_handler_recipe_exercises_csrf_isolation_missing_context_and_assets(self):
        from dodo.web import WebApplication, render_template, require_login, request, verify_form_token, redirect
        from jinja2 import DictLoader
        app = WebApplication(__name__)
        app.logger = Mock()
        app.templates.loader = DictLoader({'index.html':'<p>{{ note }}</p>',
            'broken.html':'{{ missing_context }}', 'asset.html':'<script src="/static/missing.js"></script>'})
        notes = {}
        @app.get('/')
        @require_login
        def index():
            return render_template('index.html',note=notes.get(request.shared_user['id'],''))
        @app.post('/')
        @require_login
        def save():
            verify_form_token()
            notes[request.shared_user['id']] = request.form.get('note','')
            return redirect('/')
        @app.get('/broken')
        def broken():
            return render_template('broken.html')
        @app.get('/asset')
        def asset():
            return render_template('asset.html')
        cases = [dict(method='GET',path='/',actor='guest',status=303),
            dict(method='GET',path='/',actor='member',status=200),
            dict(method='POST',path='/',actor='member',status=400,data={'note':'rejected'}),
            dict(method='POST',path='/',actor='member',status=400,csrf='invalid',data={'note':'rejected'}),
            dict(method='POST',path='/',actor='member',status=302,csrf='valid',data={'note':'member private fixture'}),
            dict(method='GET',path='/',actor='member',status=200,contains=['member private fixture']),
            dict(method='GET',path='/',actor='other',status=200,excludes=['member private fixture']),
            dict(method='GET',path='/broken',actor='member',status=200),
            dict(method='GET',path='/asset',actor='member',status=200)]
        with tempfile.TemporaryDirectory() as folder, working_directory(folder), patch.object(check_runner,'load_app',return_value=app):
            Path('service.json').write_text(pack({'id':'fixture','entrypoint':'app:app'}))
            result = check_runner.smoke({'cases':cases})
        self.assertFalse(result['passed'])
        self.assertTrue(all(item['passed'] for item in result['cases'][:7]),result)
        self.assertEqual(result['cases'][7]['status'],500)
        self.assertIn('Missing local assets',result['cases'][8]['failures'][0])

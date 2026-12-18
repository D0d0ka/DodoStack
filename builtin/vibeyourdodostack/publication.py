"""Validate the single deployable service root without executing generated code."""
from pathlib import Path

from jinja2 import Environment, TemplateSyntaxError

from dodo.services import discover_services
from .filesystem import SourceTree
from .models import Problem

PROJECT_LAYOUT = '''This project directory IS the service package root, not the DodoStack workspace.
The existing service.json, app.py, templates/ and static/ are the deployable files.
Implement the requested service by replacing/extending those root files. Do not
create services/<name>/, builtin/<name>/ or another nested service package. The
host guide's services/<package>/ paths describe installation in the host; omit
that prefix in project write_file paths. Keep one service.json at the project
root and preserve its service ID when developing an already installed service.
Read the actual dodo APIs before using them. Finish by checking that the root
entrypoint and templates implement the request, rather than leaving the starter
app active beside an unrelated nested implementation. Do not claim a service is
working without appropriate isolated checks. Publication never selects a nested
package or replaces the entrypoint on your behalf.'''


def project_definition(directory):
    directory = Path(directory).absolute()
    tree = SourceTree(directory)
    files = tree.files()
    nested = [path for path in files if path.endswith('/service.json')]
    if nested:
        raise Problem('The project contains a nested service at ' + ', '.join(nested[:4]) +
            '. The project root is already the service package. Move its implementation into the root app.py, '
            'templates/ and static/, preserve the root service ID, and remove the extra manifest before publishing. '
            'Otherwise the unchanged root template would be installed.')
    definition = next((service for service in discover_services(directory.parent).values()
                       if service.directory == directory), None)
    if definition is None:
        raise Problem('The project needs one service.json at its root.')
    templates = Environment()
    for path in files:
        if path.endswith('.py'):
            try:
                compile(tree.read(path), path, 'exec')
            except (SyntaxError, ValueError):
                raise Problem('Invalid Python source in ' + path + '. Fix it before publishing.') from None
        elif path.startswith('templates/') and path.endswith(('.html', '.htm', '.jinja', '.jinja2', '.j2')):
            try:
                templates.parse(tree.read(path).decode('utf-8'))
            except TemplateSyntaxError as error:
                raise Problem('Invalid template syntax in ' + path + ' at line ' + str(error.lineno) +
                              '. Fix it before publishing.') from None
    return definition

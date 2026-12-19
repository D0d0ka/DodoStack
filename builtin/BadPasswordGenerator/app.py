from dodo.web import (WebApplication, render_template,
request, require_login)

from .run import generate_password

app = WebApplication(__name__)

@app.get('/')
@require_login
def index():
    return render_template('index.html')


@app.post('/generate')
@require_login
def generate():
    length = int(request.form.get('length', 8))
    password = generate_password(length)
    return render_template('index.html', password=password, length=length)
from flask import Blueprint, render_template, redirect, url_for
from flask_login import current_user

main_bp = Blueprint('main', __name__)

@main_bp.route('/')
def index():
    if current_user.is_authenticated:
        if current_user.is_master:
            return redirect(url_for('master.dashboard'))
        return redirect(url_for('dashboard.index'))
    return render_template('landing.html')


@main_bp.route('/sw.js')
def service_worker():
    """Service worker na raiz para controlar o PDV (offline)."""
    import os
    from flask import send_from_directory, current_app
    resp = send_from_directory(os.path.join(current_app.root_path, 'static'), 'sw.js',
                               mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache'
    resp.headers['Service-Worker-Allowed'] = '/'
    return resp

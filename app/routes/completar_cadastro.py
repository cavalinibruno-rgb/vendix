from flask import Blueprint, render_template, request, redirect, url_for, flash
from flask_login import login_required, current_user
from app import db

completar_cadastro_bp = Blueprint('completar_cadastro', __name__)


def _digitos(v):
    return ''.join(c for c in (v or '') if c.isdigit())


def celular_ok(v):
    """Celular com DDD: 11 dígitos, começando com 9 depois do DDD."""
    d = _digitos(v)
    return len(d) == 11 and d[2] == '9' and d[0] != '0'


def perfil_ok(tenant):
    """Todos os dados obrigatórios preenchidos e telefone com DDD (10-11 dígitos)."""
    if not tenant.profile_complete:
        return False
    if len(_digitos(tenant.phone)) not in (10, 11):
        return False
    if len(_digitos(tenant.cep)) != 8:
        return False
    return all((x or '').strip() for x in (tenant.street, tenant.number, tenant.neighborhood,
                                          tenant.city, tenant.state))


@completar_cadastro_bp.route('/completar-cadastro', methods=['GET', 'POST'])
@login_required
def index():
    if current_user.is_employee or current_user.is_master:
        return redirect(url_for('dashboard.index'))

    tenant = current_user.tenant
    if not tenant:
        return redirect(url_for('dashboard.index'))

    if request.method == 'POST':
        tenant.phone        = request.form.get('phone', '').strip()
        tenant.street       = request.form.get('street', '').strip()
        tenant.number       = request.form.get('number', '').strip()
        tenant.neighborhood = request.form.get('neighborhood', '').strip()
        tenant.city         = request.form.get('city', '').strip()
        tenant.state        = request.form.get('state', '').strip().upper()
        tenant.cep          = request.form.get('cep', '').strip()

        if not all([tenant.phone, tenant.street, tenant.number,
                    tenant.neighborhood, tenant.city, tenant.state, tenant.cep]):
            flash('Preencha todos os campos obrigatórios.', 'danger')
            return render_template('completar_cadastro.html', tenant=tenant)
        if not celular_ok(tenant.phone):
            flash('Informe o WhatsApp com DDD e 9 dígitos. Ex: (21) 99999-9999.', 'danger')
            return render_template('completar_cadastro.html', tenant=tenant)
        if len(_digitos(tenant.cep)) != 8:
            flash('CEP inválido.', 'danger')
            return render_template('completar_cadastro.html', tenant=tenant)

        tenant.profile_complete = True
        db.session.commit()
        return redirect(url_for('dashboard.index'))

    return render_template('completar_cadastro.html', tenant=tenant)

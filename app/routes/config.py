from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify, Response, abort
from flask_login import login_required, current_user
from app import db
from app import r2
from werkzeug.security import generate_password_hash
from app.models.coupon import Coupon
from app.routes.products import _validar_imagem, _MAX_UPLOAD_SIZE
import requests as _req, json as _json

config_bp = Blueprint('config', __name__, url_prefix='/configuracoes')

def tid():
    return current_user.tenant_id

@config_bp.route('/', methods=['GET', 'POST'])
@login_required
def index():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    coupons = Coupon.query.filter_by(tenant_id=tid()).order_by(Coupon.created_at.desc()).all()

    if request.method == 'POST':
        cfg['whatsapp_notify'] = 'whatsapp_notify' in request.form
        cfg['whatsapp_msg'] = request.form.get('whatsapp_msg', '').strip()
        tenant.save_settings(cfg)
        db.session.commit()
        flash('Configurações salvas.', 'success')
        return redirect(url_for('config.index'))

    from app.horario import horarios, DIAS
    return render_template('config/index.html', cfg=cfg, coupons=coupons, tenant=tenant,
                           horarios=horarios(cfg), dias_semana=DIAS,
                           entrega_nums=__import__('re').findall(r'\d+', cfg.get('delivery_time', '') or ''))

@config_bp.route('/acrescimo-cartao', methods=['POST'])
@login_required
def acrescimo_cartao():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    v = request.form.get('acrescimo_cartao', '0').replace(',', '.').strip() or '0'
    try:
        cfg['acrescimo_cartao'] = max(0.0, float(v))
    except ValueError:
        cfg['acrescimo_cartao'] = 0.0
    cfg['acrescimo_tipo'] = 'percent' if request.form.get('acrescimo_tipo') == 'percent' else 'fixo'
    if cfg['acrescimo_tipo'] == 'percent':
        cfg['acrescimo_cartao'] = min(cfg['acrescimo_cartao'], 30.0)   # trava contra digitação errada
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Acréscimo do cartão salvo.', 'success')
    return redirect(url_for('config.index'))


@config_bp.route('/recibo-largura', methods=['POST'])
@login_required
def recibo_largura():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    larg = request.form.get('recibo_largura', '80').strip()
    cfg['recibo_largura'] = '58' if larg == '58' else '80'
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Largura do comprovante salva.', 'success')
    return redirect(url_for('config.index'))


@config_bp.route('/impressao-automatica', methods=['POST'])
@login_required
def impressao_automatica():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    cfg['print_auto_pdv'] = bool(request.form.get('print_auto_pdv'))
    cfg['print_auto_pedido'] = bool(request.form.get('print_auto_pedido'))
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Impressão automática salva.', 'success')
    return redirect(url_for('config.index'))


@config_bp.route('/lanchonete', methods=['POST'])
@login_required
def lanchonete_settings():
    """Tempo de entrega e horário de funcionamento (aparecem no link da loja)."""
    from app.horario import do_form
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    def _min(campo):
        v = ''.join(c for c in request.form.get(campo, '') if c.isdigit())[:3]
        return int(v) if v else None
    de, ate = _min('entrega_de'), _min('entrega_ate')
    if de and ate and de > ate:
        de, ate = ate, de
    if de and ate and de != ate:
        cfg['delivery_time'] = f'{de} a {ate} min'
    elif de or ate:
        cfg['delivery_time'] = f'{de or ate} min'
    else:
        cfg['delivery_time'] = ''
    cfg['horarios'] = do_form(request.form)
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Tempo de entrega e horário de funcionamento salvos.', 'success')
    return redirect(url_for('config.index'))

@config_bp.route('/regime-tributario', methods=['POST'])
@login_required
def regime_tributario():
    tenant = current_user.tenant
    cfg = tenant.get_settings()

    regime = request.form.get('regime_tributario', 'simples')
    cfg['regime_tributario'] = regime

    def fval(name):
        v = request.form.get(name, '0').replace(',', '.').strip() or '0'
        try: return float(v)
        except ValueError: return 0.0

    if regime == 'mei':
        cfg['das_mei'] = fval('das_mei')
    elif regime == 'simples':
        cfg['aliquota_simples'] = fval('aliquota_simples')
    elif regime in ('presumido', 'real'):
        for campo in ('aliq_pis', 'aliq_cofins', 'aliq_iss', 'aliq_icms', 'aliq_irpj', 'aliq_csll'):
            cfg[campo] = fval(campo)

    tenant.save_settings(cfg)
    db.session.commit()
    flash('Regime tributário salvo.', 'success')
    return redirect(url_for('config.index'))

@config_bp.route('/dashboard-operador', methods=['POST'])
@login_required
def dashboard_operador():
    senha = request.form.get('owner_password', '')
    if not current_user.check_password(senha):
        flash('Senha incorreta. Configuração não foi alterada.', 'danger')
        return redirect(url_for('config.index'))
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    cfg['dashboard_operador_restrito'] = 'dashboard_operador_restrito' in request.form
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Configuração salva.', 'success')
    return redirect(url_for('config.index'))

@config_bp.route('/modo-evento', methods=['POST'])
@login_required
def modo_evento():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    cfg['modo_evento_visivel'] = 'modo_evento_visivel' in request.form
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Configuração de Modo Evento salva.', 'success')
    return redirect(url_for('config.index'))

@config_bp.route('/cupons/criar', methods=['POST'])
@login_required
def criar_cupom():
    code   = request.form.get('code', '').strip().upper()
    ctype  = request.form.get('type', 'percent')
    amount = request.form.get('amount', '0').replace(',', '.').strip()
    try:
        amount = float(amount)
    except ValueError:
        flash('Valor inválido.', 'danger')
        return redirect(url_for('config.index') + '#cupons')
    if not code:
        flash('Informe o código do cupom.', 'danger')
        return redirect(url_for('config.index') + '#cupons')
    if Coupon.query.filter_by(tenant_id=tid(), code=code).first():
        flash(f'Cupom "{code}" já existe.', 'danger')
        return redirect(url_for('config.index') + '#cupons')

    from datetime import datetime as _dt
    def parse_dt(field):
        val = request.form.get(field, '').strip()
        try: return _dt.strptime(val, '%Y-%m-%dT%H:%M') if val else None
        except ValueError: return None

    starts_at = parse_dt('starts_at')
    ends_at   = parse_dt('ends_at')
    max_uses  = int(request.form.get('max_uses', 0) or 0)

    db.session.add(Coupon(tenant_id=tid(), code=code, coupon_type=ctype, amount=amount,
                          starts_at=starts_at, ends_at=ends_at, max_uses=max_uses, used_count=0))
    db.session.commit()
    flash(f'Cupom "{code}" criado com sucesso.', 'success')
    return redirect(url_for('config.index') + '#cupons')

@config_bp.route('/cupons/<int:coupon_id>/toggle', methods=['POST'])
@login_required
def toggle_cupom(coupon_id):
    c = Coupon.query.filter_by(id=coupon_id, tenant_id=tid()).first_or_404()
    c.active = not c.active
    db.session.commit()
    flash(f'Cupom "{c.code}" {"ativado" if c.active else "desativado"}.', 'success')
    return redirect(url_for('config.index') + '#cupons')

@config_bp.route('/cupons/<int:coupon_id>/excluir', methods=['POST'])
@login_required
def excluir_cupom(coupon_id):
    c = Coupon.query.filter_by(id=coupon_id, tenant_id=tid()).first_or_404()
    db.session.delete(c)
    db.session.commit()
    flash(f'Cupom "{c.code}" excluído.', 'success')
    return redirect(url_for('config.index') + '#cupons')

@config_bp.route('/localizacao', methods=['POST'])
@login_required
def salvar_localizacao():
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    cfg['loja_lat']      = request.form.get('loja_lat', '').strip()
    cfg['loja_lng']      = request.form.get('loja_lng', '').strip()
    cfg['loja_endereco'] = request.form.get('loja_endereco', '').strip()
    # Zonas: lista de {max_km, fee}
    zonas = []
    maxs = request.form.getlist('zona_max_km')
    fees = request.form.getlist('zona_fee')
    for m, f in zip(maxs, fees):
        try:
            zonas.append({'max_km': float(m.replace(',','.')), 'fee': float(f.replace(',','.'))})
        except ValueError:
            pass
    zonas.sort(key=lambda z: z['max_km'])
    cfg['zonas_entrega'] = zonas
    tenant.save_settings(cfg)
    db.session.commit()
    flash('Localização e zonas de entrega salvas.', 'success')
    return redirect(url_for('config.index') + '#localizacao')


@config_bp.route('/geocodificar')
@login_required
def geocodificar():
    cep    = request.args.get('cep', '').strip().replace('-', '')
    numero = request.args.get('numero', '').strip()
    if not cep:
        return jsonify({'error': 'CEP não informado.'})
    try:
        via = None
        for url in [
            f'https://brasilapi.com.br/api/cep/v2/{cep}',
            f'https://viacep.com.br/ws/{cep}/json/',
        ]:
            try:
                r = _req.get(url, timeout=5).json()
                if not r.get('erro') and not r.get('message'):
                    via = r
                    break
            except Exception:
                continue
        if not via:
            return jsonify({'error': 'CEP não encontrado.'})
        logradouro = via.get('logradouro') or via.get('street', '')
        bairro     = via.get('bairro') or via.get('neighborhood', '')
        cidade     = via.get('localidade') or via.get('city', '')
        uf         = via.get('uf') or via.get('state', '')
        headers = {'User-Agent': 'Vendix/1.0'}
        # Tenta do mais específico ao mais amplo
        queries = [
            f'{logradouro}, {numero}, {cidade}, {uf}, Brasil',
            f'{logradouro}, {cidade}, {uf}, Brasil',
            f'{bairro}, {cidade}, {uf}, Brasil',
            f'{cidade}, {uf}, Brasil',
        ]
        for q in queries:
            if not q.replace(',','').replace(' ',''):
                continue
            nom = _req.get(
                'https://nominatim.openstreetmap.org/search',
                params={'q': q, 'format': 'json', 'limit': 1, 'countrycodes': 'br'},
                headers=headers, timeout=8
            ).json()
            if nom:
                endereco = f'{logradouro}, {numero}, {bairro}, {cidade} - {uf}' if logradouro else q
                return jsonify({'lat': nom[0]['lat'], 'lng': nom[0]['lon'], 'endereco': endereco})
        return jsonify({'error': 'Endereço não encontrado automaticamente. Use o campo manual abaixo.'})
    except Exception as e:
        return jsonify({'error': f'Erro ao buscar: {str(e)}'})


@config_bp.route('/identidade', methods=['POST'])
@login_required
def salvar_identidade():
    tenant = current_user.tenant
    novo_nome = request.form.get('store_name', '').strip()
    if novo_nome:
        tenant.store_name = novo_nome
    logo = request.files.get('logo')
    if logo and logo.filename:
        try:
            _validar_imagem(logo)
        except ValueError as e:
            flash(str(e), 'danger')
            return redirect(url_for('config.index') + '#identidade')
        data = logo.read()
        if len(data) > 2 * 1024 * 1024:
            flash('Logotipo muito grande (máx. 2 MB).', 'danger')
            return redirect(url_for('config.index') + '#identidade')
        key = r2.unique_key('logos', '.png')
        try:
            tenant.logo_url = r2.upload(data, key, logo.content_type or 'image/png', long_cache=True)
            tenant.logo_data = None
        except Exception:
            tenant.logo_data = data
            tenant.logo_mime = logo.content_type or 'image/png'
    db.session.commit()
    flash('Identidade da loja salva!', 'success')
    return redirect(url_for('config.index') + '#identidade')


@config_bp.route('/logo/remover', methods=['POST'])
@login_required
def remover_logo():
    tenant = current_user.tenant
    tenant.logo_url = None
    tenant.logo_data = None
    tenant.logo_mime = None
    db.session.commit()
    flash('Logotipo removido.', 'success')
    return redirect(url_for('config.index') + '#identidade')


@config_bp.route('/logo')
@login_required
def servir_logo():
    from flask import redirect as _redirect
    tenant = current_user.tenant
    if tenant.logo_url:
        return _redirect(tenant.logo_url, 301)
    if not tenant.logo_data:
        return '', 404
    return Response(tenant.logo_data, mimetype=tenant.logo_mime or 'image/png')


@config_bp.route('/alterar-senha', methods=['POST'])
@login_required
def alterar_senha():
    senha_atual  = request.form.get('senha_atual', '')
    nova_senha   = request.form.get('nova_senha', '')
    confirmar    = request.form.get('confirmar_senha', '')

    if not current_user.check_password(senha_atual):
        flash('Senha atual incorreta.', 'danger')
        return redirect(url_for('config.index') + '#seguranca')

    if len(nova_senha) < 8:
        flash('A nova senha deve ter pelo menos 8 caracteres.', 'danger')
        return redirect(url_for('config.index') + '#seguranca')

    if nova_senha != confirmar:
        flash('As senhas não coincidem.', 'danger')
        return redirect(url_for('config.index') + '#seguranca')

    if current_user.is_employee:
        from app.models.vale import Employee
        emp = Employee.query.get(current_user._emp.id)
        emp.set_password(nova_senha)
        from app.routes.vale import sincronizar_login
        sincronizar_login(emp)
    else:
        current_user.password_hash = generate_password_hash(nova_senha)
    db.session.commit()
    flash('Senha alterada com sucesso!', 'success')
    return redirect(url_for('config.index'))


@config_bp.route('/teste-impressao')
@login_required
def teste_impressao():
    """Notinha curta (ESC/POS) para conferir a impressora escolhida no computador."""
    from flask import Response
    txt = b'\x1b@\x1ba\x01VENDIX\nTeste de impressao\nImpressora funcionando\n\n\n\n\n\x1dV\x01'
    return Response(txt, mimetype='application/octet-stream')

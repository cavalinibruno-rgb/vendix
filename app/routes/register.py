from flask import Blueprint, render_template, request, redirect, url_for, jsonify, current_app
from app import db, limiter, csrf
from app.models.pending_registration import PendingRegistration
from app.models.tenant import Tenant
from app.models.user import User
from datetime import datetime, timedelta
import os, re, unicodedata, hashlib, time, requests as _requests

register_bp = Blueprint('register', __name__, url_prefix='/assinar')

_META_PIXEL_ID = '4148947032072003'
_META_API_URL  = f'https://graph.facebook.com/v19.0/{_META_PIXEL_ID}/events'

def _send_meta_event(event_name, email=None, value=None, currency='BRL', content_name=None,
                     client_ip=None, user_agent=None, event_id=None):
    token = os.environ.get('META_PIXEL_TOKEN', '')
    if not token:
        return
    user_data = {}
    if email:
        user_data['em'] = [hashlib.sha256(email.strip().lower().encode()).hexdigest()]
    if client_ip:
        user_data['client_ip_address'] = client_ip
    if user_agent:
        user_data['client_user_agent'] = user_agent
    event = {
        'event_name': event_name,
        'event_time': int(time.time()),
        'action_source': 'website',
        'user_data': user_data,
    }
    if event_id:   # mesmo id do pixel do navegador: o Facebook conta uma vez só
        event['event_id'] = str(event_id)
    if value is not None:
        event['custom_data'] = {'value': value, 'currency': currency}
        if content_name:
            event['custom_data']['content_name'] = content_name
    payload = {'data': [event]}
    test_code = os.environ.get('META_TEST_EVENT_CODE', '')
    if test_code:
        payload['test_event_code'] = test_code
    try:
        _requests.post(_META_API_URL, params={'access_token': token}, json=payload, timeout=5)
    except Exception as e:
        current_app.logger.warning(f'[meta_capi] {e}')

# Mensal: R$99,90/mês sem fidelidade
# Anual:  R$990 (12x de R$82,50) com fidelidade de 12 meses
# Teste:  7 dias grátis sem cartão (plan='trial')
DIAS_TESTE = 7
# Filial: R$69,90/mês ou R$690/ano (12x R$57,50), paga pelo dono dentro do sistema
PRECO_FILIAL = {'mensal': 69.90, 'anual': 690.00}
PLANOS = {
    'mensal': {
        'nome': 'Vendix Mensal',
        'valor_mensal': 99.90,
        'frequencia': 1,
        'dias': 30,
        'tipo': 'assinatura',   # cobrança recorrente via preapproval
    },
    'anual': {
        'nome': 'Vendix Anual',
        'valor_total': 990.00,
        'dias': 365,
        'tipo': 'avista',       # pagamento único via Checkout Pro
    },
}


def _make_slug(store_name):
    from sqlalchemy import func
    base = unicodedata.normalize('NFKD', store_name).encode('ascii', 'ignore').decode()
    base = re.sub(r'[^a-z0-9]+', '-', base.lower()).strip('-') or 'loja'
    slug, n = base, 1
    # Evita colisão direta E de alias sem hífens (whiskeriado-ninho vs whiskeria-do-ninho)
    while Tenant.query.filter(
        (Tenant.slug == slug) |
        (func.replace(Tenant.slug, '-', '') == slug.replace('-', ''))
    ).first():
        slug = f'{base}-{n}'; n += 1
    return slug


def _criar_conta(pending, preapproval_id=None):
    if pending.status == 'created':
        return
    slug = _make_slug(pending.store_name)
    dias = PLANOS.get(pending.plano, PLANOS['mensal'])['dias']
    tenant = Tenant(
        slug=slug,
        store_name=pending.store_name,
        email=pending.email,
        plan=pending.plano,
        status='active',
        expires_at=datetime.now() + timedelta(days=dias),
        preapproval_id=preapproval_id,
        payment_id=pending.payment_id,
        paid_at=datetime.now(),
        profile_complete=False,
        phone=pending.phone,
        settings='{"origem": "site"}',
    )
    db.session.add(tenant)
    db.session.flush()
    from app.seed import seed_categorias_nativas
    seed_categorias_nativas(tenant.id)
    user = User(
        tenant_id=tenant.id,
        username='admin',
        email=pending.email,
        display_name=pending.store_name,
        role='admin',
        password_hash=pending.password_hash,
    )
    db.session.add(user)
    pending.status = 'created'
    db.session.commit()
    valor = PLANOS.get(pending.plano, PLANOS['mensal']).get('valor_total') or \
            PLANOS.get(pending.plano, PLANOS['mensal']).get('valor_mensal')
    _send_meta_event('Purchase', email=pending.email, value=valor, content_name=pending.plano,
                     event_id=f'compra-{tenant.id}')


def _pagamento_filial(ext_ref, payment_id, valor):
    """Aplica um pagamento de filial. Idempotente pelo id do pagamento (Pagamento.mp_payment_id)."""
    from app.models.pagamento import Pagamento
    if Pagamento.query.filter_by(mp_payment_id=payment_id).first():
        return
    if ext_ref.startswith('filialrenova_'):
        _, filial_id, plano = ext_ref.split('_')
        filial = Tenant.query.get(int(filial_id))
        if not filial or not filial.matriz_id:
            return
        base = filial.expires_at if filial.expires_at and filial.expires_at > datetime.now() else datetime.now()
        filial.expires_at = base + timedelta(days=365 if plano == 'anual' else 30)
        filial.plan = plano
        filial.status = 'active'
    else:
        pending = PendingRegistration.query.get(int(ext_ref.split('_')[1]))
        if not pending or pending.status != 'filial':
            return
        matriz = Tenant.query.filter_by(email=pending.email).first()
        if not matriz or matriz.matriz_id:
            return
        from app.routes.empresa import criar_filial
        plano = 'anual' if pending.plano == 'filial_anual' else 'mensal'
        filial = criar_filial(matriz, pending.store_name, pending.password_hash == 'copiar',
                              plano=plano, dias=365 if plano == 'anual' else 30)
        pending.status = 'created'
    db.session.add(Pagamento(tenant_id=filial.id, valor=float(valor or PRECO_FILIAL[plano]), plano=plano,
                             mp_payment_id=payment_id, observacao='Filial paga pelo dono no sistema'))
    db.session.commit()


def _ativar_mensal(pending, preapproval_id):
    """Conta em teste assinou o mensal: vira 'mensal'. Os 30 dias entram pelo pagamento."""
    tenant = Tenant.query.filter_by(email=pending.email).first()
    if tenant:
        tenant.plan = 'mensal'
        tenant.status = 'active'
        tenant.subscription_cancelled = False
        if preapproval_id:
            tenant.preapproval_id = preapproval_id
    pending.status = 'created'
    db.session.commit()


def _renovar_conta(pending):
    """Renova a data de expiração quando um pagamento recorrente é confirmado."""
    tenant = Tenant.query.filter_by(email=pending.email).first()
    if not tenant:
        return
    dias = PLANOS.get(pending.plano, PLANOS['mensal'])['dias']
    agora = datetime.now()
    base = tenant.expires_at if tenant.expires_at and tenant.expires_at > agora else agora
    tenant.expires_at = base + timedelta(days=dias)
    tenant.status = 'active'
    db.session.commit()


@register_bp.route('/', methods=['GET'])
def form():
    plano = request.args.get('plano', 'mensal')
    return render_template('register/assinar.html', plano=plano)


def _registrar_pagamento_mp(pay):
    """Guarda o pagamento aprovado do Mercado Pago em Pagamento (aparece no Faturamento do master).
    Idempotente pelo id do pagamento. Nunca derruba o webhook."""
    try:
        from app.models.pagamento import Pagamento
        mp_id = str(pay.get('id') or '')
        if not mp_id or Pagamento.query.filter_by(mp_payment_id=mp_id).first():
            return
        ext_ref = str(pay.get('external_reference') or '')
        tenant, plano = None, 'mensal'
        if ext_ref.startswith('mes_') or ext_ref.startswith('upgrade_'):
            try:
                tenant = Tenant.query.get(int(ext_ref.split('_')[1]))
            except (IndexError, ValueError):
                tenant = None
            plano = 'anual' if ext_ref.startswith('upgrade_') else 'mensal'
        elif ext_ref.isdigit():
            pend = PendingRegistration.query.get(int(ext_ref))
            if pend:
                plano = pend.plano or 'mensal'
                tenant = Tenant.query.filter_by(email=pend.email).first()
        if not tenant:
            return
        dt = pay.get('date_approved')
        try:
            paid_dt = datetime.fromisoformat(str(dt)[:19]) if dt else datetime.now()
        except ValueError:
            paid_dt = datetime.now()
        db.session.add(Pagamento(tenant_id=tenant.id, valor=float(pay.get('transaction_amount') or 0),
                                 plano=plano, paid_at=paid_dt, mp_payment_id=mp_id,
                                 observacao='MP (webhook)'))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'[webhook registrar pagamento] {e}')


def _whatsapp(valor):
    """WhatsApp com DDD (10-11 dígitos) formatado; None se inválido."""
    d = ''.join(ch for ch in (valor or '') if ch.isdigit())
    if d.startswith('55') and len(d) in (12, 13):
        d = d[2:]
    if len(d) != 11 or d[2] != '9' or d[0] == '0':   # celular: DDD + 9 dígitos
        return None
    return f'({d[:2]}) {d[2:-4]}-{d[-4:]}'


@register_bp.route('/teste', methods=['POST'])
@csrf.exempt
@limiter.limit("3 per minute; 10 per hour")
def teste():
    """Cria a conta em teste grátis (7 dias, sem cartão) e já entra no sistema."""
    from werkzeug.security import generate_password_hash
    from flask_login import login_user
    store_name = request.form.get('store_name', '').strip()
    email      = request.form.get('email', '').strip().lower()
    senha      = request.form.get('senha', '').strip()
    whatsapp   = _whatsapp(request.form.get('whatsapp'))
    if not store_name or not email or len(senha) < 8 or '@' not in email:
        return jsonify({'error': 'Preencha todos os campos. Senha mínima: 8 caracteres.'}), 400
    if not whatsapp:
        return jsonify({'error': 'Informe o WhatsApp com DDD e 9 dígitos (ex.: (11) 99999-9999).'}), 400
    if Tenant.query.filter_by(email=email).first():
        return jsonify({'error': 'E-mail já cadastrado. Acesse o sistema para entrar.'}), 400
    tenant = Tenant(
        slug=_make_slug(store_name), store_name=store_name, email=email,
        plan='trial', status='active',
        expires_at=datetime.now() + timedelta(days=DIAS_TESTE),
        profile_complete=False,
        phone=whatsapp,
        settings='{"origem": "site"}',
    )
    db.session.add(tenant)
    db.session.flush()
    from app.seed import seed_categorias_nativas
    seed_categorias_nativas(tenant.id)
    user = User(tenant_id=tenant.id, username='admin', email=email,
                display_name=store_name, role='admin',
                password_hash=generate_password_hash(senha))
    db.session.add(user)
    db.session.commit()
    eid = f'teste-{tenant.id}'
    _send_meta_event('StartTrial', email=email, value=0, content_name='trial',
                     client_ip=request.remote_addr, user_agent=request.headers.get('User-Agent'), event_id=eid)
    login_user(user)
    return jsonify({'redirect': '/', 'event_id': eid})


@register_bp.route('/checkout', methods=['POST'])
@csrf.exempt
@limiter.limit("5 per minute; 20 per hour")
def checkout():
    store_name = request.form.get('store_name', '').strip()
    email      = request.form.get('email', '').strip().lower()
    senha      = request.form.get('senha', '').strip()
    plano      = request.form.get('plano', 'mensal')
    whatsapp   = _whatsapp(request.form.get('whatsapp'))

    if not store_name or not email or len(senha) < 8:
        return jsonify({'error': 'Preencha todos os campos. Senha mínima: 8 caracteres.'}), 400
    if not whatsapp:
        return jsonify({'error': 'Informe o WhatsApp com DDD e 9 dígitos (ex.: (11) 99999-9999).'}), 400
    if plano not in PLANOS:
        return jsonify({'error': 'Plano inválido.'}), 400
    if Tenant.query.filter_by(email=email).first():
        return jsonify({'error': 'E-mail já cadastrado. Acesse o sistema para entrar.'}), 400

    valor = PLANOS[plano].get('valor_total') or PLANOS[plano].get('valor_mensal')
    _send_meta_event('InitiateCheckout', email=email, value=valor, content_name=plano,
                     client_ip=request.remote_addr,
                     user_agent=request.headers.get('User-Agent'),
                     event_id=(request.form.get('meta_event_id') or '')[:64] or None)

    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return jsonify({'error': 'Pagamento indisponível no momento.'}), 500

    from werkzeug.security import generate_password_hash
    pending = PendingRegistration(
        store_name    = store_name,
        email         = email,
        password_hash = generate_password_hash(senha),
        plano         = plano,
        phone         = whatsapp,
    )
    db.session.add(pending)
    db.session.flush()

    import mercadopago
    sdk = mercadopago.SDK(access_token)
    plano_info = PLANOS[plano]
    base_url = os.environ.get('APP_BASE_URL', 'https://vendixapp.com.br')

    if plano_info['tipo'] == 'assinatura':
        # Mensal: assinatura recorrente via Preapproval
        payload = {
            'reason': plano_info['nome'],
            'external_reference': str(pending.id),
            'payer_email': email,
            'auto_recurring': {
                'frequency': plano_info['frequencia'],
                'frequency_type': 'months',
                'transaction_amount': plano_info['valor_mensal'],
                'currency_id': 'BRL',
            },
            'back_url': f'{base_url}/assinar/sucesso',
            'status': 'pending',
            'notification_url': f'{base_url}/assinar/webhook',
        }
        result = sdk.preapproval().create(payload)
        if result['status'] not in (200, 201):
            db.session.rollback()
            current_app.logger.error(f'[MP preapproval] {result}')
            return jsonify({'error': 'Erro ao criar assinatura. Tente novamente.'}), 500
        pending.preference_id = result['response']['id']
        db.session.commit()
        return jsonify({'redirect': result['response']['init_point'], 'pending_id': pending.id})

    else:
        # Anual: pagamento único via Checkout Pro
        payload = {
            'items': [{
                'title': plano_info['nome'] + ' — Vendix',
                'quantity': 1,
                'unit_price': plano_info['valor_total'],
                'currency_id': 'BRL',
            }],
            'payer': {'email': email},
            'back_urls': {
                'success': f'{base_url}/assinar/sucesso',
                'failure': f'{base_url}/assinar/falha',
                'pending': f'{base_url}/assinar/pendente',
            },
            'auto_return': 'approved',
            'external_reference': str(pending.id),
            'notification_url': f'{base_url}/assinar/webhook',
            'statement_descriptor': 'VENDIX',
            'payment_methods': {
                'installments': 1 if plano_info['valor_total'] < 100 else 12,
                'default_installments': 1 if plano_info['valor_total'] < 100 else 12,
            },
        }
        try:
            result = sdk.preference().create(payload)
        except Exception as e:
            db.session.rollback()
            current_app.logger.error(f'[MP preference exception] {e}')
            return jsonify({'error': 'Erro ao conectar ao gateway de pagamento. Tente novamente.'}), 500
        if result['status'] not in (200, 201):
            db.session.rollback()
            current_app.logger.error(f'[MP preference] {result}')
            return jsonify({'error': 'Erro ao criar pagamento. Tente novamente.'}), 500
        pending.preference_id = result['response']['id']
        db.session.commit()
        return jsonify({'redirect': result['response']['init_point'], 'pending_id': pending.id})


def _verificar_assinatura_mp(request):
    """Verifica a assinatura HMAC-SHA256 do webhook do MercadoPago.
    Retorna True se válida ou se MP_WEBHOOK_SECRET não estiver configurado (modo legado).
    """
    import hmac, hashlib
    secret = os.environ.get('MP_WEBHOOK_SECRET', '')
    if not secret:
        return True  # sem secret configurado, aceita (legado)

    sig_header = request.headers.get('x-signature', '')
    req_id     = request.headers.get('x-request-id', '')
    data_id    = (request.get_json(silent=True) or {}).get('data', {}).get('id', '') or request.args.get('id', '')

    # Extrai ts e v1 do header "ts=...,v1=..."
    ts = v1 = ''
    for part in sig_header.split(','):
        part = part.strip()
        if part.startswith('ts='):
            ts = part[3:]
        elif part.startswith('v1='):
            v1 = part[3:]

    if not ts or not v1:
        return False

    # Monta a string de validação conforme documentação do MP
    manifest = f'id:{data_id};request-id:{req_id};ts:{ts};'
    expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, v1)


@register_bp.route('/webhook', methods=['POST'])
@csrf.exempt
def webhook():
    if not _verificar_assinatura_mp(request):
        return jsonify({'error': 'Assinatura inválida'}), 401

    data  = request.get_json(silent=True) or {}
    topic = data.get('type') or request.args.get('topic', '')
    resource_id = (data.get('data') or {}).get('id') or request.args.get('id')

    if not resource_id:
        return '', 200

    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return '', 200

    try:
        import mercadopago
        sdk = mercadopago.SDK(access_token)

        if topic == 'preapproval':
            # Assinatura mensal autorizada → cria conta (novo cliente)
            resp = sdk.preapproval().get(resource_id)
            if resp['status'] != 200:
                return '', 200
            pa = resp['response']
            if pa.get('status') != 'authorized':
                return '', 200
            ext_ref = pa.get('external_reference')
            if not ext_ref:
                return '', 200
            pending = PendingRegistration.query.get(int(ext_ref))
            if pending and pending.status == 'pending':
                pending.payment_id = str(resource_id)
                _criar_conta(pending, preapproval_id=str(resource_id))
            elif pending and pending.status == 'ativacao':
                _ativar_mensal(pending, str(resource_id))

        elif topic == 'payment':
            resp = sdk.payment().get(resource_id)
            if resp['status'] != 200:
                return '', 200
            p = resp['response']
            if p.get('status') != 'approved':
                return '', 200
            ext_ref = p.get('external_reference') or ''
            if not ext_ref:
                return '', 200

            # Filial nova ou renovação de filial (paga pelo dono no sistema)
            if ext_ref.startswith('filial_') or ext_ref.startswith('filialrenova_'):
                try:
                    _pagamento_filial(ext_ref, str(resource_id), p.get('transaction_amount'))
                except Exception as e:
                    db.session.rollback()
                    current_app.logger.error(f'[webhook filial] {e}')
                return '', 200

            # Pagamento avulso de 1 mês (Pix): +30 dias, sem cobrança automática
            if ext_ref.startswith('mes_'):
                try:
                    tenant = Tenant.query.get(int(ext_ref.split('_')[1]))
                    if tenant and tenant.payment_id != str(resource_id):
                        if tenant.plan == 'trial':
                            tenant.plan = 'mensal'
                        tenant.status = 'active'
                        tenant.subscription_cancelled = False
                        base = tenant.expires_at if tenant.expires_at and tenant.expires_at > datetime.now() else datetime.now()
                        tenant.expires_at = base + timedelta(days=30)
                        tenant.payment_id = str(resource_id)
                        tenant.paid_at = datetime.now()
                        db.session.commit()
                except Exception as e:
                    current_app.logger.error(f'[webhook mes] {e}')
                _registrar_pagamento_mp(p)
                return '', 200

            # Upgrade de mensal para anual (cliente já existente)
            if ext_ref.startswith('upgrade_'):
                try:
                    tenant_id = int(ext_ref.split('_')[1])
                    tenant = Tenant.query.get(tenant_id)
                    if tenant and tenant.payment_id != str(resource_id):
                        tenant.plan = 'anual'
                        tenant.payment_id = str(resource_id)
                        tenant.paid_at = datetime.now()
                        tenant.subscription_cancelled = False
                        tenant.status = 'active'
                        base = tenant.expires_at if tenant.expires_at and tenant.expires_at > datetime.now() else datetime.now()
                        tenant.expires_at = base + timedelta(days=365)
                        tenant.preapproval_id = None
                        db.session.commit()
                except Exception as e:
                    current_app.logger.error(f'[webhook upgrade] {e}')
                _registrar_pagamento_mp(p)
                return '', 200

            try:
                pending = PendingRegistration.query.get(int(ext_ref))
            except Exception:
                pending = None
            if not pending:
                return '', 200
            if pending.status == 'ativacao':
                # 1ª cobrança da conta em teste chegou antes do aviso da assinatura
                _ativar_mensal(pending, None)
            if pending.status == 'pending':
                # Pagamento único (anual) → cria conta
                pending.payment_id = str(resource_id)
                _criar_conta(pending)
            elif pending.status == 'created':
                # Cobrança recorrente (mensal) → renova e guarda o pagamento (para estorno)
                tenant = Tenant.query.filter_by(email=pending.email).first()
                if tenant and tenant.payment_id == str(resource_id):
                    return '', 200  # aviso repetido do mesmo pagamento
                # 1ª cobrança de conta nova: os 30 dias já vieram na criação (payment_id ainda é o da assinatura)
                primeira = bool(tenant and tenant.preapproval_id and tenant.payment_id == tenant.preapproval_id)
                if tenant:
                    tenant.payment_id = str(resource_id)
                    tenant.paid_at = datetime.now()
                    db.session.commit()
                if not primeira:
                    _renovar_conta(pending)
            _registrar_pagamento_mp(p)

    except Exception as e:
        current_app.logger.error(f'[webhook MP] {e}')

    return '', 200


@register_bp.route('/sucesso')
def sucesso():
    preapproval_id = request.args.get('preapproval_id')   # plano mensal
    collection_id  = request.args.get('collection_id')    # plano anual
    ext_ref        = request.args.get('external_reference')
    status         = request.args.get('status', '')
    pending        = None
    tenant         = None

    if ext_ref:
        try:
            pending = PendingRegistration.query.get(int(ext_ref))
        except Exception:
            pass

    # Fallback caso o webhook ainda não tenha chegado
    if pending and pending.status == 'pending':
        access_token = os.environ.get('MP_ACCESS_TOKEN', '')
        if access_token:
            try:
                import mercadopago
                sdk = mercadopago.SDK(access_token)

                if preapproval_id:
                    # Plano mensal: verifica preapproval
                    resp = sdk.preapproval().get(preapproval_id)
                    if resp['status'] == 200 and resp['response'].get('status') == 'authorized':
                        if resp['response'].get('external_reference') != str(pending.id):
                            current_app.logger.warning(
                                f'[sucesso] preapproval external_reference inválido: '
                                f'esperado {pending.id}, recebido {resp["response"].get("external_reference")}'
                            )
                        else:
                            pending.payment_id = preapproval_id
                            _criar_conta(pending, preapproval_id=preapproval_id)

                elif collection_id and status == 'approved':
                    # Plano anual: verifica payment
                    resp = sdk.payment().get(collection_id)
                    if resp['status'] == 200 and resp['response'].get('status') == 'approved':
                        if resp['response'].get('external_reference') != str(pending.id):
                            current_app.logger.warning(
                                f'[sucesso] payment external_reference inválido: '
                                f'esperado {pending.id}, recebido {resp["response"].get("external_reference")}'
                            )
                        else:
                            pending.payment_id = collection_id
                            _criar_conta(pending)

            except Exception as e:
                current_app.logger.error(f'[sucesso] {e}')
                db.session.rollback()

    if pending and pending.status == 'created':
        tenant = Tenant.query.filter_by(email=pending.email).first()

    return render_template('register/sucesso.html', pending=pending, tenant=tenant, status=status)


@register_bp.route('/status/<int:pending_id>')
def status(pending_id):
    pending = PendingRegistration.query.get_or_404(pending_id)
    return jsonify({'status': pending.status})


@register_bp.route('/falha')
def falha():
    return render_template('register/sucesso.html', pending=None, tenant=None, status='failure')


@register_bp.route('/pendente')
def pendente():
    return render_template('register/sucesso.html', pending=None, tenant=None, status='pending')

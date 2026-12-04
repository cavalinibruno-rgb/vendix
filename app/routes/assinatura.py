from flask import Blueprint, render_template, request, jsonify, redirect, url_for, flash, session, current_app
from flask_login import login_required, current_user
from app import db
from app.models.tenant import Tenant
from datetime import datetime, timedelta
import os
import logging

assinatura_bp = Blueprint('assinatura', __name__, url_prefix='/minha-assinatura')


@assinatura_bp.route('/')
@login_required
def index():
    if current_user.is_employee:
        return redirect(url_for('dashboard.index'))
    tenant = current_user.tenant
    aguardando_upgrade = session.pop('upgrade_pending_id', None)
    dentro_garantia = _dentro_garantia(tenant)
    return render_template('assinatura/index.html', tenant=tenant,
                           aguardando_upgrade=aguardando_upgrade,
                           dentro_garantia=dentro_garantia)


def _dentro_garantia(tenant):
    """7 dias contados do último pagamento (contas antigas sem paid_at: do cadastro). Teste grátis não tem o que estornar."""
    if tenant.plan == 'trial':
        return False
    ref = tenant.paid_at or tenant.created_at
    return bool(ref) and (datetime.now() - ref) <= timedelta(days=7)


@assinatura_bp.route('/cancelar', methods=['POST'])
@login_required
def cancelar():
    if current_user.is_employee:
        return redirect(url_for('dashboard.index'))
    tenant = current_user.tenant

    dentro_garantia = _dentro_garantia(tenant)
    reembolsado = False

    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if access_token:
        try:
            import mercadopago
            sdk = mercadopago.SDK(access_token)

            if tenant.preapproval_id:
                sdk.preapproval().update(tenant.preapproval_id, {'status': 'cancelled'})

            if dentro_garantia and tenant.payment_id:
                result = sdk.refund().create(tenant.payment_id)
                if result.get('status') in (200, 201):
                    reembolsado = True
                else:
                    logging.error(f'[estorno] tenant={tenant.id} payment={tenant.payment_id} {result}')

        except Exception as e:
            logging.error(f'[cancelar assinatura] {e}')

    tenant.preapproval_id = None
    tenant.subscription_cancelled = True
    if dentro_garantia:
        tenant.status = 'suspended'

    db.session.commit()

    if dentro_garantia and reembolsado:
        flash('Assinatura cancelada e reembolso processado. O valor será estornado em até 10 dias úteis.', 'success')
    elif dentro_garantia:
        flash('Assinatura cancelada dentro do período de garantia. Entre em contato conosco para o reembolso.', 'warning')
    else:
        flash('Assinatura cancelada. Seu acesso permanece ativo até o vencimento.', 'warning')
    return redirect(url_for('assinatura.index'))


@assinatura_bp.route('/upgrade-anual', methods=['POST'])
@login_required
def upgrade_anual():
    if current_user.is_employee:
        return jsonify({'error': 'Sem permissão.'}), 403
    tenant = current_user.tenant

    if tenant.plan == 'anual':
        return jsonify({'error': 'Você já está no plano anual.'}), 400

    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return jsonify({'error': 'Pagamento indisponível no momento.'}), 500

    import mercadopago
    sdk = mercadopago.SDK(access_token)
    base_url = os.environ.get('APP_BASE_URL', 'https://vendixapp.com.br')

    # Cria preferência de pagamento para upgrade anual
    payload = {
        'items': [{
            'title': 'Vendix Anual — Upgrade',
            'quantity': 1,
            'unit_price': 990.00,
            'currency_id': 'BRL',
        }],
        'payer': {'email': tenant.email},
        'back_urls': {
            'success': f'{base_url}/minha-assinatura/upgrade-sucesso',
            'failure': f'{base_url}/minha-assinatura/',
            'pending': f'{base_url}/minha-assinatura/',
        },
        'auto_return': 'approved',
        'external_reference': f'upgrade_{tenant.id}',
        'notification_url': f'{base_url}/assinar/webhook',
        'statement_descriptor': 'VENDIX',
        'payment_methods': {
            'installments': 12,
            'default_installments': 12,
        },
    }
    result = sdk.preference().create(payload)
    if result['status'] not in (200, 201):
        return jsonify({'error': 'Erro ao criar pagamento. Tente novamente.'}), 500

    # Cancela preapproval mensal antes de redirecionar
    if tenant.preapproval_id:
        try:
            sdk.preapproval().update(tenant.preapproval_id, {'status': 'cancelled'})
            tenant.preapproval_id = None
            db.session.commit()
        except Exception:
            pass

    return jsonify({'redirect': result['response']['init_point']})


@assinatura_bp.route('/assinar-mensal', methods=['POST'])
@login_required
def assinar_mensal():
    """Conta em teste (ou vencida) assina o plano mensal recorrente."""
    if current_user.is_employee:
        return jsonify({'error': 'Sem permissão.'}), 403
    tenant = current_user.tenant
    if tenant.plan == 'mensal' and tenant.preapproval_id and tenant.is_active:
        return jsonify({'error': 'Você já tem a assinatura mensal ativa.'}), 400
    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return jsonify({'error': 'Pagamento indisponível no momento.'}), 500
    from app.models.pending_registration import PendingRegistration
    from app.routes.register import PLANOS
    pending = PendingRegistration(store_name=tenant.store_name, email=tenant.email,
                                  password_hash='-', plano='mensal', status='ativacao')
    db.session.add(pending)
    db.session.flush()
    import mercadopago
    sdk = mercadopago.SDK(access_token)
    base_url = os.environ.get('APP_BASE_URL', 'https://vendixapp.com.br')
    result = sdk.preapproval().create({
        'reason': PLANOS['mensal']['nome'],
        'external_reference': str(pending.id),
        'payer_email': tenant.email,
        'auto_recurring': {'frequency': 1, 'frequency_type': 'months',
                           'transaction_amount': PLANOS['mensal']['valor_mensal'],
                           'currency_id': 'BRL'},
        'back_url': f'{base_url}/minha-assinatura/',
        'status': 'pending',
        'notification_url': f'{base_url}/assinar/webhook',
    })
    if result['status'] not in (200, 201):
        db.session.rollback()
        return jsonify({'error': 'Erro ao criar assinatura. Tente novamente.'}), 500
    pending.preference_id = result['response']['id']
    db.session.commit()
    return jsonify({'redirect': result['response']['init_point']})


@assinatura_bp.route('/pagar-mes', methods=['POST'])
@login_required
def pagar_mes():
    """Pagamento avulso de 1 mês (Pix ou cartão à vista): libera 30 dias, sem cobrança automática."""
    if current_user.is_employee:
        return jsonify({'error': 'Sem permissão.'}), 403
    tenant = current_user.tenant
    if tenant.preapproval_id and tenant.is_active:
        return jsonify({'error': 'Sua assinatura já é cobrada automaticamente no cartão.'}), 400
    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return jsonify({'error': 'Pagamento indisponível no momento.'}), 500
    from app.routes.register import PLANOS
    import mercadopago
    sdk = mercadopago.SDK(access_token)
    base_url = os.environ.get('APP_BASE_URL', 'https://vendixapp.com.br')
    result = sdk.preference().create({
        'items': [{'title': 'Vendix Mensal — 30 dias', 'quantity': 1,
                   'unit_price': PLANOS['mensal']['valor_mensal'], 'currency_id': 'BRL'}],
        'payer': {'email': tenant.email},
        'back_urls': {'success': f'{base_url}/minha-assinatura/',
                      'failure': f'{base_url}/minha-assinatura/',
                      'pending': f'{base_url}/minha-assinatura/'},
        'auto_return': 'approved',
        'external_reference': f'mes_{tenant.id}',
        'notification_url': f'{base_url}/assinar/webhook',
        'statement_descriptor': 'VENDIX',
        'payment_methods': {'installments': 1},
    })
    if result['status'] not in (200, 201):
        return jsonify({'error': 'Erro ao criar pagamento. Tente novamente.'}), 500
    return jsonify({'redirect': result['response']['init_point']})


@assinatura_bp.route('/pix/<tipo>', methods=['POST'])
@login_required
def gerar_pix(tipo):
    """Gera o Pix direto (QR + copia e cola) sem abrir o Mercado Pago: sem conta e sem login."""
    if current_user.is_employee:
        return jsonify({'error': 'Sem permissão.'}), 403
    if tipo not in ('mes', 'anual'):
        return jsonify({'error': 'Plano inválido.'}), 400
    tenant = current_user.tenant
    if tipo == 'mes' and tenant.preapproval_id and tenant.is_active:
        return jsonify({'error': 'Sua assinatura já é cobrada automaticamente no cartão.'}), 400
    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        return jsonify({'error': 'Pagamento indisponível no momento.'}), 500
    from app.routes.register import PLANOS
    valor = PLANOS['mensal']['valor_mensal'] if tipo == 'mes' else PLANOS['anual']['valor_total']
    base_url = os.environ.get('APP_BASE_URL', 'https://vendixapp.com.br')
    import mercadopago
    sdk = mercadopago.SDK(access_token)
    try:
        result = sdk.payment().create({
            'transaction_amount': float(valor),
            'description': 'Vendix Mensal — 30 dias' if tipo == 'mes' else 'Vendix Anual — 12 meses',
            'payment_method_id': 'pix',
            'payer': {'email': tenant.email},
            'external_reference': f'mes_{tenant.id}' if tipo == 'mes' else f'upgrade_{tenant.id}',
            'notification_url': f'{base_url}/assinar/webhook',
        })
        td = result['response']['point_of_interaction']['transaction_data']
        return jsonify({'qr': td['qr_code'], 'img': td['qr_code_base64'], 'valor': valor})
    except Exception as e:
        current_app.logger.error(f'[pix assinatura] {e} {locals().get("result")}')
        return jsonify({'error': 'Não foi possível gerar o Pix agora. Tente novamente ou pague no cartão.'}), 500


@assinatura_bp.route('/upgrade-sucesso')
@login_required
def upgrade_sucesso():
    # O webhook já atualizou o tenant. Só confirma na tela.
    tenant = current_user.tenant
    # Tenta confirmar manualmente se o webhook ainda não chegou
    payment_id = request.args.get('collection_id') or request.args.get('payment_id')
    if payment_id and tenant.payment_id != str(payment_id):
        access_token = os.environ.get('MP_ACCESS_TOKEN', '')
        if access_token:
            try:
                import mercadopago
                sdk = mercadopago.SDK(access_token)
                resp = sdk.payment().get(payment_id)
                if resp['status'] == 200 and resp['response'].get('status') == 'approved':
                    tenant.plan = 'anual'
                    tenant.status = 'active'
                    base = tenant.expires_at if tenant.expires_at and tenant.expires_at > datetime.now() else datetime.now()
                    tenant.expires_at = base + timedelta(days=365)
                    tenant.preapproval_id = None
                    tenant.payment_id = str(payment_id)
                    tenant.paid_at = datetime.now()
                    db.session.commit()
            except Exception:
                pass
    flash('Upgrade para o plano Anual realizado com sucesso! 🥃', 'success')
    return redirect(url_for('assinatura.index'))


@assinatura_bp.route('/status-upgrade')
@login_required
def status_upgrade():
    tenant = current_user.tenant
    return jsonify({'plan': tenant.plan, 'status': tenant.status, 'ativo': tenant.is_active,
                    'expira': tenant.expires_at.isoformat() if tenant.expires_at else None})

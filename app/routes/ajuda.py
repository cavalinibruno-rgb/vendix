"""Central de Ajuda e primeiro acesso guiado."""
from flask import Blueprint, render_template, redirect, url_for, request
from flask_login import login_required, current_user
from app import db

ajuda_bp = Blueprint('ajuda', __name__, url_prefix='/ajuda')


@ajuda_bp.route('/')
@login_required
def index():
    return render_template('ajuda/index.html')


def _dono_tenant():
    if not current_user.is_authenticated or current_user.is_master or current_user.is_employee:
        return None
    return current_user.tenant


def passos_guia():
    """Passos do primeiro acesso, marcados sozinhos conforme o cliente usa o sistema.
    None quando não deve aparecer (funcionário, já concluído ou ocultado)."""
    tenant = _dono_tenant()
    if tenant is None:
        return None
    from datetime import datetime
    # Só contas novas (criadas a partir do lançamento do guia); filiais e clientes antigos ficam de fora
    if tenant.is_filial or not tenant.created_at or tenant.created_at < datetime(2026, 12, 4):
        return None
    cfg = tenant.get_settings()
    if cfg.get('guia_ocultar'):
        return None
    from app.models.product import Product
    from app.models.cash import CashRegister
    from app.models.sale import Sale
    tid = tenant.id
    tem_produto = db.session.query(Product.id).filter_by(tenant_id=tid).first() is not None
    tem_caixa = db.session.query(CashRegister.id).filter_by(tenant_id=tid).first() is not None
    tem_venda = db.session.query(Sale.id).filter_by(tenant_id=tid).first() is not None
    fechou = db.session.query(CashRegister.id).filter_by(tenant_id=tid, status='closed').first() is not None
    passos = [
        {'feito': tem_produto, 'titulo': 'Cadastre seu primeiro produto',
         'texto': 'Vende em pack ou caixa? Crie o pack junto com a unidade, no mesmo cadastro: assim o estoque fica unificado.',
         'url': url_for('products.novo', guia=1), 'botao': 'Cadastrar produto'},
        {'feito': tem_caixa, 'titulo': 'Abra o caixa',
         'texto': 'Informe o troco da gaveta. Quando pedir usuário e senha, use o usuário admin e a mesma senha do seu login.',
         'url': url_for('cash.index'), 'botao': 'Abrir caixa'},
        {'feito': tem_venda, 'titulo': 'Faça sua primeira venda',
         'texto': 'Toque nos produtos, escolha a forma de pagamento e finalize. Use o 🧊 no item para cobrar gelado.',
         'url': url_for('sales.nova'), 'botao': 'Nova venda'},
        {'feito': bool(cfg.get('guia_link_visto')), 'titulo': 'Conheça seu link de pedidos',
         'texto': 'Seus clientes pedem pelo celular, sem comissão. Atenção: o link só fica online com o caixa aberto. Mande o link no WhatsApp e no Instagram.',
         'url': url_for('ajuda.ver_link'), 'botao': 'Ver meu link', 'nova_aba': True},
        {'feito': fechou, 'titulo': 'Feche o caixa no fim do dia',
         'texto': 'O sistema confere Pix, cartão e dinheiro e mostra se faltou ou sobrou.',
         'url': url_for('cash.index'), 'botao': 'Ir ao caixa'},
    ]
    if all(p['feito'] for p in passos):
        return None
    return passos


@ajuda_bp.route('/guia/link')
@login_required
def ver_link():
    tenant = _dono_tenant() or current_user.tenant
    if _dono_tenant():
        cfg = tenant.get_settings(); cfg['guia_link_visto'] = True
        tenant.save_settings(cfg); db.session.commit()
    return redirect(f'https://{tenant.slug}.vendixapp.com.br')


@ajuda_bp.route('/guia/ocultar', methods=['POST'])
@login_required
def ocultar_guia():
    tenant = _dono_tenant()
    if tenant:
        cfg = tenant.get_settings(); cfg['guia_ocultar'] = True
        tenant.save_settings(cfg); db.session.commit()
    return redirect(request.referrer or url_for('dashboard.index'))

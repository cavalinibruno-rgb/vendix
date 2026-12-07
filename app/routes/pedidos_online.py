from flask import Blueprint, render_template, jsonify, request, current_app
from flask_login import login_required, current_user
from app import db
from app.models.pedido_online import PedidoOnline
from app.models.sale import Sale, SaleItem
from app.models.product import Product
from app.models.cash import CashRegister
from app.models.stock import StockMovement
from app.models.combo import ComboItem
from app.estoque import alvo_estoque, faltas_estoque
from app.routes.sales import _custo_efetivo
from datetime import datetime
import json

pedidos_online_bp = Blueprint('pedidos_online', __name__, url_prefix='/pedidos-online')


def tid():
    return current_user.tenant_id

def _user_id():
    # Funcionários (EmployeeLoginProxy, id "e_<n>") não estão na tabela users;
    # colunas FK->users recebem None. A autoria fica nos campos *_name.
    uid = current_user.id
    if isinstance(uid, str) and uid.startswith('e_'):
        return None
    return uid


@pedidos_online_bp.route('/')
@login_required
def index():
    pendentes = (PedidoOnline.query
                 .filter_by(tenant_id=tid(), status='pending')
                 .order_by(PedidoOnline.created_at.asc()).all())
    recentes  = (PedidoOnline.query
                 .filter(PedidoOnline.tenant_id == tid(),
                         PedidoOnline.status != 'pending')
                 .order_by(PedidoOnline.created_at.desc()).limit(50).all())
    return render_template('pedidos_online/index.html',
                           pendentes=pendentes, recentes=recentes)


@pedidos_online_bp.route('/<int:pedido_id>/aceitar', methods=['POST'])
@login_required
def aceitar(pedido_id):
    import traceback
    try:
        # Trava o pedido: dois aparelhos aceitando ao mesmo tempo criavam duas vendas
        # (e baixavam o estoque duas vezes).
        pedido = (PedidoOnline.query.filter_by(id=pedido_id, tenant_id=tid())
                  .with_for_update().populate_existing().first_or_404())
        if pedido.status != 'pending':
            return jsonify({'error': 'Pedido já processado.'}), 400

        # A venda entra no caixa de QUEM ACEITA — o mesmo critério do PDV. Antes, o lojista
        # sem caixa próprio jogava o pedido no primeiro caixa aberto da loja (de outra pessoa).
        from app.routes.sales import _caixa_aberto
        caixa = _caixa_aberto()
        if caixa is None:
            return jsonify({'error': 'Abra o seu caixa antes de aceitar pedidos. '
                                     'A venda entra no caixa de quem aceita.'}), 403
        cashier  = caixa.operator_name or current_user.display_name or current_user.username
        items    = pedido.items

        from app.estoque import travar_estoque, travar_numeracao
        travar_numeracao(tid())
        travar_estoque(tid(), [i.get('product_id') for i in items]
                       + [e.get('product_id') for i in items for e in (i.get('escolhas') or [])])

        # O estoque pode ter acabado entre o pedido e o aceite: não aceita sem estoque
        faltas = faltas_estoque(current_user.tenant,
                                [(i.get('product_id'), i.get('quantity', 0), i.get('name', ''),
                                  i.get('escolhas') or []) for i in items])
        if faltas:
            return jsonify({'error': 'Estoque insuficiente para aceitar:\n• ' + '\n• '.join(faltas)
                            + '\n\nDê entrada no estoque ou recuse o pedido.'}), 409

        # Cria venda
        sale = Sale(
            tenant_id      = tid(),
            customer_id    = None,
            delivery_mode  = 'entrega',
            delivery_fee   = pedido.taxa_entrega,
            subtotal       = pedido.subtotal,
            # cupom do link: o total já vem com o desconto; registra-o para lucro/auditoria
            discount       = max(0.0, round((pedido.subtotal or 0) + (pedido.taxa_entrega or 0)
                                            + (pedido.acrescimo or 0) - (pedido.total or 0), 2)),
            discount_type  = 'value',
            total          = pedido.total,
            payment_method = pedido.payment_method,
            notes          = pedido.notes,
            source         = 'loja',
            cashier_name   = cashier,
            cash_register_id = caixa.id if caixa else None,
        )
        db.session.add(sale)
        db.session.flush()

        # Sequencial por tenant
        last = db.session.query(db.func.max(Sale.sale_number)).filter(
            Sale.tenant_id == tid(), Sale.id != sale.id
        ).scalar() or 0
        sale.sale_number = last + 1

        for i in items:
            qty  = float(i['quantity'])
            pid  = i.get('product_id')
            prod = Product.query.filter_by(id=pid, tenant_id=tid()).first() if pid else None
            # Preserva adicionais e observação do item no nome (SaleItem não tem
            # campo próprio) para aparecerem no recibo/cozinha.
            nome_item = i['name']
            addons_item = i.get('addons') or []
            if addons_item:
                nome_item += ' (+ ' + ', '.join(
                    a['name'] + (' x%d' % a['qty'] if a.get('qty', 1) > 1 else '')
                    for a in addons_item if a.get('name')) + ')'
            if i.get('notes'):
                nome_item += ' — ' + i['notes']
            nome_item = nome_item[:128]
            escolhas = i.get('escolhas') or []
            custo = _custo_efetivo(prod) if prod else 0
            for e in escolhas:     # custo do combo inclui as opções escolhidas
                custo += _custo_efetivo(Product.query.filter_by(id=e.get('product_id'), tenant_id=tid()).first()) * float(e.get('qty') or 1)
            db.session.add(SaleItem(
                sale_id      = sale.id,
                product_id   = pid,
                product_name = nome_item,
                unit_price   = float(i['unit_price']),
                cost_price   = custo,
                quantity     = qty,
                total        = float(i['total']),
                escolhas     = json.dumps(escolhas, ensure_ascii=False) if escolhas else None,
            ))
            if pid and prod:
                from app.estoque import baixar_estoque
                baixar_estoque(prod, qty, tid(), escolhas, f'Pedido Online #{pedido.id}', _user_id(),
                               current_user.display_name or current_user.username)

        pedido.status      = 'accepted'
        pedido.accepted_at = datetime.now()
        pedido.sale_id     = sale.id
        db.session.commit()
        return jsonify({'ok': True, 'sale_id': sale.id})

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f'Erro ao aceitar pedido {pedido_id}: {traceback.format_exc()}')
        return jsonify({'error': 'Erro interno ao processar o pedido. Tente novamente.'}), 500


@pedidos_online_bp.route('/<int:pedido_id>/recusar', methods=['POST'])
@login_required
def recusar(pedido_id):
    pedido = PedidoOnline.query.filter_by(id=pedido_id, tenant_id=tid()).first_or_404()
    if pedido.status != 'pending':
        return jsonify({'error': 'Pedido já processado.'}), 400
    data = request.get_json() or {}
    pedido.status        = 'rejected'
    pedido.rejected_at   = datetime.now()
    pedido.reject_reason = (data.get('reason') or 'Pedido recusado pela loja.').strip()
    db.session.commit()
    return jsonify({'ok': True})


# ── API: contagem de pendentes (para live-stats) ────────
@pedidos_online_bp.route('/api/pendentes')
@login_required
def api_pendentes():
    count = PedidoOnline.query.filter_by(tenant_id=tid(), status='pending').count()
    return jsonify({'count': count})

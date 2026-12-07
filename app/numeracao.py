"""Numeração única por loja para vendas e pedidos do link.

O pedido do link já nasce com o número que vai ser da venda (numero_loja), para o
cliente e a loja verem sempre o mesmo número. Por isso o próximo número considera
as vendas E os pedidos que já reservaram número."""
from app import db


def proximo_numero(tenant_id, excluir_sale_id=None):
    from app.models.sale import Sale
    from app.models.pedido_online import PedidoOnline
    q = db.session.query(db.func.max(Sale.sale_number)).filter(Sale.tenant_id == tenant_id)
    if excluir_sale_id:
        q = q.filter(Sale.id != excluir_sale_id)
    ult_venda = q.scalar() or 0
    ult_ped = db.session.query(db.func.max(PedidoOnline.numero_loja)).filter(
        PedidoOnline.tenant_id == tenant_id).scalar() or 0
    return max(ult_venda, ult_ped) + 1

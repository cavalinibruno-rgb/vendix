"""Preço no cartão.

Modo FIXO (padrão):
  - item gelado com "Preço Gelado Cartão" preenchido -> usa esse preço;
  - item natural com "Preço Cartão" preenchido      -> usa esse preço;
  - itens sem preço de cartão próprio -> preço normal, e a venda soma o
    acréscimo global (Configurações) UMA vez.
Modo PORCENTAGEM: ignora os preços de cartão dos produtos; acréscimo =
  valor da venda (produtos - desconto + entrega) x porcentagem.
"""


def preco_item(p, gelado=False, cartao=False, evento=False):
    """(preço unitário, tem_preco_de_cartao_proprio) de um produto.
    cartao=True só no modo fixo com pagamento em cartão."""
    if evento and (p.sale_price_event or 0) > 0:
        return p.sale_price_event, False
    if gelado and (p.sale_price_cold or 0) > 0:
        if cartao and (p.sale_price_cold_card or 0) > 0:
            return p.sale_price_cold_card, True
        return p.sale_price_cold, False
    if cartao and (getattr(p, 'card_price', 0) or 0) > 0:
        return p.card_price, True
    return p.sale_price, False


def calcular_acrescimo(proprios, global_valor, tipo='fixo', base=0.0):
    """proprios: lista de bool (item tem preço de cartão próprio?)."""
    try:
        g = float(global_valor or 0)
    except (TypeError, ValueError):
        g = 0.0
    if not proprios:
        return 0.0
    if tipo == 'percent':
        from decimal import Decimal, ROUND_HALF_UP   # mesmo arredondamento do Math.round do PDV
        centavos = Decimal(repr(max(float(base or 0), 0) * g)).quantize(Decimal('1'), ROUND_HALF_UP)
        return float(centavos) / 100
    return round(g, 2) if not all(proprios) else 0.0

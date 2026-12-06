"""Acréscimo do cartão.

Regra: produto com acréscimo próprio (card_extra) cobra esse valor por unidade.
Se a venda tiver algum item SEM acréscimo próprio, soma o acréscimo global
(Configurações) UMA vez na venda."""


def calcular_acrescimo(itens, global_valor, tipo='fixo', base=0.0):
    """itens: lista de (card_extra_do_produto_ou_0, quantidade).
    tipo='percent': acréscimo = base (valor da venda) × porcentagem global; ignora o
    acréscimo próprio dos produtos (a porcentagem vale para todos)."""
    try:
        g = float(global_valor or 0)
    except (TypeError, ValueError):
        g = 0.0
    if tipo == 'percent':
        if not itens:
            return 0.0
        from decimal import Decimal, ROUND_HALF_UP   # mesmo arredondamento do Math.round do PDV
        centavos = Decimal(repr(max(float(base or 0), 0) * g)).quantize(Decimal('1'), ROUND_HALF_UP)
        return float(centavos) / 100
    total, usa_global = 0.0, False
    for extra, qty in itens:
        extra = float(extra or 0)
        if extra > 0:
            total += extra * float(qty or 0)
        else:
            usa_global = True
    if usa_global:
        total += g
    return round(total, 2)

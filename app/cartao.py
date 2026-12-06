"""Acréscimo do cartão.

Regra: produto com acréscimo próprio (card_extra) cobra esse valor por unidade.
Se a venda tiver algum item SEM acréscimo próprio, soma o acréscimo global
(Configurações) UMA vez na venda."""


def calcular_acrescimo(itens, global_valor):
    """itens: lista de (card_extra_do_produto_ou_0, quantidade)."""
    try:
        g = float(global_valor or 0)
    except (TypeError, ValueError):
        g = 0.0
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

"""Custo dos produtos montados (lanchonete): ficha técnica (insumos) + componentes de combo.

Regra: custo = soma(insumo.custo x qtd) + soma(componente.custo x qtd).
Quando o custo de um insumo ou produto muda, propaga para tudo que o contém
(lanches -> combos -> combos de combos, e packs)."""
from app import db
from app.models.product import Product
from app.models.combo import ComboItem
from app.models.ingredient import ProductIngredient


def custo_montado(product_id):
    """Custo pela composição, ou None se o produto não tem insumos nem componentes."""
    ings = ProductIngredient.query.filter_by(product_id=product_id).all()
    comps = ComboItem.query.filter_by(combo_id=product_id).all()
    if not ings and not comps:
        return None
    total = sum((pi.ingredient.cost_price or 0) * (pi.quantity or 0) for pi in ings if pi.ingredient)
    total += sum((ci.component.cost_price or 0) * (ci.quantity or 0) for ci in comps if ci.component)
    return round(total, 2)


def recalcular(product_ids):
    """Recalcula os produtos dados e propaga para cima (combos que os contêm e packs)."""
    db.session.flush()
    fila, vistos = list(product_ids), set()
    while fila:
        pid = fila.pop(0)
        if pid in vistos:
            continue
        vistos.add(pid)
        p = db.session.get(Product, pid)
        if not p:
            continue
        novo = custo_montado(pid)
        if novo is not None and abs((p.cost_price or 0) - novo) > 0.0001:
            p.cost_price = novo
        for pk in Product.query.filter_by(pack_parent_id=pid).all():
            if pk.pack_qty:
                pk.cost_price = round((p.cost_price or 0) * pk.pack_qty, 2)
        for (cid,) in db.session.query(ComboItem.combo_id).filter_by(component_id=pid).distinct():
            vistos.discard(cid)          # combo precisa ser recalculado com o novo custo
            fila.append(cid)
        db.session.flush()


def recalcular_por_insumo(ingredient_id):
    pids = {pi.product_id for pi in ProductIngredient.query.filter_by(ingredient_id=ingredient_id).all()}
    recalcular(pids)

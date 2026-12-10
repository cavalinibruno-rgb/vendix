"""Transferência de estoque entre lojas da mesma empresa (matriz <-> filiais).

Fluxo: a origem envia (estoque sai na hora, status em_transito, imprime a notinha);
o destino confere e confirma o recebimento (estoque entra com a qtd recebida).
Enquanto em trânsito, a origem pode cancelar (estoque volta).
Permissão: dono (admin) ou funcionário com pode_transferir ligado.
"""
from datetime import datetime
from flask import Blueprint, render_template, redirect, url_for, request, flash, abort
from flask_login import login_required, current_user
from app import db
from app.models.product import Product, ProductType, Brand
from app.models.stock import StockMovement
from app.models.combo import ComboItem
from app.models.tenant import Tenant
from app.models.transferencia import Transferencia, TransferenciaItem

transferencias_bp = Blueprint('transferencias', __name__, url_prefix='/transferencias')


def tid():
    return current_user.tenant_id


def pode_transferir():
    if not current_user.is_authenticated or current_user.is_master:
        return False
    if current_user.is_employee:
        return bool(getattr(current_user, 'pode_transferir', False))
    return current_user.role == 'admin'


def lojas_empresa():
    t = Tenant.query.get(tid())
    return t.lojas_da_empresa() if t else []


def _nome_usuario():
    return current_user.display_name or current_user.username or 'Usuário'


def _movimento(tenant_id, produto, tipo, qtd, motivo):
    db.session.add(StockMovement(
        tenant_id=tenant_id, product_id=produto.id, product_name=produto.name,
        type=tipo, quantity=qtd, motive=motivo[:128],
        user_id=None if current_user.is_employee else current_user.id,  # operador: id "e_<n>"
        user_name=_nome_usuario()[:64],
    ))


def _exigir_permissao():
    if not pode_transferir() or len(lojas_empresa()) < 2:
        flash('Você não tem permissão para transferências de estoque.', 'danger')
        return redirect(url_for('dashboard.index'))
    return None


def _produtos_transferiveis(tenant_id):
    combos = _combo_ids()
    prods = (Product.query.filter_by(tenant_id=tenant_id, active=True)
             .filter(Product.pack_parent_id.is_(None))
             .order_by(Product.name).all())
    return [p for p in prods if p.id not in combos and not (p.combo_grupos or '').strip()]


def _get_transf(tr_id):
    tr = Transferencia.query.get_or_404(tr_id)
    if tid() not in (tr.origem_id, tr.destino_id):
        abort(404)
    return tr


@transferencias_bp.route('/')
@login_required
def index():
    r = _exigir_permissao()
    if r:
        return r
    a_receber = (Transferencia.query.filter_by(destino_id=tid(), status='em_transito')
                 .order_by(Transferencia.id.desc()).all())
    historico = (Transferencia.query
                 .filter((Transferencia.origem_id == tid()) | (Transferencia.destino_id == tid()))
                 .order_by(Transferencia.id.desc()).limit(100).all())
    return render_template('transferencias/index.html', a_receber=a_receber, historico=historico)


@transferencias_bp.route('/nova', methods=['GET', 'POST'])
@login_required
def nova():
    r = _exigir_permissao()
    if r:
        return r
    destinos = [l for l in lojas_empresa() if l.id != tid()]
    produtos = _produtos_transferiveis(tid())

    if request.method == 'POST':
        destino_id = request.form.get('destino_id', type=int)
        if destino_id not in {l.id for l in destinos}:
            flash('Escolha a loja de destino.', 'danger')
            return redirect(url_for('transferencias.nova'))
        ids  = request.form.getlist('produto_id')
        qtds = request.form.getlist('qtd')
        if len(ids) != len(qtds):
            flash('Lista de produtos inválida. Tente novamente.', 'danger')
            return redirect(url_for('transferencias.nova'))
        pedidos = {}
        for pid, q in zip(ids, qtds):
            pid, q = (pid or '').strip(), (q or '').strip()
            if not pid.isdigit() or not q.isdigit() or int(q) <= 0:
                flash('Informe quantidades inteiras maiores que zero.', 'danger')
                return redirect(url_for('transferencias.nova'))
            pedidos[int(pid)] = pedidos.get(int(pid), 0) + int(q)
        if not pedidos:
            flash('Adicione pelo menos um produto com quantidade.', 'danger')
            return redirect(url_for('transferencias.nova'))

        validos = {p.id for p in produtos}
        prods = (Product.query.filter(Product.id.in_(pedidos.keys()), Product.tenant_id == tid())
                 .with_for_update().all())
        prods = {p.id: p for p in prods if p.id in validos}
        for pid, q in pedidos.items():
            p = prods.get(pid)
            if not p:
                db.session.rollback()
                flash('Produto inválido na lista.', 'danger')
                return redirect(url_for('transferencias.nova'))
            if (p.stock_quantity or 0) < q:
                db.session.rollback()
                flash(f'Estoque insuficiente de "{p.name}": tem {p.stock_quantity or 0}, pediu {q}.', 'danger')
                return redirect(url_for('transferencias.nova'))

        destino = Tenant.query.get(destino_id)
        tr = Transferencia(origem_id=tid(), destino_id=destino_id, status='em_transito',
                           obs=(request.form.get('obs') or '').strip()[:500] or None,
                           enviado_por=_nome_usuario(), enviado_em=datetime.now())
        db.session.add(tr)
        db.session.flush()
        for pid, q in pedidos.items():
            p = prods[pid]
            p.stock_quantity = (p.stock_quantity or 0) - q
            tr.itens.append(TransferenciaItem(produto_origem_id=p.id, nome=p.name, qtd_enviada=q,
                                              chave=p.vinculo_id or p.id))
            _movimento(tid(), p, 'saida', q, f'Transferência #{tr.id} para {destino.store_name}')
        db.session.commit()
        flash(f'Transferência #{tr.id} enviada. Imprima a notinha e mande junto com a mercadoria.', 'success')
        return redirect(url_for('transferencias.detalhe', tr_id=tr.id, imprimir=1))

    return render_template('transferencias/nova.html', destinos=destinos, produtos=produtos)


@transferencias_bp.route('/<int:tr_id>')
@login_required
def detalhe(tr_id):
    r = _exigir_permissao()
    if r:
        return r
    tr = _get_transf(tr_id)
    return render_template('transferencias/detalhe.html', tr=tr)


@transferencias_bp.route('/<int:tr_id>/nota')
@login_required
def nota(tr_id):
    r = _exigir_permissao()
    if r:
        return r
    tr = _get_transf(tr_id)
    cfg = Tenant.query.get(tid()).get_settings()
    return render_template('transferencias/nota.html', tr=tr,
                           largura=cfg.get('recibo_largura', '80'))


def _combo_ids():
    return {c for (c,) in db.session.query(ComboItem.combo_id).distinct()}


def _eh_simples(p, combos):
    return p.pack_parent_id is None and p.id not in combos and not (p.combo_grupos or '').strip()


def _e_raiz(pid):
    """Outro produto usa este id como chave de vínculo?"""
    return Product.query.filter(Product.vinculo_id == pid).first() is not None


def _vincular(destino, chave, orig):
    """Liga o produto do destino ao da origem (achado pelo nome), sem quebrar vínculos existentes."""
    if not chave or (destino.vinculo_id or destino.id) == chave:
        return
    if destino.vinculo_id is None and not _e_raiz(destino.id):
        destino.vinculo_id = chave
    elif orig is not None and orig.vinculo_id is None and not _e_raiz(orig.id):
        orig.vinculo_id = destino.vinculo_id or destino.id


def _produto_no_destino(item, destino_id):
    """Produto equivalente no destino: 1) vinculado; 2) mesmo nome (e vincula); 3) cria a cópia vinculada."""
    combos = _combo_ids()
    orig = Product.query.get(item.produto_origem_id) if item.produto_origem_id else None
    chave = item.chave or (orig.vinculo_id or orig.id if orig else None)
    if chave:
        vinc = (Product.query.filter(Product.tenant_id == destino_id,
                                     (Product.vinculo_id == chave) | (Product.id == chave))
                .order_by(Product.active.desc(), Product.id).all())
        vinc = [c for c in vinc if _eh_simples(c, combos)]
        if vinc:
            vinc[0].active = True
            return vinc[0]
    candidatos = (Product.query.filter(Product.tenant_id == destino_id, Product.pack_parent_id.is_(None),
                                       db.func.lower(db.func.trim(Product.name)) == item.nome.strip().lower())
                  .order_by(Product.active.desc(), Product.id).all())
    candidatos = [c for c in candidatos if _eh_simples(c, combos)]
    if candidatos:
        p = candidatos[0]
        p.active = True   # produto inativo com o mesmo nome volta a aparecer
        _vincular(p, chave, orig)
        return p
    tipo_id = marca_id = None
    if orig and orig.type_id:
        t = ProductType.query.get(orig.type_id)
        if t:
            td = ProductType.query.filter(ProductType.tenant_id == destino_id,
                                          db.func.lower(ProductType.name) == t.name.lower()).first()
            if not td:
                td = ProductType(tenant_id=destino_id, name=t.name, type_number=t.type_number,
                                 sort_order=t.sort_order)
                db.session.add(td)
                db.session.flush()
            tipo_id = td.id
    if orig and orig.brand_id:
        b = Brand.query.get(orig.brand_id)
        if b:
            bd = Brand.query.filter(Brand.tenant_id == destino_id,
                                    db.func.lower(Brand.name) == b.name.lower()).first()
            if not bd:
                bd = Brand(tenant_id=destino_id, name=b.name)
                db.session.add(bd)
                db.session.flush()
            marca_id = bd.id
    novo = Product(tenant_id=destino_id, name=item.nome, type_id=tipo_id, brand_id=marca_id,
                   stock_quantity=0, vinculo_id=chave)
    if orig:
        for campo in ('description', 'sale_price', 'card_price', 'sale_price_event', 'sale_price_cold',
                      'sale_price_cold_card', 'cost_price', 'min_stock', 'image_url', 'image_data',
                      'image_mime', 'thumbnail_data'):
            setattr(novo, campo, getattr(orig, campo))
    db.session.add(novo)
    db.session.flush()
    return novo


@transferencias_bp.route('/<int:tr_id>/receber', methods=['POST'])
@login_required
def receber(tr_id):
    r = _exigir_permissao()
    if r:
        return r
    tr = Transferencia.query.filter_by(id=tr_id).with_for_update().first_or_404()
    if tr.destino_id != tid():
        abort(404)
    if tr.status != 'em_transito':
        flash('Essa transferência já foi finalizada.', 'warning')
        return redirect(url_for('transferencias.detalhe', tr_id=tr.id))
    recebidos = {}
    for it in tr.itens:
        bruto = (request.form.get(f'recebido_{it.id}') or '').strip()
        if bruto == '':
            q = it.qtd_enviada
        elif bruto.isdigit():
            q = int(bruto)
        else:
            db.session.rollback()
            flash(f'Quantidade recebida inválida para "{it.nome}".', 'danger')
            return redirect(url_for('transferencias.detalhe', tr_id=tr.id))
        if q > it.qtd_enviada:
            db.session.rollback()
            flash(f'"{it.nome}": recebido ({q}) não pode ser maior que o enviado ({it.qtd_enviada}).', 'danger')
            return redirect(url_for('transferencias.detalhe', tr_id=tr.id))
        recebidos[it.id] = q
    for it in tr.itens:
        it.qtd_recebida = recebidos[it.id]
        if it.qtd_recebida > 0:
            p = _produto_no_destino(it, tr.destino_id)
            it.produto_destino_id = p.id
            p.stock_quantity = (p.stock_quantity or 0) + it.qtd_recebida
            _movimento(tr.destino_id, p, 'entrada', it.qtd_recebida,
                       f'Transferência #{tr.id} recebida de {tr.origem.store_name}')
    tr.status = 'recebida'
    tr.recebido_por = _nome_usuario()
    tr.recebido_em = datetime.now()
    db.session.commit()
    if tr.tem_divergencia:
        flash(f'Recebimento da transferência #{tr.id} confirmado COM DIVERGÊNCIA. A diferença ficou registrada.', 'warning')
    else:
        flash(f'Recebimento da transferência #{tr.id} confirmado. Estoque atualizado.', 'success')
    return redirect(url_for('transferencias.detalhe', tr_id=tr.id))


@transferencias_bp.route('/<int:tr_id>/cancelar', methods=['POST'])
@login_required
def cancelar(tr_id):
    r = _exigir_permissao()
    if r:
        return r
    tr = Transferencia.query.filter_by(id=tr_id).with_for_update().first_or_404()
    if tr.origem_id != tid():
        abort(404)
    if tr.status != 'em_transito':
        flash('Só dá para cancelar transferência em trânsito.', 'warning')
        return redirect(url_for('transferencias.detalhe', tr_id=tr.id))
    for it in tr.itens:
        p = Product.query.filter_by(id=it.produto_origem_id, tenant_id=tr.origem_id).first() \
            if it.produto_origem_id else None
        if p:
            p.stock_quantity = (p.stock_quantity or 0) + it.qtd_enviada
            _movimento(tr.origem_id, p, 'entrada', it.qtd_enviada, f'Transferência #{tr.id} cancelada')
    tr.status = 'cancelada'
    tr.cancelado_por = _nome_usuario()
    tr.cancelado_em = datetime.now()
    db.session.commit()
    flash(f'Transferência #{tr.id} cancelada. O estoque voltou para esta loja.', 'success')
    return redirect(url_for('transferencias.detalhe', tr_id=tr.id))


def vincular_filiais_existentes():
    """Ligação inicial (idempotente): produtos das filiais sem vínculo ligados ao da matriz de mesmo nome."""
    filiais = Tenant.query.filter(Tenant.matriz_id.isnot(None)).all()
    if not filiais:
        return 0
    combos = _combo_ids()
    total = 0
    por_matriz = {}
    for f in filiais:
        if f.matriz_id not in por_matriz:
            mapa = {}
            for p in Product.query.filter_by(tenant_id=f.matriz_id).all():
                if _eh_simples(p, combos):
                    mapa.setdefault((p.name or '').strip().lower(), []).append(p)
            por_matriz[f.matriz_id] = {k: v[0] for k, v in mapa.items() if len(v) == 1}
        mapa = por_matriz[f.matriz_id]
        if not mapa:
            continue
        for p in Product.query.filter_by(tenant_id=f.id, vinculo_id=None).all():
            if not _eh_simples(p, combos):
                continue
            m = mapa.get((p.name or '').strip().lower())
            if m and not _e_raiz(p.id):
                p.vinculo_id = m.vinculo_id or m.id
                total += 1
    if total:
        db.session.commit()
    return total

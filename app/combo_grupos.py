"""Combo com grupos de escolha ("Escolha seu Gelo", "Escolha seu Energético").

Formato salvo em Product.combo_grupos (JSON):
  [{"nome": "Escolha seu Gelo", "obrigatorio": true, "qtd": 2,
    "opcoes": [{"product_id": 12, "extra": 0.0}, ...]}, ...]
  - qtd: quantas OPÇÕES diferentes o cliente escolhe no grupo (ex.: 1 de 3);
  - opção.qtd: unidades que a opção baixa do estoque (ex.: 5x Gelo de Coco);
  - extra: valor a mais da opção (0 = não cobra nada além do preço do combo).

Escolhas de uma venda (SaleItem.escolhas / item do pedido), já validadas:
  [{"product_id": 12, "qty": 1, "nome": "Gelo de Coco", "extra": 0.0}, ...]
  qty é por 1 combo; o estoque baixa qty x quantidade de combos.
"""
import json


def grupos_de(prod):
    """Lista de grupos do produto ([] se não tiver)."""
    raw = getattr(prod, 'combo_grupos', None)
    if not raw:
        return []
    try:
        g = json.loads(raw)
        return g if isinstance(g, list) else []
    except (TypeError, ValueError):
        return []


def limpar_grupos(raw_list):
    """Normaliza o que veio do formulário de cadastro. Descarta grupos sem opção."""
    out = []
    for g in raw_list or []:
        if not isinstance(g, dict):
            continue
        nome = str(g.get('nome') or '').strip()[:60]
        try:
            qtd = max(1, min(int(g.get('qtd') or 1), 50))
        except (TypeError, ValueError):
            qtd = 1
        opcoes, vistos = [], set()
        for o in g.get('opcoes') or []:
            try:
                pid = int(o.get('product_id'))
            except (TypeError, ValueError, AttributeError):
                continue
            if pid in vistos:
                continue
            vistos.add(pid)
            try:
                extra = max(0.0, round(float(str(o.get('extra') or 0).replace(',', '.')), 2))
            except (TypeError, ValueError):
                extra = 0.0
            try:
                oq = max(1, min(int(float(str(o.get('qtd') or 1).replace(',', '.'))), 999))
            except (TypeError, ValueError):
                oq = 1
            opcoes.append({'product_id': pid, 'extra': extra, 'qtd': oq})
        if nome and opcoes:
            out.append({'nome': nome, 'obrigatorio': bool(g.get('obrigatorio', True)),
                        'qtd': qtd, 'opcoes': opcoes})
    return out


def escolhas_de(item):
    """Escolhas gravadas num SaleItem (lista vazia se não houver)."""
    raw = getattr(item, 'escolhas', None)
    if not raw:
        return []
    try:
        e = json.loads(raw)
        return e if isinstance(e, list) else []
    except (TypeError, ValueError):
        return []


def validar_escolhas(prod, escolhas_raw, tenant_id):
    """Valida as escolhas enviadas pelo PDV/link contra os grupos do produto.

    escolhas_raw: [{"grupo": idx, "product_id": id}, ...]  (cada opção no máximo 1 vez por grupo;
    a quantidade que baixa do estoque é a cadastrada na opção)
    Retorna (escolhas_normalizadas, extra_por_combo, erro_ou_None).
    Nunca confia em preço/nome vindos do cliente."""
    from app.models.product import Product
    grupos = grupos_de(prod)
    if not grupos:
        return [], 0.0, None
    soma = [0] * len(grupos)
    vistos = {}      # (grupo, produto) -> posição em out (a mesma opção pode vir repetida)
    out, extra = [], 0.0
    for e in escolhas_raw or []:
        try:
            gi, pid = int(e.get('grupo')), int(e.get('product_id'))
            vezes = int(e.get('vezes') or 1)
        except (TypeError, ValueError, AttributeError):
            return [], 0.0, f'Escolha inválida em "{prod.name}".'
        if gi < 0 or gi >= len(grupos) or vezes < 1:
            return [], 0.0, f'Escolha inválida em "{prod.name}".'
        op = next((o for o in grupos[gi]['opcoes'] if o['product_id'] == pid), None)
        if op is None:
            return [], 0.0, f'Opção não pertence ao combo "{prod.name}".'
        comp = Product.query.filter_by(id=pid, tenant_id=tenant_id).first()
        if comp is None:
            return [], 0.0, f'Opção não encontrada em "{prod.name}".'
        q = int(op.get('qtd') or 1) * vezes
        soma[gi] += vezes
        if (gi, pid) in vistos:
            out[vistos[(gi, pid)]]['qty'] += q
        else:
            vistos[(gi, pid)] = len(out)
            out.append({'product_id': pid, 'qty': q, 'nome': comp.name, 'extra': op['extra']})
        extra += op['extra'] * vezes
    for gi, g in enumerate(grupos):
        if soma[gi] > g['qtd']:
            return [], 0.0, f'"{g["nome"]}": escolha no máximo {g["qtd"]}.'
        if g.get('obrigatorio', True) and soma[gi] < g['qtd']:
            return [], 0.0, f'"{prod.name}": {g["nome"]} — escolha {g["qtd"]}.'
    return out, round(extra, 2), None


def descricao(escolhas):
    """Texto curto para cupom/carrinho: 'Gelo de Coco, 2x RedBull Tropical'."""
    return ', '.join(f'{int(e.get("qty") or 1)}x ' + e['nome'] for e in escolhas)


def nome_com_escolhas(nome, escolhas):
    return f'{nome} ({descricao(escolhas)})'[:128] if escolhas else nome


def linhas_cupom(item, fixos):
    """Para o cupom: (nome do combo sem as escolhas, [(nome, qtd total)]) com os itens
    fixos e os escolhidos, cada um multiplicado pela quantidade de combos.
    fixos: [(nome, qtd por combo)]."""
    esc = escolhas_de(item)
    nome = item.product_name or ''
    suf = f' ({descricao(esc)})' if esc else ''
    if suf and nome.endswith(suf):
        nome = nome[:-len(suf)]
    elif esc and ' (' in nome:
        nome = nome.split(' (')[0]
    q = item.quantity or 1
    linhas = [(n, qq * q) for n, qq in fixos] + [(e['nome'], (e.get('qty') or 1) * q) for e in esc]
    return nome, linhas


def grupos_para_tela(prod, tenant_id, controla_estoque=True):
    """Grupos com nome e disponibilidade de cada opção, para o PDV e o link de pedidos."""
    from app.models.product import Product
    from app.estoque import disponivel
    grupos = grupos_de(prod)
    if not grupos:
        return []
    ids = {o['product_id'] for g in grupos for o in g['opcoes']}
    prods = {p.id: p for p in Product.query.filter(Product.id.in_(ids), Product.tenant_id == tenant_id).all()}
    cache = dict(prods)
    out = []
    for g in grupos:
        ops = []
        for o in g['opcoes']:
            p = prods.get(o['product_id'])
            if p is None or not p.active:
                continue
            disp = disponivel(p, tenant_id, cache) if controla_estoque else 9999
            ops.append({'product_id': p.id, 'nome': p.name, 'extra': o['extra'], 'qtd': int(o.get('qtd') or 1),
                        'disp': max(0, int(disp))})
        if ops:
            out.append({'nome': g['nome'], 'obrigatorio': g.get('obrigatorio', True), 'qtd': g['qtd'], 'opcoes': ops})
    return out

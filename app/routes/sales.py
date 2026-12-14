from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify
from flask_login import login_required, current_user
from app import db
from app.models.sale import Sale, SaleItem
from app.models.sale_archive import SaleArchive
from app.models.product import Product
from app.models.customer import Customer
from app.models.cash import CashRegister
from app.models.stock import StockMovement
from app.models.combo import ComboItem
from app.auth_utils import autenticar_operador
from app.estoque import alvo_estoque
import json as _json

sales_bp = Blueprint('sales', __name__, url_prefix='/vendas')


def _custo_efetivo(prod):
    """Custo do produto. Para packs (estoque compartilhado), o custo é o do
    produto unitário-pai multiplicado pela quantidade do pack."""
    if not prod:
        return 0
    if prod.pack_parent_id and prod.pack_qty:
        parent = Product.query.filter_by(id=prod.pack_parent_id).first()
        base = (parent.cost_price or 0) if parent else (prod.cost_price or 0)
        return base * prod.pack_qty
    return prod.cost_price or 0


def _get_sale_or_archive(sale_id, tenant_id):
    """Busca venda ativa; se não achar, reconstrói a partir do arquivo."""
    sale = Sale.query.filter_by(id=sale_id, tenant_id=tenant_id).first()
    if sale:
        return sale, False

    arq = SaleArchive.query.filter_by(original_id=sale_id, tenant_id=tenant_id).first()
    if not arq:
        return None, False

    # Reconstrói um objeto Sale-like com itens simulados a partir do JSON
    items_data = _json.loads(arq.items_json or '[]')
    fake_items = []
    for i in items_data:
        item = SaleItem.__new__(SaleItem)
        item.product_id   = i.get('product_id')
        item.product_name = i.get('product_name', '')
        item.unit_price   = i.get('unit_price', 0)
        item.cost_price   = i.get('cost_price', 0)
        item.quantity     = i.get('quantity', 1)
        item.total        = i.get('total', 0)
        fake_items.append(item)

    fake = Sale.__new__(Sale)
    fake.id               = arq.original_id
    fake.sale_number      = arq.sale_number
    fake.tenant_id        = arq.tenant_id
    fake.customer_id      = arq.customer_id
    fake.customer         = None
    fake.delivery_mode    = arq.delivery_mode or 'retirada'
    fake.delivery_fee     = arq.delivery_fee or 0
    fake.subtotal         = arq.subtotal or 0
    fake.total            = arq.total or 0
    fake.payment_method   = arq.payment_method or ''
    fake.payment_entries  = None
    fake.notes            = arq.notes
    fake.status           = arq.status
    fake.source           = arq.source
    fake.app_name         = arq.app_name
    fake.amount_paid      = arq.amount_paid
    fake.change_amount    = None
    fake.discount         = arq.discount or 0
    fake.discount_type    = arq.discount_type
    fake.cashier_name     = arq.cashier_name
    fake.cancelled_at     = arq.cancelled_at
    fake.cancelled_by_name= arq.cancelled_by_name
    fake.cancel_reason    = arq.cancel_reason
    fake.dispatched_at    = None
    fake.delivered_at     = None
    fake.motoboy_name     = None
    fake.employee_id      = arq.employee_id
    fake.created_at       = arq.created_at
    fake.items            = fake_items
    return fake, True  # True = veio do arquivo

def tid():
    return current_user.tenant_id

def _user_id():
    # Funcionários (EmployeeLoginProxy, id "e_<n>") não estão na tabela users;
    # colunas FK->users recebem None. A autoria fica nos campos *_name.
    uid = current_user.id
    if isinstance(uid, str) and uid.startswith('e_'):
        return None
    return uid

def _caixa_aberto():
    uid = current_user.id
    if isinstance(uid, str) and uid.startswith('e_'):
        emp_id = int(uid[2:])
        caixa = CashRegister.query.filter_by(
            tenant_id=tid(), status='open', operator_employee_id=emp_id
        ).first()
        if caixa is None:
            _log_caixa_nao_encontrado(uid, emp_id)
        return caixa
    return CashRegister.query.filter(
        CashRegister.tenant_id == tid(),
        CashRegister.status == 'open',
        CashRegister.opened_by == uid,
        CashRegister.operator_employee_id == None,
    ).first()


def _caixa_da_venda(caixa_id=None):
    """Caixa aberto do operador. Para venda offline, aceita também o caixa (do mesmo
    operador) em que a venda foi feita, mesmo que já tenha sido fechado depois."""
    caixa = _caixa_aberto()
    if caixa or not caixa_id:
        return caixa
    try:
        c = CashRegister.query.filter_by(id=int(caixa_id), tenant_id=tid()).first()
    except (TypeError, ValueError):
        return None
    if not c:
        return None
    uid = current_user.id
    if isinstance(uid, str) and uid.startswith('e_'):
        return c if c.operator_employee_id == int(uid[2:]) else None
    return c if (c.opened_by == uid and c.operator_employee_id is None) else None


def hora_do_cliente(valor):
    """Hora enviada pelo PDV/programa. Com fuso (ex.: ...Z ou -04:00) converte para o horário
    do servidor (Brasília); sem fuso, usa como está. Inválida → None."""
    from datetime import datetime
    txt = str(valor or '').strip()
    if not txt:
        return None
    try:
        dt = datetime.fromisoformat(txt.replace('Z', '+00:00'))
    except ValueError:
        try:
            dt = datetime.fromisoformat(txt[:19])
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone().replace(tzinfo=None)   # fuso local do servidor
    return dt.replace(microsecond=0)


def _hora_offline(valor):
    """Hora local em que a venda offline foi feita (ISO). Fora de 60 dias ou no futuro → agora."""
    from datetime import datetime, timedelta
    dt = hora_do_cliente(valor)
    if dt is None:
        return None
    agora = datetime.now()
    if dt > agora + timedelta(minutes=5) or dt < agora - timedelta(days=60):
        return None
    return dt


def _log_caixa_nao_encontrado(uid, emp_id):
    """DIAGNÓSTICO: registra por que o caixa do funcionário não foi encontrado.
    Ajuda a identificar bug intermitente 'Abra o caixa' com caixa visivelmente aberto."""
    try:
        from flask import current_app
        abertos = CashRegister.query.filter_by(tenant_id=tid(), status='open').all()
        detalhe = [
            {'id': c.id, 'op_emp_id': c.operator_employee_id,
             'op_name': c.operator_name, 'opened_by': c.opened_by}
            for c in abertos
        ]
        current_app.logger.warning(
            f'[DIAG_CAIXA] Caixa NAO encontrado | user_id={uid} emp_id={emp_id} '
            f'tenant={tid()} | caixas_abertos_na_loja={detalhe}'
        )
    except Exception as _e:
        try:
            from flask import current_app
            current_app.logger.error(f'[DIAG_CAIXA] falha ao logar: {_e}')
        except Exception:
            pass

@sales_bp.route('/nova')
@login_required
def nova():
    if not _caixa_aberto():
        flash('Cada usuário vende no próprio caixa. Abra o seu caixa para começar a vender.', 'warning')
        return redirect(url_for('cash.index'))
    from app.models.tenant import Tenant
    tenant = Tenant.query.get(tid())
    event_mode = tenant.event_mode if tenant else False
    _cfg = tenant.get_settings() if tenant else {}
    evento_visivel = _cfg.get('modo_evento_visivel', False)
    acrescimo_cartao = _cfg.get('acrescimo_cartao', 0) or 0
    from flask import make_response
    resp = make_response(render_template('sales/nova.html', caixa_id=_caixa_aberto().id, event_mode=event_mode, evento_visivel=evento_visivel,
                           acrescimo_cartao=acrescimo_cartao,
                           acrescimo_tipo=_cfg.get('acrescimo_tipo', 'fixo')))
    # Programa Vendix guarda a tela de venda de cada usuário (login sem internet)
    resp.headers['X-Vendix-Usuario'] = f'{current_user.tenant_id}_{current_user.id}'
    return resp

@sales_bp.route('/confirmar', methods=['POST'])
@login_required
def confirmar():
    return _registrar_venda(request.get_json(silent=True))


def _registrar_venda(data, caixa_forcado=None):
    """Registra uma venda (PDV online ou envio das vendas feitas sem internet)."""
    if not data or not data.get('items'):
        return jsonify({'error': 'Carrinho vazio'}), 400

    # Id gerado no PDV: se a venda já entrou (reenvio após queda de internet), devolve a mesma
    client_uuid = (str(data.get('client_uuid') or '').strip()[:40]) or None
    if client_uuid:
        ja = Sale.query.filter_by(tenant_id=tid(), client_uuid=client_uuid).first()
        if ja:
            return jsonify({'sale_id': ja.id, 'duplicada': True})

    # Venda feita sem internet: entra no caixa em que foi feita, com a hora em que foi feita
    offline = bool(data.get('offline'))
    venda_em = _hora_offline(data.get('offline_at')) if offline else None
    caixa = caixa_forcado or _caixa_da_venda(data.get('caixa_id') if offline else None)
    if not caixa:
        return jsonify({'error': 'Caixa fechado. Abra o caixa antes de realizar uma venda.'}), 403

    import json as _json
    customer_id    = data.get('customer_id') or None
    # Cliente/endereço cadastrados sem internet: cria agora (uma vez só) e usa o cliente criado
    if data.get('_cadastros') or str(customer_id or '').startswith('novo:'):
        from app.routes.offline_sync import garantir_cadastros, cliente_por_ref
        garantir_cadastros(data.get('_cadastros'))
        if str(customer_id or '').startswith('novo:'):
            _cli = cliente_por_ref(customer_id)
            if not _cli:
                return jsonify({'error': 'O cliente cadastrado sem internet ainda não chegou ao sistema.'}), 409
            customer_id = _cli.id
    delivery_mode  = data.get('delivery_mode', 'retirada')
    delivery_fee   = float(data.get('delivery_fee', 0))
    delivery_address = (data.get('delivery_address') or '').strip() or None
    payment_method = data.get('payment_method', 'dinheiro')
    notes          = data.get('notes', '')
    source         = data.get('source', 'loja')
    app_name       = data.get('app_name', '') if source == 'app' else None
    amount_paid    = float(data.get('amount_paid', 0) or 0) or None
    employee_id    = data.get('employee_id') or None
    items          = data.get('items', [])
    discount_type  = data.get('discount_type') or None   # 'value' | 'percent' | None
    discount_input = float(data.get('discount', 0) or 0)

    # Trava o estoque dos produtos da venda (e a numeração): dois caixas vendendo ao
    # mesmo tempo não podem sobrescrever a baixa um do outro nem repetir o nº da venda.
    from app.estoque import travar_estoque, travar_numeracao
    # Combo com grupos de escolha: valida as opções contra o cadastro (nunca confia no cliente)
    from app.combo_grupos import grupos_de, validar_escolhas, nome_com_escolhas
    _esc = {}   # id(item) -> (escolhas validadas, valor a mais por combo)
    for i in items:
        if not i.get('product_id'):
            continue
        _p = Product.query.filter_by(id=i.get('product_id'), tenant_id=tid()).first()
        if _p and grupos_de(_p):
            _lst, _ex, _err = validar_escolhas(_p, i.get('escolhas'), tid())
            if _err:
                return jsonify({'error': _err}), 400
            _esc[id(i)] = (_lst, _ex)
    travar_numeracao(tid())
    travar_estoque(tid(), [i.get('product_id') for i in items]
                   + [e['product_id'] for l, _x in _esc.values() for e in l])

    # Sem estoque, não vende (depósito). Vendas de apps já aconteceram no app → registra mesmo assim.
    if source != 'app' and not offline:   # offline: a venda já aconteceu no balcão
        from app.estoque import faltas_estoque
        faltas = faltas_estoque(current_user.tenant,
                                [(i.get('product_id'), i.get('quantity', 0), i.get('name', ''),
                                  _esc.get(id(i), ([], 0))[0]) for i in items])
        if faltas:
            return jsonify({'error': 'Estoque insuficiente:\n• ' + '\n• '.join(faltas)}), 409

    # Pagamento combinado
    payment_entries_raw  = [e for e in (data.get('payment_entries') or [])
                            if float(e.get('amount', 0) or 0) > 0]
    payment_entries_json = None
    combinado_tem_cartao = False
    if len(payment_entries_raw) > 1 and any(e.get('method') in ('conta', 'funcionario') for e in payment_entries_raw):
        db.session.rollback()
        return jsonify({'error': 'Conta (fiado) e Funcionário não podem ser combinados com outras formas. '
                                 'Lance essa parte como uma venda separada.'}), 400
    if len(payment_entries_raw) == 1:
        # "Combinado" com uma forma só é, na verdade, essa forma (evita confusão no caixa)
        payment_method = payment_entries_raw[0].get('method') or payment_method
        if payment_method in ('funcionario',) and not employee_id:
            employee_id = payment_entries_raw[0].get('employee_id') or employee_id
        payment_entries_raw = []
    if payment_entries_raw:
        payment_method       = 'combinado'
        payment_entries_json = _json.dumps(payment_entries_raw)
        amount_paid          = round(sum(float(e.get('amount', 0)) for e in payment_entries_raw), 2)
        _cards = ('cartao', 'credito', 'debito', 'cartao_credito', 'cartao_debito',
                  'entrega_cartao', 'entrega_cartao_credito', 'entrega_cartao_debito')
        combinado_tem_cartao = any(e.get('method') in _cards for e in payment_entries_raw)

    # Fiado sem cliente vira dívida de ninguém; vale sem funcionário não desconta de ninguém
    if payment_method == 'conta' and not customer_id:
        db.session.rollback()
        return jsonify({'error': 'Para vender na Conta (fiado), selecione o cliente.'}), 400
    if payment_method == 'funcionario' and not employee_id:
        db.session.rollback()
        return jsonify({'error': 'Selecione o funcionário para lançar o vale.'}), 400

    # Cartão? (no combinado, se alguma das formas for cartão)
    usa_cartao = (payment_method in ('cartao', 'credito', 'debito',
                                     'cartao_credito', 'cartao_debito',
                                     'entrega_cartao', 'entrega_cartao_credito', 'entrega_cartao_debito')
                  or (payment_method == 'combinado' and combinado_tem_cartao))
    _cfg_c = current_user.tenant.get_settings()
    tipo_acr = _cfg_c.get('acrescimo_tipo', 'fixo')
    preco_cartao = usa_cartao and tipo_acr != 'percent'   # preços de cartão do produto só no modo fixo
    evento_on = bool(getattr(current_user.tenant, 'event_mode', False)) and delivery_mode != 'entrega'

    # Valida preço server-side — nunca confia no valor enviado pelo cliente.
    # Mesma regra da tela do PDV (precoParaPgto) — app/cartao.py
    from app.cartao import preco_item, calcular_acrescimo
    _prod_cache = {}
    _proprio = {}
    def _preco_servidor(item):
        pid = item.get('product_id')
        if pid:
            if pid not in _prod_cache:
                _prod_cache[pid] = Product.query.filter_by(id=pid, tenant_id=tid()).first()
            p = _prod_cache[pid]
            if p:
                if (source == 'loja' and item.get('preco_manual') and current_user.tenant.preco_livre
                        and not getattr(current_user, 'is_employee', False)):
                    _proprio[id(item)] = False      # dono digitou o preço (ex.: revenda)
                    return max(float(item.get('unit_price', 0) or 0), 0.0)
                extra = _esc.get(id(item), ([], 0.0))[1]   # opções do combo com valor a mais
                if source != 'loja':          # venda de app: sempre o preço normal
                    _proprio[id(item)] = False
                    return p.sale_price + extra
                preco, proprio = preco_item(p, bool(item.get('gelado')), preco_cartao, evento_on)
                _proprio[id(item)] = proprio
                return preco + extra
        # Produto sem ID (item avulso): aceita o preço do cliente
        _proprio[id(item)] = False
        return float(item.get('unit_price', 0))

    subtotal = sum(_preco_servidor(i) * float(i['quantity']) for i in items)

    if discount_type == 'percent':
        discount_input = min(discount_input, 100)  # teto de 100%
        discount = round(subtotal * discount_input / 100, 2)
    elif discount_type == 'value':
        discount = min(discount_input, subtotal)
    else:
        discount = 0.0

    acrescimo_cartao = 0.0
    if usa_cartao and items:
        acrescimo_cartao = calcular_acrescimo(
            [_proprio.get(id(i), False) for i in items],
            _cfg_c.get('acrescimo_cartao', 0), tipo_acr,
            base=subtotal - discount + (delivery_fee if delivery_mode == 'entrega' else 0))   # produtos + entrega

    total = subtotal - discount + (delivery_fee if delivery_mode == 'entrega' else 0) + acrescimo_cartao
    total = max(total, 0)

    # Combinado: a soma das formas tem que bater com o total calculado aqui no servidor;
    # se não bater, o caixa esperaria um valor diferente do que entrou.
    if payment_entries_json:
        soma_formas = round(sum(float(e.get('amount', 0)) for e in payment_entries_raw), 2)
        if abs(soma_formas - round(total, 2)) > 0.01:
            db.session.rollback()
            return jsonify({'error': f'As formas de pagamento somam R$ {soma_formas:.2f}, mas a venda é de '
                                     f'R$ {total:.2f}. Ajuste os valores e tente de novo.'}), 400

    cashier = caixa.operator_name if caixa and caixa.operator_name else (current_user.display_name or current_user.username)

    sale = Sale(
        tenant_id      = tid(),
        customer_id    = customer_id,
        delivery_mode  = delivery_mode,
        delivery_fee   = delivery_fee if delivery_mode == 'entrega' else 0,
        delivery_address = delivery_address if delivery_mode == 'entrega' else None,
        subtotal       = subtotal,
        discount       = discount,
        discount_type  = discount_type,
        total          = total,
        payment_method = payment_method,
        notes          = notes,
        source         = source,
        app_name       = app_name,
        amount_paid      = amount_paid,
        change_amount    = round(amount_paid - total, 2) if amount_paid and amount_paid > total else None,
        cashier_name     = cashier,
        payment_entries  = payment_entries_json,
        employee_id      = int(employee_id) if employee_id else None,
        cash_register_id = caixa.id if caixa else None,
        client_uuid      = client_uuid,
        offline          = offline,
    )
    if venda_em:
        sale.created_at = venda_em
    db.session.add(sale)
    db.session.flush()

    # Sequencial por tenant
    from app.numeracao import proximo_numero
    sale.sale_number = proximo_numero(tid(), sale.id)

    for i in items:
        qty = float(i['quantity'])
        pid = i.get('product_id') or None
        prod = _prod_cache.get(pid) if pid else None
        if pid and prod is None:
            prod = Product.query.filter_by(id=pid, tenant_id=tid()).first()
        unit_price_srv = _preco_servidor(i)
        escolhas = _esc.get(id(i), ([], 0))[0]
        custo = _custo_efetivo(prod) if prod else 0
        for e in escolhas:     # custo do combo inclui as opções escolhidas
            custo += _custo_efetivo(Product.query.filter_by(id=e['product_id'], tenant_id=tid()).first()) * e['qty']
        item = SaleItem(
            sale_id      = sale.id,
            product_id   = pid,
            product_name = nome_com_escolhas(i['name'].split(' (')[0] if escolhas else i['name'], escolhas),
            unit_price   = unit_price_srv,
            cost_price   = custo,
            quantity     = qty,
            total        = unit_price_srv * qty,
            escolhas     = _json.dumps(escolhas, ensure_ascii=False) if escolhas else None,
        )
        db.session.add(item)

        # desconta estoque e registra movimentação (simples, pack, combo fixo e/ou com escolhas)
        if pid:
            if not prod:
                prod = Product.query.filter_by(id=pid, tenant_id=tid()).first()
            if prod:
                from app.estoque import baixar_estoque
                mot = f'Venda App #{sale.sale_number or sale.id} ({app_name})' if source == 'app' and app_name else f'Venda #{sale.sale_number or sale.id}'
                baixar_estoque(prod, qty, tid(), escolhas, mot, _user_id(),
                               current_user.display_name or current_user.username)

    try:
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        if client_uuid:   # mesma venda enviada duas vezes ao mesmo tempo
            ja = Sale.query.filter_by(tenant_id=tid(), client_uuid=client_uuid).first()
            if ja:
                return jsonify({'sale_id': ja.id, 'duplicada': True})
        from flask import current_app
        current_app.logger.error(f'[confirmar_venda] {e}')
        return jsonify({'error': str(e)}), 500

    # Se pagamento funcionário (inteiro ou parte do combinado), lança vale automaticamente
    valor_vale = total if payment_method == 'funcionario' else round(sum(
        float(e.get('amount', 0)) for e in payment_entries_raw if e.get('method') == 'funcionario'), 2)
    if valor_vale > 0 and employee_id:
        from app.models.vale import Vale
        from datetime import date as _date
        emp = __import__('app.models.vale', fromlist=['Employee']).Employee.query.filter_by(
            id=int(employee_id), tenant_id=tid()).first()
        if emp:
            vale = Vale(
                tenant_id   = tid(),
                employee_id = emp.id,
                amount      = valor_vale,
                date        = (venda_em.date() if venda_em else _date.today()),
                notes       = f'Venda #{sale.sale_number or sale.id} — PDV',
                sale_id     = sale.id,
            )
            db.session.add(vale)
            db.session.commit()

    return jsonify({'sale_id': sale.id})

@sales_bp.route('/')
@login_required
def index():
    from datetime import date, datetime, time

    from datetime import timedelta
    from app.models.cash import CashRegister
    hoje = date.today()

    # Aceita período (de/ate); compatível com o parâmetro antigo 'data'
    data_legado = request.args.get('data')
    de_str  = request.args.get('de',  data_legado or hoje.isoformat())
    ate_str = request.args.get('ate', data_legado or hoje.isoformat())
    try:
        de_fil = date.fromisoformat(de_str)
    except ValueError:
        de_fil = hoje
    try:
        ate_fil = date.fromisoformat(ate_str)
    except ValueError:
        ate_fil = hoje
    # Garante ordem correta
    if de_fil > ate_fil:
        de_fil, ate_fil = ate_fil, de_fil

    # Horários opcionais (para caixa que atravessa a madrugada). Formato "HH:MM".
    hora_de  = request.args.get('hora_de', '').strip()
    hora_ate = request.args.get('hora_ate', '').strip()
    def _parse_hora(s, hfim=False):
        try:
            h, m = s.split(':')
            return time(int(h), int(m), 59 if hfim else 0)
        except Exception:
            return None
    t_de  = _parse_hora(hora_de) or datetime.min.time()
    t_ate = _parse_hora(hora_ate, hfim=True) or datetime.max.time()

    inicio = datetime.combine(de_fil, t_de)
    fim    = datetime.combine(ate_fil, t_ate)

    # Modo restrito: config ativa + caixa aberto por funcionário
    tenant = current_user.tenant
    cfg = tenant.get_settings()
    caixa = CashRegister.query.filter_by(tenant_id=tid(), status='open').first()
    modo_restrito = (
        cfg.get('dashboard_operador_restrito') and
        caixa is not None and
        caixa.operator_employee_id is not None
    )

    limite = 15 if modo_restrito else 1000

    # Filtro por operador
    filtro_operador  = request.args.get('operador', '').strip()
    filtro_pagamento = request.args.get('pagamento', '').strip()

    def _cond_pagamento():
        from sqlalchemy import or_, and_
        _direto = {
            'dinheiro':    ['dinheiro', 'entrega_dinheiro'],
            # "cartão" antigo (sem crédito/débito) conta como crédito — mesma regra do caixa
            'credito':     ['cartao_credito', 'entrega_cartao_credito', 'cartao', 'entrega_cartao'],
            'debito':      ['cartao_debito', 'entrega_cartao_debito'],
            'pix':         ['pix', 'entrega_pix'],
            'conta':       ['conta'],
            'funcionario': ['funcionario'],
        }
        # strings que aparecem no JSON de payment_entries para cada forma
        _json_keys = {
            'dinheiro':    ['"dinheiro"'],
            'credito':     ['"cartao_credito"', '"cartao"'],
            'debito':      ['"cartao_debito"'],
            'pix':         ['"pix"'],
        }
        vals = _direto.get(filtro_pagamento, [filtro_pagamento])
        cond_direto = or_(*[Sale.payment_method == v for v in vals])
        # combinado que contenha essa forma nas entries
        json_keys = _json_keys.get(filtro_pagamento)
        if json_keys:
            cond_comb = and_(
                Sale.payment_method == 'combinado',
                or_(*[Sale.payment_entries.contains(k) for k in json_keys])
            )
            return or_(cond_direto, cond_comb)
        return cond_direto

    # Lista de operadores com vendas no período (para o dropdown)
    operadores = [r[0] for r in db.session.query(Sale.cashier_name)
                  .filter(Sale.tenant_id == tid(), Sale.status == 'confirmed',
                          Sale.cashier_name != None, Sale.cashier_name != '')
                  .distinct().order_by(Sale.cashier_name).all()]

    # Busca por número do pedido — ignora o filtro de data (vale também no modo operador).
    # Casa com o que a tela mostra (#sale_number, ou #id quando a venda não tem número).
    busca_pedido = request.args.get('pedido', '').strip()
    if busca_pedido:
        from sqlalchemy import or_, and_
        num = int(busca_pedido) if busca_pedido.isdigit() else None
        q_busca = Sale.query.filter(
            Sale.tenant_id == tid(),
            Sale.status == 'confirmed',
            or_(Sale.sale_number == num,
                and_(Sale.sale_number == None, Sale.id == num)),
        )
        if filtro_operador:
            q_busca = q_busca.filter(Sale.cashier_name == filtro_operador)
        if filtro_pagamento:
            q_busca = q_busca.filter(_cond_pagamento())
        sales = q_busca.all() if num is not None else []
        q_total = None
    else:
        q_periodo = Sale.query.filter(
            Sale.tenant_id == tid(),
            Sale.status == 'confirmed',
            Sale.created_at >= inicio,
            Sale.created_at <= fim,
        )
        if filtro_operador:
            q_periodo = q_periodo.filter(Sale.cashier_name == filtro_operador)
        if filtro_pagamento:
            q_periodo = q_periodo.filter(_cond_pagamento())
        sales = q_periodo.order_by(Sale.created_at.desc()).limit(limite).all()
        q_total = q_periodo                       # contagem e total do período inteiro (sem o limite da lista)

    # Com filtro de pagamento, venda combinada entra só com a parte paga nessa forma
    # (mesma regra do fechamento de caixa).
    if filtro_pagamento:
        from app.routes.cash import _METODO_CAT
        def _parte(v):
            if v.payment_method == 'combinado':
                return sum(float(e.get('amount', 0) or 0) for e in v.payment_entries_list
                           if _METODO_CAT.get(e.get('method')) == filtro_pagamento)
            return v.total
        if q_total is None:
            total_periodo = sum(_parte(s) for s in sales)
        else:
            from sqlalchemy import func
            total_periodo = float(q_total.filter(Sale.payment_method != 'combinado')
                                  .with_entities(func.coalesce(func.sum(Sale.total), 0.0)).scalar() or 0)
            total_periodo += sum(_parte(s) for s in q_total.filter(Sale.payment_method == 'combinado').all())
    elif q_total is not None:
        from sqlalchemy import func
        total_periodo = float(q_total.with_entities(func.coalesce(func.sum(Sale.total), 0.0)).scalar() or 0)
    else:
        total_periodo = sum(s.total for s in sales)
    qtd_periodo = q_total.count() if q_total is not None else len(sales)
    periodo_um_dia = (de_fil == ate_fil)

    return render_template('sales/index.html',
        sales=sales,
        de_fil=de_fil,
        ate_fil=ate_fil,
        hora_de=hora_de,
        hora_ate=hora_ate,
        periodo_um_dia=periodo_um_dia,
        total_periodo=total_periodo,
        qtd_periodo=qtd_periodo,
        busca_pedido=busca_pedido,
        filtro_operador=filtro_operador,
        filtro_pagamento=filtro_pagamento,
        operadores=operadores,
        modo_restrito=modo_restrito,
        limite=limite,
        hoje=hoje.isoformat(),
        ontem=(hoje - timedelta(days=1)).isoformat(),
        inicio_mes=hoje.replace(day=1).isoformat(),
    )

@sales_bp.route('/<int:sale_id>')
@login_required
def detalhe(sale_id):
    sale, arquivada = _get_sale_or_archive(sale_id, tid())
    if not sale:
        from flask import abort; abort(404)
    return render_template('sales/detalhe.html', sale=sale, arquivada=arquivada)

@sales_bp.route('/<int:sale_id>/comprovante')
@login_required
def comprovante(sale_id):
    sale, _ = _get_sale_or_archive(sale_id, tid())
    if not sale:
        from flask import abort; abort(404)
    autoprint = request.args.get('autoprint', '0') == '1'
    store_name = current_user.tenant.store_name

    # monta, por item, o nome do combo e as linhas "└ 5x Gelo" (fixos + escolhidos)
    from app.combo_grupos import linhas_cupom
    combo_map, nome_item = {}, {}
    for item in sale.items:
        fixos = []
        if item.product_id:
            for ci in ComboItem.query.filter_by(combo_id=item.product_id).all():
                comp = Product.query.filter_by(id=ci.component_id, tenant_id=tid()).first()
                if comp:
                    fixos.append((comp.name, ci.quantity))
        nome, linhas = linhas_cupom(item, fixos)
        nome_item[item.id] = nome
        if linhas:
            combo_map[item.id] = linhas

    import json as _json
    payment_entries = []
    if sale.payment_method == 'combinado' and sale.payment_entries:
        try:
            payment_entries = _json.loads(sale.payment_entries)
        except Exception:
            pass

    from app.models.pedido_online import PedidoOnline
    pedido_online = PedidoOnline.query.filter_by(sale_id=sale_id, tenant_id=tid()).first()

    return render_template('sales/receipt.html',
        sale=sale,
        store_name=store_name,
        combo_map=combo_map, nome_item=nome_item,
        autoprint=autoprint,
        payment_entries=payment_entries,
        pedido_online=pedido_online,
    )

@sales_bp.route('/<int:sale_id>/escpos')
@login_required
def escpos(sale_id):
    import base64
    from app.models.pedido_online import PedidoOnline
    sale, _ = _get_sale_or_archive(sale_id, tid())
    if not sale:
        from flask import abort; abort(404)
    store_name = current_user.tenant.store_name or 'Vendix'

    # Dados do cliente — pode vir do cadastro ou do pedido online
    pedido_online = PedidoOnline.query.filter_by(sale_id=sale_id, tenant_id=tid()).first()
    cli_nome  = (sale.customer.name  if sale.customer else None) or (pedido_online.cliente_nome if pedido_online else None)
    cli_tel   = (sale.customer.phone if sale.customer else None) or (pedido_online.cliente_tel  if pedido_online else None)
    cli_end   = pedido_online.endereco if pedido_online else None

    # Monta, por item, o nome do combo e as linhas "└ 5x Gelo" (fixos + escolhidos)
    from app.combo_grupos import linhas_cupom
    combo_map, nome_item = {}, {}
    for item in sale.items:
        fixos = []
        if item.product_id:
            fixos = [(ci.component.name, ci.quantity) for ci in
                     ComboItem.query.filter_by(combo_id=item.product_id).all() if ci.component]
        nome_item[item.id], linhas = linhas_cupom(item, fixos)
        if linhas:
            combo_map[item.id] = linhas

    W = current_user.tenant.recibo_cols
    INIT   = b'\x1b@'
    CP850  = b'\x1bt\x02'   # seleciona code page PC850 (suporte a ã õ ç etc.)
    CENTER = b'\x1ba\x01'
    LEFT   = b'\x1ba\x00'
    BON    = b'\x1bE\x01'
    BIG    = b'\x1d!\x11'
    NORM   = b'\x1d!\x00'
    CUT    = b'\x1dV\x01'
    NL     = b'\n'

    def enc(s):  return s.encode('cp850', errors='replace')
    def ctr(s):  return CENTER + enc(s[:W].center(W)) + NL
    def lft(s):  return LEFT   + enc(s[:W]) + NL
    def cols(l, r):
        r = str(r); l = str(l)[:W - len(r) - 1]
        return LEFT + enc(l.ljust(W - len(r)) + r) + NL
    def sep(c='-'): return LEFT + enc(c * W) + NL

    def cabecalho():
        d  = INIT + CP850 + BON
        d += CENTER + enc(parts[0].upper().center(W)) + NL
        if len(parts) > 1:
            d += ctr(f'* {parts[1].upper()} *')
        d += sep('=')
        d += CENTER + BIG + enc(f'PEDIDO #{sale.sale_number or sale.id}'.center(W // 2)) + NORM + NL
        d += ctr(f'{date_str}  |  {time_str}')
        d += sep('=')
        return d

    # Colunas: PRODUTO | QTD | TOTAL, separadas por barras verticais que se
    # alinham em todas as linhas formando um "traço" contínuo entre as colunas.
    QTY_W, TOT_W = 3, 8
    RIGHT_W = 1 + QTY_W + 1 + TOT_W        # '|' + QTD + '|' + TOTAL
    NAME_W  = W - RIGHT_W                  # largura da coluna do produto

    def _dir(qtd_str, tot_str):
        """Bloco à direita com barras: |QTD|TOTAL, cada um alinhado à direita."""
        return '|' + qtd_str.rjust(QTY_W) + '|' + tot_str.rjust(TOT_W)

    def itens_com_combo():
        d  = LEFT + enc('PRODUTO'.ljust(NAME_W) + _dir('QTD', 'TOTAL')) + NL
        d += sep()
        def _wrap_words(text, width):
            """Quebra texto em linhas respeitando palavras inteiras."""
            words, lines, cur = text.split(), [], ''
            for w in words:
                if cur and len(cur) + 1 + len(w) > width:
                    lines.append(cur)
                    cur = w
                else:
                    cur = (cur + ' ' + w).strip()
            if cur:
                lines.append(cur)
            return lines or ['']

        for item in sale.items:
            full_nm = nome_item.get(item.id) or item.product_name
            qtd_str = str(int(item.quantity))
            tot_str = f'R${item.total:.2f}'
            # Nome quebra dentro da coluna PRODUTO; QTD e TOTAL ficam na 1ª linha.
            # As barras verticais aparecem em todas as linhas para o traço não
            # cortar entre as colunas.
            linhas_nm = _wrap_words(full_nm, NAME_W)
            nome1 = linhas_nm[0][:NAME_W].ljust(NAME_W)
            d += LEFT + enc(nome1 + _dir(qtd_str, tot_str)) + NL
            for extra in linhas_nm[1:]:
                d += LEFT + enc(extra[:NAME_W].ljust(NAME_W) + _dir('', '')) + NL
            # Composição do combo — mantém as barras; a qtd do item vai na QTD
            for c_nome, c_qtd in combo_map.get(item.id, []):
                comp_name = f'  └ {int(c_qtd)}x {c_nome}'[:NAME_W].ljust(NAME_W)
                d += LEFT + enc(comp_name + _dir('', '')) + NL
            d += sep('.')
        d += sep()
        return d

    def bloco_cliente():
        """Monta bloco nome + endereço + telefone para as duas vias."""
        d = b''
        if not cli_nome and not cli_end:
            return d
        if cli_nome:
            d += lft(f'Cliente: {cli_nome}')
        if sale.delivery_mode == 'entrega':
            if cli_end:
                # Suporta formato novo "rua - num - comp - bairro - REF: x"
                # e formato legado "Rua: x | Número: y | ..."
                if ' | ' in cli_end:
                    partes = [p.strip() for p in cli_end.split(' | ') if p.strip()]
                else:
                    partes = [p.strip() for p in cli_end.split(' - ') if p.strip()]
                labels = ['Rua:', 'Número:', 'Complemento:', 'Bairro:', 'Referência:']
                # formato legado já vem com label; formato novo não tem
                if partes and not any(partes[0].startswith(lb) for lb in labels):
                    rotulos = ['Rua:', 'Número:', 'Complemento:', 'Bairro:', 'Referência:']
                    for idx2, parte in enumerate(partes):
                        rot = rotulos[idx2] if idx2 < len(rotulos) else ''
                        if rot == 'Referência:' or parte.startswith('REF:'):
                            d += lft(f'Referencia: {parte.replace("REF:", "").strip()}')
                        elif rot:
                            d += lft(f'{rot} {parte}')
                        else:
                            d += lft(parte)
                else:
                    for parte in partes:
                        d += lft(parte)
            elif sale.customer:
                c = sale.customer
                rua    = c.address or ''
                num    = getattr(c, 'address_number', None) or ''
                ref    = getattr(c, 'address_ref', None) or ''
                bairro = c.bairro or (c.neighborhood.name if c.neighborhood else '')
                if rua or num:
                    d += lft(f'End: {rua}{"  n° " + num if num else ""}')
                if bairro:
                    d += lft(f'Bairro: {bairro}')
                if ref:
                    d += lft(f'Ref: {ref}')
            if cli_tel:
                d += lft(f'Tel: {cli_tel}')
        return d

    parts    = store_name.split(' ', 1)
    dt       = sale.created_at
    date_str = dt.strftime('%d/%m/%Y') if dt else ''
    time_str = dt.strftime('%H:%M')    if dt else ''

    # Acréscimo do cartão embutido no total (derivado dos campos salvos)
    _acr_cartao = round((sale.total or 0) - (sale.subtotal or 0) + (sale.discount or 0) - (sale.delivery_fee or 0), 2)

    pgto_map = {
        'dinheiro':'Dinheiro','cartao_credito':'Credito','cartao_debito':'Debito',
        'pix':'Pix','conta':'Conta','funcionario':'Funcionario',
        'entrega_dinheiro':'Dinheiro','entrega_pix':'Pix',
        'entrega_cartao_credito':'Credito','entrega_cartao_debito':'Debito',
        'combinado':'Combinado',
    }

    # ── VIA 1: CAIXA (itens + pagamento) ─────────────────────────────────────
    data  = cabecalho()
    bloco = bloco_cliente()
    if bloco:
        data += bloco
        data += sep()
    data += itens_com_combo()
    data += cols('Subtotal', f'R${sale.subtotal:.2f}')
    if sale.delivery_fee and sale.delivery_fee > 0:
        data += cols('Taxa Entrega', f'R${sale.delivery_fee:.2f}')
    if sale.discount and sale.discount > 0:
        data += cols('Desconto', f'-R${sale.discount:.2f}')
    if _acr_cartao > 0.01:
        data += cols('Acrescimo Cartao', f'R${_acr_cartao:.2f}')
    data += sep('=')
    data += LEFT + enc('TOTAL'.ljust(W-12) + f'R${sale.total:.2f}'.rjust(12)) + NL
    data += sep('=')
    if sale.payment_method == 'combinado':
        data += cols('Pagamento', sale.payment_label)  # ex.: Credito + Pix
        for e in sale.payment_entries_list:
            lbl = pgto_map.get(e.get('method'), e.get('method') or '')
            data += cols(f'  {lbl}', f'R${float(e.get("amount", 0)):.2f}')
    else:
        data += cols('Pagamento', pgto_map.get(sale.payment_method, sale.payment_method))
    if sale.payment_method in ('dinheiro','entrega_dinheiro') and sale.amount_paid:
        data += cols('  Recebido', f'R${sale.amount_paid:.2f}')
    if sale.change_amount and sale.change_amount > 0:
        data += cols('  Troco', f'R${sale.change_amount:.2f}')
    if sale.notes:
        data += sep()
        data += lft(f'Obs: {sale.notes}')
    data += sep()
    data += ctr('Obrigado pela preferencia!')
    data += ctr('Volte sempre!')
    data += NL * 4
    data += CUT

    # ── VIA 2: CLIENTE/MOTOBOY (itens + totais para cobrança na entrega) ──────
    data += cabecalho()
    if bloco:
        data += bloco
        data += sep()
    data += itens_com_combo()
    data += cols('Subtotal', f'R${sale.subtotal:.2f}')
    if sale.delivery_fee and sale.delivery_fee > 0:
        data += cols('Taxa Entrega', f'R${sale.delivery_fee:.2f}')
    if sale.discount and sale.discount > 0:
        data += cols('Desconto', f'-R${sale.discount:.2f}')
    if _acr_cartao > 0.01:
        data += cols('Acrescimo Cartao', f'R${_acr_cartao:.2f}')
    data += sep('=')
    data += LEFT + enc('TOTAL'.ljust(W-12) + f'R${sale.total:.2f}'.rjust(12)) + NL
    data += sep('=')
    if sale.payment_method == 'combinado':
        data += cols('Pagamento', sale.payment_label)
        for e in sale.payment_entries_list:
            lbl = pgto_map.get(e.get('method'), e.get('method') or '')
            data += cols(f'  {lbl}', f'R${float(e.get("amount", 0)):.2f}')
    else:
        data += cols('Pagamento', pgto_map.get(sale.payment_method, sale.payment_method))
    if sale.notes:
        data += sep()
        data += lft(f'Obs: {sale.notes}')
    data += sep()
    data += ctr('Obrigado pela preferencia!')
    data += NL * 4
    data += CUT

    from flask import Response
    return Response(data, mimetype='application/octet-stream')


def _remover_vales_da_venda(sale):
    """Venda cancelada não pode continuar descontando do funcionário."""
    from app.models.vale import Vale
    for v in Vale.query.filter_by(tenant_id=sale.tenant_id, sale_id=sale.id).all():
        db.session.delete(v)


@sales_bp.route('/<int:sale_id>/cancelar', methods=['POST'])
@login_required
def cancelar(sale_id):
    from datetime import datetime
    # Trava a venda: dois cliques/abas ao mesmo tempo não devolvem o estoque duas vezes
    sale = Sale.query.filter_by(id=sale_id, tenant_id=tid()).with_for_update().first_or_404()
    # Venda já cancelada: não devolve o estoque de novo (clique duplo / reenvio do formulário)
    if sale.status == 'cancelled':
        flash('Esta venda já estava cancelada.', 'warning')
        return redirect(url_for('sales.detalhe', sale_id=sale_id))
    motivo      = request.form.get('cancel_reason', '').strip()
    op_username = request.form.get('op_username', '').strip()
    op_password = request.form.get('op_password', '').strip()
    if not motivo:
        flash('Informe o motivo do cancelamento.', 'danger')
        return redirect(url_for('sales.detalhe', sale_id=sale_id))
    nome_resp, ok = autenticar_operador(tid(), op_username, op_password)
    if not ok:
        flash('Usuário ou senha incorretos.', 'danger')
        return redirect(url_for('sales.detalhe', sale_id=sale_id))
    sale.status = 'cancelled'
    sale.cancelled_at = datetime.now()
    sale.cancelled_by_id = _user_id()
    sale.cancelled_by_name = nome_resp
    sale.cancel_reason = motivo

    # Devolve estoque, registra movimentação e tira o vale do funcionário (se houver)
    from app.estoque import devolver_estoque
    devolver_estoque(sale, tid(), _user_id(), current_user.display_name or current_user.username, motivo)
    _remover_vales_da_venda(sale)

    db.session.commit()
    flash('Venda cancelada.', 'warning')
    return redirect(url_for('sales.index'))

@sales_bp.route('/cancelamentos')
@login_required
def cancelamentos():
    from datetime import date
    filtro_de  = request.args.get('de', '')
    filtro_ate = request.args.get('ate', '')

    query = Sale.query.filter_by(tenant_id=tid(), status='cancelled')

    if filtro_de:
        try:
            query = query.filter(Sale.cancelled_at >= filtro_de)
        except Exception:
            pass
    if filtro_ate:
        try:
            query = query.filter(db.func.date(Sale.cancelled_at) <= filtro_ate)
        except Exception:
            pass

    vendas = query.order_by(Sale.cancelled_at.desc()).all()
    total_cancelado = sum(v.total for v in vendas)

    return render_template('sales/cancelamentos.html',
        vendas=vendas, total_cancelado=total_cancelado,
        filtro_de=filtro_de, filtro_ate=filtro_ate)


@sales_bp.route('/auditoria-descontos')
@login_required
def auditoria_descontos():
    filtro_de  = request.args.get('de', '')
    filtro_ate = request.args.get('ate', '')

    query = Sale.query.filter(
        Sale.tenant_id == tid(),
        Sale.status != 'cancelled',
        Sale.discount > 0,
    )

    if filtro_de:
        try:
            query = query.filter(Sale.created_at >= filtro_de)
        except Exception:
            pass
    if filtro_ate:
        try:
            query = query.filter(db.func.date(Sale.created_at) <= filtro_ate)
        except Exception:
            pass

    vendas = query.order_by(Sale.created_at.desc()).all()
    total_desconto = sum(v.discount or 0 for v in vendas)
    total_vendido  = sum(v.total for v in vendas)

    return render_template('sales/auditoria_descontos.html',
        vendas=vendas, total_desconto=total_desconto, total_vendido=total_vendido,
        filtro_de=filtro_de, filtro_ate=filtro_ate)

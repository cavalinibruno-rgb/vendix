"""Recebe o que o programa Vendix registrou SEM INTERNET (abrir caixa, vendas,
fechar caixa), na ordem em que aconteceu e com os horários reais.

Cada evento tem um id único (uuid): reenviar o mesmo evento nunca duplica nada.
"""
import json
from datetime import datetime, timedelta

from flask import Blueprint, request, jsonify
from flask_login import login_required, current_user

from app import db
from app.models.cash import CashRegister

offline_bp = Blueprint('offline', __name__, url_prefix='/offline')


def _tid():
    return current_user.tenant_id


def _hora(valor):
    """Hora local (ISO) em que aconteceu. Inválida, no futuro ou com mais de 60 dias → agora."""
    from app.routes.sales import hora_do_cliente
    dt = hora_do_cliente(valor)
    if dt is None:
        return datetime.now()
    agora = datetime.now()
    if dt > agora + timedelta(minutes=10) or dt < agora - timedelta(days=60):
        return agora
    return dt


def _uuid(v):
    return (str(v or '').strip()[:40]) or None


def _do_operador(caixa):
    """O caixa é do usuário logado?"""
    uid = current_user.id
    if isinstance(uid, str) and uid.startswith('e_'):
        return caixa.operator_employee_id == int(uid[2:])
    return caixa.opened_by == uid and caixa.operator_employee_id is None


def _caixa_ref(ref):
    """'off:<uuid>' → caixa aberto sem internet; número → caixa do servidor."""
    ref = str(ref or '')
    if ref.startswith('off:'):
        c = CashRegister.query.filter_by(tenant_id=_tid(), client_uuid=ref[4:][:40]).first()
    else:
        try:
            c = CashRegister.query.filter_by(tenant_id=_tid(), id=int(ref)).first()
        except ValueError:
            c = None
    return c if c and _do_operador(c) else None


def _abrir(ev):
    u = _uuid(ev.get('uuid'))
    if not u:
        return {'erro': 'sem id'}
    ja = CashRegister.query.filter_by(tenant_id=_tid(), client_uuid=u).first()
    if ja:
        return {'ok': True, 'caixa_id': ja.id, 'repetido': True}
    uid = current_user.id
    emp_id = int(uid[2:]) if isinstance(uid, str) and uid.startswith('e_') else None
    try:
        troco = round(float(ev.get('troco') or 0), 2)
    except (TypeError, ValueError):
        troco = 0.0
    c = CashRegister(
        tenant_id=_tid(),
        opened_by=None if emp_id else uid,
        operator_employee_id=emp_id,
        operator_name=current_user.display_name or current_user.username,
        opening_amount=troco,
        status='open',
        opened_at=_hora(ev.get('em')),
        client_uuid=u,
        notes='Aberto sem internet (programa Vendix)',
    )
    db.session.add(c)
    db.session.commit()
    return {'ok': True, 'caixa_id': c.id}


def _venda(ev):
    from app.routes.sales import _registrar_venda
    caixa = _caixa_ref(ev.get('caixa_ref'))
    if not caixa:
        return {'erro': 'Caixa da venda não encontrado para este usuário.'}
    dados = dict(ev.get('venda') or {})
    dados['client_uuid'] = _uuid(ev.get('uuid'))
    dados['offline'] = True
    dados['offline_at'] = ev.get('em')
    r = _registrar_venda(dados, caixa_forcado=caixa)
    resp, status = (r if isinstance(r, tuple) else (r, 200))
    corpo = resp.get_json(silent=True) or {}
    if corpo.get('sale_id'):
        return {'ok': True, 'sale_id': corpo['sale_id']}
    return {'erro': corpo.get('error') or f'erro {status}'}


def _fechar(ev):
    from app.routes.cash import _esperado, _NAO_DINHEIRO
    caixa = _caixa_ref(ev.get('caixa_ref'))
    if not caixa:
        return {'erro': 'Caixa não encontrado para este usuário.'}
    if caixa.status == 'closed':
        return {'ok': True, 'caixa_id': caixa.id, 'repetido': True}
    quando = _hora(ev.get('em'))
    cont = ev.get('contado') or {}

    def f(k):
        try:
            return round(float(cont.get(k) or 0), 2)
        except (TypeError, ValueError):
            return 0.0
    sis = _esperado(caixa, quando)['sis']
    op = {'dinheiro': f('dinheiro'), 'credito': f('credito'), 'debito': f('debito'), 'pix': f('pix'),
          'conta': sis['conta'], 'funcionario': sis['funcionario']}
    caixa.closing_amount = sum(v for k, v in op.items() if k not in _NAO_DINHEIRO)
    op['_sistema'] = sis
    op['_offline'] = True
    caixa.closing_data = json.dumps(op)
    uid = current_user.id
    caixa.closed_by = None if (isinstance(uid, str) and uid.startswith('e_')) else uid
    caixa.closed_at = quando
    caixa.status = 'closed'
    obs = str(ev.get('obs') or '').strip()
    caixa.notes = ((caixa.notes + ' · ') if caixa.notes else '') + 'Fechado sem internet' + (f': {obs}' if obs else '')
    db.session.commit()
    return {'ok': True, 'caixa_id': caixa.id}


# ── Clientes e endereços cadastrados sem internet ──────────────────
def _bairro(nid):
    from app.models.customer import Neighborhood
    try:
        return Neighborhood.query.filter_by(id=int(nid), tenant_id=_tid()).first() if nid else None
    except (TypeError, ValueError):
        return None


def cliente_por_ref(ref):
    """'novo:<uuid>' → cliente cadastrado sem internet; número → cliente do servidor."""
    from app.models.customer import Customer
    ref = str(ref or '')
    if ref.startswith('novo:'):
        return Customer.query.filter_by(tenant_id=_tid(), client_uuid=ref[5:][:40]).first()
    try:
        return Customer.query.filter_by(tenant_id=_tid(), id=int(ref)).first()
    except ValueError:
        return None


def garantir_cadastros(itens):
    """Cria (uma vez só, pelo uuid) clientes e endereços cadastrados sem internet.
    Devolve os uuids já existentes/criados."""
    from app.models.customer import Customer
    from app.models.customer_address import CustomerAddress
    feitos = []
    for it in (itens or [])[:500]:
        u = _uuid(it.get('uuid'))
        if not u:
            continue
        if it.get('tipo') == 'cliente':
            if not Customer.query.filter_by(tenant_id=_tid(), client_uuid=u).first():
                nome = str(it.get('name') or '').strip()[:128]
                if not nome:
                    continue
                n = _bairro(it.get('neighborhood_id'))
                db.session.add(Customer(
                    tenant_id=_tid(), client_uuid=u, name=nome, phone=str(it.get('phone') or '').strip()[:32],
                    cep=str(it.get('cep') or '').strip()[:9], address=str(it.get('address') or '').strip()[:256],
                    neighborhood_id=n.id if n else None, delivery_fee=n.delivery_fee if n else 0,
                ))
                db.session.commit()
            feitos.append(u)
        elif it.get('tipo') == 'endereco':
            if not CustomerAddress.query.filter_by(tenant_id=_tid(), client_uuid=u).first():
                c = cliente_por_ref(it.get('customer_ref'))
                if not c:
                    continue                       # cliente ainda não existe: tenta na próxima
                n = _bairro(it.get('neighborhood_id'))
                db.session.add(CustomerAddress(
                    tenant_id=_tid(), customer_id=c.id, client_uuid=u,
                    label=(str(it.get('label') or '').strip() or 'Endereço')[:64],
                    address=str(it.get('address') or '').strip()[:256],
                    neighborhood_id=n.id if n else None, delivery_fee=n.delivery_fee if n else 0,
                ))
                db.session.commit()
            feitos.append(u)
    return feitos


@offline_bp.route('/cadastros', methods=['POST'])
@login_required
def cadastros():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify({'feitos': garantir_cadastros(data.get('itens'))})
    except Exception as e:   # noqa: BLE001
        db.session.rollback()
        return jsonify({'feitos': [], 'erro': str(e)}), 500


def _entregue(ev):
    """Entrega marcada como entregue sem internet (venda feita sem internet ou do servidor)."""
    from app.models.sale import Sale
    ref = str(ev.get('venda_ref') or '')
    if ref.startswith('id:'):
        try:
            s = Sale.query.filter_by(tenant_id=_tid(), id=int(ref[3:])).first()
        except ValueError:
            s = None
    else:
        s = Sale.query.filter_by(tenant_id=_tid(), client_uuid=ref[:40]).first()
    if not s:
        return {'erro': 'Entrega não encontrada.'}
    if s.status != 'confirmed':
        return {'ok': True, 'cancelada': True}
    quando = _hora(ev.get('em'))
    if s.dispatched_at is None:
        s.dispatched_at = quando
    if s.delivered_at is None:
        s.delivered_at = quando
    db.session.commit()
    return {'ok': True, 'sale_id': s.id}


def _fiado(ev):
    """Pagamento de fiado recebido sem internet: entra no caixa em que foi recebido."""
    from app.models.account import AccountPayment
    u = _uuid(ev.get('uuid'))
    if not u:
        return {'erro': 'sem id'}
    if AccountPayment.query.filter_by(tenant_id=_tid(), client_uuid=u).first():
        return {'ok': True, 'repetido': True}
    caixa = _caixa_ref(ev.get('caixa_ref'))
    if not caixa:
        return {'erro': 'Caixa do recebimento não encontrado para este usuário.'}
    cli = cliente_por_ref(ev.get('customer_ref'))
    if not cli:
        return {'erro': 'Cliente do fiado não encontrado.'}
    try:
        valor = round(float(ev.get('valor') or 0), 2)
    except (TypeError, ValueError):
        valor = 0
    if valor <= 0:
        return {'ok': True, 'ignorado': True}
    forma = ev.get('forma') if ev.get('forma') in ('dinheiro', 'pix', 'credito', 'debito') else 'dinheiro'
    uid = current_user.id
    db.session.add(AccountPayment(
        tenant_id=_tid(), customer_id=cli.id, amount=valor, payment_method=forma,
        notes=(str(ev.get('obs') or '').strip()[:500] or None), cash_register_id=caixa.id,
        created_by=None if (isinstance(uid, str) and uid.startswith('e_')) else uid,
        created_by_name=current_user.display_name or current_user.username,
        created_at=_hora(ev.get('em')), client_uuid=u,
    ))
    db.session.commit()
    return {'ok': True}


def _valor(ev):
    try:
        return round(float(ev.get('valor') or 0), 2)
    except (TypeError, ValueError):
        return 0.0


def _retirada(ev):
    """Retirada (sangria) feita sem internet."""
    from app.models.cash_withdrawal import CashWithdrawal
    u = _uuid(ev.get('uuid'))
    if not u:
        return {'erro': 'sem id'}
    if CashWithdrawal.query.filter_by(tenant_id=_tid(), client_uuid=u).first():
        return {'ok': True, 'repetido': True}
    caixa = _caixa_ref(ev.get('caixa_ref'))
    if not caixa:
        return {'erro': 'Caixa da retirada não encontrado para este usuário.'}
    if _valor(ev) <= 0:
        return {'ok': True, 'ignorado': True}
    db.session.add(CashWithdrawal(
        tenant_id=_tid(), cash_register_id=caixa.id, amount=_valor(ev),
        motivo=(str(ev.get('motivo') or '').strip() or 'Retirada')[:256],
        operator_name=current_user.display_name or current_user.username,
        created_at=_hora(ev.get('em')), client_uuid=u,
    ))
    db.session.commit()
    return {'ok': True}


def _despesa(ev):
    """Despesa paga pelo caixa sem internet."""
    from app.models.expense import Expense
    u = _uuid(ev.get('uuid'))
    if not u:
        return {'erro': 'sem id'}
    if Expense.query.filter_by(tenant_id=_tid(), client_uuid=u).first():
        return {'ok': True, 'repetido': True}
    caixa = _caixa_ref(ev.get('caixa_ref'))
    if not caixa:
        return {'erro': 'Caixa da despesa não encontrado para este usuário.'}
    if _valor(ev) <= 0:
        return {'ok': True, 'ignorado': True}
    quando = _hora(ev.get('em'))
    db.session.add(Expense(
        tenant_id=_tid(), cash_register_id=caixa.id, date=quando.date(),
        category=(str(ev.get('categoria') or '').strip() or 'Outros')[:64],
        description=(str(ev.get('descricao') or '').strip()[:256] or None),
        amount=_valor(ev), payment_method='pix' if ev.get('forma') == 'pix' else 'dinheiro',
        operator_name=current_user.display_name or current_user.username,
        created_at=quando, client_uuid=u,
    ))
    db.session.commit()
    return {'ok': True}


@offline_bp.route('/sincronizar', methods=['POST'])
@login_required
def sincronizar():
    """Recebe {chave, eventos:[...]} em ordem. Para no primeiro erro (a ordem importa)."""
    data = request.get_json(silent=True) or {}
    chave = f'{current_user.tenant_id}_{current_user.id}'
    if str(data.get('chave')) != chave:
        return jsonify({'erro': 'Estes registros são de outro usuário.', 'feitos': []}), 409
    feitos, erro = [], None
    for ev in (data.get('eventos') or [])[:500]:
        tipo = ev.get('tipo')
        try:
            r = {'abrir': _abrir, 'venda': _venda, 'fechar': _fechar, 'entregue': _entregue, 'fiado': _fiado,
                 'retirada': _retirada, 'despesa': _despesa}.get(tipo, lambda e: {'erro': 'tipo inválido'})(ev)
        except Exception as e:   # noqa: BLE001
            db.session.rollback()
            r = {'erro': str(e)}
        if r.get('ok'):
            feitos.append(ev.get('uuid'))
        else:
            erro = {'uuid': ev.get('uuid'), 'tipo': tipo, 'erro': r.get('erro')}
            break
    return jsonify({'feitos': feitos, 'erro': erro})


def _entregas_pendentes(caixa):
    """Entregas deste caixa ainda não concluídas (para marcar como entregue sem internet)."""
    from app.models.sale import Sale
    from app.routes.cash import _METODO_CAT
    out = []
    for s in Sale.query.filter(Sale.tenant_id == caixa.tenant_id, Sale.cash_register_id == caixa.id,
                               Sale.status == 'confirmed', Sale.delivery_mode == 'entrega',
                               Sale.delivered_at == None).limit(100).all():   # noqa: E711
        try:
            ent = json.loads(s.payment_entries) if s.payment_entries else []
        except (TypeError, ValueError):
            ent = []
        formas = ([{'method': _METODO_CAT.get(e.get('method'), e.get('method')), 'amount': float(e.get('amount') or 0)} for e in ent]
                  or [{'method': _METODO_CAT.get(s.payment_method, s.payment_method), 'amount': float(s.total or 0)}])
        out.append({'id': s.id, 'cliente': s.customer.name if s.customer else '', 'endereco': s.delivery_address or '',
                    'total': float(s.total or 0), 'formas': formas})
    return out


def meta_usuario():
    """Dados do usuário logado para o programa Vendix guardar (login e caixa sem internet).
    O caixa só é consultado quando a página foi aberta pelo programa (Electron)."""
    try:
        if not current_user.is_authenticated or not current_user.tenant_id:
            return None
        info = {
            'chave': f'{current_user.tenant_id}_{current_user.id}',
            'nome': current_user.display_name or current_user.username,
            'loja': current_user.tenant.store_name if current_user.tenant else '',
        }
        if 'Electron' in (request.headers.get('User-Agent') or ''):
            from app.models.expense import CATEGORIAS
            info['categorias'] = list(CATEGORIAS)
            from app.routes.cash import caixa_aberto
            c = caixa_aberto()
            info['caixa'] = {'id': c.id, 'troco': c.opening_amount or 0,
                             'aberto_em': c.opened_at.astimezone().isoformat(timespec='seconds') if c.opened_at else '',   # com fuso
                             'entregas': _entregas_pendentes(c)} if c else None
        return info
    except Exception:   # noqa: BLE001 — nunca quebra a página
        return None

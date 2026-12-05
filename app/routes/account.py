from flask import Blueprint, render_template, redirect, url_for, request, flash
from flask_login import login_required, current_user
from app import db
from app.models.customer import Customer
from app.models.sale import Sale
from app.models.account import AccountPayment

account_bp = Blueprint('account', __name__, url_prefix='/conta')

def tid():
    return current_user.tenant_id

@account_bp.route('/')
@login_required
def index():
    clientes = Customer.query.filter_by(tenant_id=tid()).order_by(Customer.name).all()

    # calcula saldo devedor de cada cliente
    devedores = []
    for c in clientes:
        total_conta = sum(
            s.total for s in c.sales
            if s.tenant_id == tid() and s.status == 'confirmed' and s.payment_method == 'conta'
        )
        total_pago = sum(
            p.amount for p in c.payments
            if p.tenant_id == tid()
        )
        saldo = total_conta - total_pago
        if saldo > 0.001:
            devedores.append({'customer': c, 'saldo': saldo})

    devedores.sort(key=lambda x: x['saldo'], reverse=True)
    return render_template('account/index.html', devedores=devedores)

@account_bp.route('/<int:customer_id>')
@login_required
def detalhe(customer_id):
    cliente = Customer.query.filter_by(id=customer_id, tenant_id=tid()).first_or_404()

    vendas_conta = Sale.query.filter_by(
        tenant_id=tid(), customer_id=customer_id,
        payment_method='conta', status='confirmed'
    ).order_by(Sale.created_at.desc()).all()

    pagamentos = AccountPayment.query.filter_by(
        tenant_id=tid(), customer_id=customer_id
    ).order_by(AccountPayment.created_at.desc()).all()

    total_conta = sum(v.total for v in vendas_conta)
    total_pago  = sum(p.amount for p in pagamentos)
    saldo       = total_conta - total_pago

    return render_template('account/detalhe.html',
        cliente=cliente,
        vendas_conta=vendas_conta,
        pagamentos=pagamentos,
        total_conta=total_conta,
        total_pago=total_pago,
        saldo=saldo,
    )

@account_bp.route('/<int:customer_id>/pagar', methods=['POST'])
@login_required
def pagar(customer_id):
    cliente = Customer.query.filter_by(id=customer_id, tenant_id=tid()).first_or_404()
    try:
        valor = float((request.form.get('amount', '0') or '0').replace(',', '.'))
    except ValueError:
        valor = 0
    notes = request.form.get('notes', '').strip()
    forma = request.form.get('payment_method', 'dinheiro')
    if forma not in ('dinheiro', 'pix', 'credito', 'debito'):
        forma = 'dinheiro'

    if valor <= 0:
        flash('Informe um valor válido.', 'danger')
        return redirect(url_for('account.detalhe', customer_id=customer_id))

    # O dinheiro do fiado entra no caixa de quem recebe; sem isso ele aparecia
    # como sobra no fechamento.
    from app.routes.cash import caixa_aberto
    caixa = caixa_aberto()
    if caixa is None:
        flash('Abra o seu caixa para receber o pagamento — o valor entra no caixa de quem recebe.', 'warning')
        return redirect(url_for('account.detalhe', customer_id=customer_id))

    pagamento = AccountPayment(
        tenant_id=tid(),
        customer_id=customer_id,
        amount=valor,
        notes=notes,
        # Funcionário (EmployeeLoginProxy) não está na tabela users; grava só o nome.
        created_by=None if current_user.is_employee else current_user.id,
        created_by_name=current_user.display_name or current_user.username,
        payment_method=forma,
        cash_register_id=caixa.id,
    )
    db.session.add(pagamento)
    db.session.commit()
    flash(f'Pagamento de R$ {valor:.2f} registrado para {cliente.name}.', 'success')
    return redirect(url_for('account.detalhe', customer_id=customer_id, imprimir=pagamento.id))


_FORMAS = {'dinheiro': 'Dinheiro', 'pix': 'Pix', 'credito': 'Cartão crédito', 'debito': 'Cartão débito'}


def _dados_recibo(pid):
    """Pagamento + saldo devedor logo após ele (reimpressão mostra o saldo daquele momento)."""
    p = AccountPayment.query.filter_by(id=pid, tenant_id=tid()).first_or_404()
    vendido = sum(s.total for s in Sale.query.filter(
        Sale.tenant_id == tid(), Sale.customer_id == p.customer_id, Sale.payment_method == 'conta',
        Sale.status == 'confirmed', Sale.created_at <= p.created_at).all())
    pago = sum(x.amount for x in AccountPayment.query.filter(
        AccountPayment.tenant_id == tid(), AccountPayment.customer_id == p.customer_id,
        AccountPayment.id <= p.id).all())
    return p, max(round(vendido - pago, 2), 0)


@account_bp.route('/pagamento/<int:pid>/escpos')
@login_required
def recibo_escpos(pid):
    from flask import Response
    p, saldo = _dados_recibo(pid)
    W = current_user.tenant.recibo_cols
    INIT, CP850 = b'\x1b@', b'\x1bt\x02'
    CENTER, LEFT = b'\x1ba\x01', b'\x1ba\x00'
    BON, BOFF = b'\x1bE\x01', b'\x1bE\x00'
    BIG, NORM = b'\x1d!\x11', b'\x1d!\x00'
    CUT, NL = b'\x1dV\x01', b'\n'

    def enc(t):  return t.encode('cp850', errors='replace')
    def ctr(t):  return CENTER + enc(t[:W].center(W)) + NL
    def lft(t):  return LEFT + enc(t[:W]) + NL
    def cols(l, r):
        r = str(r); l = str(l)[:W - len(r) - 1]
        return LEFT + enc(l.ljust(W - len(r)) + r) + NL
    def sep(c='-'): return LEFT + enc(c * W) + NL

    d  = INIT + CP850
    d += CENTER + BON + enc((current_user.tenant.store_name or 'Vendix').upper()[:W].center(W)) + BOFF + NL
    d += sep('=')
    d += ctr('RECIBO - PAGAMENTO DE CONTA')
    d += sep('=')
    d += cols('Data', p.created_at.strftime('%d/%m/%Y %H:%M'))
    d += lft(f'Cliente: {p.customer.name}')
    d += cols('Forma', _FORMAS.get(p.payment_method, 'Dinheiro'))
    d += cols('Recebido por', (p.created_by_name or '-')[:24])
    if p.notes:
        d += lft(f'Obs: {p.notes}')
    d += sep()
    d += CENTER + BIG + BON + enc(f'R$ {p.amount:.2f}'.center(W // 2)) + NORM + BOFF + NL
    d += sep()
    d += cols('Saldo restante', f'R$ {saldo:.2f}')
    d += NL * 3 + ctr('_' * min(W, 32)) + ctr('Assinatura')
    d += NL * 4 + CUT
    return Response(d, mimetype='application/octet-stream')


@account_bp.route('/pagamento/<int:pid>/imprimir')
@login_required
def recibo_html(pid):
    p, saldo = _dados_recibo(pid)
    return render_template('account/recibo.html', p=p, saldo=saldo,
                           forma=_FORMAS.get(p.payment_method, 'Dinheiro'))

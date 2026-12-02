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
    return redirect(url_for('account.detalhe', customer_id=customer_id))

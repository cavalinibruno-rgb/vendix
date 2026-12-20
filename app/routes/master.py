from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify
from flask_login import login_required, current_user
from app import db
from app.models.tenant import Tenant
from app.models.user import User
from app.models.sale import Sale, SaleItem
from app.models.sale_archive import SaleArchive
from datetime import datetime, timedelta
import json
from werkzeug.security import generate_password_hash
from functools import wraps
import re
import unicodedata

master_bp = Blueprint('master', __name__, url_prefix='/master')

# Preços dos planos (edite aqui conforme necessário)
PRECO_MENSAL = 99.90
PRECO_ANUAL  = 990.00

def master_required(f):
    @wraps(f)
    def decorated(*args, **kwargs):
        if getattr(current_user, 'master_visitante', False):
            return redirect(url_for('auth.master_sair_loja'))
        if not current_user.is_authenticated or not current_user.is_master:
            return redirect(url_for('auth.login'))
        return f(*args, **kwargs)
    return decorated

@master_bp.route('/escolher')
@login_required
@master_required
def escolher():
    """Após o 2FA: painel master ou entrar em qualquer loja."""
    lojas = Tenant.query.order_by(Tenant.store_name).all()
    return render_template('master/escolher.html', lojas=lojas)


@master_bp.route('/entrar-loja/<int:tenant_id>', methods=['POST'])
@login_required
@master_required
def entrar_loja(tenant_id):
    from flask import session
    loja = Tenant.query.get_or_404(tenant_id)
    session['master_loja'] = loja.id
    session.pop('loja_ativa', None)
    return redirect(url_for('dashboard.index'))


@master_bp.route('/')
@login_required
@master_required
def dashboard():
    q = request.args.get('q', '').strip()
    query = Tenant.query
    if q:
        like = f'%{q}%'
        query = query.filter(
            Tenant.store_name.ilike(like) |
            Tenant.email.ilike(like) |
            Tenant.phone.ilike(like)
        )
    tenants = query.order_by(Tenant.created_at.desc()).all()
    from app.models.master_config import MasterConfig
    msg_zap = MasterConfig.get('msg_whatsapp', MSG_WHATSAPP_PADRAO)
    return render_template('master/dashboard.html', tenants=tenants, q=q, conversao=_conversao_testes(),
                           msg_zap=msg_zap)


MSG_WHATSAPP_PADRAO = (
    'Olá! Aqui é o Bruno, do Vendix. 😊\n'
    'Vi que você criou a conta da [Nome da loja], seja muito bem-vindo!\n\n'
    'Estou aqui para te ajudar a deixar tudo funcionando nesses 7 dias de teste. '
    'Já conseguiu cadastrar seus produtos? Se quiser, me manda a lista dos que você mais vende '
    'que eu te mostro o jeito mais rápido de cadastrar.'
)


@master_bp.route('/mensagem-whatsapp', methods=['POST'])
@login_required
@master_required
def mensagem_whatsapp():
    from app.models.master_config import MasterConfig
    texto = (request.form.get('mensagem') or '').strip()
    MasterConfig.set('msg_whatsapp', texto or MSG_WHATSAPP_PADRAO)
    db.session.commit()
    flash('Mensagem do WhatsApp salva.', 'success')
    return redirect(url_for('master.dashboard'))


def _conversao_testes(semanas=6):
    """Testes grátis do site por semana de cadastro e quantos desses já pagaram."""
    agora = datetime.now()
    inicio_semana = (agora - timedelta(days=agora.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    desde = inicio_semana - timedelta(weeks=semanas - 1)
    linhas = []
    for i in range(semanas):
        ini = inicio_semana - timedelta(weeks=i)
        linhas.append({'ini': ini, 'fim': ini + timedelta(days=6), 'testes': 0, 'pagaram': 0, 'em_teste': 0})
    from app.models.pending_registration import PendingRegistration
    for t in Tenant.query.filter(Tenant.created_at >= desde, Tenant.matriz_id == None).all():
        if t.get_settings().get('origem') != 'site':
            continue
        # Checkout direto: o cadastro pendente (pagamento) veio ANTES da conta.
        # No teste grátis a conta nasce primeiro; a assinatura gera o pendente depois.
        if PendingRegistration.query.filter(PendingRegistration.email == t.email,
                                            PendingRegistration.created_at <= t.created_at).first():
            continue
        for l in linhas:
            if l['ini'] <= t.created_at < l['ini'] + timedelta(days=7):
                l['testes'] += 1
                if t.paid_at and t.plan != 'trial':
                    l['pagaram'] += 1
                elif t.plan == 'trial' and t.expires_at and t.expires_at > agora:
                    l['em_teste'] += 1
                break
    for l in linhas:
        l['taxa'] = round(100 * l['pagaram'] / l['testes'], 1) if l['testes'] else 0
    tot_t = sum(l['testes'] for l in linhas)
    tot_p = sum(l['pagaram'] for l in linhas)
    return {'linhas': linhas, 'testes': tot_t, 'pagaram': tot_p,
            'em_teste': sum(l['em_teste'] for l in linhas),
            'taxa': round(100 * tot_p / tot_t, 1) if tot_t else 0}

@master_bp.route('/tenant/novo', methods=['GET', 'POST'])
@login_required
@master_required
def tenant_novo():
    if request.method == 'POST':
        store_name   = request.form.get('store_name', '').strip()
        email        = request.form.get('email', '').strip().lower()
        phone        = request.form.get('phone', '').strip()
        password     = request.form.get('password', '').strip()
        plan         = request.form.get('plan', 'mensal')
        dias         = int(request.form.get('dias', 30))
        business_type = request.form.get('business_type', 'varejo')
        if business_type not in ('varejo', 'lanchonete'):
            business_type = 'varejo'
        cep          = request.form.get('cep', '').strip()
        street       = request.form.get('street', '').strip()
        number       = request.form.get('number', '').strip()
        neighborhood = request.form.get('neighborhood', '').strip()
        city         = request.form.get('city', '').strip()
        state        = request.form.get('state', '').strip().upper()

        # Gera slug sem acentos ou caracteres especiais
        slug_base = unicodedata.normalize('NFKD', store_name).encode('ascii', 'ignore').decode()
        slug_base = re.sub(r'[^a-z0-9]+', '-', slug_base.lower()).strip('-') or 'loja'
        slug = slug_base
        counter = 1
        from sqlalchemy import func as _f
        # Evita colisão direta e de alias sem hífens
        while Tenant.query.filter(
            (Tenant.slug == slug) |
            (_f.replace(Tenant.slug, '-', '') == slug.replace('-', ''))
        ).first():
            slug = f'{slug_base}-{counter}'
            counter += 1

        if Tenant.query.filter_by(email=email).first():
            flash('E-mail já cadastrado.', 'danger')
            return render_template('master/tenant_form.html')

        try:
            tenant = Tenant(
                slug=slug,
                store_name=store_name,
                email=email,
                phone=phone,
                plan=plan,
                status='active',
                business_type=business_type,
                expires_at=datetime.now() + timedelta(days=dias),
                profile_complete=True,
                cep=cep or None,
                street=street or None,
                number=number or None,
                neighborhood=neighborhood or None,
                city=city or None,
                state=state or None,
            )
            db.session.add(tenant)
            db.session.flush()
            from app.seed import seed_categorias_nativas
            seed_categorias_nativas(tenant.id)

            user = User(
                tenant_id=tenant.id,
                username='admin',
                email=email,
                display_name=store_name,
                role='admin'
            )
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            flash(f'Loja "{store_name}" criada com sucesso!', 'success')
            return redirect(url_for('master.dashboard'))
        except Exception as e:
            db.session.rollback()
            flash(f'Erro ao criar loja: {str(e)}', 'danger')
            return render_template('master/tenant_form.html')

    return render_template('master/tenant_form.html')

@master_bp.route('/tenant/<int:tenant_id>/suspender')
@login_required
@master_required
def tenant_suspender(tenant_id):
    tenant = Tenant.query.get_or_404(tenant_id)
    tenant.status = 'suspended'
    db.session.commit()
    flash(f'Loja "{tenant.store_name}" suspensa.', 'warning')
    return redirect(url_for('master.dashboard'))

@master_bp.route('/tenant/<int:tenant_id>/excluir', methods=['POST'])
@login_required
@master_required
def tenant_excluir(tenant_id):
    tenant = Tenant.query.get_or_404(tenant_id)
    nome = tenant.store_name
    tid  = tenant.id
    try:
        ex = db.session.execute
        t  = db.text

        # Deleta tudo na ordem correta respeitando todas as FKs
        ex(t("""DELETE FROM password_reset_tokens WHERE user_id IN
                (SELECT id FROM users WHERE tenant_id = :tid)"""), {'tid': tid})
        ex(t("DELETE FROM account_payments WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM cash_withdrawals WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM expenses WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM pedidos_online WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM vales WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("""DELETE FROM sale_items WHERE sale_id IN
                (SELECT id FROM sales WHERE tenant_id = :tid)"""), {'tid': tid})
        ex(t("""DELETE FROM combo_items WHERE combo_id IN
                (SELECT id FROM products WHERE tenant_id = :tid)"""), {'tid': tid})
        ex(t("DELETE FROM sales_archive WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM sales WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM cash_registers WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM stock_movements WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("""DELETE FROM transferencia_itens WHERE transferencia_id IN
                (SELECT id FROM transferencias WHERE origem_id = :tid OR destino_id = :tid)"""), {'tid': tid})
        ex(t("DELETE FROM transferencias WHERE origem_id = :tid OR destino_id = :tid"), {'tid': tid})
        ex(t("""UPDATE transferencia_itens SET produto_origem_id = NULL WHERE produto_origem_id IN
                (SELECT id FROM products WHERE tenant_id = :tid)"""), {'tid': tid})
        ex(t("""UPDATE transferencia_itens SET produto_destino_id = NULL WHERE produto_destino_id IN
                (SELECT id FROM products WHERE tenant_id = :tid)"""), {'tid': tid})
        ex(t("DELETE FROM customer_addresses WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM customers WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("""UPDATE products SET pack_parent_id = NULL
                WHERE tenant_id = :tid AND pack_parent_id IS NOT NULL"""), {'tid': tid})
        ex(t("DELETE FROM products WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM product_types WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM brands WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM motoboys WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM neighborhoods WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM coupons WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM pagamentos WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM employees WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM users WHERE tenant_id = :tid"), {'tid': tid})
        ex(t("DELETE FROM tenants WHERE id = :tid"), {'tid': tid})

        db.session.commit()
        flash(f'Loja "{nome}" excluída com sucesso.', 'success')
    except Exception as e:
        db.session.rollback()
        flash(f'Erro ao excluir: {str(e)}', 'danger')
    return redirect(url_for('master.dashboard'))

@master_bp.route('/tenant/<int:tenant_id>/ativar', methods=['POST'])
@login_required
@master_required
def tenant_ativar(tenant_id):
    tenant = Tenant.query.get_or_404(tenant_id)
    dias = int(request.form.get('dias', 30))
    tenant.status = 'active'
    tenant.expires_at = datetime.now() + timedelta(days=dias)
    db.session.commit()
    flash(f'Loja "{tenant.store_name}" reativada por {dias} dias.', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/tenant/<int:tenant_id>/visual-novo', methods=['POST'])
@login_required
@master_required
def tenant_visual_novo(tenant_id):
    """Liga/desliga o novo design para uma loja (teste antes de liberar a todos)."""
    tenant = Tenant.query.get_or_404(tenant_id)
    cfg = tenant.get_settings()
    cfg['visual_novo'] = not bool(cfg.get('visual_novo'))
    tenant.save_settings(cfg)
    db.session.commit()
    estado = 'LIGADO' if cfg['visual_novo'] else 'desligado'
    flash(f'Visual novo {estado} para "{tenant.store_name}".', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/tenant/<int:tenant_id>/filial/nova', methods=['GET', 'POST'])
@login_required
@master_required
def filial_nova(tenant_id):
    """Cria uma filial para a loja (cliente que paga por fora, ex.: em dinheiro)."""
    from app.routes.empresa import criar_filial
    from app.models.pagamento import Pagamento
    matriz = Tenant.query.get_or_404(tenant_id)
    if matriz.matriz_id:
        flash('Essa loja já é uma filial. Crie a filial a partir da loja principal.', 'warning')
        return redirect(url_for('master.dashboard'))
    if request.method == 'POST':
        nome = request.form.get('store_name', '').strip()
        if not nome:
            flash('Informe o nome da filial.', 'danger')
            return render_template('master/filial_form.html', matriz=matriz)
        plano = request.form.get('plan', 'mensal')
        plano = plano if plano in ('mensal', 'anual') else 'mensal'
        dias = int(request.form.get('dias') or (365 if plano == 'anual' else 30))
        copiar = request.form.get('produtos') == 'copiar'
        valor = (request.form.get('valor') or '').strip().replace(',', '.')
        try:
            filial = criar_filial(matriz, nome, copiar, plano=plano, dias=dias)
            if valor:
                db.session.add(Pagamento(tenant_id=filial.id, valor=float(valor), plano=plano,
                                         paid_at=datetime.now(),
                                         observacao=(request.form.get('observacao') or '').strip() or 'Filial criada pelo master'))
            db.session.commit()
        except Exception as e:
            db.session.rollback()
            flash(f'Erro ao criar filial: {e}', 'danger')
            return render_template('master/filial_form.html', matriz=matriz)
        flash(f'Filial "{nome}" criada para "{matriz.store_name}". Vence em {filial.expires_at.strftime("%d/%m/%Y")}.', 'success')
        return redirect(url_for('master.dashboard'))
    return render_template('master/filial_form.html', matriz=matriz)


@master_bp.route('/tenant/<int:tenant_id>/link-moderno', methods=['POST'])
@login_required
@master_required
def tenant_link_moderno(tenant_id):
    """Liga/desliga o visual moderno do link de pedidos (independente do sistema)."""
    tenant = Tenant.query.get_or_404(tenant_id)
    cfg = tenant.get_settings()
    cfg['link_moderno'] = not bool(cfg.get('link_moderno'))
    tenant.save_settings(cfg)
    db.session.commit()
    estado = 'LIGADO' if cfg['link_moderno'] else 'desligado'
    flash(f'Link moderno {estado} para "{tenant.store_name}".', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/tenant/<int:tenant_id>/preco-livre', methods=['POST'])
@login_required
@master_required
def tenant_preco_livre(tenant_id):
    """Liga/desliga a edição de preço no carrinho (só o dono da loja usa)."""
    tenant = Tenant.query.get_or_404(tenant_id)
    cfg = tenant.get_settings()
    cfg['preco_livre'] = not bool(cfg.get('preco_livre'))
    tenant.save_settings(cfg)
    db.session.commit()
    estado = 'LIGADA' if cfg['preco_livre'] else 'desligada'
    flash(f'Edição de preço no carrinho {estado} para "{tenant.store_name}".', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/tenant/<int:tenant_id>/sem-estoque', methods=['POST'])
@login_required
@master_required
def tenant_sem_estoque(tenant_id):
    """Libera vender sem estoque (ex.: filial nova antes da contagem)."""
    tenant = Tenant.query.get_or_404(tenant_id)
    cfg = tenant.get_settings()
    cfg['vender_sem_estoque'] = not bool(cfg.get('vender_sem_estoque'))
    tenant.save_settings(cfg)
    db.session.commit()
    estado = 'LIBERADA' if cfg['vender_sem_estoque'] else 'bloqueada (normal)'
    flash(f'Venda sem estoque {estado} para "{tenant.store_name}".', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/tenant/<int:tenant_id>/adicionar-dias', methods=['POST'])
@login_required
@master_required
def tenant_adicionar_dias(tenant_id):
    tenant = Tenant.query.get_or_404(tenant_id)
    dias = int(request.form.get('dias', 30))
    agora = datetime.now()
    base = tenant.expires_at if tenant.expires_at and tenant.expires_at > agora else agora
    tenant.expires_at = base + timedelta(days=dias)
    tenant.status = 'active'
    db.session.commit()
    flash(f'+{dias} dias adicionados para "{tenant.store_name}". Vence em {tenant.expires_at.strftime("%d/%m/%Y")}.', 'success')
    return redirect(url_for('master.dashboard'))


@master_bp.route('/faturamento')
@login_required
@master_required
def faturamento():
    from calendar import month_abbr
    from app.models.pagamento import Pagamento

    all_tenants = Tenant.query.order_by(Tenant.created_at).all()
    hoje = datetime.now()

    # Pagamentos reais (valor que de fato entrou)
    todos_pgtos = Pagamento.query.order_by(Pagamento.paid_at.desc()).all()
    ult_pgto = {}
    for p in todos_pgtos:                       # já vem do mais recente para o mais antigo
        ult_pgto.setdefault(p.tenant_id, p)

    def _cobre_hoje(p):
        """O último pagamento ainda cobre hoje? Mensal: 35 dias (folga); anual: 370 dias."""
        return p.paid_at + timedelta(days=370 if p.plano == 'anual' else 35) >= hoje

    # Pagantes = lojas com pagamento que ainda cobre o período atual
    pagantes = [t for t in all_tenants if t.id in ult_pgto and _cobre_hoje(ult_pgto[t.id])]
    mensais_ativos = [t for t in pagantes if ult_pgto[t.id].plano != 'anual']
    anuais_ativos  = [t for t in pagantes if ult_pgto[t.id].plano == 'anual']
    ids_pag = {t.id for t in pagantes}
    # Em teste = acesso liberado, mas nunca pagou (ou o pagamento já venceu)
    em_teste  = [t for t in all_tenants if t.is_active and t.id not in ids_pag and t.status != 'suspended']
    vencidos  = [t for t in all_tenants if t.status == 'active' and not t.is_active]
    suspensos = [t for t in all_tenants if t.status == 'suspended']
    mensais_total = [t for t in all_tenants if t.plan == 'mensal']
    anuais_total  = [t for t in all_tenants if t.plan == 'anual']

    receita_mensais = sum(float(ult_pgto[t.id].valor) for t in mensais_ativos)
    receita_anuais  = sum(float(ult_pgto[t.id].valor) for t in anuais_ativos)
    mrr = receita_mensais + receita_anuais / 12
    arr = mrr * 12

    def _fat_pgtos(pgtos):
        return sum(float(p.valor) for p in pgtos)

    # Faturamento do mês atual
    pgtos_mes_atual = [
        p for p in todos_pgtos
        if p.paid_at.year == hoje.year and p.paid_at.month == hoje.month
    ]
    fat_mes_atual    = _fat_pgtos(pgtos_mes_atual)
    mensais_mes      = sum(1 for p in pgtos_mes_atual if p.plano == 'mensal')
    anuais_mes       = sum(1 for p in pgtos_mes_atual if p.plano == 'anual')

    # Últimos 12 meses
    meses_labels     = []
    meses_novas      = []
    meses_fat        = []
    meses_fat_mensal = []
    meses_fat_anual  = []
    _nomes = ['', 'jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']

    for i in range(11, -1, -1):
        mes = (hoje.month - 1 - i) % 12 + 1
        ano = hoje.year + ((hoje.month - 1 - i) // 12)
        meses_labels.append(f"{_nomes[mes]}/{str(ano)[2:]}")
        meses_novas.append(sum(
            1 for t in all_tenants
            if t.created_at.year == ano and t.created_at.month == mes
        ))
        pgtos_mes = [p for p in todos_pgtos if p.paid_at.year == ano and p.paid_at.month == mes]
        fat_m = sum(float(p.valor) for p in pgtos_mes if p.plano != 'anual')
        fat_a = sum(float(p.valor) for p in pgtos_mes if p.plano == 'anual')
        meses_fat_mensal.append(round(fat_m, 2))
        meses_fat_anual.append(round(fat_a, 2))
        meses_fat.append(round(fat_m + fat_a, 2))

    return render_template('master/faturamento.html',
        tenants=all_tenants,
        mensais_ativos=mensais_ativos,
        anuais_ativos=anuais_ativos,
        mensais_total=mensais_total,
        anuais_total=anuais_total,
        vencidos=vencidos,
        suspensos=suspensos,
        em_teste=em_teste,
        ult_pgto=ult_pgto, timedelta_365=timedelta(days=365),
        ids_pag=ids_pag,
        receita_mensais=receita_mensais,
        receita_anuais=receita_anuais,
        mrr=mrr,
        arr=arr,
        fat_mes_atual=fat_mes_atual,
        mensais_mes=mensais_mes,
        anuais_mes=anuais_mes,
        preco_mensal=PRECO_MENSAL,
        preco_anual=PRECO_ANUAL,
        meses_labels=meses_labels,
        meses_novas=meses_novas,
        meses_fat=meses_fat,
        meses_fat_mensal=meses_fat_mensal,
        meses_fat_anual=meses_fat_anual,
        todos_pgtos=todos_pgtos,
    )


@master_bp.route('/faturamento/registrar', methods=['POST'])
@login_required
@master_required
def registrar_pagamento():
    from app.models.pagamento import Pagamento
    tenant_id = request.form.get('tenant_id', type=int)
    valor     = request.form.get('valor', '').strip().replace(',', '.')
    plano     = request.form.get('plano', 'mensal')
    paid_at   = request.form.get('paid_at', '').strip()
    obs       = request.form.get('observacao', '').strip()

    tenant = Tenant.query.get_or_404(tenant_id)
    try:
        valor_f = float(valor)
    except ValueError:
        flash('Valor inválido.', 'danger')
        return redirect(url_for('master.faturamento'))

    paid_dt = datetime.strptime(paid_at, '%Y-%m-%d') if paid_at else datetime.now()

    p = Pagamento(tenant_id=tenant_id, valor=valor_f, plano=plano,
                  paid_at=paid_dt, observacao=obs or None)
    db.session.add(p)
    db.session.commit()
    flash(f'Pagamento de R$ {valor_f:.2f} registrado para "{tenant.store_name}".', 'success')
    return redirect(url_for('master.faturamento'))


@master_bp.route('/faturamento/excluir/<int:pgto_id>', methods=['POST'])
@login_required
@master_required
def excluir_pagamento(pgto_id):
    from app.models.pagamento import Pagamento
    p = Pagamento.query.get_or_404(pgto_id)
    db.session.delete(p)
    db.session.commit()
    flash('Pagamento removido.', 'warning')
    return redirect(url_for('master.faturamento'))


@master_bp.route('/faturamento/sincronizar-mp', methods=['POST'])
@login_required
@master_required
def sincronizar_mp():
    import os, mercadopago
    from app.models.pagamento import Pagamento

    access_token = os.environ.get('MP_ACCESS_TOKEN', '')
    if not access_token:
        flash('MP_ACCESS_TOKEN não configurado.', 'danger')
        return redirect(url_for('master.faturamento'))

    sdk = mercadopago.SDK(access_token)

    # Monta mapa: preapproval_id -> tenant  e  tenant.id -> tenant
    all_tenants = Tenant.query.all()
    by_preapproval = {t.preapproval_id: t for t in all_tenants if t.preapproval_id}
    by_id          = {t.id: t for t in all_tenants}

    # IDs de pagamentos já registrados para evitar duplicata
    mp_ids_existentes = {
        p.mp_payment_id for p in Pagamento.query.filter(Pagamento.mp_payment_id != None).all()
    }

    novos = 0
    erros = []
    sem_loja = []   # pagamentos aprovados que não deu para ligar a nenhuma loja

    # Assinaturas autorizadas (preapproval) -> loja, pelo cadastro pendente (external_reference)
    from app.models.pending_registration import PendingRegistration
    try:
        rpa = sdk.preapproval().search({'status': 'authorized', 'limit': 100})
        if rpa.get('status') == 200:
            for pa in rpa['response'].get('results', []):
                pa_id = str(pa.get('id') or '')
                if not pa_id or pa_id in by_preapproval:
                    continue
                ref = str(pa.get('external_reference') or '')
                pend = PendingRegistration.query.get(int(ref)) if ref.isdigit() else None
                t = next((x for x in all_tenants if pend and x.email == pend.email), None) \
                    or next((x for x in all_tenants if x.email == (pa.get('payer_email') or '')), None)
                if t:
                    by_preapproval[pa_id] = t
                    if not t.preapproval_id:
                        t.preapproval_id = pa_id
    except Exception as e:
        erros.append(f'Assinaturas: {e}')

    # 1) Pagamentos únicos aprovados (anual + upgrades) — últimos 13 meses
    try:
        from datetime import timezone
        begin = (datetime.now().replace(day=1) - timedelta(days=365)).strftime('%Y-%m-%dT00:00:00.000-03:00')
        resp = sdk.payment().search({
            'status': 'approved',
            'sort': 'date_approved',
            'criteria': 'desc',
            'range': 'date_approved',
            'begin_date': begin,
            'end_date': 'NOW',
            'offset': 0,
            'limit': 200,
        })
        if resp['status'] == 200:
            for pay in resp['response'].get('results', []):
                mp_id = str(pay['id'])
                if mp_id in mp_ids_existentes:
                    continue
                ext_ref = pay.get('external_reference') or ''
                valor   = float(pay.get('transaction_amount', 0))
                paid_dt = datetime.fromisoformat(pay['date_approved'][:19])

                # Tenta identificar o tenant pelo external_reference
                tenant = None
                plano  = 'mensal'

                # filial: já é registrada quando o pagamento entra
                if ext_ref.startswith('filial_') or ext_ref.startswith('filialrenova_'):
                    continue
                # mensalidade avulsa (Pix/cartão pela tela Minha assinatura): mes_<tenant_id>
                if ext_ref.startswith('mes_'):
                    try:
                        tenant = by_id.get(int(ext_ref.split('_')[1]))
                    except (IndexError, ValueError):
                        pass
                # cobrança de assinatura mensal (cartão recorrente)
                _pa = str((pay.get('metadata') or {}).get('preapproval_id') or pay.get('preapproval_id') or '')
                if not tenant and _pa in by_preapproval:
                    tenant = by_preapproval[_pa]
                if tenant:
                    pass
                # upgrade_<tenant_id>
                elif ext_ref.startswith('upgrade_'):
                    try:
                        tid = int(ext_ref.split('_')[1])
                        tenant = by_id.get(tid)
                    except (IndexError, ValueError):
                        pass
                    plano = 'anual'
                else:
                    # Tenta resolver pelo PendingRegistration (ext_ref = pending.id)
                    if ext_ref.isdigit():
                        from app.models.pending_registration import PendingRegistration
                        pend = PendingRegistration.query.get(int(ext_ref))
                        if pend:
                            plano = pend.plano or 'mensal'
                            tenant = next((t for t in all_tenants if t.email == pend.email), None)

                    # Fallback: e-mail do pagador
                    if not tenant:
                        email_pag = (pay.get('payer') or {}).get('email', '')
                        if email_pag:
                            tenant = next((t for t in all_tenants if t.email == email_pag), None)

                    # Fallback: detecta plano pelo valor se ainda indefinido
                    if plano == 'mensal' and not ext_ref.isdigit():
                        if abs(valor - PRECO_ANUAL) <= 5:
                            plano = 'anual'

                # A conta do MP também recebe vendas de fora do Vendix (Mercado Livre etc.):
                # só avisa o que tem cara de Vendix (referência do Vendix ou valor de plano).
                # mes_/upgrade_ de loja que já foi excluída: não tem onde lançar, ignora
                _do_vendix = ((ext_ref.isdigit() and len(ext_ref) <= 9)
                              or (not ext_ref and (abs(valor - 99.90) < 0.01 or abs(valor - PRECO_ANUAL) <= 5)))
                if not tenant and not _do_vendix:
                    continue
                if not tenant:
                    sem_loja.append(f'R$ {valor:.2f} em {paid_dt.strftime("%d/%m %H:%M")} '
                                    f'({(pay.get("payer") or {}).get("email") or "sem e-mail"}, ref "{ext_ref or "-"}")')
                    continue

                p = Pagamento(
                    tenant_id=tenant.id, valor=valor, plano=plano,
                    paid_at=paid_dt, mp_payment_id=mp_id,
                    observacao='MP (pagamento único)',
                )
                db.session.add(p)
                mp_ids_existentes.add(mp_id)
                novos += 1
    except Exception as e:
        erros.append(f'Pagamentos únicos: {e}')

    # 2) Cobranças recorrentes das assinaturas mensais (preapproval)
    for preapproval_id, tenant in by_preapproval.items():
        try:
            resp = sdk.preapproval().get(preapproval_id)
            if resp['status'] != 200:
                continue
            # Busca pagamentos autorizados desta assinatura
            resp2 = sdk.payment().search({
                'preapproval_id': preapproval_id,
                'status': 'approved',
                'limit': 50,
            })
            if resp2['status'] != 200:
                continue
            for pay in resp2['response'].get('results', []):
                mp_id = str(pay['id'])
                if mp_id in mp_ids_existentes:
                    continue
                valor   = float(pay.get('transaction_amount', 0))
                paid_dt = datetime.fromisoformat(pay['date_approved'][:19])
                p = Pagamento(
                    tenant_id=tenant.id, valor=valor, plano='mensal',
                    paid_at=paid_dt, mp_payment_id=mp_id,
                    observacao='MP (assinatura mensal)',
                )
                db.session.add(p)
                mp_ids_existentes.add(mp_id)
                novos += 1
        except Exception as e:
            erros.append(f'Preapproval {preapproval_id}: {e}')

    db.session.commit()

    if sem_loja:
        flash(f'{len(sem_loja)} pagamento(s) aprovado(s) no Mercado Pago sem loja identificada '
              f'(registre pelo botão "Registrar Pagamento"): ' + '; '.join(sem_loja[:10]), 'warning')
    if erros:
        flash(f'{novos} pagamento(s) importado(s). Avisos: {"; ".join(erros)}', 'warning')
    else:
        flash(f'{novos} pagamento(s) novo(s) importado(s) do Mercado Pago.', 'success')
    return redirect(url_for('master.faturamento'))


@master_bp.route('/arquivar-vendas', methods=['POST'])
@login_required
@master_required
def arquivar_vendas():
    """Move vendas com mais de X meses para sales_archive, preservando os itens em JSON."""
    meses = int(request.form.get('meses', 6))
    corte = datetime.now() - timedelta(days=meses * 30)

    vendas = Sale.query.filter(Sale.created_at < corte).all()
    arquivadas = 0
    erros = 0

    for v in vendas:
        try:
            items_data = [
                {
                    'product_id':   item.product_id,
                    'product_name': item.product_name,
                    'unit_price':   item.unit_price,
                    'cost_price':   item.cost_price,
                    'quantity':     item.quantity,
                    'total':        item.total,
                }
                for item in v.items
            ]
            arq = SaleArchive(
                original_id      = v.id,
                tenant_id        = v.tenant_id,
                sale_number      = v.sale_number,
                customer_id      = v.customer_id,
                delivery_mode    = v.delivery_mode,
                delivery_fee     = v.delivery_fee,
                subtotal         = v.subtotal,
                total            = v.total,
                payment_method   = v.payment_method,
                notes            = v.notes,
                status           = v.status,
                source           = v.source,
                app_name         = v.app_name,
                amount_paid      = v.amount_paid,
                discount         = v.discount,
                discount_type    = v.discount_type,
                cashier_name     = v.cashier_name,
                cancelled_at     = v.cancelled_at,
                cancelled_by_name= v.cancelled_by_name,
                cancel_reason    = v.cancel_reason,
                employee_id      = v.employee_id,
                created_at       = v.created_at,
                items_json       = json.dumps(items_data),
            )
            db.session.add(arq)
            # Remove itens e venda original
            for item in v.items:
                db.session.delete(item)
            db.session.delete(v)
            arquivadas += 1
        except Exception:
            db.session.rollback()
            erros += 1
            continue

    db.session.commit()
    return jsonify({
        'arquivadas': arquivadas,
        'erros': erros,
        'corte': corte.strftime('%d/%m/%Y'),
        'meses': meses,
    })


@master_bp.route('/storage-info')
@login_required
@master_required
def storage_info():
    """Informações de armazenamento do banco Postgres."""
    try:
        result = db.session.execute(db.text("""
            SELECT
                pg_size_pretty(pg_database_size(current_database())) AS db_total,
                pg_database_size(current_database()) AS db_bytes,
                (SELECT pg_size_pretty(pg_total_relation_size('sales'))) AS sales_table,
                (SELECT pg_size_pretty(pg_total_relation_size('sale_items'))) AS sale_items_table,
                (SELECT pg_size_pretty(pg_total_relation_size('products'))) AS products_table,
                (SELECT pg_size_pretty(pg_total_relation_size('pedidos_online'))) AS pedidos_table,
                (SELECT COUNT(*) FROM sales) AS total_sales,
                (SELECT COUNT(*) FROM sale_items) AS total_items,
                (
                    SELECT pg_size_pretty(
                        pg_column_size(s.*) +
                        COALESCE((SELECT SUM(pg_column_size(si.*)) FROM sale_items si WHERE si.sale_id = s.id), 0)
                    )
                    FROM sales s ORDER BY s.id DESC LIMIT 1
                ) AS ultima_venda_size,
                (SELECT id FROM sales ORDER BY id DESC LIMIT 1) AS ultima_venda_id
        """)).fetchone()

        # Tamanho de cada tabela principal
        tabelas = db.session.execute(db.text("""
            SELECT
                relname AS tabela,
                pg_size_pretty(pg_total_relation_size(relid)) AS tamanho,
                pg_total_relation_size(relid) AS bytes,
                n_live_tup AS linhas
            FROM pg_stat_user_tables
            ORDER BY pg_total_relation_size(relid) DESC
        """)).fetchall()

        return jsonify({
            'banco_total': result.db_total,
            'banco_bytes': result.db_bytes,
            'tabela_sales': result.sales_table,
            'tabela_sale_items': result.sale_items_table,
            'tabela_products': result.products_table,
            'tabela_pedidos': result.pedidos_table,
            'total_vendas': result.total_sales,
            'total_itens': result.total_items,
            'ultima_venda_id': result.ultima_venda_id,
            'ultima_venda_tamanho': result.ultima_venda_size,
            'todas_tabelas': [
                {'tabela': r.tabela, 'tamanho': r.tamanho, 'linhas': r.linhas}
                for r in tabelas
            ],
        })
    except Exception as e:
        return jsonify({'erro': str(e)}), 500


# ── DIAGNÓSTICO TEMPORÁRIO (somente leitura): histórico de estoque de um produto ──
# Uso: /master/diag-estoque?loja=<parte do nome da loja>&produto=<parte do nome>&desde=AAAA-MM-DD
@master_bp.route('/diag-estoque')
@login_required
@master_required
def diag_estoque():
    from app.models.product import Product
    from app.models.combo import ComboItem
    from app.models.stock import StockMovement
    from collections import Counter
    loja    = request.args.get('loja', '').strip()
    produto = request.args.get('produto', '').strip()
    desde   = datetime.strptime(request.args.get('desde', '2026-10-01'), '%Y-%m-%d')
    lojas = Tenant.query.filter(Tenant.store_name.ilike(f'%{loja}%')).all()
    if len(lojas) != 1:
        return jsonify({'erro': 'loja não encontrada ou ambígua',
                        'encontradas': [t.store_name for t in lojas]}), 400
    t = lojas[0]
    prods = Product.query.filter(Product.tenant_id == t.id, Product.name.ilike(f'%{produto}%')).all()
    out = {'loja': t.store_name, 'tenant_id': t.id, 'desde': str(desde.date()), 'produtos': []}
    for p in prods:
        if p.pack_parent_id:
            continue                                   # packs aparecem dentro do pai
        combos = ComboItem.query.filter_by(component_id=p.id).all()
        packs  = Product.query.filter_by(tenant_id=t.id, pack_parent_id=p.id).all()
        consumidores = {p.id: ('produto', 1)}
        consumidores.update({c.combo_id: ('combo', c.quantity) for c in combos})
        consumidores.update({k.id: ('pack', k.pack_qty) for k in packs})
        # combos que usam uma caixa/pack deste produto também consomem as unidades dele
        pack_qty = {k.id: k.pack_qty for k in packs}
        combos_pack = ComboItem.query.filter(ComboItem.component_id.in_(list(pack_qty))).all() if pack_qty else []
        consumidores.update({c.combo_id: ('combo', c.quantity * pack_qty[c.component_id]) for c in combos_pack})
        combos = combos + combos_pack
        nomes = {x.id: x.name for x in Product.query.filter(Product.id.in_(list(consumidores))).all()}

        movs = (StockMovement.query.filter(StockMovement.tenant_id == t.id,
                                           StockMovement.product_id == p.id,
                                           StockMovement.created_at >= desde)
                .order_by(StockMovement.created_at).all())
        dup = Counter(m.motive for m in movs if m.type == 'entrada' and (m.motive or '').startswith('Cancelamento'))

        itens = (db.session.query(SaleItem, Sale)
                 .join(Sale, SaleItem.sale_id == Sale.id)
                 .filter(Sale.tenant_id == t.id, Sale.created_at >= desde,
                         SaleItem.product_id.in_(list(consumidores)))
                 .order_by(Sale.created_at).all())
        vendas = []
        un_vendidas = un_canceladas = 0
        for it, s in itens:
            tipo, fator = consumidores[it.product_id]
            un = int((fator or 1) * it.quantity)        # mesma conta usada na baixa de estoque
            vendas.append({'venda': s.sale_number or s.id, 'sale_id': s.id, 'quando': str(s.created_at)[:19],
                           'status': s.status, 'cancelada_em': str(s.cancelled_at)[:19] if s.cancelled_at else None,
                           'cancelada_por': s.cancelled_by_name, 'item': it.product_name,
                           'tipo': tipo, 'qtd_item': it.quantity, 'unidades_do_produto': un,
                           'origem': s.source})
            un_vendidas += un
            if s.status == 'cancelled':
                un_canceladas += un

        out['produtos'].append({
            'id': p.id, 'nome': p.name, 'estoque_atual': p.stock_quantity, 'ativo': p.active,
            'combos_que_usam': [{'combo': nomes.get(c.combo_id), 'qtd_por_combo': c.quantity} for c in combos],
            'packs': [{'pack': k.name, 'unidades': k.pack_qty} for k in packs],
            'movimentacoes': [{'quando': str(m.created_at)[:19], 'tipo': m.type, 'qtd': m.quantity,
                               'motivo': m.motive, 'por': m.user_name} for m in movs],
            'soma_entradas': sum(m.quantity for m in movs if m.type == 'entrada'),
            'soma_saidas':   sum(m.quantity for m in movs if m.type == 'saida'),
            'cancelamentos_repetidos': {k: v for k, v in dup.items() if v > 1},
            'vendas': vendas,
            'unidades_vendidas_total': un_vendidas,
            'unidades_em_vendas_canceladas': un_canceladas,
        })
    return jsonify(out)


# ── DIAGNÓSTICO TEMPORÁRIO (somente leitura): dinheiro do caixa x tela de Vendas ──
# Uso: /master/diag-caixa?loja=<parte do nome da loja>&caixa=<id do caixa>
@master_bp.route('/diag-caixa')
@login_required
@master_required
def diag_caixa():
    from app.models.cash import CashRegister
    from app.routes.cash import _entra_no_caixa, _METODO_CAT
    loja = request.args.get('loja', '').strip()
    lojas = Tenant.query.filter(Tenant.store_name.ilike(f'%{loja}%')).all()
    if len(lojas) != 1:
        return jsonify({'erro': 'loja não encontrada ou ambígua',
                        'encontradas': [t.store_name for t in lojas]}), 400
    t = lojas[0]
    cx = CashRegister.query.filter_by(id=int(request.args.get('caixa', 0)), tenant_id=t.id).first()
    if not cx:
        return jsonify({'erro': 'caixa não encontrado nessa loja'}), 404
    corte = cx.closed_at or datetime.now()

    forma = request.args.get('forma', 'dinheiro')      # dinheiro | pix | credito | debito

    def parte_dinheiro(s):
        if s.payment_method == 'combinado':
            return sum(float(e.get('amount', 0) or 0) for e in s.payment_entries_list
                       if _METODO_CAT.get(e.get('method')) == forma)
        return s.total if _METODO_CAT.get(s.payment_method) == forma else 0.0

    vendas = (Sale.query.filter(Sale.tenant_id == t.id, Sale.status == 'confirmed',
                                Sale.created_at >= cx.opened_at, Sale.created_at <= corte)
              .order_by(Sale.created_at).all())
    linhas, grupos = [], {}
    for s in vendas:
        din = parte_dinheiro(s)
        if din <= 0:
            continue
        no_caixa = s.cash_register_id == cx.id and _entra_no_caixa(s, corte)
        if no_caixa:
            motivo = 'contada no caixa'
        elif s.cash_register_id != cx.id:
            motivo = f'vinculada ao caixa {s.cash_register_id}' if s.cash_register_id else 'sem caixa vinculado'
        elif s.delivery_mode == 'entrega':
            motivo = 'entrega não concluída até o fechamento'
        else:
            motivo = 'app retirada (pago no app)'
        g = grupos.setdefault(motivo, {'qtd': 0, 'dinheiro': 0.0, 'total_na_tela_vendas': 0.0})
        g['qtd'] += 1
        g['dinheiro'] += din
        g['total_na_tela_vendas'] += s.total
        linhas.append({'venda': s.sale_number or s.id, 'quando': str(s.created_at)[:19], 'total': s.total,
                       'parte_dinheiro': round(din, 2), 'forma': s.payment_method,
                       'operador': s.cashier_name, 'caixa_vinculado': s.cash_register_id,
                       'itens': ', '.join(f'{i.quantity:g}x {i.product_name}' for i in s.items)[:160],
                       'obs': s.notes,
                       'modo': s.delivery_mode, 'entregue_em': str(s.delivered_at)[:19] if s.delivered_at else None,
                       'origem': s.source, 'situacao': motivo})
    for g in grupos.values():
        g['dinheiro'] = round(g['dinheiro'], 2)
        g['total_na_tela_vendas'] = round(g['total_na_tela_vendas'], 2)
    abertos_juntos = CashRegister.query.filter(
        CashRegister.tenant_id == t.id, CashRegister.id != cx.id,
        CashRegister.opened_at <= corte,
        db.or_(CashRegister.closed_at == None, CashRegister.closed_at >= cx.opened_at)).all()
    return jsonify({
        'loja': t.store_name, 'caixa': cx.id, 'operador': cx.operator_name,
        'aberto': str(cx.opened_at)[:19], 'fechado': str(cx.closed_at)[:19] if cx.closed_at else None,
        'resumo_por_situacao': grupos,
        'outros_caixas_no_periodo': [{'id': c.id, 'operador': c.operator_name, 'aberto': str(c.opened_at)[:19],
                                      'fechado': str(c.closed_at)[:19] if c.closed_at else None} for c in abertos_juntos],
        'vendas': linhas,
    })


# ── DIAGNÓSTICO TEMPORÁRIO (somente leitura): Pix por caixa e por origem ──
# Uso: /master/diag-pix?loja=<nome exato>&de=AAAA-MM-DD&ate=AAAA-MM-DD
@master_bp.route('/diag-pix')
@login_required
@master_required
def diag_pix():
    from app.models.cash import CashRegister
    from app.models.pedido_online import PedidoOnline
    from app.routes.cash import _entra_no_caixa, _METODO_CAT
    loja = request.args.get('loja', '').strip()
    lojas = Tenant.query.filter(Tenant.store_name.ilike(loja)).all() or         Tenant.query.filter(Tenant.store_name.ilike(f'%{loja}%')).all()
    if len(lojas) != 1:
        return jsonify({'erro': 'loja não encontrada ou ambígua', 'encontradas': [t.store_name for t in lojas]}), 400
    t = lojas[0]
    de = datetime.strptime(request.args.get('de', '2026-11-15'), '%Y-%m-%d')
    ate = datetime.strptime(request.args.get('ate', datetime.now().strftime('%Y-%m-%d')), '%Y-%m-%d') + timedelta(days=1)

    def pix(s):
        if s.payment_method == 'combinado':
            return sum(float(e.get('amount', 0) or 0) for e in s.payment_entries_list
                       if _METODO_CAT.get(e.get('method')) == 'pix')
        return s.total if _METODO_CAT.get(s.payment_method) == 'pix' else 0.0

    online_ids = {p.sale_id for p in PedidoOnline.query.filter(PedidoOnline.tenant_id == t.id,
                                                              PedidoOnline.sale_id != None).all()}
    caixas = (CashRegister.query.filter(CashRegister.tenant_id == t.id, CashRegister.opened_at < ate,
                                        db.or_(CashRegister.closed_at == None, CashRegister.closed_at >= de))
              .order_by(CashRegister.opened_at).all())
    out = []
    for cx in caixas:
        corte = cx.closed_at or datetime.now()
        vendas = Sale.query.filter(Sale.tenant_id == t.id, Sale.status == 'confirmed',
                                   Sale.cash_register_id == cx.id).all()
        g = {}
        for s in vendas:
            v = pix(s)
            if v <= 0:
                continue
            k = ('pedido online' if s.id in online_ids else 'PDV') + ' / ' + (s.delivery_mode or '?') +                 ('' if _entra_no_caixa(s, corte) else ' (NÃO contada: entrega não concluída)')
            d = g.setdefault(k, {'qtd': 0, 'pix': 0.0, 'por_operador_da_venda': {}})
            d['qtd'] += 1
            d['pix'] = round(d['pix'] + v, 2)
            o = s.cashier_name or '?'
            d['por_operador_da_venda'][o] = round(d['por_operador_da_venda'].get(o, 0) + v, 2)
        try:
            informado = json.loads(cx.closing_data or '{}').get('pix')
        except Exception:
            informado = None
        out.append({'caixa': cx.id, 'operador': cx.operator_name, 'funcionario_id': cx.operator_employee_id,
                    'aberto': str(cx.opened_at)[:16], 'fechado': str(cx.closed_at)[:16] if cx.closed_at else 'ABERTO',
                    'pix_informado_no_fechamento': informado, 'pix_do_sistema_por_origem': g})
    sem_caixa = [s for s in Sale.query.filter(Sale.tenant_id == t.id, Sale.status == 'confirmed',
                                              Sale.cash_register_id == None, Sale.created_at >= de,
                                              Sale.created_at < ate).all() if pix(s) > 0]
    return jsonify({'loja': t.store_name, 'caixas': out,
                    'vendas_pix_sem_caixa': {'qtd': len(sem_caixa), 'pix': round(sum(pix(s) for s in sem_caixa), 2)}})

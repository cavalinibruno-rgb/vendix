from datetime import datetime
from flask import Blueprint, render_template, redirect, url_for, request, flash, jsonify
from flask_login import login_required, current_user
from app import db
from app.models.tenant import Tenant
from app.models.aviso import Aviso, AvisoLido
from app.routes.master import master_required

avisos_bp = Blueprint('avisos', __name__)

PUBLICOS = [('pagantes', 'Pagantes'), ('teste', 'Em teste')]   # vencida/suspensa não entra no sistema


def grupo_da_loja(t):
    if not t.is_active:
        return 'vencidas'
    return 'teste' if t.plan == 'trial' else 'pagantes'


def _lista(txt):
    return [x for x in (txt or '').split(',') if x]


def _alcanca(aviso, t):
    if t.created_at and aviso.criado_em and t.created_at > aviso.criado_em:
        return False                                   # loja criada depois do aviso
    if str(t.id) in _lista(aviso.lojas):
        return True
    return grupo_da_loja(t) in _lista(aviso.publicos)


def _usuario():
    return str(current_user.get_id())


def aviso_pendente():
    """Aviso mais antigo ainda não lido por este usuário (para a janela do base.html)."""
    try:
        if not current_user.is_authenticated or current_user.is_master or getattr(current_user, 'master_visitante', False):
            return None
        t = getattr(current_user, 'tenant', None)
        if not t:
            return None
        lidos = {a for (a,) in db.session.query(AvisoLido.aviso_id).filter_by(usuario=_usuario())}   # leitura vale para matriz e filiais
        for a in Aviso.query.filter_by(ativo=True).order_by(Aviso.criado_em).all():
            if a.id not in lidos and _alcanca(a, t):
                return {'id': a.id, 'titulo': a.titulo, 'texto': a.texto}
    except Exception:
        db.session.rollback()
    return None


@avisos_bp.route('/avisos/pendente')
@login_required
def pendente():
    return jsonify({'aviso': aviso_pendente()})


@avisos_bp.route('/avisos/<int:aid>/lido', methods=['POST'])
@login_required
def marcar_lido(aid):
    t = getattr(current_user, 'tenant', None)
    if t and not AvisoLido.query.filter_by(aviso_id=aid, usuario=_usuario()).first():
        db.session.add(AvisoLido(aviso_id=aid, tenant_id=t.id, usuario=_usuario()))
        try:
            db.session.commit()
        except Exception:
            db.session.rollback()
    return jsonify({'ok': True})


# ── Painel master ──────────────────────────────────────────
@avisos_bp.route('/master/avisos', methods=['GET', 'POST'])
@login_required
@master_required
def master_avisos():
    lojas = Tenant.query.order_by(Tenant.store_name).all()
    if request.method == 'POST':
        titulo = request.form.get('titulo', '').strip()
        texto = request.form.get('texto', '').strip()
        publicos = [p for p, _ in PUBLICOS if request.form.get('pub_' + p)]
        ids = [i for i in request.form.getlist('lojas') if i.isdigit()]
        if not titulo or not texto:
            flash('Preencha o título e o texto.', 'danger')
        elif not publicos and not ids:
            flash('Escolha quem vai receber o aviso.', 'danger')
        else:
            db.session.add(Aviso(titulo=titulo[:150], texto=texto, publicos=','.join(publicos), lojas=','.join(ids)))
            db.session.commit()
            flash('Aviso publicado.', 'success')
            return redirect(url_for('avisos.master_avisos'))
    contagem = {'pagantes': 0, 'teste': 0, 'vencidas': 0}
    for t in lojas:
        contagem[grupo_da_loja(t)] += 1
    nomes = {t.id: t.store_name for t in lojas}
    avisos = []
    for a in Aviso.query.order_by(Aviso.criado_em.desc()).all():
        alvo = [t for t in lojas if _alcanca(a, t)]
        primeiro = {}                                   # loja -> primeira visualização
        for tid_, quando in (db.session.query(AvisoLido.tenant_id, AvisoLido.lido_em)
                             .filter_by(aviso_id=a.id).order_by(AvisoLido.lido_em)):
            primeiro.setdefault(tid_, quando)
        detalhe = sorted(({'nome': t.store_name, 'quando': primeiro.get(t.id)} for t in alvo),
                         key=lambda x: (x['quando'] is None, x['nome'].lower()))
        leram = len(primeiro)
        avisos.append({'a': a, 'lojas_alvo': len(alvo), 'lojas_leram': leram, 'detalhe': detalhe,
                       'publicos': [n for p, n in PUBLICOS if p in _lista(a.publicos)],
                       'lojas_nomes': [nomes.get(int(i), '#' + i) for i in _lista(a.lojas)]})
    return render_template('master/avisos.html', avisos=avisos, lojas=lojas, publicos=PUBLICOS,
                           contagem=contagem, grupo=grupo_da_loja)


@avisos_bp.route('/master/avisos/<int:aid>/alternar', methods=['POST'])
@login_required
@master_required
def master_alternar(aid):
    a = Aviso.query.get_or_404(aid)
    a.ativo = not a.ativo
    db.session.commit()
    return redirect(url_for('avisos.master_avisos'))


@avisos_bp.route('/master/avisos/<int:aid>/excluir', methods=['POST'])
@login_required
@master_required
def master_excluir(aid):
    AvisoLido.query.filter_by(aviso_id=aid).delete()
    Aviso.query.filter_by(id=aid).delete()
    db.session.commit()
    flash('Aviso excluído.', 'success')
    return redirect(url_for('avisos.master_avisos'))

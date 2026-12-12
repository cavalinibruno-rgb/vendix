from app import db
from datetime import datetime


class Aviso(db.Model):
    """Aviso do master para as lojas (aparece uma vez para cada usuário)."""
    __tablename__ = 'avisos'

    id         = db.Column(db.Integer, primary_key=True)
    titulo     = db.Column(db.String(150), nullable=False)
    texto      = db.Column(db.Text, nullable=False)
    publicos   = db.Column(db.String(100), default='')   # pagantes,teste,vencidas (separados por vírgula)
    lojas      = db.Column(db.Text, default='')          # ids de lojas específicas, separados por vírgula
    ativo      = db.Column(db.Boolean, default=True)
    criado_em  = db.Column(db.DateTime, default=datetime.now)


class AvisoLido(db.Model):
    __tablename__ = 'avisos_lidos'
    __table_args__ = (db.UniqueConstraint('aviso_id', 'usuario', name='ux_aviso_usuario'),)

    id        = db.Column(db.Integer, primary_key=True)
    aviso_id  = db.Column(db.Integer, db.ForeignKey('avisos.id', ondelete='CASCADE'), nullable=False, index=True)
    tenant_id = db.Column(db.Integer, nullable=False)
    usuario   = db.Column(db.String(40), nullable=False)   # id do usuário ("5") ou do funcionário ("e_3")
    lido_em   = db.Column(db.DateTime, default=datetime.now)

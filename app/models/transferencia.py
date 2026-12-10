from app import db
from datetime import datetime


class Transferencia(db.Model):
    """Transferência de estoque entre lojas da mesma empresa (matriz/filiais).
    em_transito: estoque já saiu da origem; recebida: entrou no destino; cancelada: voltou à origem."""
    __tablename__ = 'transferencias'

    id            = db.Column(db.Integer, primary_key=True)
    origem_id     = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    destino_id    = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=False, index=True)
    status        = db.Column(db.String(16), default='em_transito', nullable=False)
    obs           = db.Column(db.Text)
    enviado_por   = db.Column(db.String(128))
    enviado_em    = db.Column(db.DateTime, default=datetime.now)
    recebido_por  = db.Column(db.String(128))
    recebido_em   = db.Column(db.DateTime)
    cancelado_por = db.Column(db.String(128))
    cancelado_em  = db.Column(db.DateTime)

    origem  = db.relationship('Tenant', foreign_keys=[origem_id])
    destino = db.relationship('Tenant', foreign_keys=[destino_id])
    itens   = db.relationship('TransferenciaItem', backref='transferencia', lazy=True,
                              cascade='all, delete-orphan', order_by='TransferenciaItem.id')

    @property
    def tem_divergencia(self):
        return self.status == 'recebida' and any(i.qtd_recebida != i.qtd_enviada for i in self.itens)


class TransferenciaItem(db.Model):
    __tablename__ = 'transferencia_itens'

    id                = db.Column(db.Integer, primary_key=True)
    transferencia_id  = db.Column(db.Integer, db.ForeignKey('transferencias.id'), nullable=False, index=True)
    produto_origem_id = db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    produto_destino_id= db.Column(db.Integer, db.ForeignKey('products.id'), nullable=True)
    nome              = db.Column(db.String(128), nullable=False)
    chave             = db.Column(db.Integer, nullable=True)  # vínculo do produto entre lojas (vinculo_id or id)
    qtd_enviada       = db.Column(db.Integer, nullable=False)
    qtd_recebida      = db.Column(db.Integer, nullable=True)

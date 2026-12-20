from app import db
from datetime import datetime

class Tenant(db.Model):
    __tablename__ = 'tenants'

    id            = db.Column(db.Integer, primary_key=True)
    slug          = db.Column(db.String(64), unique=True, nullable=False)  # ex: padaria-do-joao
    store_name    = db.Column(db.String(128), nullable=False)
    email         = db.Column(db.String(128), unique=True, nullable=False)
    phone         = db.Column(db.String(32))
    plan          = db.Column(db.String(32), default='mensal')
    status        = db.Column(db.String(16), default='active')  # active | suspended | cancelled
    expires_at    = db.Column(db.DateTime, nullable=True)
    settings      = db.Column(db.Text, default='{}')  # JSON de configurações
    logo_url         = db.Column(db.String(512), nullable=True)
    logo_data        = db.Column(db.LargeBinary, nullable=True)
    logo_mime        = db.Column(db.String(32), nullable=True)
    preapproval_id         = db.Column(db.String(128), nullable=True)
    payment_id             = db.Column(db.String(128), nullable=True)
    subscription_cancelled = db.Column(db.Boolean, default=False, nullable=False)
    paid_at                = db.Column(db.DateTime, nullable=True)  # último pagamento confirmado (garantia de 7 dias)
    profile_complete = db.Column(db.Boolean, default=True, nullable=False)
    street           = db.Column(db.String(256), nullable=True)
    number           = db.Column(db.String(16), nullable=True)
    neighborhood     = db.Column(db.String(128), nullable=True)
    city             = db.Column(db.String(128), nullable=True)
    state            = db.Column(db.String(2), nullable=True)
    cep              = db.Column(db.String(9), nullable=True)
    event_mode       = db.Column(db.Boolean, default=False, nullable=False)
    business_type    = db.Column(db.String(16), default='varejo', nullable=False)  # varejo | lanchonete
    created_at    = db.Column(db.DateTime, default=datetime.now)
    matriz_id     = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=True)  # filial -> loja principal

    @property
    def is_filial(self):
        return self.matriz_id is not None

    def lojas_da_empresa(self):
        """Matriz + filiais (na ordem: matriz primeiro, filiais por criação)."""
        matriz = Tenant.query.get(self.matriz_id) if self.matriz_id else self
        filiais = Tenant.query.filter_by(matriz_id=matriz.id).order_by(Tenant.created_at).all()
        return [matriz] + filiais

    users = db.relationship('User', backref='tenant', lazy=True)

    @property
    def is_lanchonete(self):
        return self.business_type == 'lanchonete'

    @property
    def assinou_pelo_site(self):
        """Loja que veio do cadastro do site (teste grátis ou checkout). Lojas criadas pelo master ficam de fora."""
        if self.get_settings().get('origem') == 'site':
            return True
        from app.models.pending_registration import PendingRegistration
        return PendingRegistration.query.filter_by(email=self.email, status='created').first() is not None

    @property
    def dias_restantes(self):
        if not self.expires_at:
            return None
        return (self.expires_at - datetime.now()).total_seconds() / 86400

    @property
    def aviso_renovar(self):
        """Teste ou mensal pago no Pix (sem cobrança automática) vencendo em até 3 dias."""
        d = self.dias_restantes
        return (self.plan == 'trial' or (self.plan == 'mensal' and not self.preapproval_id)) \
            and d is not None and 0 <= d <= 3 and self.status == 'active'

    @property
    def is_active(self):
        if self.status != 'active':
            return False
        if self.expires_at and self.expires_at < datetime.now():
            return False
        return True

    def get_settings(self):
        import json
        try:
            return json.loads(self.settings or '{}')
        except Exception:
            return {}

    def save_settings(self, data):
        import json
        self.settings = json.dumps(data)

    @property
    def whatsapp_url(self):
        """Link wa.me do telefone da loja (None se não houver número válido)."""
        d = ''.join(c for c in (self.phone or '') if c.isdigit()).lstrip('0')
        if len(d) in (10, 11):
            d = '55' + d
        return f'https://wa.me/{d}' if len(d) >= 12 else None

    @property
    def vende_sem_estoque(self):
        """Não bloqueia venda por falta de estoque (lanchonete, ou liberado pelo master)."""
        return self.is_lanchonete or bool(self.get_settings().get('vender_sem_estoque'))

    @property
    def preco_livre(self):
        """Dono pode alterar o preço do item no carrinho (ex.: revenda). Ligado só pelo master."""
        return bool(self.get_settings().get('preco_livre'))

    @property
    def link_moderno(self):
        """Link de pedidos (cardápio do cliente) com o visual moderno — chave separada
        do visual novo do sistema, controlada só pelo master."""
        cfg = self.get_settings()
        if 'link_moderno' in cfg:          # master ligou/desligou explicitamente
            return bool(cfg['link_moderno'])
        # Lojas cadastradas a partir de 06/12/2026 já nascem com o link moderno
        return bool(self.created_at and self.created_at >= datetime(2026, 12, 6))

    @property
    def visual_novo(self):
        """Loja com o novo design ligado (chave controlada só pelo master)."""
        return bool(self.get_settings().get('visual_novo'))

    @property
    def print_auto_pdv(self):
        """Imprime a notinha sozinho ao finalizar venda no PDV (padrão: sim)."""
        return self.get_settings().get('print_auto_pdv', True) is not False

    @property
    def print_auto_pedido(self):
        """Imprime a notinha sozinho ao aceitar pedido online (padrão: sim)."""
        return self.get_settings().get('print_auto_pedido', True) is not False

    @property
    def recibo_cols(self):
        """Colunas do comprovante térmico conforme a largura do papel (58/80mm)."""
        larg = str(self.get_settings().get('recibo_largura', '80'))
        return 32 if larg == '58' else 42

    def __repr__(self):
        return f'<Tenant {self.slug}>'

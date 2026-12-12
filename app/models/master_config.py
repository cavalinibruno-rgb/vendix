from app import db


class MasterConfig(db.Model):
    """Configurações do painel master (chave -> texto)."""
    __tablename__ = 'master_config'

    key   = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text)

    @staticmethod
    def get(key, default=''):
        c = db.session.get(MasterConfig, key)
        return c.value if c and c.value is not None else default

    @staticmethod
    def set(key, value):
        c = db.session.get(MasterConfig, key)
        if not c:
            c = MasterConfig(key=key)
            db.session.add(c)
        c.value = value

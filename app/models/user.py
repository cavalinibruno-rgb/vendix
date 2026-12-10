from app import db, login_manager
from flask_login import UserMixin
from werkzeug.security import generate_password_hash, check_password_hash
from datetime import datetime

class User(db.Model, UserMixin):
    __tablename__ = 'users'

    id           = db.Column(db.Integer, primary_key=True)
    tenant_id    = db.Column(db.Integer, db.ForeignKey('tenants.id'), nullable=True)  # null = master
    username     = db.Column(db.String(64), nullable=False)
    email        = db.Column(db.String(128), unique=True, nullable=False)
    password_hash= db.Column(db.String(256), nullable=False)
    display_name = db.Column(db.String(128))
    role         = db.Column(db.String(16), default='operator')  # master | admin | operator
    created_at   = db.Column(db.DateTime, default=datetime.now)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_master(self):
        return self.role == 'master'

    @property
    def is_employee(self):
        return False

    def __repr__(self):
        return f'<User {self.username}>'

@login_manager.user_loader
def load_user(user_id):
    # Suporte a Employee login: prefixo "e_<id>" vs User: "<id>"
    if str(user_id).startswith('e_'):
        from app.models.vale import Employee
        emp = Employee.query.get(int(user_id[2:]))
        if emp:
            return EmployeeLoginProxy(emp)
        return None
    user = User.query.get(int(user_id))
    if user is not None and user.role == 'master':
        try:
            from flask import session
            mid = session.get('master_loja')
        except Exception:
            mid = None
        if mid:
            from app.models.tenant import Tenant
            loja = Tenant.query.get(mid)
            if loja:
                return MasterLojaProxy(user, loja)
        return user
    if user is None or user.role != 'admin':
        return user
    try:
        from flask import session
        lid = session.get('loja_ativa')
    except Exception:
        lid = None
    if lid and lid != user.tenant_id:
        from app.models.tenant import Tenant
        filial = Tenant.query.get(lid)
        if filial and filial.matriz_id == user.tenant_id:
            return AdminLojaProxy(user, filial)
    return user


class AdminLojaProxy(UserMixin):
    """Dono da empresa trabalhando numa filial: mesmo usuário, outra loja.
    Tudo que filtra por current_user.tenant_id passa a enxergar só a filial."""
    def __init__(self, user, filial):
        self._user     = user
        self.tenant_id = filial.id
        self.tenant    = filial
        self.matriz_id = user.tenant_id

    def __getattr__(self, nome):
        return getattr(self._user, nome)

    _PROPRIOS = {'_user', 'tenant_id', 'tenant', 'matriz_id'}

    def __setattr__(self, nome, valor):
        # Alterações (ex.: troca de senha) vão para o usuário real, não para o proxy
        if nome in self._PROPRIOS:
            object.__setattr__(self, nome, valor)
        else:
            setattr(self._user, nome, valor)

    def get_id(self):
        return str(self._user.id)

    @property
    def id(self):
        return self._user.id

    @property
    def is_master(self):
        return False

    @property
    def is_employee(self):
        return False


class EmployeeLoginProxy(UserMixin):
    """Adapta Employee para funcionar com Flask-Login."""
    def __init__(self, emp):
        from app.models.tenant import Tenant
        self._emp         = emp
        self.tenant_id    = emp.tenant_id
        self.username     = emp.username
        self.email        = None
        self.display_name = emp.name
        self.role         = emp.role  # 'caixa'
        self.pode_transferir = bool(emp.pode_transferir)
        self.tenant       = Tenant.query.get(emp.tenant_id)

    def get_id(self):
        return f'e_{self._emp.id}'

    @property
    def id(self):
        return f'e_{self._emp.id}'

    @property
    def is_master(self):
        return False

    @property
    def is_employee(self):
        return True

    def check_password(self, pwd):
        return self._emp.check_password(pwd)


class MasterLojaProxy(AdminLojaProxy):
    """Master dentro de uma loja: age como dono (admin) dela."""
    _PROPRIOS = AdminLojaProxy._PROPRIOS | {'role', 'master_visitante'}

    def __init__(self, user, loja):
        object.__setattr__(self, '_user', user)
        object.__setattr__(self, 'tenant_id', loja.id)
        object.__setattr__(self, 'tenant', loja)
        object.__setattr__(self, 'matriz_id', None)
        object.__setattr__(self, 'role', 'admin')
        object.__setattr__(self, 'master_visitante', True)

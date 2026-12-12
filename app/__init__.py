from flask import Flask
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect
import os, time
from dotenv import load_dotenv

load_dotenv()

# Força fuso horário de Brasília (UTC-3) no servidor Linux
os.environ['TZ'] = 'America/Sao_Paulo'
try:
    time.tzset()
except AttributeError:
    pass  # Windows não tem tzset, ignora

db = SQLAlchemy()
login_manager = LoginManager()
limiter = Limiter(key_func=get_remote_address, default_limits=[], storage_uri="memory://")
csrf = CSRFProtect()

LOJA_DOMAIN_SUFFIX = '.vendixapp.com.br'
APP_VERSION = '1.0.6'


class LojaSubdomainMiddleware:
    """Reescreve <slug>.vendixapp.com.br/<path> → /loja/<slug>/<path> internamente."""

    def __init__(self, app):
        self.app = app

    def __call__(self, environ, start_response):
        host = environ.get('HTTP_HOST', '').split(':')[0].lower()
        if (host.endswith(LOJA_DOMAIN_SUFFIX)
                and host not in ('vendixapp.com.br', 'www.vendixapp.com.br')):
            slug   = host[:-len(LOJA_DOMAIN_SUFFIX)]
            path   = environ.get('PATH_INFO', '/')
            prefix = f'/loja/{slug}'
            # Não reescreve o que já é rota de loja (ex.: /loja/<slug-real>/produtos).
            # O slug do host pode vir sem hífens (mirageburger) enquanto a página
            # usa o slug real com hífens (mirage-burger); prefixar de novo geraria
            # /loja/mirageburger/loja/mirage-burger/... e quebraria a busca.
            if not path.startswith('/loja/'):
                environ['PATH_INFO'] = (prefix + path).rstrip('/') or prefix
        return self.app(environ, start_response)


def _run_migrations(db):
    """Adiciona colunas novas em tabelas existentes sem quebrar dados."""
    migrations = [
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS thumbnail_data BYTEA",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS settings TEXT DEFAULT '{}'",
        """CREATE TABLE IF NOT EXISTS motoboys (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            name VARCHAR(128) NOT NULL,
            phone VARCHAR(32),
            active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS dispatched_at TIMESTAMP",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS motoboy_id INTEGER REFERENCES motoboys(id)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS motoboy_name VARCHAR(128)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS source VARCHAR(16) DEFAULT 'loja'",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS app_name VARCHAR(64)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS brand_id INTEGER REFERENCES brands(id)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS image_data BYTEA",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS image_mime VARCHAR(32)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS amount_paid FLOAT",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS change_amount FLOAT",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMP",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cancelled_by_id INTEGER REFERENCES users(id)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cancelled_by_name VARCHAR(64)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cancel_reason TEXT",
        "ALTER TABLE cash_registers ADD COLUMN IF NOT EXISTS closing_data TEXT",
        "ALTER TABLE employees ADD COLUMN IF NOT EXISTS role VARCHAR(32) DEFAULT 'caixa'",
        "ALTER TABLE cash_registers ADD COLUMN IF NOT EXISTS operator_employee_id INTEGER REFERENCES employees(id)",
        "ALTER TABLE cash_registers ADD COLUMN IF NOT EXISTS operator_name VARCHAR(128)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cashier_name VARCHAR(128)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS delivered_at TIMESTAMP",
        """CREATE TABLE IF NOT EXISTS cash_withdrawals (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            cash_register_id INTEGER REFERENCES cash_registers(id) NOT NULL,
            amount FLOAT NOT NULL,
            motivo VARCHAR(256) NOT NULL,
            operator_name VARCHAR(128) NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE employees ADD COLUMN IF NOT EXISTS username VARCHAR(64)",
        "ALTER TABLE employees ADD COLUMN IF NOT EXISTS password_hash VARCHAR(256)",
        "ALTER TABLE employees ADD COLUMN IF NOT EXISTS pode_transferir BOOLEAN DEFAULT FALSE",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS vinculo_id INTEGER",
        "ALTER TABLE pending_registrations ADD COLUMN IF NOT EXISTS phone VARCHAR(32)",
        "CREATE INDEX IF NOT EXISTS ix_products_vinculo_id ON products (vinculo_id)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS offline BOOLEAN DEFAULT FALSE",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_sales_tenant_client_uuid ON sales (tenant_id, client_uuid)",
        "ALTER TABLE cash_registers ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_cash_tenant_client_uuid ON cash_registers (tenant_id, client_uuid)",
        "ALTER TABLE customers ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_customers_tenant_client_uuid ON customers (tenant_id, client_uuid)",
        "ALTER TABLE customer_addresses ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "ALTER TABLE account_payments ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "ALTER TABLE cash_withdrawals ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_withdraw_tenant_client_uuid ON cash_withdrawals (tenant_id, client_uuid)",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS client_uuid VARCHAR(40)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_expenses_tenant_client_uuid ON expenses (tenant_id, client_uuid)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_accpay_tenant_client_uuid ON account_payments (tenant_id, client_uuid)",
        "CREATE UNIQUE INDEX IF NOT EXISTS ux_custaddr_tenant_client_uuid ON customer_addresses (tenant_id, client_uuid)",
        """CREATE TABLE IF NOT EXISTS expenses (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            date DATE NOT NULL,
            category VARCHAR(64) NOT NULL,
            description VARCHAR(256),
            amount FLOAT NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS cost_price FLOAT DEFAULT 0",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_price_card FLOAT DEFAULT 0",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS card_extra FLOAT DEFAULT 0",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS card_price FLOAT",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS combo_grupos TEXT",
        "ALTER TABLE sale_items ADD COLUMN IF NOT EXISTS escolhas TEXT",
        # Converte o acréscimo por produto em preço de cartão (só roda nas linhas ainda sem valor)
        "UPDATE products SET card_price = CASE WHEN COALESCE(card_extra, 0) > 0 "
        "THEN ROUND(CAST(COALESCE(sale_price, 0) + card_extra AS NUMERIC), 2) ELSE 0 END WHERE card_price IS NULL",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS cash_register_id INTEGER REFERENCES cash_registers(id)",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS payment_method VARCHAR(16) DEFAULT 'dinheiro'",
        "ALTER TABLE expenses ADD COLUMN IF NOT EXISTS operator_name VARCHAR(128)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_price_event FLOAT DEFAULT 0",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS event_mode BOOLEAN DEFAULT FALSE",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS paid_at TIMESTAMP",
        "ALTER TABLE sale_items ADD COLUMN IF NOT EXISTS cost_price FLOAT DEFAULT 0",
        """CREATE TABLE IF NOT EXISTS combo_items (
            id SERIAL PRIMARY KEY,
            combo_id INTEGER REFERENCES products(id) NOT NULL,
            component_id INTEGER REFERENCES products(id) NOT NULL,
            quantity FLOAT NOT NULL DEFAULT 1
        )""",
        """CREATE TABLE IF NOT EXISTS employees (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            name VARCHAR(128) NOT NULL,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS stock_movements (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            product_id INTEGER REFERENCES products(id),
            product_name VARCHAR(128) NOT NULL,
            type VARCHAR(8) NOT NULL,
            quantity INTEGER NOT NULL,
            motive VARCHAR(128),
            user_id INTEGER REFERENCES users(id),
            user_name VARCHAR(64),
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS vales (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            employee_id INTEGER REFERENCES employees(id) NOT NULL,
            amount FLOAT NOT NULL,
            date DATE NOT NULL,
            notes TEXT,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE customers ADD COLUMN IF NOT EXISTS cep VARCHAR(9)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS payment_entries TEXT",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS discount FLOAT DEFAULT 0",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS discount_type VARCHAR(8)",
        """CREATE TABLE IF NOT EXISTS customer_addresses (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            customer_id INTEGER REFERENCES customers(id) NOT NULL,
            label VARCHAR(64),
            address VARCHAR(256),
            neighborhood_id INTEGER REFERENCES neighborhoods(id),
            delivery_fee FLOAT DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS starts_at TIMESTAMP",
        "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS ends_at TIMESTAMP",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS logo_data BYTEA",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS logo_mime VARCHAR(32)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS preapproval_id VARCHAR(128)",
        """CREATE TABLE IF NOT EXISTS app_releases (
            id SERIAL PRIMARY KEY,
            version VARCHAR(32) NOT NULL,
            description TEXT,
            filename VARCHAR(256) NOT NULL,
            file_data BYTEA NOT NULL,
            file_size INTEGER NOT NULL,
            platform VARCHAR(16) DEFAULT 'android',
            uploaded_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS profile_complete BOOLEAN DEFAULT TRUE",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS street VARCHAR(256)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS number VARCHAR(16)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS neighborhood VARCHAR(128)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS city VARCHAR(128)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS state VARCHAR(2)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS cep VARCHAR(9)",
        """CREATE TABLE IF NOT EXISTS pending_registrations (
            id SERIAL PRIMARY KEY,
            store_name VARCHAR(128) NOT NULL,
            email VARCHAR(128) NOT NULL,
            password_hash VARCHAR(256) NOT NULL,
            plano VARCHAR(16) NOT NULL,
            preference_id VARCHAR(128),
            payment_id VARCHAR(128),
            status VARCHAR(16) DEFAULT 'pending',
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        # Índices de performance
        "DROP INDEX IF EXISTS idx_sales_tenant_id",
        "DROP INDEX IF EXISTS idx_sales_tenant_status",
        "CREATE INDEX IF NOT EXISTS idx_sales_tenant_created ON sales(tenant_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_sales_tenant_created_status ON sales(tenant_id, created_at DESC, status)",
        "CREATE INDEX IF NOT EXISTS idx_pedidos_tenant_status ON pedidos_online(tenant_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_pedidos_tenant_created ON pedidos_online(tenant_id, created_at)",
        "CREATE INDEX IF NOT EXISTS idx_products_tenant_id ON products(tenant_id)",
        "CREATE INDEX IF NOT EXISTS idx_sale_items_sale_id ON sale_items(sale_id)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS employee_id INTEGER REFERENCES employees(id)",
        "ALTER TABLE vales ADD COLUMN IF NOT EXISTS sale_id INTEGER REFERENCES sales(id)",
        "ALTER TABLE customers ADD COLUMN IF NOT EXISTS address_number VARCHAR(16)",
        "ALTER TABLE customers ADD COLUMN IF NOT EXISTS address_ref VARCHAR(256)",
        "ALTER TABLE sales ALTER COLUMN payment_method TYPE VARCHAR(32)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS image_url VARCHAR(512)",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS logo_url VARCHAR(512)",
        "ALTER TABLE app_releases ADD COLUMN IF NOT EXISTS file_url VARCHAR(512)",
        "ALTER TABLE app_releases ALTER COLUMN file_data DROP NOT NULL",
        "ALTER TABLE app_releases ADD COLUMN IF NOT EXISTS file_sha512 VARCHAR(128)",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS sale_id INTEGER REFERENCES sales(id)",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS numero_loja INTEGER",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS accepted_at TIMESTAMP",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS rejected_at TIMESTAMP",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS reject_reason TEXT",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS pack_parent_id INTEGER REFERENCES products(id)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS pack_qty INTEGER",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_price_cold FLOAT DEFAULT 0",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS sale_number INTEGER",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS sale_price_cold_card FLOAT DEFAULT 0",
        """CREATE TABLE IF NOT EXISTS coupons (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            code VARCHAR(32) NOT NULL,
            type VARCHAR(8) NOT NULL,
            amount FLOAT NOT NULL,
            active BOOLEAN DEFAULT TRUE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS max_uses INTEGER DEFAULT 0",
        "ALTER TABLE coupons ADD COLUMN IF NOT EXISTS used_count INTEGER DEFAULT 0",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS token VARCHAR(48) UNIQUE",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS rua VARCHAR(128)",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS numero VARCHAR(16)",
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS complemento VARCHAR(64)",
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS delivery_address VARCHAR(256)",
        """CREATE TABLE IF NOT EXISTS password_reset_tokens (
            id SERIAL PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) NOT NULL,
            token VARCHAR(64) UNIQUE NOT NULL,
            expires_at TIMESTAMP NOT NULL,
            used BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS product_number INTEGER",
        """UPDATE products SET product_number = sub.rn
           FROM (
               SELECT id, ROW_NUMBER() OVER (PARTITION BY tenant_id ORDER BY id) AS rn
               FROM products
           ) sub
           WHERE products.id = sub.id AND products.product_number IS NULL""",
        "ALTER TABLE product_types ADD COLUMN IF NOT EXISTS type_number INTEGER",
        """UPDATE product_types SET type_number = sub.rn
           FROM (
               SELECT id, ROW_NUMBER() OVER (PARTITION BY tenant_id ORDER BY id) AS rn
               FROM product_types
           ) sub
           WHERE product_types.id = sub.id AND product_types.type_number IS NULL""",
        "ALTER TABLE brands ADD COLUMN IF NOT EXISTS brand_number INTEGER",
        """UPDATE brands SET brand_number = sub.rn
           FROM (
               SELECT id, ROW_NUMBER() OVER (PARTITION BY tenant_id ORDER BY id) AS rn
               FROM brands
           ) sub
           WHERE brands.id = sub.id AND brands.brand_number IS NULL""",
        """CREATE TABLE IF NOT EXISTS pagamentos (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) ON DELETE CASCADE NOT NULL,
            valor NUMERIC(10,2) NOT NULL,
            plano VARCHAR(16) NOT NULL,
            paid_at TIMESTAMP NOT NULL DEFAULT NOW(),
            observacao TEXT,
            mp_payment_id VARCHAR(64) UNIQUE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        "ALTER TABLE pagamentos ADD COLUMN IF NOT EXISTS mp_payment_id VARCHAR(64) UNIQUE",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS subscription_cancelled BOOLEAN DEFAULT FALSE",
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS payment_id VARCHAR(128)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS online_active BOOLEAN DEFAULT TRUE",
        """CREATE TABLE IF NOT EXISTS master_otp (
            id SERIAL PRIMARY KEY,
            user_id INTEGER REFERENCES users(id) NOT NULL,
            code VARCHAR(6) NOT NULL,
            expires_at TIMESTAMP NOT NULL,
            used BOOLEAN DEFAULT FALSE,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        # Índices adicionais — tabelas consultadas por tenant_id em quase toda tela
        "CREATE INDEX IF NOT EXISTS idx_stock_movements_tenant_created ON stock_movements(tenant_id, created_at DESC)",
        "CREATE INDEX IF NOT EXISTS idx_employees_tenant_username ON employees(tenant_id, username)",
        "CREATE INDEX IF NOT EXISTS idx_users_tenant_username ON users(tenant_id, username)",
        "CREATE INDEX IF NOT EXISTS idx_customers_tenant_id ON customers(tenant_id)",
        "CREATE INDEX IF NOT EXISTS idx_expenses_tenant_date ON expenses(tenant_id, date)",
        "CREATE INDEX IF NOT EXISTS idx_vales_tenant_date ON vales(tenant_id, date)",
        "CREATE INDEX IF NOT EXISTS idx_cash_registers_tenant_status ON cash_registers(tenant_id, status)",
        "CREATE INDEX IF NOT EXISTS idx_coupons_tenant_code ON coupons(tenant_id, code)",
        "CREATE INDEX IF NOT EXISTS idx_customer_addresses_customer_id ON customer_addresses(customer_id)",
        "CREATE INDEX IF NOT EXISTS idx_combo_items_combo_id ON combo_items(combo_id)",
        "CREATE INDEX IF NOT EXISTS idx_products_tenant_active ON products(tenant_id, active)",
        # Categorias nativas (Combos, Promoção) — protegidas, sempre presentes
        "ALTER TABLE product_types ADD COLUMN IF NOT EXISTS protected BOOLEAN DEFAULT FALSE",
        "UPDATE product_types SET protected = TRUE WHERE LOWER(name) IN ('combos','combo','promoção','promocao')",
        """INSERT INTO product_types (tenant_id, name, protected, type_number)
           SELECT t.id, 'Combos', TRUE,
                  COALESCE((SELECT MAX(type_number) FROM product_types WHERE tenant_id = t.id), 0) + 1
           FROM tenants t
           WHERE NOT EXISTS (SELECT 1 FROM product_types pt
                             WHERE pt.tenant_id = t.id AND LOWER(pt.name) IN ('combos','combo'))""",
        """INSERT INTO product_types (tenant_id, name, protected, type_number)
           SELECT t.id, 'Promoção', TRUE,
                  COALESCE((SELECT MAX(type_number) FROM product_types WHERE tenant_id = t.id), 0) + 1
           FROM tenants t
           WHERE NOT EXISTS (SELECT 1 FROM product_types pt
                             WHERE pt.tenant_id = t.id AND LOWER(pt.name) IN ('promoção','promocao'))""",
        # Janela de validade das promoções
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS promo_starts_at TIMESTAMP",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS promo_ends_at TIMESTAMP",
        # Ordem manual das categorias (null = ordem alfabética padrão)
        "ALTER TABLE product_types ADD COLUMN IF NOT EXISTS sort_order INTEGER",
        # Tipo de negócio da loja (habilita recursos específicos: lanchonete)
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS business_type VARCHAR(16) DEFAULT 'varejo'",
        # Adicionais de produto (lanchonete) — JSON
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS addons TEXT",
        # Pagamento de fiado por funcionário: nome do responsável + created_by nulável
        "ALTER TABLE account_payments ADD COLUMN IF NOT EXISTS created_by_name VARCHAR(128)",
        "ALTER TABLE account_payments ALTER COLUMN created_by DROP NOT NULL",
        # Abertura de caixa por funcionário: opened_by pode ser nulo (autoria em operator_name)
        "ALTER TABLE cash_registers ALTER COLUMN opened_by DROP NOT NULL",
        # Bairro do cliente em texto livre (preenchido pelo CEP)
        "ALTER TABLE customers ADD COLUMN IF NOT EXISTS bairro VARCHAR(64)",
        # Multi-caixa: venda vinculada ao caixa do operador que a registrou
        "ALTER TABLE sales ADD COLUMN IF NOT EXISTS cash_register_id INTEGER REFERENCES cash_registers(id)",
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS sort_order INTEGER",
        # Disponibilidade no Cardápio da Loja (lanchonete)
        "ALTER TABLE products ADD COLUMN IF NOT EXISTS disponivel BOOLEAN DEFAULT TRUE",
        # Estoque do produto logo após cada movimentação (extrato)
        "ALTER TABLE stock_movements ADD COLUMN IF NOT EXISTS estoque_apos INTEGER",
        # Filiais: loja ligada a uma loja principal (mesmo login do dono)
        "ALTER TABLE tenants ADD COLUMN IF NOT EXISTS matriz_id INTEGER REFERENCES tenants(id)",
        # Acréscimo de cartão do pedido online (o cliente já via no total; o servidor não cobrava)
        "ALTER TABLE pedidos_online ADD COLUMN IF NOT EXISTS acrescimo DOUBLE PRECISION DEFAULT 0",
        # Recebimento de fiado entra no caixa de quem recebe, com a forma de pagamento
        "ALTER TABLE account_payments ADD COLUMN IF NOT EXISTS payment_method VARCHAR(16)",
        "ALTER TABLE account_payments ADD COLUMN IF NOT EXISTS cash_register_id INTEGER REFERENCES cash_registers(id)",
        """CREATE TABLE IF NOT EXISTS ingredients (
            id SERIAL PRIMARY KEY,
            tenant_id INTEGER REFERENCES tenants(id) NOT NULL,
            name VARCHAR(128) NOT NULL,
            unit VARCHAR(16) DEFAULT 'un',
            cost_price FLOAT DEFAULT 0,
            created_at TIMESTAMP DEFAULT NOW()
        )""",
        """CREATE TABLE IF NOT EXISTS product_ingredients (
            id SERIAL PRIMARY KEY,
            product_id INTEGER REFERENCES products(id) ON DELETE CASCADE NOT NULL,
            ingredient_id INTEGER REFERENCES ingredients(id) ON DELETE CASCADE NOT NULL,
            quantity FLOAT DEFAULT 1
        )""",
    ]
    with db.engine.connect() as conn:
        for sql in migrations:
            try:
                conn.execute(db.text(sql))
                conn.commit()
            except Exception:
                conn.rollback()

def create_app():
    app = Flask(__name__)
    secret = os.environ.get('SECRET_KEY')
    if not secret:
        import secrets
        secret = secrets.token_hex(32)
        import logging
        logging.getLogger(__name__).warning('[SECURITY] SECRET_KEY não definida — usando chave temporária. Sessões serão invalidadas a cada reinício.')
    app.config['SECRET_KEY'] = secret
    db_url = (
        os.environ.get('VENDIX_DB_URL') or
        os.environ.get('DATABASE_PUBLIC_URL') or
        os.environ.get('DATABASE_URL') or
        os.environ.get('POSTGRES_URL') or
        'sqlite:///vendix_dev.db'
    )
    # SQLAlchemy 2.x não aceita postgres://, converte para postgresql://
    if db_url.startswith('postgres://'):
        db_url = db_url.replace('postgres://', 'postgresql://', 1)
    app.config['SQLALCHEMY_DATABASE_URI'] = db_url
    app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
    app.config['MAX_CONTENT_LENGTH'] = 150 * 1024 * 1024  # 150 MB

    from datetime import timedelta
    app.config['REMEMBER_COOKIE_DURATION'] = timedelta(days=30)
    app.config['REMEMBER_COOKIE_HTTPONLY'] = True
    app.config['REMEMBER_COOKIE_SECURE'] = True
    app.config['SESSION_COOKIE_SECURE'] = True
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
    app.config['WTF_CSRF_TIME_LIMIT'] = None  # token vale a sessão toda (PDV fica aberto o dia inteiro)

    db.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = 'Faça login para acessar.'
    limiter.init_app(app)
    csrf.init_app(app)

    @app.after_request
    def _log_post_erro(resp):
        # Identifica a loja nos erros de POST (o Network Logs do Railway não mostra quem foi)
        try:
            from flask import request as _rq
            if _rq.method == 'POST' and resp.status_code >= 400:
                from flask_login import current_user as _cu
                loja = usr = '-'
                if _cu and _cu.is_authenticated:
                    t = getattr(_cu, 'tenant', None)
                    loja = f'{t.id}:{t.store_name}' if t else '-'
                    usr = getattr(_cu, 'username', None) or str(_cu.id)
                app.logger.warning(f'[POST_ERRO] {resp.status_code} {_rq.path} | loja={loja} | user={usr} '
                                   f'| ip={_rq.headers.get("X-Forwarded-For", _rq.remote_addr)} '
                                   f'| ua={(_rq.user_agent.string or "")[:80]}')
        except Exception:
            pass
        return resp

    from flask_wtf.csrf import CSRFError
    @app.errorhandler(CSRFError)
    def _csrf_erro(e):
        from flask import request as _rq, jsonify as _js
        app.logger.warning(f'[CSRF] {e.description} em {_rq.path}')
        if _rq.is_json or _rq.accept_mimetypes.best == 'application/json':
            return _js({'error': 'A página ficou muito tempo aberta. Recarregue (F5) e tente de novo.'}), 400
        return e

    from app.routes.main import main_bp
    from app.routes.auth import auth_bp
    from app.routes.dashboard import dashboard_bp
    from app.routes.master import master_bp
    from app.routes.products import products_bp
    from app.routes.customers import customers_bp
    from app.routes.sales import sales_bp
    from app.routes.cash import cash_bp
    from app.routes.stock import stock_bp
    from app.routes.account import account_bp
    from app.routes.apps import apps_bp
    from app.routes.vale import vale_bp
    from app.routes.despacho import despacho_bp
    from app.routes.config import config_bp
    from app.routes.dre import dre_bp
    from app.routes.loja import loja_bp
    from app.routes.pedidos_online import pedidos_online_bp
    from app.routes.register import register_bp
    from app.routes.assinatura import assinatura_bp
    from app.routes.completar_cadastro import completar_cadastro_bp
    from app.routes.download import download_bp
    from app.routes.insumos import insumos_bp
    from app.routes.empresa import empresa_bp
    from app.routes.ajuda import ajuda_bp
    from app.routes.transferencias import transferencias_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(master_bp)
    app.register_blueprint(products_bp)
    app.register_blueprint(customers_bp)
    app.register_blueprint(sales_bp)
    app.register_blueprint(cash_bp)
    app.register_blueprint(stock_bp)
    app.register_blueprint(account_bp)
    app.register_blueprint(apps_bp)
    app.register_blueprint(vale_bp)
    app.register_blueprint(despacho_bp)
    app.register_blueprint(config_bp)
    app.register_blueprint(dre_bp)
    app.register_blueprint(loja_bp)
    app.register_blueprint(pedidos_online_bp)
    app.register_blueprint(register_bp)
    app.register_blueprint(assinatura_bp)
    app.register_blueprint(completar_cadastro_bp)
    app.register_blueprint(download_bp)
    app.register_blueprint(insumos_bp)
    app.register_blueprint(empresa_bp)
    app.register_blueprint(ajuda_bp)
    app.register_blueprint(transferencias_bp)
    from app.routes.offline_sync import offline_bp, meta_usuario
    app.register_blueprint(offline_bp)
    def _vendix_novidades():
        """Aviso pós-atualização: programa na versão mais nova publicada e com texto de novidades."""
        import re
        from flask import request
        try:
            ua = request.headers.get('User-Agent') or ''
            m = re.search(r'vendix/(\d+\.\d+\.\d+)', ua, re.I)
            if not m or 'Electron' not in ua:
                return None
            info = {'versao': m.group(1), 'texto': ''}   # versão do programa (sempre guardada no PC)
            from flask_login import current_user
            t = getattr(current_user, 'tenant', None)
            if not t or not t.is_active:          # loja vencida/suspensa não vê o aviso
                return info
            from app.models.app_release import AppRelease
            r = (AppRelease.query.with_entities(AppRelease.version, AppRelease.description)
                 .filter_by(platform='windows').order_by(AppRelease.uploaded_at.desc()).first())
            if r and r.version == m.group(1):
                info['texto'] = (r.description or '').strip()
            return info
        except Exception:
            return None
    app.jinja_env.globals['vendix_novidades'] = _vendix_novidades
    app.jinja_env.globals['vendix_meta_usuario'] = meta_usuario

    # Blueprints que o master (admin do sistema) pode acessar.
    # O master não tem loja própria, então é bloqueado das telas internas de loja.
    _BP_LIBERADOS_MASTER = {'master', 'auth', 'main', 'loja',
                            'register', 'download', None}

    @app.before_request
    def bloquear_master_em_loja():
        from flask import request as req, redirect, url_for
        from flask_login import current_user
        if not current_user.is_authenticated or not current_user.is_master:
            return
        if req.blueprint not in _BP_LIBERADOS_MASTER:
            return redirect(url_for('master.dashboard'))

    @app.before_request
    def verificar_assinatura_ativa():
        from flask import request as req, redirect, url_for
        from flask_login import current_user, logout_user
        rotas_liberadas = {'auth.login', 'auth.logout', 'static', 'main.index',
                           'register.form', 'register.checkout', 'register.teste', 'register.webhook',
                           'register.sucesso', 'register.status', 'register.falha',
                           'register.pendente', 'download.pagina', 'download.arquivo',
                           'download.latest_yml', 'download.update_file'}
        if req.endpoint in rotas_liberadas:
            return
        if not current_user.is_authenticated or current_user.is_master                 or getattr(current_user, 'master_visitante', False):
            return
        tenant = current_user.tenant
        if tenant and not tenant.is_active and getattr(current_user, 'matriz_id', None):
            # Filial vencida: o dono volta para a loja principal em vez de sair do sistema
            from flask import session, flash
            session.pop('loja_ativa', None)
            flash(f'A assinatura da filial "{tenant.store_name}" venceu. Renove para continuar usando essa loja.', 'warning')
            return redirect(url_for('dashboard.index'))
        if tenant and not tenant.is_active and tenant.plan == 'trial' \
                and not getattr(current_user, 'is_employee', False):
            if (req.endpoint or '').startswith('assinatura.') or req.endpoint == 'auth.session_status':
                return
            from flask import flash
            flash('Seu teste grátis de 7 dias terminou. Escolha um plano para continuar usando o Vendix.', 'warning')
            return redirect(url_for('assinatura.index'))
        if tenant and not tenant.is_active:
            logout_user()
            from flask import flash
            if not (tenant.status == 'suspended' and tenant.subscription_cancelled):
                # cancelada na garantia: a mensagem do cancelamento já foi mostrada
                flash('Sua assinatura venceu. Renove para continuar acessando.', 'warning')
            return redirect(url_for('auth.login'))

    @app.before_request
    def verificar_perfil_completo():
        from flask import request as req, redirect, url_for
        from flask_login import current_user
        rotas_liberadas = {'completar_cadastro.index', 'auth.logout', 'auth.login', 'static'}
        if req.endpoint in rotas_liberadas:
            return
        if not current_user.is_authenticated:
            return
        if current_user.is_master or current_user.is_employee                 or getattr(current_user, 'master_visitante', False):
            return
        tenant = current_user.tenant
        from app.routes.completar_cadastro import perfil_ok
        if tenant and not perfil_ok(tenant):
            return redirect(url_for('completar_cadastro.index'))

    @app.after_request
    def security_headers(response):
        response.headers['X-Content-Type-Options'] = 'nosniff'
        response.headers['X-Frame-Options'] = 'SAMEORIGIN'
        response.headers['X-XSS-Protection'] = '1; mode=block'
        response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
        # geolocation=(self) permite que a loja use GPS do cliente
        response.headers['Permissions-Policy'] = 'geolocation=(self), microphone=(), camera=()'
        response.headers['Content-Security-Policy'] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://connect.facebook.net https://www.googletagmanager.com; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "font-src 'self' https://cdn.jsdelivr.net; "
            "img-src 'self' data: blob: https:; "
            "connect-src 'self' https://maps.googleapis.com https://nominatim.openstreetmap.org https://viacep.com.br https://brasilapi.com.br https://www.facebook.com https://connect.facebook.net; "
            "frame-src 'none'; "
            "object-src 'none'; "
            "base-uri 'self'; "
            "form-action 'self';"
        )
        return response

    @app.errorhandler(429)
    def rate_limit_exceeded(e):
        from flask import request, jsonify
        if request.is_json or request.path.startswith('/loja/'):
            return jsonify(erro='Muitas requisições. Tente novamente em instantes.'), 429
        from flask import render_template
        return render_template('errors/429.html'), 429

    @app.context_processor
    def inject_guia():
        """Primeiro acesso guiado: só no dashboard."""
        from flask import request as _r
        if _r.endpoint != 'dashboard.index':
            return {}
        try:
            from app.routes.ajuda import passos_guia
            return {'guia_passos': passos_guia()}
        except Exception:
            return {}

    @app.context_processor
    def inject_app_version():
        # No programa, mostra a versão instalada de verdade (vem no User-Agent: vendix/x.y.z)
        import re
        from flask import request
        m = re.search(r'vendix/(\d+\.\d+\.\d+)', request.headers.get('User-Agent') or '', re.I)
        return {'app_version': m.group(1) if m else APP_VERSION}

    @app.context_processor
    def inject_lojas_empresa():
        """Seletor de loja do dono (só aparece quando a empresa tem filial)."""
        from flask_login import current_user
        try:
            if (current_user.is_authenticated and not current_user.is_master
                    and not current_user.is_employee and current_user.role == 'admin'):
                from app.models.tenant import Tenant
                matriz = Tenant.query.get(getattr(current_user, 'matriz_id', None) or current_user.tenant_id)
                lojas = matriz.lojas_da_empresa() if matriz else []
                if len(lojas) > 1:
                    return {'lojas_empresa': lojas, 'loja_ativa_id': current_user.tenant_id}
        except Exception:
            pass
        return {'lojas_empresa': [], 'loja_ativa_id': None}

    @app.context_processor
    def inject_transferencias():
        """Menu de transferências (empresa com filial + permissão) e aviso de mercadoria a receber."""
        from flask_login import current_user
        try:
            if current_user.is_authenticated and not current_user.is_master:
                from app.routes.transferencias import pode_transferir
                t = current_user.tenant
                if pode_transferir() and t and len(t.lojas_da_empresa()) > 1:
                    from app.models.transferencia import Transferencia
                    n = Transferencia.query.filter_by(destino_id=current_user.tenant_id,
                                                      status='em_transito').count()
                    return {'transf_menu': True, 'transf_a_receber': n}
        except Exception:
            pass
        return {'transf_menu': False, 'transf_a_receber': 0}

    @app.context_processor
    def inject_nav_badges():
        from flask_login import current_user
        badges = {'entregas_pendentes': 0, 'entregas_retorno': 0}
        try:
            if current_user.is_authenticated:
                from app.models.sale import Sale
                tid = current_user.tenant_id
                base = Sale.query.filter_by(tenant_id=tid, status='confirmed', delivery_mode='entrega')
                badges['entregas_pendentes'] = base.filter(Sale.dispatched_at == None).count()
                badges['entregas_retorno']   = base.filter(Sale.dispatched_at != None, Sale.delivered_at == None).count()
                # Visual novo: selo "Caixa aberto" no menu do topo (só nessas lojas)
                t = current_user.tenant
                if t is not None and t.visual_novo:
                    from app.models.cash import CashRegister
                    badges['caixa_aberto_nav'] = CashRegister.query.filter_by(tenant_id=tid, status='open').count() > 0
        except Exception:
            pass
        return badges

    # Preparação do banco (tabelas + migrações + seed).
    # Em produção isso roda UMA vez por deploy via migrate.py, antes do gunicorn
    # subir — os workers recebem VENDIX_SKIP_BOOT_MIGRATIONS=1 e pulam a etapa.
    # Em qualquer outro uso (dev local, scripts), roda no boot como sempre.
    if os.environ.get('VENDIX_SKIP_BOOT_MIGRATIONS') != '1':
        preparar_banco(app)

    app.wsgi_app = LojaSubdomainMiddleware(app.wsgi_app)
    return app


def preparar_banco(app):
    """Cria tabelas, roda as migrações e o seed do master. Idempotente."""
    with app.app_context():
        app.logger.warning(f"[DB] vars: VENDIX={bool(os.environ.get('VENDIX_DB_URL'))} PUB={bool(os.environ.get('DATABASE_PUBLIC_URL'))} DB={bool(os.environ.get('DATABASE_URL'))}")
        try:
            from sqlalchemy.engine.url import make_url as _make_url
            _u = _make_url(app.config['SQLALCHEMY_DATABASE_URI'])
            app.logger.warning(f"[DB] host={_u.host} db={_u.database}")
        except Exception:
            app.logger.warning("[DB] URI configurada")
        from app.models.cash_withdrawal import CashWithdrawal  # noqa: F401
        from app.models.expense import Expense  # noqa: F401
        from app.models.combo import ComboItem  # noqa: F401
        from app.models.coupon import Coupon  # noqa: F401
        from app.models.customer_address import CustomerAddress  # noqa: F401
        from app.models.pedido_online import PedidoOnline  # noqa: F401
        from app.models.pending_registration import PendingRegistration  # noqa: F401
        from app.models.app_release import AppRelease  # noqa: F401
        from app.models.sale_archive import SaleArchive  # noqa: F401
        from app.models.transferencia import Transferencia  # noqa: F401
        from app.models.master_config import MasterConfig  # noqa: F401
        db.create_all()
        _run_migrations(db)
        try:
            from app.routes.transferencias import vincular_filiais_existentes
            vincular_filiais_existentes()
        except Exception as e:
            db.session.rollback()
            app.logger.error(f'[vinculo filiais] {e}')
        from app.seed import seed_master
        seed_master()

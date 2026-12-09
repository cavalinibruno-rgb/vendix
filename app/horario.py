"""Horário de funcionamento da loja (só informativo: quem abre/fecha o link é o caixa)."""
from datetime import datetime

DIAS = [('seg', 'Segunda'), ('ter', 'Terça'), ('qua', 'Quarta'), ('qui', 'Quinta'),
        ('sex', 'Sexta'), ('sab', 'Sábado'), ('dom', 'Domingo')]


def horarios(cfg):
    """{dia: {'aberto': bool, 'abre': 'HH:MM', 'fecha': 'HH:MM'}} para os 7 dias."""
    h = cfg.get('horarios') or {}
    return {k: {'aberto': bool((h.get(k) or {}).get('aberto')),
                'abre': (h.get(k) or {}).get('abre') or '',
                'fecha': (h.get(k) or {}).get('fecha') or ''} for k, _ in DIAS}


def do_form(form):
    out = {}
    for k, _ in DIAS:
        abre, fecha = form.get(f'h_{k}_abre', '')[:5], form.get(f'h_{k}_fecha', '')[:5]
        out[k] = {'aberto': bool(form.get(f'h_{k}_aberto')) and bool(abre and fecha), 'abre': abre, 'fecha': fecha}
    return out


def para_link(cfg):
    """Lista para o link: [{'dia', 'texto', 'hoje'}] e o texto de hoje. Vazio se nada cadastrado."""
    h = horarios(cfg)
    if not any(v['aberto'] for v in h.values()):
        return [], ''
    hoje = DIAS[datetime.now().weekday()][0]
    lista = []
    for k, nome in DIAS:
        v = h[k]
        txt = f"{v['abre']} às {v['fecha']}" if v['aberto'] else 'Fechado'
        lista.append({'dia': nome, 'texto': txt, 'hoje': k == hoje})
    return lista, next(x['texto'] for x in lista if x['hoje'])

"""Horário de funcionamento da loja (só informativo: quem abre/fecha o link é o caixa)."""
from datetime import datetime

DIAS = [('seg', 'Segunda'), ('ter', 'Terça'), ('qua', 'Quarta'), ('qui', 'Quinta'),
        ('sex', 'Sexta'), ('sab', 'Sábado'), ('dom', 'Domingo')]


def horarios(cfg):
    """{dia: {'aberto', 'abre', 'fecha', 'abre2', 'fecha2'}} para os 7 dias (2º horário opcional)."""
    h = cfg.get('horarios') or {}
    out = {}
    for k, _ in DIAS:
        v = h.get(k) or {}
        out[k] = {'aberto': bool(v.get('aberto')), 'abre': v.get('abre') or '', 'fecha': v.get('fecha') or '',
                  'abre2': v.get('abre2') or '', 'fecha2': v.get('fecha2') or ''}
    return out


def do_form(form):
    out = {}
    for k, _ in DIAS:
        abre, fecha = form.get(f'h_{k}_abre', '')[:5], form.get(f'h_{k}_fecha', '')[:5]
        abre2, fecha2 = form.get(f'h_{k}_abre2', '')[:5], form.get(f'h_{k}_fecha2', '')[:5]
        if not (abre2 and fecha2):
            abre2 = fecha2 = ''
        if not (abre and fecha) and abre2:          # só o 2º preenchido: vira o 1º
            abre, fecha, abre2, fecha2 = abre2, fecha2, '', ''
        out[k] = {'aberto': bool(form.get(f'h_{k}_aberto')) and bool(abre and fecha),
                  'abre': abre, 'fecha': fecha, 'abre2': abre2, 'fecha2': fecha2}
    return out


def texto_dia(v):
    if not v['aberto']:
        return 'Fechado'
    faixas = [(v['abre'], v['fecha'])]
    if v.get('abre2') and v.get('fecha2'):
        faixas.append((v['abre2'], v['fecha2']))
    faixas.sort()
    return ' e '.join(f'{a} às {f}' for a, f in faixas)


def para_link(cfg):
    """Lista para o link: [{'dia', 'texto', 'hoje'}] e o texto de hoje. Vazio se nada cadastrado."""
    h = horarios(cfg)
    if not any(v['aberto'] for v in h.values()):
        return [], ''
    hoje = DIAS[datetime.now().weekday()][0]
    lista = [{'dia': nome, 'texto': texto_dia(h[k]), 'hoje': k == hoje} for k, nome in DIAS]
    return lista, next(x['texto'] for x in lista if x['hoje'])

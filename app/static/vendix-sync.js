// Vendix: envia o que foi feito SEM INTERNET assim que o usuário está com internet,
// em qualquer tela. Ordem: 1) vendas da fila da tela de venda (internet caiu com a tela
// aberta); 2) registros do login sem internet do programa (abrir caixa, vendas, fechar caixa).
// window.vendixSync: promessa com quantos registros ainda faltam enviar.
(function () {
  if (/[?&]u=/.test(location.search)) return;              // tela aberta sem internet
  const m = document.querySelector('meta[name="vendix-usuario"]');
  if (!m) return;
  let chave; try { chave = JSON.parse(m.content).chave; } catch (_) { return; }
  const FILA_KEY = 'vendix_fila_offline_' + chave;          // mesma chave da tela de venda
  const CAD_KEY  = 'vendix_cadastros_offline_' + chave;     // clientes/endereços cadastrados sem internet
  const naTelaDeVenda = /^\/vendas\/nova\/?$/.test(location.pathname);   // ela mesma envia a fila

  function aviso(txt, cor) {
    const el = document.createElement('div');
    el.style.cssText = 'position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:99999;' +
      'padding:10px 16px;border-radius:10px;color:#fff;font:600 14px Segoe UI,sans-serif;max-width:90%;' +
      'box-shadow:0 4px 18px rgba(0,0,0,.3);cursor:pointer;background:' + cor;
    el.textContent = txt;
    el.onclick = () => el.remove();
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 12000);
  }
  const lerFila = () => { try { return JSON.parse(localStorage.getItem(FILA_KEY) || '[]'); } catch (_) { return []; } };

  // 0) clientes e endereços cadastrados sem internet (antes das vendas que usam eles)
  const lerCad = () => { try { return JSON.parse(localStorage.getItem(CAD_KEY) || '[]'); } catch (_) { return []; } };
  async function enviarCadastros() {
    const itens = lerCad();
    if (!itens.length) return { enviados: 0 };
    let d;
    try {
      const r = await fetch('/offline/cadastros', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                    body: JSON.stringify({ itens }) });
      d = await r.json();
    } catch (_) { return { enviados: 0, parou: true }; }
    const feitos = d.feitos || [];
    localStorage.setItem(CAD_KEY, JSON.stringify(lerCad().filter(x => !feitos.includes(x.uuid))));
    return { enviados: feitos.length, erro: d.erro };
  }

  // 1) fila da tela de venda
  async function enviarFila() {
    let enviadas = 0, erro = null;
    for (const v of lerFila()) {
      if (v._erro) continue;
      let d;
      try {
        const r = await fetch('/vendas/confirmar', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                     body: JSON.stringify(v) });
        if (r.status >= 500) break;
        d = await r.json();
      } catch (_) { break; }                                 // sem internet: tenta depois
      const f = lerFila(), i = f.findIndex(x => x.client_uuid === v.client_uuid);
      if (i < 0) continue;
      if (d.sale_id) { f.splice(i, 1); enviadas++; } else { f[i]._erro = d.error || 'Erro'; erro = f[i]._erro; }
      localStorage.setItem(FILA_KEY, JSON.stringify(f));
    }
    return { enviadas, erro };
  }

  // 2) registros do login sem internet (programa)
  async function enviarEventos() {
    if (!window.vendixOffline || !window.vendixOffline.pendentes) return { enviados: 0, vendas: 0 };
    const eventos = await window.vendixOffline.pendentes(chave);
    if (!eventos || !eventos.length) return { enviados: 0, vendas: 0 };
    let r, d = {};
    try {
      r = await fetch('/offline/sincronizar', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                body: JSON.stringify({ chave, eventos }) });
      d = await r.json();
    } catch (_) { return { enviados: 0, vendas: 0 }; }
    const feitos = d.feitos || [];
    if (feitos.length) await window.vendixOffline.enviados(chave, feitos);
    const erro = d.erro ? ((d.erro && d.erro.erro) || d.erro) : (r.status >= 400 ? 'Erro ' + r.status : null);
    return { enviados: feitos.length, vendas: eventos.filter(e => e.tipo === 'venda' && feitos.includes(e.uuid)).length, erro };
  }

  async function faltam() {
    const nFila = lerFila().length;
    const nEv = window.vendixOffline && window.vendixOffline.pendentes ? ((await window.vendixOffline.pendentes(chave)) || []).length : 0;
    return nFila + nEv + lerCad().length;
  }

  async function sincronizar() {
    const c = await enviarCadastros();
    if (c.parou) return { faltam: await faltam(), enviou: 0 };   // sem internet
    const a = naTelaDeVenda ? { enviadas: 0 } : await enviarFila();
    const b = await enviarEventos();
    const vendas = (a.enviadas || 0) + (b.vendas || 0);
    const erro = c.erro || a.erro || b.erro;
    if (erro) aviso('Algo feito sem internet não pôde ser enviado: ' + erro, '#dc3545');
    else if (vendas || b.enviados) aviso('Internet de volta: o que foi feito sem internet foi enviado' +
                                         (vendas ? ' (' + vendas + ' venda(s))' : '') + '.', '#198754');
    return { faltam: await faltam(), enviou: (c.enviados || 0) + (a.enviadas || 0) + (b.enviados || 0) };
  }

  window.vendixSync = sincronizar();
  window.vendixSincronizar = sincronizar;
})();

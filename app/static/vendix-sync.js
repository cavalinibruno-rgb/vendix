// Vendix (programa): envia o que foi feito SEM INTERNET (abrir caixa, vendas, fechar caixa)
// assim que o usuário entra com internet. No navegador comum não faz nada.
(function () {
  if (!window.vendixOffline || !window.vendixOffline.pendentes) return;
  if (/[?&]u=/.test(location.search)) return;            // tela aberta sem internet
  const m = document.querySelector('meta[name="vendix-usuario"]');
  if (!m) return;
  let chave; try { chave = JSON.parse(m.content).chave; } catch (_) { return; }

  function aviso(txt, cor) {
    const el = document.createElement('div');
    el.style.cssText = 'position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:99999;' +
      'padding:10px 16px;border-radius:10px;color:#fff;font:600 14px Segoe UI,sans-serif;max-width:90%;' +
      'box-shadow:0 4px 18px rgba(0,0,0,.3);background:' + cor;
    el.textContent = txt;
    el.onclick = () => el.remove();
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 12000);
  }

  async function enviar() {
    const eventos = await window.vendixOffline.pendentes(chave);
    if (!eventos || !eventos.length) return;
    let r;
    try {
      r = await fetch('/offline/sincronizar', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chave, eventos }),
      });
    } catch (_) { return; }                                 // sem internet: tenta na próxima página
    let d = {}; try { d = await r.json(); } catch (_) { return; }
    const feitos = d.feitos || [];
    const resto = feitos.length ? await window.vendixOffline.enviados(chave, feitos) : eventos.length;
    const nVendas = eventos.filter(e => e.tipo === 'venda' && feitos.includes(e.uuid)).length;
    if (d.erro || r.status >= 400) {
      aviso('Registros feitos sem internet: ' + resto + ' não puderam ser enviados. ' +
            ((d.erro && d.erro.erro) || d.erro || ('Erro ' + r.status)), '#dc3545');
    } else if (feitos.length) {
      aviso('Internet de volta: ' + feitos.length + ' registro(s) feitos sem internet foram enviados' +
            (nVendas ? ' (' + nVendas + ' venda(s))' : '') + '.', '#198754');
    }
  }
  enviar();
})();

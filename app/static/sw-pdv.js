// Vendix: service worker SÓ da tela Nova Venda (escopo /vendas/nova).
// Nenhuma outra página do sistema passa por aqui.
// Com internet: a página e os dados vêm do servidor como sempre (a cópia guardada só é usada se a rede falhar).
const CACHE = 'pdv-offline-v2';  // (não mudar à toa: trocar apaga as cópias guardadas)
const PDV = '/vendas/nova';
const DADOS = ['/produtos/api/todos', '/clientes/bairros/api', '/vale/api/funcionarios', '/clientes/api/offline'];

self.addEventListener('install', () => self.skipWaiting());
self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k.startsWith('pdv-offline-') && k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

// Marca a resposta que veio da cópia guardada (a tela sabe que está sem internet)
function daCopia(c) {
  if (!c) return c;
  const h = new Headers(c.headers); h.set('X-Vendix-Copia', '1');
  return c.blob().then(b => new Response(b, { status: c.status, statusText: c.statusText, headers: h }));
}

function guardar(chave, resp) {
  if (resp && resp.ok && !resp.redirected && (resp.type === 'basic' || resp.type === 'cors')) {
    const copia = resp.clone();
    const usuario = resp.headers.get('X-Vendix-Usuario');
    const copiaUsuario = usuario && chave.startsWith(PDV) ? resp.clone() : null;
    caches.open(CACHE).then(c => {
      // ?u=X só guarda a tela se ela for mesmo do usuário X
      if (!chave.startsWith(PDV + '?u=') || chave === PDV + '?u=' + usuario) c.put(chave, copia);
      if (copiaUsuario) c.put(PDV + '?u=' + usuario, copiaUsuario);   // tela de venda deste usuário
    });
  }
  return resp;
}

// Rede primeiro. Se a rede FALHAR, usa a cópia. Se a rede só estiver lenta, usa a cópia
// depois de `ms` (se existir); sem cópia, continua esperando a rede normalmente.
function redePrimeiro(req, chave, ms) {
  // Computador sem rede (cabo/Wi-Fi fora): usa a cópia na hora, sem esperar
  if (self.navigator && self.navigator.onLine === false) {
    return caches.match(chave).then(c => c ? daCopia(c) : fetch(req));
  }
  const rede = fetch(req).then(r => guardar(chave, r));
  return new Promise(resolve => {
    let pronto = false;
    const usarCopia = () => caches.match(chave).then(c => {
      if (pronto) return;
      if (c) { pronto = true; resolve(daCopia(c)); }
    });
    const t = setTimeout(usarCopia, ms);
    rede.then(r => { clearTimeout(t); if (!pronto) { pronto = true; resolve(r); } })
        .catch(() => { clearTimeout(t); caches.match(chave).then(c => { if (!pronto) { pronto = true; resolve(c ? daCopia(c) : Response.error()); } }); });
  });
}

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;                 // venda (POST) nunca passa pelo SW
  const url = new URL(req.url);

  if (req.mode === 'navigate') {
    if (url.pathname === PDV) {
      // ?u=<loja_usuario>: o programa abrindo sem internet a tela de venda de um usuário
      const u = url.searchParams.get('u');
      event.respondWith(redePrimeiro(req, u ? PDV + '?u=' + u : PDV, 3000));
    }
    return;
  }
  if (url.origin === self.location.origin && DADOS.includes(url.pathname)) {
    event.respondWith(redePrimeiro(req, url.pathname, 3000));
    return;
  }
  // qualquer outra coisa (inclusive Bootstrap/CDN e /static, que ficam no cache normal do navegador): segue direto para a rede, sem interferência
});

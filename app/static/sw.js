// Vendix service worker: deixa o PDV abrir e vender sem internet.
// Servido em /sw.js (escopo do site todo).
const CACHE = 'vendix-v2';
const PDV = '/vendas/nova';
// Dados que o PDV precisa para funcionar offline (rede primeiro, cópia guardada se cair)
const DADOS = ['/produtos/api/todos', '/clientes/bairros/api', '/vale/api/funcionarios'];

self.addEventListener('install', () => self.skipWaiting());

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function guardar(req, resp) {
  if (resp && resp.ok && !resp.redirected && (resp.type === 'basic' || resp.type === 'cors' || resp.type === 'opaque')) {
    const copia = resp.clone();
    caches.open(CACHE).then(c => c.put(req, copia));
  }
  return resp;
}

// Rede com limite de tempo: internet "pendurada" não pode travar o caixa
function redeComTempo(req, ms) {
  return new Promise((resolve, reject) => {
    const t = setTimeout(() => reject(new Error('timeout')), ms);
    fetch(req).then(r => { clearTimeout(t); resolve(r); }, e => { clearTimeout(t); reject(e); });
  });
}

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);

  // Bootstrap e ícones (CDN): cópia guardada primeiro
  if (url.hostname === 'cdn.jsdelivr.net') {
    event.respondWith(
      caches.match(req).then(c => c || fetch(req).then(r => guardar(req, r)))
    );
    return;
  }
  if (url.origin !== self.location.origin) return;

  // Página do PDV
  if (url.pathname === PDV) {
    event.respondWith(
      redeComTempo(req, 6000).then(r => guardar(PDV, r))
        .catch(() => caches.match(PDV).then(c => c || Response.error()))
    );
    return;
  }

  // Dados do PDV e arquivos estáticos
  if (DADOS.includes(url.pathname) || url.pathname.startsWith('/static/')) {
    event.respondWith(
      redeComTempo(req, 6000).then(r => guardar(req, r))
        .catch(() => caches.match(req).then(c => c || Response.error()))
    );
    return;
  }

  // Qualquer outra página sem internet: abre o PDV guardado
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).catch(() => caches.match(PDV).then(c => c || Response.error()))
    );
  }
});

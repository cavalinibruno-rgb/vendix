const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  // Legado
  printSilent: (url) => ipcRenderer.invoke('print-silent', url, null),
  // Usado pelo PDV
  getPrinters: () => ipcRenderer.invoke('get-printers'),
  printRaw:    (url, printer) => ipcRenderer.invoke('print-raw', url, printer),
  cancelarImpressao: (printer, job) => ipcRenderer.invoke('cancelar-impressao', printer, job),
});

// ── Login sem internet ─────────────────────────────────
// Com internet: só observa o login que deu certo para guardar (senha embaralhada) neste computador.
contextBridge.exposeInMainWorld('vendixOffline', {
  entrar: (login, senha) => ipcRenderer.invoke('offline-entrar', login, senha),
  tentarOnline: () => ipcRenderer.invoke('offline-tentar-online'),
  usuarios: () => ipcRenderer.invoke('offline-usuarios'),
  estado: () => ipcRenderer.invoke('offline-estado'),
  abrirCaixa: (troco) => ipcRenderer.invoke('offline-abrir-caixa', troco),
  fecharCaixa: (contado, obs) => ipcRenderer.invoke('offline-fechar-caixa', contado, obs),
  venda: (venda, total, formas, extra) => ipcRenderer.invoke('offline-venda', venda, total, formas, extra),
  retirada: (valor, motivo) => ipcRenderer.invoke('offline-retirada', valor, motivo),
  despesa: (valor, categoria, descricao, forma) => ipcRenderer.invoke('offline-despesa', valor, categoria, descricao, forma),
  config: (cfg) => ipcRenderer.invoke('offline-config', cfg),
  fiadoCliente: (customer_ref) => ipcRenderer.invoke('offline-fiado-cliente', customer_ref),
  fiado: (customer_ref, cliente, valor, forma, obs) => ipcRenderer.invoke('offline-fiado', customer_ref, cliente, valor, forma, obs),
  entregue: (ref) => ipcRenderer.invoke('offline-entregue', ref),
  ir: (destino) => ipcRenderer.invoke('offline-ir', destino),
  pendentes: (chave) => ipcRenderer.invoke('offline-pendentes', chave),
  enviados: (chave, uuids) => ipcRenderer.invoke('offline-enviados', chave, uuids),
});

window.addEventListener('submit', e => {
  const f = e.target;
  if (!f || !f.querySelector) return;
  const senha = f.querySelector('input[name=password]');
  const login = f.querySelector('input[name=email]');
  if (senha && login && /\/login\/?$/.test(location.pathname)) {
    ipcRenderer.send('offline-login-tentativa', login.value, senha.value);
  }
}, true);

window.addEventListener('DOMContentLoaded', () => {
  document.title = 'Vendix';
  // Página logada: confirma o login observado (a senha estava certa)
  const m = document.querySelector('meta[name="vendix-usuario"]');
  // (?u= é a tela de venda aberta SEM internet: os dados dela são antigos, não servem)
  if (m && !/\/login\/?$/.test(location.pathname) && !/[?&]u=/.test(location.search)) {
    try { ipcRenderer.send('offline-login-confirmado', JSON.parse(m.content)); } catch (_) {}
  }
});

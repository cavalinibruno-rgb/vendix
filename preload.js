const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('electronAPI', {
  // Legado
  printSilent: (url) => ipcRenderer.invoke('print-silent', url, null),
  // Usado pelo PDV
  getPrinters: () => ipcRenderer.invoke('get-printers'),
  printRaw:    (url, printer) => ipcRenderer.invoke('print-raw', url, printer),
});

// ── Login sem internet ─────────────────────────────────
// Com internet: só observa o login que deu certo para guardar (senha embaralhada) neste computador.
contextBridge.exposeInMainWorld('vendixOffline', {
  entrar: (login, senha) => ipcRenderer.invoke('offline-entrar', login, senha),
  tentarOnline: () => ipcRenderer.invoke('offline-tentar-online'),
  usuarios: () => ipcRenderer.invoke('offline-usuarios'),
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
  if (m && !/\/login\/?$/.test(location.pathname)) {
    try { ipcRenderer.send('offline-login-confirmado', JSON.parse(m.content)); } catch (_) {}
  }
});

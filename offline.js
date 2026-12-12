// Vendix: login sem internet.
// Com internet o programa funciona igual sempre. Só quando o servidor não abre,
// mostra o login guardado neste computador e leva à tela de venda guardada do usuário.
const { app, ipcMain } = require('electron');
const path   = require('path');
const fs     = require('fs');
const crypto = require('crypto');

const ARQ = () => path.join(app.getPath('userData'), 'vendix-offline.json');
const ITER = 120000;

function ler() {
  try { return JSON.parse(fs.readFileSync(ARQ(), 'utf8')); } catch (_) { return { usuarios: {} }; }
}
function gravar(d) {
  const tmp = ARQ() + '.tmp';
  fs.writeFileSync(tmp, JSON.stringify(d, null, 1));
  fs.renameSync(tmp, ARQ());
}
const norm = s => String(s || '').trim().toLowerCase();
function hash(senha, sal) {
  return crypto.pbkdf2Sync(String(senha), sal, ITER, 32, 'sha256').toString('hex');
}

let tentativa = null;      // { login, senha, em } — só em memória, até a próxima página confirmar
let sessao = null;         // usuário logado sem internet

function instalar(win, BASE) {
  const wc = win.webContents;
  const telaLogin = (msg) => {
    const q = msg ? '?msg=' + encodeURIComponent(msg) : '';
    wc.loadFile(path.join(__dirname, 'assets', 'offline-login.html'), { search: q.slice(1) });
  };

  // Login observado na tela de login (com internet)
  ipcMain.on('offline-login-tentativa', (_e, login, senha) => {
    tentativa = { login: norm(login), senha: String(senha || ''), em: Date.now() };
  });
  // Página logada abriu: a senha estava certa → guarda (embaralhada)
  ipcMain.on('offline-login-confirmado', (_e, info) => {
    if (!tentativa || Date.now() - tentativa.em > 120000 || !tentativa.login || !tentativa.senha) { tentativa = null; return; }
    if (!info || !info.chave) return;
    const d = ler();
    const sal = crypto.randomBytes(16).toString('hex');
    d.usuarios[tentativa.login] = {
      sal, hash: hash(tentativa.senha, sal), chave: String(info.chave),
      nome: info.nome || '', loja: info.loja || '', salvo_em: new Date().toISOString(),
    };
    tentativa = null;
    try { gravar(d); } catch (_) {}
  });

  ipcMain.handle('offline-usuarios', () => Object.values(ler().usuarios).map(u => ({ nome: u.nome, loja: u.loja })));

  ipcMain.handle('offline-entrar', (_e, login, senha) => {
    const u = ler().usuarios[norm(login)];
    if (!u) return { ok: false, erro: 'Este usuário ainda não entrou com internet neste computador.' };
    const h = hash(senha, u.sal);
    if (!crypto.timingSafeEqual(Buffer.from(h, 'hex'), Buffer.from(u.hash, 'hex'))) {
      return { ok: false, erro: 'Senha incorreta.' };
    }
    sessao = { chave: u.chave, nome: u.nome };
    wc.loadURL(BASE + '/vendas/nova?u=' + encodeURIComponent(u.chave));
    return { ok: true };
  });

  ipcMain.handle('offline-tentar-online', () => { sessao = null; wc.loadURL(BASE + '/login'); return true; });

  // Página do Vendix não abriu (sem internet) → login offline / volta à venda
  wc.on('did-fail-load', (_e, code, _desc, url, isMain) => {
    if (!isMain || code === -3 || !String(url).startsWith(BASE)) return;   // -3 = navegação cancelada
    const naVenda = String(url).includes('/vendas/nova');
    if (sessao && !naVenda) { wc.loadURL(BASE + '/vendas/nova?u=' + encodeURIComponent(sessao.chave)); return; }
    if (sessao && naVenda) {
      sessao = null;
      telaLogin('A tela de venda deste usuário ainda não foi guardada neste computador. Abra a Nova Venda uma vez com internet.');
      return;
    }
    telaLogin('');
  });
}

module.exports = { instalar };

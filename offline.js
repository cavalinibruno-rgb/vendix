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
    atualizarCaixaServidor(info);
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

  // ── Caixa e vendas sem internet ──────────────────────
  const caixaDe = (d, ch) => ((d.estado || {})[ch] || {}).caixa || null;
  const eventosDe = (d, ch) => (d.eventos || {})[ch] || [];
  const registrar = (d, ch, ev) => { d.eventos = d.eventos || {}; (d.eventos[ch] = d.eventos[ch] || []).push(ev); };
  const setCaixa = (d, ch, c) => { d.estado = d.estado || {}; d.estado[ch] = Object.assign(d.estado[ch] || {}, { caixa: c }); };
  const agoraIso = () => new Date().toISOString();   // com fuso (UTC): o servidor converte
  const novoId = () => crypto.randomUUID();

  // Com internet, cada página logada informa o caixa aberto no servidor (se não há nada pendente aqui)
  function atualizarCaixaServidor(info) {
    if (!info || !info.chave || !('caixa' in info)) return;
    const d = ler();
    if (Array.isArray(info.categorias) && JSON.stringify(d.categorias) !== JSON.stringify(info.categorias)) {
      d.categorias = info.categorias; try { gravar(d); } catch (_) {}
    }
    if (eventosDe(d, info.chave).length) return;        // há registros sem internet ainda não enviados
    const c = info.caixa ? { ref: String(info.caixa.id), origem: 'servidor', troco: info.caixa.troco || 0,
                             aberto_em: info.caixa.aberto_em || '', entregas: info.caixa.entregas || [] } : null;
    const antes = JSON.stringify(caixaDe(d, info.chave));
    if (antes !== JSON.stringify(c)) { setCaixa(d, info.chave, c); try { gravar(d); } catch (_) {} }
  }

  ipcMain.handle('offline-estado', () => {
    if (!sessao) return null;
    const d = ler();
    const caixa = caixaDe(d, sessao.chave);
    return Object.assign({ nome: sessao.nome, loja: sessao.loja, chave: sessao.chave, caixa,
                           pendentes: eventosDe(d, sessao.chave).length, categorias: d.categorias || ['Outros'],
                           config: d.config || {} }, resumoCaixa(d, sessao.chave, caixa));
  });

  // Vendas que contam no caixa (entrega só depois de entregue) e entregas em andamento
  function resumoCaixa(d, ch, caixa) {
    if (!caixa) return { vendas: [], entregas: [], fiados: [], retiradas: [], despesas: [] };
    const evs = eventosDe(d, ch);
    const entregues = new Set(evs.filter(e => e.tipo === 'entregue').map(e => e.venda_ref));
    const doCaixa = evs.filter(e => e.tipo === 'venda' && e.caixa_ref === caixa.ref);
    const ehEntrega = v => v.venda && v.venda.delivery_mode === 'entrega';
    const entregas = doCaixa.filter(ehEntrega).map(v => ({ ref: v.uuid, cliente: v.cliente || '', endereco: (v.venda.delivery_address || ''),
                                                            total: v.total, formas: v.formas, entregue: entregues.has(v.uuid), sem_internet: true }))
      .concat((caixa.entregas || []).map(e => ({ ref: 'id:' + e.id, cliente: e.cliente || '', endereco: e.endereco || '',
                                                 total: e.total, formas: e.formas, entregue: entregues.has('id:' + e.id) })));
    const vendas = doCaixa.filter(v => !ehEntrega(v) || entregues.has(v.uuid)).map(v => ({ em: v.em, total: v.total, formas: v.formas }))
      .concat(entregas.filter(e => e.entregue && !e.sem_internet).map(e => ({ total: e.total, formas: e.formas })));
    const fiados = evs.filter(e => e.tipo === 'fiado' && e.caixa_ref === caixa.ref)
      .map(e => ({ cliente: e.cliente || '', valor: e.valor, forma: e.forma, em: e.em }));
    const retiradas = evs.filter(e => e.tipo === 'retirada' && e.caixa_ref === caixa.ref)
      .map(e => ({ valor: e.valor, motivo: e.motivo, em: e.em }));
    const despesas = evs.filter(e => e.tipo === 'despesa' && e.caixa_ref === caixa.ref)
      .map(e => ({ valor: e.valor, categoria: e.categoria, descricao: e.descricao, forma: e.forma, em: e.em }));
    return { vendas, entregas, fiados, retiradas, despesas };
  }

  ipcMain.handle('offline-entregue', (_e, ref) => {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    const caixa = caixaDe(d, sessao.chave);
    const e = resumoCaixa(d, sessao.chave, caixa).entregas.find(x => x.ref === ref);
    if (!e) return { ok: false, erro: 'Entrega não encontrada.' };
    if (e.entregue) return { ok: true };
    registrar(d, sessao.chave, { tipo: 'entregue', uuid: novoId(), venda_ref: ref, em: agoraIso() });
    gravar(d);
    return { ok: true };
  });

  // Movimento do fiado de um cliente ainda não enviado (compras na Conta e recebimentos)
  // Retirada (sangria) e despesa pagas pelo caixa
  function movCaixa(tipo, dados) {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    const c = caixaDe(d, sessao.chave);
    if (!c) return { ok: false, erro: 'Nenhum caixa aberto.' };
    const v = Math.round((parseFloat(String(dados.valor || '0').replace(',', '.')) || 0) * 100) / 100;
    if (v <= 0) return { ok: false, erro: 'Informe um valor válido.' };
    const ev = Object.assign({ tipo, uuid: novoId(), caixa_ref: c.ref, valor: v, em: agoraIso() }, dados.extra);
    registrar(d, sessao.chave, ev);
    gravar(d);
    return { ok: true, em: ev.em };
  }
  ipcMain.handle('offline-retirada', (_e, valor, motivo) => {
    if (!String(motivo || '').trim()) return { ok: false, erro: 'Informe o motivo da retirada.' };
    return movCaixa('retirada', { valor, extra: { motivo: String(motivo).trim().slice(0, 256) } });
  });
  ipcMain.handle('offline-despesa', (_e, valor, categoria, descricao, forma) => {
    if (!String(categoria || '').trim()) return { ok: false, erro: 'Selecione a categoria.' };
    return movCaixa('despesa', { valor, extra: { categoria: String(categoria).slice(0, 64), descricao: String(descricao || '').slice(0, 256),
                                                 forma: forma === 'pix' ? 'pix' : 'dinheiro' } });
  });
  // Impressora e largura da notinha (a tela de venda informa; a tela do caixa usa para imprimir)
  ipcMain.handle('offline-config', (_e, cfg) => {
    const d = ler(); const novo = Object.assign({}, d.config || {}, cfg || {});
    if (JSON.stringify(novo) !== JSON.stringify(d.config || {})) { d.config = novo; gravar(d); }
    return true;
  });

  ipcMain.handle('offline-fiado-cliente', (_e, customer_ref) => {
    if (!sessao) return { compras: 0, recebido: 0 };
    const ref = String(customer_ref), evs = eventosDe(ler(), sessao.chave);
    const compras = evs.filter(e => e.tipo === 'venda' && e.venda && String(e.venda.customer_id) === ref && e.venda.payment_method === 'conta')
      .reduce((s, e) => s + (Number(e.total) || 0), 0);
    const recebido = evs.filter(e => e.tipo === 'fiado' && e.customer_ref === ref).reduce((s, e) => s + (Number(e.valor) || 0), 0);
    return { compras, recebido };
  });

  ipcMain.handle('offline-fiado', (_e, customer_ref, cliente, valor, forma, obs) => {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    const c = caixaDe(d, sessao.chave);
    if (!c) return { ok: false, erro: 'Abra o caixa para receber: o valor entra no caixa de quem recebe.' };
    const v = Math.round((parseFloat(String(valor || '0').replace(',', '.')) || 0) * 100) / 100;
    if (v <= 0) return { ok: false, erro: 'Informe um valor válido.' };
    if (!customer_ref) return { ok: false, erro: 'Selecione o cliente.' };
    const f = ['dinheiro', 'pix', 'credito', 'debito'].includes(forma) ? forma : 'dinheiro';
    registrar(d, sessao.chave, { tipo: 'fiado', uuid: novoId(), caixa_ref: c.ref, customer_ref: String(customer_ref),
                                 cliente: String(cliente || ''), valor: v, forma: f, obs: String(obs || '').slice(0, 500), em: agoraIso() });
    gravar(d);
    return { ok: true };
  });

  ipcMain.handle('offline-abrir-caixa', (_e, troco) => {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    if (caixaDe(d, sessao.chave)) return { ok: false, erro: 'Já existe um caixa aberto. Feche-o antes.' };
    const id = novoId(), em = agoraIso(), t = Math.max(0, Math.round((parseFloat(troco) || 0) * 100) / 100);
    registrar(d, sessao.chave, { tipo: 'abrir', uuid: id, troco: t, em });
    setCaixa(d, sessao.chave, { ref: 'off:' + id, origem: 'offline', troco: t, aberto_em: em });
    gravar(d);
    return { ok: true };
  });

  ipcMain.handle('offline-fechar-caixa', (_e, contado, obs) => {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    const c = caixaDe(d, sessao.chave);
    if (!c) return { ok: false, erro: 'Nenhum caixa aberto.' };
    const pend = resumoCaixa(d, sessao.chave, c).entregas.filter(x => !x.entregue).length;
    if (pend) return { ok: false, erro: `Há ${pend} entrega(s) em andamento. Marque como entregue antes de fechar o caixa.` };
    const n = v => Math.round((parseFloat(String(v || '0').replace(',', '.')) || 0) * 100) / 100;
    const cont = { dinheiro: n(contado.dinheiro), credito: n(contado.credito), debito: n(contado.debito), pix: n(contado.pix) };
    registrar(d, sessao.chave, { tipo: 'fechar', uuid: novoId(), caixa_ref: c.ref, contado: cont, obs: String(obs || '').slice(0, 500), em: agoraIso() });
    setCaixa(d, sessao.chave, null);
    gravar(d);
    return { ok: true };
  });

  // extra (opcional): { caixa_ref, em } — venda que já estava na fila da tela de venda (internet caiu com ela aberta)
  ipcMain.handle('offline-venda', (_e, venda, total, formas, extra) => {
    if (!sessao) return { ok: false, erro: 'Entre novamente.' };
    const d = ler();
    const c = caixaDe(d, sessao.chave);
    const ref = extra && extra.caixa_ref ? String(extra.caixa_ref) : (c && c.ref);
    if (!ref) return { ok: false, erro: 'Caixa fechado. Abra o caixa para vender.' };
    const uuid = (venda && venda.client_uuid) || novoId();
    if (eventosDe(d, sessao.chave).some(e => e.uuid === uuid)) return { ok: true, repetida: true };
    registrar(d, sessao.chave, { tipo: 'venda', uuid, caixa_ref: ref, em: (extra && extra.em) || agoraIso(), venda, total, formas,
                                 cliente: (extra && extra.cliente) || '' });
    gravar(d);
    return { ok: true };
  });

  ipcMain.handle('offline-ir', (_e, destino) => {
    if (destino === 'sair') { sessao = null; telaLogin(''); return true; }
    if (!sessao) { telaLogin(''); return true; }
    if (destino === 'caixa') wc.loadFile(path.join(__dirname, 'assets', 'offline-caixa.html'));
    else wc.loadURL(BASE + '/vendas/nova?u=' + encodeURIComponent(sessao.chave));
    return true;
  });

  // ── Envio quando a internet volta (chamado por uma página logada com internet) ──
  ipcMain.handle('offline-pendentes', (_e, chave) => eventosDe(ler(), String(chave)));
  ipcMain.handle('offline-enviados', (_e, chave, uuids) => {
    const d = ler(); const ch = String(chave); const set = new Set(uuids || []);
    d.eventos = d.eventos || {};
    d.eventos[ch] = eventosDe(d, ch).filter(e => !set.has(e.uuid));
    if (!d.eventos[ch].length) delete d.eventos[ch];
    gravar(d);
    return eventosDe(d, ch).length;
  });

  ipcMain.handle('offline-usuarios', () => Object.values(ler().usuarios).map(u => ({ nome: u.nome, loja: u.loja })));

  ipcMain.handle('offline-entrar', (_e, login, senha) => {
    const u = ler().usuarios[norm(login)];
    if (!u) return { ok: false, erro: 'Este usuário ainda não entrou com internet neste computador.' };
    const h = hash(senha, u.sal);
    if (!crypto.timingSafeEqual(Buffer.from(h, 'hex'), Buffer.from(u.hash, 'hex'))) {
      return { ok: false, erro: 'Senha incorreta.' };
    }
    sessao = { chave: u.chave, nome: u.nome, loja: u.loja };
    if (caixaDe(ler(), u.chave)) wc.loadURL(BASE + '/vendas/nova?u=' + encodeURIComponent(u.chave));
    else wc.loadFile(path.join(__dirname, 'assets', 'offline-caixa.html'));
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

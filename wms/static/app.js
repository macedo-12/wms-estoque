'use strict';

const MAT = ['CLASSIFICADO', 'CLEAN', 'LOTE FINAL', 'DESCARTE'];
const lc = s => s.toLowerCase();
const TYPES = [
  ...MAT.map(m => ({ id: 'E' + m, k: 'e', label: 'Entrada de ' + lc(m), sign: 1, mat: m })),
  ...MAT.map(m => ({ id: 'B' + m, k: 'b', label: 'Baixa de ' + lc(m), sign: -1, mat: m })),
  { id: 'A+', k: 'a', label: 'Ajuste de inventário (+)', sign: 1, mat: null },
  { id: 'A-', k: 'a', label: 'Ajuste de inventário (−)', sign: -1, mat: null }
];
const KINDS = [
  ['hibrido', 'Híbridos'],
  ['contrato', 'Contratos'],
  ['peneira', 'Peneiras'],
  ['motivo', 'Motivos do movimento']
];

let cad = { hibrido: [], contrato: [], peneira: [], motivo: [] };
let cadInactive = { hibrido: [], contrato: [], peneira: [], motivo: [] };
let movs = [];
let movsTotal = 0;
let movsOffset = 0;
let histCustom = false;
let SALDOS = [];
let me = null;
let cur = 'E' + MAT[0];
let pwMode = null; // { type: 'own', forced: bool } | { type: 'admin', uid: number, username: string }
let timer = null;
let q2Timer = null;
let q3Timer = null;

const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const fmt = n => (+n).toLocaleString('pt-BR', { maximumFractionDigits: 2 });

function say(t, cls) {
  const m = $('#msg');
  m.hidden = !t;
  m.textContent = t;
  m.className = 'msg ' + (cls || '');
}
function fail(e) {
  say(e && e.message ? e.message : 'Falha de conexão com o servidor.', 'err');
}
function saldos() { return SALDOS; }

function opts(sel, list, ph, extraVal) {
  // Não reconstrói a lista que o usuário está usando agora (a atualização a cada 8 s fechava o menu aberto)
  if (extraVal === undefined && sel === document.activeElement) return;
  const v = extraVal !== undefined ? extraVal : sel.value;
  const items = [...list];
  if (v && !items.includes(v)) items.push(v);
  sel.innerHTML = items.length
    ? items.map(x => `<option value="${esc(x)}">${esc(x)}</option>`).join('')
    : `<option value="">${esc(ph)}</option>`;
  if (items.includes(v)) sel.value = v;
}

function fillForm() {
  opts($('#hib'), cad.hibrido, 'Cadastre um híbrido');
  opts($('#pen'), cad.peneira, 'Cadastre uma peneira');
  opts($('#con'), cad.contrato, 'Cadastre um contrato');
  opts($('#mot'), cad.motivo, 'Cadastre um motivo');
  opts($('#mat'), MAT, '');
  const miss = KINDS.filter(([k]) => !cad[k].length).map(([, n]) => n.toLowerCase());
  $('#warn').innerHTML = miss.length
    ? `<div class="warn">Falta cadastrar: ${esc(miss.join(', '))}. <a data-go="cad">Abrir Cadastros</a></div>`
    : '';
  const T = TYPES.find(t => t.id === cur);
  const uniq = [...new Set(saldos().filter(s => s.qtd > 0 && (!T.mat || s.mat === T.mat)).map(s => s.lote))];
  $('#lotes').innerHTML = uniq.map(l => `<option value="${esc(l)}">`).join('');
}

function drawPick() {
  const row = (lbl, cls, ts) => `<span>${esc(lbl)}</span>` + ts.map(t =>
    `<button type="button" class="${cls}${t.mat ? '' : ' wide'}" data-t="${esc(t.id)}" aria-pressed="${t.id === cur}">${esc(t.mat ? t.mat.charAt(0) + lc(t.mat.slice(1)) : t.label.replace('Ajuste de inventário ', ''))}</button>`
  ).join('');
  $('#pick').innerHTML = row('Entrada', 'e', TYPES.slice(0, 4)) + row('Baixa', 'b', TYPES.slice(4, 8)) + row('Ajuste', 'a', TYPES.slice(8));
  $('#matw').hidden = !!TYPES.find(t => t.id === cur).mat;
}

function drawStock() {
  const q = $('#q1').value.trim().toLowerCase();
  const mt = $('#m1').value;
  const all = saldos().filter(s => s.qtd > 0);
  $('#tot').innerHTML = MAT.map(m => {
    const r = all.filter(s => s.mat === m);
    const u = x => fmt(r.filter(s => s.un === x).reduce((a, s) => a + s.qtd, 0));
    return `<div><small>${esc(m)}</small><b>${u('KG')} kg</b><small>${u('SC')} sc · ${r.length} posições</small></div>`;
  }).join('');
  const r = all
    .filter(s => (!mt || s.mat === mt) && (!q || [s.lote, s.hib, s.con, s.pen, s.setor, s.rua, s.emb].join(' ').toLowerCase().includes(q)))
    .sort((a, b) => a.mat.localeCompare(b.mat) || a.lote.localeCompare(b.lote) || a.setor.localeCompare(b.setor) || a.rua.localeCompare(b.rua));
  $('#eb').innerHTML = r.length
    ? r.map((s, idx) =>
      `<tr><td>${esc(s.mat)}</td><td><b>${esc(s.lote)}</b></td><td>${esc(s.hib)}</td><td>${esc(s.pen)}</td><td>${esc(s.con)}</td><td>${esc(s.emb)}</td><td class="n"><b>${fmt(s.qtd)}</b> ${esc(s.un)}</td><td class="n">${fmt(s.vol)}</td><td>${esc(s.setor)} / ${esc(s.rua)}</td><td><button type="button" class="chip" data-baixar="${idx}">Baixar</button></td></tr>`
    ).join('')
    : '<tr><td colspan="10" class="empty">Nenhum lote com saldo. Registre uma entrada na aba Movimentar.</td></tr>';
  $('#eb')._rows = r;
}

function drawHist() {
  $('#hb').innerHTML = movs.length
    ? movs.map(m =>
      `<tr><td>${esc(new Date(m.ts).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'short' }))}</td><td><span class="tg ${esc(m.k)}">${esc(m.tipo)}</span></td><td><b>${esc(m.lote)}</b></td><td>${esc(m.hib)}</td><td>${esc(m.pen)}</td><td>${esc(m.con)}</td><td class="n">${m.sign < 0 ? '−' : '+'}${fmt(m.qtd)} ${esc(m.un)}</td><td class="n">${fmt(m.vol)}</td><td>${esc(m.setor)} / ${esc(m.rua)}</td><td>${esc(m.mot)}</td><td>${esc(m.user)}</td></tr>`
    ).join('')
    : '<tr><td colspan="11" class="empty">Nenhum movimento encontrado.</td></tr>';
  $('#hst').textContent = `Exibindo ${movs.length} de ${movsTotal} movimentos`;
  $('#hmore').hidden = movs.length >= movsTotal;
}

function drawCad() {
  $('#cads').innerHTML = KINDS.map(([k, n]) => {
    const activeHtml = cad[k].length
      ? cad[k].map(x => `<span class="chip">${esc(x)}<button type="button" data-del="${esc(k)}" data-val="${esc(x)}" aria-label="Remover ${esc(x)}">×</button></span>`).join('')
      : '<span class="stat">Nenhum item cadastrado.</span>';
    const inact = (cadInactive[k] || []);
    const inactHtml = inact.length
      ? `<div class="inact-lbl admonly">Inativos (mantidos para histórico/estoque):</div><div class="chips admonly">${inact.map(x => `<span class="chip inact">${esc(x)}<button type="button" data-react="${esc(k)}" data-val="${esc(x)}" title="Reativar">↺</button></span>`).join('')}</div>`
      : '';
    return `<div class="card"><label for="n_${esc(k)}">${esc(n)}</label><div class="row add"><input id="n_${esc(k)}" data-k="${esc(k)}" placeholder="Novo item"><button type="button" data-add="${esc(k)}">Cadastrar</button></div><div class="chips">${activeHtml}</div>${inactHtml}</div>`;
  }).join('');
}

function drawAll() {
  fillForm();
  drawPick();
  drawStock();
  drawHist();
  const a = document.activeElement;
  if (!(a && a.dataset && a.dataset.k)) drawCad();
}

function sayCad(t, err) {
  const m = $('#cmsg');
  m.hidden = !t;
  m.textContent = t;
  m.className = 'msg ' + (err ? 'err' : 'ok');
}

function addCad(k, valOverride) {
  const i = $('#n_' + k);
  const v = (valOverride !== undefined ? valOverride : i.value).trim().toUpperCase();
  if (!v) return;
  api('/api/cad', { kind: k, item: v }).then(() => {
    sayCad(`Item "${v}" ativo no cadastro.`);
    return load();
  }).then(() => {
    drawCad();
    const n = $('#n_' + k);
    if (n && valOverride === undefined) n.focus();
  }).catch(e => sayCad(e.message, true));
}

// Remove pelo NOME do item, não pela posição na lista: se a lista mudasse entre a tela e o clique
// (outro admin cadastrando ao mesmo tempo), a posição apontaria para o item errado.
function delCad(k, item) {
  if (!item) return;
  api('/api/cad/del', { kind: k, item }).then(r => {
    sayCad(r.mode === 'deactivated'
      ? `"${item}" já possui movimentos e foi apenas desativado (mantido para baixas/histórico).`
      : `"${item}" removido.`);
    return load();
  }).catch(e => sayCad(e.message, true));
}

function applyStockToForm(s, switchToBaixa) {
  if (switchToBaixa) {
    cur = 'B' + s.mat;
    drawPick();
    fillForm();
    openTab('mov');
  }
  $('#lote').value = s.lote;
  $('#mat').value = s.mat;
  opts($('#hib'), cad.hibrido, 'Cadastre um híbrido', s.hib);
  opts($('#pen'), cad.peneira, 'Cadastre uma peneira', s.pen);
  opts($('#con'), cad.contrato, 'Cadastre um contrato', s.con);
  $('#emb').value = s.emb;
  $('#un').value = s.un;
  $('#setor').value = s.setor;
  $('#rua').value = s.rua;
  if (switchToBaixa) {
    say(`Selecionado: ${s.lote} (${s.setor}/${s.rua}, ${s.emb}) — disponível: ${fmt(s.qtd)} ${s.un} / ${fmt(s.vol)} vol.`);
    $('#qtd').focus();
  }
}

function openTab(n) {
  document.querySelectorAll('section').forEach(s => s.classList.toggle('on', s.id === n));
  document.querySelectorAll('nav button').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === n)));
  if (n === 'aud' && me && me.role === 'admin') loadAudit();
}

function loadHist(append) {
  const q = $('#q2').value.trim();
  const offset = append ? movsOffset : 0;
  histCustom = !!q || append;
  const params = new URLSearchParams({ limit: '100', offset: String(offset) });
  if (q) params.set('q', q);
  return api('/api/movs?' + params.toString()).then(r => {
    movs = append ? movs.concat(r.movs) : r.movs;
    movsTotal = r.total;
    movsOffset = movs.length;
    drawHist();
  }).catch(fail);
}

function loadAudit() {
  const q = $('#q3').value.trim();
  const params = new URLSearchParams({ limit: '200' });
  if (q) params.set('q', q);
  return api('/api/audit?' + params.toString()).then(r => {
    $('#ab').innerHTML = r.audit.length
      ? r.audit.map(a =>
        `<tr><td>${esc(new Date(a.ts).toLocaleString('pt-BR', { dateStyle: 'short', timeStyle: 'medium' }))}</td><td><b>${esc(a.user)}</b></td><td>${esc(a.action)}</td><td>${esc(a.detail)}</td></tr>`
      ).join('')
      : '<tr><td colspan="4" class="empty">Nenhum registro de auditoria.</td></tr>';
  }).catch(() => {});
}

function openPwModal(mode) {
  pwMode = mode;
  $('#pwmsg').hidden = true;
  $('#pwcur').value = '';
  $('#pwnew').value = '';
  $('#pwcnf').value = '';
  const isOwn = mode.type === 'own';
  $('#pwcurw').hidden = !isOwn;
  $('#pwcur').required = isOwn;
  $('#pwcan').hidden = isOwn && !!mode.forced;
  $('#pwt').textContent = isOwn
    ? (mode.forced ? 'Troca de senha obrigatória' : 'Alterar minha senha')
    : `Nova senha para ${mode.username}`;
  $('#pwdsc').hidden = !(isOwn && mode.forced);
  $('#pwdsc').textContent = 'Defina uma nova senha pessoal antes de usar o sistema.';
  $('#pwmodal').hidden = false;
  (isOwn ? $('#pwcur') : $('#pwnew')).focus();
}

function closePwModal() {
  if (pwMode && pwMode.type === 'own' && pwMode.forced) return;
  $('#pwmodal').hidden = true;
  pwMode = null;
}

$('#f').addEventListener('submit', e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const T = TYPES.find(t => t.id === cur);
  if (['hib', 'pen', 'con', 'mot'].some(k => !f[k])) {
    return say('Cadastre e selecione híbrido, peneira, contrato e motivo.', 'err');
  }
  const q = parseFloat(f.qtd);
  const vol = parseInt(f.vol, 10);
  if (!(q > 0) || !(vol >= 1)) {
    return say('Quantidade e volumes devem ser maiores que zero.', 'err');
  }
  const b = $('#go');
  b.disabled = true;
  api('/api/mov', {
    tid: cur, mat: T.mat || f.mat, lote: f.lote, hib: f.hib, pen: f.pen, con: f.con,
    emb: f.emb, qtd: q, un: f.un, vol, setor: f.setor, rua: f.rua, mot: f.mot
  }).then(r => {
    say(`Registrado: ${T.label}, lote ${r.lote}, ${fmt(q)} ${f.un}.`, 'ok');
    ['lote', 'qtd', 'vol'].forEach(i => $('#' + i).value = '');
    $('#lote').focus();
    histCustom = false;
    return load();
  }).catch(fail).finally(() => { b.disabled = false; });
});

$('#lote').addEventListener('change', () => {
  const T = TYPES.find(t => t.id === cur);
  if (T.sign > 0 && T.mat) return;
  const l = $('#lote').value.trim().toUpperCase();
  const mat = T.mat || $('#mat').value;
  const un = $('#un').value;
  const setor = $('#setor').value.trim().toUpperCase();
  const rua = $('#rua').value.trim().toUpperCase();
  const s = saldos().find(x => x.lote === l && x.mat === mat && x.un === un && x.setor === setor && x.rua === rua && x.qtd > 0)
    || saldos().find(x => x.lote === l && x.mat === mat && x.un === un && x.qtd > 0)
    || saldos().find(x => x.lote === l && x.mat === mat && x.qtd > 0);
  if (s) applyStockToForm(s, false);
});

$('#mat').addEventListener('change', fillForm);

document.addEventListener('click', e => {
  const t = e.target.closest('[data-t],[data-tab],[data-go],[data-add],[data-del],[data-react],[data-baixar],[data-pw],[data-pwown],[data-act],[data-role]');
  if (!t) return;
  const d = t.dataset;
  if (d.t) { cur = d.t; say(''); drawPick(); fillForm(); }
  else if (d.tab || d.go) openTab(d.tab || d.go);
  else if (d.add) addCad(d.add);
  else if (d.del) delCad(d.del, d.val);
  else if (d.react) addCad(d.react, d.val);
  else if (d.baixar !== undefined) {
    const s = ($('#eb')._rows || [])[+d.baixar];
    if (s) applyStockToForm(s, true);
  }
  else if (d.pwown) openPwModal({ type: 'own', forced: false });
  else if (d.pw) openPwModal({ type: 'admin', uid: +d.pw, username: d.un || '' });
  else if (d.act) {
    api('/api/users/update', { id: +d.act, active: +d.v })
      .then(() => { um('Status atualizado.'); return loadUsers(); })
      .catch(x => um(x.message, 1));
  }
  else if (d.role) {
    api('/api/users/update', { id: +d.role, role: d.next })
      .then(() => { um('Perfil atualizado.'); return loadUsers(); })
      .catch(x => um(x.message, 1));
  }
});

document.addEventListener('keydown', e => {
  if (e.key === 'Enter' && e.target.dataset && e.target.dataset.k) {
    e.preventDefault();
    addCad(e.target.dataset.k);
  } else if (e.key === 'Escape' && !$('#pwmodal').hidden) {
    closePwModal();
  }
});

$('#q1').addEventListener('input', drawStock);
$('#m1').addEventListener('change', drawStock);
$('#m1').innerHTML = '<option value="">Todos os materiais</option>' + MAT.map(m => `<option value="${esc(m)}">${esc(m)}</option>`).join('');

$('#q2').addEventListener('input', () => {
  clearTimeout(q2Timer);
  q2Timer = setTimeout(() => loadHist(false), 250);
});
$('#hmore').addEventListener('click', () => loadHist(true));

$('#q3').addEventListener('input', () => {
  clearTimeout(q3Timer);
  q3Timer = setTimeout(loadAudit, 250);
});
$('#audref').addEventListener('click', loadAudit);

$('#pwbtn').addEventListener('click', () => openPwModal({ type: 'own', forced: false }));
$('#pwcan').addEventListener('click', closePwModal);

$('#pwf').addEventListener('submit', e => {
  e.preventDefault();
  const np = $('#pwnew').value;
  const cf = $('#pwcnf').value;
  const showErr = msg => { $('#pwmsg').hidden = false; $('#pwmsg').textContent = msg; };
  if (np.length < 8 || np.length > 128) return showErr('A senha precisa ter entre 8 e 128 caracteres.');
  if (np !== cf) return showErr('As senhas não conferem.');
  $('#pwmsg').hidden = true;
  const btn = $('#pwsub');
  btn.disabled = true;

  if (pwMode.type === 'own') {
    api('/api/me/password', { current_password: $('#pwcur').value, new_password: np }).then(r => {
      me = r.user;
      pwMode = null;
      $('#pwmodal').hidden = true;
      say('Senha alterada com sucesso.', 'ok');
      return enter(me);
    }).catch(x => showErr(x.message)).finally(() => { btn.disabled = false; });
  } else {
    api('/api/users/update', { id: pwMode.uid, password: np }).then(() => {
      pwMode = null;
      $('#pwmodal').hidden = true;
      um('Senha alterada (troca obrigatória no próximo acesso).');
      return loadUsers();
    }).catch(x => showErr(x.message)).finally(() => { btn.disabled = false; });
  }
});

const api = (u, o) => fetch(u, {
  method: o ? 'POST' : 'GET',
  headers: o ? { 'Content-Type': 'application/json' } : {},
  body: o ? JSON.stringify(o) : undefined,
  credentials: 'same-origin'
}).then(async r => {
  const j = await r.json().catch(() => ({}));
  if (r.status === 401 && u !== '/api/login' && u !== '/api/me/password') showLogin();
  if (!r.ok) throw Object.assign(new Error(j.error || 'Erro no servidor.'), { status: r.status });
  return j;
});

function showLogin() {
  me = null;
  document.body.classList.remove('adm');
  $('#app').hidden = true;
  $('#pwmodal').hidden = true;
  $('#login').hidden = false;
  clearInterval(timer);
}

function enter(u) {
  me = u;
  document.body.classList.toggle('adm', u.role === 'admin');
  $('#login').hidden = true;
  $('#app').hidden = false;
  $('#st').textContent = `${u.name} (${u.role})`;
  clearInterval(timer);
  if (u.must_change_pw) {
    openPwModal({ type: 'own', forced: true });
    return Promise.resolve();
  }
  timer = setInterval(() => load().catch(() => {}), 8000);
  return load();
}

function load() {
  return api('/api/state').then(s => {
    cad = Object.assign({ hibrido: [], contrato: [], peneira: [], motivo: [] }, s.cad);
    cadInactive = Object.assign({ hibrido: [], contrato: [], peneira: [], motivo: [] }, s.cad_inactive || {});
    SALDOS = s.saldos;
    if (!histCustom) {
      movs = s.movs;
      movsTotal = s.movs_total;
      movsOffset = movs.length;
    }
    drawAll();
    if (me && me.role === 'admin') loadUsers();
  });
}

function loadUsers() {
  return api('/api/users').then(r => {
    $('#ub').innerHTML = r.users.map(u => {
      const nextRole = u.role === 'admin' ? 'operador' : 'admin';
      const stTxt = u.active ? (u.must_change_pw ? 'Ativo (trocar senha)' : 'Ativo') : 'Inativo';
      // Na própria linha: troca de senha pelo fluxo "Minha senha" (pede a senha atual e mantém a sessão);
      // mudar o próprio perfil ou desativar-se o servidor recusa, então os botões nem aparecem.
      const acts = me && u.id === me.id
        ? '<button type="button" class="chip" data-pwown="1">Minha senha</button> <span class="stat">(você)</span>'
        : `<button type="button" class="chip" data-pw="${u.id}" data-un="${esc(u.username)}">Nova senha</button> <button type="button" class="chip" data-role="${u.id}" data-next="${esc(nextRole)}">Tornar ${esc(nextRole)}</button> <button type="button" class="chip" data-act="${u.id}" data-v="${u.active ? 0 : 1}">${u.active ? 'Desativar' : 'Reativar'}</button>`;
      return `<tr><td><b>${esc(u.username)}</b></td><td>${esc(u.name)}</td><td>${esc(u.role)}</td><td>${esc(stTxt)}</td><td>${acts}</td></tr>`;
    }).join('');
  }).catch(() => {});
}

function um(t, err) {
  const m = $('#um');
  m.hidden = !t;
  m.textContent = t;
  m.className = 'msg ' + (err ? 'err' : 'ok');
}

$('#nb').addEventListener('click', () => {
  api('/api/users', {
    username: $('#nu').value,
    name: $('#nn').value,
    role: $('#nr').value,
    password: $('#np').value
  }).then(() => {
    ['nu', 'nn', 'np'].forEach(i => $('#' + i).value = '');
    um('Usuário criado (troca de senha obrigatória no 1º acesso).');
    return loadUsers();
  }).catch(x => um(x.message, 1));
});

$('#lf').addEventListener('submit', e => {
  e.preventDefault();
  api('/api/login', { username: $('#lu').value, password: $('#lp').value }).then(r => {
    $('#lp').value = '';
    $('#lm').hidden = true;
    return enter(r.user);
  }).catch(x => {
    $('#lm').hidden = false;
    $('#lm').textContent = x.message;
  });
});

$('#lo').addEventListener('click', () => {
  api('/api/logout', {}).catch(() => {}).finally(showLogin);
});

api('/api/me').then(r => enter(r.user)).catch(showLogin);

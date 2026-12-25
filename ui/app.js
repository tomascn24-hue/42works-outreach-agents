'use strict';

const root = document.querySelector('#root');
const modal = document.querySelector('#modal');
const toast = document.querySelector('#toast');
const sample = document.querySelector('#sample');
const campaign = document.documentElement.dataset.mode === 'campaign';
const pages = ['Drafts', 'Replies', 'Proposals', 'Exceptions', 'Metrics', 'Activity'];
const headings = ['Review queue', 'Held replies', 'Learning proposals', 'Delivery exceptions', 'Campaign metrics', 'Review activity'];
const logo = `<strong class="logo"><svg viewBox="0 0 32 32" width="32" height="32" aria-hidden="true">
  <path fill="#a4f6dc" d="M1 15 31 2 20 30l-6-10L26 7 11 18z"/>
  <path fill="#56c6aa" d="m11 18 15-11-12 13-3 7z"/></svg>42works</strong>`;
const paths = {
  menu: 'M3 6h18M3 12h18M3 18h18',
  reset: 'M3 4v6h6M3.3 10a9 9 0 1 1 1 8',
  logout: 'M10 4H4v16h6M9 12h12m-5-5 5 5-5 5',
  pause: 'M8 5h2v14H8zM15 5h2v14h-2z',
  resume: 'M6 4v16l13-8z',
  inbox: 'M3 13 6 4h12l3 9v7H3zM3 13h5l2 3h4l2-3h5',
  mail: 'M3 5h18v14H3zM3 6l9 7 9-7',
  preview: 'M2 12Q12 -3 22 12Q12 27 2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  website: 'M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0M3 12h18M12 3q-8 9 0 18M12 3q8 9 0 18',
  claim: 'M12 2 4 5v6q0 7 8 11 8-4 8-11V5zM8 11l3 3 5-5',
  arrow: 'M7 17 17 7M7 7h10v10',
  next: 'm9 6 6 6-6 6',
  down: 'm6 9 6 6 6-6',
  warning: 'M12 3 2 20h20zM12 9v4m0 3v.4',
  reject: 'm6 6 12 12M6 18 18 6',
  edit: 'M4 16 16 4q2-2 4 0t0 4L8 20l-5 1zM14 6l4 4',
  approve: 'm4 12 5 5L20 6',
  source: 'M3 6q4-2 9 1 5-3 9-1v13q-4-2-9 1-5-3-9-1zM12 7v13'
};

function icon(name) {
  return `<svg class="icon" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor"
    stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${paths[name]}"/></svg>`;
}

function companyMark(company) {
  const marks = {
    Polarway: '<path fill="#2458ab" d="M2 24 13 6l4 7-7 11z"/><path fill="#538bdf" d="m13 24 8-13 9 13z"/>',
    Northstar: '<path fill="#ac5409" d="m16 1 3 10 8-6-6 9 10 2-10 3 6 8-9-6-2 10-3-10-8 6 6-9-10-2 10-3-6-8 9 6z"/>',
    Atlas: '<g fill="none" stroke="#674ab2" stroke-width="2.3" transform="rotate(32 16 16)"><circle cx="16" cy="16" r="12"/><ellipse cx="16" cy="16" rx="5.5" ry="12"/><path d="M4 16h24"/></g>',
    Seaport: '<path fill="none" stroke="#087666" stroke-width="3.3" stroke-linecap="round" d="M4 11q6-6 12-2t12-2M4 18q6-6 12-2t12-2M4 25q6-6 12-2t12-2"/>'
  };
  const mark = Object.hasOwn(marks, company) ? marks[company] : '';
  return `<span class="mark" data-company="${esc(company)}" aria-hidden="true">${mark ?
    `<svg viewBox="0 0 32 32" width="24" height="24">${mark}</svg>` : esc(company?.[0])}</span>`;
}
const selected = new Set();
let state, current, page = 0, busy = false, timer;

function esc(text) {
  return String(text ?? '').replace(/[&<>"']/g, ch => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  })[ch]);
}

function words(s) {
  return esc(s).replaceAll('_', ' ').replace(/^./, c => c.toUpperCase());
}

function date(ts) {
  return new Date(ts).toLocaleString('en-GB', {dateStyle: 'medium', timeStyle: 'short'});
}

function button(op, label, cls = '', id = 0) {
  const symbol = Object.hasOwn(paths, op) ? icon(op) : '';
  return `<button type="button" class="${cls}" data-op="${op}" data-id="${Number(id)}">${symbol}${label}</button>`;
}

function notify(message) {
  clearTimeout(timer);
  toast.textContent = message;
  toast.hidden = false;
  timer = setTimeout(() => { toast.hidden = true; }, 4000);
}

function show(title, content, form = '') {
  modal.innerHTML = `<div class="row"><h2 id="modal-title">${esc(title)}</h2>
    ${button('close', 'Close', 'link')}</div>
    ${form ? `<form id="${form}">${content}<p role="alert"></p></form>` : content}`;
  modal.showModal();
  modal.querySelector('textarea,select')?.focus();
}

function login() {
  state = null;
  modal.close();
  root.innerHTML = `<section class="login"><header>${logo}</header><form id="login">
    <h1>Reviewer sign in</h1><p>${campaign ? 'This is the real campaign. Your name is recorded with every decision.' : 'This session uses sample data. No email will be sent.'}</p>
    <label>Your name<input name="name" required maxlength="48" autocomplete="username"></label>
    <label>Access code from the terminal<input name="key" type="password" required autocomplete="off"></label>
    <p role="alert"></p><button class="primary">Sign in</button></form></section>`;
}

function sourceLink(draft, key) {
  const src = draft.sources[key];
  if (!src) return '<strong>Missing source</strong>';
  const label = src.source_url === 'client-approved claims' ? 'Approved claim' : 'Company website';
  let url;
  try { url = new URL(src.source_url); } catch { /* Internal claim */ }
  const external = url && ['http:', 'https:'].includes(url.protocol) && !url.hostname.endsWith('.test');
  const symbol = icon(src.source_url === 'client-approved claims' ? 'claim' : 'website');
  const link = external
    ? `<a href="${esc(url.href)}" target="_blank" rel="noopener noreferrer">${symbol}${label}${icon('arrow')}</a>`
    : `<button data-op="source" data-key="${esc(key)}" class="link">${symbol}${label}${icon('next')}</button>`;
  return `<div class="citation">${link}<div>${esc(src.text)}</div></div>`;
}

function queue() {
  const drafts = state.drafts;
  if (!drafts.length) return empty('All drafts reviewed.');
  const d = drafts.find(item => item.id === current) || drafts[0];
  current = d.id;
  const list = drafts.map(item => `<div class="contact ${item.id === current ? 'active' : ''}">
    <button class="open" data-op="open" data-id="${item.id}" aria-current="${item.id === current}">
      ${companyMark(item.company)}
      <span class="contact-copy"><b>${esc(item.company)}</b><span title="${esc(item.to)}">${esc(item.to)}</span></span>
    </button>
    <input type="checkbox" aria-label="Select ${esc(item.company)}" data-select="${item.id}" ${selected.has(item.id) ? 'checked' : ''}>
  </div>`).join('');
  const lines = d.sentences.map(s => `<div class="sentence"><div>${esc(s.text)}</div>
    <div>${s.cites.map(key => sourceLink(d, key)).join('') || '<span class="note">No citation required</span>'}</div></div>`).join('');
  const removed = d.dropped.map(s => `<p>“${esc(s.text)}”<br><b>${words(s.reason).replace(/[\[\]']/g, '')}</b></p>`).join('');
  return `<div class="workspace"><aside>
    <button class="switcher" data-op="switch" aria-controls="pending" aria-expanded="false">
      ${companyMark(d.company)}<b>${esc(d.company)}</b><span>${drafts.length} pending</span>${icon('down')}
    </button>
    <div id="pending">
      <div class="row"><h2>${icon('inbox')} Pending <span class="count">${drafts.length}</span></h2>
        ${button('all', selected.size === drafts.length ? 'Clear' : 'Select all', 'link')}</div>
      ${list}<div id="batch"></div>
    </div></aside>
    <article>
      <div class="row subject"><div><div class="meta"><span>${d.touch ? 'Follow-up ' + Number(d.touch) : 'First email'}</span>Variant ${esc(d.variant)}</div>
      <h2>${esc(d.subject)}</h2><div class="to">To &nbsp; ${esc(d.to)}</div></div>
      ${button('preview', 'Full email')}</div>
      <div class="sentence labels"><b>${icon('mail')} Message</b><b>${icon('source')} Sources</b></div>
      <div class="greeting">${esc(d.body.split('\n\n')[0])}</div>
      ${lines}
      ${removed ? `<details><summary>${icon('warning')} ${d.dropped.length} ${d.dropped.length === 1 ? 'sentence' : 'sentences'} removed before review ${icon('down')}</summary>${removed}</details>` : ''}
      <footer>${button('reject', 'Reject', 'danger', current)}${button('edit', 'Edit &amp; approve', '', current)}${button('approve', 'Approve draft', 'primary', current)}</footer>
    </article></div>`;
}

function batchControl() {
  const bar = document.querySelector('#batch');
  if (!bar) return;
  bar.innerHTML = selected.size > 1 ? button('batch', `Approve selected (${selected.size})`, 'primary') :
    '<p>Tick two or more drafts to approve them together.</p>';
}

function empty(label) {
  return `<article class="empty">${label}</article>`;
}

function replies() {
  return state.replies.map(r => `<article>
    <div class="overline">${words(r.intent)} · ${date(r.received_at)}</div>
    <h2>${esc(r.from_email)}</h2><p class="plain">${esc(r.body)}</p>
    ${button('reply', 'Record decision', 'primary', r.id)}</article>`).join('') || empty('No replies waiting for a decision.');
}

function describe(data) {
  return Object.entries(data).map(([k,v]) => `<b>${words(k)}</b> ${esc(typeof v === 'object' ? JSON.stringify(v) : v)}`).join('<br>');
}

function proposals() {
  return state.proposals.map(p => {
    const change = JSON.parse(p.change);
    return `<article><div class="overline">${words(p.kind)} · ${date(p.created_at)}</div>
      <h2>${change.text ? esc(change.text) : words(change.op)}</h2>
      ${!change.text ? describe(change) : ''}<p>${esc(p.rationale)}</p>
      <p>${describe(JSON.parse(p.evidence))}</p>
      <footer>${button('decline', 'Decline', '', p.id)}${button('accept', 'Approve change', 'primary', p.id)}</footer></article>`;
  }).join('') || empty('No proposals waiting for approval.');
}

function exceptions() {
  const leads = state.leads.map(l => `<article><div class="overline">Needs attention</div>
    <h2>${esc(l.company)}</h2><p>${esc(l.email)}</p>${button('retry', 'Return to queue', '', l.id)}</article>`);
  const sends = state.stuck.map(s => `<article><div class="overline">Unconfirmed send · ${date(s.sent_at)}</div>
    <h2>${esc(s.subject)}</h2><p>From ${esc(s.inbox)}<br>To ${esc(s.email)}</p>${button('resolve', 'Check delivery', '', s.id)}</article>`);
  return [...leads,...sends].join('') || empty('No exceptions to check.');
}

function metrics() {
  const m = state.metrics;
  const rate = value => value == null ? '—' : (100 * value).toFixed(1) + '%';
  const values = ['sent','delivered','opened','bounced','replies','positive_replies','meetings','opt_outs','open_rate','response_rate','pending_review','pending_replies'];
  return `<article><dl>${values.map(k => `<div><dt>${words(k)}</dt><dd>${k.endsWith('_rate') ? rate(m[k]) : esc(m[k])}</dd></div>`).join('')}</dl>
    <p>Open rate target ${m.open_target_met ? 'met' : 'not met'} · Response rate target ${m.response_target_met ? 'met' : 'not met'}</p>
    <p>${m.test_sends} test sends · ${m.blocked_attempts} blocked attempts · ${m.sentences_dropped} removed sentences · ${m.breaches.length} breaches</p>
    ${m.breaches.map(b => `<p>${esc(b)}</p>`).join('')}
    ${sample ? '' : `<b>Audit trail ${m.audit_chain_intact ? 'verified' : 'could not be verified'}</b>`}</article>`;
}

function activity() {
  return `<article><h2>Latest actions</h2>${state.audit.map(e => {
    const info = JSON.parse(e.details || '{}');
    const note = info.feedback || info.new_text || info.reason || info.resolution || '';
    return `<div class="event"><span>${date(e.ts)}</span><b>${esc(e.actor)}</b>
      <div>${words(e.action)} · ${words(e.entity)} ${esc(e.entity_id)}${note ? '<br>' + esc(note) : ''}</div></div>`;
  }).join('')}</article>`;
}

function render() {
  const tabs = pages.map((label,i) => `<button data-op="page" data-id="${i}" aria-current="${i === page}">${label}</button>`).join('');
  const content = [queue, replies, proposals, exceptions, metrics, activity][page]();
  root.innerHTML = `<header><div class="wrap row">${logo}<nav id="sections" aria-label="Review">${tabs}</nav>
    <div class="account"><span>${esc(state.user)}</span>${sample ? button('reset','Reset demo') : button('logout','Sign out')}</div>
    <button class="menu" data-op="menu" aria-controls="sections" aria-expanded="false">${icon('menu')} Menu</button>
    </div></header>
    <div class="heading">
      <div class="wrap row">
        <div class="title-group">
          <h1>${headings[page]}</h1>
          <span>${state.paused ? 'Sending paused' : campaign ? 'Campaign' : 'Simulation'} · ${!campaign ? 'No real emails' : state.paused ? 'Nothing leaves until it is resumed' : 'Approved emails leave on the next run'}</span>
        </div>
        ${state.paused ? button('resume','Resume sending') : button('pause','Pause sending','danger')}
      </div>
    </div>
    <div class="wrap">${page === 4 && state.metrics.simulated ? '<p class="notice">These figures come from a simulation. They do not measure a live campaign.</p>' : ''}${content}</div>`;
  batchControl();
}

async function request(payload) {
  if (sample) return simulate(payload);
  const response = await fetch('/api', {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(payload)
  });
  const result = await response.json();
  if (response.status === 401 && payload.op !== 'login') {
    login();
    if (payload.op === 'state') return null;
  }
  if (!response.ok) throw new Error(result.error || 'Could not save your decision.');
  return result;
}

const messages = {
  approve:'Draft approved.', edit:'Changes approved.', reject:'Draft rejected.', batch:'Selected drafts approved.',
  reply:'Reply decision recorded.', accept:'Change approved.', decline:'Change declined.', retry:'Lead requeued.',
  resolve:'Delivery status updated.', pause:'Sending paused.', resume:campaign ? 'Sending resumed.' : 'Sending resumed in simulation.', reset:'Demo reset.'
};

async function apply(op, data = {}) {
  if (busy) return;
  busy = true;
  try {
    let next = await request({op,...data});
    if (op === 'login') next = await request({op:'state'});
    if (op === 'logout') {
      login();
      page = 0;
      selected.clear();
      return;
    }
    if (!next) return;
    state = next;
    modal.close();
    if (op === 'reset') { page = 0; current = null; }
    selected.clear();
    render();
    if (messages[op]) notify(messages[op]);
  } catch (error) {
    if (!state || op === 'login') {
      if (!document.querySelector('#login')) login();
      document.querySelector('#login [role=alert]').textContent = error.message;
    } else {
      modal.close();
      notify(error.message);
      selected.clear();
      try {
        const latest = await request({op:'state'});
        if (latest) { state = latest; render(); }
      } catch { notify('Connection lost. Restart the local server and reload.'); }
    }
  } finally { busy = false; }
}

function decision(op, id, title, description, label, input = '') {
  show(title, `<p>${esc(description)}</p>${input}<input type="hidden" name="id" value="${id}">
    <button class="${op === 'reject' ? 'danger' : 'primary'}">${label}</button>`, op);
}

document.addEventListener('change', event => {
  const box = event.target;
  if (!box.hasAttribute('data-select')) return;
  const id = Number(box.dataset.select);
  if (box.checked) selected.add(id);
  else selected.delete(id);
  batchControl();
  document.querySelector('[data-op=all]').textContent = selected.size === state.drafts.length ? 'Clear' : 'Select all';
});

document.addEventListener('submit', event => {
  event.preventDefault();
  // Not event.target.id: the hidden field named "id" would be returned instead.
  const op = event.target.getAttribute('id');
  const data = Object.fromEntries(new FormData(event.target));
  if (data.value != null && !data.value.trim()) {
    event.target.querySelector('[role=alert]').textContent = 'Enter text before continuing.';
    return;
  }
  if (op === 'batch') data.ids = [...selected];
  apply(op, data);
});

document.addEventListener('click', event => {
  const target = event.target.closest('[data-op]');
  if (!target || busy) return;
  const {op, key} = target.dataset;
  const id = Number(target.dataset.id);
  const draft = state.drafts.find(d => d.id === current);
  switch (op) {
    case 'menu':
    case 'switch': {
      const expanded = target.getAttribute('aria-expanded') === 'true';
      target.setAttribute('aria-expanded', String(!expanded));
      document.getElementById(target.getAttribute('aria-controls')).classList.toggle('expanded', !expanded);
      break;
    }
    case 'page': page = id; render(); break;
    case 'open': current = id; render(); break;
    case 'close': modal.close(); break;
    case 'all':
      if (selected.size === state.drafts.length) selected.clear();
      else state.drafts.forEach(d => selected.add(d.id));
      document.querySelectorAll('[data-select]').forEach(box => { box.checked = selected.has(Number(box.dataset.select)); });
      target.textContent = selected.size ? 'Clear' : 'Select all';
      batchControl();
      break;
    case 'source': {
      const src = draft.sources[key];
      show('Source ' + key, `<p>${esc(src.text)}</p><p>${esc(src.source_url)}${src.fetched_at ? ' · ' + date(src.fetched_at) : ''}</p>`);
      break;
    }
    case 'preview': show(draft.subject, `<p>To ${esc(draft.to)}</p><p class="plain">${esc(draft.body)}</p>`); break;
    case 'edit':
      decision(op,id,'Edit draft','The greeting, booking link, signature and footer stay in place.','Save and approve',
        `<label>Main paragraph<textarea name="value" required maxlength="2000">${esc(draft.body.split('\n\n')[1])}</textarea></label>`);
      break;
    case 'reject':
      decision(op,id,'Reject draft','Your feedback will be recorded for the next draft.','Reject draft',
        '<label>Reason<textarea name="value" required maxlength="1000"></textarea></label>');
      break;
    case 'batch':
      decision(op,0,'Approve selected drafts?',state.drafts.filter(d => selected.has(d.id)).map(d => d.company).join(', '),'Approve selected');
      break;
    case 'reply':
      decision(op,id,'Record decision','Check the sender’s request before continuing.','Save decision',
        '<label>Outcome<select name="value" required><option value="">Choose an outcome</option><option value="opt_out">Opt out</option><option value="continue">Continue sequence</option><option value="interested">Interested</option><option value="meeting_booked">Meeting booked</option></select></label>');
      break;
    case 'resolve':
      decision(op,id,'Check delivery','Only requeue the message if it was never sent.','Save status',
        '<label>Delivery status<select name="value" required><option value="">Choose a status</option><option value="sent">Confirmed sent</option><option value="not_sent">Not sent</option></select></label>');
      break;
    case 'pause': apply(op,{id:state.version,value:'Emergency stop by reviewer'}); break;
    case 'resume': decision(op,state.version,'Resume sending?','This will lift the emergency stop.','Resume sending','<label>Reason<input name="value" required maxlength="250"></label>'); break;
    case 'reset': decision(op,0,'Reset demo?','This clears all your local decisions.','Reset demo'); break;
    default: apply(op,{id});
  }
});

if (sample || location.protocol !== 'file:') apply('state');

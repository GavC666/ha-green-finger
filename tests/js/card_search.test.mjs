import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { JSDOM } from 'jsdom';

const SRC = readFileSync(
  new URL('../../custom_components/green_finger/frontend/green-finger-card.js', import.meta.url), 'utf8');

function setup() {
  const win = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/' }).window;
  win.eval(SRC);
  const calls = [];
  const hass = {
    states: {}, areas: {}, entities: {}, devices: {}, callService: async () => {},
    callWS: async (msg) => {
      calls.push(msg);
      if (msg.service === 'get_species') {
        return {
          response: {
            species: { pid: 'tagetes patula' },
            suggestion: { name: 'French marigold', common_names: [], picture: 'https://img.test/t.jpg' },
          },
        };
      }
      return { response: { results: [], note: null } };
    },
  };
  const el = win.document.createElement('green-finger-card');
  win.document.body.appendChild(el);
  el.setConfig({});
  el.hass = hass;
  const click = (n) => n.dispatchEvent(new win.MouseEvent('click', { bubbles: true, composed: true }));
  return { win, el, calls, click, root: el.shadowRoot };
}

const tick = () => new Promise((r) => setTimeout(r, 0));
const RESULTS = [
  { pid: 'tagetes patula', display: 'Tagetes patula', alias: 'tagetes patula', via: 'Tagetes', common_names: [] },
  { pid: 'tagetes erecta', display: 'Tagetes erecta', alias: 'tagetes erecta', via: 'Tagetes', common_names: [] },
];

test('the result list collapses into one row after a species is chosen, and can be reopened', async () => {
  const { el, click, root } = setup();
  el._openForm('add');
  el._d.results = RESULTS; el._d.listOpen = true;
  el._renderForm();
  assert.equal(root.querySelectorAll('.res').length, 2);
  click(root.querySelectorAll('.res')[0]);
  await tick();
  assert.equal(root.querySelectorAll('.res').length, 0);
  assert.match(root.querySelector('.picked').textContent, /Tagetes patula/);
  click(root.querySelector('.picked'));
  assert.equal(root.querySelectorAll('.res').length, 2);
});

test('a spinner shows while searching and while loading the species', () => {
  const { el, root } = setup();
  el._openForm('add');
  el._d.searching = true; el._renderForm();
  assert.ok(root.querySelector('.loader'), 'no spinner while searching');
  el._d.searching = false; el._d.picking = true; el._renderForm();
  assert.ok(root.querySelector('.loader'), 'no spinner while loading the species');
  el._d.picking = false; el._renderForm();
  assert.equal(root.querySelector('.loader'), null);
});

test('the fill button is named after OpenPlantbook', () => {
  const { el, root } = setup();
  el._openForm('add');
  assert.match(root.querySelector('[data-a=fill]').textContent, /Fill from OpenPlantbook data/);
});

test('the common-name note and the via label are shown', () => {
  const { el, root } = setup();
  el._openForm('add');
  el._d.results = RESULTS; el._d.listOpen = true;
  el._d.note = '"marigold" is a common name, so these are species of Tagetes.';
  el._renderForm();
  assert.match(root.textContent, /common name/);
  assert.match(root.querySelector('.res').textContent, /via Tagetes/);
});

test('Take photo falls back to the device picker without a secure context', () => {
  const { el, click, root } = setup();
  el._openForm('add');
  let opened = false;
  root.getElementById('file-cam').click = () => { opened = true; };
  click(root.querySelector('[data-a=cam]'));
  assert.equal(opened, true);
});

test('Take photo opens the in-page camera when the browser allows it', async () => {
  const { win, el, click, root } = setup();
  Object.defineProperty(win, 'isSecureContext', { value: true });
  let stopped = false;
  Object.defineProperty(win.navigator, 'mediaDevices', {
    value: { getUserMedia: async () => ({ getTracks: () => [{ stop() { stopped = true; } }] }) },
  });
  el._openForm('add');
  click(root.querySelector('[data-a=cam]'));
  await tick();
  assert.ok(root.getElementById('cam'), 'camera preview missing');
  assert.ok(root.querySelector('[data-a=snap]'));
  click(root.querySelector('[data-a=camstop]'));
  assert.equal(root.getElementById('cam'), null);
  assert.equal(stopped, true);
});

test('search results show the picture over a plant icon; no picture or a failed one leaves the icon', () => {
  const { el, root } = setup();
  el._openForm('add');
  el._d.results = [
    { pid: 'monstera deliciosa', display: 'Monstera deliciosa', image_url: 'https://opb-img.plantbook.io/monstera%20deliciosa.jpg', common_names: [] },
    { pid: 'x y', display: 'X y', image_url: null, common_names: [] },
  ];
  el._d.listOpen = true;
  el._renderForm();
  const rows = root.querySelectorAll('.res');
  assert.equal(rows.length, 2);
  const img = rows[0].querySelector('.rimg img');
  assert.equal(img.getAttribute('src'), 'https://opb-img.plantbook.io/monstera%20deliciosa.jpg');
  assert.equal(img.getAttribute('onerror'), 'this.remove()');
  assert.ok(rows[0].querySelector('.rimg ha-icon'));
  assert.equal(rows[1].querySelector('.rimg img'), null);
  assert.ok(rows[1].querySelector('.rimg ha-icon'));
  assert.equal(root.querySelectorAll('.res > img').length, 0, 'no bare empty <img> boxes');
});


const row = (i) => ({ pid: 'phalaenopsis ' + i, display: 'Phalaenopsis ' + i, image_url: null, common_names: [] });
const rows = (from, n) => Array.from({ length: n }, (_, k) => row(from + k));

function pager(el, total, calls) {
  // answers search_species like the integration: 12 per page from `offset`
  el._hass.callWS = async (msg) => {
    calls.push(msg);
    const off = (msg.service_data && msg.service_data.offset) || 0;
    const page = rows(off, Math.max(0, Math.min(12, total - off)));
    return { response: { results: page, note: null, offset: off, total, more: off + page.length < total, capped: false } };
  };
}

async function searchFor(el, root, text) {
  root.getElementById('q').value = text;
  await el._search();
}

test('Show more appears when there are more matches and adds the next page', async () => {
  const { el, click, root } = setup();
  const calls = [];
  el._openForm('add');
  pager(el, 30, calls);
  await searchFor(el, root, 'phalaenopsis');
  assert.equal(root.querySelectorAll('.res').length, 12);
  const btn = root.querySelector('[data-a=more]');
  assert.ok(btn, 'no Show more button');
  assert.match(btn.textContent, /Show more \(18 more\)/);
  click(btn);
  await tick(); await tick();
  assert.equal(root.querySelectorAll('.res').length, 24);
  assert.equal(calls[1].service_data.offset, 12);
  assert.equal(calls[1].service_data.query, 'phalaenopsis');
  click(root.querySelector('[data-a=more]'));
  await tick(); await tick();
  assert.equal(root.querySelectorAll('.res').length, 30);
  assert.equal(root.querySelector('[data-a=more]'), null, 'button should go when everything is listed');
  const pids = [...root.querySelectorAll('.res')].map((n) => n.dataset.pid);
  assert.equal(new Set(pids).size, 30, 'no duplicates');
});

test('no Show more button when all matches fit on one page', async () => {
  const { el, root } = setup();
  el._openForm('add');
  pager(el, 5, []);
  await searchFor(el, root, 'monstera');
  assert.equal(root.querySelectorAll('.res').length, 5);
  assert.equal(root.querySelector('[data-a=more]'), null);
});

test('a spinner shows while more results load, and a capped list says to type more', () => {
  const { el, root } = setup();
  el._openForm('add');
  Object.assign(el._d, { results: rows(0, 12), listOpen: true, more: true, total: 40, loadingMore: true });
  el._renderForm();
  assert.equal(root.querySelector('[data-a=more]'), null);
  assert.match(root.textContent, /Loading more results/);
  Object.assign(el._d, { results: rows(0, 300), more: false, total: 300, capped: true, loadingMore: false });
  el._renderForm();
  assert.match(root.textContent, /Only the first 300 matches are listed/);
});

test('the answer to an old Show more is ignored after a new search', async () => {
  const { el, root } = setup();
  el._openForm('add');
  pager(el, 30, []);
  await searchFor(el, root, 'phalaenopsis');
  let release;
  el._hass.callWS = () => new Promise((r) => { release = r; });
  const pending = el._more();
  pager(el, 3, []);
  await searchFor(el, root, 'ficus');
  release({ response: { results: rows(100, 12), total: 30, more: true } });
  await pending;
  assert.equal(root.querySelectorAll('.res').length, 3);
  assert.equal(el._d.loadingMore, false);
});

test('search also works in the edit form (which has no search counter yet)', async () => {
  const { el, root } = setup();
  el._openForm('add');
  delete el._d.seq;
  pager(el, 20, []);
  await searchFor(el, root, 'phalaenopsis');
  assert.equal(root.querySelectorAll('.res').length, 12);
  assert.ok(root.querySelector('[data-a=more]'));
});

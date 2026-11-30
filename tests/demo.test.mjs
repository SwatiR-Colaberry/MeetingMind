// The demo (demo/), driven the way a stranger would click it: every nav screen, one row on
// every list, the waiting decision, then Reset. Runs the real engine (demo/index.html) against
// the real spec (demo/demo-spec.json) with a minimal DOM. Run with: node --test
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ENGINE_HTML = await readFile(path.join(ROOT, 'demo/index.html'), 'utf8');
const SPEC_TEXT = await readFile(path.join(ROOT, 'demo/demo-spec.json'), 'utf8');
const PLAN = JSON.parse(await readFile(path.join(ROOT, '.colaberry/plan.json'), 'utf8'));
const MANIFEST = JSON.parse(await readFile(path.join(ROOT, '.colaberry/manifest.json'), 'utf8'));
const ENGINE = [...ENGINE_HTML.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]).join('\n');

// Boot the engine on a spec. Returns helpers to navigate, click and read the page.
function boot(specText = SPEC_TEXT) {
  let html = '';
  const handlers = {};
  const toast = { textContent: '' };
  const el = { innerHTML: '' };
  const ctx = {
    console,
    setTimeout: () => 0,
    clearTimeout: () => {},
    location: { hash: '' },
    fetch: () => Promise.reject(new Error('the demo must not fetch when the spec is inline')),
    document: {
      getElementById: (id) => {
        if (id === 'demo-spec') return { textContent: specText };
        if (id === 'app') return { set innerHTML(v) { html = v; }, get innerHTML() { return html; } };
        if (id === 'toast') return toast;
        return el;
      },
      addEventListener: (e, f) => { handlers[e] = f; },
      documentElement: { style: { setProperty: () => {} } },
      title: '',
    },
  };
  ctx.window = { addEventListener: (e, f) => { handlers['w' + e] = f; }, scrollTo: () => {} };
  vm.runInNewContext(ENGINE, ctx);
  const go = (hash) => { ctx.location.hash = '#' + hash; handlers.whashchange(); };
  const click = (button) => handlers.click({ target: { closest: () => button } });
  const text = () => html.replace(/<[^>]+>/g, ' ').replace(/&[a-z]+;/g, ' ').replace(/\s+/g, ' ');
  return { go, click, text, html: () => html, toast, ctx };
}

const spec = JSON.parse(SPEC_TEXT);
const navScreens = spec.nav.flatMap((g) => g.items.map((i) => i.screen));
const actButton = (page, label) => {
  const m = [...page.html().matchAll(/data-act="(\d+)">([^<]+)</g)].find((x) => x[2] === label);
  assert.ok(m, `a "${label}" button is on the page`);
  return { dataset: { act: m[1] } };
};

test('every nav screen opens, carries the sample-data banner and names the plan version', () => {
  const page = boot();
  for (const s of navScreens) {
    page.go(s);
    const t = page.text();
    assert.doesNotMatch(t, /could not load|undefined|NaN|\[object Object\]|Unrecognized state/, `${s} renders fully`);
    assert.match(t, /Sample data only/, `${s} says it is sample data`);
    assert.match(t, new RegExp(`plan v${spec.source.plan_version} · ${spec.source.plan_sha256.slice(0, 7)}`), `${s} names the plan`);
  }
});

test('one row on every list opens its record, and every record opens', () => {
  const page = boot();
  for (const s of navScreens) {
    page.go(s);
    const link = page.html().match(/<td class="title"><a href="#([a-z0-9-]+)"/);
    if (!link) continue;
    page.go(link[1]);
    assert.doesNotMatch(page.text(), /undefined|could not load/, `${s} → ${link[1]}`);
    assert.match(page.html(), /class="crumbs"/, `${link[1]} is a record page`);
  }
  for (const [key, e] of Object.entries(spec.entities)) {
    for (const r of e.rows) {
      page.go(`${key}-${r.id}`);
      assert.match(page.html(), /class="crumbs"/, `${key}-${r.id} opens`);
    }
  }
});

test('confirming consent resumes capture elsewhere, logs Dana, and Reset puts it back', () => {
  const page = boot();
  page.go('today');
  assert.match(page.text(), /Sam Okafor joined Vendor onboarding call/);
  assert.match(page.html(), /class="badge">1 waiting</, 'the Home badge shows 1 waiting');
  page.click(actButton(page, 'They agreed: resume capture'));
  page.go('meeting-mt5');
  assert.match(page.text(), /Red dot: recording/, 'the call is recording again');
  page.go('recordings');
  assert.doesNotMatch(page.text(), /Vendor onboarding call · Your microphone [^]*?Paused/, 'its recordings resumed');
  page.go('gap-gp1');
  assert.match(page.text(), /To 2:41 PM/, 'the not-recorded gap closed at 2:41 PM');
  page.go('activity');
  assert.match(page.text(), /Just now Confirmed Sam Okafor agreed[^]*Person Dana Whitfield/, 'the log has a line signed by Dana');
  page.go('today');
  assert.doesNotMatch(page.html(), /class="badge">/, 'the badge cleared');
  page.click({ id: 'reset', dataset: {} });
  page.go('meeting-mt5');
  assert.match(page.text(), /Amber: paused/, 'Reset restores the starting sample');
});

test('declining stops capture instead of resuming it', () => {
  const page = boot();
  page.go('waiting');
  page.click(actButton(page, 'Stop capture for this call'));
  page.go('meeting-mt5');
  assert.doesNotMatch(page.text(), /Red dot/, 'never recording after a no');
  assert.match(page.text(), /Ended 2:38 PM/);
});

test('the spec matches the current plan and covers every story and guardrail', () => {
  assert.equal(spec.schema_version, 2);
  assert.equal(spec.environment, 'demo');
  assert.equal(spec.source.plan_sha256, MANIFEST.plan_sha256);
  assert.equal(spec.source.refined, true);
  const covered = new Set(spec.coverage.map((c) => c.story));
  for (const s of PLAN.stories) assert.ok(covered.has(s.id), `${s.id} has a coverage row`);
  for (const c of spec.coverage) assert.ok(c.screen ? spec.screens[c.screen] : c.note, `${c.story}: screen or reason`);
  for (const g of spec.guardrails) assert.ok(g.shown_as, `${g.id} says where it holds`);
  assert.equal(spec.agents.length, (PLAN.agents || []).length, 'no invented agents');
});

test('no restricted field holds a value, and sample people are fictional', () => {
  for (const [key, e] of Object.entries(spec.entities)) {
    for (const f of e.fields.filter((x) => x.type === 'private')) {
      for (const r of e.rows) assert.ok(!(f.key in r), `${key}.${r.id}.${f.key} holds no value`);
    }
  }
  assert.doesNotMatch(SPEC_TEXT, /@(?!example\.com)[a-z0-9-]+\.[a-z]{2,}/, 'only @example.com addresses');
  assert.doesNotMatch(SPEC_TEXT, /\b\d{3}-(?!01\d\d)\d{4}\b/, 'only 555-01xx numbers');
});

test('no sample row breaks a guardrail', () => {
  const rows = (k) => spec.entities[k].rows;
  // REQ-018/020: nothing records without consent; a pending consent means its call is not recording.
  for (const c of rows('consent').filter((x) => x.decision === 'pending')) {
    assert.notEqual(rows('meeting').find((m) => m.id === c.meeting).status, 'capturing');
    assert.ok(rows('recording').filter((r) => r.meeting === c.meeting).every((r) => r.state !== 'recording'));
  }
  for (const m of rows('meeting')) {
    assert.ok(rows('consent').some((c) => c.meeting === m.id && c.os_permission === 'granted'), `${m.id} has consent`);
    // REQ-019: the indicator is on whenever capture is.
    if (m.status === 'capturing') assert.equal(m.indicator, 'recording');
    if (m.status === 'paused') assert.equal(m.indicator, 'paused');
  }
  // REQ-016: every recording encrypted. REQ-015: nothing went to the cloud while local is set.
  assert.ok(rows('recording').every((r) => r.encrypted === true));
  assert.equal(rows('settings')[0].processing_mode, 'local');
  assert.ok(rows('dataflow').every((d) => d.location !== 'cloud'));
  // REQ-052: every decision, action item and answer says whether it was said or inferred.
  for (const k of ['decision', 'actionitem', 'answer']) assert.ok(rows(k).every((r) => ['said', 'inferred'].includes(r.source)));
});

// The kit's contract says the engine refuses a spec whose schema_version is not 2; the shipped
// engine does not check it (reported to the platform; the engine is not ours to edit).
test('a spec that cannot load shows an error page that still says it is sample data', async () => {
  const page = boot('{}');
  await new Promise((r) => setImmediate(r));
  assert.match(page.text(), /The demo could not load/);
  assert.match(page.text(), /Sample data only/);
});

// Close-out review: REQ-019 must hold after a click too, not only in the starting sample.
test('every action that leaves transcription running keeps the tray indicator on', () => {
  for (const [screen, label, record] of [
    ['meeting-mt5', 'Stop and transcribe', 'meeting-mt5'],
    ['waiting', 'Stop capture for this call', 'meeting-mt5'],
    ['transcript-tr2', 'Regenerate on this computer', 'meeting-mt2'],
  ]) {
    const page = boot();
    page.go(screen);
    page.click(actButton(page, label));
    page.go(record);
    assert.doesNotMatch(page.text(), /Tray indicator Off/, `after "${label}" the indicator is not off`);
  }
});

test('the guardrails are exactly the plan\'s SAFE requirements, and every count is a where clause', () => {
  const safe = PLAN.requirements.filter((r) => r.kind === 'SAFE').map((r) => r.id).sort();
  assert.deepEqual(spec.guardrails.map((g) => g.id).sort(), safe);
  for (const s of Object.values(spec.screens)) {
    for (const b of s.blocks || []) for (const it of b.items || []) assert.ok(it.entity && it.where && !('n' in it), `${it.label} is counted from rows`);
  }
  for (const g of spec.nav) for (const i of g.items) if (i.badge) assert.ok(i.badge.entity && i.badge.where);
});

test('standalone.html carries the same spec as demo-spec.json', async () => {
  const sa = await readFile(path.join(ROOT, 'demo/standalone.html'), 'utf8');
  const inline = sa.match(/<script type="application\/json" id="demo-spec">([\s\S]*?)<\/script>/)[1];
  assert.deepEqual(JSON.parse(inline), spec, 'rebuild with: node docs/demo-kit/build-standalone.mjs demo');
});

// Every screen in the spec can be reached by clicking, starting from the navigation.
test('every screen is reachable from the navigation', () => {
  const page = boot();
  const seen = new Set(); const todo = [...navScreens];
  while (todo.length) {
    const s = todo.shift();
    if (seen.has(s) || !spec.screens[s]) continue;
    seen.add(s);
    page.go(s);
    for (const m of page.html().matchAll(/href="#([a-z0-9-]+)"/g)) if (spec.screens[m[1]]) todo.push(m[1]);
  }
  assert.deepEqual([...seen].sort(), Object.keys(spec.screens).sort());
});

test('the late-joiner pause tells only the presenter, and the gap is never silent', () => {
  const rows = (k) => spec.entities[k].rows;
  const alert = rows('notification').find((n) => n.kind === 'private_alert');
  assert.equal(alert.in_share, false, 'the private alert is hidden from the screen share');
  assert.ok(rows('meeting').find((m) => m.id === alert.meeting).screen_share, 'it went to a presenter');
  for (const m of rows('meeting').filter((x) => x.status === 'paused')) {
    assert.ok(rows('gap').some((g) => g.meeting === m.id && g.state === 'open'), `${m.id} has an open gap while paused`);
  }
  assert.equal(rows('settings')[0].late_joiner, 'pause_and_alert', 'pause is the default');
});

// Close-out review 2: rule 1 of docs/SCENARIOS.md must hold after every click.
test('stopping a paused call closes its open gap (SCENARIOS P3)', () => {
  const page = boot();
  page.go('meeting-mt5');
  page.click(actButton(page, 'Stop and transcribe'));
  page.go('gap-gp1');
  assert.doesNotMatch(page.text(), /Still paused|State Open/, 'the gap is closed when the call is stopped');
});

test('no action pauses a call without also opening a gap', () => {
  const all = [...Object.values(spec.entities).flatMap((e) => e.actions || []),
    ...Object.values(spec.screens).flatMap((s) => s.actions || [])];
  for (const a of all) {
    const pauses = a.set?.status === 'paused' || (a.also || []).some((x) => x.entity === 'meeting' && x.set.status === 'paused');
    if (pauses) assert.ok((a.also || []).some((x) => x.entity === 'gap'), `"${a.label}" pauses but records no gap`);
  }
});

// STORY-007 Meeting Details page (REQ-021). Run with: node --test tests/*.test.mjs
// The page's own inline script runs in a vm against a stub DOM and a scripted fetch, so these
// check what a person sees and what is sent: a selectable, editable textarea per line, replay
// that says why it failed, and edits that survive a failed save.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import vm from 'node:vm';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const PAGE = readFileSync(path.join(ROOT, 'meetingmind/review_page.html'), 'utf8');
const SCRIPT = PAGE.match(/<script>([\s\S]*?)<\/script>/)[1];

// ---- minimal browser stand-ins --------------------------------------------
class El {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.text = '';
    this.listeners = {};
    this.attrs = {};
    this.hidden = false; this.value = ''; this.readOnly = false; this.disabled = false;
    const set = new Set();
    this.classList = {
      add: (...c) => c.forEach((x) => set.add(x)),
      remove: (...c) => c.forEach((x) => set.delete(x)),
      toggle: (c, on) => { const v = on === undefined ? !set.has(c) : !!on; v ? set.add(c) : set.delete(c); return v; },
      contains: (c) => set.has(c),
    };
  }
  append(...kids) { this.children.push(...kids); }
  replaceChildren(...kids) { this.children = [...kids]; }
  set textContent(v) { this.children = []; this.text = String(v); }
  get textContent() { return this.text + this.children.map((c) => c.textContent).join(''); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener(e, f) { (this.listeners[e] ||= []).push(f); }
  async fire(e, ev = {}) { for (const f of this.listeners[e] || []) await f(ev); }
  find(tag) {
    const out = [];
    for (const c of this.children) { if (c.tagName === tag.toUpperCase()) out.push(c); out.push(...c.find(tag)); }
    return out;
  }
  async play() { this.played = this.src; }
}

const DATA = () => ({
  meeting: { id: 'm-1', platform: 'zoom', started_at: '2026-12-08T10:00:00+00:00', ended_at: '2026-12-08T10:30:00+00:00' },
  sha256: 'sha-1', editable: true, locked_reason: null,
  lines: [
    { line: 0, speaker: 'You', source: 'microphone', start_ms: 100, end_ms: 600, start: '00:00', text: 'so the plan is', original_text: null },
    { line: 1, speaker: 'Others', source: 'system_audio', start_ms: 200, end_ms: 900, start: '00:00', text: 'can you hear me', original_text: 'can you here me' },
  ],
});

const json = (status, body, hdrs = {}) => ({
  ok: status >= 200 && status < 300, status,
  json: async () => body, blob: async () => ({ blob: body }),
  headers: { get: (k) => hdrs[k] ?? null },
});

// replies: array of functions (url, opts) => response, used in order
function setup({ token = 'tok', replies = [], data = DATA(), confirm = () => true, prompt = () => null, ping = () => json(200, { ok: true }) } = {}) {
  const ids = {};
  const doc = {
    getElementById: (id) => (ids[id] ||= new El(id === 'player' ? 'audio' : 'div')),
    createElement: (tag) => new El(tag),
    addEventListener() {},
  };
  const calls = [];
  const queue = [() => json(200, data), ...replies];
  const pings = [];
  const clock = { t: 1_000_000 };
  const fetchFn = async (url, opts = {}) => {
    if (url === '/api/ping') { pings.push(opts); return ping(url, opts); }
    calls.push({ url, opts, body: opts.body ? JSON.parse(opts.body) : undefined });
    const next = queue.shift();
    if (!next) throw new Error('unexpected fetch ' + url);
    return next(url, opts);
  };
  const winListeners = {};
  const win = { confirm, prompt, addEventListener: (e, f) => { winListeners[e] = f; } };
  let ids16 = 0;
  const cryptoObj = { randomUUID: () => 'edit-' + (++ids16) };
  const urlApi = { createObjectURL: () => 'blob:mm/' + calls.length, revokeObjectURL() {} };
  const ctx = vm.createContext({ document: doc, console });
  vm.runInContext(SCRIPT, ctx);
  const now = () => clock.t;
  const app = ctx.MeetingMindReview.create({ doc, fetchFn, token, cryptoObj, urlApi, win, now });
  const $ = doc.getElementById;
  const rows = () => app.state.rows.map((r) => r.li);
  const area = (i) => rows()[i].find('textarea')[0];
  const type = async (i, v) => { area(i).value = v; await area(i).fire('input'); };
  return { app, $, calls, queue, rows, area, type, winListeners, pings, clock };
}

// ---- rendering ---------------------------------------------------------------
test('every line has selectable text, an editable textarea and a play button, under its speaker', async () => {
  const t = setup();
  assert.equal(await t.app.load(), true);
  assert.equal(t.calls[0].url, '/api/transcript');
  assert.equal(t.calls[0].opts.headers['X-MeetingMind-Token'], 'tok');
  assert.equal(t.rows().length, 2);
  for (const [i, line] of DATA().lines.entries()) {
    assert.equal(t.area(i).value, line.text);
    assert.equal(t.area(i).readOnly, false);
    assert.equal(t.rows()[i].find('button').length, 2);
    assert.equal(t.app.state.rows[i].span.textContent, line.text);
    assert.match(t.$('lines').textContent, new RegExp(line.speaker));
  }
  assert.match(t.$('meta').textContent, /30 min · Zoom · You and Others/);
  assert.equal(t.$('save').hidden, true, 'nothing to save yet');
  assert.equal(t.$('banner').hidden, true);
});

test('a corrected line shows what speech-to-text heard', async () => {
  const t = setup();
  await t.app.load();
  assert.match(t.rows()[1].textContent, /edited — heard: “can you here me”/);
  assert.doesNotMatch(t.rows()[0].textContent, /heard/);
});

// Decision Q48: echo is marked, shown dimmed, and can be hidden; nothing is removed.
const ECHO_DATA = () => {
  const data = DATA();
  data.lines.push({ line: 2, speaker: 'You', source: 'microphone', start_ms: 210, end_ms: 910, start: '00:00',
                    text: 'can you hear me', original_text: null, likely_echo: true });
  return data;
};

const turns = (t) => t.$('lines').children.filter((c) => c.className.startsWith('turn'));
const shown = (t) => turns(t).flatMap((turn) => turn.find('span').filter((x) => x.className === 's').map((x) => x.textContent));

test('without echo or noise there is no dimmed paragraph and no filter', async () => {
  const t = setup();
  await t.app.load();
  assert.equal(t.$('echo-filter').hidden, true);
  assert.equal(turns(t).some((r) => r.classList.contains('echo')), false);
});

test('echo and noise are left out until asked for, then shown dimmed, editable and playable', async () => {
  const data = ECHO_DATA();
  data.lines.push({ line: 3, speaker: 'Others', source: 'system_audio', start_ms: 1000, end_ms: 1200,
                    start: '00:01', text: '(chime) *door*', original_text: null });
  const t = setup({ data });
  await t.app.load();
  assert.deepEqual(shown(t), ['so the plan is', 'can you hear me']);
  assert.equal(t.$('echo-filter').hidden, false);
  assert.equal(t.$('echo-count').textContent, '2');
  t.$('show-hidden').checked = true;
  await t.$('show-hidden').fire('change');
  assert.equal(shown(t).length, 4);
  assert.equal(turns(t).filter((r) => r.classList.contains('echo')).length, 1);
  assert.match(t.rows()[2].textContent, /likely echo — the microphone picked up Remote/);
  assert.match(t.area(2).attrs['aria-label'], /likely echo/);
  assert.equal(t.area(2).readOnly, false);
  assert.equal(t.rows()[2].find('button').length, 2);
});

test('an edited echo line shows both notes', async () => {
  const data = ECHO_DATA();
  data.lines[2].original_text = 'can you here me';
  const t = setup({ data });
  await t.app.load();
  assert.match(t.rows()[2].textContent, /likely echo .* · edited — heard: “can you here me”/);
});

test('an edit in a line that is hidden again is still saved', async () => {
  const t = setup({ data: ECHO_DATA(), replies: [() => json(200, { changed: 1, sha256: 'sha-2' }), () => json(200, ECHO_DATA())] });
  await t.app.load();
  t.$('show-hidden').checked = true;
  await t.$('show-hidden').fire('change');
  await t.type(2, 'can you hear me now');
  t.$('show-hidden').checked = false;
  await t.$('show-hidden').fire('change');
  assert.equal(shown(t).length, 2);
  await t.app.save();
  assert.deepEqual(t.calls[1].body.edits, { 2: 'can you hear me now' });
});

test('one speaker\'s lines read as one paragraph; a long pause or another speaker starts a new one', async () => {
  const data = DATA();
  const line = (n, speaker, start_ms, text) => ({ line: n, speaker, source: 'microphone', start_ms,
    end_ms: start_ms + 500, start: '', text, original_text: null });
  data.lines = [line(0, 'You', 0, 'one'), line(1, 'You', 600, 'two'),
                line(2, 'You', 60_000, 'after a pause'), line(3, 'Others', 61_000, 'reply')];
  const t = setup({ data });
  await t.app.load();
  assert.equal(turns(t).length, 3);
  assert.equal(turns(t)[0].find('p')[0].textContent.trim(), 'one two');
  assert.match(turns(t)[1].textContent, /You1:00/);
});

test('a sentence opens its controls on click, only one at a time, and Correct opens its text box', async () => {
  const t = setup();
  await t.app.load();
  const [a, b] = t.app.state.rows;
  assert.deepEqual([a.li.hidden, b.li.hidden, a.textarea.hidden], [true, true, true]);
  await a.span.fire('click');
  assert.equal(a.li.hidden, false);
  await a.li.find('button')[1].fire('click');
  assert.equal(a.textarea.hidden, false);
  await b.span.fire('keydown', { key: 'Enter', preventDefault() {} });
  assert.deepEqual([a.li.hidden, a.textarea.hidden, b.li.hidden], [true, true, false]);
  await b.span.fire('click');
  assert.equal(b.li.hidden, true, 'a second click closes it');
});

test('a combined call marks where a rejoined call begins, even if that line is left out', async () => {
  const data = DATA();
  data.editable = false;
  data.locked_reason = 'this call is 2 recordings combined';
  data.lines[1].part_note = 'left and rejoined: 2 min not recorded';
  data.lines[1].text = '(chime)';
  data.lines[1].original_text = null;
  data.lines.push({ ...data.lines[0], line: 2, text: 'back again' });
  const t = setup({ data });
  await t.app.load();
  assert.deepEqual(t.$('lines').children.map((c) => c.className.split(' ')[0]), ['turn', 'break', 'turn']);
  assert.match(t.$('lines').children[1].textContent, /Left and rejoined: 2 min not recorded/);
  assert.match(t.$('banner').textContent, /2 recordings combined/);
});

test('transcript text is shown as text, never as markup', async () => {
  const data = DATA();
  data.lines[0].text = '<img src=x onerror=alert(1)>';
  const t = setup({ data });
  await t.app.load();
  assert.equal(t.area(0).value, '<img src=x onerror=alert(1)>');
  assert.equal(t.rows()[0].find('img').length, 0);
});

test('while the meeting is locked, lines stay selectable but read-only, with the reason shown', async () => {
  const data = DATA();
  data.editable = false;
  data.locked_reason = 'the meeting is still being recorded; correct it once it has ended';
  const t = setup({ data });
  await t.app.load();
  assert.equal(t.$('banner').hidden, false);
  assert.match(t.$('banner').textContent, /still being recorded/);
  for (const i of [0, 1]) assert.equal(t.area(i).readOnly, true);
  await t.type(0, 'changed anyway');
  assert.equal(t.$('save').hidden, true);
});

test('without the access key the page says so and asks for nothing', async () => {
  const t = setup({ token: null });
  assert.equal(await t.app.load(), false);
  assert.equal(t.calls.length, 0);
  assert.match(t.$('status').textContent, /access key/);
});

test('a transcript that cannot be loaded shows the server\'s reason', async () => {
  const t = setup();
  t.queue[0] = () => json(404, { error: 'no_transcript', message: 'this meeting has no saved transcript yet' });
  assert.equal(await t.app.load(), false);
  assert.match(t.$('status').textContent, /no saved transcript yet/);
  assert.ok(t.$('status').classList.contains('error'));
});

// ---- editing and saving ------------------------------------------------------
test('editing highlights the line and offers Save and Discard; undoing the edit hides them', async () => {
  const t = setup();
  await t.app.load();
  await t.type(0, 'so the plan was');
  assert.ok(t.app.state.rows[0].span.classList.contains('changed'));
  assert.equal(t.$('save').hidden, false);
  assert.equal(t.$('discard').hidden, false);
  await t.type(0, 'so the plan is  ');            // trailing spaces are not a change
  assert.ok(!t.app.state.rows[0].span.classList.contains('changed'));
  assert.equal(t.$('save').hidden, true);
});

test('Save sends only the changed lines, the file it was based on, and an edit id; then reloads', async () => {
  const after = DATA();
  after.sha256 = 'sha-2';
  after.lines[0] = { ...after.lines[0], text: 'so the plan was', original_text: 'so the plan is' };
  const t = setup({ replies: [() => json(200, { changed: 1, sha256: 'sha-2' }), () => json(200, after)] });
  await t.app.load();
  await t.type(0, '  so the plan was ');
  await t.app.save();
  const sent = t.calls[1];
  assert.equal(sent.url, '/api/save');
  assert.equal(sent.opts.method, 'POST');
  assert.equal(sent.opts.headers['Content-Type'], 'application/json');
  assert.equal(sent.opts.headers['X-MeetingMind-Token'], 'tok');
  assert.deepEqual(sent.body, { base_sha256: 'sha-1', edit_id: 'edit-1', edits: { 0: 'so the plan was' } });
  assert.match(t.$('status').textContent, /Saved 1 correction\./);
  assert.match(t.rows()[0].textContent, /edited — heard: “so the plan is”/);
  assert.equal(t.$('save').hidden, true);
  assert.equal(t.app.dirtyCount(), 0);
});

test('a failed save keeps the edits and the error; a retry reuses the same edit id', async () => {
  const t = setup({ replies: [
    () => json(500, { error: 'not_saved', message: 'corrections not saved: OSError: disk full' }),
    () => { throw new Error('connection refused'); },
    () => json(200, { changed: 1, sha256: 'sha-2' }), () => json(200, DATA()),
  ] });
  await t.app.load();
  await t.type(1, 'can you hear me now');
  await t.app.save();
  assert.match(t.$('status').textContent, /Not saved: corrections not saved: OSError: disk full\. Your edits are still here/);
  assert.ok(t.$('status').classList.contains('error'));
  assert.equal(t.area(1).value, 'can you hear me now');
  assert.equal(t.$('save').hidden, false);
  await t.app.save();
  assert.match(t.$('status').textContent, /could not reach MeetingMind \(connection refused\)/);
  await t.app.save();
  assert.deepEqual(t.calls.slice(1, 4).map((c) => c.body.edit_id), ['edit-1', 'edit-1', 'edit-1']);
});

test('changing the edits after a failed save makes it a new Save with a new edit id', async () => {
  const t = setup({ replies: [
    () => json(500, { error: 'not_saved', message: 'corrections not saved' }),
    () => json(500, { error: 'not_saved', message: 'corrections not saved' }),
  ] });
  await t.app.load();
  await t.type(0, 'first try');
  await t.app.save();
  await t.type(0, 'second try');
  await t.app.save();
  assert.deepEqual(t.calls.slice(1).map((c) => c.body.edit_id), ['edit-1', 'edit-2']);
});

test('a transcript changed elsewhere is not overwritten: the edits stay and Reload is offered', async () => {
  const t = setup({ replies: [() => json(409, { error: 'stale', message: 'the transcript changed since it was opened; reload it' })] });
  await t.app.load();
  await t.type(0, 'mine');
  await t.app.save();
  assert.equal(t.$('reload').hidden, false);
  assert.match(t.$('status').textContent, /changed since it was opened.*copy any you need/);
  assert.equal(t.area(0).value, 'mine');
});

test('a refused save while the meeting is locked says why', async () => {
  const t = setup({ replies: [() => json(409, { error: 'locked', message: 'the transcript is still being finished; try again in a moment' })] });
  await t.app.load();
  await t.type(0, 'mine');
  await t.app.save();
  assert.match(t.$('status').textContent, /still being finished/);
  assert.equal(t.$('reload').hidden, true);
});

test('an emptied line is refused on the page and nothing is sent', async () => {
  const t = setup();
  await t.app.load();
  await t.type(0, '   ');
  await t.app.save();
  assert.equal(t.calls.length, 1);
  assert.match(t.$('status').textContent, /empty/);
});

test('Discard restores the saved text after asking; declining keeps the edits', async () => {
  let answer = false;
  const t = setup({ confirm: () => answer });
  await t.app.load();
  await t.type(0, 'oops');
  t.app.discard();
  assert.equal(t.area(0).value, 'oops');
  answer = true;
  t.app.discard();
  assert.equal(t.area(0).value, 'so the plan is');
  assert.ok(!t.app.state.rows[0].span.classList.contains('changed'));
  assert.equal(t.$('save').hidden, true);
});

test('leaving the page with unsaved edits asks first', async () => {
  const t = setup();
  await t.app.load();
  let prevented = false;
  const ev = { preventDefault: () => { prevented = true; } };
  t.winListeners.beforeunload(ev);
  assert.equal(prevented, false);
  await t.type(0, 'unsaved');
  t.winListeners.beforeunload(ev);
  assert.equal(prevented, true);
});

// ---- replay ------------------------------------------------------------------
test('▶ fetches the line\'s audio with the access key and plays it', async () => {
  const t = setup({ replies: [() => json(200, 'wav-bytes', { 'X-MeetingMind-Cut-Short': '0' })] });
  await t.app.load();
  await t.rows()[1].find('button')[0].fire('click');
  assert.equal(t.calls[1].url, '/api/audio?line=1');
  assert.equal(t.calls[1].opts.headers['X-MeetingMind-Token'], 'tok');
  assert.match(t.$('player').played, /^blob:/);
  assert.equal(t.rows()[1].find('p')[1].textContent, '');
});

test('audio that ends early plays with a note', async () => {
  const t = setup({ replies: [() => json(200, 'wav', { 'X-MeetingMind-Cut-Short': '1' })] });
  await t.app.load();
  await t.rows()[0].find('button')[0].fire('click');
  assert.match(t.rows()[0].textContent, /recording stops before this line ends/);
});

test('audio that could not be cleaned plays, and the page says so', async () => {
  const t = setup({ replies: [() => json(200, 'wav', { 'X-MeetingMind-As-Recorded': '1' })] });
  await t.app.load();
  await t.rows()[0].find('button')[0].fire('click');
  assert.match(t.$('player').played, /^blob:/);
  assert.match(t.rows()[0].textContent, /Playing as recorded: the audio could not be cleaned/);
});

test('audio that cannot be replayed says why, and the line can still be corrected', async () => {
  const t = setup({ replies: [() => json(422, { error: 'no_audio', message: 'no audio was recorded for this meeting' })] });
  await t.app.load();
  const play = t.rows()[0].find('button')[0];
  await play.fire('click');
  const msg = t.rows()[0].find('p')[1];
  assert.match(msg.textContent, /Could not play this line: no audio was recorded for this meeting\. You can still correct its text\./);
  assert.ok(msg.classList.contains('error'));
  assert.equal(play.disabled, false);
  assert.equal(t.area(0).readOnly, false);
  await t.type(0, 'still editable');
  assert.equal(t.$('save').hidden, false);
});

test('typing unsaved edits keeps the review running (a ping at most once a minute)', async () => {
  // failure path: corrections not saved because the review stopped as "unused" mid-edit
  const t = setup();
  await t.app.load();
  await t.type(0, 'so the plan was');
  assert.equal(t.pings.length, 0);              // just opened: no need yet
  t.clock.t += 61_000;
  await t.type(0, 'so the plan was this');
  assert.equal(t.pings.length, 1);
  assert.equal(t.pings[0].headers['X-MeetingMind-Token'], 'tok');
  t.clock.t += 30_000;
  await t.type(0, 'so the plan was that');
  assert.equal(t.pings.length, 1);              // not more than once a minute
  t.clock.t += 61_000;
  await t.type(0, 'so the plan is');            // back to the saved text: nothing to protect
  assert.equal(t.pings.length, 1);
});

test('if the review has stopped, typing says so while the edits can still be copied', async () => {
  const t = setup({ ping: () => { throw new Error('connection refused'); } });
  await t.app.load();
  t.clock.t += 61_000;
  await t.type(1, 'can you hear me now');
  assert.match(t.$('status').textContent, /MeetingMind is not answering \(connection refused\)/);
  assert.match(t.$('status').textContent, /copy your edits/);
  assert.ok(t.$('status').classList.contains('error'));
  assert.equal(t.area(1).value, 'can you hear me now');
});

test('lines cannot be typed into while a Save is on its way, and can again if it fails', async () => {
  let release;
  const t = setup({ replies: [() => new Promise((r) => { release = r; })] });
  await t.app.load();
  await t.type(0, 'so the plan was');
  const saving = t.app.save();
  await new Promise((r) => setImmediate(r));
  assert.deepEqual([t.area(0).readOnly, t.area(1).readOnly], [true, true]);
  release(json(500, { error: 'not_saved', message: 'corrections not saved: disk full' }));
  await saving;
  assert.deepEqual([t.area(0).readOnly, t.area(1).readOnly], [false, false]);
  assert.equal(t.area(0).value, 'so the plan was');
});

// Merge from Meeting Details: offered only when something can be merged, asks first, and a
// refusal is shown without losing the page.
const MERGE_DATA = (merge) => Object.assign(DATA(), { merge });
const OTHER = { id: 'm-2', platform: 'zoom', started_at: '2026-12-08T10:40:00+00:00', ended_at: '2026-12-08T10:50:00+00:00' };

test('no merge controls when there is nothing to merge or undo', async () => {
  const t = setup({ data: MERGE_DATA({ candidates: [], parts: [], merged_into: null }) });
  await t.app.load();
  assert.equal(t.$('merge').hidden, true);
});

test('merge asks first, sends the chosen meeting, then reloads and says so', async () => {
  const merged = MERGE_DATA({ candidates: [], parts: [OTHER], merged_into: null });
  const asked = [];
  const t = setup({ data: MERGE_DATA({ candidates: [OTHER], parts: [], merged_into: null }),
                    confirm: (m) => { asked.push(m); return true; },
                    replies: [() => json(200, { ok: true, created: true, meeting_id: 'm-1' }), () => json(200, merged)] });
  await t.app.load();
  assert.equal(t.$('merge').hidden, false);
  assert.equal(t.$('merge-open').hidden, false);
  assert.equal(t.$('merge-pick').children.length, 1);
  const pick = t.$('merge-pick'); pick.value = 'm-2'; pick.options = pick.children; pick.selectedIndex = 0;
  await t.$('merge-go').fire('click');
  assert.match(asked[0], /you can separate them again/);
  assert.deepEqual([t.calls[1].url, t.calls[1].body], ['/api/merge', { other_id: 'm-2' }]);
  assert.equal(t.calls[2].url, '/api/transcript', 'reloaded');
  assert.match(t.$('merge-msg').textContent, /Combined/);
  assert.match(t.$('merge-parts').children[0].textContent, /Separate the recording from/);
});

test('declining the question sends nothing', async () => {
  const t = setup({ data: MERGE_DATA({ candidates: [OTHER], parts: [], merged_into: null }), confirm: () => false });
  await t.app.load();
  const pick = t.$('merge-pick'); pick.value = 'm-2'; pick.options = pick.children; pick.selectedIndex = 0;
  await t.$('merge-go').fire('click');
  assert.equal(t.calls.length, 1);
});

test('a refused merge shows the reason and keeps the page', async () => {
  const t = setup({ data: MERGE_DATA({ candidates: [OTHER], parts: [], merged_into: null }),
                    replies: [() => json(409, { error: 'cannot_merge', message: 'not merged: these meetings are in different apps' })] });
  await t.app.load();
  const pick = t.$('merge-pick'); pick.value = 'm-2'; pick.options = pick.children; pick.selectedIndex = 0;
  await t.$('merge-go').fire('click');
  assert.match(t.$('merge-msg').textContent, /different apps/);
  assert.equal(t.rows().length, 2);
});

test('unsaved corrections are never lost to a merge', async () => {
  const t = setup({ data: MERGE_DATA({ candidates: [OTHER], parts: [], merged_into: null }) });
  await t.app.load();
  await t.type(0, 'changed');
  const pick = t.$('merge-pick'); pick.value = 'm-2'; pick.options = pick.children; pick.selectedIndex = 0;
  await t.$('merge-go').fire('click');
  assert.match(t.$('merge-msg').textContent, /Save or discard/);
  assert.equal(t.calls.length, 1);
});

test('Undo merge sends the part to separate', async () => {
  const t = setup({ data: MERGE_DATA({ candidates: [], parts: [OTHER], merged_into: null }),
                    replies: [() => json(200, { ok: true, changed: true, meeting_id: 'm-1' }),
                              () => json(200, MERGE_DATA({ candidates: [OTHER], parts: [], merged_into: null }))] });
  await t.app.load();
  await t.$('merge-parts').children[0].fire('click');
  assert.deepEqual([t.calls[1].url, t.calls[1].body], ['/api/unmerge', { part_id: 'm-2' }]);
  assert.equal(t.$('merge-parts').children.length, 0);
});

test('the choices say which recording is probably the same call, and never fail on a far one', async () => {
  const near = { id: 'n', platform: 'zoom', started_at: '2026-12-11T15:17:00Z', ended_at: '2026-12-11T15:34:00Z' };
  const far = { id: 'f', platform: 'zoom', started_at: '2026-12-09T15:00:00Z', ended_at: '2026-12-09T15:03:00Z' };
  const data = MERGE_DATA({ candidates: [near, far], parts: [], merged_into: null });
  data.meeting = { id: 'm-1', platform: 'zoom', started_at: '2026-12-11T15:14:00Z', ended_at: '2026-12-11T15:16:00Z' };
  const t = setup({ data });
  await t.app.load();
  const [first, second] = t.$('merge-pick').children.map((o) => o.textContent);
  assert.match(first, /^Probably the same call: .* · 17 min · 1 min after this one$/);
  assert.doesNotMatch(second, /Probably/);
  assert.match(second, /2 days before this one$/);
});

// ---- STORY-L02: name a voice ---------------------------------------------------
const VOICES = () => {
  const data = DATA();
  data.lines[1].speaker = 'Voice 2';
  return data;
};
const speakerButtons = (t) => t.$('lines').find('button').filter((b) => b.className === 'speaker');

test('a voice can be renamed by clicking its name; You and Remote cannot', async () => {
  const t = setup({ data: VOICES() });
  await t.app.load();
  assert.deepEqual(speakerButtons(t).map((b) => b.textContent), ['Voice 2']);
  const d = DATA(); d.lines[1].speaker = 'Remote';
  const u = setup({ data: d });
  await u.app.load();
  assert.equal(speakerButtons(u).length, 0);
});

test('renaming sends the voice and the new name, then reloads and shows it', async () => {
  const after = VOICES(); after.lines[1].speaker = 'Priya'; after.sha256 = 'sha-2';
  const asked = [];
  const t = setup({ data: VOICES(), prompt: (m, d) => { asked.push(d); return '  Priya  '; },
                    replies: [() => json(200, { changed: 1, sha256: 'sha-2' }), () => json(200, after)] });
  await t.app.load();
  await speakerButtons(t)[0].fire('click');
  assert.equal(asked[0], 'Voice 2');
  assert.deepEqual([t.calls[1].url, t.calls[1].body],
    ['/api/rename', { base_sha256: 'sha-1', edit_id: 'edit-1', from: 'Voice 2', to: 'Priya' }]);
  assert.equal(t.calls[2].url, '/api/transcript');
  assert.deepEqual(speakerButtons(t).map((b) => b.textContent), ['Priya']);
});

test('cancelling or keeping the same name sends nothing; a refusal is shown and a retry reuses the edit id', async () => {
  const t = setup({ data: VOICES(), prompt: () => null });
  await t.app.load();
  await speakerButtons(t)[0].fire('click');
  assert.equal(t.calls.length, 1);
  let answer = 'Voice 2';
  const u = setup({ data: VOICES(), prompt: () => answer,
                    replies: [() => json(400, { error: 'bad_request', message: 'bad name' }),
                              () => json(400, { error: 'bad_request', message: 'bad name' })] });
  await u.app.load();
  await speakerButtons(u)[0].fire('click');
  assert.equal(u.calls.length, 1, 'same name: nothing sent');
  answer = 'Priya';
  await speakerButtons(u)[0].fire('click');
  assert.match(u.$('status').textContent, /Not renamed: bad name/);
  await speakerButtons(u)[0].fire('click');
  assert.equal(u.calls[1].body.edit_id, u.calls[2].body.edit_id);
});

test('unsaved corrections block a rename', async () => {
  const t = setup({ data: VOICES(), prompt: () => 'Priya' });
  await t.app.load();
  await t.type(0, 'changed');
  await speakerButtons(t)[0].fire('click');
  assert.equal(t.calls.length, 1);
  assert.match(t.$('status').textContent, /Save or Discard/);
});

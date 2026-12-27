'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const createVoice = require('../../frontend/voice.js');

class Control {
  constructor() { this.disabled = false; this.value = ''; this.textContent = ''; this.handlers = {}; this.events = []; }
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
  fire(name) { for (const fn of this.handlers[name] || []) fn({type:name}); }
  dispatchEvent(event) { this.events.push(event.type); }
}
function setup(overrides = {}) {
  const elements = Object.fromEntries(['start', 'stop', 'play', 'stopPlayback', 'language', 'message', 'status', 'partial', 'composer'].map(name => [name, new Control()]));
  elements.language.value = 'hi-IN';
  const instances = [];
  class Recognition {
    constructor() { instances.push(this); }
    start() { this.started = true; }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; }
  }
  class Utterance { constructor(text) { this.text = text; } }
  const synthesis = {spoken: [], cancels: 0, speak(item) { this.spoken.push(item); }, cancel() { this.cancels++; }};
  const controller = createVoice({elements, Recognition, Utterance, synthesis, lastReply: () => 'A response', ...overrides});
  return {elements, instances, synthesis, controller};
}
function result(text, final) { const entry = [{transcript: text}]; entry.isFinal = final; return entry; }

test('unsupported and insecure browsers retain text fallback', () => {
  const {elements} = setup({Recognition: null, synthesis: null, Utterance: null});
  assert.equal(elements.start.disabled, true);
  assert.equal(elements.play.disabled, true);
  assert.match(elements.status.textContent, /type your request/);
  const insecure = setup({secureContext: false});
  assert.equal(insecure.elements.start.disabled, true);
  assert.match(insecure.elements.status.textContent, /secure connection/);
});
test('speech remains editable and requires explicit message submission', () => {
  const {elements:e, instances} = setup();
  e.message.value = 'existing';
  e.start.fire('click');
  const recognition = instances[0];
  assert.equal(recognition.lang, 'hi-IN');
  assert.equal(recognition.interimResults, true);
  recognition.onresult({resultIndex:0, results:[result('two', false)]});
  assert.match(e.partial.textContent, /two/);
  assert.equal(e.message.value, 'existing');
  recognition.onresult({resultIndex:0, results:[result('two meals', true)]});
  e.message.value = 'edited';
  e.stop.fire('click');
  assert.equal(recognition.stopped, true);
  recognition.onend();
  assert.equal(e.message.value, 'edited two meals');
  assert.deepEqual(e.message.events, ['input']);
  assert.match(e.status.textContent, /Review and edit/);
});
test('submitting typed content cancels recognition and rejects late transcript', () => {
  const {elements:e, instances} = setup();
  e.message.value = 'typed by customer';
  e.start.fire('click');
  const recognition = instances[0];
  recognition.onresult({resultIndex:0, results:[result('unreviewed words', true)]});
  e.composer.fire('submit');
  assert.equal(recognition.aborted, true);
  recognition.onend();
  assert.equal(e.message.value, 'typed by customer');
  assert.deepEqual(e.message.events, []);
});
test('permission errors preserve finalized text and provide a fallback', () => {
  const {elements:e, instances} = setup();
  e.start.fire('click');
  instances[0].onresult({resultIndex:0, results:[result('review me', true)]});
  instances[0].onerror({error:'not-allowed'});
  assert.equal(e.message.value, 'review me');
  assert.match(e.status.textContent, /denied/);
  assert.equal(e.start.disabled, false);
});
test('playback is explicit, can stop and replay, and ignores stale callbacks', () => {
  const {elements:e, synthesis} = setup();
  assert.equal(synthesis.spoken.length, 0);
  e.play.fire('click');
  const first = synthesis.spoken[0];
  assert.equal(first.text, 'A response');
  assert.equal(first.lang, 'hi-IN');
  first.onstart();
  e.play.fire('click');
  const second = synthesis.spoken[1];
  second.onstart();
  first.onend();
  assert.equal(e.stopPlayback.disabled, false);
  e.stopPlayback.fire('click');
  second.onend();
  assert.match(e.status.textContent, /stopped/);
  assert.equal(e.stopPlayback.disabled, true);
});
test('playback stops recognition and preserves only finalized editable speech', () => {
  const {elements:e, instances, synthesis} = setup();
  e.message.value = 'typed'; e.start.fire('click');
  const recognition=instances[0];
  recognition.onresult({resultIndex:0,results:[result('finished',true),result('unfinished',false)]});
  e.play.fire('click');
  assert.equal(recognition.aborted,true);
  assert.equal(e.message.value,'typed finished');
  recognition.onresult({resultIndex:0,results:[result('late response audio',true)]});
  recognition.onend();
  assert.equal(e.message.value,'typed finished');
  assert.equal(synthesis.spoken.length,1);
  assert.deepEqual(e.message.events,['input']);
});
test('starting recognition interrupts playback and ignores stale playback events', () => {
  const {elements:e, instances, synthesis} = setup();
  e.play.fire('click'); const utterance=synthesis.spoken[0]; utterance.onstart();
  e.start.fire('click');
  assert.equal(instances.length,1);
  assert.equal(e.stopPlayback.disabled,true);
  assert.equal(synthesis.cancels,2);
  instances[0].onstart(); utterance.onend();
  assert.match(e.status.textContent,/Listening/);
});

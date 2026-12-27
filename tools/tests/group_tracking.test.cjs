'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const watch = require('../../frontend/group-tracking.js');

const settle = () => new Promise(resolve => setImmediate(resolve));

function fixture({withEvents = true} = {}) {
  let statusHandler, active = true;
  const events = {
    closed: false,
    addEventListener(name, handler) {
      assert.equal(name, 'status');
      statusHandler = handler;
    },
    close() { this.closed = true; },
    push(state) { statusHandler({data:JSON.stringify({state})}); }
  };
  const timers = new Map(), requests = [], output = [];
  const stop = watch({
    events: withEvents ? events : null,
    read(signal) { return new Promise(resolve => requests.push({signal, resolve})); },
    isActive: () => active,
    onPush: state => output.push(['push',state]),
    onSnapshot: data => output.push(['snapshot',data.state]),
    onFallback: () => output.push(['fallback']),
    onUnavailable: () => output.push(['unavailable']),
    schedule(fn, delay) {
      assert.equal(delay, 10000);
      const id = Symbol('timer');
      timers.set(id, fn);
      return id;
    },
    cancel(id) { timers.delete(id); }
  });
  return {events, timers, requests, output, stop, detach:() => { active = false; }};
}

test('healthy group push refreshes details once and terminal push closes the stream', async () => {
  const {events, requests, output, timers} = fixture();
  events.push('PREPARING');
  assert.deepEqual(output,[['push','PREPARING']]);
  assert.equal(requests.length,1);
  requests[0].resolve({state:'PREPARING'});
  await settle();
  assert.equal(timers.size,0);
  events.push('DELIVERED');
  assert.equal(events.closed,true);
  requests[1].resolve({state:'DELIVERED'});
  await settle();
  assert.deepEqual(output,[['push','PREPARING'],['snapshot','PREPARING'],
                           ['push','DELIVERED'],['snapshot','DELIVERED']]);
  assert.equal(timers.size,0);
});

test('reconnected group stream stops fallback polling and ignores its late response', async () => {
  const {events, requests, output, timers} = fixture();
  events.onerror();
  events.onerror();
  assert.equal(requests.length,1);
  requests[0].resolve({state:'PLACED'});
  await settle();
  assert.equal(timers.size,1);

  const [timer, run] = timers.entries().next().value;
  timers.delete(timer);
  void run();
  events.push('PREPARING');
  assert.equal(requests[1].signal.aborted,true);
  requests[2].resolve({state:'PREPARING'});
  requests[1].resolve({state:'ACCEPTED'});
  await settle();
  assert.deepEqual(output,[['fallback'],['snapshot','PLACED'],
                           ['push','PREPARING'],['snapshot','PREPARING']]);
  assert.equal(timers.size,0);
});

test('without event streams, polling continues until cleanup or a session change', async () => {
  const {requests, output, timers, detach, stop} = fixture({withEvents:false});
  requests[0].resolve({state:'PLACED'});
  await settle();
  const [timer, run] = timers.entries().next().value;
  timers.delete(timer);
  detach();
  await run();
  assert.equal(requests.length,1);
  assert.equal(timers.size,0);
  assert.deepEqual(output,[['snapshot','PLACED']]);
  stop();
});

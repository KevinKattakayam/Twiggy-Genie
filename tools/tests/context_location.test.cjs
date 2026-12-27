'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const {localTimezone, approximate} = require('../../frontend/context-location.js');

test('uses the device time zone and allows manual entry when unavailable', () => {
  assert.equal(localTimezone({DateTimeFormat: () => ({resolvedOptions: () => ({timeZone:'Europe/Paris'})})}), 'Europe/Paris');
  assert.equal(localTimezone({DateTimeFormat: () => {throw Error();}}), '');
  assert.equal(localTimezone(undefined), '');
});
test('rounds explicitly requested device coordinates and rejects invalid data', async () => {
  assert.deepEqual(await approximate({getCurrentPosition: success => success({coords:{latitude:12.3456,longitude:-7.891}})}), {latitude:12.35,longitude:-7.89});
  await assert.rejects(approximate({getCurrentPosition: success => success({coords:{latitude:91,longitude:0}})}));
});

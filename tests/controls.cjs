// Run with node tests/controls.cjs. Drive the built page with a fake clock and device.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const html = readFileSync(join(__dirname, '../web/dist/index.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const noop = () => {};
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    add: noop, addEventListener: noop, insertAdjacentHTML: noop, setAttribute: noop,
    style: {setProperty: noop}, classList: {add: noop, remove: noop, toggle: noop},
    parentElement: {nextElementSibling: {}},
  });
  return elements.get(id);
}
const timers = new Set();
const calls = [];
const holds = {prevent: false, temp: 21, temp_until: 1800000000, paused: [], now: 1799999900};
const status = {connected: true, power_on: true, setpoint: 21, mode_id: 4, holds};
const context = vm.createContext({
  document: {getElementById: element, querySelectorAll: () => [], documentElement: {dataset: {}}},
  matchMedia: () => ({addEventListener: noop}), Option: function() {}, addEventListener: noop,
  setTimeout(fn) {timers.add(fn); return fn}, clearTimeout(fn) {timers.delete(fn)}, setInterval: noop,
  window: {AIRCON_API: {
    status: async () => status, history: async () => ({t: []}),
    post: async (path, body) => {calls.push(path); return status},
  }},
});
vm.runInContext(script + '\ndrawChart = () => {};', context);
(async () => {
  await context.poll(true);
  assert.match(element('hint').textContent, /without a switch-off timer/);
  element('up').onclick();
  await element('endTemp').onclick();
  for (const fn of [...timers]) await fn();
  assert.deepEqual(calls, ['/api/cancel']);
  Object.assign(holds, {shutdown: true, desired_power: false});
  await context.poll(true);
  assert.doesNotMatch(element('warning').textContent, /External start/);
  holds.paused = ['shutdown'];
  await context.poll(true);
  assert.match(element('warning').textContent, /Retrying/);
  Object.assign(holds, {shutdown: false, power: true, desired_power: true});
  status.connected = false;
  await context.poll(true);
  assert.equal(element('stopPending').hidden, false);
  assert.match(element('stopPending').textContent, /off on reconnect/i);
  await element('stopPending').onclick();
  assert.equal(calls.at(-1), '/api/stop-pending');
})().catch(error => {console.error(error); process.exitCode = 1});

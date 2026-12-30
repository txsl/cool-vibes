// Run with node tests/history.cjs. Exercise the built page without the AC.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');
const html = readFileSync(join(__dirname, '../web/dist/history.html'), 'utf8');
const script = html.split('<script>')[1].split('</script>')[0];
const noop = () => {};
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, {
    style: {}, addEventListener(name, fn) {this[name] = fn}, setAttribute: noop,
    getBoundingClientRect: () => ({left: 0, width: 500}),
  });
  return elements.get(id);
}
const requests = [];
let draws = 0;
const context = vm.createContext({
  document: {documentElement: {dataset: {}}, getElementById: element, querySelectorAll: () => []},
  matchMedia: () => ({addEventListener: noop}), addEventListener: noop,
  setInterval: noop, AbortController,
  window: {AIRCON_API: {history: (range, signal) => new Promise(resolve => {
    requests.push({range, signal, resolve});
  })}},
  render: () => {
    draws++;
    return {X: () => 20, Y: () => 30, x0: 0, x1: 500, t0: 0, t1: 120000, y0: 0, y1: 200};
  },
});
vm.runInContext(script + '\ndrawChart = render;', context);
(async () => {
  const latest = context.load(168);
  assert.equal(requests[0].signal.aborted, true);
  requests[1].resolve({start: 0, end: 120, t: [0, 60], room: [20, 21],
    sp: [20, 20], power: [0, 0], mode: [4, 4], fan: [1, 1]});
  await latest;
  requests[0].resolve({t: []});
  await Promise.resolve();
  context.onMove({clientX: 0});
  assert.match(element('tip').innerHTML, /20°C.*20.5°C/);
  element('chart').pointerleave({pointerType: 'touch'});
  assert.equal(element('tip').style.display, 'block');
  element('chart').pointerleave({pointerType: 'mouse'});
  assert.equal(element('tip').style.display, 'none');
  assert.equal(draws, 1);
  element('from').value = '2026-07-01';
  element('startTime').value = '13:00';
  element('endTime').value = '18:00';
  element('custom').onsubmit({preventDefault: noop});
  assert.deepEqual({...requests[2].range}, {start: '2026-07-01T13:00', end: '2026-07-01T18:00'});
})().catch(error => {console.error(error); process.exitCode = 1});

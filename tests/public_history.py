"""Regression replays from four MIT-licensed public packages by Sindre Sorhus.

Each problem uses the exact implementation bytes from before a real change.
The check suites here are independent of the upstream test harness. No package
installation, repository configuration or upstream test scripts are needed.
"""
import hashlib
from urllib.request import urlopen


PINS = {
    "pretty-bytes": (
        ("fd7eb38e1051b3da24a83ff3bde48ba15bcbbdf9",
         "3a53b5a17500c751a9a9f8c44ad758aa4518eee79f506ad50fd517b770a6ba51"),
        ("059c979e92cd24fa5836ef8eb8a07006700ab53a",
         "5373a195e61aa867aab26b344f947de69302336492c607467135432761656c11"),
    ),
    "yocto-queue": (
        ("6f20a6fad9323285e9f7c04dd1232ccc5e931e7e",
         "7b80ddeb05d0cb2a12384b3cf1549fb46676e537e8a35bee2dd12505ebc9abb9"),
        ("ee91589f82f7682902c848927a4d1f64558f2bcd",
         "84f06f3dc53d844dfd64806bc2b712d2a0444f303c73b9e9df1dba3e2f738b04"),
    ),
    "p-map": (
        ("1051ec70aa1b0f5e7cafe15c85311729386370c6",
         "8d330b4a65013bfb44cb11001801417f1e5d6dcc1d14cd2ae9b0bfaad859e8ba"),
        ("1dc1d1f97512f69daabfcd917dc5802a5d79914e",
         "cc7f3717cef13b84dd673c6eea25346b6fbb047840b77ff835e718ed87adc3a4"),
    ),
    "p-timeout": (
        ("3aac96262cffef32376d77ceb612b3155e5e0794",
         "71d5e34004b51b81897edd961b419d7463669d7839d495caf80e60b388172828"),
        ("d3892c6215a43b04c1ba1d976c37d73f9a94b648",
         "3645492e93d50ac6b53d62c1171dc7bf459f904f1a6e69d996119de9d1b3f619"),
    ),
}

HEADER = """import {test} from 'node:test';
import assert from 'node:assert/strict';
import subject from './index.mjs';
"""

TASKS = {
    "pretty-bytes": (
        "With default significant-digit rounding, if a value rounds to the unit base, "
        "advance to the next unit when present. Cover SI and binary sizes, numeric and "
        "bigint values, signs, bits and presentation options. Keep explicit fractional "
        "digit settings on the existing path and never exceed the last unit.",
        """test('unit transition', () => {
  assert.equal(subject(999999), '1 MB');
  assert.equal(subject(999100), '999 kB');
});
""",
        """test('other bases and magnitudes', () => {
  for (const base of [1000, 1024]) {
    const binary = base === 1024;
    for (let power=1; power<=6; power++) {
      const value = BigInt(base) ** BigInt(power);
      const config = {binary};
      assert.equal(subject(value - 1n, config), power === 1
        ? subject(Number(value) - 1, config) : subject(value, config));
      assert.equal(subject(-(value - 1n), {...config, bits:true, space:false}),
        power === 1 ? subject(1 - Number(value), {...config, bits:true, space:false})
        : subject(-value, {...config, bits:true, space:false}));
    }
  }
  assert.equal(subject(999.99, {signed:true, space:false}), '+1kB');
  assert.equal(subject(-999.99), '-1 kB');
  assert.equal(subject(999.99, {maximumFractionDigits:1}), '999.9 B');
  assert.doesNotMatch(subject(10n ** 60n), /undefined/);
  assert.equal(subject(0, {signed:true}), ' 0 B');
});
""",
    ),
    "yocto-queue": (
        "Fix the drain iterator to include every queued value, including undefined, in FIFO order. "
        "Keep it lazy. Each next() should remove exactly one entry. Preserve non-destructive "
        "iteration, size, and behavior when enqueuing during a drain.",
        """test('middle entry', () => {
  const q = new subject();
  for (const x of [12,undefined,30]) q.enqueue(x);
  assert.deepEqual(Array.from(q.drain()), [12,undefined,30]);
  assert.equal(q.size, 0);
});
""",
        """test('consume lazily', () => {
  const q = new subject();
  const token = {};
  for (const x of [undefined,undefined,token,null,0,false]) q.enqueue(x);
  const pending = q.drain();
  assert.equal(q.size, 6);
  assert.deepEqual(pending.next(), {value:undefined,done:false});
  assert.equal(q.size, 5);
  assert.deepEqual([...q], [undefined,token,null,0,false]);
  q.enqueue(undefined);
  assert.deepEqual([...pending], [undefined,token,null,0,false,undefined]);
  assert.equal(q.size,0);
  assert.deepEqual([...q.drain()], []);
  q.enqueue(token);
  assert.equal(q.peek(), token);
  assert.equal(q.dequeue(), token);
});
""",
    ),
    "p-map": (
        "An async iterator next() can return a non-Promise thenable whose then method is "
        "side-effectful. Subscribe once per result, including done, and preserve error identity. "
        "Stop pulling when completion is known. Preserve ordinary synchronous sources, native "
        "promise scheduling, concurrency, and ordered results.",
        """test('a stateful thenable', async () => {
  const hits = [];
  let next = 0;
  const input = {[Symbol.asyncIterator]() {return {
    next() {
      const i = next++;
      return {then(accept) {
        hits.push(i);
        accept(i === 2 ? {done:true} : {value:i,done:false});
      }};
    }
  }}};
  assert.deepEqual(await subject(input, x => 3*x, {concurrency:1}), [0,3]);
  assert.deepEqual(hits, [0,1,2]);
});
""",
        """test('other iterators', async () => {
  assert.deepEqual(await subject([1,2,3], (x,i) => x+i), [1,3,5]);
  const failure = new Error('pull failed');
  let seen = 0;
  const bad = {[Symbol.asyncIterator]: () => ({next: () => ({
    then(_,reject) {seen++; queueMicrotask(() => reject(failure));}
  })})};
  await assert.rejects(subject(bad, x => x, {concurrency:1}), e => e === failure);
  assert.equal(seen,1);
  const pulls = new Set();
  let pos = 0;
  const input = {[Symbol.asyncIterator]: () => ({
    next() {
      const n = pos++;
      return {then(resolve) {
        assert.ok(!pulls.has(n));
        pulls.add(n);
        queueMicrotask(() => resolve(n < 8 ? {done:false,value:n} : {done:true}));
      }};
    }
  })};
  assert.deepEqual(await subject(input, async v => String(v), {concurrency:3}),
                   ['0','1','2','3','4','5','6','7']);
  assert.equal(pulls.size, pos);
  assert.ok(pos >= 9 && pos <= 11);
});
""",
    ),
    "p-timeout": (
        "Honor event order for synchronous thenables. An abort fired from inside then before "
        "the input settles must win with its exact reason. If the input settles first it wins. "
        "Observe the input once even for a prior abort or invalid options, preserve cleanup, "
        "normal timeout behavior and existing cancellation semantics.",
        """test('abort precedes resolution', async () => {
  const owner = new AbortController();
  const reason = new Error('cancelled first');
  const result = subject({then(ok) {owner.abort(reason); ok(123);}},
                         {milliseconds:5000, signal:owner.signal});
  await assert.rejects(result, e => e === reason);
});
""",
        """test('winner and cleanup', async () => {
  const reason = new Error('aborted');
  const other = new Error('rejected');
  for (const order of ['prior','abort','resolve','reject']) {
    const c = new AbortController();
    if (order === 'prior') c.abort(reason);
    let subscriptions = 0;
    const result = subject({then(resolve, reject) {
      subscriptions++;
      if (order === 'abort') c.abort(reason);
      if (order === 'resolve') resolve('finished');
      else reject(other);
      c.abort(reason);
    }}, {signal:c.signal, milliseconds:1000});
    if (order === 'resolve') assert.equal(await result, 'finished');
    else await assert.rejects(result, e => e === (order === 'reject' ? other : reason));
    assert.equal(subscriptions, 1);
  }
  let count = 0;
  await assert.rejects(subject({then(resolve) {count++;resolve(0);}}, {milliseconds:0}), TypeError);
  assert.equal(count,1);
  assert.equal(await subject(Promise.resolve(9), {milliseconds:5000}),9);
  assert.equal(await subject(new Promise(() => {}), {milliseconds:1, fallback:() => 7}),7);
});
""",
    ),
}


def source(package, pin, folder, fetch):
    rev, digest = pin
    path = folder / (rev + ".js")
    if not path.exists():
        if not fetch:
            raise ValueError(f"Missing {rev}. Add --fetch to retrieve pinned public source files.")
        url = f"https://raw.githubusercontent.com/sindresorhus/{package}/{rev}/index.js"
        with urlopen(url, timeout=20) as response:
            data = response.read(131073)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected public source bytes for {package} at {rev}")
        folder.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as output:
            output.write(data)
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Source digest mismatch for {package} at {rev}")
    return {"index.mjs": data.decode()}


def load(case_type, folder, fetch=False, name=None):
    cases = []
    for package, (old, fixed) in PINS.items():
        if name and name != package:
            continue
        goal, visible, hidden = TASKS[package]
        cases.append(case_type(package, goal, source(package, old, folder, fetch),
                               "index.test.mjs", HEADER + visible, hidden,
                               source(package, fixed, folder, fetch)))
    return cases

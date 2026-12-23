'use strict';
// The shared vectors (written by the backend from what the server detectors find): both sides must agree.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const D = require('../detect.js');

const file = path.join(__dirname, 'vectors.json');
const vectors = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : [];

test('vectors.json is present', { skip: vectors.length ? false : 'no vectors.json yet' }, () => {
  assert.ok(vectors.length > 0);
});

for (const v of vectors) {
  test('vector: ' + (v.note || v.text.slice(0, 40)), () => {
    assert.deepEqual(D.countKinds(D.findAll(v.text)), v.kinds);
  });
}

'use strict';

// All three pages share styles and browser state. Give the local scripts and
// styles their content hashes so a release can't mix two cached revisions.
const {createHash} = require('node:crypto');
const {readFileSync, writeFileSync, readdirSync} = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../frontend');

for (const file of readdirSync(root).filter(name => name.endsWith('.html'))) {
  const page = path.join(root, file);
  const source = readFileSync(page, 'utf8');
  const result = source.replace(/(\/static\/([\w-]+\.(?:css|js)))(?:\?v=[a-f0-9]+)?(?=")/g, (_, url, name) => {
    const hash = createHash('sha256').update(readFileSync(path.join(root, name))).digest('hex');
    return url + '?v=' + hash.slice(0, 12);
  });
  if (source !== result) writeFileSync(page, result);
}

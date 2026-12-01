import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';

const source = readFileSync(new URL('../assets/aws-client.js', import.meta.url), 'utf8');
const page = readFileSync(new URL('../demos/index.html', import.meta.url), 'utf8');

test('prepared sample remains in page beside uploaded and active videos', () => {
  assert.match(page, /id="sample-preview"/);
  assert.match(page, /id="local-preview"/);
  assert.match(source, /if \(ui\.samplePreview\) ui\.samplePreview\.hidden = false;/);
  assert.doesNotMatch(source, /ui\.samplePreview\.hidden = Boolean\(file\) \|\| hasCurrentJob/);
});

test('previewing the prepared clip does not clear the selected personal video', () => {
  const preview = source.match(/preview\(\) \{([\s\S]*?)\n    \},\n    restoreAfterSignIn/);
  assert.ok(preview, 'sample preview interface must exist');
  assert.doesNotMatch(preview[1], /setFile\(|clearReport\(|forgetActiveJob\(|revokeObjectURL\(/);
  assert.match(preview[1], /return true;/);
});

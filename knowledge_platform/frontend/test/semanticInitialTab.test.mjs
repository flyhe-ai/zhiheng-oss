import test from 'node:test';
import assert from 'node:assert/strict';
import { semanticInitialTab } from '../src/semanticInitialTab.mjs';

test('ontology governance opens directly on version release without changing default routes', () => {
  assert.equal(semanticInitialTab('#ontology-releases'), 'releases');
  assert.equal(semanticInitialTab('#metric-governance'), 'metric-governance');
  assert.equal(semanticInitialTab('#workbench'), 'governance');
  assert.equal(semanticInitialTab('#sources'), 'sources');
  assert.equal(semanticInitialTab(''), 'governance');
  assert.equal(semanticInitialTab('#unrecognized'), 'governance');
});

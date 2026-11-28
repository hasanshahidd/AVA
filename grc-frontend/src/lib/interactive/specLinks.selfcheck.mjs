// Self-check for the spec -> Explore query builders. Run: node src/lib/interactive/specLinks.selfcheck.mjs
// The expected strings are the examples in docs/interactive/SEARCH.md (agent D), section 1.
import assert from 'node:assert/strict';
import { advisoriesNamingHref, assetsWithHref, exploreHref, findingsOnAssetsWithHref, quote, specCondition } from './specLinks.ts';

assert.equal(quote('openssl'), 'openssl');
assert.equal(quote('Windows Server 2019'), '"Windows Server 2019"');
assert.equal(quote('a "b" c'), '"a \\"b\\" c"');
assert.equal(specCondition('cpu', 'Intel Xeon'), 'cpu:"Intel Xeon"');
assert.equal(specCondition('pkg', 'Git', '2.52.0'), 'pkg="Git"=2.52.0');
assert.equal(specCondition('pkg', 'OpenSSL'), 'pkg="OpenSSL"');
assert.equal(specCondition('port', '22'), 'port:22');
assert.equal(specCondition('ram', '32 GB'), 'ram:32');
assert.equal(specCondition('mac', '90:CC:DF:1C:C6:90'), 'mac:90:CC:DF:1C:C6:90');
assert.equal(assetsWithHref('os', 'Ubuntu 22.04'), exploreHref('type:asset os:"Ubuntu 22.04"'));
assert.equal(findingsOnAssetsWithHref('pkg', 'Git', '2.52.0'), exploreHref('type:finding has:assets(pkg="Git"=2.52.0)'));
assert.equal(advisoriesNamingHref('Microsoft Edge'), '/search?q=' + encodeURIComponent('type:advisory product:"Microsoft Edge"'));
console.log('specLinks self-check passed');

/**
 * searchResults — the records a module search bar counts. The bar's scope rides in a hidden `query` filter (no chip:
 * the user did not pick it) and the typed words in the drawer's own search box, so the drawer shows plain words and
 * its total IS the bar's number (same Explore query). See ./_search.tsx and components/search/LevelSearch.tsx.
 */
import { searchEntity } from './_search';

const base = searchEntity({ key: 'searchResults', type: 'asset', label: 'matching record', plural: 'matching records', second: 'Details' });
export default { ...base, facets: [{ key: 'query', label: 'Scope', type: 'text' as const, hidden: true }] };

/** searchResults — the records a module search bar counts: one Explore query, so the drawer total IS the bar's number. See ./_search.tsx. */
import { searchEntity } from './_search';

export default searchEntity({ key: 'searchResults', type: 'asset', label: 'matching record', plural: 'matching records', second: 'Details' });

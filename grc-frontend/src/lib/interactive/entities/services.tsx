/** services — services seen on assets, answered by the search engine. See ./_search.tsx. */
import { searchEntity } from './_search';

export default searchEntity({ key: 'services', type: 'service', label: 'service', plural: 'services', second: 'Service name' });

/** packages — installed packages (name + version), answered by the search engine. See ./_search.tsx. */
import { searchEntity } from './_search';

export default searchEntity({ key: 'packages', type: 'package', label: 'installed package', plural: 'installed packages', second: 'Version · publisher' });

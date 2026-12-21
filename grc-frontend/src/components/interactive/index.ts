/**
 * The interactive kit — import everything from here:
 *   import { Drill, TileMenu, FilterChips, StackBar, useDrill, usePageFilters } from '@/components/interactive';
 * Recipes and the full API: docs/interactive/KIT.md
 */
export { InteractiveRoot, GLOBAL_SEARCH_EVENT } from './InteractiveRoot';
export { Drill, InDrawer, useDrillMenu, useDrillTarget, PEEK_DELAY_MS, type DrillProps } from './Drill';
export { DrillDrawer, DRAWER_PAGE } from './DrillDrawer';
export { ContextMenu, type MenuItem } from './ContextMenu';
export { PeekCard } from './PeekCard';
export { OverlayProvider, useOverlays } from './overlays';
export { FilterChips } from './FilterChips';
export { FilterBar, FilterDrawer, type FilterGroup, type FilterField, type FilterOption, type FilterValue } from './FilterDrawer';
export { TileMenu } from './TileMenu';
export { Breadcrumbs, type Crumb } from './Breadcrumbs';
// navigation: Back returns to exactly where the user was (docs/interactive/NAVIGATION.md)
export { BackLink } from './BackLink';
export { useBackTarget, useUrlState, useNavState, navigate, withFrom, pageLabel, type BackTarget } from '@/lib/interactive/nav';
export { SmartSearch, Mark, matches, applySmartSearch, useUrlSmartSearch, EMPTY_SEARCH, type SmartSearchState } from './SmartSearch';
export { SavedViews } from './SavedViews';
// The charts are exported through ./customizable: same names and props, plus the viewer's own
// form / sort / top-N / legend / values from the tile's "⋯" -> Customize.
export { StackBar, LegendRows, StatRows, BarList, HeatGrid, Donut } from './customizable';
export { share, type Datum, type GridRow, type GridCol } from './charts';
// download · print · customize (docs/interactive/KIT.md §10)
export { ExportHost } from './ExportHost';
export { DrawerTools } from './DrawerTools';
export { PageTools } from './PageTools';
export { useTileTools, sourceOfTile } from './tileTools';
export { picture, pagePicture, dataFile, pdfFile, printOut, pagePdf, pagePrint, pageWorkbook, pathWorkbook, type Source } from '@/lib/interactive/export/actions';
export { runJob } from '@/lib/interactive/export/jobs';
export { useCustom, type Custom, type TilePrefs } from '@/lib/interactive/export/custom';

// state + data (src/lib/interactive)
export { useDrill, DrillProvider } from '@/lib/interactive/drill';
export { usePageFilters, PageFilterProvider } from '@/lib/interactive/pageFilters';
export { useUrlFilters, updateUrl, type UrlFilters } from '@/lib/interactive/useUrlFilters';
export { useRechartsDrill } from '@/lib/interactive/recharts';
export { exportEntityCsv, toCsv, downloadText } from '@/lib/interactive/csv';
export { enc, dec, clean, merge, without, encodeTarget, parseTarget, type Filters, type DrillTarget } from '@/lib/interactive/filters';
export { ENTITIES, getEntity, chipsFor, titleFor, valueLabel, registerUrl, stubEntity, type EntityDef, type EntityKey, type Facet, type Column, type GroupBy, type GroupCount } from '@/lib/interactive/entities';

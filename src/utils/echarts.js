import * as echarts from 'echarts/core'
import {
  install as BarChart,
} from 'echarts/lib/chart/bar/install'
import { install as GaugeChart } from 'echarts/lib/chart/gauge/install'
import { install as LineChart } from 'echarts/lib/chart/line/install'
import { install as RadarChart } from 'echarts/lib/chart/radar/install'
import { install as ScatterChart } from 'echarts/lib/chart/scatter/install'
import { install as HeatmapChart } from 'echarts/lib/chart/heatmap/install'
import { install as SankeyChart } from 'echarts/lib/chart/sankey/install'
import { install as TreemapChart } from 'echarts/lib/chart/treemap/install'
import {
  install as AriaComponent,
} from 'echarts/lib/component/aria/install'
import { install as GeoComponent } from 'echarts/lib/component/geo/install'
import { install as GridComponent } from 'echarts/lib/component/grid/install'
import { install as GraphicComponent } from 'echarts/lib/component/graphic/install'
import { install as LegendComponent } from 'echarts/lib/component/legend/install'
import { install as MarkAreaComponent } from 'echarts/lib/component/marker/installMarkArea'
import { install as MarkLineComponent } from 'echarts/lib/component/marker/installMarkLine'
import { install as MarkPointComponent } from 'echarts/lib/component/marker/installMarkPoint'
import { install as TitleComponent } from 'echarts/lib/component/title/install'
import { install as TooltipComponent } from 'echarts/lib/component/tooltip/install'
import { install as CalendarComponent } from 'echarts/lib/component/calendar/install'
import { install as DatasetComponent } from 'echarts/lib/component/dataset/install'
import { install as VisualMapComponent } from 'echarts/lib/component/visualMap/install'
import { CanvasRenderer } from 'echarts/renderers'

echarts.use([
  BarChart,
  GaugeChart,
  LineChart,
  RadarChart,
  ScatterChart,
  HeatmapChart,
  SankeyChart,
  TreemapChart,
  AriaComponent,
  GeoComponent,
  GridComponent,
  GraphicComponent,
  LegendComponent,
  MarkAreaComponent,
  MarkLineComponent,
  MarkPointComponent,
  TitleComponent,
  TooltipComponent,
  CalendarComponent,
  DatasetComponent,
  VisualMapComponent,
  CanvasRenderer,
])

const OPTIONAL_SERIES_TYPES = new Set(['graph', 'pie'])
let optionalModulesPromise = null
let moduleRegistrationVersion = 0

function optionNeedsOptionalModules(option) {
  const series = Array.isArray(option?.series) ? option.series : option?.series ? [option.series] : []
  return series.some(item => OPTIONAL_SERIES_TYPES.has(item?.type))
}

/**
 * Register chart/component modules only when an option actually needs them.
 * Dashboard overview charts stay on the small core ECharts chunk; the less
 * common graph and pie series load their modules on demand.
 */
export function ensureEchartsOption(option) {
  if (!optionNeedsOptionalModules(option)) return Promise.resolve()
  if (!optionalModulesPromise) {
    optionalModulesPromise = Promise.all([
      import('echarts/lib/chart/graph/install'),
      import('echarts/lib/chart/pie/install'),
    ]).then(([graph, pie]) => {
      echarts.use([
        graph.install,
        pie.install,
      ])
      moduleRegistrationVersion += 1
    })
  }
  return optionalModulesPromise
}

export function getEchartsModuleRegistrationVersion() {
  return moduleRegistrationVersion
}

export { echarts }

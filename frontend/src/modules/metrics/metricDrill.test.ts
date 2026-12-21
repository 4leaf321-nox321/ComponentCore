import { describe, expect, it } from 'vitest'

import type { MetricSeries, ReadHeader } from '@/modules/metrics/api'
import { periodLabel, seriesTrimNotice } from '@/modules/metrics/metricDrill'

const HEADER: ReadHeader = {
  slug: 'm',
  label: '일별 접수',
  measure: 'count',
  measure_label: '건수',
  grain: 'day',
  cohort_grain: null,
  settle_days: 0,
  computed_at: null,
  watermark: null,
  stale: false,
  overlap: false,
  unbucketed: 0,
  unbucketed_cohort: 0,
  negative_age: 0,
  truncated: false,
  denominator: null,
}

describe('기간 이름', () => {
  it('단위마다 서버와 같은 이름을 적는다', () => {
    expect(periodLabel('2026-03-01', 'month')).toBe('2026-03')
    expect(periodLabel('2026-04-01', 'quarter')).toBe('2026-Q2')
    expect(periodLabel('2026-01-01', 'year')).toBe('2026')
    expect(periodLabel('2026-03-02', 'week')).toBe('2026-W10')
    expect(periodLabel('2026-03-02', 'day')).toBe('2026-03-02')
  })
})

describe('추이의 기간 잘림', () => {
  const series = (trimmed: MetricSeries['trimmed'], grain = 'day'): MetricSeries => ({
    ...HEADER,
    grain,
    truncated: Boolean(trimmed),
    split: null,
    lines: [],
    lines_truncated: false,
    trimmed,
  })

  it('잘리지 않았으면 말하지 않고, 잘렸으면 어디부터 표시했는지와 그 앞의 기록 수를 말한다', () => {
    expect(seriesTrimNotice(series(null))).toBeNull()
    expect(seriesTrimNotice(series(undefined))).toBeNull()
    // 일 단위 지표에 날짜를 모를 때 입력한 1970-01-01 접수일 하나.
    expect(
      seriesTrimNotice(
        series({
          max_periods: 10000,
          periods_total: 20798,
          shown_from: '2026-11-03',
          earliest: '1970-01-01',
          dropped_cells: 1,
          dropped_count: 1,
        }),
      ),
    ).toBe(
      '기간이 상한 10,000기간을 넘어 2026-11-03부터 표시합니다(전체 20,798기간). 그 앞의 기록 1건(가장 이른 기간 1970-01-01)은 표시하지 않았습니다. 날짜를 모를 때 입력하는 1970-01-01 같은 값일 수 있습니다. 그 기록은 ‘표’ 탭의 ‘기간으로 묶기’ 선택지(‘일별’)로 확인할 수 있고, 앞 기간은 ‘기간 시작’과 ‘기간 끝(앞까지)’으로 범위를 좁혀 볼 수 있습니다.',
    )
    // 범위를 길게 주어 빈 기간만 빠졌으면 그렇게 말한다. 기간은 그 단위의 이름으로.
    expect(
      seriesTrimNotice(
        series(
          {
            max_periods: 10000,
            periods_total: 24312,
            shown_from: '1193-09-01',
            earliest: null,
            dropped_cells: 0,
            dropped_count: 0,
          },
          'month',
        ),
      ),
    ).toBe(
      '기간이 상한 10,000기간을 넘어 1193-09부터 표시합니다(전체 24,312기간). 그 앞 기간에는 기록이 없습니다.',
    )
  })
})

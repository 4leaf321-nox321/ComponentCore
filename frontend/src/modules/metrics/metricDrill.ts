/**
 * 셀에서 목록으로 — **숫자마다 근거로 돌아간다.**
 *
 * 서버가 셀마다 그 수를 이룬 기록의 목록 조건(`drill`)을 준다. 화면은 그것을 그대로 주소에
 * 적는다 — 기간은 버킷 시작일의 범위(`gte` + `lt`), 기준은 같은 주소의 `eq`. 조건으로 못 적은
 * 축(`partial`)이 있으면 목록의 수가 셀의 수보다 클 수 있다고 함께 말한다.
 */

import type { Drill, MetricCohort, MetricSeries } from '@/modules/metrics/api'

export function drillHref(drill: Drill): string {
  const params = new URLSearchParams()
  for (const [key, value] of Object.entries(drill.params)) params.append(key, value)
  const text = params.toString()
  return `/o/${drill.type_slug}${text ? `?${text}` : ''}`
}

/** 수를 사람이 읽게 — 정수는 그대로, 소수는 두 자리까지. 없으면 「—」. */
export function shownNumber(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  if (Number.isInteger(value)) return value.toLocaleString('ko-KR')
  return value.toLocaleString('ko-KR', { maximumFractionDigits: digits })
}

/** 기간 단위의 이름 — 서버의 `GRAIN_LABELS` 와 같다. */
export const GRAIN_LABELS: Record<string, string> = {
  day: '일',
  week: '주',
  month: '월',
  quarter: '분기',
  year: '해',
}

export const MEASURE_LABELS: Record<string, string> = {
  count: '건수',
  share: '조건 비율',
  sum: '합계',
  avg: '평균',
  min: '최솟값',
  max: '최댓값',
}

/** 목록 화면의 신선도 한 마디 — 실패 · 깨짐 · 오래됨 · 아직 안 셈. 정상이면 null. */
export function freshness(metric: {
  broken: string | null
  last_status: string | null
  last_run_at: string | null
  stale: boolean
  is_active: boolean
}): { label: string; tone: 'bad' | 'warn' | 'neutral' } | null {
  if (!metric.is_active) return { label: '사용 안 함', tone: 'neutral' }
  if (metric.broken) return { label: '정의 깨짐', tone: 'bad' }
  if (metric.last_status === 'failed') return { label: '계산 실패', tone: 'bad' }
  if (!metric.last_run_at) return { label: '아직 안 셈', tone: 'neutral' }
  if (metric.stale) return { label: '오래됨', tone: 'warn' }
  return null
}

/** 기간 시작일 → 그 단위의 이름(2026-03 · 2026-Q1 · 2026-W09) — 서버 `axes.period_label` 과 같다. */
export function periodLabel(iso: string, grain: string | null | undefined): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso)
  if (!match) return iso
  const [year, month, day] = [Number(match[1]), Number(match[2]), Number(match[3])]
  if (grain === 'year') return match[1]
  if (grain === 'quarter') return `${match[1]}-Q${Math.floor((month - 1) / 3) + 1}`
  if (grain === 'month') return `${match[1]}-${match[2]}`
  if (grain === 'week') {
    const thursday = new Date(Date.UTC(year, month - 1, day))
    thursday.setUTCDate(thursday.getUTCDate() - ((thursday.getUTCDay() + 6) % 7) + 3)
    const weekYear = thursday.getUTCFullYear()
    const first = Date.UTC(weekYear, 0, 1)
    const week = Math.floor((thursday.getTime() - first) / (7 * 86_400_000)) + 1
    return `${weekYear}-W${String(week).padStart(2, '0')}`
  }
  return iso.slice(0, 10)
}

/**
 * 코호트 × 경과의 잘림 — 칸이 상한을 넘어 최근 코호트 · 앞쪽 경과만 실었으면 표시한 것과 전체 칸
 * 수, 표시하지 않은 칸의 기록 수를 말한다(SP ADR 0123 C1). 몇 건만 빠졌으면 대개 코호트 날짜(판매일 ·
 * 생산일)를 잘못 넣은 기록이다. 행렬에는 자리가 없으므로, 그 기록은 표 탭의 「코호트별」(코호트마다
 * 「N건 보기」)로 찾게 한다. 잘리지 않았으면 null.
 */
export function cohortTrimNotice(data: MetricCohort): string | null {
  const trim = data.trimmed
  if (!trim) return null
  const shown = `최근 코호트 ${shownNumber(data.rows.length)}개, 경과 ${shownNumber(data.ages.length)}칸`
  const whole = `전체 코호트 ${shownNumber(trim.cohorts_total)}개 × 경과 ${shownNumber(trim.ages_total)}칸`
  const left =
    trim.dropped_count > 0
      ? `표시하지 않은 칸에 기록 ${shownNumber(trim.dropped_count)}건이 있습니다. 아주 오래된 코호트나 아주 긴 경과의 기록은 날짜가 잘못 입력된 것일 수 있습니다. 코호트마다의 기록은 ‘표’ 탭의 ‘기간으로 묶기’ 선택지(‘코호트별’)로 확인할 수 있습니다.`
      : '표시하지 않은 칸에는 기록이 없습니다.'
  return `코호트 × 경과가 상한 ${shownNumber(trim.max_cells)}칸을 넘어 ${shown}만 표시합니다(${whole}). ${left}`
}

/**
 * 추이의 기간 잘림 — 기간이 상한을 넘어 최근 쪽만 그렸으면 어디부터 표시했는지와 표시하지 않은 기록
 * 수를 말한다(SP ADR 0123 F2). 몇 건만 빠졌고 가장 이른 기간이 1970-01-01 · 0001-01-01 같은 날이면
 * 대개 날짜를 모를 때 입력한 값이다. 그 기록은 표 탭의 기간별 표(기간마다 「N건 보기」)로 찾고, 앞
 * 기간은 「기간 시작」 · 「기간 끝(앞까지)」 으로 범위를 좁혀 본다. 잘리지 않았으면 null.
 */
export function seriesTrimNotice(data: MetricSeries): string | null {
  const trim = data.trimmed
  if (!trim) return null
  const head = `기간이 상한 ${shownNumber(trim.max_periods)}기간을 넘어 ${periodLabel(trim.shown_from, data.grain)}부터 표시합니다(전체 ${shownNumber(trim.periods_total)}기간).`
  if (trim.dropped_count === 0) return `${head} 그 앞 기간에는 기록이 없습니다.`
  const since = trim.earliest ? `(가장 이른 기간 ${periodLabel(trim.earliest, data.grain)})` : ''
  const grouped = `${(data.grain && GRAIN_LABELS[data.grain]) || '기간'}별`
  return `${head} 그 앞의 기록 ${shownNumber(trim.dropped_count)}건${since}은 표시하지 않았습니다. 날짜를 모를 때 입력하는 1970-01-01 같은 값일 수 있습니다. 그 기록은 ‘표’ 탭의 ‘기간으로 묶기’ 선택지(‘${grouped}’)로 확인할 수 있고, 앞 기간은 ‘기간 시작’과 ‘기간 끝(앞까지)’으로 범위를 좁혀 볼 수 있습니다.`
}

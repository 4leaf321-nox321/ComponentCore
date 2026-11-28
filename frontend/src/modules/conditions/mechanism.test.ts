/**
 * 기구 칸(다물체 ③) — 사양표를 조건 창의 묶음으로, 트리 줄의 요약, 창을 연 동안 3D 에 남길 좌표계 · 파트.
 *
 *   사양표의 공유 · 케이스 칸이 묶음이 되고, 종류 목록은 `type` 칸의 선택지다(구동은 종류가 없다)
 *   새 칸은 이름 · 기본 종류(없으면 첫 종류) · 바닥에서 시작한다
 *   트리 줄은 무엇을 무엇에 잇나
 *   케이스 보기는 구동 · 바디 외력 · 시간 이력을 케이스로 되돌린다 — 모두 지운 것도
 */

import { caseView, putCaseView } from '@/modules/conditions/cases'
import type { Conditions, ConditionsSchema } from '@/modules/conditions/api'
import { MECHANISM_SPEC } from '@/modules/conditions/mechanism.testdata'
import {
  framesOf,
  isMultibody,
  mechanismGroups,
  mechanismSummary,
  newMechanismItem,
  partsOf,
} from '@/modules/conditions/mechanism'

const SCHEMA = { groups: {}, mechanism: MECHANISM_SPEC } as unknown as ConditionsSchema

describe('기구 칸', () => {
  test('사양표의 공유 · 케이스 칸이 묶음이 되고, 종류 목록은 type 칸의 선택지다', () => {
    const groups = mechanismGroups(SCHEMA)
    expect(Object.keys(groups)).toEqual(['joints', 'force_elements', 'drivers', 'body_loads', 'histories'])
    expect(groups.joints.types).toEqual(['fixed', 'revolute', 'translational'])
    expect(groups.joints.intro).toBe('파트를 조인트로 잇습니다.')
    expect(groups.drivers.types).toEqual([])
    expect(mechanismGroups({ groups: {} } as unknown as ConditionsSchema)).toEqual({})
  })

  test('새 칸은 이름 · 기본 종류(없으면 첫 종류) · 바닥에서 시작한다', () => {
    const groups = mechanismGroups(SCHEMA)
    expect(newMechanismItem('joints', groups.joints, 2, 'ground')).toEqual({ name: '조인트 3', type: 'revolute', base: 'ground' })
    expect(newMechanismItem('drivers', groups.drivers, 0, 'ground')).toEqual({ name: '구동 1', kind: 'angular_velocity' })
    expect(newMechanismItem('histories', groups.histories, 0, 'ground')).toEqual({ type: 'joint_reaction' })
  })

  test('트리 줄은 무엇을 무엇에 잇나 — 빈 칸은 ?', () => {
    expect(mechanismSummary('joints', { base: 'ground', action: '크랭크', cs: '축A' })).toBe('ground → 크랭크 · 축A')
    expect(mechanismSummary('force_elements', { base: '크랭크' })).toBe('크랭크 → ?')
    expect(mechanismSummary('drivers', { joint: '크랭크 축' })).toBe('크랭크 축')
    expect(mechanismSummary('histories', { type: 'body_motion', body: '피스톤' })).toBe('피스톤')
  })

  test('창을 연 동안 3D 에 남길 좌표계와 또렷하게 할 파트 — 바닥은 뺀다', () => {
    expect(framesOf({ base_at: '아래', action_at: '위', cs: '' })).toEqual(['아래', '위'])
    expect(partsOf({ base: 'ground', action: '레버' }, 'ground')).toEqual(['레버'])
    expect(isMultibody({ analysis: { type: 'multibody' } } as unknown as Conditions)).toBe(true)
    expect(isMultibody({ analysis: { type: 'static' } } as unknown as Conditions)).toBe(false)
  })

  test('케이스 보기는 구동 · 바디 외력 · 시간 이력을 케이스로 되돌린다 — 모두 지운 것도', () => {
    const whole = {
      schema_version: 2,
      joints: [{ name: '축', type: 'revolute', base: 'ground', action: '레버', cs: '축A' }],
      cases: [
        { name: '돌리기', analysis: { type: 'multibody', end_time: 1 }, drivers: [{ name: '모터', joint: '축' }] },
        { name: '다른', analysis: { type: 'multibody', end_time: 1 } },
      ],
    } as unknown as Conditions
    const view = caseView(whole, 0)
    expect(view.drivers).toEqual([{ name: '모터', joint: '축' }])
    expect(view.joints).toEqual(whole.joints)
    const emptied = putCaseView(whole, 0, { ...view, drivers: [] }) as unknown as { cases: Record<string, unknown>[] }
    expect(emptied.cases[0].drivers).toEqual([])
    // 그 칸이 없던 케이스에는 빈 칸을 새로 적지 않는다.
    const other = putCaseView(whole, 1, caseView(whole, 1)) as unknown as { cases: Record<string, unknown>[] }
    expect(other.cases[1]).not.toHaveProperty('drivers')
  })
})

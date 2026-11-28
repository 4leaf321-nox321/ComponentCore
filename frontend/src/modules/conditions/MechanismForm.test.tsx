/**
 * 기구 칸의 창 — 이름으로 가리키는 칸은 지금 한 벌에 있는 것에서 고른다.
 *
 *   조인트: 기준 · 움직이는 파트(바닥 포함)와 좌표계
 *   구동: 조인트가 받는 종류만, 회전은 단위를 고르고 미끄럼은 입력 계로 적는다, 조인트를 바꾸면 받는 종류로
 *   힘 요소: 스프링은 두 끝의 좌표계, 부싱은 X · Y · Z 성분 셋 — 종류를 바꾸면 안 쓰는 칸을 비운다
 *   시간 곡선은 시간 곡선만 고르고 그 모양을 그린다
 */

import { fireEvent, render, screen } from '@testing-library/react'

import type { ConditionItem, ConditionsSchema, CurveItem, MechanismSpec } from '@/modules/conditions/api'
import { mechanismGroups } from '@/modules/conditions/mechanism'
import type { MechanismKey } from '@/modules/conditions/mechanism'
import { MECHANISM_SPEC } from '@/modules/conditions/mechanism.testdata'
import { MechanismForm } from '@/modules/conditions/MechanismForm'

const SPEC = MECHANISM_SPEC as unknown as MechanismSpec
const GROUPS = mechanismGroups({ groups: {}, mechanism: SPEC } as unknown as ConditionsSchema)
const JOINTS: ConditionItem[] = [
  { name: '크랭크 축', type: 'revolute', base: 'ground', action: '크랭크', cs: '축A' },
  { name: '미끄럼', type: 'translational', base: 'ground', action: '피스톤', cs: '미끄럼축' },
]
const CURVES: CurveItem[] = [
  { name: '올리기', x: 'time', points: [[0, 0], [0.2, 1]] },
  { name: '주파수', x: 'frequency', points: [[10, 1], [100, 1]] },
]

function form(key: MechanismKey, item: ConditionItem, onChange = vi.fn()) {
  render(
    <MechanismForm
      groupKey={key}
      group={GROUPS[key]}
      item={item}
      spec={SPEC}
      parts={['크랭크', '피스톤']}
      frames={['축A', '미끄럼축']}
      joints={JOINTS}
      drivers={[{ name: '모터', joint: '크랭크 축' }]}
      curves={CURVES}
      onChange={onChange}
    />,
  )
  return onChange
}

const options = (label: string) => [...(screen.getByLabelText(label) as HTMLSelectElement).options].map((one) => one.textContent)

describe('기구 칸의 창', () => {
  test('조인트는 기준 · 움직이는 파트(바닥 포함)와 좌표계를 고른다', () => {
    const onChange = form('joints', { name: '축', type: 'revolute', base: 'ground' })
    expect(options('기준 파트')).toEqual(['선택', '바닥 (ground)', '크랭크', '피스톤'])
    expect(options('좌표계')).toEqual(['선택', '축A', '미끄럼축'])
    expect(screen.getByLabelText('종류')).toHaveValue('revolute')
    fireEvent.change(screen.getByLabelText('움직이는 파트'), { target: { value: '크랭크' } })
    expect(onChange).toHaveBeenLastCalledWith({ name: '축', type: 'revolute', base: 'ground', action: '크랭크' })
  })

  test('구동은 조인트가 받는 종류만 — 회전은 단위를 고르고, 조인트를 바꾸면 받는 종류로', () => {
    const onChange = form('drivers', { name: '모터', joint: '크랭크 축', kind: 'angular_velocity', curve: '올리기' })
    expect(options('구동 종류')).toEqual(['회전각', '각속도'])
    expect(options('단위')).toEqual(['rad/s', 'deg/s', 'rpm'])
    // 시간 곡선만 고르고, 고른 곡선의 모양을 그린다.
    expect(options('시간 곡선')).toEqual(['없음(처음부터 같은 크기)', '올리기'])
    expect(screen.getByRole('img', { name: /곡선 ‘올리기’/ })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('조인트'), { target: { value: '미끄럼' } })
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ joint: '미끄럼', kind: 'displacement', unit: '' }))
  })

  test('미끄럼 구동은 입력 계(mm · mm/s)로 적는다 — 단위를 고르지 않는다', () => {
    form('drivers', { name: '밀기', joint: '미끄럼', kind: 'velocity' })
    expect(options('구동 종류')).toEqual(['변위', '속도'])
    expect(screen.queryByLabelText('단위')).toBeNull()
    expect(screen.getByText('mm/s로 적습니다(내보낼 때 내보내기 단위계로 옮깁니다).')).toBeInTheDocument()
  })

  test('스프링은 두 끝의 좌표계, 부싱은 성분 셋 — 종류를 바꾸면 안 쓰는 칸을 비운다', () => {
    const onChange = form('force_elements', { name: '스프링', type: 'spring_damper', base_at: '축A', stiffness: 5 })
    expect(screen.getByLabelText('기준 쪽 좌표계')).toHaveValue('축A')
    expect(screen.queryByLabelText('회전 강성 X')).toBeNull()
    fireEvent.change(screen.getByLabelText('종류'), { target: { value: 'bushing' } })
    expect(onChange).toHaveBeenLastCalledWith(
      expect.objectContaining({ type: 'bushing', base_at: '', action_at: '', stiffness: null }),
    )
  })

  test('부싱의 강성은 X · Y · Z 로 적는다', () => {
    const onChange = form('force_elements', { name: '부싱', type: 'bushing', cs: '축A', stiffness: [800, 800, null] })
    fireEvent.change(screen.getByLabelText('강성 Z'), { target: { value: '200' } })
    expect(onChange).toHaveBeenLastCalledWith(expect.objectContaining({ stiffness: [800, 800, 200] }))
    expect(screen.getByLabelText('회전 강성 X')).toBeInTheDocument()
  })

  test('시간 이력은 종류에 맞는 칸만 — 바디 운동은 비우면 무게중심', () => {
    form('histories', { type: 'body_motion', body: '피스톤' })
    expect(screen.queryByLabelText('조인트')).toBeNull()
    expect(options('좌표계')[0]).toBe('무게중심')
  })
})

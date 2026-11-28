/**
 * 기구(다물체 동역학 ③, ADR 0014) — 조인트 · 힘 요소 · 구동 · 바디 외력 · 시간 이력을 화면의 묶음으로.
 *
 * 서버의 사양표(`spec.mechanism`)가 칸의 정본이다 — 여기서는 그것을 조건 창의 묶음 모양(`GroupSchema`)으로 옮기고,
 * 트리 줄의 요약과 다물체인지를 가린다. 조인트 · 힘 요소는 공유 「연결」, 나머지는 케이스 칸이다(`CASE_FIELDS`).
 */

import type { ConditionItem, Conditions, ConditionsSchema, GroupSchema } from '@/modules/conditions/api'

export const MULTIBODY = 'multibody'

/** 기구 칸 — 공유 둘, 케이스 셋. 화면의 차례 그대로. */
export const MECHANISM_KEYS = ['joints', 'force_elements', 'drivers', 'body_loads', 'histories'] as const
export type MechanismKey = (typeof MECHANISM_KEYS)[number]

export function isMechanismKey(key: string): key is MechanismKey {
  return (MECHANISM_KEYS as readonly string[]).includes(key)
}

/** 이 케이스 보기(또는 v1 한 벌)가 다물체인가. */
export function isMultibody(view: Conditions): boolean {
  return String(view.analysis?.type ?? '') === MULTIBODY
}

/** 다물체에서 쓰지 않는 묶음 — 면 구속 · 접촉 · 국부 메시(서버가 저장할 때 막는다). 리본 · 트리에서 뺀다. */
export const NOT_IN_MULTIBODY = new Set(['constraints', 'contacts', 'mesh_hints'])

/** 기구 칸을 조건 창의 묶음 모양으로 — 종류 목록은 `type` 칸의 선택지다(구동은 종류가 없다). */
export function mechanismGroups(schema: ConditionsSchema): Record<string, GroupSchema> {
  const spec = schema.mechanism
  if (!spec) return {}
  const out: Record<string, GroupSchema> = {}
  for (const [key, one] of [...Object.entries(spec.shared), ...Object.entries(spec.case)]) {
    out[key] = {
      label: one.label,
      types: (one.fields.type?.enum ?? []) as string[],
      fields: one.fields,
      required: one.required,
      intro: key === 'joints' ? spec.intro : undefined,
    }
  }
  return out
}

/** 새로 더하는 기구 칸 하나 — 이름 · 종류 · 바닥에서 시작한다. */
export function newMechanismItem(key: MechanismKey, group: GroupSchema, count: number, ground: string): ConditionItem {
  const item: ConditionItem = {}
  if ('name' in group.fields) item.name = `${group.label} ${count + 1}`
  // 사양표의 기본값이 먼저 — 조인트는 회전(고정 조인트는 구동을 받지 않는다).
  if (group.types.length > 0) item.type = String(group.fields.type?.default ?? group.types[0])
  if (key === 'joints' || key === 'force_elements') item.base = ground
  if (key === 'drivers') item.kind = String(group.fields.kind?.default ?? 'angular_velocity')
  return item
}

/** 트리 줄의 오른쪽 — 무엇을 무엇에 잇는가. 빈 칸은 `?`. */
export function mechanismSummary(key: string, item: ConditionItem): string {
  const text = (value: unknown) => String(value ?? '') || '?'
  switch (key) {
    case 'joints':
      return `${text(item.base)} → ${text(item.action)} · ${text(item.cs)}`
    case 'force_elements':
      return `${text(item.base)} → ${text(item.action)}`
    case 'drivers':
      return `${text(item.joint)}`
    case 'body_loads':
      return `${text(item.body)} · ${text(item.cs)}`
    case 'histories':
      return text(item.joint || item.driver || item.body)
    default:
      return ''
  }
}

/** 이 기구 칸이 가리키는 좌표계 — 창을 연 동안 3D 에 그것만 남긴다. */
export function framesOf(item: ConditionItem): string[] {
  return ['cs', 'base_at', 'action_at', 'at'].map((key) => String(item[key] ?? '')).filter(Boolean)
}

/** 이 기구 칸이 잇는 파트 — 창을 연 동안 3D 에서 또렷하게. 바닥은 뺀다. */
export function partsOf(item: ConditionItem, ground: string): string[] {
  return ['base', 'action', 'body'].map((key) => String(item[key] ?? '')).filter((one) => one && one !== ground)
}

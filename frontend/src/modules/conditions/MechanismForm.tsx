/**
 * 기구 칸 하나의 창(다물체 동역학 ③) — 조인트 · 힘 요소 · 구동 · 바디 외력 · 시간 이력.
 *
 * 칸의 이름 · 설명 · 선택지는 서버 사양표(`spec.mechanism`)가 정본이다. 기구 칸은 대부분 **이름으로 가리키는** 칸이라
 * (파트 · 좌표계 · 조인트 · 구동 · 곡선) 지금 한 벌에 있는 것에서 고르게 한다 — 손으로 적은 이름이 틀리면 저장할 때야
 * 드러난다. 자리 · 축은 좌표계다(원점이 자리, Z축이 회전축 · 미끄럼 방향) — 창을 연 동안 3D 에는 그 좌표계와 잇는 파트만
 * 또렷하게 보인다(`ConditionsPanel`).
 */

import { CurvePlot } from '@/modules/conditions/CurvePlot'
import { NumberText } from '@/modules/conditions/NumberText'
import type { ConditionItem, CurveItem, FieldSchema, GroupSchema, MechanismSpec } from '@/modules/conditions/api'
import type { MechanismKey } from '@/modules/conditions/mechanism'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'

/** 이름으로 가리키는 칸 — 무엇에서 고르나. */
const PART_FIELDS = new Set(['base', 'action', 'body'])
const FRAME_FIELDS = new Set(['cs', 'base_at', 'action_at', 'at'])
/** X · Y · Z 셋인 칸 — 부싱의 강성 · 감쇠, 회전 강성 · 회전 감쇠, 방향. */
const VECTOR_FIELDS = new Set(['direction', 'rotational_stiffness', 'rotational_damping'])
const BUSHING_VECTORS = new Set(['stiffness', 'damping'])
/** 미끄럼 구동의 값을 적는 단위 — 입력 계(mm · s) 그대로. */
const TRANSLATION_UNITS: Record<string, string> = { displacement: 'mm', velocity: 'mm/s', acceleration: 'mm/s^2' }
const SELECT = 'bg-background w-full rounded border px-2 py-1 text-sm'

/** 적은 글자를 값으로 — 수는 수로, 식(`=…`)은 그대로, 빈칸은 `null`. */
function valueOf(text: string): number | string | null {
  const trimmed = text.trim()
  if (trimmed === '') return null
  if (trimmed.startsWith('=')) return trimmed
  const number = Number(trimmed)
  return Number.isFinite(number) ? number : trimmed
}

export function MechanismForm({
  groupKey,
  group,
  item,
  spec,
  parts,
  frames,
  joints,
  drivers,
  curves,
  onChange,
}: {
  groupKey: MechanismKey
  group: GroupSchema
  item: ConditionItem
  spec: MechanismSpec
  /** 형상의 파트 이름 — 해석에서 뺀 파트도 들어 있다(서버가 저장할 때 막는다). */
  parts: string[]
  /** 고를 수 있는 좌표계 — 도면의 것과 조건의 것. 전역은 자리로 쓰지 않는다. */
  frames: string[]
  /** 이 한 벌의 조인트 · 구동 — 구동 · 시간 이력이 가리킨다. */
  joints: ConditionItem[]
  drivers: ConditionItem[]
  /** 공유 곡선 — 시간 곡선만 고른다. */
  curves: CurveItem[]
  onChange: (next: ConditionItem) => void
}) {
  const set = (key: string, value: unknown) => onChange({ ...item, [key]: value })
  const type = String(item.type ?? '')
  const typeLabels = group.fields.type?.labels ?? {}
  /** 종류마다 한 줄(조인트 — 「좌표계의 Z축을 중심으로 돕니다」). */
  const typeNotes = (group.fields.type as (FieldSchema & { notes?: Record<string, string> }) | undefined)?.notes ?? {}
  const joint = joints.find((one) => one.name === item.joint)
  /** 구동은 조인트가 허락하는 종류만 — 회전 조인트에 미끄럼 구동을 고를 수 없다. */
  const kinds = (group.fields.kind?.enum ?? []).filter((one) => !joint || (spec.drivers_of[String(joint.type)] ?? []).includes(one))
  const kind = String(item.kind ?? '')
  const timeCurves = curves.filter((one) => one.x === 'time')
  const curve = timeCurves.find((one) => one.name === item.curve)
  /** 종류를 바꾸면 그 종류가 안 쓰는 칸은 비운다 — 안 보이는 값이 남아 실려 가지 않게(서버가 막는다). */
  const setType = (next: string) => {
    const out: ConditionItem = { ...item, type: next }
    for (const [key, field] of Object.entries(group.fields)) {
      if (field.only_for && !field.only_for.includes(next)) out[key] = field.default ?? null
    }
    for (const key of BUSHING_VECTORS) if (key in out) out[key] = null
    onChange(out)
  }
  const shown = Object.entries(group.fields).filter(
    ([key, field]) => !['name', 'type', 'time_table'].includes(key) && !field.hidden && (!field.only_for || field.only_for.includes(type)),
  )

  function field(key: string, one: FieldSchema) {
    const id = `mech-${groupKey}-${key}`
    const label = one.title ?? key
    const note = one.description && <p className="text-muted-foreground text-xs">{one.description}</p>
    if (PART_FIELDS.has(key)) {
      const ground = key !== 'body'
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select id={id} className={SELECT} value={String(item[key] ?? '')} onChange={(e) => set(key, e.target.value)}>
            <option value="">선택</option>
            {ground && <option value={spec.ground}>바닥 ({spec.ground})</option>}
            {parts.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
          {note}
        </div>
      )
    }
    if (FRAME_FIELDS.has(key)) {
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select id={id} className={SELECT} value={String(item[key] ?? '')} onChange={(e) => set(key, e.target.value)}>
            <option value="">{key === 'at' ? '무게중심' : '선택'}</option>
            {frames.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
          {note}
          {frames.length === 0 && (
            <p className="text-xs text-amber-700 dark:text-amber-400">
              좌표계가 없습니다. 리본의 ‘좌표계’로 만드십시오. 구멍의 원통면 선택 그룹에 붙이면 원점이 축 위에 섭니다.
            </p>
          )}
        </div>
      )
    }
    if (key === 'joint' || key === 'driver') {
      const list = key === 'joint' ? joints : drivers
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select
            id={id}
            className={SELECT}
            value={String(item[key] ?? '')}
            onChange={(e) => {
              if (key !== 'joint') return set(key, e.target.value)
              // 조인트를 바꾸면 그 조인트가 받지 않는 구동 종류는 받는 첫 종류로.
              const next = joints.find((one) => one.name === e.target.value)
              const allowed = next ? (spec.drivers_of[String(next.type)] ?? []) : []
              onChange({ ...item, joint: e.target.value, ...(allowed.length && !allowed.includes(kind) ? { kind: allowed[0], unit: '' } : {}) })
            }}
          >
            <option value="">선택</option>
            {list.map((one) => (
              <option key={String(one.name)} value={String(one.name)}>
                {String(one.name)}
              </option>
            ))}
          </select>
          {note}
        </div>
      )
    }
    if (key === 'kind') {
      const labels = one.labels ?? {}
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select id={id} className={SELECT} value={kind} onChange={(e) => onChange({ ...item, kind: e.target.value, unit: '' })}>
            {kinds.map((value) => (
              <option key={value} value={value}>
                {labels[value] ?? value}
              </option>
            ))}
          </select>
          {joint && kinds.length === 0 && (
            <p className="text-xs text-amber-700 dark:text-amber-400">조인트 ‘{String(joint.name)}’은(는) 구동을 받지 않습니다.</p>
          )}
        </div>
      )
    }
    if (key === 'unit' && groupKey === 'drivers') {
      const units = spec.rotation_units[kind]
      if (!units) {
        return (
          <div key={key} className="space-y-1">
            <Label>{label}</Label>
            <p className="text-muted-foreground text-xs">
              {TRANSLATION_UNITS[kind] ?? 'mm'}로 적습니다(내보낼 때 내보내기 단위계로 옮깁니다).
            </p>
          </div>
        )
      }
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select id={id} className={SELECT} value={String(item.unit || units[0])} onChange={(e) => set('unit', e.target.value)}>
            {units.map((value) => (
              <option key={value} value={value}>
                {value}
              </option>
            ))}
          </select>
        </div>
      )
    }
    if (key === 'curve') {
      return (
        <div key={key} className="space-y-1">
          <Label htmlFor={id}>{label}</Label>
          <select id={id} className={SELECT} value={String(item.curve ?? '')} onChange={(e) => set('curve', e.target.value)}>
            <option value="">없음(처음부터 같은 크기)</option>
            {timeCurves.map((one) => (
              <option key={one.name} value={one.name}>
                {one.name}
              </option>
            ))}
          </select>
          {note}
          {timeCurves.length === 0 && (
            <p className="text-muted-foreground text-xs">시간 곡선이 없습니다. 리본의 ‘곡선’에서 가로축을 시간으로 만드십시오.</p>
          )}
          {curve && (
            <CurvePlot
              title={`곡선 ‘${curve.name}’`}
              points={curve.points}
              scale={curve.scale ?? 1}
              interpolation={curve.interpolation ?? 'linear'}
              xLabel="시간 (s)"
              yLabel="배율"
            />
          )}
        </div>
      )
    }
    const vector = VECTOR_FIELDS.has(key) || (type === 'bushing' && BUSHING_VECTORS.has(key))
    if (vector) {
      const values = Array.isArray(item[key]) ? (item[key] as unknown[]) : [null, null, null]
      return (
        <div key={key} className="space-y-1">
          <Label>{label}</Label>
          <div className="grid grid-cols-3 gap-1">
            {['X', 'Y', 'Z'].map((axis, i) => (
              <NumberText
                key={axis}
                aria-label={`${label} ${axis}`}
                placeholder={axis}
                value={values[i]}
                onText={(text) => {
                  const next = [0, 1, 2].map((j) => (j === i ? valueOf(text) : (values[j] ?? null)))
                  set(key, next.every((one) => one === null) ? null : next)
                }}
              />
            ))}
          </div>
          {note}
        </div>
      )
    }
    return (
      <div key={key} className="space-y-1">
        <Label htmlFor={id}>
          {label}
          {one.unit ? ` (${one.unit})` : ''}
        </Label>
        <NumberText id={id} value={item[key]} onText={(text) => set(key, valueOf(text))} />
        {note}
      </div>
    )
  }

  return (
    <div className="space-y-3">
      {group.intro && <p className="text-muted-foreground bg-muted/40 rounded px-2 py-1.5 text-xs">{group.intro}</p>}
      {'name' in group.fields && (
        <div className="space-y-1">
          <Label htmlFor={`mech-${groupKey}-name`}>이름</Label>
          <Input id={`mech-${groupKey}-name`} value={String(item.name ?? '')} onChange={(e) => set('name', e.target.value)} />
        </div>
      )}
      {group.types.length > 0 && (
        <div className="space-y-1">
          <Label htmlFor={`mech-${groupKey}-type`}>종류</Label>
          <select id={`mech-${groupKey}-type`} className={SELECT} value={type} onChange={(e) => setType(e.target.value)}>
            {group.types.map((one) => (
              <option key={one} value={one}>
                {typeLabels[one] ?? one}
              </option>
            ))}
          </select>
          {typeNotes[type] && <p className="text-muted-foreground text-xs">{typeNotes[type]}</p>}
        </div>
      )}
      {shown.map(([key, one]) => field(key, one))}
    </div>
  )
}

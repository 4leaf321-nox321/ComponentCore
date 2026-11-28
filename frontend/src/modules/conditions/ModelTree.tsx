/**
 * 모델 구성 — 해석 조건 왼쪽의 트리. **한 벌에 무엇이 있는지 여기서 다 본다.**
 *
 * 도면 편집기의 피처 트리와 같은 자리 · 같은 역할이다: 더하는 것은 위의 리본 단추가 하고,
 * 트리는 있는 것을 보여 주고 누르면 고친다. 가지는 해석 전처리기의 순서를 따른다 — 파트 ·
 * 물성 · 선택 그룹 · 조건들 · 해석 설정.
 *
 * **물성은 파트가 먼저다.** 물성마다 「어느 파트에」 를 고르게 했더니 파트가 여럿이면 물성
 * 하나씩 열고 닫기를 되풀이해야 했다. 파트를 누르면 그 자리에서 담아 둔 물성 중 하나를
 * 고른다 — 한 화면에서 파트를 차례로 누르며 끝낸다.
 *
 * 색은 3D 와 같다 — 줄 앞의 네모 색이 3D 에서 그 파트의 색이고, 아직 비어 있는 파트는
 * 회색이다. 어느 파트가 남았는지 3D 에서도 보인다.
 */

import { ChevronDownIcon, ChevronRightIcon, Eye, EyeOff } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'

import { ALL_BODIES, appliedTo, hasCoordinateOnlyRule, materialsOn, settingOf } from '@/modules/conditions/api'
import { PlasticEditor } from '@/modules/conditions/PlasticEditor'
import type { Body, BodySetting, ConditionItem, CurveItem, MaterialItem, NamedSelection } from '@/modules/conditions/api'
import { CASE_FIELDS } from '@/modules/conditions/cases'
import { curveProblems, curveSummary } from '@/modules/conditions/curves'
import type { MaterialConverted } from '@/modules/materials/api'
import { MaterialProperties, materialProblems } from '@/modules/materials/MaterialProperties'
import { Button } from '@/shared/components/ui/button'
import { Label } from '@/shared/components/ui/label'
import { Skeleton } from '@/shared/components/ui/skeleton'
import { isMechanismKey, mechanismSummary } from '@/modules/conditions/mechanism'

/** 물성마다 한 색 — 담은 순서대로. 강조색(주황 · 빨강)은 뷰어가 선택 · 측정에 쓰므로 뺐다. */
const MATERIAL_COLORS = [0x3b82f6, 0x10b981, 0x8b5cf6, 0xf43f5e, 0x06b6d4, 0x84cc16, 0xec4899, 0x14b8a6]
/** 물성이 아직 없는 파트. */
export const UNASSIGNED_COLOR = 0x9ca3af

export const materialColor = (index: number) => MATERIAL_COLORS[index % MATERIAL_COLORS.length]
const css = (color: number) => `#${color.toString(16).padStart(6, '0')}`

/** 트리에서 펼친 것 — 파트 · 담아 둔 물성 · 선택 그룹 하나. 조건은 펼치지 않고 창으로 연다. */
export type TreeSelection =
  | { kind: 'part'; name: string }
  | { kind: 'library'; index: number }
  | { kind: 'selection'; index: number }
  | null

/** 조건 한 줄의 「어디에」 — 접촉은 두 선택 그룹을 잇는다. */
function targetOf(item: ConditionItem): string {
  if ('source' in item || 'target' in item) {
    return [item.source, item.target].map((one) => String(one ?? '') || '?').join(' → ')
  }
  return String(item.on ?? '')
}

const nameOf = (material: MaterialItem | undefined) =>
  String(((material?.ref ?? {}) as Record<string, unknown>).name ?? '이름 없음')

/** 파트 줄의 짧은 요약 — 기본값과 다른 것만(「강체 · 2 mm」). 모두 기본이면 빈 글자. */
function settingSummary(one: ReturnType<typeof settingOf>): string {
  if (one.suppressed) return '해석 제외'
  const parts = [
    one.behavior === 'rigid' ? '강체' : '',
    one.representation === 'shell' ? '쉘' : '',
    one.mesh.element_size !== null && one.mesh.element_size !== '' ? `요소 ${one.mesh.element_size}` : '',
  ]
  return parts.filter(Boolean).join(' · ')
}

function Swatch({ color }: { color: number }) {
  return <span aria-hidden className="size-2.5 shrink-0 rounded-sm" style={{ background: css(color) }} />
}

/** 케이스마다 적는 칸 — 조건 묶음 중 구속 · 하중 · 초기조건(해석 설정은 따로 줄). 접촉 · 국부 메시는 공유다. */
const CASE_GROUPS = new Set<string>(CASE_FIELDS)

/** 접었다 펴는 가지 하나 — 머리와 그 아래 줄들. */
function Branch({ title, count, children }: { title: string; count: number; children: React.ReactNode }) {
  const [open, setOpen] = useState(true)
  const Icon = open ? ChevronDownIcon : ChevronRightIcon
  return (
    <div>
      <button
        type="button"
        aria-expanded={open}
        className="hover:bg-muted flex w-full items-center gap-1 rounded px-1 py-1 text-left font-medium"
        onClick={() => setOpen(!open)}
      >
        <Icon className="size-3.5 shrink-0" />
        {title} <span className="text-muted-foreground">{count}</span>
      </button>
      {open && <div className="ml-2 border-l pl-2">{children}</div>}
    </div>
  )
}

export function ModelTree({
  bodies,
  bodiesError,
  materials,
  converted = null,
  convertedError = null,
  dictionary = true,
  materialTemperature,
  decks,
  names,
  groups,
  analysis,
  editing,
  selected,
  selectionCount,
  onSelect,
  onAssign,
  onMaterialChange,
  inCases = false,
  onRemoveMaterial,
  onPickMaterials,
  settings = [],
  onOpenSettings,
  onRemoveSelection,
  onOpenItem,
  onOpenAnalysis,
  caseName,
  frames = [],
  onOpenFrame,
  curves,
  onOpenCurve,
  hidden = [],
  onToggleHidden,
  onShowAll,
}: {
  /** `null` 이면 아직 불러오는 중이다. */
  bodies: Body[] | null
  bodiesError?: Error | null
  materials: MaterialItem[]
  /**
   * 담아 둔 물성의 **내보낼 단위계 값**(서버가 내보낼 때와 같은 함수로) — `materials` 와 같은 순서. 펼치면
   * 무엇이 있는지 보이고, 탄성계수가 빠졌거나 단위를 못 바꾼 물성은 ⚠ 로 표시한다. `null` 이면 아직 불러오는 중.
   */
  converted?: (MaterialConverted | null)[] | null
  convertedError?: Error | null
  /** 물성 사전을 받았나 — 못 받으면 등록 재료의 줄에 표준 열쇠가 없다. */
  dictionary?: boolean
  /** 온도별 물성을 고르는 기준(°C) — 초기조건 「환경 온도」, 없으면 22. 식이면 `'formula'`. */
  materialTemperature?: number | 'formula'
  /** 물성(그쪽 id)마다 생성 가능한 솔버 덱 형식. */
  decks: Record<string, { key: string; ready: boolean }[]>
  selected: TreeSelection
  onSelect: (next: TreeSelection) => void
  /** 파트에 물성을 지정한다 — `null` 이면 지정 해제. */
  onAssign: (body: string, index: number | null) => void
  onMaterialChange: (index: number, patch: Partial<MaterialItem>) => void
  /** 해석 케이스가 있는가 — 소성(재료 모델)은 케이스에서만 고른다. */
  inCases?: boolean
  onRemoveMaterial: (index: number) => void
  /** 물성 탐색기를 연다. */
  onPickMaterials: () => void
  /** 파트별 설정(거동 · 표현 · 해석 제외 · 메시) — 파트 줄에 요약이 붙는다. */
  settings?: BodySetting[]
  /** 파트별 설정 표를 연다. */
  onOpenSettings?: () => void
  names: NamedSelection[]
  /** 조건 묶음들 — 구속 · 하중 · 접촉 · 초기조건 · 국부 메시. */
  groups: { key: string; label: string; items: ConditionItem[] }[]
  /** 해석 설정 한 줄 요약(종류 · 단위계). */
  analysis: string
  /** 지금 창에서 고치는 조건 — 트리에서도 그 줄이 표시된다. */
  editing: { group: string; index: number | null } | null
  /** 펼친 선택 그룹이 지금 형상에서 몇 개를 집나(3D 에 비춘 수). 푸는 중이면 `null`. */
  selectionCount?: number | null
  onRemoveSelection: (index: number) => void
  onOpenItem: (group: string, index: number) => void
  onOpenAnalysis: () => void
  /**
   * 고른 해석 케이스의 이름(v2) — 있으면 트리를 **공유**(파트 · 물성 · 선택 그룹 · 좌표계 · 곡선 · 접촉 · 국부 메시)와
   * **그 케이스**(해석 설정 · 구속 · 하중 · 초기조건)로 나눈다. 케이스를 바꾸면 아래 갈래만 바뀐다. 없으면(v1) 지금 차례.
   */
  caseName?: string
  /** 좌표계 — 도면의 것(읽기만)과 조건의 것(누르면 창). */
  frames?: { name: string; source: 'cad' | 'conditions'; index: number; on?: string }[]
  onOpenFrame?: (index: number) => void
  /** 곡선(공유) — 누르면 곡선 창. 없으면(옛 서버) 가지도 없다. */
  curves?: CurveItem[]
  onOpenCurve?: (index: number) => void
  /** 3D 에서 숨긴 파트 — 큰 파트를 숨기면 그 안의 작은 파트 · 접촉면이 보인다. */
  hidden?: string[]
  onToggleHidden?: (name: string) => void
  onShowAll?: () => void
}) {
  const single = bodies?.length === 1 && bodies[0].name === ALL_BODIES
  /** 고른 파트를 **보이는 자리로** — 3D 에서 바디를 누르면 트리가 그 줄까지 내려간다(긴 조립). */
  const partsRef = useRef<HTMLUListElement>(null)
  const pickedPart = selected?.kind === 'part' ? selected.name : null
  useEffect(() => {
    if (!pickedPart) return
    const row = [...(partsRef.current?.querySelectorAll<HTMLElement>('[data-part]') ?? [])].find((one) => one.dataset.part === pickedPart)
    row?.scrollIntoView?.({ block: 'nearest' })
  }, [pickedPart])
  /** 물성마다 「그대로 풀면 틀리는 것」 — 파트 줄 · 물성 줄의 ⚠ 와 툴팁. */
  const problems = materials.map((_, index) => materialProblems(converted?.[index]))

  /** 조건 묶음 하나 — 줄을 누르면 창이 뜬다(창을 띄운 채 3D 에서 적용 대상을 지정한다). */
  const groupBranch = (group: { key: string; label: string; items: ConditionItem[] }) => (
    <Branch key={group.key} title={group.label} count={group.items.length}>
      <ul className="space-y-0.5">
        {group.items.map((item, index) => {
          // 기구 칸(③)은 무엇을 무엇에 잇는가 — 조인트는 「기준 → 움직이는 파트 · 좌표계」.
          const where = isMechanismKey(group.key) ? mechanismSummary(group.key, item) : targetOf(item)
          const open = editing?.group === group.key && editing.index === index
          return (
            <li key={index}>
              <button
                type="button"
                className={`hover:bg-muted flex w-full items-center gap-2 rounded px-2 py-1 text-left ${open ? 'bg-muted' : ''}`}
                onClick={() => onOpenItem(group.key, index)}
                title={`${String(item.name ?? item.type ?? '')} — ${where || '대상 미지정'}`}
              >
                {/* 이름이 먼저 — 대상(「접촉면 → 대상면」)이 먼저 줄고, 전체는 툴팁. */}
                <span className="max-w-[60%] shrink-0 truncate">{String(item.name ?? item.type ?? '')}</span>
                <span
                  className={`ml-auto min-w-0 shrink truncate text-xs ${where && !where.includes('?') ? 'text-muted-foreground' : 'text-amber-700 dark:text-amber-400'}`}
                >
                  {where || '대상 미지정'}
                </span>
              </button>
            </li>
          )
        })}
      </ul>
    </Branch>
  )
  const analysisRow = (
    <button
      type="button"
      className={`hover:bg-muted flex w-full items-center gap-2 rounded px-1 py-1 text-left font-medium ${editing?.group === 'analysis' ? 'bg-muted' : ''}`}
      onClick={onOpenAnalysis}
    >
      해석 설정
      <span className="text-muted-foreground ml-auto truncate text-xs font-normal">{analysis}</span>
    </button>
  )
  const inCase = caseName !== undefined
  const caseGroups = groups.filter((group) => CASE_GROUPS.has(group.key))

  return (
    <div className="space-y-2">
      <p className="font-medium">모델 구성</p>
      {inCase && <p className="text-muted-foreground px-1 text-xs font-medium">공유 — 모든 케이스</p>}

      <Branch title="파트" count={bodies?.length ?? 0}>
        {bodies === null && !bodiesError && <Skeleton className="h-16 w-full" />}
        {bodiesError && (
          <p className="text-muted-foreground px-1 text-xs">
            파트 목록을 불러오지 못했습니다. ‘도면’ 탭에서 도면을 확인하십시오.
          </p>
        )}
        <ul ref={partsRef} className="space-y-0.5" aria-label="파트 목록">
          {(bodies ?? []).map((body) => {
            const on = materialsOn(materials, body.name)
            const open = selected?.kind === 'part' && selected.name === body.name
            const summary = settingSummary(settingOf(settings, body.name))
            const material = on.length === 0 ? '미지정' : on.length > 1 ? '물성 중복' : nameOf(materials[on[0]])
            const warned = on.length === 1 ? problems[on[0]] : []
            const isHidden = hidden.includes(body.name)
            return (
              <li key={body.name} data-part={body.name}>
                {/* 고른 파트는 테두리까지 — 3D 에서 바디를 누르면 어느 줄인지 바로 보이고, 옆의 눈 단추로 숨긴다. */}
                <div className={`flex items-center gap-0.5 rounded ${open ? 'ring-primary/50 bg-primary/5 ring-1' : ''}`}>
                  {/* **이름이 먼저다** — 설정 · 물성 이름이 먼저 줄고, 다 보려면 툴팁(줄 전체). */}
                  <button
                    type="button"
                    aria-expanded={open}
                    title={[body.name, summary, `물성 ${material}`, ...warned, isHidden ? '숨김' : ''].filter(Boolean).join(' · ')}
                    className={`hover:bg-muted flex min-w-0 flex-1 items-center gap-2 rounded px-2 py-1 text-left ${open ? 'bg-muted' : ''} ${isHidden ? 'opacity-50' : ''}`}
                    onClick={() => onSelect(open ? null : { kind: 'part', name: body.name })}
                  >
                    <Swatch color={on.length ? materialColor(on[0]) : UNASSIGNED_COLOR} />
                    <span className="max-w-[70%] shrink-0 truncate">{body.name}</span>
                    {single && <span className="text-muted-foreground shrink-0 text-xs">단일 파트</span>}
                    {summary && (
                      <span className="text-muted-foreground min-w-0 shrink truncate rounded border px-1 text-[10px]">{summary}</span>
                    )}
                    <span
                      className={`ml-auto min-w-0 shrink truncate text-xs ${on.length === 1 && warned.length === 0 ? 'text-muted-foreground' : 'text-amber-700 dark:text-amber-400'}`}
                    >
                      {warned.length > 0 && <span aria-label="물성 경고">⚠ </span>}
                      {material}
                    </span>
                  </button>
                  {onToggleHidden && !single && (
                    <button
                      type="button"
                      aria-label={`${isHidden ? '보이기' : '숨기기'}: ${body.name}`}
                      aria-pressed={isHidden}
                      title={isHidden ? '3D에 다시 표시합니다.' : '3D에서 숨깁니다. 숨긴 파트는 선택되지 않습니다.'}
                      className="text-muted-foreground hover:text-foreground shrink-0 rounded p-1"
                      onClick={() => onToggleHidden(body.name)}
                    >
                      {isHidden ? <EyeOff className="size-3.5" /> : <Eye className="size-3.5" />}
                    </button>
                  )}
                </div>
                {open && (
                  <div className="mt-1 mb-2 ml-4 space-y-2 border-l pl-3">
                    {on.length > 1 && (
                      <p className="text-xs text-amber-700 dark:text-amber-400">
                        물성이 둘 이상 지정되어 있습니다. 하나를 선택하십시오. 이 상태로는 저장할 수 없습니다.
                      </p>
                    )}
                    {materials.length === 0 ? (
                      <div className="space-y-1">
                        <p className="text-muted-foreground text-xs">추가된 물성이 없습니다.</p>
                        <Button size="sm" variant="outline" onClick={onPickMaterials}>
                          물성 선택
                        </Button>
                      </div>
                    ) : (
                      <div role="radiogroup" aria-label={`${body.name} 물성`} className="space-y-0.5">
                        {[null, ...materials.map((_, index) => index)].map((index) => {
                          const checked = index === null ? on.length === 0 : on.length === 1 && on[0] === index
                          return (
                            <button
                              key={index ?? 'none'}
                              type="button"
                              role="radio"
                              aria-checked={checked}
                              className={`flex w-full items-center gap-2 rounded border px-2 py-0.5 text-left text-xs ${
                                checked ? 'border-primary bg-accent' : 'hover:bg-accent/50 border-transparent'
                              }`}
                              onClick={() => onAssign(body.name, index)}
                            >
                              <Swatch color={index === null ? UNASSIGNED_COLOR : materialColor(index)} />
                              {index === null ? '미지정' : nameOf(materials[index])}
                            </button>
                          )
                        })}
                      </div>
                    )}
                    {/* 부피를 함께 표시한다 — 이름이 비슷할 때 구분 근거가 된다. */}
                    {body.volume !== undefined && (
                      <p className="text-muted-foreground text-xs">
                        부피 {Math.round(body.volume).toLocaleString()} mm³
                      </p>
                    )}
                    {onOpenSettings && (
                      <Button size="sm" variant="outline" className="h-7 text-xs" onClick={onOpenSettings}>
                        파트별 설정 (거동, 표현, 메시)
                      </Button>
                    )}
                  </div>
                )}
              </li>
            )
          })}
        </ul>
        {hidden.length > 0 && onShowAll && (
          <button type="button" className="text-muted-foreground hover:text-foreground px-2 py-0.5 text-xs underline" onClick={onShowAll}>
            숨긴 파트 {hidden.length}개 모두 보이기
          </button>
        )}
      </Branch>

      <Branch title="물성" count={materials.length}>
        {materials.length === 0 && (
          <div className="space-y-1 px-1">
            <p className="text-muted-foreground text-xs">추가된 물성이 없습니다.</p>
            <Button size="sm" variant="outline" onClick={onPickMaterials}>
              물성 선택
            </Button>
          </div>
        )}
        <ul className="space-y-0.5">
          {materials.map((material, index) => {
            const ref = (material.ref ?? {}) as Record<string, unknown>
            const where = appliedTo(material)
            const open = selected?.kind === 'library' && selected.index === index
            const 고른덱 = material.deck_formats ?? []
            const 가능한덱 = (decks[String(ref.material_id ?? '')] ?? []).filter((one) => one.ready)
            return (
              <li key={index}>
                <button
                  type="button"
                  aria-expanded={open}
                  className={`hover:bg-muted flex w-full items-center gap-2 rounded px-2 py-1 text-left ${open ? 'bg-muted' : ''}`}
                  onClick={() => onSelect(open ? null : { kind: 'library', index })}
                  title={nameOf(material)}
                >
                  <Swatch color={materialColor(index)} />
                  <span className="min-w-0 truncate">{nameOf(material)}</span>
                  {problems[index].length > 0 && (
                    <span className="shrink-0 text-xs text-amber-700 dark:text-amber-400" aria-label="물성 경고" title={problems[index].join(' · ')}>
                      ⚠
                    </span>
                  )}
                  <span className="text-muted-foreground ml-auto shrink-0 text-xs">
                    {where.includes(ALL_BODIES) && !single ? '전체 파트' : `파트 ${where.length}`}
                    {고른덱.length > 0 && ` · 덱 ${고른덱.length}`}
                  </span>
                </button>
                {open && (
                  <div className="mt-1 mb-2 ml-4 space-y-2 border-l pl-3 text-xs">
                    <p className="text-muted-foreground">{[ref.code, ref.source].filter(Boolean).join(' · ')}</p>
                    {/*
                      **무엇이 실리는지 본다** — 내보낼 단위계로 바꾼 값. 원본(payload)도 함께 나간다. 고를 때만
                      보이면 담은 뒤에 탄성계수가 빠진 것을 알 길이 없다.
                    */}
                    <div className="space-y-1" aria-label={`${nameOf(material)} 물성값`}>
                      <p className="text-muted-foreground">내보낼 단위계로 변환한 값입니다. 원본 값도 함께 전달됩니다.</p>
                      {convertedError ? (
                        <p className="text-amber-700 dark:text-amber-400">물성값을 불러오지 못했습니다: {convertedError.message}</p>
                      ) : converted === null ? (
                        <Skeleton className="h-12 w-full" />
                      ) : converted[index] ? (
                        <MaterialProperties converted={converted[index]} temperature={materialTemperature} />
                      ) : (
                        <p className="text-amber-700 dark:text-amber-400">⚠ 물성값이 없습니다. 물성을 다시 선택하십시오.</p>
                      )}
                      {!dictionary && (
                        <p className="text-amber-700 dark:text-amber-400">
                          ⚠ 물성 사전을 받지 못해 등록 재료의 항목에 표준 열쇠가 없습니다. 해석 쪽이 탄성계수 등을 알아보지 못할 수 있습니다. MatNexus 연결을 확인하십시오.
                        </p>
                      )}
                    </div>
                    <p>
                      <span className="text-muted-foreground">적용 파트 </span>
                      {where.length === 0 ? '없음. 파트 목록에서 지정하십시오.' : where.join(', ')}
                    </p>
                    {가능한덱.length > 0 && (
                      <div className="space-y-1">
                        <Label className="text-xs">솔버 덱 포함</Label>
                        <p className="text-muted-foreground">
                          중립 물성은 그대로 전달되며, 선택한 덱이 함께 추가됩니다.
                        </p>
                        <div className="flex flex-wrap gap-1">
                          {가능한덱.map((one) => {
                            const 선택됨 = 고른덱.includes(one.key)
                            return (
                              <button
                                key={one.key}
                                type="button"
                                aria-pressed={선택됨}
                                className={`rounded border px-2 py-0.5 ${
                                  선택됨 ? 'border-primary bg-accent' : 'text-muted-foreground'
                                }`}
                                onClick={() =>
                                  onMaterialChange(index, {
                                    deck_formats: 선택됨 ? 고른덱.filter((x) => x !== one.key) : [...고른덱, one.key],
                                  })
                                }
                              >
                                {one.key}
                              </button>
                            )
                          })}
                        </div>
                      </div>
                    )}
                    <PlasticEditor material={material} enabled={inCases} onChange={(patch) => onMaterialChange(index, patch)} />
                    <Button size="sm" variant="ghost" onClick={() => onRemoveMaterial(index)}>
                      물성 제외
                    </Button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      </Branch>

      <Branch title="선택 그룹" count={names.length}>
        {names.length === 0 && (
          <p className="text-muted-foreground px-1 text-xs">리본의 ‘선택 그룹’ 또는 3D 선택으로 생성합니다.</p>
        )}
        <ul className="space-y-0.5">
          {names.map((one, index) => {
            const open = selected?.kind === 'selection' && selected.index === index
            /** 좌표만 쓰는 규칙이 있나 — DOE 로 치수가 바뀌면 딴 형상을 집을 수 있다. */
            const fragile = hasCoordinateOnlyRule(one.select ?? {})
            // 어느 조건이 이 그룹을 쓰나 — 지우기 전에 보여야 한다.
            const users = groups.flatMap((group) =>
              group.items
                .filter((item) => [item.on, item.source, item.target].includes(one.name))
                .map((item) => String(item.name ?? item.type ?? group.label)),
            )
            return (
              <li key={one.name}>
                <button
                  type="button"
                  aria-expanded={open}
                  className={`hover:bg-muted flex w-full items-center gap-2 rounded px-2 py-1 text-left ${open ? 'bg-muted' : ''}`}
                  onClick={() => onSelect(open ? null : { kind: 'selection', index })}
                  title={one.name}
                >
                  <span className="min-w-0 truncate">{one.name}</span>
                  {fragile && (
                    <span className="shrink-0 text-xs text-amber-700 dark:text-amber-400" title="좌표 기준 규칙">
                      ⚠
                    </span>
                  )}
                  <span className="text-muted-foreground ml-auto shrink-0 text-xs">{one.entity}</span>
                </button>
                {open && (
                  <div className="mt-1 mb-2 ml-4 space-y-2 border-l pl-3 text-xs">
                    <p className="text-muted-foreground">
                      좌표가 아닌 <strong>선택 규칙</strong>으로 저장되므로 치수가 변경되어도 같은 형상을
                      가리킵니다.
                    </p>
                    {/* 3D 에 비춘 수 — 0 이면 지금 형상에서 아무것도 안 집는다(규칙을 다시 볼 자리). */}
                    <p>
                      <span className="text-muted-foreground">현재 형상에서 </span>
                      {selectionCount === null || selectionCount === undefined ? (
                        <span className="text-muted-foreground">확인 중…</span>
                      ) : selectionCount === 0 ? (
                        <span className="text-amber-700 dark:text-amber-400">0개 (가리키는 형상이 없습니다)</span>
                      ) : (
                        `${selectionCount}개 (3D에 표시)`
                      )}
                    </p>
                    {fragile && (
                      <p className="rounded border border-amber-300 bg-amber-50 p-1 text-amber-800 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-300">
                        ⚠ 좌표만 사용하는 규칙이 포함된 그룹입니다. DOE로 치수가 변경되면 다른 형상이 선택될 수 있습니다.
                        삭제 후 다시 선택하면 방향 기준 규칙이 기본으로 적용됩니다.
                      </p>
                    )}
                    {/* 여럿을 묶은 그룹은 규칙들의 합이다 — 몇 개를 묶었는지 먼저 말한다. */}
                    {Array.isArray((one.select as { any?: unknown[] }).any) && (
                      <p>
                        <span className="text-muted-foreground">선택 규칙 </span>
                        {(one.select as { any: unknown[] }).any.length}개의 합
                      </p>
                    )}
                    <pre className="bg-muted overflow-x-auto rounded p-2">{JSON.stringify(one.select ?? {}, null, 2)}</pre>
                    <p>
                      <span className="text-muted-foreground">사용하는 조건 </span>
                      {users.length === 0 ? '없음' : users.join(', ')}
                    </p>
                    <Button size="sm" variant="ghost" onClick={() => onRemoveSelection(index)}>
                      선택 그룹 삭제
                    </Button>
                  </div>
                )}
              </li>
            )
          })}
        </ul>
      </Branch>

      <Branch title="좌표계" count={frames.length}>
        {frames.length === 0 && (
          <p className="text-muted-foreground px-1 text-xs">리본의 ‘좌표계’ 또는 도면 편집기에서 생성합니다. 좌표계가 없으면 전역 좌표계가 사용됩니다.</p>
        )}
        <ul className="space-y-0.5">
          {frames.map((one) =>
            one.source === 'cad' ? (
              // 도면의 좌표계는 **도면 편집기에서** 고친다 — 여기서 고치면 버전이 안 남는다.
              <li key={`cad-${one.name}`} className="flex items-center gap-2 px-2 py-1" title="도면 편집기의 ‘좌표계’에서 수정합니다.">
                <span className="truncate">{one.name}</span>
                <span className="text-muted-foreground ml-auto shrink-0 text-xs">도면</span>
              </li>
            ) : (
              <li key={`cond-${one.index}`}>
                <button
                  type="button"
                  className="hover:bg-muted flex w-full items-center gap-2 rounded px-2 py-1 text-left"
                  onClick={() => onOpenFrame?.(one.index)}
                >
                  <span className="truncate">{one.name}</span>
                  <span className="text-muted-foreground ml-auto shrink-0 text-xs">{one.on ? `‘${one.on}’ 면` : '원점·회전'}</span>
                </button>
              </li>
            ),
          )}
        </ul>
      </Branch>

      {curves && (
        <Branch title="곡선" count={curves.length}>
          {curves.length === 0 && (
            <p className="text-muted-foreground px-1 text-xs">
              리본의 ‘곡선’ 또는 하중 창의 ‘표를 곡선으로 저장’으로 생성합니다. 조화 응답의 주파수별 배율과 가속도 PSD가 표 대신 곡선을 가리킬 수 있습니다.
            </p>
          )}
          <ul className="space-y-0.5">
            {curves.map((one, index) => {
              const warn = curveProblems(one).length > 0
              return (
                <li key={`${one.name}-${index}`}>
                  <button
                    type="button"
                    className="hover:bg-muted flex w-full items-center gap-2 rounded px-2 py-1 text-left"
                    onClick={() => onOpenCurve?.(index)}
                  >
                    <span className="truncate">{one.name}</span>
                    <span className={`ml-auto shrink-0 text-xs ${warn ? 'text-amber-700 dark:text-amber-400' : 'text-muted-foreground'}`}>
                      {warn ? '⚠ ' : ''}
                      {curveSummary(one)}
                    </span>
                  </button>
                </li>
              )
            })}
          </ul>
        </Branch>
      )}

      {inCase ? (
        <>
          {groups.filter((group) => !CASE_GROUPS.has(group.key)).map(groupBranch)}
          <div className="space-y-2 border-t pt-2" aria-label="고른 해석 케이스">
            <p className="text-muted-foreground px-1 text-xs font-medium">케이스 ‘{caseName}’</p>
            {analysisRow}
            {caseGroups.map(groupBranch)}
          </div>
        </>
      ) : (
        <>
          {groups.map(groupBranch)}
          {analysisRow}
        </>
      )}
    </div>
  )
}

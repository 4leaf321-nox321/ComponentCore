import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'

import { ConditionsPanel } from '@/modules/conditions/ConditionsPanel'
import { MECHANISM_SPEC } from '@/modules/conditions/mechanism.testdata'

/**
 * 3D 대신 단추 몇 개 — 면 둘 · 점 · 바디를 찍는 것만 흉내 낸다. 누를 때 Ctrl · Shift 를
 * 함께 누르면(`fireEvent.click(단추, { ctrlKey: true })`) 뷰어처럼 그 키를 넘긴다.
 */
/** 뷰어가 받은 거르개 — 「켠 것 하나만」 을 시험이 볼 수 있게 내놓는다. */
let lastKinds: Record<string, boolean> | undefined
/** 3D 가 받은 파트 색 · 강조 — 트리에서 지정한 것이 3D 에도 보이는지 본다. */
let lastColors: Record<string, number> | undefined
let lastEmphasis: string | null | undefined
/** 3D 에 표시한 것 — 담은 것에 번호가 붙는지 본다. */
let lastMarks: { labels: { text: string }[]; faces: unknown[] } | undefined
/** 3D 가 받은 단면 · 투시. */
let lastSection: { axis: string; at: number; flip?: boolean } | null | undefined
let lastXray: boolean | undefined
let lastHidden: string[] | undefined
vi.mock('@/shared/viewer/PickViewer', () => ({
  default: ({
    onMeasure,
    onBoxSelect,
    measureKinds,
    measureMarks,
    partColors,
    emphasis,
    section,
    xray,
    hiddenParts,
  }: {
    onMeasure?: (pick: unknown, modifiers: { ctrl: boolean; shift: boolean }) => void
    onBoxSelect?: (picks: unknown[], modifiers: { ctrl: boolean; shift: boolean }) => void
    measureKinds?: Record<string, boolean>
    measureMarks?: { labels: { text: string }[]; faces: unknown[] }
    partColors?: Record<string, number>
    emphasis?: string | null
    section?: { axis: string; at: number; flip?: boolean } | null
    xray?: boolean
    hiddenParts?: string[]
  }) => {
    lastHidden = hiddenParts
    lastSection = section
    lastXray = xray
    lastKinds = measureKinds
    lastColors = partColors
    lastEmphasis = emphasis
    lastMarks = measureMarks
    const keys = (e: React.MouseEvent) => ({ ctrl: e.ctrlKey || e.metaKey, shift: e.shiftKey })
    return (
      <div>
        <button onClick={(e) => onMeasure?.({ kind: 'face', face: { index: 0, center: [0, 0, 0], normal: [0, 0, -1] } }, keys(e))}>
          면 찍기
        </button>
        <button onClick={(e) => onMeasure?.({ kind: 'face', face: { index: 1, center: [5, 0, 9], normal: [0, 0, 1] } }, keys(e))}>
          다른 면 찍기
        </button>
        <button onClick={(e) => onMeasure?.({ kind: 'face', face: { index: 2, center: [40, 0, 5] } }, keys(e))}>
          옆면 찍기
        </button>
        <button onClick={(e) => onMeasure?.({ kind: 'point', at: [1, 2, 3] }, keys(e))}>점 찍기</button>
        <button onClick={(e) => onMeasure?.({ kind: 'body', name: '기둥' }, keys(e))}>바디 찍기</button>
        {/* Shift + 끌기 — 사각형 안의 두 면(아래 · 위). */}
        <button
          onClick={() =>
            onBoxSelect?.(
              [
                { kind: 'face', face: { index: 0, center: [0, 0, 0] } },
                { kind: 'face', face: { index: 1, center: [5, 0, 9] } },
              ],
              { ctrl: false, shift: true },
            )
          }
        >
          사각형 선택
        </button>
      </div>
    )
  },
}))
/** 면 둘 — 트리에서 고른 그룹을 3D 에 비출 때 서버가 푼 줄과 짝지을 것. */
const MESH_FACES = [
  { index: 0, kind: 'plane', center: [0, 0, 0], normal: [0, 0, -1], area: 1, vertices: [0, 0, 0, 1, 0, 0, 1, 1, 0], triangles: [0, 1, 2] },
  { index: 1, kind: 'plane', center: [5, 0, 9], normal: [0, 0, 1], area: 1, vertices: [5, 0, 9, 6, 0, 9, 6, 1, 9], triangles: [0, 1, 2] },
]
vi.mock('@/modules/cad/useRecipeMesh', () => ({
  useRecipeMesh: () => ({ mesh: { bbox: { min: [0, 0, 0], max: [1, 1, 1] }, faces: MESH_FACES, edges: [] }, problems: [] }),
}))

const SCHEMA = {
  schema_version: 1,
  units: { system: 'mm_n_tonne' },
  // **닫히는 계만** 고를 수 있다 — 낱낱이 적게 두면 `mm·kg·s·N` 같은 조합이 새어 든다.
  unit_systems: [
    { key: 'mm_n_tonne', label: 'mm · tonne · s (힘 N · 응력 MPa)', stress: 'MPa', mass: 'tonne' },
    { key: 'si', label: 'SI — m · kg · s (힘 N · 응력 Pa)', stress: 'Pa', mass: 'kg' },
  ],
  analysis: { properties: { type: { enum: ['modal', 'static'] }, modes: { type: 'integer' } } },
  groups: {
    constraints: {
      label: '구속',
      types: ['fixed_support', 'displacement'],
      fields: { name: {}, type: { enum: ['fixed_support', 'displacement'] }, on: {}, cs: { type: 'string' }, x: { anyOf: [{ type: 'number' }, { type: 'null' }] } },
      required: [],
    },
    loads: {
      label: '하중',
      types: ['pressure', 'bolt_pretension', 'standard_earth_gravity'],
      fields: {
        name: {},
        type: { enum: ['pressure', 'bolt_pretension', 'standard_earth_gravity'] },
        // 중력은 대상이 없다 — 서버 사양표처럼 `on` 은 쓰는 종류만.
        on: { only_for: ['pressure', 'bolt_pretension'] },
        magnitude: { anyOf: [{ type: 'number' }] },
        unit: { type: 'string' },
      },
      required: [],
    },
    contacts: { label: '접촉', types: ['bonded'], fields: { name: {}, type: { enum: ['bonded'] }, source: {}, target: {} }, required: [] },
    // 초기 온도는 바디에만 — 받는 것은 서버 사양표(`accepts`)가 정한다.
    initial: {
      label: '초기조건',
      types: ['temperature'],
      fields: { type: { enum: ['temperature'] }, on: {}, value: { anyOf: [{ type: 'number' }] } },
      required: [],
      accepts: { temperature: [{ entity: 'body' }] },
    },
    mesh_hints: { label: '메시 힌트', types: [], fields: { on: {}, element_size: { anyOf: [{ type: 'number' }] } }, required: [] },
  },
  entities: ['face', 'edge', 'vertex', 'body'],
}

/** 서버의 사양표 — 곡선 시험은 곡선이 있는 것으로 바꿔 끼운다(`CURVE_SCHEMA`). */
let schemaNow: unknown = SCHEMA

const CANDIDATES = {
  picked: { kind: 'plane' },
  candidates: [
    { label: 'bottom 면', select: { what: 'faces', role: 'bottom' }, matches: 1, stable: true },
    { label: '좌표에 가장 가까운 면', select: { what: 'faces', near: [0, 0, 0], limit: 1 }, matches: 1, stable: false },
  ],
}
/** 다른 자리(윗면)를 찍으면 다른 후보가 온다 — 여럿을 묶는 시험이 쓴다. */
const TOP_CANDIDATES = {
  picked: { kind: 'plane' },
  candidates: [
    { label: 'top 면', select: { what: 'faces', role: 'top' }, matches: 1, stable: true },
    { label: '좌표에 가장 가까운 면', select: { what: 'faces', near: [5, 0, 9], limit: 1 }, matches: 1, stable: false },
  ],
}
/** 옆면 — 역할(side)은 넷에 맞고, 하나에 맞는 것은 좌표 기준과 방향 기준. 좌표 기준이 **앞에** 있다. */
const SIDE_CANDIDATES = {
  picked: { kind: 'plane' },
  candidates: [
    { label: 'side 면', select: { what: 'faces', role: 'side' }, matches: 4, stable: true },
    { label: '좌표에 가장 가까운 면', select: { what: 'faces', near: [40, 0, 5], limit: 1 }, matches: 1, stable: false },
    {
      label: '+X 방향 평면 중 이 면',
      select: { what: 'faces', kind: 'plane', normal: [1, 0, 0], near: [40, 0, 5], limit: 1 },
      matches: 1,
      stable: true,
    },
  ],
}

const RECIPE = { params: {}, nodes: [] }

/** 가짜 물성 — MatNexus 가 주는 모양 그대로(단위가 값에 붙어 있다). */
const MATERIALS = {
  fallback: false,
  items: [
    {
      code: 'M-000123',
      id: '8f0e',
      name: 'SPCC 1.2t',
      alias: '냉연강판',
      family: '강판',
      category: '냉연',
      grade: 'SPCC',
      density: 7850,
      density_unit: 'kg/m^3',
      poisson_ratio: 0.3,
      declared_count: 1,
      source: 'matnexus',
      // **서버가 환산해 준다** — 화면은 제 손으로 계산하지 않는다(환산표가 두 벌이 되면
      // 어느 날 어긋나고, 그때 보여 준 값과 내보낸 값이 달라진다). 206 GPa → 206000 MPa.
      converted: {
        system: 'mm_n_tonne',
        density: 7.85e-9,
        density_unit: 'tonne/mm3',
        properties: [
          {
            item: '탄성계수',
            unit: 'MPa',
            points: [
              { temperature_C: 22, value: 206000 },
              { temperature_C: 400, value: 170000 },
            ],
          },
        ],
      },
      payload: {
        code: 'M-000123',
        declared_properties: [
          {
            item: '탄성계수',
            si_unit: 'Pa',
            points: [
              { temperature_C: 22, value_si: 2.06e11 },
              { temperature_C: 400, value_si: 1.7e11 },
            ],
          },
        ],
      },
    },
  ],
}

MATERIALS.items.push({
  ...MATERIALS.items[0],
  code: 'M-000124',
  id: '9a1b',
  name: 'AL6061-T6',
  alias: '알루미늄 6061',
  family: '비철',
  category: '알루미늄',
  grade: '6061-T6',
})

/** 서버가 내보낼 단위계로 바꾼 값(`/materials/converted`) — 화면은 그리기만 한다. */
const FULL = {
  system: 'mm_n_tonne',
  density: 7.85e-9,
  density_unit: 'tonne/mm3',
  poisson_ratio: 0.3,
  properties: [
    {
      item: '탄성계수',
      key: 'mechanical.youngs_modulus',
      unit: 'MPa',
      points: [
        { temperature_C: 22, value: 206000 },
        { temperature_C: 400, value: 170000 },
      ],
    },
  ],
}
const NO_MODULUS = {
  system: 'mm_n_tonne',
  density: 2.7e-9,
  density_unit: 'tonne/mm3',
  poisson_ratio: 0.33,
  properties: [{ item: '비열', unit: 'mJ/(tonne.K)', points: [{ temperature_C: null, value: 9e8 }] }],
  missing_structural: ['탄성계수'],
}

/** 받는 쪽 능력표의 복사본 — 케이스 탭의 대상 솔버 목록(판이 있으면 함께). */
const CAPABILITIES = {
  tables: [
    { solver: 'calculix', version: null, receiver_version: 'v0.36.0' },
    { solver: 'ansys', version: '2025 R2', receiver_version: 'v0.36.0' },
  ],
  fetched_at: '2026-11-27T00:00:00Z',
}

/** 쪽(族) · 갈래 — 탐색기가 좁혀 들어갈 두 칸. 개수는 그쪽이 세어 준다. */
const CLASSES = { fallback: false, items: [{ family: '강판', category: '냉연', count: 1 }] }

/** 조립의 바디 둘 — 물성이 붙을 자리. 단품이면 「전체」 하나뿐이라 칸이 안 뜬다. */
const BODIES = {
  items: [
    { name: '바닥판', volume: 38400, step_product: 'body_1' },
    { name: '기둥', volume: 9425, step_product: 'body_2' },
  ],
}

vi.mock('@/shared/api/client', async () => {
  const actual = await vi.importActual<Record<string, unknown>>('@/shared/api/client')
  return {
    ...actual,
    api: {
      get: vi.fn(async (path: string) =>
        // **분류와 목록은 다른 길이다** — 탐색기의 첫 두 칸이 분류에서 나온다.
        path.startsWith('/materials/classifications')
          ? CLASSES
          : path.startsWith('/materials')
            ? MATERIALS
            : path.startsWith('/cad/conditions/capabilities')
              ? CAPABILITIES
              : schemaNow,
      ),
      // 바디 목록과 셀렉터 후보는 **다른 길**이다 — 물성이 어디에 붙는지가 바디에서 나온다.
      post: vi.fn(async (path: string, body?: { pick?: { point?: number[] }; picks?: { point: number[] }[] }) => {
        if (path.startsWith('/cad/recipe/bodies')) return BODIES
        // 담아 둔 물성의 내보낼 값 — 첫째는 다 있고, 둘째는 탄성계수가 빠졌다(트리가 ⚠ 로 알린다).
        if (path.startsWith('/materials/converted')) {
          const { payloads } = body as unknown as { payloads: unknown[] }
          return { system: 'mm_n_tonne', dictionary: true, items: payloads.map((_, index) => (index === 0 ? FULL : NO_MODULUS)) }
        }
        // 좌표계 — 서버가 지금 치수로 푼 축(화면은 그리기만 한다).
        if (path.startsWith('/cad/conditions/frames')) return { items: [], missing: [] }
        // 식 알림 — 풀리지 않는 식만(서버가 헤아린다).
        if (path.startsWith('/cad/conditions/notes')) {
          const { conditions, solver } = body as unknown as { conditions: { constraints?: { x?: unknown }[] }; solver?: string }
          const broken = (conditions.constraints ?? []).some((one) => String(one.x ?? '').includes('없는것'))
          // 대상 솔버의 능력표 — 서버가 거른다(받지 않는 항목은 경고, 그 하중의 창을 여는 자리와 함께).
          const refused =
            solver === 'ansys'
              ? [{ where: '압력 ‘당김’', level: 'warn', text: '대상 솔버 ‘ansys’의 정적 구조 해석에서 받지 않습니다(해석 쪽 능력표).', open: { kind: 'item', group: 'loads', index: 1 } }]
              : []
          return { items: [...(broken ? [{ where: '구속 「밀기」 X 변위량', level: 'warn', text: "식 '=없는것': 모르는 이름 '없는것'" }] : []), ...refused] }
        }
        // 선택 그룹을 지금 형상에서 푼다 — 바닥 면 하나.
        if (path.startsWith('/cad/recipe/find')) return { what: 'faces', total: 1, items: [{ index: 0, center: [0, 0, 0] }] }
        const answer = (point?: number[]) =>
          point?.[0] === 5 ? TOP_CANDIDATES : point?.[0] === 40 ? SIDE_CANDIDATES : CANDIDATES
        // 여럿을 한 번에(사각형 선택) — 같은 순서로.
        if (body?.picks) return { items: body.picks.map((one) => answer(one.point)) }
        return answer(body?.pick?.point)
      }),
      put: vi.fn(async () => ({ conditions: {} })),
    },
  }
})

async function panel(onSave = vi.fn()) {
  render(<ConditionsPanel recipe={RECIPE} value={null} onSave={onSave} />)
  await waitFor(() => screen.getByText('면 찍기'))
  return onSave
}

/** 리본의 「조건 저장」 — 저장된 한 벌을 돌려준다. */
async function save(onSave: ReturnType<typeof vi.fn>) {
  fireEvent.click(screen.getByRole('button', { name: '조건 저장' }))
  await waitFor(() => expect(onSave).toHaveBeenCalled())
  return onSave.mock.calls[onSave.mock.calls.length - 1][0]
}

/** 3D 를 선택해 선택 그룹을 만든다 — 규칙(`rule`, 후보의 순번)을 바꿀 수도 있다. */
async function makeGroup(pick: string, name: string, rule?: string) {
  fireEvent.click(screen.getByText(pick))
  await waitFor(() => screen.getByRole('dialog', { name: '선택 그룹 추가' }))
  await waitFor(() => screen.getByLabelText('1번 선택 규칙'))
  if (rule) fireEvent.change(screen.getByLabelText('1번 선택 규칙'), { target: { value: rule } })
  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: name } })
  fireEvent.click(screen.getByRole('button', { name: '생성' }))
}

test('선택하면 좌표가 아니라 **선택 규칙**으로 되돌려 주고, 그것이 선택 그룹이 된다', async () => {
  const calls = vi.mocked((await import('@/shared/api/client')).api.post)
  await panel()

  fireEvent.click(screen.getByText('면 찍기'))
  // 창 없이 3D 를 선택하면 「선택 그룹 추가」 창이 열린다.
  await waitFor(() => screen.getByRole('dialog', { name: '선택 그룹 추가' }))
  const asked = calls.mock.calls.filter((one) => String(one[0]).includes('selectors'))
  expect((asked[asked.length - 1][1] as { pick: unknown }).pick).toEqual({ what: 'faces', point: [0, 0, 0], index: 0 })
  // 후보마다 「지금 몇 개에 맞나」 가 보여야 한다 — 하나만 집을지 부류 전부를 집을지 고른다.
  await waitFor(() => screen.getByRole('option', { name: 'bottom 면 (현재 1개)' }))
  // 좌표만 쓰는 규칙은 **치수 변경에 취약하다고** 적혀 있다.
  expect(screen.getByRole('option', { name: '좌표에 가장 가까운 면 (현재 1개, 치수 변경에 취약)' })).toBeInTheDocument()

  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: '바닥' } })
  fireEvent.click(screen.getByRole('button', { name: '생성' }))

  // 트리에 생기고 펼쳐진다 — 셀렉터가 그대로 보인다(좌표가 아니라 「아래쪽 면」 이 저장된다).
  await waitFor(() => screen.getByText(/"role": "bottom"/))
  // 트리의 선택 그룹 줄 — 이름과 종류(face). 파트 「바닥판」 과 헷갈리지 않게 끝까지 맞춘다.
  expect(screen.getByRole('button', { name: /^바닥\s*face$/ })).toBeInTheDocument()
})

test('트리에서 선택 그룹을 누르면 **3D 에 비추고**, 지금 몇 개를 집는지 적는다', async () => {
  await panel()
  await makeGroup('면 찍기', '바닥')
  // 만들자마자 트리에서 펼쳐진다 — 그 그룹이 3D 에 비친다.
  await waitFor(() => screen.getByText('1개 (3D에 표시)'))
  expect(lastMarks?.faces).toHaveLength(1)

  // 접으면 비추지 않는다.
  fireEvent.click(screen.getByRole('button', { name: /^바닥\s*face$/ }))
  await waitFor(() => expect(lastMarks).toBeUndefined())
  // 다시 펼치면 다시 비춘다.
  fireEvent.click(screen.getByRole('button', { name: /^바닥\s*face$/ }))
  await waitFor(() => expect(lastMarks?.faces).toHaveLength(1))
})

test('**Ctrl · Shift** 로 여럿을 한 그룹에 담고, 그 합으로 저장한다', async () => {
  const onSave = await panel()
  // 리본의 「선택 그룹」 으로 연다.
  fireEvent.click(screen.getByRole('button', { name: '선택 그룹' }))
  await waitFor(() => screen.getByRole('dialog', { name: '선택 그룹 추가' }))

  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => screen.getByLabelText('1번 선택 규칙'))
  // Ctrl 은 더한다.
  fireEvent.click(screen.getByText('다른 면 찍기'), { ctrlKey: true })
  await waitFor(() => screen.getByLabelText('2번 선택 규칙'))
  // Shift 도 더한다 — 이미 담긴 것은 그대로.
  fireEvent.click(screen.getByText('면 찍기'), { shiftKey: true })
  expect(screen.queryByLabelText('3번 선택 규칙')).toBeNull()
  // Ctrl 로 담긴 것을 다시 누르면 뺀다.
  fireEvent.click(screen.getByText('면 찍기'), { ctrlKey: true })
  await waitFor(() => expect(screen.queryByLabelText('2번 선택 규칙')).toBeNull())
  // Shift 로 다시 더한다.
  fireEvent.click(screen.getByText('면 찍기'), { shiftKey: true })
  await waitFor(() => screen.getByLabelText('2번 선택 규칙'))
  // 3D 에 번호가 붙는다 — 목록의 몇 번이 어디인지.
  expect(lastMarks?.labels.map((one) => one.text)).toEqual(['1', '2'])

  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: '윗면과 바닥' } })
  fireEvent.click(screen.getByRole('button', { name: '생성' }))
  // 트리가 「선택 규칙 2 개의 합」 이라고 말한다(숫자와 말만 그 줄의 제 글자다).
  await waitFor(() => screen.getByText(/^2개의 합$/))

  const saved = await save(onSave)
  // **규칙 하나로는 이 모음을 말할 수 없다** — 고른 것마다의 규칙의 합이다.
  expect(saved.named_selections).toEqual([
    {
      name: '윗면과 바닥',
      entity: 'face',
      select: { any: [{ what: 'faces', role: 'top' }, { what: 'faces', role: 'bottom' }] },
    },
  ])
})

test('**Shift + 끌기**(사각형)로 고른 것들을 더하고, 규칙은 서버에 한 번에 묻는다', async () => {
  const calls = vi.mocked((await import('@/shared/api/client')).api.post)
  const onSave = await panel()
  // 하나를 먼저 고른 뒤 사각형으로 더한다 — 이미 담긴 것(아래 면)은 한 번만.
  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => screen.getByLabelText('1번 선택 규칙'))
  const before = calls.mock.calls.length

  fireEvent.click(screen.getByText('사각형 선택'))
  await waitFor(() => screen.getByLabelText('2번 선택 규칙'))
  expect(screen.queryByLabelText('3번 선택 규칙')).toBeNull()
  // 도면을 고른 수만큼 다시 만들지 않는다 — 묻는 것은 한 번, 새로 담을 것만.
  const asked = calls.mock.calls.slice(before).filter((one) => String(one[0]).includes('selectors'))
  expect(asked).toHaveLength(1)
  // 누른 면의 **번호도** 보낸다 — 중심이 같은 두 면(판 윗면 · 그 위 블록의 아랫면)을 가른다.
  expect((asked[0][1] as { picks: unknown[] }).picks).toEqual([{ what: 'faces', point: [5, 0, 9], index: 1 }])

  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: '위아래' } })
  fireEvent.click(screen.getByRole('button', { name: '생성' }))
  await waitFor(() => screen.getByText(/^2개의 합$/))
  expect((await save(onSave)).named_selections[0].select).toEqual({
    any: [{ what: 'faces', role: 'bottom' }, { what: 'faces', role: 'top' }],
  })
})

test('좌표만 쓰는 규칙은 **기본이 아니고**, 고르면 경고한다 — DOE 에서 딴 면을 집는다', async () => {
  const onSave = await panel()
  fireEvent.click(screen.getByText('옆면 찍기'))
  await waitFor(() => screen.getByLabelText('1번 선택 규칙'))
  // 좌표 기준이 앞에 있어도 **방향으로 거른 규칙**이 기본이다.
  expect(screen.getByLabelText('1번 선택 규칙')).toHaveValue('2')
  expect(screen.queryByText(/좌표 기준 규칙이 포함되어 있습니다/)).toBeNull()

  fireEvent.change(screen.getByLabelText('1번 선택 규칙'), { target: { value: '1' } })
  await waitFor(() => screen.getByText(/좌표 기준 규칙이 포함되어 있습니다/))
  fireEvent.change(screen.getByLabelText('1번 선택 규칙'), { target: { value: '2' } })

  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: '+X 옆면' } })
  fireEvent.click(screen.getByRole('button', { name: '생성' }))
  await waitFor(() => screen.getByText(/"normal"/))
  expect((await save(onSave)).named_selections[0].select).toEqual({
    what: 'faces',
    kind: 'plane',
    normal: [1, 0, 0],
    near: [40, 0, 5],
    limit: 1,
  })
})

test('아무 키 없이 선택하면 **새로 고른다**', async () => {
  await panel()
  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => screen.getByRole('option', { name: 'bottom 면 (현재 1개)' }))
  fireEvent.click(screen.getByText('다른 면 찍기'))
  await waitFor(() => screen.getByRole('option', { name: 'top 면 (현재 1개)' }))
  expect(screen.queryByLabelText('2번 선택 규칙')).toBeNull()
})

test('리본에서 조건을 추가하면 **창**이 뜨고, 확인해야 한 벌에 들어간다', async () => {
  const onSave = await panel()
  await makeGroup('면 찍기', '바닥')
  await waitFor(() => screen.getByText(/"role": "bottom"/))

  // 도면 편집기와 같이 **더하는 것은 리본**이다.
  fireEvent.click(screen.getByRole('button', { name: '구속' }))
  await waitFor(() => screen.getByRole('dialog', { name: '구속 추가' }))
  // 첫 선택 그룹을 가리킨 채 생긴다 — 빈 칸으로 두면 저장에서 막힌다.
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  const saved = await save(onSave)
  expect(saved.named_selections).toEqual([
    { name: '바닥', entity: 'face', select: { what: 'faces', role: 'bottom' } },
  ])
  expect(saved.constraints).toHaveLength(1)
  expect(saved.constraints[0].on).toBe('바닥')
  expect(saved.constraints[0].type).toBe('fixed_support')
})

test('창을 취소하면 아무것도 더해지지 않는다', async () => {
  const onSave = await panel()
  fireEvent.click(screen.getByRole('button', { name: '하중' }))
  await waitFor(() => screen.getByRole('dialog', { name: '하중 추가' }))
  fireEvent.click(screen.getByRole('button', { name: '취소' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  expect((await save(onSave)).loads).toHaveLength(0)
})

test('꼭짓점을 선택하면 꼭짓점 그룹이 된다 — 점 · 엣지 · 면 · 바디를 모두 선택한다', async () => {
  const onSave = await panel()
  await makeGroup('점 찍기', '측정점')
  await waitFor(() => screen.getByText(/"role": "bottom"/))
  expect((await save(onSave)).named_selections[0].entity).toBe('vertex')
})

test('같은 이름을 두 번 사용하면 거절한다 — 조건이 어느 것을 가리킬지 알 수 없다', async () => {
  await panel()
  await makeGroup('면 찍기', '바닥')
  // 다른 규칙(「좌표에 가장 가까운 면」)에 같은 이름을 붙인다.
  await makeGroup('면 찍기', '바닥', '1')
  await waitFor(() => screen.getByText(/이미 존재합니다/))
})

test('같은 자리를 다시 선택하면 **선택 그룹을 새로 만들지 않는다**', async () => {
  const onSave = await panel()
  await makeGroup('면 찍기', '바닥')
  await waitFor(() => screen.getByText(/"role": "bottom"/))

  // 조건마다 같은 면을 가리키는 일이 흔하다 — 그때마다 그룹이 늘면 목록을 못 읽는다.
  fireEvent.click(screen.getByRole('button', { name: '하중' }))
  await waitFor(() => screen.getByRole('dialog', { name: '하중 추가' }))
  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => screen.getByText(/‘바닥’이\(가\) 이미 존재하므로/))
  fireEvent.click(screen.getByRole('button', { name: '적용 대상으로 지정' }))
  fireEvent.click(screen.getByRole('button', { name: '확인' }))

  const saved = await save(onSave)
  expect(saved.named_selections).toHaveLength(1)
  expect(saved.loads[0].on).toBe('바닥')
})

/** 리본의 「물성」 단추로 탐색기를 연다. */
async function openPicker() {
  fireEvent.click(screen.getByRole('button', { name: '물성' }))
  await waitFor(() => screen.getByRole('heading', { name: '물성 선택' }))
  await waitFor(() => screen.getByText('SPCC 1.2t'))
}

/** 트리에서 파트를 펼쳐 물성 하나를 지정한다. */
async function assign(part: string, material: string) {
  if (!screen.queryByRole('radiogroup', { name: `${part} 물성` })) {
    fireEvent.click(screen.getByRole('button', { name: new RegExp(`^${part}`) }))
  }
  const group = await waitFor(() => screen.getByRole('radiogroup', { name: `${part} 물성` }))
  fireEvent.click(within(group).getByRole('radio', { name: material }))
}

test('물성은 MatNexus 에서 선택하여 **payload 전체**가 실린다', async () => {
  const onSave = await panel()

  await openPicker()
  // **줄을 누르면 담긴다** — 작은 확인란을 겨눌 필요가 없다.
  fireEvent.click(screen.getByText('SPCC 1.2t'))
  // 구조를 그대로 펼친다 — 우리가 아는 항목만 보여 주면 없는 줄 안다.
  await waitFor(() => screen.getByText(/22 °C/))
  fireEvent.click(screen.getByRole('button', { name: '물성 추가 (1)' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  const saved = await save(onSave)
  expect(saved.materials).toHaveLength(1)
  expect(saved.materials[0].ref.code).toBe('M-000123')
  // **값을 해석하지 않는다** — 단위도 온도 표도 받은 그대로 실린다.
  expect(saved.materials[0].payload.declared_properties[0].si_unit).toBe('Pa')
  // 파트가 둘이라 **아직 어디에도 안 붙는다** — 어느 파트에 줄지는 사람이 트리에서 정한다.
  expect(saved.materials[0].apply_to).toEqual([])
})

test('여러 물성을 한 번에 담고, **트리에서 파트를 누르며** 지정한다', async () => {
  const onSave = await panel()

  await openPicker()
  fireEvent.click(screen.getByRole('checkbox', { name: '냉연강판 선택' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '알루미늄 6061 선택' }))
  fireEvent.click(screen.getByRole('button', { name: '물성 추가 (2)' }))

  // 담자마자 **비어 있는 첫 파트**가 펼쳐진다 — 담아만 두고 잊지 않게.
  await waitFor(() => screen.getByRole('radiogroup', { name: '바닥판 물성' }))
  expect(screen.getByRole('button', { name: /^기둥/ })).toHaveTextContent('미지정')

  await assign('바닥판', 'SPCC 1.2t')
  // 3D 에서도 보인다 — 지정한 파트는 그 물성의 색, 남은 파트는 회색, 고른 파트만 또렷하게.
  await waitFor(() => expect(lastColors).toEqual({ 바닥판: 0x3b82f6, 기둥: 0x9ca3af }))
  expect(lastEmphasis).toBe('바닥판')

  await assign('기둥', 'AL6061-T6')
  await waitFor(() => expect(lastColors).toEqual({ 바닥판: 0x3b82f6, 기둥: 0x10b981 }))

  const saved = await save(onSave)
  expect(saved.materials.map((one: { apply_to: string[] }) => one.apply_to)).toEqual([['바닥판'], ['기둥']])
})

test('트리에서 물성을 펼치면 **내보낼 값**이 보이고, 탄성계수가 빠진 물성은 ⚠ 로 알린다', async () => {
  const calls = vi.mocked((await import('@/shared/api/client')).api.post)
  calls.mockClear() // 앞 시험이 남긴 호출은 지운다(구현은 그대로)
  await panel()
  await openPicker()
  fireEvent.click(screen.getByRole('checkbox', { name: '냉연강판 선택' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '알루미늄 6061 선택' }))
  fireEvent.click(screen.getByRole('button', { name: '물성 추가 (2)' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  // 담아 둔 payload 를 내보낼 단위계로 — MatNexus 에 다시 묻지 않는다.
  await waitFor(() => expect(calls.mock.calls.some(([path]) => path === '/materials/converted')).toBe(true))
  const asked = [...calls.mock.calls].reverse().find(([path]) => path === '/materials/converted')![1] as { payloads: { code: string }[]; system: string }
  expect(asked.system).toBe('mm_n_tonne')
  expect(asked.payloads.map((one) => one.code)).toEqual(['M-000123', 'M-000123'])

  // 펼치지 않아도 ⚠ — 탄성계수가 빠진 물성(둘째)에만.
  const aluminium = await screen.findByTitle('AL6061-T6')
  await waitFor(() => expect(aluminium).toHaveTextContent('⚠'))
  expect(screen.getByTitle('SPCC 1.2t')).not.toHaveTextContent('⚠')

  fireEvent.click(screen.getByTitle('SPCC 1.2t'))
  const steel = await screen.findByLabelText('SPCC 1.2t 물성값')
  expect(steel).toHaveTextContent('7.8500e-9 tonne/mm3')
  expect(steel).toHaveTextContent('22 °C 206000 MPa · 400 °C 170000 MPa')
  // 환경 온도가 없으면 22 °C 기준 — 받는 쪽이 쓰는 값을 굵게.
  expect(within(steel).getByTitle('해석에 쓰는 값')).toHaveTextContent('22 °C 206000 MPa')
  expect(steel).toHaveTextContent('✓ 탄성계수, 푸아송비, 밀도가 모두 있습니다.')

  fireEvent.click(aluminium)
  const bare = await screen.findByLabelText('AL6061-T6 물성값')
  expect(bare).toHaveTextContent('⚠ 구조 해석에 필요한 항목 누락: 탄성계수')
  // 표준 열쇠가 없는 줄은 받는 쪽이 이름으로만 짐작한다.
  expect(bare).toHaveTextContent('열쇠 없음')
})

test('파트 하나에는 물성 하나 — 다른 물성을 고르면 먼저 것에서 빠진다', async () => {
  const onSave = await panel()
  await openPicker()
  fireEvent.click(screen.getByRole('checkbox', { name: '냉연강판 선택' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '알루미늄 6061 선택' }))
  fireEvent.click(screen.getByRole('button', { name: '물성 추가 (2)' }))
  await waitFor(() => screen.getByRole('radiogroup', { name: '바닥판 물성' }))

  await assign('바닥판', 'SPCC 1.2t')
  await assign('기둥', 'SPCC 1.2t')
  // 같은 재료를 두 파트에 — **한 번만 담고** 두 파트가 가리킨다(덱 번호도 하나다).
  await assign('바닥판', 'AL6061-T6')

  const saved = await save(onSave)
  // 둘이 한 파트를 가리키면 해석 쪽이 어느 것으로 풀지 모른다 — 서버도 막는 규칙이다.
  expect(saved.materials.map((one: { apply_to: string[] }) => one.apply_to)).toEqual([['기둥'], ['바닥판']])
})

test('선택 대상을 지정하면 **그 종류만** 선택된다', async () => {
  await panel()
  // 작은 것에서 큰 것으로 — 점 · 엣지 · 면 · 바디.
  expect(
    screen.getAllByRole('button', { name: /^(점|엣지|면|바디)$/ }).map((one) => one.textContent),
  ).toEqual(['점', '엣지', '면', '바디'])
  // 기본은 면 — 조건이 가장 많이 붙는 자리다.
  expect(lastKinds).toEqual({ point: false, edge: false, face: true, body: false })

  // **엣지를 고르려는데 점이 먼저 잡히던 것**이 이 거르개가 없어서였다.
  fireEvent.click(screen.getByRole('button', { name: '엣지' }))
  await waitFor(() => expect(lastKinds).toEqual({ point: false, edge: true, face: false, body: false }))

  // 바디는 면을 눌러 고르므로 면과 함께 켜면 안 된다 — 하나씩만 켜는 것이 그 문제도 푼다.
  fireEvent.click(screen.getByRole('button', { name: '바디' }))
  await waitFor(() => expect(lastKinds).toEqual({ point: false, edge: false, face: false, body: true }))
})

test('바디는 서버에 조회하지 않는다 — 이름이 곧 답이다', async () => {
  const calls = vi.mocked((await import('@/shared/api/client')).api.post)
  await panel()
  fireEvent.click(screen.getByRole('button', { name: '바디' }))
  const before = calls.mock.calls.length

  fireEvent.click(screen.getByText('바디 찍기'))
  await waitFor(() => screen.getByRole('option', { name: /바디 ‘기둥’/ }))
  // 면 · 엣지 · 점은 「이 자리를 무엇으로 부를까」 를 서버에 되묻지만, 바디는 그럴 것이 없다.
  expect(
    calls.mock.calls.slice(before).filter((one) => String(one[0]).includes('selectors')),
  ).toHaveLength(0)

  fireEvent.click(screen.getByRole('button', { name: '생성' }))
  await waitFor(() => screen.getByText(/"body": "기둥"/))
})

test('조건 창은 **3D 를 가리지 않는다** — 띄운 채 3D 를 선택한다', async () => {
  await panel()
  fireEvent.click(screen.getByRole('button', { name: '구속' }))
  await waitFor(() => screen.getByRole('dialog', { name: '구속 추가' }))

  // 막으로 덮는 모달이면 뒤가 가려져(aria-hidden) 3D 를 누를 수 없다 — 열고 닫기를
  // 되풀이하게 된다. 측정 창과 같이 **막 없는 창**이다.
  expect(screen.getByText('면 찍기')).toBeInTheDocument()
  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => within(screen.getByRole('dialog', { name: '구속 추가' })).getByLabelText('1번 선택 규칙'))
})

test('조건 창을 띄운 채 형상을 선택하면 **그 조건의 적용 대상**이 된다', async () => {
  const onSave = await panel()
  fireEvent.click(screen.getByRole('button', { name: '구속' }))
  await waitFor(() => screen.getByRole('dialog', { name: '구속 추가' }))

  // 그룹을 따로 만들고 조건으로 돌아가 목록에서 고르면 한 가지 일이 세 걸음이 된다.
  fireEvent.click(screen.getByText('면 찍기'))
  await waitFor(() => screen.getByLabelText('1번 선택 규칙'))
  fireEvent.change(screen.getByLabelText('그룹 이름'), { target: { value: '바닥' } })
  fireEvent.click(screen.getByRole('button', { name: '적용 대상으로 지정' }))

  // 창은 그대로 — 방금 지정한 결과를 그 자리에서 확인한다.
  await waitFor(() => expect(screen.queryByLabelText('1번 선택 규칙')).toBeNull())
  expect(screen.getByRole('dialog', { name: '구속 추가' })).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '확인' }))

  expect((await save(onSave)).constraints[0].on).toBe('바닥')
})

test('대상이 없는 하중(중력 · 가속도 PSD)은 3D 선택을 적용 대상으로 받지 않는다고 안내한다', async () => {
  await panel()
  fireEvent.click(screen.getByRole('button', { name: '하중' }))
  const dialog = await waitFor(() => screen.getByRole('dialog', { name: '하중 추가' }))
  expect(within(dialog).getByText(/3D에서 형상을 선택하면 적용 대상으로/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getAllByRole('combobox')[0])
  fireEvent.click(await screen.findByRole('option', { name: 'standard_earth_gravity' }))
  await waitFor(() => expect(within(dialog).queryByText(/3D에서 형상을 선택하면 적용 대상으로/)).toBeNull())
})

test('트리의 조건을 누르면 **수정 창**이 뜨고, 거기서 삭제한다', async () => {
  const onSave = await panel()
  fireEvent.click(screen.getByRole('button', { name: '하중' }))
  await waitFor(() => screen.getByRole('dialog', { name: '하중 추가' }))
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  // 가지 머리(「하중 1」)가 아니라 조건 줄 — 대상이 아직 없어 「대상 미지정」 이 붙는다.
  fireEvent.click(screen.getByRole('button', { name: /^하중 1\s*대상 미지정$/ }))
  await waitFor(() => screen.getByRole('dialog', { name: '하중 수정' }))
  fireEvent.click(screen.getByRole('button', { name: '삭제' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  expect((await save(onSave)).loads).toHaveLength(0)
})

test('초기조건은 **바디만** 가리킨다', async () => {
  const onSave = await panel()

  // 면 그룹 하나와 바디 그룹 하나를 만든다.
  await makeGroup('면 찍기', '바닥면')
  await waitFor(() => screen.getByText(/"role": "bottom"/))
  fireEvent.click(screen.getByRole('button', { name: '바디' }))
  await makeGroup('바디 찍기', '기둥몸')
  await waitFor(() => screen.getByText(/"body": "기둥"/))
  fireEvent.click(screen.getByRole('button', { name: '면' }))

  // **온도 · 속도 · 예응력은 몸 전체의 상태다** — 한 면에 걸 수 없다. 면 그룹을 고를 수
  // 있게 두면 해석 쪽에서야 「그 자리에 못 건다」 를 안다.
  // **바디 그룹이 기본으로 지정된다** — 면 그룹을 먼저 만들었는데도.
  fireEvent.click(screen.getByRole('button', { name: '초기조건' }))
  await waitFor(() => screen.getByRole('dialog', { name: '초기조건 추가' }))
  // 창이 떠 있는 동안 선택 대상은 바디뿐이다.
  expect(screen.getByRole('button', { name: '면' })).toBeDisabled()
  expect(lastKinds).toEqual({ point: false, edge: false, face: false, body: true })
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  // 닫으면 원래 선택 대상(면)으로 돌아간다.
  await waitFor(() => expect(lastKinds).toEqual({ point: false, edge: false, face: true, body: false }))

  expect((await save(onSave)).initial[0].on).toBe('기둥몸')
})


test('좌표계를 만들면 구속의 **「좌표계」 칸**에서 고른다 — 없으면 전역', async () => {
  const onSave = await panel()
  await makeGroup('면 찍기', '바닥')
  await waitFor(() => screen.getByText(/"role": "bottom"/))

  // 리본의 「좌표계」 — 선택 그룹의 면에 붙인다(원점 = 면 중심, Z = 법선).
  fireEvent.click(screen.getByRole('button', { name: '좌표계' }))
  await waitFor(() => screen.getByRole('dialog', { name: '좌표계 추가' }))
  fireEvent.change(screen.getByLabelText('이름'), { target: { value: '바닥 좌표' } })
  fireEvent.click(screen.getByRole('button', { name: '선택 그룹의 면' }))
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

  fireEvent.click(screen.getByRole('button', { name: '구속' }))
  await waitFor(() => screen.getByRole('dialog', { name: '구속 추가' }))
  // 「Cs」 가 아니라 「좌표계」 — 전역이 기본이고 만든 좌표계를 고른다.
  const cs = screen.getByLabelText('좌표계')
  expect(cs).toHaveValue('global')
  fireEvent.change(cs, { target: { value: '바닥 좌표' } })
  fireEvent.click(screen.getByRole('button', { name: '확인' }))

  const saved = await save(onSave)
  expect(saved.coordinate_systems).toEqual([{ name: '바닥 좌표', origin: [0, 0, 0], rotate: [0, 0, 0], on: '바닥' }])
  expect(saved.constraints[0].cs).toBe('바닥 좌표')
})

test('좌표계 이름이 겹치면 거절한다 — 조건이 어느 것을 가리킬지 알 수 없다', async () => {
  await panel()
  for (const _ of [1, 2]) {
    fireEvent.click(screen.getByRole('button', { name: '좌표계' }))
    await waitFor(() => screen.getByRole('dialog', { name: '좌표계 추가' }))
    fireEvent.change(screen.getByLabelText('이름'), { target: { value: '끝' } })
    fireEvent.click(screen.getByRole('button', { name: '확인' }))
  }
  await waitFor(() => screen.getByText(/사용할 수 없는 좌표계 이름입니다/))
})

test('**측정**을 켜면 3D 선택이 재는 데 쓰인다 — 선택 그룹을 만들지 않는다', async () => {
  await panel()
  fireEvent.click(screen.getByRole('button', { name: '측정' }))
  await waitFor(() => screen.getByRole('dialog', { name: /측정/ }))

  fireEvent.click(screen.getByText('점 찍기'))
  // 선택 그룹 창은 안 뜨고, 측정 창에 고른 것이 들어간다.
  expect(screen.queryByRole('dialog', { name: '선택 그룹 추가' })).toBeNull()
  await waitFor(() => screen.getByText('선택 항목 (1)'))
})


test('좌표계를 **화면에서** 지정한다 — 면을 누르면 원점은 그 자리, Z 는 면의 법선', async () => {
  const onSave = await panel()
  fireEvent.click(screen.getByRole('button', { name: '좌표계' }))
  await waitFor(() => screen.getByRole('dialog', { name: '좌표계 추가' }))
  fireEvent.click(screen.getByRole('button', { name: '면' , pressed: false }))
  // 면 고르기가 켜진 동안 3D 는 면만 잡는다.
  await waitFor(() => expect(lastKinds).toEqual({ point: false, edge: false, face: true }))
  fireEvent.click(screen.getByText('다른 면 찍기'))
  await waitFor(() => expect(screen.getByLabelText('원점 X')).toHaveValue('5'))
  expect(screen.getByLabelText('원점 Z')).toHaveValue('9')
  // 윗면(법선 +Z) — 이미 Z 가 위라 회전이 0 이다. 선택 그룹이 생기지는 않는다.
  expect(screen.getByLabelText('회전 X')).toHaveValue('0')
  expect(screen.queryByRole('dialog', { name: '선택 그룹 추가' })).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  expect((await save(onSave)).coordinate_systems[0].origin).toEqual([5, 0, 9])
})

test('좌표계 창을 띄우면 **확인 전에도** 그 좌표계의 축을 미리 그린다', async () => {
  const calls = vi.mocked((await import('@/shared/api/client')).api.post)
  await panel()
  fireEvent.click(screen.getByRole('button', { name: '좌표계' }))
  await waitFor(() => screen.getByRole('dialog', { name: '좌표계 추가' }))
  await waitFor(() => {
    const asked = calls.mock.calls.filter((one) => String(one[0]).includes('/cad/conditions/frames'))
    const last = asked[asked.length - 1]?.[1] as { conditions: { coordinate_systems: { name: string }[] } } | undefined
    expect(last?.conditions.coordinate_systems.map((one) => one.name)).toEqual(['좌표계 1'])
  })
})

test('새 조건은 **작업의 기본 내보내기 단위계**로 시작하고, 적힌 계가 다르면 알린다', async () => {
  const onSave = vi.fn()
  const { unmount } = render(<ConditionsPanel recipe={RECIPE} value={null} onSave={onSave} defaultSystem="si" />)
  await waitFor(() => screen.getByText('면 찍기'))
  expect(screen.getByLabelText('내보내기 단위계')).toHaveValue('si')
  expect(screen.queryByText(/작업의 기본 내보내기 단위계/)).toBeNull()
  // 아직 저장한 적 없는 조건이 기본 계로 시작한 것은 「고친 것」 이 아니다.
  expect(screen.getByRole('button', { name: '조건 저장' }).className).not.toContain('bg-primary')
  unmount()

  render(<ConditionsPanel recipe={RECIPE} value={{ units: { system: 'mm_n_tonne' } }} onSave={onSave} defaultSystem="si" />)
  await waitFor(() => screen.getByText('면 찍기'))
  expect(screen.getByLabelText('내보내기 단위계')).toHaveValue('mm_n_tonne')
  expect(screen.getByText(/작업의 기본 내보내기 단위계\(SI — m · kg · s/)).toBeInTheDocument()
})

test('값은 늘 **mm · N · t 로 적고**, 내보내기 단위계를 바꿔도 적어 둔 값은 그대로다', async () => {
  const onSave = vi.fn()
  const value = { units: { system: 'mm_n_tonne' }, loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1 }] }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={onSave} />)
  await waitFor(() => screen.getByText('면 찍기'))
  expect(screen.getByText(/^입력 /)).toBeInTheDocument()
  fireEvent.change(screen.getByLabelText('내보내기 단위계'), { target: { value: 'si' } })
  expect(screen.getByLabelText('내보내기 단위계')).toHaveValue('si')
  const saved = await save(onSave)
  // 옮기는 것은 점 파일을 만들 때(서버) — 여기서는 숫자가 그대로다.
  expect(saved.units.system).toBe('si')
  expect(saved.loads[0].magnitude).toBe(1)
})

test('풀리지 않는 식은 **고치는 중에** 알림으로 보인다', async () => {
  const value = { constraints: [{ name: '밀기', type: 'displacement', on: '바닥', x: '=없는것' }] }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
  await waitFor(() => expect(screen.getByRole('list', { name: '준비 점검' })).toHaveTextContent("모르는 이름 '없는것'"), { timeout: 2000 })
  expect(screen.getByRole('list', { name: '준비 점검' })).toHaveTextContent('구속 「밀기」 X 변위량')
})


test('준비 점검은 흩어진 ⚠ 를 한 자리에 모으고, 줄을 누르면 고칠 자리를 연다', async () => {
  const value = { loads: [{ name: '누름', type: 'pressure', on: '' }] }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
  await waitFor(() => screen.getByText('면 찍기'))
  const list = await screen.findByRole('list', { name: '준비 점검' })
  // 물성이 없는 파트(바디 목록이 오면) · 대상이 없는 하중.
  await waitFor(() => expect(list).toHaveTextContent('파트 ‘바닥판’ · 물성이 지정되지 않았습니다.'))
  expect(list).toHaveTextContent('하중 ‘누름’ · 적용 대상(선택 그룹)이 지정되지 않았습니다.')
  expect(screen.getByLabelText('준비 점검 패널')).toHaveTextContent(/⚠ 3/)
  fireEvent.click(within(list).getByRole('button', { name: /하중 ‘누름’/ }))
  expect(await screen.findByRole('dialog', { name: '하중 수정' })).toBeInTheDocument()
})

test('접촉 표시를 켜면 본딩 면은 붉게, 기타 접촉 면은 푸르게 3D 에 칠하고 범례에 센다', async () => {
  const face = (name: string, z: number) => ({ name, entity: 'face', select: { what: 'faces', normal: [0, 0, z] } })
  const value = {
    units: { system: 'mm_n_tonne' },
    named_selections: [face('아래', -1), face('위', 1)],
    contacts: [
      { name: '본딩', type: 'bonded', source: '아래', target: '위' },
      { name: '미끄럼', type: 'frictionless', source: '위', target: '아래' },
    ],
  }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
  await waitFor(() => screen.getByText('면 찍기'))
  expect(screen.queryByLabelText('접촉 범례')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /접촉 표시/ }))
  // 서버가 푼 줄은 늘 바닥 면 하나(index 0) — 그룹 넷이 다 그 면이라 푸른 둘 · 붉은 둘.
  await waitFor(() => expect((lastMarks?.faces ?? []).length).toBe(4))
  const colors = (lastMarks!.faces as { color?: number }[]).map((one) => one.color)
  expect(colors).toEqual([0x2563eb, 0x2563eb, 0xdc2626, 0xdc2626])
  expect(screen.getByLabelText('접촉 범례').textContent).toMatch(/본딩\(Tie\) 2면.*기타 접촉 2면/)
})


test('단면 · 투명 보기 — 형상 가운데에서 자르고, 축 · 위치 · 뒤집기를 3D 에 넘긴다', async () => {
  await panel()
  expect(lastSection ?? null).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: /^단면/ }))
  // 시험의 메시 경계상자는 0 ~ 1 — 가운데 0.5 에서 X 로 자른다.
  await waitFor(() => expect(lastSection).toEqual({ axis: 'x', at: 0.5 }))
  fireEvent.click(screen.getByRole('button', { name: 'Z' }))
  expect(lastSection).toEqual({ axis: 'z', at: 0.5 })
  fireEvent.change(screen.getByLabelText('단면 위치'), { target: { value: '0.25' } })
  fireEvent.click(screen.getByLabelText('뒤집기'))
  expect(lastSection).toEqual({ axis: 'z', at: 0.25, flip: true })
  fireEvent.click(screen.getByRole('button', { name: /^단면/ }))
  expect(lastSection).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: /^투명 보기/ }))
  expect(lastXray).toBe(true)
})


test('파트마다 숨기기 · 보이기 — 3D 에서 빼고, 트리에 표시하고, 한 번에 다시 보인다', async () => {
  await panel()
  await waitFor(() => screen.getByRole('button', { name: '숨기기: 기둥' }))
  expect(lastHidden).toEqual([])
  fireEvent.click(screen.getByRole('button', { name: '숨기기: 기둥' }))
  expect(lastHidden).toEqual(['기둥'])
  // 숨긴 파트는 보이기 단추로 바뀌고, 줄 툴팁에 「숨김」 이 붙는다.
  expect(screen.getByRole('button', { name: '보이기: 기둥' })).toBeInTheDocument()
  expect(screen.getByTitle(/^기둥 · .*숨김$/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '숨기기: 바닥판' }))
  expect(lastHidden).toEqual(['기둥', '바닥판'])
  fireEvent.click(screen.getByRole('button', { name: '숨긴 파트 2개 모두 보이기' }))
  expect(lastHidden).toEqual([])
})

test('3D 에서 바디를 누르면 트리에서 그 파트가 밝아지고, 그 자리의 눈 단추로 숨긴다', async () => {
  const scrolled: string[] = []
  const before = Element.prototype.scrollIntoView
  Element.prototype.scrollIntoView = function (this: Element) {
    scrolled.push((this as HTMLElement).dataset.part ?? '')
  }
  try {
    await panel()
    await waitFor(() => screen.getByRole('button', { name: '숨기기: 기둥' }))
    fireEvent.click(screen.getByRole('button', { name: '바디' }))
    fireEvent.click(screen.getByText('바디 찍기'))
    // 그 파트 줄이 펼쳐지고(밝아지고) 보이는 자리로 내려간다 — 3D 에서도 그 파트만 또렷하다.
    await waitFor(() => expect(screen.getByRole('button', { name: /^기둥/, expanded: true })).toBeInTheDocument())
    expect(scrolled).toContain('기둥')
    expect(lastEmphasis).toBe('기둥')
    const row = within(screen.getByRole('list', { name: '파트 목록' }))
      .getAllByRole('listitem')
      .find((one) => one.dataset.part === '기둥')!
    // 그 줄의 눈 단추로 바로 숨긴다.
    fireEvent.click(within(row).getByRole('button', { name: '숨기기: 기둥' }))
    expect(lastHidden).toEqual(['기둥'])
  } finally {
    Element.prototype.scrollIntoView = before
  }
})

test('트리의 줄은 이름이 먼저 — 다 보려면 툴팁(이름 · 설정 · 물성, 조건은 이름 — 대상)', async () => {
  const face = (name: string, z: number) => ({ name, entity: 'face', select: { what: 'faces', normal: [0, 0, z] } })
  const value = {
    units: { system: 'mm_n_tonne' },
    named_selections: [face('아래', -1), face('위', 1)],
    contacts: [{ name: '본딩', type: 'bonded', source: '아래', target: '위' }],
  }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
  await waitFor(() => screen.getByText('면 찍기'))
  expect(await screen.findByTitle('바닥판 · 물성 미지정')).toBeInTheDocument()
  expect(screen.getByTitle('본딩 — 아래 → 위')).toBeInTheDocument()
})

test('접촉을 고치는 창을 열면 그 접촉의 자리를 3D 에 — 접촉면은 붉게, 대상면은 푸르게', async () => {
  const face = (name: string, z: number) => ({ name, entity: 'face', select: { what: 'faces', normal: [0, 0, z] } })
  const value = {
    units: { system: 'mm_n_tonne' },
    named_selections: [face('아래', -1), face('위', 1)],
    contacts: [{ name: '본딩', type: 'bonded', source: '아래', target: '위' }],
  }
  render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
  await waitFor(() => screen.getByText('면 찍기'))
  fireEvent.click(await screen.findByTitle('본딩 — 아래 → 위'))
  // 서버가 푼 줄은 늘 바닥 면 하나 — 접촉면(붉게) · 대상면(푸르게)이 그 면에 겹친다.
  await waitFor(() => expect((lastMarks?.faces as { color?: number }[] | undefined)?.map((one) => one.color)).toEqual([0xdc2626, 0x2563eb]))
  expect(screen.getByLabelText('적용 대상 표시').textContent).toMatch(/접촉면\(Contact\).*대상면\(Target\)/)
})

/** 케이스 둘 — 「예압」 뒤에 「외력」. 공유 칸(선택 그룹 · 단위계)은 한 벌이다. */
const FIXED = { name: '바닥 고정', type: 'fixed_support', on: '바닥' }
const TWO_CASES = {
  schema_version: 2,
  units: { system: 'mm_n_tonne' },
  named_selections: [{ name: '바닥', entity: 'face', select: { what: 'faces', role: 'bottom' } }],
  contacts: [],
  cases: [
    {
      name: '예압',
      target: { solver: 'calculix' },
      analysis: { type: 'static' },
      constraints: [FIXED],
      loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1 }],
    },
    {
      name: '외력',
      depends_on: '예압',
      target: { solver: 'calculix' },
      analysis: { type: 'static' },
      constraints: [FIXED],
      loads: [
        { name: '무게', type: 'standard_earth_gravity' },
        { name: '당김', type: 'pressure', on: '바닥', magnitude: 2 },
      ],
    },
  ],
}

test('해석 케이스가 있는 조건(v2)은 케이스 탭으로 연다 — 탭마다 그 케이스를 그리고, 공유 칸은 한 벌이다', async () => {
  const onSave = vi.fn()
  render(<ConditionsPanel recipe={RECIPE} value={TWO_CASES} onSave={onSave} />)
  await waitFor(() => screen.getByText('면 찍기'))
  const tabs = screen.getByRole('tablist', { name: '해석 케이스 목록' })
  expect(within(tabs).getByRole('tab', { name: '예압' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.getByTitle(/^누름 — /)).toBeInTheDocument()
  expect(screen.queryByTitle(/^당김 — /)).toBeNull()
  expect(screen.getByText(/DOE로 내보낼 수 없습니다/)).toBeInTheDocument()
  // 트리는 공유와 그 케이스로 나뉜다 — 하중 · 해석 설정은 케이스 갈래, 선택 그룹 · 접촉은 공유.
  const branch = screen.getByLabelText('고른 해석 케이스')
  expect(branch).toHaveTextContent('케이스 ‘예압’')
  expect(within(branch).getByTitle(/^누름 — /)).toBeInTheDocument()
  expect(within(branch).getByRole('button', { name: /해석 설정/ })).toBeInTheDocument()
  expect(within(branch).queryByRole('button', { name: /^선택 그룹/ })).toBeNull()
  expect(within(branch).queryByRole('button', { name: /^접촉/ })).toBeNull()
  expect(screen.getByText('공유 — 모든 케이스')).toBeInTheDocument()

  fireEvent.click(within(tabs).getByRole('tab', { name: '↳ 외력' }))
  expect(screen.getByTitle(/^당김 — /)).toBeInTheDocument()
  expect(screen.queryByTitle(/^누름 — /)).toBeNull()
  expect(screen.getByText(/‘예압’의 끝 상태/)).toBeInTheDocument()
  expect(screen.getByLabelText('고른 해석 케이스')).toHaveTextContent('케이스 ‘외력’')
  // 공유 칸 — 어느 탭에서 바꿔도 한 벌의 것이다.
  fireEvent.change(screen.getByLabelText('내보내기 단위계'), { target: { value: 'si' } })

  // 이름을 바꾸면 그 케이스를 앞 케이스로 가리키던 것도 따라 바뀐다.
  fireEvent.click(within(tabs).getByRole('tab', { name: '예압' }))
  fireEvent.change(screen.getByLabelText('케이스 이름'), { target: { value: '조임' } })
  const out = await save(onSave)
  expect(out.schema_version).toBe(2)
  expect(out.units).toEqual({ system: 'si' })
  expect(out.cases.map((one: { name: string; depends_on?: string }) => [one.name, one.depends_on ?? ''])).toEqual([
    ['조임', ''],
    ['외력', '조임'],
  ])
  expect(out.cases[1].loads.map((one: { name: string }) => one.name)).toEqual(['무게', '당김'])
  // 맨 위의 케이스 칸은 없다 — 섞이면 서버가 막는다(어느 쪽이 그 케이스인지 모른다).
  for (const key of ['analysis', 'constraints', 'loads', 'initial']) expect(out).not.toHaveProperty(key)
})

test('이어지는 케이스는 해석 설정 · 구속 · 중력만 옮긴 사본이고, 뒤가 있는 케이스에는 더하지 않는다', async () => {
  const onSave = vi.fn()
  render(<ConditionsPanel recipe={RECIPE} value={TWO_CASES} onSave={onSave} />)
  await waitFor(() => screen.getByText('면 찍기'))
  const tabs = screen.getByRole('tablist', { name: '해석 케이스 목록' })
  // 「예압」 뒤에는 이미 「외력」 — 사슬만이라 더할 수 없고, 지울 수도 없다.
  expect(screen.getByRole('button', { name: '이어지는 케이스 추가' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '케이스 삭제' })).toBeDisabled()

  fireEvent.click(within(tabs).getByRole('tab', { name: '↳ 외력' }))
  fireEvent.click(screen.getByRole('button', { name: '이어지는 케이스 추가' }))
  expect(within(tabs).getByRole('tab', { name: '↳ 케이스 3' })).toHaveAttribute('aria-selected', 'true')
  expect(screen.getByTitle(/^무게 — /)).toBeInTheDocument()
  expect(screen.queryByTitle(/^당김 — /)).toBeNull()
  const out = await save(onSave)
  expect(out.cases[2]).toMatchObject({
    name: '케이스 3',
    depends_on: '외력',
    target: { solver: 'calculix' },
    analysis: { type: 'static' },
    constraints: [FIXED],
    loads: [{ name: '무게', type: 'standard_earth_gravity' }],
    initial: [],
  })

  // 막 더한 끝 케이스는 지울 수 있다 — 앞 케이스를 고른다.
  fireEvent.click(screen.getByRole('button', { name: '케이스 삭제' }))
  expect(within(tabs).queryByRole('tab', { name: '↳ 케이스 3' })).toBeNull()
  expect(within(tabs).getByRole('tab', { name: '↳ 외력' })).toHaveAttribute('aria-selected', 'true')
})

test('대상 솔버는 능력표의 솔버에서 고르고, 준비 점검이 그 솔버로 거른 알림을 보인다', async () => {
  const { api } = await import('@/shared/api/client')
  render(<ConditionsPanel recipe={RECIPE} value={TWO_CASES} onSave={vi.fn()} />)
  await waitFor(() => screen.getByText('면 찍기'))
  const tabs = screen.getByRole('tablist', { name: '해석 케이스 목록' })
  fireEvent.click(within(tabs).getByRole('tab', { name: '↳ 외력' }))
  const select = screen.getByLabelText('대상 솔버')
  await waitFor(() => expect(within(select).getByRole('option', { name: 'Ansys 2025 R2' })).toBeInTheDocument())
  expect(within(select).getAllByRole('option').map((one) => one.textContent)).toEqual(['작업의 솔버를 따름', 'CalculiX', 'Ansys 2025 R2'])
  fireEvent.change(select, { target: { value: 'ansys' } })
  // 고친 케이스의 대상 솔버를 실어 묻는다 — 받지 않는 하중이 경고로 뜬다.
  expect(await screen.findByText(/대상 솔버 ‘ansys’의 정적 구조 해석에서 받지 않습니다/, {}, { timeout: 3000 })).toBeInTheDocument()
  const asked = vi.mocked(api.post).mock.calls.filter(([path]) => String(path).startsWith('/cad/conditions/notes'))
  expect(asked.at(-1)?.[1]).toMatchObject({ solver: 'ansys' })
})

test('케이스가 없는 조건(v1)에는 탭이 없다 — 트리도 지금과 같다', async () => {
  await panel()
  expect(screen.queryByRole('tablist', { name: '해석 케이스 목록' })).toBeNull()
  expect(screen.queryByLabelText('고른 해석 케이스')).toBeNull()
  expect(screen.queryByText('공유 — 모든 케이스')).toBeNull()
})

/** 곡선이 있는 서버의 사양표 — 조화 응답의 압력이 주파수별 배율을 곡선으로 가리킬 수 있다. */
const CURVE_SCHEMA = {
  ...SCHEMA,
  analysis: { properties: { type: { enum: ['modal', 'static', 'harmonic'] } } },
  groups: {
    ...SCHEMA.groups,
    loads: {
      ...SCHEMA.groups.loads,
      fields: {
        ...SCHEMA.groups.loads.fields,
        frequency_table: {
          title: '주파수별 배율',
          only_for: ['pressure'],
          analysis_only: ['harmonic'],
          table: { columns: [{ title: '주파수', unit: 'Hz' }, { title: '배율' }] },
        },
        curve: { type: 'string', default: '', hidden: true, only_for: ['pressure'] },
      },
    },
  },
  curves: {
    label: '곡선',
    intro: '주파수 · 시간 · 단계에 따라 바뀌는 값을 이름 붙여 둡니다.',
    fields: {
      name: { title: '곡선 이름' },
      x: { title: '가로축', labels: { time: '시간', step: '단계', frequency: '주파수' } },
      unit: { title: '값의 단위' },
      interpolation: { title: '보간', labels: { linear: '선형', loglog: '로그-로그', step: '계단' } },
      points: { title: '점' },
      scale: { title: '배율' },
    },
    required: ['name', 'x'],
    uses: { pressure: { field: 'frequency_table', interpolation: 'linear', unit: '' } },
  },
}
const SWEEP = { name: '스윕', x: 'frequency', unit: '', interpolation: 'linear', points: [[10, 1], [100, 0.5]], scale: 1 }

describe('곡선', () => {
  beforeEach(() => {
    schemaNow = CURVE_SCHEMA
  })
  afterEach(() => {
    schemaNow = SCHEMA
  })

  test('곡선은 공유 — 트리 · 창에서 고치고, 이름을 바꾸면 모든 케이스의 하중이 따라간다. 쓰는 곡선은 지우지 못한다', async () => {
    const value = {
      ...TWO_CASES,
      curves: [SWEEP],
      cases: [
        { name: '가', analysis: { type: 'harmonic' }, loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1, curve: '스윕' }] },
        { name: '나', analysis: { type: 'harmonic' }, loads: [{ name: '당김', type: 'pressure', on: '바닥', magnitude: 2, curve: '스윕' }] },
      ],
    }
    const onSave = vi.fn()
    render(<ConditionsPanel recipe={RECIPE} value={value} onSave={onSave} />)
    await waitFor(() => screen.getByText('면 찍기'))
    // 공유 갈래의 「곡선」 — 케이스 갈래가 아니다.
    const row = screen.getByRole('button', { name: '스윕 주파수 · 선형 · 2점' })
    expect(within(screen.getByLabelText('고른 해석 케이스')).queryByText('스윕')).toBeNull()
    fireEvent.click(row)
    const dialog = await screen.findByRole('dialog', { name: '곡선 수정' })
    expect(within(dialog).getByLabelText('이 곡선을 쓰는 하중')).toHaveTextContent('케이스 ‘가’ · 하중 ‘누름’케이스 ‘나’ · 하중 ‘당김’')
    expect(within(dialog).getByRole('button', { name: '삭제' })).toBeDisabled()
    expect(within(dialog).getByRole('img', { name: /^점 그래프 — 2점/ })).toBeInTheDocument()
    expect(within(dialog).getByRole('button', { name: '주파수별 배율' })).toHaveAttribute('aria-pressed', 'true')
    fireEvent.change(within(dialog).getByLabelText('곡선 이름'), { target: { value: '스윕 2' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
    expect(screen.queryByRole('dialog', { name: '곡선 수정' })).toBeNull()
    const out = await save(onSave)
    expect(out.curves).toEqual([{ ...SWEEP, name: '스윕 2' }])
    expect(out.cases.map((one: { loads: { curve: string }[] }) => one.loads[0].curve)).toEqual(['스윕 2', '스윕 2'])
  })

  test('하중의 표를 곡선으로 저장하고, 리본에서 곡선을 더한다 — 점이 모자라면 준비 점검이 짚고 누르면 그 곡선을 연다', async () => {
    const value = {
      schema_version: 1,
      units: { system: 'mm_n_tonne' },
      named_selections: [{ name: '바닥', entity: 'face', select: { what: 'faces', role: 'bottom' } }],
      analysis: { type: 'harmonic' },
      loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1, frequency_table: [[10, 1], [100, 0.5]] }],
    }
    const onSave = vi.fn()
    render(<ConditionsPanel recipe={RECIPE} value={value} onSave={onSave} />)
    await waitFor(() => screen.getByText('면 찍기'))
    fireEvent.click(screen.getByTitle(/^누름 — /))
    const load = await screen.findByRole('dialog', { name: '하중 수정' })
    expect(within(load).getByRole('img', { name: /^주파수별 배율 그래프 — 2점/ })).toBeInTheDocument()
    fireEvent.click(within(load).getByRole('button', { name: '표를 곡선으로 저장' }))
    // 곡선은 곧바로 한 벌에 — 트리의 공유 갈래에 보인다. 하중은 그 곡선을 가리킨다.
    expect(screen.getByRole('button', { name: '누름 곡선 주파수 · 선형 · 2점' })).toBeInTheDocument()
    expect(within(load).getByRole('status')).toHaveTextContent('곡선 ‘누름 곡선’의 점을 씁니다')
    fireEvent.click(within(load).getByRole('button', { name: '확인' }))

    // 리본의 「곡선」 — 새 곡선은 점이 없다. 확인하면 준비 점검이 짚는다.
    fireEvent.click(screen.getByRole('button', { name: '곡선' }))
    const add = await screen.findByRole('dialog', { name: '곡선 추가' })
    expect(within(add).getByLabelText('곡선 이름')).toHaveValue('곡선 2')
    fireEvent.click(within(add).getByRole('button', { name: '확인' }))
    const checks = screen.getByRole('list', { name: '준비 점검' })
    fireEvent.click(within(checks).getByRole('button', { name: /곡선 ‘곡선 2’ · 점이 두 개 이상 필요합니다/ }))
    const fix = await screen.findByRole('dialog', { name: '곡선 수정' })
    fireEvent.change(within(fix).getByLabelText('점 붙여넣기'), { target: { value: '5\t0\n50\t1' } })
    fireEvent.click(within(fix).getByRole('button', { name: '확인' }))
    expect(screen.queryByRole('button', { name: /곡선 ‘곡선 2’/ })).toBeNull()

    const out = await save(onSave)
    expect(out.loads[0]).toMatchObject({ name: '누름', curve: '누름 곡선', frequency_table: null })
    expect(out.curves).toEqual([
      { name: '누름 곡선', x: 'frequency', interpolation: 'linear', unit: '', points: [[10, 1], [100, 0.5]], scale: 1 },
      { name: '곡선 2', x: 'frequency', unit: '', interpolation: 'linear', points: [[5, 0], [50, 1]], scale: 1 },
    ])
  })

  test('곡선 이름이 겹치면 확인을 막는다', async () => {
    const onSave = vi.fn()
    render(<ConditionsPanel recipe={RECIPE} value={{ curves: [SWEEP] }} onSave={onSave} />)
    await waitFor(() => screen.getByText('면 찍기'))
    fireEvent.click(screen.getByRole('button', { name: '곡선' }))
    const add = await screen.findByRole('dialog', { name: '곡선 추가' })
    fireEvent.change(within(add).getByLabelText('곡선 이름'), { target: { value: '스윕' } })
    fireEvent.click(within(add).getByRole('button', { name: '확인' }))
    expect(screen.getByText('‘스윕’ 곡선이 이미 존재합니다. 다른 이름을 입력하십시오.')).toBeInTheDocument()
    expect(screen.getByRole('dialog', { name: '곡선 추가' })).toBeInTheDocument()
  })
})

/** 하중 단계(②) 칸이 있는 사양표 — 서버처럼 ② 칸은 감춰 두고, 화면이 케이스에서만 연다. */
const STEP_SCHEMA = {
  ...SCHEMA,
  analysis: {
    properties: {
      type: { enum: ['modal', 'static'] },
      modes: { type: 'integer' },
      steps: { type: 'integer', title: '하중 단계 수', default: 1, only_for: ['static'] },
      load_steps: { title: '하중 단계', hidden: true, default: [], only_for: ['static'] },
    },
  },
  groups: {
    ...SCHEMA.groups,
    loads: {
      ...SCHEMA.groups.loads,
      fields: {
        ...SCHEMA.groups.loads.fields,
        time_table: {
          title: '시간별 배율',
          hidden: true,
          only_for: ['pressure'],
          analysis_only: ['static'],
          table: { columns: [{ title: '시간', unit: 's' }, { title: '배율' }] },
        },
        active_steps: { title: '적용 단계', hidden: true, default: [], only_for: ['pressure'], analysis_only: ['static'] },
      },
    },
  },
  curves: {
    label: '곡선',
    fields: { name: { type: 'string' }, x: { enum: ['time', 'step', 'frequency'] } },
    required: ['name', 'x'],
    uses: {},
    time_use: { field: 'time_table', interpolation: 'linear', unit: '', axes: ['time', 'step'] },
    time_loads: ['pressure'],
  },
}

describe('하중 단계', () => {
  beforeEach(() => {
    schemaNow = STEP_SCHEMA
  })
  afterEach(() => {
    schemaNow = SCHEMA
  })

  test('케이스가 없는 정적 조건은 「해석 케이스로 나누기」 로 케이스 하나가 되고, 그 케이스에서 하중 단계를 적는다', async () => {
    const onSave = vi.fn()
    const value = {
      units: { system: 'mm_n_tonne' },
      named_selections: [{ name: '바닥', entity: 'face', select: { what: 'faces', role: 'bottom' } }],
      analysis: { type: 'static' },
      constraints: [FIXED],
      loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1 }],
    }
    render(<ConditionsPanel recipe={RECIPE} value={value} onSave={onSave} />)
    await waitFor(() => screen.getByText('면 찍기'))
    fireEvent.click(screen.getAllByRole('button', { name: '해석 설정' })[0])
    const dialog = await screen.findByRole('dialog', { name: '해석 설정' })
    expect(within(dialog).queryByRole('button', { name: '단계 추가' })).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: '해석 케이스로 나누기' }))
    const tabs = screen.getByRole('tablist', { name: '해석 케이스 목록' })
    expect(within(tabs).getByRole('tab', { name: '케이스 1' })).toHaveAttribute('aria-selected', 'true')
    // 케이스에서는 v1 의 ‘하중 단계 수’ 대신 하중 단계 표다.
    expect(within(dialog).queryByLabelText('하중 단계 수')).toBeNull()
    fireEvent.click(within(dialog).getByRole('button', { name: '단계 추가' }))
    fireEvent.click(within(dialog).getByRole('button', { name: '단계 추가' }))
    fireEvent.change(within(dialog).getByLabelText('단계 2 이름'), { target: { value: '외력' } })
    fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
    // 케이스에서 하중 단계를 쓰면 해석 쪽이 받기 전에는 DOE 로 내보낼 수 없다고 미리 말한다.
    expect(screen.getByText(/해석 쪽\(SimEngBay\)이 받는 판부터 DOE로 내보낼 수 있습니다/)).toBeInTheDocument()

    // 하중 창 — 단계가 둘이면 거는 단계를 고른다(모두 고르면 모든 단계).
    fireEvent.click(screen.getByTitle(/^누름 — /))
    const load = await screen.findByRole('dialog', { name: '하중 수정' })
    const choice = within(load).getByRole('group', { name: '적용 단계' })
    expect(within(choice).getByLabelText('1. 단계 1')).toBeChecked()
    expect(within(choice).getByLabelText('2. 외력')).toBeChecked()
    fireEvent.click(within(choice).getByLabelText('1. 단계 1'))
    // 시간별 배율 표도 케이스의 정적에서 열린다.
    expect(within(load).getByText('시간별 배율')).toBeInTheDocument()
    fireEvent.click(within(load).getByRole('button', { name: '확인' }))

    const out = await save(onSave)
    expect(out.schema_version).toBe(2)
    expect(out).not.toHaveProperty('analysis')
    const [only] = out.cases
    expect(only.name).toBe('케이스 1')
    expect(only.analysis.load_steps).toEqual([{ name: '단계 1' }, { name: '외력' }])
    expect(only.loads[0].active_steps).toEqual([2])
  })

  test('케이스가 없는 조건에서는 하중 단계 · 적용 단계 칸을 내지 않는다', async () => {
    const value = {
      units: { system: 'mm_n_tonne' },
      named_selections: [{ name: '바닥', entity: 'face', select: { what: 'faces', role: 'bottom' } }],
      analysis: { type: 'static' },
      constraints: [FIXED],
      loads: [{ name: '누름', type: 'pressure', on: '바닥', magnitude: 1 }],
    }
    render(<ConditionsPanel recipe={RECIPE} value={value} onSave={vi.fn()} />)
    await waitFor(() => screen.getByText('면 찍기'))
    fireEvent.click(screen.getByTitle(/^누름 — /))
    const load = await screen.findByRole('dialog', { name: '하중 수정' })
    expect(within(load).queryByRole('group', { name: '적용 단계' })).toBeNull()
    expect(within(load).queryByText('시간별 배율')).toBeNull()
  })
})

describe('다물체 기구', () => {
  const MECH_SCHEMA = {
    ...SCHEMA,
    analysis: { properties: { type: { enum: ['modal', 'static', 'multibody'] }, end_time: { type: 'number' } } },
    mechanism: MECHANISM_SPEC,
  }
  /** 다물체 케이스 하나 — 좌표계 하나(원점)에 조인트를 건다. */
  const MECH = {
    schema_version: 2,
    units: { system: 'mm_n_tonne' },
    named_selections: [],
    coordinate_systems: [{ name: '축A', origin: [0, 0, 0] }],
    cases: [{ name: '돌리기', analysis: { type: 'multibody', end_time: 1 } }],
  }
  beforeEach(() => {
    schemaNow = MECH_SCHEMA
  })
  afterEach(() => {
    schemaNow = SCHEMA
  })

  test('다물체 케이스의 리본은 면 구속 · 접촉 대신 기구 칸을 더하고, 조인트는 공유 · 구동은 케이스에 들어간다', async () => {
    const onSave = vi.fn()
    render(<ConditionsPanel recipe={RECIPE} value={MECH} onSave={onSave} />)
    await waitFor(() => screen.getByText('면 찍기'))
    expect(screen.queryByRole('button', { name: '구속' })).toBeNull()
    expect(screen.queryByRole('button', { name: '접촉' })).toBeNull()
    expect(screen.getByRole('button', { name: '하중' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '조인트' }))
    const joint = await screen.findByRole('dialog', { name: '조인트 추가' })
    await waitFor(() => expect(within(joint).getByLabelText('움직이는 파트')).toHaveTextContent('기둥'))
    fireEvent.change(within(joint).getByLabelText('움직이는 파트'), { target: { value: '기둥' } })
    fireEvent.change(within(joint).getByLabelText('좌표계'), { target: { value: '축A' } })
    // 창을 연 동안 3D 에서는 잇는 파트가 또렷하다.
    await waitFor(() => expect(lastEmphasis).toBe('기둥'))
    fireEvent.click(within(joint).getByRole('button', { name: '확인' }))
    expect(screen.getByTitle(/^조인트 1 — ground → 기둥 · 축A/)).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '구동' }))
    const driver = await screen.findByRole('dialog', { name: '구동 추가' })
    fireEvent.change(within(driver).getByLabelText('조인트'), { target: { value: '조인트 1' } })
    fireEvent.change(within(driver).getByLabelText('단위'), { target: { value: 'rpm' } })
    fireEvent.click(within(driver).getByRole('button', { name: '확인' }))

    const out = await save(onSave)
    expect(out.joints).toEqual([{ name: '조인트 1', type: 'revolute', base: 'ground', action: '기둥', cs: '축A' }])
    expect(out).not.toHaveProperty('drivers')
    expect(out.cases[0].drivers).toEqual([{ name: '구동 1', kind: 'angular_velocity', joint: '조인트 1', unit: 'rpm' }])
  })
})

test('케이스가 없는 조건에서 다물체를 고르면 해석 케이스로 나누는 단추가 보인다', async () => {
  schemaNow = {
    ...SCHEMA,
    analysis: { properties: { type: { enum: ['modal', 'static', 'multibody'] }, end_time: { type: 'number' } } },
    mechanism: MECHANISM_SPEC,
  }
  try {
    render(<ConditionsPanel recipe={RECIPE} value={null} onSave={vi.fn()} />)
    await waitFor(() => screen.getByText('면 찍기'))
    fireEvent.click(screen.getAllByRole('button', { name: '해석 설정' })[0])
    const dialog = await screen.findByRole('dialog', { name: '해석 설정' })
    const type = within(dialog).getAllByRole('combobox')[0]
    fireEvent.click(type)
    fireEvent.click(await screen.findByRole('option', { name: /multibody/ }))
    expect(within(dialog).getByText(/다물체 동역학은 해석 케이스에서 지정합니다/)).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: '해석 케이스로 나누기' }))
    expect(within(screen.getByRole('tablist', { name: '해석 케이스 목록' })).getByRole('tab', { name: '케이스 1' })).toBeInTheDocument()
  } finally {
    schemaNow = SCHEMA
  }
})

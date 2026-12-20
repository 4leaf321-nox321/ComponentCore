import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import type { AutoProfile, AutoProfileBody } from '@/modules/autopipe/api'
import { ProfileDialog } from '@/modules/autopipe/ProfileDialog'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const BODY: AutoProfileBody = {
  factors: [
    { name: '두께', mode: 'range', start: 1, end: 3, steps: 3, value: null, values: [], bodies: [], resolution: null },
    { name: '재질', mode: 'material', values: ['알루미늄', '강'], bodies: ['전체'] },
  ],
  method: 'factorial',
  samples: 20,
  seed: 1,
  constraints: [],
  outputs: [],
}

const PROFILE = {
  id: 'p1',
  slug: 'bracket-doe',
  title: '브래킷',
  enabled: false,
  version: 2,
  current: { version: 2, body: BODY, content_sha256: 'a'.repeat(64), created_at: '2026-12-19T00:00:00Z' },
  points: 6,
  created_at: '2026-12-19T00:00:00Z',
  updated_at: '2026-12-19T00:00:00Z',
} as AutoProfile

/** 미리보기는 받은 내용이 처음과 같으면 같은 해시로 답한다. `saved` 에 저장 요청이 쌓인다. */
function open(profile: AutoProfile | null, warnings: string[] = []) {
  const previews: AutoProfileBody[] = []
  const saved: { method: string; body: Record<string, unknown> }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const body = JSON.parse(String(init?.body))
    if (String(input).endsWith('/preview')) {
      previews.push(body)
      if (body.factors.some((one: { values?: unknown[] }) => one.values?.includes('abc')))
        return json({ error: { code: 'AUTO-0002', message: '인자: 값 목록에 숫자가 아닌 값이 있습니다.' } }, 400)
      const same = JSON.stringify(body) === JSON.stringify(BODY)
      return json({ body, content_sha256: (same ? 'a' : 'c').repeat(64), points: 6, max_points: 200, max_samples: 500, warnings })
    }
    saved.push({ method: String(init?.method), body })
    return json(PROFILE, 201)
  })
  const onSaved = vi.fn()
  render(<ProfileDialog profile={profile} onClose={vi.fn()} onSaved={onSaved} />)
  return { previews, saved, onSaved }
}

const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } })

test('새 profile — 폼으로 변수 · 방법 · 제약식을 채워 만든다', async () => {
  const { saved, onSaved } = open(null)
  type('id', 'bracket-doe')
  type('제목', ' 브래킷 두께 탐색 ')
  type('변수 1 방식', 'list')
  type('변수 1 값 목록', '6, 8 10,')
  fireEvent.click(screen.getByRole('button', { name: '+ 변수 추가' }))
  // 빈 칸이 있으면 세지도 저장하지도 않는다.
  expect(screen.getByText('빈 입력란을 채우면 설계점 수를 계산합니다.')).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '저장' })).toBeDisabled()
  type('변수 2 이름', '길이')
  type('변수 2 시작', '50')
  type('변수 2 끝', '90')
  type('방법', 'lhs')
  type('표본 수', '12')
  fireEvent.click(screen.getByRole('button', { name: '+ 제약 추가' }))
  type('제약 1', '두께 < 길이')
  fireEvent.click(screen.getByRole('button', { name: '+ 제약 추가' }))
  expect(await screen.findByText(/설계점 6개 \(제약 적용 전\), 서버 상한 200개/)).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(onSaved).toHaveBeenCalled())
  expect(saved).toEqual([
    {
      method: 'POST',
      body: {
        slug: 'bracket-doe',
        title: '브래킷 두께 탐색',
        body: {
          factors: [
            { name: '두께', mode: 'list', values: [6, 8, 10] },
            { name: '길이', mode: 'range', start: 50, end: 90, steps: 3 },
          ],
          method: 'lhs',
          samples: 12,
          seed: 1,
          constraints: ['두께 < 길이'],
          outputs: [],
        },
      },
    },
  ])
})

test('손대지 않은 내용은 그대로 보내 판이 오르지 않는다 — 폼이 못 고치는 변수까지', async () => {
  const { previews, saved, onSaved } = open(PROFILE)
  expect(await screen.findByText(/현재 버전과 내용이 같습니다/)).toBeInTheDocument()
  expect(previews.at(-1)).toEqual(BODY)
  expect(screen.getByText(/알루미늄, 강 \(JSON에서만 수정할 수 있습니다\)/)).toBeInTheDocument()
  type('제목', '새 제목')
  fireEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(onSaved).toHaveBeenCalled())
  expect(saved).toEqual([{ method: 'PATCH', body: { title: '새 제목', body: BODY } }])
})

test('서버가 짚은 잘못과 상한 경고를 저장 전에 보인다', async () => {
  const { previews } = open(PROFILE, ['설계점 330개가 서버 상한 200개를 초과합니다.'])
  expect(await screen.findByText(/서버 상한 200개를 초과합니다/)).toBeInTheDocument()
  type('변수 1 방식', 'list')
  type('변수 1 값 목록', '6, abc')
  expect(await screen.findByText(/숫자가 아닌 값이 있습니다/)).toBeInTheDocument()
  expect(previews.at(-1)!.factors[0].values).toEqual([6, 'abc'])
  expect(screen.queryByText(/현재 버전과 내용이 같습니다/)).toBeNull()
})

test('변수를 빼면 남은 줄의 값이 제자리에 있다', () => {
  open({ ...PROFILE, current: { ...PROFILE.current, body: { ...BODY, factors: [{ name: 'a', mode: 'list', values: [1, 2] }, { name: 'b', mode: 'list', values: [3, 4] }] } } })
  fireEvent.click(screen.getByRole('button', { name: '변수 1 제거' }))
  expect(screen.getByLabelText('변수 1 이름')).toHaveValue('b')
  expect(screen.getByLabelText('변수 1 값 목록')).toHaveValue('3, 4')
})

test('JSON 으로 고쳐 폼으로 돌아온다 — 틀린 JSON 은 저장도 전환도 막는다', async () => {
  const { saved } = open(PROFILE)
  fireEvent.click(screen.getByRole('button', { name: 'JSON으로 편집' }))
  expect(JSON.parse((screen.getByLabelText('내용(JSON)') as HTMLTextAreaElement).value)).toEqual(BODY)
  type('내용(JSON)', '{ 틀린')
  expect(screen.getByText(/올바른 JSON 형식이 아닙니다/)).toBeInTheDocument()
  expect(screen.getByRole('button', { name: '저장' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '폼으로 편집' })).toBeDisabled()
  type('내용(JSON)', JSON.stringify({ factors: [{ name: '높이', value: 4 }, { name: '폭', mode: 'list', values: [1, 2] }], method: 'sobol' }))
  fireEvent.click(screen.getByRole('button', { name: '폼으로 편집' }))
  expect(screen.getByLabelText('변수 1 방식')).toHaveValue('fixed')
  expect(screen.getByLabelText('변수 1 값')).toHaveValue(4)
  expect(screen.getByLabelText('방법')).toHaveValue('sobol')
  // 빠진 칸은 서버의 기본값으로 채운다.
  expect(screen.getByLabelText('표본 수')).toHaveValue(20)
  expect(saved).toEqual([])
})

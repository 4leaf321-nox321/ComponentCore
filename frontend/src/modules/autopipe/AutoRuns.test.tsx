import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

import { AutoRuns } from '@/modules/autopipe/AutoRuns'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const RUN = {
  run_ref: 'r1',
  name: '브래킷 · bracket-doe',
  project: 'FAKE-TASK-001',
  revision: 'dv1',
  profile: 'bracket-doe@2',
  work_id: 'w1',
  work_name: '브래킷',
  state: 'failed',
  export_state: 'failed',
  detail: '30분 동안 내보내지 못했습니다. 마지막 오류: 막힘',
  points_total: 3,
  points_done: 2,
  points_failed: 1,
  created_at: '2026-12-20T00:00:00Z',
  exported_at: null,
  shared_at: null as string | null,
}

/** 목록 요청의 물음표 뒤를 적어 두고, `answer` 로 답한다. */
function serve(answer: (query: URLSearchParams) => unknown, post?: (url: string) => void) {
  const asked: URLSearchParams[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = new URL(String(input), 'http://test')
    if (init?.method === 'POST') {
      post?.(url.pathname)
      return json({ id: 'r1' })
    }
    if (url.pathname.endsWith('/auto/admin/runs')) {
      asked.push(url.searchParams)
      return json(answer(url.searchParams))
    }
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  render(
    <MemoryRouter>
      <AutoRuns />
    </MemoryRouter>,
  )
  return asked
}

test('엔진이 받는 상태 · 점 수 · 까닭을 보이고 이름은 DOE 화면으로 간다', async () => {
  serve(() => ({ items: [RUN], total: 1, limit: 20, offset: 0 }))
  const row = (await screen.findByRole('link', { name: '브래킷 · bracket-doe' })).closest('li')!
  expect(within(row).getByRole('link')).toHaveAttribute('href', '/doe/r1')
  expect(within(row).getByText('실패')).toBeInTheDocument()
  expect(within(row).getByText('과제 FAKE-TASK-001 · dv1')).toBeInTheDocument()
  expect(within(row).getByText('bracket-doe@2')).toBeInTheDocument()
  expect(within(row).getByText('설계점 2/3 (실패 1)')).toBeInTheDocument()
  expect(within(row).getByText(/마지막 오류: 막힘/)).toBeInTheDocument()
})

test('상태로 거르고 찾고 쪽을 넘긴다 — 거르개를 바꾸면 첫 쪽부터', async () => {
  const asked = serve((query) =>
    query.get('q')
      ? { items: [], total: 0, limit: 20, offset: 0 }
      : { items: [RUN], total: 45, limit: 20, offset: Number(query.get('offset')) },
  )
  expect(await screen.findByText(/45건 중 1–20/)).toBeInTheDocument()
  expect(asked.at(-1)!.get('state')).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: '다음' }))
  expect(await screen.findByText(/45건 중 21–40/)).toBeInTheDocument()

  const filters = screen.getByRole('group', { name: '상태 필터' })
  fireEvent.click(within(filters).getByRole('button', { name: '실패' }))
  await waitFor(() => expect(asked.at(-1)!.get('state')).toBe('failed'))
  expect(asked.at(-1)!.get('offset')).toBe('0')
  expect(within(filters).getByRole('button', { name: '실패' })).toHaveAttribute('aria-pressed', 'true')

  fireEvent.change(screen.getByLabelText('검색'), { target: { value: 'FAKE-TASK-009' } })
  expect(await screen.findByText('조건에 맞는 자동 실행이 없습니다.')).toBeInTheDocument()
  expect(asked.at(-1)!.get('q')).toBe('FAKE-TASK-009')
})

test('실패한 실행을 다시 내보내고, 엔진에는 실패로 남는다고 말한다', async () => {
  const exported: string[] = []
  serve(
    () => ({ items: [{ ...RUN, shared_at: exported.length ? '2026-12-20T01:00:00Z' : null }], total: 1, limit: 20, offset: 0 }),
    (path) => exported.push(path),
  )
  fireEvent.click(await screen.findByRole('button', { name: '다시 내보내기' }))
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/설계점 2개를 공유 폴더로 다시 내보냅니다/)).toBeInTheDocument()
  expect(within(dialog).getByText(/엔진에는 실패로 남습니다/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '내보내기' }))
  expect(await screen.findByText(/공유 폴더로 다시 내보냈습니다\. 엔진에는 실패로 남습니다/)).toBeInTheDocument()
  expect(exported).toEqual([expect.stringMatching(/\/doe\/r1\/export$/)])
})

test('내보낼 설계점이 없거나 실패가 아니면 다시 내보내기가 없다', async () => {
  serve(() => ({
    items: [
      { ...RUN, points_done: 0 },
      { ...RUN, run_ref: 'r2', name: '완료한 실행', state: 'done', detail: null },
    ],
    total: 2,
    limit: 20,
    offset: 0,
  }))
  expect(await screen.findByText('완료한 실행')).toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '다시 내보내기' })).toBeNull()
})

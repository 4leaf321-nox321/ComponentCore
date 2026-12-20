import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

import AutopipePage from '@/modules/autopipe/AutopipePage'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const PROFILE = {
  id: 'p1',
  slug: 'bracket-doe',
  title: '브래킷 두께 탐색',
  enabled: false,
  version: 2,
  current: {
    version: 2,
    body: { factors: [{ name: '두께', mode: 'list', values: [1, 2, 3] }], method: 'factorial', samples: 20, seed: 1, constraints: [], outputs: [] },
    content_sha256: 'a'.repeat(64),
    created_at: '2026-12-19T00:00:00Z',
  },
  points: 3,
  created_at: '2026-12-19T00:00:00Z',
  updated_at: '2026-12-19T00:00:00Z',
}

const READY = { email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null }

/** 화면이 부르는 조회 셋 — `post` 는 그 시험이 보는 쓰기만. */
function serve({ service = READY, profiles = [PROFILE] as unknown[], post }: { service?: unknown; profiles?: unknown[]; post?: (url: string, body: unknown) => Response }) {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST' && post) return post(url, init.body ? JSON.parse(String(init.body)) : null)
    if (url.endsWith('/auto/admin/service')) return json(service)
    if (url.endsWith('/auto/admin/profiles')) return json(profiles)
    if (url.includes('/auto/admin/runs')) return json({ items: [], total: 0, limit: 20, offset: 0 })
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  render(
    <MemoryRouter>
      <AutopipePage />
    </MemoryRouter>,
  )
}

test('서비스 계정 · 공유 폴더가 왜 안 되는지 말하고, profile 을 켠다', async () => {
  const posts: { url: string; body: unknown }[] = []
  serve({
    service: {
      email: 'svc@example.local',
      account: 'missing',
      service_identity: false,
      share_problem: '공유 폴더에 표지(.compcore-share)가 없습니다. 마운트가 빠졌을 수 있습니다: F:\\DOE',
    },
    post: (url, body) => {
      posts.push({ url, body })
      return json({ ...PROFILE, enabled: true })
    },
  })
  expect(await screen.findByText(/해당 이메일의 계정이 없습니다/)).toBeInTheDocument()
  expect(screen.getByText('준비 안 됨')).toBeInTheDocument()
  expect(screen.getByText(/공유 폴더에 표지\(\.compcore-share\)가 없습니다/)).toBeInTheDocument()
  expect(await screen.findByText('브래킷 두께 탐색')).toBeInTheDocument()
  expect(screen.getByText('버전 2')).toBeInTheDocument()
  expect(screen.getByText('설계점 3개')).toBeInTheDocument()
  expect(screen.getByText('꺼짐')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: '켜기' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].url).toMatch(/\/auto\/admin\/profiles\/bracket-doe\/enabled$/)
  expect(posts[0].body).toEqual({ enabled: true })
})

test('다 갖췄으면 준비됐다고 말하고, 빈 목록은 이유를 말한다', async () => {
  serve({ profiles: [] })
  expect(await screen.findByText('준비됨')).toBeInTheDocument()
  expect(screen.getByText(/공유 폴더가 준비되었습니다/)).toBeInTheDocument()
  expect(await screen.findByText('profile이 없습니다')).toBeInTheDocument()
  expect(await screen.findByText(/자동 실행이 없습니다\. 포털의 엔진이/)).toBeInTheDocument()
})

test('과제로 확인 — 꺼진 profile 로 과제를 넣어 엔진이 받을 답을 미리 본다', async () => {
  const asked: unknown[] = []
  let ready = false
  serve({
    post: (_url, body) => {
      asked.push(body)
      return ready
        ? json({
            ready: true,
            missing: [],
            inputs: [
              { kind: 'compcore_work', ref: 'w1@1', sha256: 'b'.repeat(64) },
              { kind: 'compcore_profile', ref: 'bracket-doe@2', sha256: 'a'.repeat(64) },
            ],
          })
        : json({ ready: false, missing: [{ kind: 'human_input', name: 'work', why: '작업 하나에만 태그를 남기십시오.' }], inputs: [] })
    },
  })
  await screen.findByText('브래킷 두께 탐색')
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  const dialog = await screen.findByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('과제 key'), { target: { value: ' FAKE-TASK-001 ' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
  expect(await within(dialog).findByText('작업 하나에만 태그를 남기십시오.')).toBeInTheDocument()
  expect(within(dialog).getByText('담당자 확인')).toBeInTheDocument()
  expect(asked).toEqual([{ project: 'FAKE-TASK-001', profile: 'bracket-doe' }])

  ready = true
  fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
  expect(await within(dialog).findByText(/준비되었습니다\. 엔진이 실행할 수 있습니다/)).toBeInTheDocument()
  expect(within(dialog).getByText('w1@1')).toBeInTheDocument()
})

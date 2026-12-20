import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

import AutopipePage from '@/modules/autopipe/AutopipePage'

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })

const PROFILE = {
  id: 'p1',
  slug: 'bracket-doe',
  title: '브래킷 두께 훑기',
  enabled: false,
  version: 2,
  current: {
    version: 2,
    body: { factors: [{ name: '두께' }], method: 'factorial', samples: 20, seed: 1, constraints: [], outputs: [] },
    content_sha256: 'a'.repeat(64),
    created_at: '2026-12-19T00:00:00Z',
  },
  points: 3,
  created_at: '2026-12-19T00:00:00Z',
  updated_at: '2026-12-19T00:00:00Z',
}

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
  detail: '30분 동안 내보내지 못했습니다 — 막힘',
  points_total: 3,
  points_done: 2,
  points_failed: 1,
  created_at: '2026-12-20T00:00:00Z',
  exported_at: null,
}

const page = () =>
  render(
    <MemoryRouter>
      <AutopipePage />
    </MemoryRouter>,
  )

test('서비스 계정이 없으면 왜 엔진에 안 보이는지 말하고, profile 을 켠다', async () => {
  const posts: { url: string; body: unknown }[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST') {
      const body = JSON.parse(String(init.body))
      posts.push({ url, body })
      return json({ ...PROFILE, enabled: body.enabled })
    }
    if (url.endsWith('/auto/admin/service')) {
      return json({
        email: 'svc@example.local',
        account: 'missing',
        service_identity: false,
        share_problem: '공유 폴더에 표지(.compcore-share)가 없습니다. 마운트가 빠졌을 수 있습니다: F:\\DOE',
      })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    if (url.endsWith('/auto/admin/runs')) return json([])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  expect(await screen.findByText(/그 이메일의 계정이 없습니다/)).toBeInTheDocument()
  expect(screen.getByText('준비 안 됨')).toBeInTheDocument()
  expect(await screen.findByText('브래킷 두께 훑기')).toBeInTheDocument()
  expect(screen.getByText('판 2')).toBeInTheDocument()
  expect(screen.getByText('설계점 3개')).toBeInTheDocument()
  expect(screen.getByText('꺼짐')).toBeInTheDocument()
  expect(screen.getByText(/공유 폴더에 표지\(\.compcore-share\)가 없습니다/)).toBeInTheDocument()
  expect(await screen.findByText('아직 엔진이 건 실행이 없습니다.')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: '켜기' }))
  await waitFor(() => expect(posts).toHaveLength(1))
  expect(posts[0].url).toMatch(/\/auto\/admin\/profiles\/bracket-doe\/enabled$/)
  expect(posts[0].body).toEqual({ enabled: true })
})

test('새 profile — 내용이 JSON 이 아니면 보내지 않고, 맞으면 꺼진 채로 만든다', async () => {
  const created: unknown[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST' && url.endsWith('/auto/admin/profiles')) {
      created.push(JSON.parse(String(init.body)))
      return json(PROFILE, 201)
    }
    if (url.endsWith('/auto/admin/service')) {
      return json({ email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([])
    if (url.endsWith('/auto/admin/runs')) return json([])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  expect(await screen.findByText('준비됨')).toBeInTheDocument()
  expect(screen.getByText(/공유 폴더가 준비되었습니다/)).toBeInTheDocument()
  expect(await screen.findByText('profile 이 없습니다')).toBeInTheDocument()

  fireEvent.click(screen.getByRole('button', { name: 'profile 생성' }))
  fireEvent.change(screen.getByLabelText('id'), { target: { value: 'bracket-doe' } })
  fireEvent.change(screen.getByLabelText('제목'), { target: { value: '브래킷 두께 훑기' } })
  fireEvent.change(screen.getByLabelText('내용'), { target: { value: '{ 틀린' } })
  fireEvent.click(screen.getByRole('button', { name: '저장' }))
  expect(await screen.findByText('내용이 JSON 형식이 아닙니다.')).toBeInTheDocument()
  expect(created).toHaveLength(0)

  fireEvent.change(screen.getByLabelText('내용'), {
    target: { value: JSON.stringify({ factors: [], method: 'lhs', samples: 10 }) },
  })
  fireEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(created).toHaveLength(1))
  expect(created[0]).toEqual({
    slug: 'bracket-doe',
    title: '브래킷 두께 훑기',
    body: { factors: [], method: 'lhs', samples: 10 },
  })
})

test('자동 실행 목록 — 엔진이 받는 상태 · 점 수 · 까닭을 보이고 이름은 DOE 화면으로 간다', async () => {
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const url = String(input)
    if (url.endsWith('/auto/admin/service')) {
      return json({ email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    if (url.endsWith('/auto/admin/runs')) return json([RUN])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  const runs = await screen.findByRole('region', { name: '자동 실행' })
  const link = await within(runs).findByRole('link', { name: '브래킷 · bracket-doe' })
  expect(link).toHaveAttribute('href', '/doe/r1')
  expect(within(runs).getByText('실패')).toBeInTheDocument()
  expect(within(runs).getByText('과제 FAKE-TASK-001 · dv1')).toBeInTheDocument()
  expect(within(runs).getByText('bracket-doe@2')).toBeInTheDocument()
  expect(within(runs).getByText('설계점 2/3 (실패 1)')).toBeInTheDocument()
  expect(within(runs).getByText('30분 동안 내보내지 못했습니다 — 막힘')).toBeInTheDocument()
})

test('이 과제로 확인 — 꺼진 profile 로 과제를 넣어 엔진이 받을 답을 미리 본다', async () => {
  const asked: unknown[] = []
  let ready = false
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST' && url.endsWith('/auto/admin/check')) {
      asked.push(JSON.parse(String(init.body)))
      return ready
        ? json({
            ready: true,
            missing: [],
            inputs: [
              { kind: 'compcore_work', ref: 'w1@1', sha256: 'b'.repeat(64) },
              { kind: 'compcore_profile', ref: 'bracket-doe@2', sha256: 'a'.repeat(64) },
            ],
          })
        : json({
            ready: false,
            missing: [{ kind: 'human_input', name: 'work', why: '과제에 태그된 작업이 둘입니다' }],
            inputs: [],
          })
    }
    if (url.endsWith('/auto/admin/service')) {
      return json({ email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    if (url.endsWith('/auto/admin/runs')) return json([])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  await screen.findByText('브래킷 두께 훑기')
  fireEvent.click(screen.getByRole('button', { name: '확인' }))
  const dialog = await screen.findByRole('dialog')
  fireEvent.change(within(dialog).getByLabelText('과제 key'), { target: { value: ' FAKE-TASK-001 ' } })
  fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
  expect(await within(dialog).findByText('과제에 태그된 작업이 둘입니다')).toBeInTheDocument()
  expect(within(dialog).getByText('사람 확인')).toBeInTheDocument()
  expect(asked).toEqual([{ project: 'FAKE-TASK-001', profile: 'bracket-doe' }])

  ready = true
  fireEvent.click(within(dialog).getByRole('button', { name: '확인' }))
  expect(await within(dialog).findByText(/준비되었습니다 — 엔진이 걸 수 있습니다/)).toBeInTheDocument()
  expect(within(dialog).getByText('w1@1')).toBeInTheDocument()
})

test('profile 수정 — 미리 보기로 설계점 수 · 지금 판과 같은지 · 막힐 것을 저장 전에 본다', async () => {
  const previewed: unknown[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST' && url.endsWith('/auto/admin/profiles/preview')) {
      const body = JSON.parse(String(init.body))
      previewed.push(body)
      const same = previewed.length === 1
      return json({
        body: { ...PROFILE.current.body, ...body },
        content_sha256: same ? 'a'.repeat(64) : 'c'.repeat(64),
        points: same ? 3 : 330,
        max_points: 200,
        max_samples: 500,
        warnings: same ? [] : ['설계점 330개가 서버 상한 200개를 넘습니다 — 엔진이 걸면 확인에서 막힙니다.'],
      })
    }
    if (url.endsWith('/auto/admin/service')) {
      return json({ email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    if (url.endsWith('/auto/admin/runs')) return json([])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  await screen.findByText('브래킷 두께 훑기')
  fireEvent.click(screen.getByRole('button', { name: '수정' }))
  const dialog = await screen.findByRole('dialog')
  fireEvent.click(within(dialog).getByRole('button', { name: '미리 보기' }))
  const note = await within(dialog).findByRole('region', { name: '미리 보기' })
  expect(within(note).getByText(/설계점 3개 · 서버 상한\s*200개/)).toBeInTheDocument()
  expect(within(note).getByText(/지금 판과 같습니다/)).toBeInTheDocument()
  expect(previewed[0]).toEqual(PROFILE.current.body)

  fireEvent.change(within(dialog).getByLabelText('내용'), {
    target: { value: JSON.stringify({ factors: [{ name: '두께' }, { name: '길이' }], method: 'factorial' }) },
  })
  expect(within(dialog).queryByRole('region', { name: '미리 보기' })).toBeNull()
  fireEvent.click(within(dialog).getByRole('button', { name: '미리 보기' }))
  expect(await within(dialog).findByText(/설계점 330개가 서버 상한 200개를 넘습니다/)).toBeInTheDocument()
  expect(within(dialog).queryByText(/지금 판과 같습니다/)).toBeNull()
})

test('실패한 자동 실행 — 사람용으로 다시 내보내고, 엔진에는 실패로 남는다고 말한다', async () => {
  const exported: string[] = []
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input, init) => {
    const url = String(input)
    if (init?.method === 'POST' && url.endsWith('/doe/r1/export')) {
      exported.push(url)
      return json({ id: 'r1' })
    }
    if (url.endsWith('/auto/admin/service')) {
      return json({ email: 'svc@example.local', account: 'active', service_identity: true, share_problem: null })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    if (url.endsWith('/auto/admin/runs')) {
      return json([exported.length ? { ...RUN, shared_at: '2026-12-20T01:00:00Z' } : { ...RUN, shared_at: null }])
    }
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  page()
  const runs = await screen.findByRole('region', { name: '자동 실행' })
  fireEvent.click(await within(runs).findByRole('button', { name: '다시 내보내기' }))
  const dialog = await screen.findByRole('dialog')
  expect(within(dialog).getByText(/엔진에는 실패로 남습니다/)).toBeInTheDocument()
  expect(within(dialog).getByText(/만든 설계점 2개/)).toBeInTheDocument()
  fireEvent.click(within(dialog).getByRole('button', { name: '내보내기' }))
  await waitFor(() => expect(exported).toHaveLength(1))
  expect(await within(runs).findByText(/사람용으로 내보냄 .* 엔진에는 실패로 남습니다/)).toBeInTheDocument()
  expect(within(runs).getByText('실패')).toBeInTheDocument()
})

import { fireEvent, render, screen, waitFor } from '@testing-library/react'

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
  created_at: '2026-12-19T00:00:00Z',
  updated_at: '2026-12-19T00:00:00Z',
}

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
      return json({ email: 'svc@example.local', account: 'missing', service_identity: false })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([PROFILE])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  render(<AutopipePage />)
  expect(await screen.findByText(/그 이메일의 계정이 없습니다/)).toBeInTheDocument()
  expect(screen.getByText('준비 안 됨')).toBeInTheDocument()
  expect(await screen.findByText('브래킷 두께 훑기')).toBeInTheDocument()
  expect(screen.getByText('판 2')).toBeInTheDocument()
  expect(screen.getByText('꺼짐')).toBeInTheDocument()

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
      return json({ email: 'svc@example.local', account: 'active', service_identity: true })
    }
    if (url.endsWith('/auto/admin/profiles')) return json([])
    return json({ error: { code: 'X', message: '없음' } }, 500)
  })
  render(<AutopipePage />)
  expect(await screen.findByText('준비됨')).toBeInTheDocument()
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

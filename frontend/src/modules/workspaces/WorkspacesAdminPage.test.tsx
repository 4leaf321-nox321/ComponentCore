/**
 * 부서 삭제 확인 창 — **줄마다 어떻게 정리하는지 말한다**(SP ADR 0123 N10).
 *
 * 창은 늘 「자료 이동으로 넘기면 이 목록이 비고 그때 지울 수 있다」 고 했다. 그런데 자료 이동은
 * 하위 부서 · 관계 · 참조 칸을 옮기지 않는다 — 그 말을 믿고 자료 이동을 마친 사용자는 같은 줄이
 * 남아 삭제가 다시 거절됐다. 서버가 그런 줄에 정리하는 길(`how`)을 주면 창은 그 길을 보이고,
 * 자료 이동 안내는 자료 이동이 실제로 옮기는 줄이 있을 때만 한다.
 */

import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { Workspace, WorkspaceReference } from '@/modules/workspaces/api'

import WorkspacesAdminPage from './WorkspacesAdminPage'

const workspaceApi = vi.hoisted(() => ({
  list: vi.fn(),
  references: vi.fn(),
  remove: vi.fn(),
}))
vi.mock('@/modules/workspaces/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/modules/workspaces/api')>()),
  workspaceApi,
}))

const QUALITY: Workspace = {
  id: 'quality',
  slug: 'quality',
  name: '품질팀',
  description: '',
  parent_slug: null,
  depth: 0,
  path: '품질팀',
  sort_order: 0,
  is_active: true,
  restricted: false,
  created_at: '',
  member_count: 2,
  my_role: 'manager',
}

const CHILD_HOW = '하위 부서를 다른 상위 부서로 옮기거나(끌어 놓기 · 수정) 먼저 삭제합니다.'
const CHILDREN: WorkspaceReference = {
  table: 'workspaces',
  label: '하위 부서',
  count: 1,
  blocks_delete: true,
  how: CHILD_HOW,
}
const OBJECTS: WorkspaceReference = {
  table: 'objects',
  label: '이 부서의 객체',
  count: 3,
  blocks_delete: true,
  how: '',
}
const MEMBERS: WorkspaceReference = {
  table: 'workspace_members',
  label: '멤버',
  count: 2,
  blocks_delete: false,
  how: '',
}

async function openDelete(references: WorkspaceReference[]) {
  workspaceApi.references.mockResolvedValue(references)
  render(
    <MemoryRouter>
      <WorkspacesAdminPage />
    </MemoryRouter>,
  )
  await userEvent.click(await screen.findByRole('button', { name: '삭제' }))
  const dialog = await screen.findByRole('dialog')
  await within(dialog).findByText('이 부서를 가리키는 것들입니다:')
  return dialog
}

describe('부서 삭제 확인 창', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    workspaceApi.list.mockResolvedValue([QUALITY])
  })

  it('자료 이동이 옮기지 않는 줄만 남았으면 정리하는 길을 보이고, 자료 이동으로 빈다고 하지 않는다', async () => {
    const dialog = await openDelete([CHILDREN])

    expect(within(dialog).getByText(CHILD_HOW)).toBeInTheDocument()
    expect(dialog).not.toHaveTextContent('이 목록에서 제외됩니다')
    expect(dialog).not.toHaveTextContent('이 목록이 비고')
  })

  it('섞여 있으면 길이 있는 줄은 그 길을, 나머지는 자료 이동을, 함께 사라지는 줄은 이름을 말한다', async () => {
    const dialog = await openDelete([CHILDREN, OBJECTS, MEMBERS])

    expect(within(dialog).getByText(CHILD_HOW)).toBeInTheDocument()
    expect(dialog).toHaveTextContent(
      '그 밖에 먼저 정리해야 하는 것은 자료 이동으로 다른 부서에 넘기면 이 목록에서 제외됩니다.',
    )
    expect(dialog).toHaveTextContent('삭제하면 멤버도 함께 사라집니다.')
  })

  it('길을 보내지 않는 옛 서버면 막는 줄은 모두 자료 이동 안내를 받는다', async () => {
    const { how: _ignored, ...withoutHow } = OBJECTS
    const dialog = await openDelete([withoutHow])

    expect(dialog).toHaveTextContent(
      '먼저 정리해야 하는 것은 자료 이동으로 다른 부서에 넘기면 이 목록에서 제외됩니다.',
    )
    expect(dialog).not.toHaveTextContent('그 밖에')
    expect(dialog).not.toHaveTextContent('함께 사라집니다')
  })
})

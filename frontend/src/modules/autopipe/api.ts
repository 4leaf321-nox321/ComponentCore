/**
 * 자동 파이프라인 API — 포털의 엔진이 형상 DOE 단계로 부른다(ADR 0016). 화면은 시스템 관리자가
 * profile 을 만들고 켜는 자리다(D5) — 포털 위임으로는 관리자 표시가 내려가므로 직접 로그인해서 쓴다.
 *
 * 서버의 `autopipe/schemas.py` 와 같은 모양을 **손으로** 적는다(생성 타입은 커밋하지 않는 생성물이라
 * 릴리스 번들 빌드에 없다 — `notices/api.ts` 와 같은 까닭).
 */

import type { Factor } from '@/modules/doe/api'
import { api } from '@/shared/api/client'
import type { Page } from '@/shared/api/types'

/** profile 한 판의 내용 — DOE 생성에서 레시피 · 조건을 뺀 것. */
export interface AutoProfileBody {
  factors: Factor[]
  method: 'factorial' | 'lhs' | 'sobol'
  samples: number
  seed: number
  constraints: string[]
  outputs: 'midsurface'[]
}

export interface AutoProfileVersion {
  version: number
  body: AutoProfileBody
  content_sha256: string
  created_at: string
  created_by?: string | null
}

export interface AutoProfile {
  id: string
  /** 엔진이 규칙에 적는 id — 만든 뒤 바꾸지 않는다. */
  slug: string
  title: string
  /** 켠 것만 `auto_profiles` 에 나온다. 만들면 꺼져 있다. */
  enabled: boolean
  version: number
  current: AutoProfileVersion
  /** 지금 판으로 걸면 만들 설계점 수 — 엔진이 받는 `cost.points` 와 같은 셈. */
  points: number
  created_at: string
  updated_at: string
}

/** 서비스 계정 상태 — 무엇이 빠져 엔진에 `service_identity: false` 가 가는지. */
export interface AutoService {
  email: string
  account: 'unset' | 'missing' | 'inactive' | 'active'
  service_identity: boolean
  /** 공유 폴더가 왜 안 되는지 — null 이면 된다. 안 되면 엔진의 확인이 `infra`/`share` 로 막힌다. */
  share_problem?: string | null
}

/** 엔진이 받는 `auto_status.state` 와 같은 낱말. */
export type AutoRunState = 'queued' | 'running' | 'done' | 'failed' | 'cancelled'

/** 관리 화면의 자동 실행 한 줄 — 상태는 엔진이 받는 것과 같은 셈이다. */
export interface AutoRunRow {
  /** 스터디 id — DOE 화면의 주소이기도 하다. */
  run_ref: string
  name: string
  project: string | null
  revision: string | null
  /** `slug@판`. */
  profile: string
  work_id: string | null
  work_name: string | null
  state: AutoRunState
  export_state: string
  detail: string | null
  points_total: number
  points_done: number
  points_failed: number
  created_at: string
  /** 저절로 내보낸 때 — 이때 엔진에 `done` 이 갔다. */
  exported_at: string | null
  /** 공유 폴더에 마지막으로 놓인 때(사람의 보내기까지). 실패한 실행을 다시 내보내도 엔진에는 실패로 남는다. */
  shared_at?: string | null
}

/** 계약의 `missing[].kind`. */
export type AutoMissingKind =
  | 'project_key'
  | 'revision'
  | 'input'
  | 'human_input'
  | 'infra'
  | 'permission'

/** 「이 과제로 확인」 의 답 — 엔진이 `auto_check` 로 받을 것과 같다. */
export interface AutoCheck {
  ready: boolean
  missing: { kind: AutoMissingKind; name: string; why: string }[]
  inputs: { kind: string; ref: string; sha256: string }[]
}

/** 저장하기 전에 본 내용 — 저장 때와 같은 검사를 거친 모양 · 해시 · 설계점 수. 저장하지 않는다. */
export interface AutoProfilePreview {
  body: AutoProfileBody
  /** 지금 판의 `content_sha256` 과 같으면 저장해도 판이 오르지 않는다. */
  content_sha256: string
  /** 제약을 거르기 전 설계점 수. */
  points: number
  max_points: number
  max_samples: number
  /** 저장은 되지만 엔진이 걸면 확인에서 막힐 것. */
  warnings: string[]
}

export interface AutoProfileWrite {
  slug: string
  title: string
  body: Partial<AutoProfileBody>
}

export const autopipeApi = {
  service: () => api.get<AutoService>('/auto/admin/service'),
  list: () => api.get<AutoProfile[]>('/auto/admin/profiles'),
  versions: (slug: string) =>
    api.get<AutoProfileVersion[]>(`/auto/admin/profiles/${encodeURIComponent(slug)}/versions`),
  create: (body: AutoProfileWrite) => api.post<AutoProfile>('/auto/admin/profiles', body),
  /** 제목은 그 자리에서, 내용은 새 판으로 — 내용이 그대로면 판이 그대로다. */
  update: (slug: string, body: { title?: string; body?: Partial<AutoProfileBody> }) =>
    api.patch<AutoProfile>(`/auto/admin/profiles/${encodeURIComponent(slug)}`, body),
  setEnabled: (slug: string, enabled: boolean) =>
    api.post<AutoProfile>(`/auto/admin/profiles/${encodeURIComponent(slug)}/enabled`, { enabled }),
  preview: (body: Partial<AutoProfileBody>) =>
    api.post<AutoProfilePreview>('/auto/admin/profiles/preview', body),
  /** 최근 것부터 한 쪽 — `q` 는 실행 이름 · 과제 key · profile id. */
  runs: (options: { offset: number; limit: number; state: AutoRunState | ''; q: string }) => {
    const query = new URLSearchParams({ offset: String(options.offset), limit: String(options.limit) })
    if (options.state) query.set('state', options.state)
    if (options.q) query.set('q', options.q)
    return api.get<Page<AutoRunRow>>(`/auto/admin/runs?${query}`)
  },
  /** 실패한 자동 실행의 폴더를 **사람용으로** 다시 내보낸다 — DOE 의 「보내기」 그대로다. 엔진에는 실패로 남는다. */
  shareAgain: (runRef: string) => api.post<unknown>(`/doe/${encodeURIComponent(runRef)}/export`),
  /** 꺼진 profile 도 본다 — 켜기 전에 맞춰 보는 자리다. 아무것도 바꾸지 않는다. */
  check: (project: string, profile: string) =>
    api.post<AutoCheck>('/auto/admin/check', { project, profile }),
}

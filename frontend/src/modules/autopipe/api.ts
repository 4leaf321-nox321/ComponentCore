/**
 * 자동 파이프라인 API — 포털의 엔진이 형상 DOE 단계로 부른다(ADR 0016). 화면은 시스템 관리자가
 * profile 을 만들고 켜는 자리다(D5) — 포털 위임으로는 관리자 표시가 내려가므로 직접 로그인해서 쓴다.
 *
 * 서버의 `autopipe/schemas.py` 와 같은 모양을 **손으로** 적는다(생성 타입은 커밋하지 않는 생성물이라
 * 릴리스 번들 빌드에 없다 — `notices/api.ts` 와 같은 까닭).
 */

import { api } from '@/shared/api/client'

/** profile 한 판의 내용 — DOE 생성에서 레시피 · 조건을 뺀 것. */
export interface AutoProfileBody {
  factors: Record<string, unknown>[]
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
  created_at: string
  updated_at: string
}

/** 서비스 계정 상태 — 무엇이 빠져 엔진에 `service_identity: false` 가 가는지. */
export interface AutoService {
  email: string
  account: 'unset' | 'missing' | 'inactive' | 'active'
  service_identity: boolean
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
}

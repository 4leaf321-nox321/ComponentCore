/**
 * 자동 파이프라인 — 포털의 엔진이 부를 **형상 DOE profile** 을 만들고 켠다(ADR 0016, D5).
 *
 * profile 은 「어느 인자를 어떻게 훑을까」 뿐이다 — 레시피와 해석 조건은 과제 태그(`plm_task`)가
 * 붙은 작업의 현재 버전에서 읽는다. 고치면 새 판이 생기고 이미 낸 실행은 제 판을 가리킨다. 만들면
 * 꺼져 있고, 켠 것만 엔진에 보인다.
 *
 * 위에는 서비스 계정 상태를 둔다 — 그것이 갖춰지지 않으면 profile 을 켜도 엔진에는
 * `service_identity: false` 가 가고, 사람은 「켰는데 왜 안 도나」 를 여기서 바로 본다.
 */

import { useState } from 'react'
import { Plus } from 'lucide-react'

import { autopipeApi } from '@/modules/autopipe/api'
import type { AutoProfile, AutoProfileBody, AutoProfileVersion, AutoService } from '@/modules/autopipe/api'
import { EmptyState } from '@/shared/components/EmptyState'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { PageHeader } from '@/shared/components/PageHeader'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'
import { Textarea } from '@/shared/components/ui/textarea'
import { useResource } from '@/shared/hooks/useResource'
import { shownDateTime } from '@/shared/lib/datetime'

/** 새 profile 의 내용 틀 — 인자 이름은 과제 작업의 도면 변수와 맞아야 한다(확인 때 본다). */
const STARTER: Partial<AutoProfileBody> = {
  factors: [{ name: '두께', mode: 'range', start: 1, end: 3, steps: 3 }],
  method: 'factorial',
  samples: 20,
  seed: 1,
  constraints: [],
  outputs: [],
}

const ACCOUNT_TEXT: Record<AutoService['account'], string> = {
  unset: '.env 에 AUTO_SERVICE_EMAIL 이 없습니다 — 자동 파이프라인이 꺼져 있습니다.',
  missing: '그 이메일의 계정이 없습니다. 운영자가 계정을 먼저 만들어야 위임을 받습니다.',
  inactive: '그 계정이 정지되었거나 삭제되었습니다.',
  active: '서비스 계정이 준비되었습니다. 엔진은 이 계정의 위임 토큰(auto 범위)으로 부릅니다.',
}

function errorOf(caught: unknown): Error {
  return caught instanceof Error ? caught : new Error('알 수 없는 오류')
}

export default function AutopipePage() {
  const service = useResource(() => autopipeApi.service(), [])
  const list = useResource(() => autopipeApi.list(), [])
  const [editing, setEditing] = useState<AutoProfile | 'new' | null>(null)
  const [opened, setOpened] = useState<string | null>(null)
  const [error, setError] = useState<Error | null>(null)

  const profiles = list.data ?? []

  async function toggle(profile: AutoProfile) {
    setError(null)
    try {
      await autopipeApi.setEnabled(profile.slug, !profile.enabled)
      list.reload()
    } catch (caught) {
      setError(errorOf(caught))
    }
  }

  return (
    <div className="mx-auto max-w-4xl space-y-6">
      <PageHeader
        title="자동 파이프라인"
        description="포털의 자동 파이프라인이 형상 DOE 단계로 쓸 profile 을 관리합니다. 켠 profile 만 엔진에 보입니다."
        actions={
          <Button size="sm" onClick={() => setEditing('new')}>
            <Plus className="mr-1 size-4" />
            profile 생성
          </Button>
        }
      />

      {service.error && <ErrorNotice error={service.error} />}
      {service.data && <ServiceCard service={service.data} />}

      {list.error && <ErrorNotice error={list.error} />}
      {error && <ErrorNotice error={error} />}

      {list.data && profiles.length === 0 ? (
        <EmptyState
          title="profile 이 없습니다"
          hint="profile 은 훑을 인자 · 방식 · 표본 수입니다. 레시피와 해석 조건은 과제 태그가 붙은 작업의 현재 버전에서 읽습니다."
        />
      ) : (
        <ul className="divide-y rounded-md border">
          {profiles.map((profile) => (
            <li key={profile.id} className="space-y-2 p-4">
              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  className="text-left font-medium hover:underline"
                  onClick={() => setOpened(opened === profile.slug ? null : profile.slug)}
                >
                  {profile.title}
                </button>
                <code className="text-muted-foreground text-xs">{profile.slug}</code>
                <span className="text-muted-foreground text-xs">판 {profile.version}</span>
                <span
                  className={
                    profile.enabled
                      ? 'text-xs text-emerald-700 dark:text-emerald-400'
                      : 'text-muted-foreground text-xs'
                  }
                >
                  {profile.enabled ? '켜짐' : '꺼짐'}
                </span>
                <span className="ml-auto flex gap-1">
                  <Button size="sm" variant="outline" onClick={() => toggle(profile)}>
                    {profile.enabled ? '끄기' : '켜기'}
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => setEditing(profile)}>
                    수정
                  </Button>
                </span>
              </div>
              {opened === profile.slug && <Versions slug={profile.slug} />}
            </li>
          ))}
        </ul>
      )}

      {editing && (
        <ProfileDialog
          profile={editing === 'new' ? null : editing}
          onClose={() => setEditing(null)}
          onSaved={() => {
            setEditing(null)
            list.reload()
          }}
        />
      )}
    </div>
  )
}

function ServiceCard({ service }: { service: AutoService }) {
  return (
    <section className="space-y-1 rounded-md border p-4" aria-label="서비스 계정">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-medium">서비스 계정</h2>
        {service.email && <code className="text-xs">{service.email}</code>}
        <span
          className={
            service.service_identity
              ? 'text-xs text-emerald-700 dark:text-emerald-400'
              : 'text-destructive text-xs'
          }
        >
          {service.service_identity ? '준비됨' : '준비 안 됨'}
        </span>
      </div>
      <p className="text-muted-foreground text-sm">{ACCOUNT_TEXT[service.account]}</p>
    </section>
  )
}

function Versions({ slug }: { slug: string }) {
  const rows = useResource(() => autopipeApi.versions(slug), [slug])
  if (rows.error) return <ErrorNotice error={rows.error} />
  if (!rows.data) return null
  return (
    <ol className="space-y-2">
      {rows.data.map((row: AutoProfileVersion) => (
        <li key={row.version} className="space-y-1 rounded border p-2">
          <div className="text-muted-foreground flex flex-wrap gap-2 text-xs">
            <span>판 {row.version}</span>
            <span>{shownDateTime(row.created_at)}</span>
            {row.created_by && <span>{row.created_by}</span>}
            <code title="엔진이 받는 inputs[].sha256">{row.content_sha256.slice(0, 12)}</code>
          </div>
          <pre className="bg-muted overflow-x-auto rounded p-2 text-xs">
            {JSON.stringify(row.body, null, 2)}
          </pre>
        </li>
      ))}
    </ol>
  )
}

function ProfileDialog({
  profile,
  onClose,
  onSaved,
}: {
  profile: AutoProfile | null
  onClose: () => void
  onSaved: () => void
}) {
  const [slug, setSlug] = useState(profile?.slug ?? '')
  const [title, setTitle] = useState(profile?.title ?? '')
  const [text, setText] = useState(JSON.stringify(profile?.current.body ?? STARTER, null, 2))
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  async function save() {
    setError(null)
    let body: Partial<AutoProfileBody>
    try {
      body = JSON.parse(text) as Partial<AutoProfileBody>
    } catch {
      setError(new Error('내용이 JSON 형식이 아닙니다.'))
      return
    }
    setBusy(true)
    try {
      if (profile) await autopipeApi.update(profile.slug, { title: title.trim(), body })
      else await autopipeApi.create({ slug: slug.trim(), title: title.trim(), body })
      onSaved()
    } catch (caught) {
      setError(errorOf(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{profile ? 'profile 수정' : 'profile 생성'}</DialogTitle>
          <DialogDescription>
            {profile
              ? '내용을 바꾸면 새 판이 생깁니다. 이미 낸 실행은 이전 판을 그대로 가리킵니다.'
              : '새 profile 은 꺼진 채로 생성됩니다. 확인한 뒤 켜십시오.'}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {error && <ErrorNotice error={error} />}
          <div className="space-y-1.5">
            <Label htmlFor="ap-slug">id</Label>
            <Input
              id="ap-slug"
              value={slug}
              disabled={profile !== null}
              placeholder="bracket-doe"
              onChange={(event) => setSlug(event.target.value)}
            />
            <p className="text-muted-foreground text-xs">
              엔진의 규칙에 적히는 이름입니다(소문자 · 숫자 · -). 생성한 뒤에는 바꿀 수 없습니다.
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="ap-title">제목</Label>
            <Input id="ap-title" value={title} onChange={(event) => setTitle(event.target.value)} />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="ap-body">내용</Label>
            <Textarea
              id="ap-body"
              className="min-h-64 font-mono text-xs"
              value={text}
              onChange={(event) => setText(event.target.value)}
            />
            <p className="text-muted-foreground text-xs">
              factors · method(factorial · lhs · sobol) · samples · seed · constraints · outputs.
              인자 이름은 과제 작업의 도면 변수와 맞아야 하며, 엔진이 확인할 때 봅니다.
            </p>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button onClick={save} disabled={busy || !title.trim() || (!profile && !slug.trim())}>
            저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

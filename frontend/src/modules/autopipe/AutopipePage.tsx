/**
 * 자동 파이프라인 — 포털의 엔진이 부를 **형상 DOE profile** 을 만들고 켠다(ADR 0016, D5).
 *
 * profile 은 「어느 인자를 어떻게 훑을까」 뿐이다 — 레시피와 해석 조건은 과제 태그(`plm_task`)가
 * 붙은 작업의 현재 버전에서 읽는다. 고치면 새 판이 생기고 이미 낸 실행은 제 판을 가리킨다. 만들면
 * 꺼져 있고, 켠 것만 엔진에 보인다.
 *
 * 위에는 서비스 계정 · 공유 폴더 상태를 둔다 — 그것이 갖춰지지 않으면 profile 을 켜도 엔진에는
 * `service_identity: false` 가 가거나 확인이 `infra` 로 막히고, 사람은 「켰는데 왜 안 도나」 를
 * 여기서 바로 본다. profile 마다 「이 과제로 확인」 이 엔진의 `auto_check` 와 같은 검사를 미리
 * 보인다(꺼진 것도). 아래는 자동 실행 목록이다(`AutoRuns`).
 */

import { useState } from 'react'
import { Plus } from 'lucide-react'

import { autopipeApi } from '@/modules/autopipe/api'
import type {
  AutoCheck,
  AutoMissingKind,
  AutoProfile,
  AutoProfileVersion,
  AutoService,
} from '@/modules/autopipe/api'
import { AutoRuns } from '@/modules/autopipe/AutoRuns'
import { ProfileDialog } from '@/modules/autopipe/ProfileDialog'
import { EmptyState } from '@/shared/components/EmptyState'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { PageHeader } from '@/shared/components/PageHeader'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'
import { useResource } from '@/shared/hooks/useResource'
import { shownDateTime } from '@/shared/lib/datetime'

const ACCOUNT_TEXT: Record<AutoService['account'], string> = {
  unset: '.env에 AUTO_SERVICE_EMAIL이 없어 자동 파이프라인이 꺼져 있습니다.',
  missing: '해당 이메일의 계정이 없습니다. 계정을 먼저 생성해야 위임을 받을 수 있습니다.',
  inactive: '해당 계정이 정지되었거나 삭제되었습니다.',
  active: '서비스 계정이 준비되었습니다. 엔진은 이 계정의 위임 토큰(auto 범위)을 사용합니다.',
}

/** 계약의 `missing[].kind` 를 화면 말로 — 무엇을 고쳐야 하는지의 갈래. */
const MISSING_TEXT: Record<AutoMissingKind, string> = {
  project_key: '과제',
  revision: '개발 단계',
  input: '입력',
  human_input: '담당자 확인',
  infra: '서버 환경',
  permission: '권한',
}

function errorOf(caught: unknown): Error {
  return caught instanceof Error ? caught : new Error('알 수 없는 오류가 발생했습니다.')
}

export default function AutopipePage() {
  const service = useResource(() => autopipeApi.service(), [])
  const list = useResource(() => autopipeApi.list(), [])
  const [editing, setEditing] = useState<AutoProfile | 'new' | null>(null)
  const [checking, setChecking] = useState<AutoProfile | null>(null)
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
        description="포털의 자동 파이프라인이 형상 DOE 단계에서 사용할 profile을 관리합니다. 켜진 profile만 엔진에 표시됩니다."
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
          title="profile이 없습니다"
          hint="profile은 탐색할 변수, 방법, 표본 수를 정합니다. 도면과 해석 조건은 과제 태그가 있는 작업의 현재 버전에서 읽습니다."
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
                <span className="text-muted-foreground text-xs">버전 {profile.version}</span>
                <span className="text-muted-foreground text-xs">설계점 {profile.points}개</span>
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
                  <Button size="sm" variant="outline" onClick={() => setChecking(profile)}>
                    확인
                  </Button>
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

      <AutoRuns />

      {checking && <CheckDialog profile={checking} onClose={() => setChecking(null)} />}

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
      <p className={service.share_problem ? 'text-destructive text-sm' : 'text-muted-foreground text-sm'}>
        {service.share_problem ??
          '공유 폴더가 준비되었습니다. 설계점 생성이 끝난 자동 실행은 이 폴더로 자동으로 내보냅니다.'}
      </p>
    </section>
  )
}

/** 「이 과제로 확인」 — 엔진이 그 과제로 부르면 받을 답. 꺼진 profile 도 본다. */
function CheckDialog({ profile, onClose }: { profile: AutoProfile; onClose: () => void }) {
  const [project, setProject] = useState('')
  const [answer, setAnswer] = useState<AutoCheck | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  async function run() {
    setError(null)
    setAnswer(null)
    setBusy(true)
    try {
      setAnswer(await autopipeApi.check(project.trim(), profile.slug))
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
          <DialogTitle>과제로 확인: {profile.title}</DialogTitle>
          <DialogDescription>
            엔진이 이 과제로 profile을 실행할 때 받을 확인 결과를 미리 조회합니다. DOE는 생성하지
            않으며, 꺼진 profile도 확인할 수 있습니다.
          </DialogDescription>
        </DialogHeader>
        <form
          className="space-y-4"
          onSubmit={(event) => {
            event.preventDefault()
            void run()
          }}
        >
          <div className="space-y-1.5">
            <Label htmlFor="ap-project">과제 key</Label>
            <Input
              id="ap-project"
              value={project}
              placeholder="PLM 과제코드"
              onChange={(event) => setProject(event.target.value)}
            />
          </div>
          <Button type="submit" size="sm" disabled={busy || !project.trim()}>
            확인
          </Button>
        </form>
        {error && <ErrorNotice error={error} />}
        {answer && <CheckAnswer answer={answer} />}
      </DialogContent>
    </Dialog>
  )
}

function CheckAnswer({ answer }: { answer: AutoCheck }) {
  if (answer.ready) {
    return (
      <div className="space-y-1 rounded-md border p-3 text-sm">
        <p className="text-emerald-700 dark:text-emerald-400">준비되었습니다. 엔진이 실행할 수 있습니다.</p>
        <ul className="text-muted-foreground text-xs">
          {answer.inputs.map((one) => (
            <li key={one.kind}>
              {one.kind === 'compcore_work' ? '작업' : 'profile'} <code>{one.ref}</code>
            </li>
          ))}
        </ul>
      </div>
    )
  }
  return (
    <ul className="space-y-1 rounded-md border p-3 text-sm" aria-label="부족한 항목">
      {answer.missing.map((one) => (
        <li key={`${one.kind}-${one.name}`}>
          <span className="text-destructive mr-2 text-xs">{MISSING_TEXT[one.kind]}</span>
          {one.why}
        </li>
      ))}
    </ul>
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
            <span>버전 {row.version}</span>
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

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
 * 보이고(꺼진 것도), 아래의 자동 실행 목록은 엔진이 받는 `auto_status` 와 같은 상태를 보인다.
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Plus, RefreshCw } from 'lucide-react'

import { autopipeApi } from '@/modules/autopipe/api'
import type {
  AutoCheck,
  AutoMissingKind,
  AutoProfile,
  AutoProfileBody,
  AutoProfilePreview,
  AutoProfileVersion,
  AutoRunRow,
  AutoRunState,
  AutoService,
} from '@/modules/autopipe/api'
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

const STATE_TEXT: Record<AutoRunState, string> = {
  queued: '대기',
  running: '진행 중',
  done: '완료',
  failed: '실패',
  cancelled: '취소',
}

const STATE_CLASS: Record<AutoRunState, string> = {
  queued: 'text-muted-foreground',
  running: 'text-muted-foreground',
  done: 'text-emerald-700 dark:text-emerald-400',
  failed: 'text-destructive',
  cancelled: 'text-muted-foreground',
}

/** 계약의 `missing[].kind` 를 사람 말로 — 무엇을 고쳐야 하는지의 갈래. */
const MISSING_TEXT: Record<AutoMissingKind, string> = {
  project_key: '과제',
  revision: '개발 단계',
  input: '입력',
  human_input: '사람 확인',
  infra: '설비',
  permission: '권한',
}

function errorOf(caught: unknown): Error {
  return caught instanceof Error ? caught : new Error('알 수 없는 오류')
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

      <Runs />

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
          '공유 폴더가 준비되었습니다. 다 만든 자동 실행은 이곳으로 저절로 내보냅니다.'}
      </p>
    </section>
  )
}

/** 자동 실행 — 최근 것부터. 이름을 누르면 DOE 화면(설계점 · 내보내기)으로 간다. */
function Runs() {
  const rows = useResource(() => autopipeApi.runs(), [])
  return (
    <section className="space-y-2" aria-label="자동 실행">
      <div className="flex items-center gap-2">
        <h2 className="text-sm font-medium">자동 실행</h2>
        <span className="text-muted-foreground text-xs">최근 50개</span>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={() => rows.reload()}>
          <RefreshCw className="mr-1 size-4" />
          새로 고침
        </Button>
      </div>
      {rows.error && <ErrorNotice error={rows.error} />}
      {rows.data && rows.data.length === 0 && (
        <p className="text-muted-foreground text-sm">아직 엔진이 건 실행이 없습니다.</p>
      )}
      {rows.data && rows.data.length > 0 && (
        <ul className="divide-y rounded-md border">
          {rows.data.map((row) => (
            <RunItem key={row.run_ref} row={row} onChanged={() => rows.reload()} />
          ))}
        </ul>
      )}
    </section>
  )
}

function RunItem({ row, onChanged }: { row: AutoRunRow; onChanged: () => void }) {
  const [sharing, setSharing] = useState(false)
  const subject = [row.project, row.revision].filter(Boolean).join(' · ')
  // 설계점을 하나라도 만든 실패만 — 내보낼 것이 있어야 사람이 쓴다.
  const canShare = row.state === 'failed' && row.points_done > 0
  return (
    <li className="space-y-1 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Link to={`/doe/${row.run_ref}`} className="font-medium hover:underline">
          {row.name}
        </Link>
        <span className={`text-xs ${STATE_CLASS[row.state]}`}>{STATE_TEXT[row.state]}</span>
        <span className="text-muted-foreground ml-auto text-xs">{shownDateTime(row.created_at)}</span>
        {canShare && (
          <Button size="sm" variant="outline" onClick={() => setSharing(true)}>
            다시 내보내기
          </Button>
        )}
      </div>
      <div className="text-muted-foreground flex flex-wrap gap-x-3 text-xs">
        <span>과제 {subject || '—'}</span>
        <code>{row.profile}</code>
        <span>
          설계점 {row.points_done}/{row.points_total}
          {row.points_failed > 0 && ` (실패 ${row.points_failed})`}
        </span>
        {row.exported_at && <span>내보냄 {shownDateTime(row.exported_at)}</span>}
      </div>
      {row.detail && (
        <p className={row.state === 'failed' ? 'text-destructive text-xs' : 'text-muted-foreground text-xs'}>
          {row.detail}
        </p>
      )}
      {row.state === 'failed' && row.shared_at && (
        <p className="text-muted-foreground text-xs">
          사람용으로 내보냄 {shownDateTime(row.shared_at)} — 엔진에는 실패로 남습니다.
        </p>
      )}
      {sharing && (
        <ShareAgainDialog
          row={row}
          onClose={() => setSharing(false)}
          onDone={() => {
            setSharing(false)
            onChanged()
          }}
        />
      )}
    </li>
  )
}

/**
 * 실패한 자동 실행을 사람용으로 다시 내보낸다. 엔진은 끝 상태를 받으면 그 실행을 다시 묻지 않고,
 * 다시 돌릴 때는 새 실행으로 오므로 상태는 실패로 둔다(ADR 0016 의 7).
 */
function ShareAgainDialog({ row, onClose, onDone }: { row: AutoRunRow; onClose: () => void; onDone: () => void }) {
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  async function share() {
    setError(null)
    setBusy(true)
    try {
      await autopipeApi.shareAgain(row.run_ref)
      onDone()
    } catch (caught) {
      setError(errorOf(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>다시 내보내기 — {row.name}</DialogTitle>
          <DialogDescription>
            만든 설계점 {row.points_done}개를 공유 폴더로 다시 내보냅니다. 사람이 해석에 쓸 수 있습니다.
          </DialogDescription>
        </DialogHeader>
        <p className="text-sm">
          엔진에는 실패로 남습니다. 엔진에서 다시 돌리려면 포털에서 규칙의 새 판을 저장하고 ‘지금 실행’ 하십시오.
        </p>
        {error && <ErrorNotice error={error} />}
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button onClick={share} disabled={busy}>
            내보내기
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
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
          <DialogTitle>이 과제로 확인 — {profile.title}</DialogTitle>
          <DialogDescription>
            엔진이 이 과제로 이 profile 을 걸 때 받을 답을 미리 봅니다. 아무것도 만들지 않으며,
            꺼진 profile 도 볼 수 있습니다.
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
        <p className="text-emerald-700 dark:text-emerald-400">준비되었습니다 — 엔진이 걸 수 있습니다.</p>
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
    <ul className="space-y-1 rounded-md border p-3 text-sm" aria-label="빠진 것">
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
  const [seen, setSeen] = useState<AutoProfilePreview | null>(null)

  function parsed(): Partial<AutoProfileBody> | null {
    try {
      return JSON.parse(text) as Partial<AutoProfileBody>
    } catch {
      setError(new Error('내용이 JSON 형식이 아닙니다.'))
      return null
    }
  }

  async function look() {
    setError(null)
    setSeen(null)
    const body = parsed()
    if (!body) return
    setBusy(true)
    try {
      setSeen(await autopipeApi.preview(body))
    } catch (caught) {
      setError(errorOf(caught))
    } finally {
      setBusy(false)
    }
  }

  async function save() {
    setError(null)
    const body = parsed()
    if (!body) return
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
              onChange={(event) => {
                setText(event.target.value)
                setSeen(null)
              }}
            />
            <p className="text-muted-foreground text-xs">
              factors · method(factorial · lhs · sobol) · samples · seed · constraints · outputs.
              인자 하나는 구간이면 {'{"name", "mode": "range", "start", "end", "steps"}'}, 값 목록이면{' '}
              {'{"name", "mode": "list", "values": [...]}'} 입니다. 인자 이름은 과제 작업의 도면 변수와
              맞아야 하며, 엔진이 확인할 때 봅니다.
            </p>
          </div>
          {seen && <PreviewNote seen={seen} same={profile?.current.content_sha256 === seen.content_sha256} />}
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button variant="outline" onClick={look} disabled={busy}>
            미리 보기
          </Button>
          <Button onClick={save} disabled={busy || !title.trim() || (!profile && !slug.trim())}>
            저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

/** 미리 보기의 답 — 설계점 수, 지금 판과 같은지, 엔진이 걸면 막힐 것. */
function PreviewNote({ seen, same }: { seen: AutoProfilePreview; same: boolean }) {
  return (
    <section className="space-y-1 rounded-md border p-3 text-sm" aria-label="미리 보기">
      <p>
        설계점 {seen.points}개{seen.body.constraints.length > 0 && ' (제약을 거르기 전)'} · 서버 상한{' '}
        {seen.max_points}개
      </p>
      {same && <p className="text-muted-foreground text-xs">지금 판과 같습니다 — 저장해도 새 판이 생기지 않습니다.</p>}
      {seen.warnings.map((one) => (
        <p key={one} className="text-destructive text-xs">
          {one}
        </p>
      ))}
    </section>
  )
}

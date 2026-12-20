/**
 * 자동 실행 목록 — 엔진이 건 실행을 최근 것부터 한 쪽씩. 상태는 엔진이 받는 `auto_status` 와 같은
 * 셈이고(ADR 0016 의 7), 거르기 · 찾기 · 쪽 넘기기는 서버가 한다. 이름을 누르면 DOE 화면으로 간다.
 */

import { useState } from 'react'
import { Link } from 'react-router-dom'
import { RefreshCw } from 'lucide-react'

import { autopipeApi } from '@/modules/autopipe/api'
import type { AutoRunRow, AutoRunState } from '@/modules/autopipe/api'
import { useDisplay } from '@/shared/api/display'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { Pagination } from '@/shared/components/Pagination'
import { SearchBox } from '@/shared/components/SearchBox'
import { StatusBadge, statusLabel } from '@/shared/components/StatusBadge'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { useResource } from '@/shared/hooks/useResource'
import { shownDateTime } from '@/shared/lib/datetime'

/** 거르개의 차례 — 사람이 손댈 것(실패)부터. */
const STATES: AutoRunState[] = ['failed', 'running', 'queued', 'done', 'cancelled']

export function AutoRuns() {
  const [offset, setOffset] = useState(0)
  const [state, setState] = useState<AutoRunState | ''>('')
  const [q, setQ] = useState('')
  const PAGE = useDisplay().list_page_size
  const page = useResource(() => autopipeApi.runs({ offset, limit: PAGE, state, q }), [offset, PAGE, state, q])
  const rows = page.data?.items ?? []

  function refilter(apply: () => void) {
    apply()
    setOffset(0)
  }

  return (
    <section className="space-y-2" aria-label="자동 실행">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-medium">자동 실행</h2>
        <Button size="sm" variant="ghost" className="ml-auto" onClick={() => page.reload()}>
          <RefreshCw className="mr-1 size-4" />
          새로고침
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap items-center gap-1" role="group" aria-label="상태 필터">
          {(['', ...STATES] as const).map((one) => (
            <button
              key={one || 'all'}
              type="button"
              aria-pressed={state === one}
              onClick={() => refilter(() => setState(one))}
              className={`rounded-md border px-2.5 py-1 text-xs ${state === one ? 'bg-primary text-primary-foreground border-primary' : 'hover:bg-accent'}`}
            >
              {one ? statusLabel('run', one) : '전체'}
            </button>
          ))}
        </div>
        <SearchBox value={q} onChange={(next) => refilter(() => setQ(next))} placeholder="과제 key, 작업, profile로 검색" />
      </div>
      <ErrorNotice error={page.error} />
      {page.data && rows.length === 0 && (
        <p className="text-muted-foreground text-sm">
          {state || q ? '조건에 맞는 자동 실행이 없습니다.' : '자동 실행이 없습니다. 포털의 엔진이 형상 DOE를 실행하면 여기에 표시됩니다.'}
        </p>
      )}
      {rows.length > 0 && (
        <ul className="divide-y rounded-md border">
          {rows.map((row) => (
            <RunItem key={row.run_ref} row={row} onChanged={() => page.reload()} />
          ))}
        </ul>
      )}
      {page.data && <Pagination total={page.data.total} limit={page.data.limit} offset={page.data.offset} onChange={setOffset} />}
    </section>
  )
}

function RunItem({ row, onChanged }: { row: AutoRunRow; onChanged: () => void }) {
  const [sharing, setSharing] = useState(false)
  const subject = [row.project, row.revision].filter(Boolean).join(' · ')
  // 설계점을 하나라도 만든 실패만 — 내보낼 것이 있어야 쓴다.
  const canShare = row.state === 'failed' && row.points_done > 0
  return (
    <li className="space-y-1 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <Link to={`/doe/${row.run_ref}`} className="font-medium hover:underline">
          {row.name}
        </Link>
        <StatusBadge kind="run" value={row.state} />
        <span className="text-muted-foreground ml-auto text-xs">{shownDateTime(row.created_at)}</span>
        {canShare && (
          <Button size="sm" variant="outline" onClick={() => setSharing(true)}>
            다시 내보내기
          </Button>
        )}
      </div>
      <div className="text-muted-foreground flex flex-wrap gap-x-3 text-xs">
        <span>과제 {subject || '(없음)'}</span>
        <code>{row.profile}</code>
        <span>
          설계점 {row.points_done}/{row.points_total}
          {row.points_failed > 0 && ` (실패 ${row.points_failed})`}
        </span>
        {row.exported_at && <span>내보내기 {shownDateTime(row.exported_at)}</span>}
      </div>
      {row.detail && <p className={row.state === 'failed' ? 'text-destructive text-xs' : 'text-muted-foreground text-xs'}>{row.detail}</p>}
      {row.state === 'failed' && row.shared_at && (
        <p className="text-muted-foreground text-xs">
          {shownDateTime(row.shared_at)}에 공유 폴더로 다시 내보냈습니다. 엔진에는 실패로 남습니다.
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
 * 실패한 자동 실행의 폴더를 해석에 쓰도록 다시 내보낸다. 엔진은 끝 상태를 받으면 그 실행을 다시 묻지
 * 않고, 다시 돌릴 때는 새 실행으로 오므로 상태는 실패로 둔다(ADR 0016 의 7).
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
      setError(caught instanceof Error ? caught : new Error('알 수 없는 오류가 발생했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>다시 내보내기</DialogTitle>
          <DialogDescription>
            ‘{row.name}’에서 생성된 설계점 {row.points_done}개를 공유 폴더로 다시 내보냅니다. 내보낸 폴더는 해석에 사용할 수 있습니다.
          </DialogDescription>
        </DialogHeader>
        <p className="text-sm">
          엔진에는 실패로 남습니다. 엔진에서 다시 실행하려면 포털에서 규칙의 새 판을 저장한 뒤 ‘지금 실행’을 클릭하십시오.
        </p>
        <ErrorNotice error={error} />
        <DialogFooter>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button onClick={share} disabled={busy}>
            {busy ? '내보내는 중…' : '내보내기'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

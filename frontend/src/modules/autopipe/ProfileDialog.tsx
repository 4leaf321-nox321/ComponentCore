/**
 * profile 을 만들고 고치는 창 — **폼이 기본이고 JSON 은 나머지를 위한 길이다.**
 *
 * 폼은 치수 변수(구간 · 값 목록 · 고정)와 방식 · 제약식 · 출력을 고친다. 재료 · 조건 · 배율 변수는
 * 작업의 해석 조건을 알아야 칸을 그릴 수 있는데 profile 은 작업을 모른다 — 그런 줄은 **건드리지 않고
 * 그대로 실어** 보내고, 고치려면 JSON 으로 바꾼다.
 *
 * 설계점 수는 치는 대로 서버가 센다(저장 때와 같은 검사, 저장하지 않는다).
 */

import { useEffect, useState } from 'react'

import { autopipeApi } from '@/modules/autopipe/api'
import type { AutoProfile, AutoProfileBody, AutoProfilePreview } from '@/modules/autopipe/api'
import type { Factor } from '@/modules/doe/api'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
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

/** 서버의 기본값과 같다(`AutoProfileBody`) — JSON 에서 빠진 칸을 폼이 채울 때도 쓴다. */
const EMPTY: AutoProfileBody = { factors: [], method: 'factorial', samples: 20, seed: 1, constraints: [], outputs: [] }

const STARTER: AutoProfileBody = { ...EMPTY, factors: [{ name: '두께', mode: 'range', start: 1, end: 3, steps: 3 }] }

/** 폼이 칸을 그리는 방식 — 나머지(재료 · 조건 · 배율)는 JSON 에서만 고친다. */
const FORM_MODES = { range: '구간', list: '값 목록', fixed: '고정' } as const
type FormMode = keyof typeof FORM_MODES
const OTHER_MODES: Record<string, string> = { material: '재료', choice: '해석 조건', scale: '배율' }

/** 폼의 칸 — 숫자 칸은 비울 수 있어야 다 지우고 처음부터 친다. */
type Draft = Omit<AutoProfileBody, 'samples' | 'seed'> & { samples: number | null; seed: number | null }

function numberOrNull(text: string): number | null {
  if (text.trim() === '') return null
  const value = Number(text)
  return Number.isFinite(value) ? value : null
}

const inForm = (mode: string | undefined): mode is FormMode => (mode ?? 'fixed') in FORM_MODES

/** 방식을 바꾸면 그 방식의 칸만 새로 — 옛 방식의 값이 남으면 같은 profile 이 다른 해시가 된다. */
function changedMode(factor: Factor, mode: FormMode): Factor {
  const values = (factor.values ?? []).map(Number).filter(Number.isFinite)
  const low = factor.mode === 'list' && values.length ? Math.min(...values) : (factor.start ?? factor.value ?? null)
  const high = factor.mode === 'list' && values.length ? Math.max(...values) : (factor.end ?? factor.value ?? null)
  const base = { name: factor.name, mode, ...(factor.resolution != null ? { resolution: factor.resolution } : {}) }
  if (mode === 'range') return { ...base, start: low, end: high, steps: values.length > 1 ? values.length : 3 }
  if (mode === 'list') return { ...base, values: [...new Set([low, high])].filter((one) => one != null) }
  return { ...base, value: low }
}

function factorReady(factor: Factor): boolean {
  if (!factor.name?.trim()) return false
  if (factor.mode === 'range') return factor.start != null && factor.end != null && factor.steps != null
  if (factor.mode === 'list') return (factor.values ?? []).length > 0
  if ((factor.mode ?? 'fixed') === 'fixed') return factor.value != null
  return true
}

/** 보낼 내용 — 아직 덜 채웠으면 null. 빈 제약식 줄은 싣지 않는다. */
function bodyOf(draft: Draft): AutoProfileBody | null {
  const sampled = draft.method !== 'factorial'
  if (!draft.factors.every(factorReady) || (sampled && draft.samples == null)) return null
  return {
    ...draft,
    factors: draft.factors.map((one) => ({ ...one, name: one.name.trim() })),
    samples: draft.samples ?? EMPTY.samples,
    seed: draft.seed ?? EMPTY.seed,
    constraints: draft.constraints.map((one) => one.trim()).filter(Boolean),
  }
}

function readJson(text: string): AutoProfileBody | null {
  try {
    const raw: unknown = JSON.parse(text)
    if (typeof raw !== 'object' || raw === null || Array.isArray(raw)) return null
    const body = { ...EMPTY, ...(raw as Partial<AutoProfileBody>) }
    const listed = Array.isArray(body.factors) && body.factors.every((one) => typeof one === 'object' && one !== null)
    return listed && Array.isArray(body.constraints) && Array.isArray(body.outputs) ? body : null
  } catch {
    return null
  }
}

export function ProfileDialog({ profile, onClose, onSaved }: { profile: AutoProfile | null; onClose: () => void; onSaved: () => void }) {
  const [slug, setSlug] = useState(profile?.slug ?? '')
  const [title, setTitle] = useState(profile?.title ?? '')
  const [draft, setDraft] = useState<Draft>(profile?.current.body ?? STARTER)
  /** null 이면 폼, 글이면 JSON 으로 고치는 중. */
  const [text, setText] = useState<string | null>(null)
  const [seen, setSeen] = useState<AutoProfilePreview | null>(null)
  const [seenError, setSeenError] = useState<Error | null>(null)
  const [error, setError] = useState<Error | null>(null)
  const [busy, setBusy] = useState(false)

  const body = text === null ? bodyOf(draft) : readJson(text)
  const key = body ? JSON.stringify(body) : ''

  // 치는 대로 센다 — 조금 쉬었다가 묻고, 늦게 온 옛 답은 버린다.
  useEffect(() => {
    setSeen(null)
    setSeenError(null)
    if (!key) return
    let alive = true
    const timer = setTimeout(() => {
      autopipeApi
        .preview(JSON.parse(key) as AutoProfileBody)
        .then((got) => alive && setSeen(got))
        .catch((caught: unknown) => alive && setSeenError(caught instanceof Error ? caught : new Error('알 수 없는 오류가 발생했습니다.')))
    }, 300)
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [key])

  function toggleJson() {
    if (text === null) setText(JSON.stringify(body ?? draft, null, 2))
    else if (body) {
      setDraft(body)
      setText(null)
    }
  }

  async function save() {
    if (!body) return
    setError(null)
    setBusy(true)
    try {
      if (profile) await autopipeApi.update(profile.slug, { title: title.trim(), body })
      else await autopipeApi.create({ slug: slug.trim(), title: title.trim(), body })
      onSaved()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('알 수 없는 오류가 발생했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog open onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="max-h-[85vh] overflow-y-auto sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>{profile ? 'profile 수정' : 'profile 생성'}</DialogTitle>
          <DialogDescription>
            {profile
              ? '내용을 변경하면 새 버전이 생성됩니다. 이미 시작된 자동 실행은 이전 버전을 그대로 사용합니다.'
              : '새 profile은 꺼진 상태로 생성됩니다. 과제로 확인한 뒤 켜십시오.'}
          </DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          <ErrorNotice error={error} />
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <Label htmlFor="ap-slug">id</Label>
              <Input id="ap-slug" value={slug} disabled={profile !== null} placeholder="bracket-doe" onChange={(event) => setSlug(event.target.value)} />
              <p className="text-muted-foreground text-xs">엔진의 규칙에서 사용하는 이름입니다(소문자, 숫자, -). 생성한 뒤에는 변경할 수 없습니다.</p>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor="ap-title">제목</Label>
              <Input id="ap-title" value={title} onChange={(event) => setTitle(event.target.value)} />
            </div>
          </div>
          {text === null ? (
            <BodyForm draft={draft} onChange={setDraft} />
          ) : (
            <div className="space-y-1.5">
              <Label htmlFor="ap-body">내용(JSON)</Label>
              <Textarea id="ap-body" className="min-h-64 font-mono text-xs" value={text} onChange={(event) => setText(event.target.value)} />
              {!body && <p className="text-destructive text-xs">내용이 올바른 JSON 형식이 아닙니다. factors, constraints, outputs는 목록이어야 합니다.</p>}
            </div>
          )}
          <p className="text-muted-foreground text-xs">
            변수 이름은 과제 태그가 있는 작업의 도면 변수와 같아야 합니다. 이름이 맞는지는 ‘확인’에서 과제별로 검사합니다.
          </p>
          <PreviewNote waiting={!body && text === null} seen={seen} error={seenError} same={profile?.current.content_sha256 === seen?.content_sha256} />
        </div>
        <DialogFooter>
          <Button variant="ghost" className="sm:mr-auto" onClick={toggleJson} disabled={text !== null && !body}>
            {text === null ? 'JSON으로 편집' : '폼으로 편집'}
          </Button>
          <Button variant="outline" onClick={onClose}>
            취소
          </Button>
          <Button onClick={save} disabled={busy || !body || !title.trim() || (!profile && !slug.trim())}>
            {busy ? '저장 중…' : '저장'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

const FIELD = 'bg-background h-8 rounded border px-2 text-xs'

function BodyForm({ draft, onChange }: { draft: Draft; onChange: (next: Draft) => void }) {
  const set = (patch: Partial<Draft>) => onChange({ ...draft, ...patch })
  const setFactor = (index: number, next: Factor) => set({ factors: draft.factors.map((one, i) => (i === index ? next : one)) })
  const add = 'text-muted-foreground hover:text-foreground ml-auto font-normal'
  return (
    <div className="space-y-3">
      <div className="rounded-md border" role="group" aria-label="변수">
        <div className="bg-muted/40 flex items-center border-b px-3 py-2 text-xs font-medium">
          <span>변수</span>
          <button type="button" className={add} onClick={() => set({ factors: [...draft.factors, { name: '', mode: 'range', start: null, end: null, steps: 3 }] })}>
            + 변수 추가
          </button>
        </div>
        {draft.factors.length === 0 && (
          <p className="text-muted-foreground px-3 py-2 text-xs">변수가 없습니다. 작업의 현재 도면 그대로 설계점 1개를 생성합니다.</p>
        )}
        {/* 줄을 더하거나 빼면 다시 그린다 — 자리로만 세면 지운 줄의 글이 다음 줄에 남는다. */}
        {draft.factors.map((factor, index) => (
          <FactorRow
            key={`${draft.factors.length}-${index}`}
            index={index}
            factor={factor}
            onChange={(next) => setFactor(index, next)}
            onRemove={() => set({ factors: draft.factors.filter((_, i) => i !== index) })}
          />
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-3 text-xs">
        <label className="flex items-center gap-1">
          <span className="text-muted-foreground">방법</span>
          <select aria-label="방법" className={FIELD} value={draft.method} onChange={(e) => set({ method: e.target.value as Draft['method'] })}>
            <option value="factorial">전체 조합</option>
            <option value="lhs">LHS</option>
            <option value="sobol">Sobol</option>
          </select>
        </label>
        {draft.method !== 'factorial' && (
          <>
            <NumberField label="표본 수" value={draft.samples} min={1} onChange={(samples) => set({ samples })} />
            <NumberField label="시드" value={draft.seed} onChange={(seed) => set({ seed })} />
          </>
        )}
        <label className="flex h-8 items-center gap-1.5">
          <input type="checkbox" checked={draft.outputs.includes('midsurface')} onChange={(e) => set({ outputs: e.target.checked ? ['midsurface'] : [] })} />
          중간면 STEP 출력
        </label>
      </div>

      <div className="rounded-md border" role="group" aria-label="제약식">
        <div className="bg-muted/40 flex items-center border-b px-3 py-2 text-xs font-medium">
          <span>제약식 (위반하는 조합은 생성하지 않음)</span>
          <button type="button" className={add} onClick={() => set({ constraints: [...draft.constraints, ''] })}>
            + 제약 추가
          </button>
        </div>
        {draft.constraints.length === 0 ? (
          <p className="text-muted-foreground px-3 py-2 text-xs">
            예: <code>4 &lt;= 두께 &lt;= 높이 / 2</code>
          </p>
        ) : (
          draft.constraints.map((one, index) => (
            <div key={index} className="flex items-center gap-2 border-b px-3 py-1.5 last:border-b-0">
              <Input
                value={one}
                aria-label={`제약 ${index + 1}`}
                placeholder="간격 > 2 * 지름"
                className="h-8 flex-1 font-mono text-xs"
                onChange={(e) => set({ constraints: draft.constraints.map((was, i) => (i === index ? e.target.value : was)) })}
              />
              <RemoveButton label={`제약 ${index + 1} 제거`} onClick={() => set({ constraints: draft.constraints.filter((_, i) => i !== index) })} />
            </div>
          ))
        )}
      </div>
    </div>
  )
}

function FactorRow({ index, factor, onChange, onRemove }: { index: number; factor: Factor; onChange: (next: Factor) => void; onRemove: () => void }) {
  const label = `변수 ${index + 1}`
  const mode = factor.mode ?? 'fixed'
  if (!inForm(mode)) {
    return (
      <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-xs last:border-b-0">
        <span className="w-32 truncate font-mono">{factor.name}</span>
        <span>{OTHER_MODES[mode] ?? mode}</span>
        <span className="text-muted-foreground min-w-0 flex-1 break-words">
          {(factor.values ?? []).join(', ')} (JSON에서만 수정할 수 있습니다)
        </span>
        <RemoveButton label={`${label} 제거`} onClick={onRemove} />
      </div>
    )
  }
  return (
    <div className="flex flex-wrap items-center gap-2 border-b px-3 py-2 text-xs last:border-b-0">
      <Input aria-label={`${label} 이름`} value={factor.name} placeholder="두께" className="h-8 w-32 font-mono text-xs" onChange={(e) => onChange({ ...factor, name: e.target.value })} />
      <select aria-label={`${label} 방식`} className={FIELD} value={mode} onChange={(e) => onChange(changedMode(factor, e.target.value as FormMode))}>
        {Object.entries(FORM_MODES).map(([value, shown]) => (
          <option key={value} value={value}>
            {shown}
          </option>
        ))}
      </select>
      {mode === 'range' && (
        <>
          <NumberField label="시작" name={`${label} 시작`} value={factor.start ?? null} onChange={(start) => onChange({ ...factor, start })} />
          <NumberField label="끝" name={`${label} 끝`} value={factor.end ?? null} onChange={(end) => onChange({ ...factor, end })} />
          <NumberField label="단계" name={`${label} 단계`} value={factor.steps ?? null} min={1} onChange={(steps) => onChange({ ...factor, steps })} />
        </>
      )}
      {mode === 'list' && <ValuesField name={`${label} 값 목록`} values={factor.values ?? []} onChange={(values) => onChange({ ...factor, values })} />}
      {mode === 'fixed' && <NumberField label="값" name={`${label} 값`} value={factor.value ?? null} onChange={(value) => onChange({ ...factor, value })} />}
      <span className="ml-auto" />
      <RemoveButton label={`${label} 제거`} onClick={onRemove} />
    </div>
  )
}

function NumberField({ label, name, value, min, onChange }: { label: string; name?: string; value: number | null; min?: number; onChange: (next: number | null) => void }) {
  return (
    <label className="flex items-center gap-1">
      <span className="text-muted-foreground">{label}</span>
      <Input type="number" step="any" aria-label={name ?? label} min={min} value={value ?? ''} className="h-8 w-20 text-xs" onChange={(e) => onChange(numberOrNull(e.target.value))} />
    </label>
  )
}

/** 쉼표로 나눈 값 — 친 글은 그대로 두고(「1, 」 에서 쉼표가 사라지지 않게) 값만 올린다. 숫자가 아닌
 * 낱말은 글자로 실어 서버가 짚게 한다. 지워 버리면 친 것과 다른 profile 이 저장된다. */
function ValuesField({ name, values, onChange }: { name: string; values: NonNullable<Factor['values']>; onChange: (next: NonNullable<Factor['values']>) => void }) {
  const [text, setText] = useState(values.join(', '))
  return (
    <Input
      aria-label={name}
      value={text}
      placeholder="6, 8, 10"
      className="h-8 w-56 font-mono text-xs"
      onChange={(e) => {
        setText(e.target.value)
        const words = e.target.value.split(/[,\s]+/).filter(Boolean)
        onChange(words.map((one) => (Number.isFinite(Number(one)) ? Number(one) : one)))
      }}
    />
  )
}

function RemoveButton({ label, onClick }: { label: string; onClick: () => void }) {
  return (
    <button type="button" className="text-muted-foreground hover:text-foreground text-xs" aria-label={label} onClick={onClick}>
      제거
    </button>
  )
}

/** 저장하기 전에 보는 것 — 설계점 수, 현재 버전과 같은지, 실행하면 차단될 까닭. */
function PreviewNote({ waiting, seen, error, same }: { waiting: boolean; seen: AutoProfilePreview | null; error: Error | null; same: boolean }) {
  return (
    <section className="min-h-12 space-y-1 rounded-md border p-3 text-sm" aria-label="미리보기" aria-live="polite">
      {waiting && <p className="text-muted-foreground text-xs">빈 입력란을 채우면 설계점 수를 계산합니다.</p>}
      {error && <p className="text-destructive text-xs">{error.message}</p>}
      {seen && (
        <p>
          설계점 {seen.points}개{seen.body.constraints.length > 0 && ' (제약 적용 전)'}, 서버 상한 {seen.max_points}개
        </p>
      )}
      {seen && same && <p className="text-muted-foreground text-xs">현재 버전과 내용이 같습니다. 저장해도 새 버전이 생성되지 않습니다.</p>}
      {seen?.warnings.map((one) => (
        <p key={one} className="text-destructive text-xs">
          {one}
        </p>
      ))}
    </section>
  )
}

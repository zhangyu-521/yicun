import { useState } from 'react'
import { AlertCircle, Building2, Copy, Hotel, LoaderCircle, MapPin, Phone, RefreshCw, Trash2, Upload, UserRound } from 'lucide-react'
import { toast } from 'sonner'
import { AddressDialog } from '@/components/AddressDialog'
import { AuthDialog } from '@/components/AuthDialog'
import { Button } from '@/components/ui/button'
import { copyText } from '@/lib/clipboard'
import { cn } from '@/lib/utils'
import { useAddresses } from '@/store/AddressContext'
import { useAuth } from '@/store/AuthContext'
import type { AddressEntry, AddressKind } from '@/types'

const kindMeta = {
  hotel: { label: '住宿', icon: Hotel },
  company: { label: '公司', icon: Building2 },
  other: { label: '其他', icon: MapPin },
}

type Filter = 'all' | AddressKind

export default function AddressesPage() {
  const { session } = useAuth()
  const {
    addresses: remoteAddresses,
    status,
    error,
    saving,
    migrating,
    legacyCount,
    migrationDismissed,
    dismissMigration,
    reloadAddresses,
    deleteAddress,
    migrateLocalAddresses,
  } = useAddresses()
  const [filter, setFilter] = useState<Filter>('all')
  const [deletingId, setDeletingId] = useState<string | null>(null)
  const addresses = filter === 'all'
    ? remoteAddresses
    : remoteAddresses.filter((entry) => entry.kind === filter)

  function formatAddress(entry: AddressEntry) {
    return `${entry.name} ${entry.phone}\n${entry.address}${entry.note ? `\n备注：${entry.note}` : ''}`
  }

  async function handleCopy(entry: AddressEntry) {
    try {
      await copyText(formatAddress(entry))
      toast.success('已复制')
    } catch {
      toast.error('复制失败')
    }
  }

  async function handleDelete(entry: AddressEntry) {
    if (!window.confirm(`确定删除「${entry.name}」的这条地址吗？`)) return
    setDeletingId(entry.id)
    try {
      await deleteAddress(entry.id)
      toast.success('已删除')
    } catch (reason) {
      toast.error(reason instanceof Error ? reason.message : '删除失败')
    } finally {
      setDeletingId(null)
    }
  }

  async function handleMigration() {
    try {
      await migrateLocalAddresses()
      toast.success('已导入')
    } catch (reason) {
      toast.error(reason instanceof Error ? reason.message : '导入中断')
    }
  }

  return (
    <div className="mx-auto w-full max-w-6xl px-5 py-8 sm:px-8 md:py-12 lg:px-12">


      {!session ? (
        <section className="mt-8 rounded-3xl border border-[var(--line)] bg-[var(--surface)] px-6 py-14 text-center shadow-[var(--shadow-soft)]">
          <span className="mx-auto grid size-12 place-items-center rounded-full bg-[var(--nav-active)] text-[var(--primary)]">
            <UserRound className="size-5" aria-hidden="true" />
          </span>
          <h2 className="font-display mt-5 text-2xl font-semibold">登录后同步地址</h2>
          <div className="mt-6">
            <AuthDialog primary />
          </div>
        </section>
      ) : (
        <>
          {legacyCount > 0 && !migrationDismissed && (
            <section className="mt-6 rounded-2xl border border-[var(--line)] bg-[var(--nav-hover)] p-5" aria-labelledby="migration-heading">
              <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                <h2 id="migration-heading" className="font-display text-lg font-semibold">发现 {legacyCount} 条本机地址</h2>
                <div className="flex flex-wrap items-center gap-2">
                  <Button type="button" onClick={handleMigration} disabled={migrating} aria-label="导入当前账号" className="min-h-11 rounded-full px-5">
                    {migrating ? <LoaderCircle className="animate-spin" aria-hidden="true" /> : <Upload aria-hidden="true" />}
                    {migrating ? '导入中' : '导入'}
                  </Button>
                  <button type="button" onClick={dismissMigration} aria-label="暂不导入" className="min-h-11 cursor-pointer rounded-full px-4 text-sm text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]">
                    忽略
                  </button>
                </div>
              </div>
            </section>
          )}

          {error && (
            <section className="mt-6 flex flex-col gap-3 rounded-2xl border border-[var(--danger)]/30 bg-[var(--danger-soft)] p-4 text-[var(--danger)] sm:flex-row sm:items-center sm:justify-between" role="alert">
              <p className="flex items-start gap-2 text-sm leading-6">
                <AlertCircle className="mt-1 size-4 shrink-0" aria-hidden="true" />
                <span>{error}</span>
              </p>
              <button type="button" onClick={reloadAddresses} aria-label="重新连接" className="flex min-h-11 shrink-0 cursor-pointer items-center justify-center gap-2 rounded-full px-4 text-sm font-medium focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]">
                <RefreshCw className="size-4" aria-hidden="true" />
                重试
              </button>
            </section>
          )}

          {status === 'loading' && remoteAddresses.length === 0 ? (
            <div className="mt-8 flex min-h-64 flex-col items-center justify-center rounded-3xl border border-[var(--line)] bg-[var(--surface)] text-[var(--muted-foreground)]">
              <LoaderCircle className="size-6 animate-spin text-[var(--primary)]" aria-hidden="true" />
              <p className="mt-3 text-sm">加载中</p>
            </div>
          ) : status === 'error' && remoteAddresses.length === 0 ? null : (
            <>
              <section className="mt-7 flex flex-wrap items-center justify-between gap-x-2 gap-y-2 sm:flex-nowrap" aria-label="地址筛选">
                <div className="flex min-w-0 items-center gap-1 sm:gap-2">
                  {([
                    ['all', '全部'], ['hotel', '住宿'], ['company', '公司'], ['other', '其他'],
                  ] as [Filter, string][]).map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      onClick={() => setFilter(value)}
                      aria-pressed={filter === value}
                      className={cn(
                        'min-h-11 min-w-11 shrink-0 cursor-pointer rounded-full border px-2 text-[13px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:px-6 sm:text-sm',
                        filter === value
                          ? 'border-[var(--primary)] bg-[var(--nav-active)] text-[var(--primary)]'
                          : 'border-[var(--line)] bg-[var(--surface)] text-[var(--muted-foreground)] hover:border-[var(--line-strong)] hover:text-[var(--foreground)]',
                      )}
                    >{label}</button>
                  ))}
                </div>
                <AddressDialog />
              </section>

              <section className="mt-6 grid items-start gap-5 lg:grid-cols-2" aria-label="地址列表">
                {addresses.map((entry) => {
                  const { label, icon: Icon } = kindMeta[entry.kind]
                  return (
                    <article key={entry.id} className="min-w-0 rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow-soft)] sm:p-7">
                      <div className="flex items-center justify-between gap-3">
                        <span className="flex min-h-8 items-center gap-2 rounded-full bg-[var(--nav-active)] px-3 text-sm font-medium text-[var(--primary)]">
                          <Icon className="size-4" aria-hidden="true" />
                          {label}
                        </span>
                        <div className="flex items-center gap-0.5">
                          <button
                            type="button"
                            onClick={() => handleCopy(entry)}
                            className="grid size-11 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                            aria-label={`复制地址：${entry.name}`}
                          >
                            <Copy className="size-4" aria-hidden="true" />
                          </button>
                          <AddressDialog entry={entry} />
                          <button
                            type="button"
                            onClick={() => handleDelete(entry)}
                            disabled={saving}
                            className="grid size-11 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--danger-soft)] hover:text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:opacity-50"
                            aria-label={`删除地址：${entry.name}`}
                          >
                            {deletingId === entry.id ? <LoaderCircle className="size-4 animate-spin" aria-hidden="true" /> : <Trash2 className="size-4" aria-hidden="true" />}
                          </button>
                        </div>
                      </div>
                      <div className="mt-5">
                        <h2 className="font-display text-2xl font-semibold break-words">{entry.name}</h2>
                        <a
                          href={`tel:${entry.phone.replace(/[\s()]/g, '')}`}
                          className="mt-2 inline-flex min-h-11 items-center gap-2 rounded-lg text-base text-[var(--primary)] underline-offset-4 hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                          aria-label={`拨打电话：${entry.phone}`}
                        >
                          <Phone className="size-4" aria-hidden="true" />
                          {entry.phone}
                        </a>
                      </div>
                      <p className="mt-3 whitespace-pre-line text-base leading-7 break-words">{entry.address}</p>
                      {entry.note && <p className="mt-3 border-t border-[var(--line)] pt-3 text-sm leading-6 break-words text-[var(--muted-foreground)]">{entry.note}</p>}
                    </article>
                  )
                })}
              </section>

              {addresses.length === 0 && (
                <section className="mt-6 rounded-3xl border border-dashed border-[var(--line-strong)] px-6 py-16 text-center">
                  <MapPin className="mx-auto size-7 text-[var(--primary)]" aria-hidden="true" />
                  <h2 className="font-display mt-4 text-2xl font-semibold">
                    {remoteAddresses.length === 0 ? '还没有地址' : '这个分类还没有地址'}
                  </h2>
                </section>
              )}
            </>
          )}
        </>
      )}
    </div>
  )
}

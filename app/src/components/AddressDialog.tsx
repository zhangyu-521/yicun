import { useState, type FormEvent } from 'react'
import { Pencil, Plus } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { useAddresses } from '@/store/AddressContext'
import type { AddressEntry, AddressKind } from '@/types'

const fieldClass = 'min-h-12 rounded-xl bg-[var(--field)] px-4 text-base'

export function AddressDialog({ entry }: { entry?: AddressEntry }) {
  const { saveAddress, saving } = useAddresses()
  const [open, setOpen] = useState(false)
  const [kind, setKind] = useState<AddressKind>(entry?.kind ?? 'hotel')
  const [name, setName] = useState(entry?.name ?? '')
  const [phone, setPhone] = useState(entry?.phone ?? '')
  const [address, setAddress] = useState(entry?.address ?? '')
  const [note, setNote] = useState(entry?.note ?? '')
  const [error, setError] = useState('')

  function handleOpenChange(nextOpen: boolean) {
    setOpen(nextOpen)
    if (nextOpen) {
      setKind(entry?.kind ?? 'hotel')
      setName(entry?.name ?? '')
      setPhone(entry?.phone ?? '')
      setAddress(entry?.address ?? '')
      setNote(entry?.note ?? '')
      setError('')
    }
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (!name.trim() || !phone.trim() || !address.trim()) {
      setError('请填写姓名、电话和地址')
      return
    }
    if (!/^[0-9+()\-\s]{5,24}$/.test(phone.trim())) {
      setError('电话格式不完整')
      return
    }
    setError('')
    try {
      await saveAddress(
        {
          kind,
          name: name.trim(),
          phone: phone.trim(),
          address: address.trim(),
          note: note.trim(),
        },
        entry?.id,
      )
      setOpen(false)
      toast.success('已保存')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '保存失败')
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        {entry ? (
          <button
            type="button"
            className="grid size-11 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            aria-label={`编辑地址：${entry.name}`}
          >
            <Pencil className="size-4" aria-hidden="true" />
          </button>
        ) : (
          <Button aria-label="新地址" className="min-h-11 shrink-0 gap-1.5 rounded-full px-4 text-sm whitespace-nowrap sm:px-5">
            <Plus aria-hidden="true" />
            新建
          </Button>
        )}
      </DialogTrigger>
      <DialogContent className="max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-8">
        <form onSubmit={handleSubmit}>
          <DialogHeader className="pr-10">
            <DialogTitle className="font-display text-2xl font-medium">{entry ? '编辑地址' : '新建地址'}</DialogTitle>
            <DialogDescription className="sr-only">保存常用地址，需要时直接复制。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-5 py-6">
            <div className="grid gap-2">
              <Label htmlFor="address-kind">类型</Label>
              <select
                id="address-kind"
                value={kind}
                onChange={(event) => setKind(event.target.value as AddressKind)}
                className="min-h-12 w-full rounded-xl border border-[var(--line)] bg-[var(--field)] px-4 text-base outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              >
                <option value="hotel">住宿</option>
                <option value="company">公司</option>
                <option value="other">其他</option>
              </select>
            </div>
            <div className="grid gap-5 sm:grid-cols-2">
              <div className="grid gap-2">
                <Label htmlFor="address-name">姓名</Label>
                <Input
                  id="address-name"
                  autoFocus
                  autoComplete="name"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  className={fieldClass}
                />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="address-phone">电话</Label>
                <Input
                  id="address-phone"
                  type="tel"
                  autoComplete="tel"
                  value={phone}
                  onChange={(event) => setPhone(event.target.value)}
                  className={fieldClass}
                />
              </div>
            </div>
            <div className="grid gap-2">
              <Label htmlFor="address-detail">地址</Label>
              <Textarea
                id="address-detail"
                autoComplete="street-address"
                value={address}
                onChange={(event) => setAddress(event.target.value)}
                className="min-h-24 rounded-xl bg-[var(--field)] px-4 py-3 text-base leading-7"
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="address-note">备注</Label>
              <Input
                id="address-note"
                value={note}
                onChange={(event) => setNote(event.target.value)}
                className={fieldClass}
              />
            </div>
            {error && <p role="alert" className="text-sm text-[var(--danger)]">{error}</p>}
          </div>
          <DialogFooter>
            <Button type="submit" disabled={saving} className="min-h-11 rounded-full px-6">{saving ? '保存中' : '保存'}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

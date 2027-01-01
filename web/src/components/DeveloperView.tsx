import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { invoke, pickPath } from '@/bridge'
import type { AppState, DevSnapshot, DevStrategy, RecentPack } from '@/bridge/protocol'
import { isInSafeRegion, pointInRect, type RectLike } from '@/lib/safeTriangle'
import { useApp } from '@/store/app'
import { useUi } from '@/store/ui'
import DropZone from './DropZone'
import Floating3DLayer from './Floating3DLayer'
import Icon from './Icon'
import SpecialPeek from './SpecialPeek'
import SubScopeLayer from './SubScopeLayer'
import styles from './DeveloperView.module.css'


/** 锚点（主条目）此刻是否还在行列表的可视区里。
 *  列表容器带 data-rows-scroll；没有时退化成整窗可视区。 */
function isAnchorVisible(anchor: HTMLElement): boolean {
  const a = anchor.getBoundingClientRect()
  const list = anchor.closest('[data-rows-scroll]') as HTMLElement | null
  const box = list ? list.getBoundingClientRect()
    : { top: 0, bottom: window.innerHeight }
  const top = Math.max(box.top, 0)
  const bottom = Math.min(box.bottom, window.innerHeight)
  return Math.min(a.bottom, bottom) - Math.max(a.top, top) > 2
}

/** 稳定的空数组：选择器每次返回新 [] 会让 useSyncExternalStore 无限重渲（React #185）。 */
const NO_RECENT: RecentPack[] = []

const OPTIONS = [
  { id: 'include_hashes', label: '写入文件哈希', desc: '更新时可以逐文件校验，强烈建议保留' },
  { id: 'tamper_proof', label: '完整性签名', desc: '逐条记录内容哈希，玩家端会拒绝被改坏的更新包（不证明来源）' },
  { id: 'precompute_overrides', label: '预计算覆盖文件', desc: '打包时就比对好，玩家端比对更快' },
  // 「最小体积」是旧版内容裁剪开关：新版第一步已经直接选择范围，
  // 继续展示只会让人以为它和下面的压缩格式是同一件事，因此不再暴露。
  { id: 'super_compress', label: 'EAPK2 高压缩（beta）', desc: '改用 EAPK2 容器并压缩存档/JAR，只改变打包方式，不改变第一步选中的内容；需要新版客户端，关闭时导出兼容旧版 ZIP。可与第一步的内容选择同时使用。' },
]

const DEFAULT_OPTIONS: Record<string, boolean> = {
  include_hashes: true,
  tamper_proof: true,
  precompute_overrides: true,
  min_size: false,
  super_compress: false,
}

const LOADERS: Record<string, string> = {
  forge: 'Forge',
  fabric: 'Fabric',
  neoforge: 'NeoForge',
  vanilla: '原版',
}

const fmtInt = (n: number | undefined) => (n ?? 0).toLocaleString('zh-CN')

function fmtBytes(bytes: number | undefined): string {
  const value = Number(bytes) || 0
  if (value < 1024) return `${value} B`
  const units = ['KB', 'MB', 'GB', 'TB']
  let size = value / 1024
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  const digits = size >= 100 ? 0 : size >= 10 ? 1 : 2
  return `${size.toFixed(digits)} ${units[index] ?? 'TB'}`
}

export default function DeveloperView() {
  const dev = useApp((s) => s.state?.dev)
  const connected = useApp((s) => s.connected)
  const pushToast = useApp((s) => s.pushToast)
  const patchState = useApp((s) => s.patchState)
  const setState = useApp((s) => s.setState)
  const openSheet = useUi((s) => s.openSheet)
  const [outName, setOutName] = useState('')
  const [outPath, setOutPath] = useState('')
  const [specialBusy, setSpecialBusy] = useState('')
  const [subBusy, setSubBusy] = useState(false)
  const [subPending, setSubPending] = useState('')
  // PCL 式三步：选条目 → 设策略 → 确认并开始
  const [stage, setStage] = useState<'scope' | 'strategy'>('scope')
  const [scope, setScope] = useState<Set<string>>(new Set())
  const [scopeBusy, setScopeBusy] = useState(false)
  const [estimate, setEstimate] = useState<{ files: number; bytes: number; pack_low: number; pack_high: number } | null>(null)
  // 选择只改变目标，必须显式应用；覆盖和删除都在卡片内二次确认。
  const [presetName, setPresetName] = useState('')
  const [presetNaming, setPresetNaming] = useState(false)
  const [presetDraft, setPresetDraft] = useState('')
  const [presetNotice, setPresetNotice] = useState('')
  const [presetConfirm, setPresetConfirm] = useState<{ action: 'save' | 'delete'; name: string } | null>(null)
  const presetSelectRef = useRef<HTMLSelectElement | null>(null)
  const presetInputRef = useRef<HTMLInputElement | null>(null)
  const presetCancelRef = useRef<HTMLButtonElement | null>(null)
  const presetReturnRef = useRef<HTMLElement | null>(null)
  // 特殊导出选项的悬浮详情（同一套 3D 叠层）
  const [peek, setPeek] = useState<{ key: string; anchor: HTMLElement } | null>(null)
  const peekOpen = useRef<number | null>(null)
  const peekClose = useRef<number | null>(null)
  const peekLayer = useRef<RectLike | null>(null)
  const peekAnchorRect = useRef<RectLike | null>(null)
  const [pendingOp, setPendingOp] = useState<{ key: string; label: string } | null>(null)
  const pendingRef = useRef<string | null>(null)
  // saves / resourcepacks / shaderpacks 的子项：父行悬停后浮出，
  // 而不是把整段列表撑开。安全三角由下面的指针走廊负责。
  // pinned：由点击打开（或点击把悬停打开"钉住"）。悬停打开的浮层被点一下
  // 时不能关——那会让"鼠标刚停下就点"的用户看到浮层反而消失（CI 真机验收
  // 偶发踩到过：悬停已把它打开，紧接着的点击又把它收起）。
  const [subMenu, setSubMenu] = useState<
    { name: string; anchor: HTMLElement; pinned: boolean } | null>(null)
  const subOpen = useRef<number | null>(null)
  const subClose = useRef<number | null>(null)
  const subLayer = useRef<RectLike | null>(null)
  const subDragging = useRef(false)
  const subHoverName = useRef('')
  const rowsRef = useRef<HTMLDivElement | null>(null)
  // 列表滚动位置的"护栏"：勾选/换步骤时选择器或后端快照会让列表被重置到
  // 顶部，玩家刚点的那一行直接跳出视野。这里记下用户最后一次滚动位置，
  // 只在内容签名（可见行 + 步骤）没变、且滚动位置被外部清零时恢复。
  const rowsScroll = useRef(0)
  const rowsGestureAt = useRef(0)
  const rowsRect = useRef<RectLike | null>(null)
  // 锚点矩形缓存：pointermove 不能每条都读布局（否则拖动/移动时强制重排）
  const subAnchorRect = useRef<RectLike | null>(null)

  const beginPending = (key: string, label: string): boolean => {
    if (pendingRef.current) return false
    pendingRef.current = key
    setPendingOp({ key, label })
    return true
  }
  const endPending = () => {
    pendingRef.current = null
    setPendingOp(null)
  }

  const clearPeek = () => {
    if (peekOpen.current !== null) window.clearTimeout(peekOpen.current)
    if (peekClose.current !== null) window.clearTimeout(peekClose.current)
    peekOpen.current = null
    peekClose.current = null
  }

  const hoverPeek = (key: string, anchor: HTMLElement) => {
    clearPeek()
    peekLayer.current = null
    peekOpen.current = window.setTimeout(() => {
      const r = anchor.getBoundingClientRect()
      peekAnchorRect.current = {
        left: r.left, top: r.top, right: r.right, bottom: r.bottom,
        width: r.width, height: r.height,
      }
      setPeek({ key, anchor })
    }, 170)
  }

  const leavePeek = (event: React.PointerEvent) => {
    clearPeek()
    const point = { x: event.clientX, y: event.clientY }
    // 指针从主条目斜着走向子菜单时，不把中间的间隙当成离开。
    if (peek && peekLayer.current && peekAnchorRect.current
        && isInSafeRegion(peekAnchorRect.current, peekLayer.current, point, 12)) {
      return
    }
    peekClose.current = window.setTimeout(() => setPeek(null), 180)
  }

  // 已经打开后仍要跟踪指针：进入安全三角就取消关闭，彻底走出去才收起。
  // 这一步不能只依赖 mouseleave，因为浮层和主条目之间有一段无元素间隙。
  useEffect(() => {
    if (!peek) return
    const onMove = (event: PointerEvent) => {
      const layer = peekLayer.current
      if (!layer) return
      const point = { x: event.clientX, y: event.clientY }
      if (peekAnchorRect.current
          && isInSafeRegion(peekAnchorRect.current, layer, point, 12)) {
        if (peekClose.current !== null) {
          window.clearTimeout(peekClose.current)
          peekClose.current = null
        }
        return
      }
      if (peekClose.current === null) {
        peekClose.current = window.setTimeout(() => setPeek(null), 180)
      }
    }
    window.addEventListener('pointermove', onMove, { passive: true })
    return () => window.removeEventListener('pointermove', onMove)
  }, [peek])

  // 用户自己滚过（wheel/按键/拖动滚动条）才更新"期望位置"；
  // 内容和步骤变化时重置，避免把新列表强行滚到旧位置。
  useEffect(() => {
    const el = rowsRef.current
    if (!el) return
    const note = () => {
      rowsScroll.current = el.scrollTop
      rowsGestureAt.current = performance.now()
    }
    el.addEventListener('scroll', note, { passive: true })
    return () => el.removeEventListener('scroll', note)
  }, [])

  const clearSubTimers = () => {
    if (subOpen.current !== null) window.clearTimeout(subOpen.current)
    if (subClose.current !== null) window.clearTimeout(subClose.current)
    subOpen.current = null
    subClose.current = null
  }

  const hoverSub = (name: string, anchor: HTMLElement) => {
    if (subDragging.current) return
    subHoverName.current = name
    const same = subMenu?.name === name
    clearSubTimers()
    if (same) return
    subLayer.current = null
    subOpen.current = window.setTimeout(() => {
      subOpen.current = null
      // 140ms 内可能已经滚走了：别为看不见的行开浮层
      if (anchor.isConnected && isAnchorVisible(anchor)) {
        setSubMenu({ name, anchor, pinned: false })
      }
    }, 140)
  }

  // 关闭只由窗口级 pointermove 决定（见下面的 effect）：
  // 行上的 pointerleave 会早于/晚于相邻行的 enter 触发，在那里排定时器
  // 会造成"换行闪一下"。拖动期间也不该因为离开行而收起。

  // 滚动/锚点离开视野时用这个：不能 focus 锚点，否则浏览器会把列表滚回去
  const closeSubNoFocus = () => {
    clearSubTimers()
    subLayer.current = null
    subAnchorRect.current = null
    subDragging.current = false
    setSubMenu(null)
  }

  const closeSub = () => {
    const anchorEl = subMenu?.anchor
    closeSubNoFocus()
    // 恢复焦点但不把用户手动滚动过的列表拉回去。
    if (anchorEl?.isConnected) anchorEl.focus?.({ preventScroll: true })
  }

  // 浮层打开后继续跟踪真实指针；安全三角内取消关闭，走出去才收起。
  useEffect(() => {
    if (!subMenu) return
    const measure = () => {
      let anchor: RectLike | null = null
      if (subMenu.anchor.isConnected) {
        const r = subMenu.anchor.getBoundingClientRect()
        anchor = {
          left: r.left, top: r.top, right: r.right, bottom: r.bottom,
          width: r.width, height: r.height,
        }
        subAnchorRect.current = anchor
      }
      const list = rowsRef.current
      let listRect: RectLike | null = null
      if (list) {
        const r = list.getBoundingClientRect()
        listRect = {
          left: r.left, top: r.top, right: r.right, bottom: r.bottom,
          width: r.width, height: r.height,
        }
        rowsRect.current = listRect
      }
      // 主条目滚出列表可视区（或离开视口）后，浮层必须收起：它挂在锚点旁边，
      // 锚点看不见了还留着一块浮层，用户既不知道它属于谁，也没法用鼠标关掉。
      if (anchor && listRect) {
        const visibleTop = Math.max(listRect.top, 0)
        const visibleBottom = Math.min(listRect.bottom, window.innerHeight)
        const seen = Math.min(anchor.bottom, visibleBottom)
              - Math.max(anchor.top, visibleTop)
        if (seen <= 2) {
          closeSubNoFocus()
        }
      }
    }
    measure()
    let raf = 0
    const schedule = () => {
      cancelAnimationFrame(raf)
      raf = requestAnimationFrame(measure)
    }
    window.addEventListener('scroll', schedule, true)
    window.addEventListener('resize', schedule)

    const onMove = (event: PointerEvent) => {
      if (subDragging.current) return
      // 键盘进入或点击钉住后，由 Esc / 再点行名 / 点击外部关闭。
      if (subMenu.pinned || document.activeElement?.closest('[data-kind="sub"]')) return
      const layer = subLayer.current
      if (!layer) return
      const point = { x: event.clientX, y: event.clientY }
      // 在行列表内移动（从 A 行去 B 行）也算"还在菜单里"：
      // 这段时间不关，等 B 行自己的 140ms 打开定时器把内容换过去。
      const inList = rowsRect.current && pointInRect(point, rowsRect.current, 6)
      if (inList || (subAnchorRect.current
          && isInSafeRegion(subAnchorRect.current, layer, point, 14))) {
        if (subClose.current !== null) {
          window.clearTimeout(subClose.current)
          subClose.current = null
        }
        return
      }
      if (subClose.current === null) {
        subClose.current = window.setTimeout(() => {
          subClose.current = null
          // 另一行已经在排队打开（140ms）时不要先关：否则会"关→开"闪一下。
          if (subOpen.current !== null) return
          setSubMenu(null)
        }, 220)
      }
    }
    window.addEventListener('pointermove', onMove, { passive: true })
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('scroll', schedule, true)
      window.removeEventListener('resize', schedule)
      window.removeEventListener('pointermove', onMove)
    }
  }, [subMenu])

  const setSub = async (path: string, checked?: boolean, strategy?: string) => {
    if (!connected || subBusy || scopeBusy || specialBusy || pendingRef.current) return
    setSubBusy(true)
    setSubPending(path)
    try {
      const snap = await invoke<DevSnapshot>('dev.sub.set', { path, checked, strategy })
      if (snap) patchState({ dev: snap })
      if (checked !== undefined) setEstimate(null)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存失败', 'error')
    } finally {
      setSubBusy(false)
      setSubPending('')
    }
  }

  const setSubAll = async (folder: string, checked: boolean) => {
    if (!connected || subBusy || scopeBusy || specialBusy || pendingRef.current) return
    setSubBusy(true)
    setSubPending(`all:${folder}`)
    try {
      const snap = await invoke<DevSnapshot>('dev.sub.all', { folder, checked })
      if (snap) patchState({ dev: snap })
      setEstimate(null)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存失败，请重试', 'error')
    } finally {
      setSubBusy(false)
      setSubPending('')
    }
  }

  const recent = useApp((s) => s.state?.recent ?? NO_RECENT)
  const instance = dev?.instance ?? null
  const specials = dev?.specials ?? []
  const exporting = dev?.phase === 'exporting'
  const loading = dev?.phase === 'loading'
  const pending = dev?.pending ?? null
  const mode = instance ? 'instance' : 'zip'
  const rootPath = instance?.root ?? dev?.source?.path ?? ''

  useEffect(() => {
    const rows = dev?.strategies ?? []
    setScope(new Set(rows.filter((r) => !r.excluded).map((r) => r.name)))
    clearSubTimers()
    setSubMenu(null)
    subLayer.current = null
    subDragging.current = false
    setStage('scope')
    setEstimate(null)
  }, [dev?.instance?.root, dev?.source?.path, dev?.sourceKey])

  // 换实例/换来源时不要把上一个包的预设名挂在新包上（会误以为还在用它）。
  useEffect(() => {
    setPresetName('')
    setPresetNaming(false)
    setPresetDraft('')
    setPresetNotice('')
    setPresetConfirm(null)
  }, [dev?.instance?.root, dev?.source?.path, dev?.sourceKey])

  useLayoutEffect(() => {
    const control = presetConfirm ? presetCancelRef.current : presetNaming ? presetInputRef.current : null
    if (!control) return
    control.focus({ preventScroll: true })
    if (control instanceof HTMLInputElement) control.select()
    // 944×668 下长名称会将确认行推到滚动容器以外，需把整个编辑区滚入视野。
    control.closest('[data-preset-editor]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [presetNaming, presetConfirm])

  useEffect(() => {
    // 来源切换时不能把新包静默写到上一次选择的文件。
    setOutPath('')
    const base = instance?.name ?? dev?.source?.name
    if (!base) return
    const ver = (dev?.version || '').replace(/[^0-9A-Za-z._-]/g, '')
    const stem = base.replace(/\.(zip|mrpack)$/i, '')
    setOutName(`${stem}${ver ? `_${ver}` : ''}_update.eapack`)
  }, [instance?.name, instance?.root, dev?.source?.name, dev?.version, dev?.sourceKey])

  // STEP 1 只有一个动作：把路径交给后端判断（实例目录 / 导出包都行）。
  // 后端只做"认出是什么"就返回，扫描在后台；所以点完不会被卡住。
  const openPath = async (path: string) => {
    if (!connected || !path) return
    try {
      const res = await invoke<{ state: AppState }>('app.pick_pack', { path })
      const next = (res as unknown as { state?: AppState }).state
      if (next) setState(next)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '打不开这个整合包', 'error')
    }
  }

  const openSource = async () => {
    if (!connected) return
    try {
      const path = await pickPath('file', '')
      if (path) await openPath(path)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '选择失败', 'error')
    }
  }

  const openDir = async () => {
    if (!connected) return
    try {
      const path = await pickPath('folder', '')
      if (path) await openPath(path)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '选择失败', 'error')
    }
  }

  // 特殊导出内容：勾一个就重扫一次（后端 dev.rule.set），扫描期间禁用这一行
  const setSpecial = async (key: string, value: boolean) => {
    if (!connected || specialBusy || subBusy || scopeBusy || pendingRef.current) return
    setSpecialBusy(key)
    try {
      const snap = await invoke<DevSnapshot>('dev.rule.set', { key, value })
      if (snap) {
        // 特殊选项重扫可改变同名顶层行是否导出；只同步受影响的行，
        // 不能用整个快照覆盖用户第一步尚未提交的其他勾选。
        const previous = new Map((dev?.strategies ?? []).map((row) => [row.name, row.excluded]))
        setScope((current) => {
          const next = new Set<string>()
          for (const row of snap.strategies) {
            const selected = previous.has(row.name) && previous.get(row.name) === row.excluded
              ? current.has(row.name) : !row.excluded
            if (selected) next.add(row.name)
          }
          return next
        })
        patchState({ dev: snap })
        setEstimate(null)
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存失败', 'error')
    } finally {
      setSpecialBusy('')
    }
  }

  const setOption = async (key: string, value: boolean) => {
    if (!connected || isSaving || !beginPending(`option:${key}`, '正在保存导出选项…')) return
    try {
      await invoke('dev.option.set', { key, value })
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  const setStrategy = async (name: string, value: string) => {
    if (!connected || isSaving || !beginPending(`strategy:${name}`, '正在保存更新策略…')) return
    try {
      await invoke('dev.strategy.set', { name, value })
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存策略失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  const toggleExcluded = async (row: DevStrategy) => {
    if (!connected || isSaving || !beginPending(`exclude:${row.name}`, '正在更新导出范围…')) return
    try {
      const snap = await invoke<DevSnapshot>('dev.strategy.set', { name: row.name, excluded: !row.excluded })
      patchState({ dev: snap })
      setScope(new Set(snap.strategies.filter((r) => !r.excluded).map((r) => r.name)))
      setEstimate(null)
      if (snap.strategies.every((r) => r.excluded)) {
        setStage('scope')
      } else if (snap.mode === 'zip') {
        setEstimate(await invoke<NonNullable<typeof estimate>>('dev.estimate'))
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '更新导出范围失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  const clearSource = async () => {
    if (!connected || isSaving) return
    if (!window.confirm('清空当前整合包和导出设置？')) return
    if (!beginPending('clear', '正在清空当前导出…')) return
    try {
      await invoke('dev.clear')
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '清空失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  const toggleScope = (name: string) => {
    setScope((prev) => {
      const next = new Set(prev)
      if (next.has(name)) next.delete(name)
      else next.add(name)
      return next
    })
  }

  // ---- 导出预设 ----
  const finishPresetEditor = () => {
    setPresetConfirm(null)
    setPresetNaming(false)
    setPresetDraft('')
    requestAnimationFrame(() => {
      const previous = presetReturnRef.current as HTMLButtonElement | HTMLInputElement | null
      // 删除成功后原按钮会禁用；不要把焦点丢在一个不可聚焦的元素上。
      const target = previous?.isConnected && !previous.disabled ? previous : presetSelectRef.current
      target?.focus({ preventScroll: true })
    })
  }

  const applyPreset = async (name: string) => {
    if (!name || !connected || isSaving || exporting || loading) return
    if (!beginPending('preset:apply', `正在应用预设「${name}」…`)) return
    const trigger = document.activeElement
    try {
      const snap = await invoke<DevSnapshot>('dev.preset.apply', { name })
      if (snap) {
        patchState({ dev: snap })
        setPresetName(name)
        setScope(new Set(snap.strategies.filter((r) => !r.excluded).map((r) => r.name)))
        setEstimate(null)
        setStage('scope')
      }
      setPresetNotice(`已应用「${name}」；之后的调整不会自动改写预设。`)
      pushToast(`已应用导出预设：${name}`, 'info')
    } catch (err) {
      const message = err instanceof Error ? err.message : '应用导出预设失败，请重试'
      setPresetNotice(message)
      pushToast(message, 'error')
    } finally {
      endPending()
      requestAnimationFrame(() => {
        // 禁用按钮期间浏览器会把焦点放回 body；不抢用户新选中的控件。
        if (trigger instanceof HTMLButtonElement && trigger.isConnected &&
            document.activeElement === document.body) {
          presetSelectRef.current?.focus({ preventScroll: true })
        }
      })
    }
  }

  const savePreset = async (rawName: string, confirmed = false) => {
    const name = rawName.trim()
    if (!name || [...name].length > 40 || /[\x00-\x1f]/.test(name)) {
      setPresetNotice('请输入 1 至 40 个字的名称，不能包含控制字符。')
      presetInputRef.current?.focus({ preventScroll: true })
      return
    }
    if (!connected || isSaving || exporting || loading) return
    if (presets.includes(name) && !confirmed) {
      if (!presetNaming) {
        presetReturnRef.current = document.activeElement as HTMLElement | null
      }
      setPresetConfirm({ action: 'save', name })
      return
    }
    if (!beginPending('preset:save', '正在保存导出预设…')) return
    try {
      // 第一步的勾选还没提交到后端时，把界面上当前勾选一起存进预设。
      const included = stage === 'scope' ? [...scope] : undefined
      const snap = await invoke<DevSnapshot>('dev.preset.save', { name, included, overwrite: confirmed })
      if (snap) patchState({ dev: snap })
      setPresetName(name)
      finishPresetEditor()
      setPresetNotice(`已保存「${name}」；包含当前勾选、更新策略和特殊导出选项。`)
      pushToast(`已保存导出预设：${name}`, 'info')
    } catch (err) {
      const message = err instanceof Error ? err.message : '保存导出预设失败，请重试'
      setPresetNotice(message)
      pushToast(message, 'error')
    } finally {
      endPending()
    }
  }

  const deletePreset = async (name: string) => {
    if (!name || !connected || isSaving || exporting || loading) return
    if (!beginPending('preset:delete', '正在删除导出预设…')) return
    try {
      const snap = await invoke<DevSnapshot>('dev.preset.delete', { name })
      if (snap) patchState({ dev: snap })
      pushToast(`已删除导出预设：${name}`, 'info')
      setPresetName('')
      setPresetNotice(`已删除「${name}」；当前导出设置保持不变。`)
      finishPresetEditor()
    } catch (err) {
      const message = err instanceof Error ? err.message : '删除导出预设失败，请重试'
      setPresetNotice(message)
      pushToast(message, 'error')
    } finally {
      endPending()
    }
  }

  const applyScope = async () => {
    if (!connected || !scope.size || scopeBusy || specialBusy || subBusy || pendingRef.current) return
    setScopeBusy(true)
    try {
      await invoke('dev.scope.set', { included: [...scope] })
      try {
        const info = await invoke<{ files: number; bytes: number; pack_low: number; pack_high: number }>('dev.estimate')
        setEstimate(info)
      } catch {
        setEstimate(null)
      }
      setStage('strategy')
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '保存范围失败', 'error')
    } finally {
      setScopeBusy(false)
    }
  }

  const abortExport = async () => {
    if (!connected || !beginPending('abort', '正在取消导出…')) return
    try {
      await invoke('dev.abort')
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '取消失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  const chooseOut = async () => {
    if (!connected) return
    try {
      const picked = await pickPath('save', outName || 'update.eapack')
      if (picked) {
        setOutPath(picked)
        setOutName(picked.replace(/^.*[\\/]/, ''))
      }
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '选择失败', 'error')
    }
  }

  const build = async () => {
    if (!connected || !rootPath || isSaving) return
    // 先让玩家确认输出位置：不能默默写到实例旁边，玩家根本不知道产物在哪。
    let target = outPath
    if (!target) {
      try {
        target = await pickPath('save', outName || 'update.eapack')
      } catch (err) {
        pushToast(err instanceof Error ? err.message : '选择输出位置失败', 'error')
        return
      }
      if (!target) return                    // 玩家取消 = 不导出
      setOutPath(target)
      setOutName(target.replace(/^.*[\\/]/, ''))
    }
    if (!beginPending('build', '正在启动制作…')) return
    try {
      await invoke('dev.export', { path: target })
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '导出失败，请重试', 'error')
    } finally {
      endPending()
    }
  }

  // 导出成功后自动在资源管理器里选中产物：玩家要的是"拿到这个文件"，
  // 只显示一行路径还得自己去找。同一次导出只弹一次（按路径去重）。
  const revealed = useRef('')
  useEffect(() => {
    const done = dev?.phase === 'done'
    const out = dev?.outPath || ''
    if (!done || !out || revealed.current === out) return
    revealed.current = out
    void invoke('app.reveal', { path: out }).catch(() => {
      // 打不开资源管理器不影响结果：界面照常显示"已生成"和「打开文件夹」
    })
  }, [dev?.phase, dev?.outPath])

  const revealOut = async (path: string) => {
    if (!path) return
    try {
      await invoke('app.reveal', { path })
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '打不开文件管理器', 'error')
    }
  }

  const progressTotal =
    dev?.progress?.total || instance?.totals.files || 0
  const progressDone = dev?.progress?.done ?? 0
  const percent = progressTotal > 0 ? Math.min(1, progressDone / progressTotal) : null
  const loaderLabel = instance
    ? `${LOADERS[instance.loader] ?? instance.loader ?? '原版'}${
        instance.loaderVersion ? ` ${instance.loaderVersion}` : ''
      }`
    : ''
  const hasSource = Boolean(dev?.source || instance)
  const presets = dev?.presets ?? []
  const actionLabel = pendingOp?.label
    || (specialBusy ? '正在保存特殊导出选项…' : '')
    || (subBusy ? '正在保存子项…' : '')
    || (scopeBusy ? '正在保存导出范围…' : '')
  const isSaving = Boolean(pendingOp || specialBusy || subBusy || scopeBusy)
  const presetLocked = !connected || isSaving || exporting || loading
  const presetDraftInvalid = !presetDraft.trim() || [...presetDraft.trim()].length > 40 || /[\x00-\x1f]/.test(presetDraft)
  const selectionHint = dev?.selectionOrigin === 'remembered'
    ? '已恢复本实例上次成功导出的选择'
    : dev?.selectionOrigin === 'initial'
      ? '首次导入：默认勾选顶层文件夹'
      : dev?.selectionOrigin === 'preset' ? '当前选择来自已应用的导出预设' : ''

  // 更新日志按钮上的摘要：第一行有效内容 + 字数
  const changelogText = (dev?.changelog ?? '').trim()
  const changelogSummary = changelogText
    ? `${changelogText.split('\n').find((line) => line.trim() && !line.trim().startsWith('#'))?.replace(/^[-*]\s*/, '') ?? '已写内容'} · ${changelogText.replace(/\s/g, '').length} 字`
    : '还没写 · 点开编写（所见即所得）'

  const peekItem = peek
    ? (dev?.specials ?? []).find((item) => item.key === peek.key) ?? null
    : null

  const allRows = dev?.strategies ?? []
  const visibleRows = stage === 'strategy'
    ? allRows.filter((row) => !row.excluded)
    : allRows
  const activeSubRow = subMenu
    ? allRows.find((row) => row.name === subMenu.name) ?? null
    : null
  const activeSubSelected = activeSubRow
    ? (stage === 'scope' ? scope.has(activeSubRow.name) : !activeSubRow.excluded)
    : false

  // 锚点行被移出列表（切步骤后排除、来源切换）或 DOM 已被替换时，
  // 浮层不能再留在屏幕上指着一个不存在的父项。
  useEffect(() => {
    if (!subMenu) return
    const gone = !subMenu.anchor.isConnected
      || !activeSubRow
      || (stage === 'strategy' && activeSubRow.excluded)
    if (!gone) return
    clearSubTimers()
    subLayer.current = null
    subDragging.current = false
    setSubMenu(null)
  }, [subMenu, activeSubRow, stage])

  // 行数/步骤一变说明是"新列表"，旧滚动位置没有意义
  const rowsSig = `${stage}:${visibleRows.length}:${visibleRows[0]?.name ?? ''}`
  const rowsSigRef = useRef(rowsSig)
  useEffect(() => {
    if (rowsSigRef.current !== rowsSig) {
      rowsSigRef.current = rowsSig
      rowsScroll.current = 0
      rowsGestureAt.current = 0
    }
  }, [rowsSig])

  useLayoutEffect(() => {
    const el = rowsRef.current
    if (!el) return
    const want = rowsScroll.current
    // 只在"列表内容没变、而位置被外部清零"时恢复；用户刚滚过的 200ms 内不动，
    // 免得和浏览器自己的滚动打架。
    if (want > 4 && el.scrollTop === 0
        && performance.now() - rowsGestureAt.current > 200) {
      el.scrollTop = want
    }
  })

  return (
    <div className={styles.page} data-mode={mode}>
      <section className={styles.left}>
        <DropZone
          step="STEP 1"
          title={
            loading
              ? '识别中…'
              : instance
                ? instance.name
                : dev?.source
                  ? `导出包：${dev.source.name}`
                  : '整合包定位'
          }
          subtitle={
            loading
              ? dev?.progress?.label ?? pending?.path ?? ''
              : instance
                ? `本地实例 · ${instance.root}`
                : dev?.source
                  ? `导出包 · ${dev.source.path}`
                  : '整合包目录 / 整合包里的任意文件 / 启动器导出的 .zip'
          }
          hint={loading ? '' : hasSource ? '点击更换' : '拖入 · 或点击选择'}
          height={96}
          locked={exporting || loading || isSaving}
          ariaLabel="开发者端整合包定位"
          dropTarget="pack"
          onPick={() => void openSource()}
        />

        <div className={styles.pickRow}>
          <span className="t-small">
            {loading
              ? '正在读取整合包…（不挡界面，读完自动出现）'
              : hasSource
                ? ''
                : '本地实例直接选目录，不用先让启动器导出'}
          </span>
          <button
            className="btn btn-ghost"
            onClick={() => void openDir()}
            disabled={!connected || exporting || loading || isSaving}
          >
            选择目录…
          </button>
        </div>

        {actionLabel && (
          <div className={styles.actionStatus} role="status" aria-live="polite">
            <span className={styles.spinner} aria-hidden />
            {actionLabel}
          </div>
        )}

        {!loading && recent.length > 0 && (
          <div className={styles.recentRow}>
            <span className="t-small">快捷打开</span>
            {recent.slice(0, 4).map((r) => (
              <button
                key={r.path}
                className="chip"
                title={r.path}
                onClick={() => void openPath(r.path)}
                disabled={!connected || exporting || loading || isSaving}
              >
                {r.name}
              </button>
            ))}
          </div>
        )}

        {instance && (
          <div className={`${styles.surface} ${styles.panel} ${styles.instance}`}>
            <div className={styles.meta}>
              <div className={styles.metaItem}>
                <span className={styles.metaLabel}>MC 版本</span>
                <span className={styles.metaValue}>{instance.minecraft || '未识别'}</span>
              </div>
              <div className={styles.metaItem}>
                <span className={styles.metaLabel}>加载器</span>
                <span className={styles.metaValue}>{loaderLabel || '未识别'}</span>
              </div>
              <div className={styles.metaItem}>
                <span className={styles.metaLabel}>文件数</span>
                <span className={styles.metaValue}>{fmtInt(instance.totals.files)}</span>
              </div>
              <div className={styles.metaItem}>
                <span className={styles.metaLabel}>总体积</span>
                <span className={styles.metaValue}>{fmtBytes(instance.totals.bytes)}</span>
              </div>
              <div className={styles.metaItem}>
                <span className={styles.metaLabel}>候选资源</span>
                <span className={styles.metaValue}>{fmtInt(instance.totals.candidates)}</span>
              </div>
            </div>
            <p className={styles.note}>
              候选：能查到 CurseForge 或 Modrinth 直链的模组，包里只写 index、不打包本体
              {(instance.unsafeLinks?.length ?? 0) > 0 && (
                <span className={styles.warnLine}>
                  已跳过 {instance.unsafeLinks?.length} 个指向实例外的链接
                </span>
              )}
              {(instance.badNames?.length ?? 0) > 0 && (
                <span className={styles.warnLine}>
                  有 {instance.badNames?.length} 个文件名不是 UTF-8，导出会失败
                </span>
              )}
            </p>
          </div>
        )}

        {hasSource && (
          <div className={`${styles.surface} ${styles.panel} ${styles.presetBar}`} data-preset-bar aria-busy={pendingOp?.key.startsWith('preset:') || undefined}>
            <div className={styles.presetHeader}>
              <label className="t-title" htmlFor="export-preset-select">导出预设</label>
              <span className="t-small">选择后点应用，不会自动切换设置</span>
            </div>
            <div className={styles.presetRow}>
              <select
                id="export-preset-select"
                ref={presetSelectRef}
                className={`input ${styles.presetSelect}`}
                aria-label="导出预设"
                aria-describedby="export-preset-help"
                value={presetName}
                onChange={(e) => {
                  setPresetName(e.target.value)
                  setPresetConfirm(null)
                  setPresetNaming(false)
                  setPresetNotice(e.target.value ? `已选「${e.target.value}」，尚未应用。` : '')
                }}
                disabled={presetLocked || Boolean(presetConfirm)}
              >
                <option value="">{presets.length ? '选择预设…' : '还没有预设'}</option>
                {presets.map((name) => (
                  <option key={name} value={name}>{name}</option>
                ))}
              </select>
              <button
                className="btn btn-primary"
                onClick={() => void applyPreset(presetName)}
                disabled={presetLocked || !presetName || Boolean(presetConfirm) || presetNaming}
              >
                {pendingOp?.key === 'preset:apply' ? '正在应用…' : '应用预设'}
              </button>
            </div>
            <div className={styles.presetManage} role="group" aria-label="管理导出预设">
              <button
                className="btn btn-ghost"
                onClick={() => void savePreset(presetName)}
                disabled={presetLocked || !presetName || Boolean(presetConfirm) || presetNaming}
                title="用当前勾选、策略和特殊导出选项覆盖所选预设，需要再次确认"
              >
                保存到所选预设…
              </button>
              <button
                className="btn btn-ghost"
                onClick={(event) => {
                  presetReturnRef.current = event.currentTarget
                  setPresetDraft(presetName ? `${presetName} 副本` : '我的导出预设')
                  setPresetNaming(true)
                  setPresetNotice('')
                }}
                disabled={presetLocked || Boolean(presetConfirm) || presetNaming}
              >
                新建预设…
              </button>
              <button
                className={`btn btn-ghost ${styles.presetDelete}`}
                onClick={(event) => {
                  presetReturnRef.current = event.currentTarget
                  setPresetConfirm({ action: 'delete', name: presetName })
                }}
                disabled={presetLocked || !presetName || Boolean(presetConfirm) || presetNaming}
              >
                删除预设…
              </button>
            </div>
            <p id="export-preset-help" className={`${styles.presetHint} t-small`} role="status" aria-live="polite">
              {presetNotice || (presets.length
                ? `${selectionHint ? `${selectionHint}。` : ''}保存文件夹勾选、策略、特殊选项及子项；不含日志、输出位置和压缩选项。`
                : '还没有预设。先调整导出内容，再点「新建预设」保存，其他整合包也能使用。')}
            </p>
            {presetNaming && !presetConfirm && (
              <form className={styles.presetEditor} data-preset-editor onSubmit={(event) => {
                event.preventDefault()
                if (!presetDraftInvalid) void savePreset(presetDraft)
              }}>
                <label className="t-small" htmlFor="export-preset-name">新预设名称</label>
                <div className={styles.presetRow}>
                <input
                  id="export-preset-name"
                  ref={presetInputRef}
                  className={`input ${styles.presetDraft}`}
                  aria-label="导出预设名称"
                  aria-describedby="export-preset-name-help"
                  placeholder="预设名称"
                  value={presetDraft}
                  disabled={presetLocked}
                  onChange={(e) => setPresetDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Escape') {
                      e.stopPropagation()
                      finishPresetEditor()
                    }
                  }}
                />
                <button
                  type="submit"
                  className="btn btn-primary"
                  disabled={presetLocked || presetDraftInvalid}
                >
                  {presets.includes(presetDraft.trim()) ? '检查同名预设…' : '创建预设'}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  onClick={finishPresetEditor}
                  disabled={isSaving}
                >
                  取消
                </button>
                </div>
                <span id="export-preset-name-help" className="t-small">
                  {[...presetDraft.trim()].length > 40 ? '名称最多 40 个字。' : presets.includes(presetDraft.trim())
                    ? '此名称已存在，继续后需要确认覆盖；也可以换个名称。' : '名称最多 40 个字；新建不会更改其他预设。'}
                </span>
              </form>
            )}
            {presetConfirm && (
              <div className={styles.presetEditor} data-preset-editor role="group" aria-labelledby="export-preset-confirm" onKeyDown={(event) => {
                if (event.key === 'Escape' && !isSaving) {
                  event.stopPropagation()
                  finishPresetEditor()
                }
              }}>
                <strong id="export-preset-confirm" className="t-small">
                  {presetConfirm.action === 'save' ? `覆盖预设「${presetConfirm.name}」？` : `删除预设「${presetConfirm.name}」？`}
                </strong>
                <span className="t-small">
                  {presetConfirm.action === 'save'
                    ? '将用当前导出设置替换原内容，此操作无法撤销。'
                    : '仅删除已保存的预设，当前导出设置不变；此操作无法撤销。'}
                </span>
                <div className={styles.presetRow}>
                  <button ref={presetCancelRef} className="btn" disabled={isSaving} onClick={finishPresetEditor}>取消</button>
                  <button className={`btn ${presetConfirm.action === 'delete' ? 'btn-danger' : ''}`} disabled={presetLocked} onClick={() => {
                    if (presetConfirm.action === 'save') void savePreset(presetConfirm.name, true)
                    else void deletePreset(presetConfirm.name)
                  }}>
                    {pendingOp?.key === 'preset:save' ? '正在保存…' : pendingOp?.key === 'preset:delete' ? '正在删除…'
                      : presetConfirm.action === 'save' ? '确认覆盖' : '确认删除'}
                  </button>
                </div>
              </div>
            )}
          </div>
        )}

        <div className={`${styles.surface} ${styles.table}`}>
          <div className={styles.tableHead}>
            <span className="t-title">
              {stage === 'scope'
                ? '第一步 · 选择导出内容'
                : '第二步 · 更新策略与确认'}
            </span>
            <span className={styles.tableTools}>
              <span className="t-small">
                {stage === 'scope'
                  ? specials.length ? '勾选导出范围；特殊内容还需在右侧开启' : '勾选导出范围，下一步设置策略'
                  : '只显示已勾选条目；预计大小已算好，直接开始制作'}
              </span>
              {hasSource && stage === 'scope' && (
                <button
                  className={`btn btn-ghost ${styles.clearBtn}`}
                  onClick={() => void clearSource()}
                  disabled={!connected || loading || exporting || isSaving}
                >
                  {pendingOp?.key === 'clear' ? '清空中…' : '清空'}
                </button>
              )}
            </span>
          </div>
          <div className={`${styles.rows} scroll`} ref={rowsRef} data-rows-scroll>
            {stage === 'strategy' && (
              <div className={styles.confirm}>
                <div className={styles.confirmGrid}>
                  <span>导出条目</span><b>{allRows.filter((r) => !r.excluded).length} 项</b>
                  <span>文件数量</span><b>{fmtInt(estimate?.files ?? instance?.totals.files)}</b>
                  <span>原始体积</span><b>{fmtBytes(estimate?.bytes ?? instance?.totals.bytes)}</b>
                  <span>预计包大小</span>
                  <b>{estimate ? `${fmtBytes(estimate.pack_low)} – ${fmtBytes(estimate.pack_high)}` : '—'}</b>
                </div>
                <p className={styles.confirmHint}>
                  预计为粗略区间；直接开始制作，不再重复扫描。
                </p>
              </div>
            )}
            {visibleRows.map((row) => {
              const selected = stage === 'scope' ? scope.has(row.name) : !row.excluded
              const hasSubs = row.subs !== undefined
              const isSubOpen = subMenu?.name === row.name
              return (
                <div key={row.name} className={styles.rowGroup} data-scope-row={row.name}>
                  <div
                    className={styles.row}
                    data-off={!selected}
                  >
                    <button
                      type="button"
                      role="checkbox"
                      aria-checked={selected}
                      aria-label={`导出 ${row.name}`}
                      className={styles.scopeToggle}
                      disabled={!connected || exporting || loading || scopeBusy || isSaving}
                      onClick={() => stage === 'scope' ? toggleScope(row.name) : void toggleExcluded(row)}
                    >
                      <span className={styles.checkBox} data-on={selected}>
                        {selected && <Icon name="check" size={12} />}
                      </span>
                    </button>
                    <button
                      className={styles.rowName}
                      disabled={!connected || exporting || loading || isSaving}
                      data-on={selected}
                      aria-label={row.name}
                      aria-expanded={hasSubs ? isSubOpen : undefined}
                      data-layer-toggle={hasSubs ? 'true' : undefined}
                      onPointerEnter={hasSubs && !exporting && !loading && !isSaving ? (event) => hoverSub(row.name, event.currentTarget) : undefined}
                      aria-controls={hasSubs ? `scope-children-${row.name}` : undefined}
                      onClick={(event) => {
                        if (hasSubs) {
                          if (isSubOpen && subMenu?.pinned) {
                            closeSub()          // 再点一次 = 收起（以前会"关了又开"）
                            return
                          }
                          // 悬停已打开时点击 = 钉住（保持打开），不是关掉；
                          // 悬停 140ms 内正好点到行名的用户不会看到浮层闪没。
                          clearSubTimers()
                          subLayer.current = null
                          const anchorEl = event.currentTarget
                          setSubMenu({ name: row.name, anchor: anchorEl,
                                       pinned: true })
                          requestAnimationFrame(() => {
                            document
                              .querySelector<HTMLButtonElement>(
                                '[data-kind="sub"] button, [data-kind="sub"] [role="switch"]')
                              ?.focus()
                          })
                          return
                        }
                        if (stage === 'scope') toggleScope(row.name)
                        else void toggleExcluded(row)
                      }}
                    >
                      <Icon name={row.isFile ? 'file' : 'folder'} size={13} />
                      <span>{row.name}</span>
                      {hasSubs && (
                        <>
                          <span className={styles.subCount}>
                            {row.subs!.filter((x) => x.checked).length}/{row.subs!.length}
                          </span>
                          <span className={styles.disclosure} data-expanded={isSubOpen}>
                            <Icon name="chevron" size={11} />
                          </span>
                        </>
                      )}
                    </button>
                    {stage === 'strategy' && (
                      <div className={styles.chips}>
                        {(row.strategies ?? ['完全匹配', '替换重名', '跳过重名']).map((s) => (
                          <button
                            key={s}
                            className="chip"
                            data-on={row.current === s}
                            data-pending={pendingOp?.key === `strategy:${row.name}` || undefined}
                            aria-busy={pendingOp?.key === `strategy:${row.name}` || undefined}
                            disabled={row.excluded || !connected || isSaving}
                            onClick={() => void setStrategy(row.name, s)}
                          >
                            {s}
                          </button>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )
            })}
            {!hasSource && (
              <div className="t-small" style={{ padding: '18px 4px' }}>
                定好整合包后，这里会列出所有顶层目录与根目录文件。
              </div>
            )}
          </div>
          <Floating3DLayer
            open={Boolean(activeSubRow)}
            anchor={subMenu?.anchor ?? null}
            onRequestClose={closeSub}
            onPointerEnter={clearSubTimers}
            onDragChange={(dragging) => {
              subDragging.current = dragging
              if (dragging) clearSubTimers()
            }}
            onGeometry={(rect) => { subLayer.current = rect }}
            kind="sub"
            width={400}
            overlap={48}
            label={activeSubRow ? `${activeSubRow.title || activeSubRow.name} 的子项` : undefined}
          >
            {activeSubRow && (
              <div id={`scope-children-${activeSubRow.name}`}>
                <SubScopeLayer
                  row={activeSubRow}
                  pendingPath={subPending}
                  showStrategies={stage === 'strategy'}
                  busy={!activeSubSelected || !connected || exporting || loading || isSaving}
                  onToggle={(path, checked) => void setSub(path, checked)}
                  onStrategy={(path, strategy) => void setSub(path, undefined, strategy)}
                  onAll={(checked) => void setSubAll(activeSubRow.name, checked)}
                />
              </div>
            )}
          </Floating3DLayer>
          <Floating3DLayer
            open={Boolean(peekItem)}
            anchor={peek?.anchor ?? null}
            onRequestClose={() => setPeek(null)}
            onPointerEnter={clearPeek}
            onPointerLeave={leavePeek}
            onGeometry={(rect) => { peekLayer.current = rect }}
            kind="peek"
            width={304}
            overlap={22}
            label={peekItem ? `${peekItem.title} 的详情` : undefined}
          >
            {peekItem && <SpecialPeek item={peekItem} />}
          </Floating3DLayer>
        </div>

        {hasSource && (
          <div className={styles.actions}>
            {stage === 'strategy' && (
              <>
                <input
                  className="input"
                  value={outName}
                  onChange={(e) => { setOutName(e.target.value); setOutPath('') }}
                  disabled={!connected || exporting || loading || isSaving}
                  placeholder="输出文件名"
                  style={{ flex: 1, minWidth: 0, height: 44 }}
                />
                <button className="btn" style={{ height: 44 }} disabled={!connected || exporting || loading || isSaving} onClick={() => void chooseOut()}>
                  位置…
                </button>
              </>
            )}
            {stage === 'scope' && (
              <button
                className="btn btn-primary btn-lg"
                style={{ marginLeft: 'auto' }}
                onClick={() => void applyScope()}
                disabled={!connected || !scope.size || isSaving || exporting || loading}
              >
                {scopeBusy ? '正在保存…' : `下一步：设置策略（${scope.size}）`}
              </button>
            )}
            {stage === 'strategy' && (
              <>
                <button className="btn" style={{ height: 44 }} disabled={exporting || loading || isSaving} onClick={() => setStage('scope')}>
                  上一步
                </button>
                <button
                  className="btn btn-primary btn-lg"
                  style={{ marginLeft: 'auto' }}
                  onClick={() => void build()}
                  disabled={!rootPath || exporting || loading || isSaving}
                >
                  {exporting ? '制作中…' : pendingOp?.key === 'build' ? '正在启动…' : '开始制作更新包'}
                </button>
              </>
            )}
          </div>
        )}

        {(exporting || dev?.phase === 'done' || dev?.phase === 'error') && (
          <div className={`${styles.surface} ${styles.progressCard}`}>
            <div className={styles.progressHead}>
              <span className="t-small">
                {dev?.error
                  ? `失败：${dev.error}`
                  : dev?.phase === 'done'
                    ? `已生成：${dev.outPath}`
                    : dev?.progress?.label || '导出中…'}
              </span>
              {dev?.phase === 'done' && dev.outPath && (
                <button
                  type="button"
                  className={styles.cancel}
                  onClick={() => void revealOut(dev.outPath)}
                >
                  打开文件夹
                </button>
              )}
              {exporting && (
                <button
                  type="button"
                  className={styles.cancel}
                  disabled={pendingOp?.key === 'abort'}
                  onClick={() => void abortExport()}
                >
                  {pendingOp?.key === 'abort' ? '取消中…' : '取消'}
                </button>
              )}
              <span className="t-small">
                {progressTotal ? `${progressDone}/${progressTotal}` : ''}
              </span>
            </div>
            <div className={styles.track}>
              <span
                className={styles.fill}
                style={{ width: `${Math.round((percent ?? 0) * 100)}%` }}
              />
            </div>
          </div>
        )}
      </section>

      <section className={styles.right}>
        {specials.length > 0 && (
          <div className={`${styles.surface} ${styles.panel}`}>
            <div className={styles.panelHead}>
              <span className="t-title">特殊导出选项</span>
              <span className="t-small">扫到才出现 · 默认不带</span>
            </div>
            <div className={`${styles.opts} scroll`}>
              {specials.map((item) => (
                <button
                  key={item.key}
                  type="button"
                  className={styles.opt}
                  data-on={item.checked}
                  onPointerEnter={(e) => hoverPeek(item.key, e.currentTarget)}
                  onPointerLeave={leavePeek}
                  onClick={() => void setSpecial(item.key, !item.checked)}
                  disabled={!connected || exporting || loading || isSaving}
                  data-pending={specialBusy === item.key || undefined}
                  aria-busy={specialBusy === item.key || undefined}
                >
                  <span className={styles.switch} data-on={item.checked}>
                    <span className={styles.knob} />
                  </span>
                  <span className={styles.optText}>
                    <span className={styles.optLabel}>
                      {item.title}
                      <span className={styles.optCount}>
                        {fmtInt(item.files)} 个 · {fmtBytes(item.bytes)}
                      </span>
                    </span>
                    <span className={styles.optDesc}>{item.desc}</span>
                  </span>
                </button>
              ))}
            </div>
          </div>
        )}

        <div className={`${styles.surface} ${styles.panel}`}>
          <div className={styles.panelHead}>
            <span className="t-title">导出选项</span>
            <span className="t-small">只影响打包与校验，不改变上一步的内容范围</span>
          </div>
          <div className={styles.opts}>
            {OPTIONS.map((o) => {
              const on = Boolean((dev?.options ?? DEFAULT_OPTIONS)[o.id])
              return (
                <button
                  key={o.id}
                  className={styles.opt}
                  data-on={on}
                  onClick={() => void setOption(o.id, !on)}
                  disabled={!connected || exporting || loading || isSaving}
                  data-pending={pendingOp?.key === `option:${o.id}` || undefined}
                  aria-busy={pendingOp?.key === `option:${o.id}` || undefined}
                >
                  <span className={styles.switch} data-on={on}>
                    <span className={styles.knob} />
                  </span>
                  <span className={styles.optText}>
                    <span className={styles.optLabel}>{o.label}</span>
                    <span className={styles.optDesc}>{o.desc}</span>
                  </span>
                </button>
              )
            })}
          </div>
        </div>

        <button
          type="button"
          className={`${styles.surface} ${styles.changelogButton}`}
          onClick={() => openSheet('changelog-editor')}
          disabled={!connected || exporting || loading || isSaving}
          aria-label="编写更新日志"
        >
          <span className={styles.changelogText}>
            <span className={styles.changelogTitle}>更新日志</span>
            <span className={styles.changelogSub}>{changelogSummary}</span>
          </span>
          <span className={styles.changelogGo}>编写 ›</span>
        </button>
      </section>
    </div>
  )
}

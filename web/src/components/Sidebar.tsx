import { AnimatePresence, motion } from 'framer-motion'
import { useMemo, useState } from 'react'
import wordmark from '@/assets/wordmark.png'
import { invoke, pickPath } from '@/bridge'
import type { AppState, RecentPack } from '@/bridge/protocol'
import { useApp } from '@/store/app'
import { useUi } from '@/store/ui'
import RoleSwitch from './RoleSwitch'
import styles from './Sidebar.module.css'

/** 选择器返回稳定引用，否则 state 为空时每次快照都算"变了"（React #185）。 */
const NO_RECENT: RecentPack[] = []
const RECENT_PAGE_SIZE = 50

function formatMtime(sec: number): string {
  try {
    const d = new Date(sec * 1000)
    if (!Number.isFinite(d.getTime())) return ''
    const now = new Date()
    const sameYear = d.getFullYear() === now.getFullYear()
    const pad = (n: number) => String(n).padStart(2, '0')
    return sameYear
      ? `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
      : `${d.getFullYear()}-${pad(d.getMonth() + 1)}`
  } catch {
    return ''
  }
}

export default function Sidebar() {
  const role = useApp((s) => s.state?.role ?? 'player')
  const devName = useApp((s) => s.state?.dev?.instance?.name
    ?? s.state?.dev?.source?.name)
  const packName = useApp((s) => s.state?.pack?.name)
  const allRecent = useApp((s) => s.state?.recent ?? NO_RECENT)
  const recent = useMemo(() => role === 'developer'
    ? allRecent
    : allRecent.filter((r) => !/\.(zip|mrpack)$/i.test(r.path)), [allRecent, role])
  const [query, setQuery] = useState('')
  const [visibleCount, setVisibleCount] = useState(RECENT_PAGE_SIZE)
  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return recent
    return recent.filter((r) =>
      r.name.toLowerCase().includes(q) || r.path.toLowerCase().includes(q))
  }, [recent, query])
  const version = useApp((s) => s.state?.version ?? '—')
  const connected = useApp((s) => s.connected)
  const setState = useApp((s) => s.setState)
  const pushToast = useApp((s) => s.pushToast)
  const [moreOpen, setMoreOpen] = useState(false)
  const [clearing, setClearing] = useState(false)
  const [opening, setOpening] = useState('')
  const openSheet = useUi((s) => s.openSheet)

  const openPack = async (path: string) => {
    if (!connected || opening) return
    setOpening(path)
    try {
      const res = await invoke<{ state: { version: string } }>('app.pick_pack', { path })
      const next = (res as unknown as { state?: AppState }).state
      if (next) setState(next)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '定位失败', 'error')
    } finally {
      setOpening('')
    }
  }

  const onChoose = async () => {
    if (!connected) return
    try {
      const path = await pickPath('file', '')
      if (path) await openPack(path)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '选择失败', 'error')
    }
  }

  const clearRecent = async () => {
    if (!connected || !recent.length || clearing) return
    if (!window.confirm('清空快捷打开记录？不会删除任何整合包。')) return
    setClearing(true)
    try {
      await invoke('app.recent.clear')
      setQuery('')
      setVisibleCount(RECENT_PAGE_SIZE)
    } catch (err) {
      pushToast(err instanceof Error ? err.message : '清空失败，请重试', 'error')
    } finally {
      setClearing(false)
    }
  }

  return (
    <aside className={styles.sidebar}>
      <div className={styles.brand}>
        <img className={styles.wordmark} src={wordmark} alt="Pulses Easier" draggable={false} />
        <div className={styles.maker}>Produced by Pulses0 Studio</div>
      </div>

      <div className={styles.currentPack}>
        <span className="t-small">当前整合包</span>
        <button className={styles.packLink} onClick={() => void onChoose()} title={role === 'developer' ? devName : packName}>
          {role === 'developer' ? devName ?? '未选择' : packName ?? '未选择'}
        </button>
        <span className={styles.packHint}>点击更换 · 也可在右侧直接拖入</span>
      </div>

      <div className={`card ${styles.recentCard}`}>
        <div className={styles.cardHead}>
          <span className={styles.cardTitle}>快捷打开</span>
          {recent.length > 0 && (
            <button className={styles.linkBtn} disabled={clearing || !connected} onClick={clearRecent}>
              {clearing ? '清空中…' : '清空记录'}
            </button>
          )}
        </div>
        {recent.length > 0 && (
          <input
            className={`input ${styles.searchInput}`}
            aria-label="搜索快捷打开的整合包"
            placeholder="搜索整合包…"
            value={query}
            onChange={(e) => { setQuery(e.target.value); setVisibleCount(RECENT_PAGE_SIZE) }}
            onKeyDown={(e) => {
              if (e.key === 'Escape') { setQuery(''); setVisibleCount(RECENT_PAGE_SIZE) }
            }}
            spellCheck={false}
          />
        )}
        <div className={styles.recentList} aria-label="快捷打开列表" aria-busy={Boolean(opening)}>
          {shown.length ? (
            shown.slice(0, visibleCount).map((r) => (
              <motion.button
                key={r.path}
                className={styles.recentRow}
                title={r.path}
                disabled={Boolean(opening) || !connected}
                data-pending={opening === r.path || undefined}
                data-quick-open={r.name}
                onClick={() => void openPack(r.path)}
              >
                <span className={styles.recentName}>
                  {opening === r.path ? '打开中…' : r.name}
                </span>
                {r.mtime ? (
                  <span className={styles.recentTime}>
                    {formatMtime(r.mtime)}
                  </span>
                ) : null}
              </motion.button>
            ))
          ) : recent.length ? (
            <div className={styles.empty}>没有匹配的整合包</div>
          ) : (
            <div className={styles.empty}>
              还没有打开过整合包。<br />打开后，同 versions 文件夹里可识别的实例会列在这里。
            </div>
          )}
        </div>
        {shown.length > visibleCount && (
          <button className={styles.loadMore} onClick={() => setVisibleCount((n) => n + RECENT_PAGE_SIZE)}>
            显示更多（{Math.min(visibleCount, shown.length)} / {shown.length}）
          </button>
        )}
      </div>

      <div className={`card ${styles.moreCard}`}>
        <button className={styles.moreHead} onClick={() => setMoreOpen((v) => !v)}>
          <motion.span animate={{ rotate: moreOpen ? 90 : 0 }} transition={{ type: 'spring', stiffness: 420, damping: 30 }}>
            ▶
          </motion.span>
          <span>更多</span>
        </button>
        <AnimatePresence initial={false}>
          {moreOpen && (
            <motion.div
              className={styles.moreBody}
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ type: 'spring', stiffness: 320, damping: 32 }}
            >
              <button className={styles.moreItem} onClick={() => openSheet('db')}>
                数据库位置
              </button>
              <button className={styles.moreItem} onClick={() => openSheet('preferences')}>
                首选项
              </button>
              <button className={styles.moreItem} onClick={() => openSheet('whitelist')}>
                白名单
              </button>
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      <div className={styles.spacer} />

      <RoleSwitch />
      <div className={styles.version}>v{version}</div>
    </aside>
  )
}

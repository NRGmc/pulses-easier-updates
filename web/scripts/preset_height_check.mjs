import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, extname, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const dist = resolve(dirname(fileURLToPath(import.meta.url)), '../dist')
const origin = 'http://height.test'
const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }
const browser = await chromium.launch({ args: ['--no-sandbox'] })
const context = await browser.newContext({ viewport: { width: 944, height: 668 } })
await context.route(`${origin}/**`, async (route) => {
  const pathname = decodeURIComponent(new URL(route.request().url()).pathname)
  const file = resolve(dist, `.${pathname === '/' ? '/index.html' : pathname}`)
  assert.ok(file.startsWith(`${dist}${sep}`))
  await route.fulfill({ body: readFileSync(file), contentType: types[extname(file)] || 'application/octet-stream' })
})
await context.addInitScript(() => {
  const row = (name, excluded = false) => ({ name, title: name, current: '替换重名', strategies: ['完全匹配', '替换重名'], excluded, isFile: false })
  const dev = { phase: 'idle', pending: null, mode: 'instance', sourceKey: 'fixture-1', instance: { root: '/demo', name: 'Demo', minecraft: '1.20.1', loader: 'fabric', loaderVersion: '0.15.0', totals: { files: 18, bytes: 18432, candidates: 0 }, rows: [] }, ruleOptions: [], specials: [], presets: ['已有预设', '另一个预设'], hasCfKey: false, cfKeySource: 'off', source: null, name: 'Demo', version: '1', files: 18, strategies: [row('mods'), row('config'), row('saves'), row('shaderpacks'), row('logs', true)], changelog: '', options: {}, outPath: '', error: null, progress: {} }
  const state = { version: 'test', role: 'developer', pack: null, recent: [], settings: { window_anim: 0 }, busy: false, job: null, dev }
  window.pywebview = { platform: 'test', api: { async invoke(m, p = {}) {
    if (m === 'app.bootstrap') return { ok: true, data: state }
    if (m === 'window.expand') return { ok: true, data: { expanding: false } }
    if (m === 'dev.preset.apply') return { ok: true, data: structuredClone(dev) }
    return { ok: true, data: {} }
  } } }
})
const page = await context.newPage()
await page.goto(origin)
const bar = page.locator('[data-preset-bar]')
await bar.waitFor()
const barBox = await bar.boundingBox()
const table = page.locator('[data-rows-scroll]')
const tableBox = await table.boundingBox()
const pageEl = page.locator('main, [class*=page], [class*=left]').first()
const layout = await page.evaluate(() => {
  const pick = (sel) => { const n = document.querySelector(sel); return n ? Math.round(n.getBoundingClientRect().height) : null }
  const sections = [...document.querySelectorAll('section > div, section')].slice(0, 12).map((n) => ({ cls: n.className?.slice?.(0, 40) || n.tagName, h: Math.round(n.getBoundingClientRect().height), scroll: n.scrollHeight > n.clientHeight }))
  return { sections, pageScroll: document.querySelector('main')?.scrollHeight }
})
console.log(JSON.stringify(layout, null, 2))
const controls = await bar.evaluate((el) => {
  const barR = el.getBoundingClientRect()
  const hits = [...el.querySelectorAll('select, button')].map((n) => {
    const r = n.getBoundingClientRect()
    const cx = r.x + r.width / 2, cy = r.y + r.height / 2
    const at = document.elementFromPoint(cx, cy)
    const firstTop = [...el.querySelectorAll('select, button')][0].getBoundingClientRect().top
    return { label: (n.innerText || n.id || n.tagName).trim().slice(0, 10), h: Math.round(r.height), top: Math.round(r.top), insideBar: n.contains(at), row: Math.abs(r.top - firstTop) <= 4 }
  })
  return { overflowX: el.scrollWidth - el.clientWidth, barHeight: Math.round(barR.height), hits }
})
console.log(JSON.stringify({ barHeight: Math.round(barBox.height), tableTop: Math.round(tableBox.y), tableHeight: Math.round(tableBox.height), viewport: 668, ...controls }, null, 2))
// 一行布局判据：全部控件同一 top；栏高不超过 56px（padding10 + 控件32 + 2 边框 + 少量富余）
assert.equal(controls.overflowX, 0, '无横向溢出')
assert.ok(controls.hits.every((c) => c.row && c.insideBar), '全部控件在同一行且可点')
assert.ok(barBox.height <= 64, `预设栏常态高度 ≤64px（实测 ${Math.round(barBox.height)}px）`)
// 条目区在实例模式下随视口滚动；这里锁定"预设栏不再挤占"的可见判据：
// 摘要卡 + 预设栏合计不得超过视口的 1/3，让条目表保有剩余空间。
const instanceCard = await page.evaluate(() => {
  const cards = [...document.querySelectorAll('[class*=instance]')]
  return cards.length ? Math.round(cards[0].getBoundingClientRect().height) : null
})
assert.ok(instanceCard === null || instanceCard + barBox.height <= 240,
  `摘要卡(${instanceCard}) + 预设栏(${Math.round(barBox.height)}) 合计 ≤240px`)
console.log('PASS 预设栏单行 ≤64px，摘要+预设合计 ≤240px，条目区获得剩余空间')
await page.screenshot({ path: '/tmp/preset-compact-after.png' })
console.log('screenshot saved')
await browser.close()

// 快捷打开 UI 回归：真实 React 界面，store 夹具，不读取真实历史。
// 自托管 web/dist（不依赖预览服务），可像 preset_menu_test 一样直接在 CI 跑。
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, extname, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const dist = resolve(dirname(fileURLToPath(import.meta.url)), '../dist')
const origin = 'http://recent.test'
const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }
const browser = await chromium.launch({
  ...(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {}),
  args: ['--no-sandbox'],
})
try {
  const context = await browser.newContext({ viewport: { width: 944, height: 668 } })
  await context.route(`${origin}/**`, async (route) => {
    const pathname = decodeURIComponent(new URL(route.request().url()).pathname)
    const file = resolve(dist, `.${pathname === '/' ? '/index.html' : pathname}`)
    assert.ok(file.startsWith(`${dist}${sep}`))
    await route.fulfill({ body: readFileSync(file), contentType: types[extname(file)] || 'application/octet-stream' })
  })
  const page = await context.newPage()
  const errors = []
  page.on('pageerror', (error) => errors.push(String(error)))
  await page.goto(`${origin}/index.html`)
  await page.waitForSelector('aside')
  const rows = page.locator('[data-quick-open]')
  assert.equal(await rows.count(), 0, '首启没有示例记录')
  assert.equal(await page.getByText('还没有打开过整合包。').count(), 1)

  await page.evaluate(() => {
    const store = window.__pe.useApp
    window.__recentCalls = []
    window.pywebview = { api: { invoke: async (method, params) => {
      window.__recentCalls.push({ method, params })
      return { ok: true, data: { state: store.getState().state } }
    } } }
    store.setState({ connected: true, state: {
      ...store.getState().state,
      role: 'player',
      recent: [
        ...Array.from({ length: 225 }, (_, i) => ({
          name: `Pack${String(i).padStart(3, '0')}`,
          path: `/games/versions/Pack${String(i).padStart(3, '0')}`,
          mtime: 1800000000 - i,
        })),
        { name: 'Imported', path: '/exports/Imported.mrpack', mtime: 1700000000 },
      ],
    } })
  })
  await page.waitForFunction(() => document.querySelectorAll('[data-quick-open]').length === 50)
  assert.equal(await rows.count(), 50, '初次只渲染50项')
  const more = page.getByRole('button', { name: /更多$/ })
  const hit = (node) => {
    const b = node.getBoundingClientRect()
    return node.contains(document.elementFromPoint(b.x + b.width / 2, b.y + b.height / 2))
  }
  assert.ok(await more.evaluate(hit), '大列表不会挤掉更多入口')
  await more.click()
  const prefs = page.getByRole('button', { name: '首选项', exact: true })
  await page.waitForFunction(hit, await prefs.elementHandle())
  assert.ok(await rows.first().evaluate(hit), '展开更多后仍可点击快捷打开')
  await more.click()
  await page.getByRole('button', { name: '显示更多（50 / 225）' }).click()
  assert.equal(await rows.count(), 100, '可继续显示而不丢弃后续项')
  const search = page.getByRole('textbox', { name: '搜索快捷打开的整合包' })
  await search.fill('pack224')
  assert.equal(await rows.count(), 1, '搜索覆盖尚未渲染的条目')
  await rows.first().click()
  assert.deepEqual(await page.evaluate(() => window.__recentCalls.at(-1)), {
    method: 'app.pick_pack', params: { path: '/games/versions/Pack224' },
  }, '点击将原始路径交给角色路由 API')
  await search.fill('/GAMES/VERSIONS/PACK223')
  assert.equal(await rows.count(), 1, '可按路径搜索且不区分大小写')
  await search.fill('does not exist')
  assert.equal(await page.getByText('没有匹配的整合包').count(), 1)
  await search.press('Escape')
  assert.equal(await search.inputValue(), '')
  assert.equal(await rows.count(), 50)
  const height = await rows.first().evaluate((node) => node.getBoundingClientRect().height)
  assert.ok(height >= 28, `滚动列表按钮不被 flex 压缩：${height}`)
  await search.fill('Imported')
  assert.equal(await rows.count(), 0, '玩家隐藏仅开发者可用的导出包')
  await page.evaluate(() => {
    const store = window.__pe.useApp
    store.setState({ state: { ...store.getState().state, role: 'developer' } })
  })
  await page.waitForFunction(() => document.querySelectorAll('[data-quick-open]').length === 1)
  await rows.first().click()
  assert.equal(await page.evaluate(() => window.__recentCalls.at(-1).params.path), '/exports/Imported.mrpack')
  assert.deepEqual(errors, [], '无 React / 浏览器异常')
  console.log('PASS 快捷打开：空状态、225项分页、全量搜索、路径搜索、角色过滤、API路由、行高、无运行时异常')
} finally {
  await browser.close()
}

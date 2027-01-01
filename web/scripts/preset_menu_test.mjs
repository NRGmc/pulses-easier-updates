// Scoped regression coverage for explicit preset actions and right-hand dynamic menus.
// Run after npm run build: node scripts/preset_menu_test.mjs
import assert from 'node:assert/strict'
import { readFileSync, mkdirSync } from 'node:fs'
import { dirname, extname, resolve, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import { chromium } from 'playwright'

const dist = resolve(dirname(fileURLToPath(import.meta.url)), '../dist')
const artifacts = resolve(dirname(fileURLToPath(import.meta.url)), '../../logs/preset-menu')
mkdirSync(artifacts, { recursive: true })
const origin = 'http://preset-menu.test'
const types = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2' }
const browser = await chromium.launch({ ...(process.env.CHROMIUM ? { executablePath: process.env.CHROMIUM } : {}), args: ['--no-sandbox'] })
const geometry = []
try {
  for (const reducedMotion of ['reduce', 'no-preference']) {
    const context = await browser.newContext({ viewport: { width: 944, height: 668 }, reducedMotion })
    const errors = []
    await context.route(`${origin}/**`, async (route) => {
      const pathname = decodeURIComponent(new URL(route.request().url()).pathname)
      const file = resolve(dist, `.${pathname === '/' ? '/index.html' : pathname}`)
      assert.ok(file.startsWith(`${dist}${sep}`))
      await route.fulfill({ body: readFileSync(file), contentType: types[extname(file)] || 'application/octet-stream' })
    })
    await context.addInitScript(() => {
      const row = (name, excluded = false) => ({ name, title: name === 'saves' ? '存档' : name, current: '替换重名', strategies: ['完全匹配', '替换重名'], excluded, isFile: false })
      const dev = {
        phase: 'idle', pending: null, mode: 'instance', sourceKey: 'fixture-1',
        instance: { root: '/demo', name: 'Demo', minecraft: '1.20.1', loader: 'fabric', loaderVersion: '0.15.0', totals: { files: 18, bytes: 18432, candidates: 0 }, rows: [] },
        ruleOptions: [], specials: [{ key: 'special', title: '测试特殊内容', desc: '测试选项说明', files: 1, bytes: 1024, sample: ['sample'], checked: false }],
        presets: ['已有预设', '另一个预设', '测试预设'.repeat(10)], hasCfKey: false, cfKeySource: 'off', source: null,
        name: 'Demo', version: '1', files: 18,
        strategies: [row('mods'), { ...row('saves'), subs: Array.from({ length: 8 }, (_, i) => ({ path: `saves/World${i}`, name: `World${i}`, kind: 'dir', files: 2, bytes: 2048, checked: true, strategy: '', inherited: '替换重名', strategies: ['完全匹配', '替换重名'] })) }, row('logs', true)],
        changelog: '', options: {}, outPath: '', error: null, progress: {},
      }
      const state = { version: 'test', role: 'developer', pack: null, recent: [], settings: { window_anim: 0 }, busy: false, job: null, dev }
      window.testCalls = []
      window.testReplaceSource = () => {
        dev.sourceKey = 'fixture-2'
        dev.strategies.forEach((r) => { r.excluded = r.name !== 'mods' })
        window.__PE.push([{ v: 1, seq: 900, type: 'state', data: structuredClone(state) }])
      }
      window.pywebview = { platform: 'test', api: { async invoke(method, params = {}) {
        if (typeof params === 'string') params = JSON.parse(params)
        window.testCalls.push({ method, params })
        if (method === 'app.bootstrap') return { ok: true, data: state }
        if (method === 'window.expand') return { ok: true, data: { expanding: false } }
        if (method === 'dev.preset.apply') {
          await new Promise((resolve) => setTimeout(resolve, 160))
          dev.strategies.forEach((r) => { r.excluded = r.name === 'mods' })
          return { ok: true, data: structuredClone(dev) }
        }
        if (method === 'dev.preset.save') {
          if (!dev.presets.includes(params.name)) dev.presets.push(params.name)
          return { ok: true, data: structuredClone(dev) }
        }
        if (method === 'dev.preset.delete') {
          dev.presets = dev.presets.filter((name) => name !== params.name)
          return { ok: true, data: structuredClone(dev) }
        }
        if (method === 'dev.rule.set') {
          dev.specials[0].checked = params.value
          dev.strategies.find((r) => r.name === 'logs').excluded = !params.value
          return { ok: true, data: structuredClone(dev) }
        }
        if (method === 'dev.scope.set') return { ok: true, data: {} }
        if (method === 'dev.estimate') return { ok: true, data: { files: 18, bytes: 18432, pack_low: 2048, pack_high: 8192 } }
        return { ok: true, data: {} }
      } } }
      window.outputPicks = []
      window.pywebview.api.pick_path = async (kind, suggestion) => {
        window.outputPicks.push({ kind, suggestion })
        return { ok: true, data: { path: window.outputPicks.length === 1 ? '/demo/old.eapack' : '' } }
      }
    })
    const page = await context.newPage()
    page.on('pageerror', (error) => errors.push(String(error)))
    await page.goto(origin)
    const bar = page.locator('[data-preset-bar]')
    await bar.waitFor()
    const calls = (method) => page.evaluate((method) => window.testCalls.filter((call) => call.method === method), method)
    const select = page.getByRole('combobox', { name: '导出预设' })
    await select.selectOption('测试预设'.repeat(10))
    await bar.getByRole('button', { name: '保存到所选预设…' }).click()
    const confirmButtons = bar.locator('[data-preset-editor] button')
    assert.equal(await confirmButtons.count(), 2)
    assert.ok(await confirmButtons.evaluateAll((nodes) => nodes.every((node) => {
      const r = node.getBoundingClientRect()
      return node.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))
    })), '40 字预设的两个确认按钮初显时均可点击，不依赖 Playwright 自动滚动')
    await page.keyboard.press('Escape')
    await select.selectOption('已有预设')
    assert.equal((await calls('dev.preset.apply')).length, 0, 'selection alone never applies')
    const apply = page.getByRole('button', { name: '应用预设', exact: true })
    await apply.focus()
    await apply.press('Enter')
    assert.equal(await page.getByRole('button', { name: '新建预设…', exact: true }).isDisabled(), true, 'busy gates management')
    await page.getByRole('status').filter({ hasText: '已应用「已有预设」' }).waitFor()
    await page.waitForFunction(() => document.activeElement?.id === 'export-preset-select')
    assert.equal(await page.getByRole('checkbox', { name: '导出 mods', exact: true }).getAttribute('aria-checked'), 'false')
    await page.getByRole('button', { name: '保存到所选预设…', exact: true }).click()
    assert.equal((await calls('dev.preset.save')).length, 0, 'overwrite needs explicit confirmation')
    assert.equal(await page.getByRole('button', { name: '取消', exact: true }).evaluate((el) => document.activeElement === el), true, 'safe action receives focus')
    await page.keyboard.press('Escape')
    assert.equal(await page.getByRole('button', { name: '保存到所选预设…', exact: true }).evaluate((el) => document.activeElement === el), true, 'cancel restores focus')
    await page.getByRole('button', { name: '新建预设…', exact: true }).click()
    const input = page.getByRole('textbox', { name: '导出预设名称' })
    assert.equal(await input.evaluate((el) => document.activeElement === el), true)
    await input.fill('已有预设')
    await page.getByRole('button', { name: '检查同名预设…', exact: true }).click()
    assert.equal((await calls('dev.preset.save')).length, 0, 'new preset duplicate cannot silently overwrite')
    await page.getByRole('button', { name: '确认覆盖', exact: true }).click()
    await page.getByRole('status').filter({ hasText: '已保存「已有预设」' }).waitFor()
    assert.equal((await calls('dev.preset.save'))[0].params.overwrite, true)
    await page.getByRole('button', { name: '新建预设…', exact: true }).click()
    await input.fill('x'.repeat(41))
    assert.equal(await page.getByRole('button', { name: '创建预设', exact: true }).isDisabled(), true)
    await input.fill('新预设')
    await input.press('Enter')
    await page.getByRole('status').filter({ hasText: '已保存「新预设」' }).waitFor()
    assert.equal((await calls('dev.preset.save'))[1].params.overwrite, false)
    await page.getByRole('button', { name: '删除预设…', exact: true }).click()
    assert.equal((await calls('dev.preset.delete')).length, 0)
    await page.getByRole('button', { name: '确认删除', exact: true }).click()
    await page.getByRole('status').filter({ hasText: '已删除「新预设」' }).waitFor()
    assert.equal((await calls('dev.preset.delete')).length, 1)
    await page.waitForTimeout(100)
    assert.equal(await select.evaluate((el) => document.activeElement === el), true, 'delete returns focus to preset selector')
    // Backend snapshots from preset saving must not replace unsent scope choices.
    await page.getByRole('checkbox', { name: '导出 mods', exact: true }).click()
    await page.getByRole('button', { name: '测试特殊内容', exact: false }).click()
    await page.waitForTimeout(100)
    assert.equal(await page.getByRole('checkbox', { name: '导出 mods', exact: true }).getAttribute('aria-checked'), 'true', 'special rescan preserves unrelated local choices')
    assert.equal(await page.getByRole('checkbox', { name: '导出 logs', exact: true }).getAttribute('aria-checked'), 'true', 'special rescan syncs changed scope')
    const special = page.getByRole('button', { name: '测试特殊内容', exact: false })
    await special.hover()
    const peek = page.locator('[data-kind="peek"]')
    await peek.waitFor()
    await page.waitForTimeout(200)
    const peekBox = await peek.boundingBox()
    assert.ok(peekBox.x >= 11 && peekBox.x + peekBox.width <= 933 && peekBox.y >= 11 && peekBox.y + peekBox.height <= 657, 'peek retains viewport geometry')
    await page.mouse.move(5, 5)
    await page.waitForTimeout(300)
    const anchor = page.getByRole('button', { name: 'saves', exact: true })
    await anchor.scrollIntoViewIfNeeded()
    await anchor.hover()
    const layer = page.locator('[data-kind="sub"]')
    await layer.waitFor()
    await page.waitForTimeout(220)
    let a = await anchor.boundingBox(), f = await layer.boundingBox()
    assert.ok(f.x >= a.x + a.width, `submenu opens on right: ${JSON.stringify({ a, f })}`)
    assert.ok(f.x + f.width <= 933 && f.y >= 11 && f.y + f.height <= 657, 'submenu remains within 944x668')
    geometry.push({ reducedMotion, viewport: '944x668', anchor: a, layer: f })
    const sx = a.x + a.width, sy = a.y + a.height / 2
    await page.mouse.move(sx, sy)
    await page.mouse.move((sx + f.x) / 2, sy, { steps: 6 })
    await page.waitForTimeout(450)
    assert.equal(await layer.isVisible(), true, 'safe pointer handoff survives delay')
    await page.mouse.move(f.x + 60, f.y + 60)
    await page.screenshot({ path: resolve(artifacts, `menu-944-${reducedMotion}.png`) })
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    await anchor.click()
    await layer.waitFor()
    await page.waitForTimeout(200)
    assert.equal(await layer.locator('button').first().evaluate((el) => document.activeElement === el), true, 'click opens with focus inside')
    const handle = layer.locator('[data-drag-handle]')
    const h = await handle.boundingBox()
    await page.mouse.move(h.x + 70, h.y + 12)
    await page.mouse.down()
    await page.mouse.move(h.x + 120, h.y - 18, { steps: 12 })
    await page.mouse.up()
    await page.waitForTimeout(500)
    f = await layer.boundingBox()
    assert.ok(f.x >= 11 && f.x + f.width <= 933 && f.y >= 11 && f.y + f.height <= 657, 'drag settles inside viewport')
    await page.keyboard.press('Escape')
    await page.waitForTimeout(200)
    await page.setViewportSize({ width: 1000, height: 668 })
    await anchor.scrollIntoViewIfNeeded()
    await anchor.click()
    await layer.waitFor()
    await page.waitForTimeout(200)
    await page.setViewportSize({ width: 944, height: 668 })
    await page.waitForTimeout(200)
    a = await anchor.boundingBox(); f = await layer.boundingBox()
    assert.ok(f.x >= a.x + a.width && f.x + f.width <= 933, 'open menu repositions after narrow resize')
    // Preset geometry: every control is within its card; no horizontal page overflow.
    await page.keyboard.press('Escape')
    await bar.scrollIntoViewIfNeeded()
    const overflow = await bar.evaluate((el) => {
      const r = el.getBoundingClientRect()
      return [...el.querySelectorAll('button,select,input')].some((item) => {
        const box = item.getBoundingClientRect()
        return box.left < r.left || box.right > r.right
      })
    })
    assert.equal(overflow, false, 'preset controls fit narrow card')
    await page.waitForTimeout(160)
    await page.screenshot({ path: resolve(artifacts, `presets-944-${reducedMotion}.png`) })
    await select.selectOption('已有预设')
    await page.getByRole('button', { name: /下一步：设置策略/ }).click()
    await page.getByRole('button', { name: '位置…', exact: true }).click()
    assert.equal(await page.getByPlaceholder('输出文件名').inputValue(), 'old.eapack')
    await page.evaluate(() => window.testReplaceSource())
    await page.waitForTimeout(100)
    assert.equal(await select.inputValue(), '', 'new sourceKey clears preset identity even at same path')
    assert.equal(await page.getByRole('checkbox', { name: '导出 saves', exact: true }).getAttribute('aria-checked'), 'false', 'new sourceKey replaces prior local scope')
    await page.getByRole('button', { name: /下一步：设置策略/ }).click()
    await page.getByRole('button', { name: '开始制作更新包', exact: true }).click()
    assert.equal(await page.evaluate(() => window.outputPicks.length), 2, 'a new source requires a fresh destination')
    assert.equal((await calls('dev.export')).length, 0, 'cancelling the new picker never overwrites the previous package')
    assert.deepEqual(errors, [], 'no browser or React errors')
    await context.close()
  }
} finally { await browser.close() }
console.log('PASS explicit presets, overwrite/delete confirmation, focus, busy guards, local scope, right menu, safe handoff, drag, resize, reduced motion')
console.log(JSON.stringify(geometry, null, 2))

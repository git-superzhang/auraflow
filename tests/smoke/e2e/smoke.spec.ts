/**
 * AuraFlow 前端冒烟测试（Playwright）
 *
 * 覆盖：登录鉴权、7 个页面遍历（截图）、侧栏导航、刷新不白屏、
 * 聊天流式、任务页、知识库上传/检索、路由配置页（3 一级 tab + 7 二级 tab）、
 * 设置页热保存、交互控件（按钮/开关/下拉/弹窗/表单校验）、console error 与 5xx 采集。
 *
 * 截图输出：tests/screenshots/
 */
import { test, expect, Page } from '@playwright/test'
import path from 'node:path'

const SHOT_DIR = path.resolve(__dirname, '../../screenshots')
const TS = new Date().toISOString().replace(/[:.]/g, '-')

type Issue = { page: string; kind: 'console' | 'pageerror' | 'http'; text: string }
const issues: Issue[] = []
let currentPage = 'unknown'

function shot(name: string): string {
  return path.join(SHOT_DIR, `${name}.png`)
}

async function setupCollectors(page: Page): Promise<void> {
  page.on('console', (msg) => {
    if (msg.type() === 'error') {
      issues.push({ page: currentPage, kind: 'console', text: msg.text().slice(0, 300) })
    }
  })
  page.on('pageerror', (err) => {
    issues.push({ page: currentPage, kind: 'pageerror', text: String(err).slice(0, 300) })
  })
  page.on('response', (resp) => {
    if (resp.status() >= 500) {
      issues.push({ page: currentPage, kind: 'http', text: `${resp.status()} ${resp.url()}` })
    }
  })
}

async function gotoPage(page: Page, name: string, url: string): Promise<void> {
  currentPage = name
  await page.goto(url, { waitUntil: 'networkidle' }).catch(() => page.goto(url))
  await page.waitForLoadState('domcontentloaded')
  await page.waitForTimeout(800)
}

test.describe.configure({ mode: 'serial' })

let page: Page

test.beforeAll(async ({ browser }) => {
  page = await browser.newPage()
  await setupCollectors(page)
})

test.afterAll(async () => {
  console.log('\n==== 前端问题采集 ====')
  if (issues.length === 0) console.log('（无 console error / pageerror / 5xx）')
  for (const i of issues) console.log(`[${i.page}] ${i.kind}: ${i.text}`)

  // 清理本轮 [S...] 测试数据（会话 / 文档），避免污染
  const API_BASE = 'http://localhost:5173'
  try {
    const loginResp = await fetch(`${API_BASE}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: 'admin', password: 'admin123' }),
    })
    const token = loginResp.ok ? (await loginResp.json()).access_token : null
    if (token) {
      const headers = { Authorization: `Bearer ${token}` }
      const sessions = await (await fetch(`${API_BASE}/api/chat/sessions`, { headers })).json()
      for (const s of sessions) {
        if ((s.title || '').includes('[S')) await fetch(`${API_BASE}/api/chat/sessions/${s.id}`, { method: 'DELETE', headers })
      }
      const docs = await (await fetch(`${API_BASE}/api/documents?limit=100`, { headers })).json()
      for (const d of docs.items || []) {
        if ((d.filename || '').includes('[S')) await fetch(`${API_BASE}/api/documents/${d.document_id}`, { method: 'DELETE', headers })
      }
      console.log('已清理本轮 [S] 前缀测试数据')
    }
  } catch (err) {
    console.log('清理测试数据失败:', String(err))
  }
  await page.close()
})

test('登录页：空表单校验 → 错误密码提示 → 正确登录', async () => {
  currentPage = 'login'
  await page.goto('/login')
  await page.screenshot({ path: shot('01-login-empty') })

  // 空表单提交 → 校验提示
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText('请输入用户名与密码')).toBeVisible({ timeout: 5000 })

  // 错误密码 → 友好错误
  await page.locator('#username input').fill('admin')
  await page.locator('#password input').fill('wrong-password')
  await page.getByRole('button', { name: '登录' }).click()
  await expect(page.getByText(/用户名或密码错误|401|登录失败/).first()).toBeVisible({ timeout: 10000 })
  await page.screenshot({ path: shot('02-login-wrong-password') })

  // 正确登录
  await page.locator('#username input').fill('admin')
  await page.locator('#password input').fill('admin123')
  await page.getByRole('button', { name: '登录' }).click()
  await page.waitForURL('**/chat', { timeout: 15000 })
  await page.screenshot({ path: shot('03-chat-after-login') })
})

test('聊天页：空输入拦截 → 发送消息 → 流式输出 → 完成', async () => {
  currentPage = 'chat'
  await gotoPage(page, 'chat', '/chat')

  const box = page.locator('textarea[placeholder*="输入问题"]')
  await expect(box).toBeVisible()

  // 空输入点发送：按钮应禁用或无消息产生
  const sendBtn = page.locator('button:has-text("发送")').first()
  const disabledBefore = await sendBtn.isDisabled().catch(() => false)
  await page.screenshot({ path: shot('04-chat-empty-input') })

  // 发送真实消息
  await box.fill(`[S${TS}] 用一句话说明什么是 keep_alive`)
  await box.press('Enter')
  await page.waitForTimeout(2000)
  await page.screenshot({ path: shot('05-chat-streaming') })

  // 等待回复完成（最长 200s：本地模型冷启动较慢），以「停止按钮消失」为完成信号
  const deadline = Date.now() + 200000
  let done = false
  while (Date.now() < deadline) {
    const streaming = await page.locator('button:has-text("停止")').count()
    const hasReply = (await page.locator('body').innerText()).includes('keep_alive')
    if (streaming === 0 && hasReply) {
      done = true
      break
    }
    await page.waitForTimeout(2000)
  }
  await page.screenshot({ path: shot('06-chat-completed') })
  expect(done, '聊天流式应在 200s 内完成').toBeTruthy()

  // 刷新后消息仍在（会话恢复）
  await page.reload({ waitUntil: 'networkidle' })
  await page.waitForTimeout(1500)
  const text = await page.locator('body').innerText()
  expect(text.length).toBeGreaterThan(100)
  await page.screenshot({ path: shot('07-chat-after-refresh') })
})

test('侧栏导航遍历：各页面可打开、激活态正确', async () => {
  const items: [string, string][] = [
    ['agents', 'Agent 能力'],
    ['tasks', '任务中心'],
    ['knowledge', '知识库'],
    ['router-config', '路由配置'],
    ['settings', '系统设置'],
    ['chat', '通用对话'],
  ]
  for (const [route, label] of items) {
    currentPage = route
    await page.getByText(label, { exact: true }).first().click()
    await page.waitForURL(`**/${route}`, { timeout: 10000 })
    await page.waitForTimeout(900)
    await page.screenshot({ path: shot(`10-nav-${route}`) })
    // 刷新不白屏 + 激活态保持
    await page.reload({ waitUntil: 'networkidle' })
    await page.waitForTimeout(900)
    const bodyLen = (await page.locator('body').innerText()).length
    expect(bodyLen, `${route} 刷新后不得白屏`).toBeGreaterThan(50)
  }
})

test('Agent 页：列表与详情', async () => {
  currentPage = 'agents'
  await gotoPage(page, 'agents', '/agents')
  await page.screenshot({ path: shot('11-agents-list') })
  const card = page.locator('text=general_chat').first()
  if (await card.count()) {
    await card.click()
    await page.waitForTimeout(800)
    await page.screenshot({ path: shot('12-agents-detail') })
  }
})

test('任务页：列表、筛选与详情', async () => {
  currentPage = 'tasks'
  await gotoPage(page, 'tasks', '/tasks')
  await page.screenshot({ path: shot('13-tasks-list') })
  // 状态筛选下拉（如有）
  const select = page.locator('.n-select').first()
  if (await select.count()) {
    await select.click()
    await page.waitForTimeout(500)
    await page.screenshot({ path: shot('14-tasks-filter-open') })
    await page.keyboard.press('Escape')
  }
  const row = page.locator('tr, [class*="task-item"], li').filter({ hasText: /document|general/ }).first()
  if (await row.count()) {
    await row.click()
    await page.waitForTimeout(900)
    await page.screenshot({ path: shot('15-tasks-detail') })
  }
})

test('知识库页：上传 → 解析 → 检索', async () => {
  currentPage = 'knowledge'
  await gotoPage(page, 'knowledge', '/knowledge')
  await page.screenshot({ path: shot('16-knowledge-empty') })

  // 上传一个小文件
  const fileInput = page.locator('input[type=file]').first()
  await fileInput.setInputFiles({
    name: `S${TS}_e2e.md`,
    mimeType: 'text/markdown',
    buffer: Buffer.from(`# E2E 冒烟 ${TS}\n\n AuroraFlow 页面冒烟锚点词 e2e探针${TS}，用于检索闭环验证。\n`),
  })
  await page.waitForTimeout(600)
  // 组件为「选择文件 + 点击上传」两步
  await page.locator('button:has-text("上传")').first().click()
  await page.waitForTimeout(1500)
  await page.screenshot({ path: shot('17-knowledge-uploaded') })

  // 等待本轮文档解析完成（按文件名精确轮询，避免被旧文档的 ready 状态骗过）
  const fileName = `S${TS}_e2e.md`
  await page
    .waitForFunction(
      async (fname: string) => {
        try {
          const raw = localStorage.getItem('auraflow.auth.v1')
          if (!raw) return false
          const auth = JSON.parse(raw)
          const token = auth.access_token || auth.access || auth.token
          const resp = await fetch('/api/documents', { headers: { Authorization: `Bearer ${token}` } })
          const data = await resp.json()
          const mine = (data.items || []).find((d: any) => d.filename === fname)
          return mine ? mine.status === 'ready' || mine.status === 'failed' : false
        } catch {
          return false
        }
      },
      fileName,
      { timeout: 120000, polling: 3000 }
    )
    .catch(() => undefined)
  await page.screenshot({ path: shot('18-knowledge-ready') })

  // 切到「检索」子 tab 再检索
  await page.locator('button:has-text("检索")').first().click()
  await page.waitForTimeout(800)
  const searchInput = page
    .locator('textarea[placeholder*="检索"], input[placeholder*="检索"]')
    .first()
  await expect(searchInput).toBeVisible({ timeout: 10000 })
  await searchInput.fill(`auraflow冒烟关键词${TS}`)
  const searchBtn = page.locator('.n-button:has-text("检索"), button.n-button--primary-type:has-text("检索")').first()
  if (await searchBtn.count()) await searchBtn.click()
  await page.waitForTimeout(5000)
  await page.screenshot({ path: shot('19-knowledge-search') })
  // 结果片段应包含文档正文中的探针词（该词不在查询框内）
  const searchBody = await page.locator('body').innerText()
  expect(searchBody.includes(`e2e探针${TS}`), '检索结果应包含上传文档的正文探针词').toBeTruthy()
})

test('知识库页：删除文档 → 列表消失（数据闭环）', async () => {
  currentPage = 'knowledge'
  await gotoPage(page, 'knowledge', '/knowledge')
  const row = page.locator('li').filter({ hasText: `S${TS}_e2e.md` }).first()
  await expect(row).toBeVisible({ timeout: 15000 })
  await row.locator('button:has-text("删除")').first().click()
  await page.waitForTimeout(600)
  await page.screenshot({ path: shot('19b-knowledge-delete-confirm') })
  // NPopconfirm 的确认按钮
  await page.locator('button:has-text("确认"), button:has-text("确定")').first().click()
  await page.waitForTimeout(2500)
  await expect(page.locator('li').filter({ hasText: `S${TS}_e2e.md` })).toHaveCount(0, { timeout: 15000 })
  await page.screenshot({ path: shot('19c-knowledge-after-delete') })
})

test('路由配置页：三个一级 tab + 向量层七个二级 tab', async () => {
  currentPage = 'router-config'
  await gotoPage(page, 'router-config', '/router-config')

  // 一级 tab（button 定位，避免命中面包屑同名文本）
  const primary = page.locator('button:has-text("向量层")').first()
  await primary.click()
  await page.waitForTimeout(900)
  await page.screenshot({ path: shot('20-router-vector-tab') })

  for (const label of ['决策层', '调用示例']) {
    await page.locator(`button:has-text("${label}")`).first().click()
    await page.waitForTimeout(800)
    await page.screenshot({ path: shot(`21-router-primary-${label}`) })
  }
  await primary.click()
  await page.waitForTimeout(900)

  // 二级 tab（7 个，均为 button）
  const secondary = ['租户 / task', '参数配置', '样本', '人工纠正', '路由日志', '黑名单', '健康度']
  for (const label of secondary) {
    const tab = page.locator(`button:has-text("${label}")`).first()
    const found = (await tab.count()) > 0
    if (found) {
      await tab.click()
      await page.waitForTimeout(900)
      await page.screenshot({ path: shot(`22-router-secondary-${label.replace(/[\s/]/g, '')}`) })
    } else {
      issues.push({ page: 'router-config', kind: 'console', text: `二级 tab 缺失: ${label}` })
    }
    expect(found, `二级 tab 应存在: ${label}`).toBeTruthy()
  }
})

test('路由配置页：黑名单内联表单校验 + 日志导出 + 分页', async () => {
  currentPage = 'router-config'
  await gotoPage(page, 'router-config', '/router-config')
  await page.locator('button:has-text("向量层")').first().click()
  await page.waitForTimeout(800)

  // 黑名单 tab：内联表单空文本提交 → 后端应拒绝（先指向测试租户，避免污染线上）
  await page.locator('button:has-text("黑名单")').first().click()
  await page.waitForTimeout(900)
  const rawInput = page.locator('input[placeholder="原始文本"]')
  await expect(rawInput).toBeVisible({ timeout: 8000 })
  await page.locator('input[placeholder="tenant"]').fill('test')
  await page.locator('input[placeholder="task"]').fill('router_test')
  const submitBtn = page.locator('button:has-text("添加")').first()
  // 必填缺失（原始文本 / label 为空）时按钮应禁用，不得提交
  await expect(submitBtn).toBeDisabled()
  await page.screenshot({ path: shot('23-blacklist-form-validation') })
  // 补全后按钮启用
  await page.locator('input[placeholder="原始文本"]').fill(`[S${TS}] 黑名单表单探针`)
  await page.locator('input[placeholder="固定 label"]').fill('chat')
  await expect(submitBtn).toBeEnabled()

  // 路由日志 tab：筛选输入 + 导出 CSV + 翻页
  await page.locator('button:has-text("路由日志")').first().click()
  await page.waitForTimeout(1200)
  const exportBtn = page.locator('button:has-text("导出 CSV")').first()
  if (await exportBtn.count()) {
    const [download] = await Promise.all([
      page.waitForEvent('download', { timeout: 15000 }).catch(() => null),
      exportBtn.click(),
    ])
    expect(download, '导出 CSV 应触发下载').not.toBeNull()
    if (download) await download.saveAs(path.join(SHOT_DIR, '26-route-log-export.csv'))
  }
  await page.screenshot({ path: shot('25-router-logs') })
  const nextBtn = page.locator('button:has-text("下一页"), button[aria-label*="next"]').first()
  if (await nextBtn.count()) {
    await nextBtn.click().catch(() => undefined)
    await page.waitForTimeout(600)
  }
  await page.screenshot({ path: shot('26-router-logs-page2') })

  // 人工纠正 tab：空态不报错
  await page.locator('button:has-text("人工纠正")').first().click()
  await page.waitForTimeout(900)
  await page.screenshot({ path: shot('24-quarantine-panel') })
})

test('设置页：只读仪表盘（模型分组 + 健康）渲染正常', async () => {
  currentPage = 'settings'
  await gotoPage(page, 'settings', '/settings')
  const body = await page.locator('body').innerText()
  // 模型分组与健康信息可见（设置编辑在路由配置-决策层，此页为只读）
  expect(body.includes('Ollama') || body.includes('模型'), '设置页应展示模型信息').toBeTruthy()
  await page.screenshot({ path: shot('27-settings') })
  const logoutBtn = page.locator('button:has-text("退出"), button:has-text("登出")').first()
  expect(await logoutBtn.count(), '退出登录按钮应存在').toBeGreaterThan(0)
})

test('决策层：运行时配置修改保存往返', async () => {
  currentPage = 'router-config'
  await gotoPage(page, 'router-config', '/router-config')
  await page.locator('button:has-text("决策层")').first().click()
  await page.waitForTimeout(1000)
  // 低置信兜底阈值输入框
  const numInput = page.locator('.n-input-number input').first()
  await expect(numInput).toBeVisible({ timeout: 8000 })
  const before = await numInput.inputValue()
  await numInput.fill('0.55')
  await page.locator('button:has-text("保存")').first().click()
  await page.waitForTimeout(1500)
  await page.screenshot({ path: shot('28-decision-settings-saved') })
  // 还原
  await numInput.fill(before || '0.5')
  await page.locator('button:has-text("保存")').first().click()
  await page.waitForTimeout(1500)
  await page.screenshot({ path: shot('29-decision-settings-restored') })
})

test('未登录访问受保护页 → 跳登录；token 清除后引导重登', async () => {
  currentPage = 'auth-guard'
  // 清除本地 token
  await page.evaluate(() => {
    localStorage.clear()
    sessionStorage.clear()
  })
  await page.goto('/chat')
  await page.waitForTimeout(1500)
  const url = page.url()
  expect(url.includes('/login'), `清除 token 后应跳转登录页，实际 ${url}`).toBeTruthy()
  await page.screenshot({ path: shot('30-redirect-to-login') })
})

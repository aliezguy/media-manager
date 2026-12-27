// All requests are fulfilled locally, including the confirmation action.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')
async function check(browser, width) {
  const page = await browser.newPage({ viewport: {width, height: 840} })
  page.setDefaultTimeout(4000)
  const errors = [], actions = []
  page.on('pageerror', e => errors.push(e.message))
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname !== 'test.invalid') return route.abort()
    if (!url.pathname.startsWith('/api/'))
      return route.fulfill({path:path.join(__dirname,'../dist',url.pathname==='/'?'index.html':url.pathname)})
    let json = {}
    if (url.pathname.startsWith('/api/automation/organize')) {
      assert.equal(route.request().headers()['x-automation-key'], 'fixture')
      if (route.request().method() === 'POST') actions.push(url.pathname)
      json = {settings:{drama:'manual',variety:'preview'},instances:{},clock:{},counts:{ready:1},total:1,
        rows:[{id:7,title:'测试(2026) {tmdb=123}',mode:'manual',category:'国产剧',status:'ready',
          moves:[{kind:'入库',src:'/源/E01.mkv',dst:'/库/E01.mkv'}],journal:[],rows:[]}]}
    }
    return route.fulfill({json})
  })
  await page.goto('https://test.invalid')
  const click = text => page.getByText(text,{exact:true}).first().click()
  await page.getByPlaceholder('自动化管理密钥').fill('fixture')
  await click('进入整理中心')
  await click('查看方案')
  await page.getByText('/库/E01.mkv', {exact:false}).first().waitFor()
  await click('执行方案')
  await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname.endsWith('/automation/organize')), click('确认执行')])
  assert.deepEqual(actions,['/api/automation/organize/7/execute'])
  assert.ok(await page.locator('.organize-center').evaluate(el=>el.scrollWidth <= el.clientWidth + 2))
  assert.deepEqual(errors,[])
  await page.close()
  console.log(width, 'ok')
}
;(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH})
  try { for (const width of [390,1366]) await check(browser,width) }
  finally { await browser.close() }
})().catch(e=>{console.error(e);process.exitCode=1})

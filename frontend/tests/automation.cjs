// Run after npm run build with Playwright available. All browser requests are intercepted.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')
const path = require('node:path')

async function check(browser, width) {
  const page = await browser.newPage({viewport:{width,height:860}})
  page.setDefaultTimeout(5000)
  const errors = []
  const saved = []
  page.on('pageerror', e => errors.push(e.message))
  const settings = {telegram:{events:{},muted:[]},variety:{libraries:['1'],providers:[]},rules:{r:'规则'},schedule:{}}
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    if (url.hostname !== 'test.invalid') return route.abort()
    if (!url.pathname.startsWith('/api/'))
      return route.fulfill({path:path.join(__dirname,'../dist',url.pathname==='/'?'index.html':url.pathname)})
    let json = {}
    if(url.pathname.startsWith('/api/automation')) {
      assert.equal(route.request().headers()['x-automation-key'], 'fixture')
      if(route.request().method()==='PUT') saved.push(url.pathname)
    }
    if(url.pathname==='/api/automation') json=settings
    if(url.pathname.endsWith('/sources')) json={libraries:{1:'综艺'},providers:['A','B']}
    if(url.pathname==='/api/automation/list') {
      const view = url.searchParams.get('view')
      json={total:1,rows:[{id:1,show:'示例',status:'review',item:'123',binding:{},data:{meta:{title:'第六期'},candidates:[]},message:'测试通知',season:3,number:6,reason:view}]}
    }
    return route.fulfill({json})
  })
  await page.goto('https://test.invalid')
  const click = name => page.getByText(name,{exact:true}).first().click()
  for(const [menu, tabs] of [['媒体弹幕管理',['自动追更','匹配管理','下载记录']],['基础配置',['Telegram 通知']]]) {
    if(width<768) await page.locator('.mobile-menu-trigger').click()
    await click(menu)
    for(const tab of tabs) {
      await click(tab)
      if(await page.getByPlaceholder('管理密钥').count()) {
        await page.getByPlaceholder('管理密钥').fill('fixture')
        await click('进入管理')
      }
      if(tab==='自动追更') await click('保存自动追更')
      if(tab==='Telegram 通知') await click('保存通知设置')
      await page.locator('.automation summary').first().click()
      const bounds = await page.locator('.automation').boundingBox()
      assert.ok(bounds.x >= 0 && bounds.x+ bounds.width <= width+1,tab+' outside viewport')
      const overflow = await page.locator('.automation').evaluate(el => el.scrollWidth-el.clientWidth)
      assert.ok(overflow<=2,tab+' horizontal overflow '+overflow)
      console.log(width,tab,'ok')
    }
  }
  assert.deepEqual(saved,['/api/automation/variety','/api/automation/telegram'])
  assert.deepEqual(errors,[])
  await page.close()
}
;(async()=>{
  const browser = await chromium.launch({executablePath:process.env.CHROME_PATH})
  try { for (const width of [390,1366]) await check(browser,width) }
  finally { await browser.close() }
})().catch(e=>{console.error(e);process.exitCode=1})

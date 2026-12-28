import acceptance as app,tempfile
from playwright.sync_api import sync_playwright
with tempfile.TemporaryDirectory() as folder, app.running(folder), sync_playwright() as pw:
    b=pw.chromium.launch(channel='msedge',headless=True)
    p=b.new_page()
    p.set_default_timeout(4000)
    errors=[]
    p.on('pageerror',lambda e:errors.append(e.name))
    p.goto(app.origin+'/#'+app.admin)
    p.wait_for_function("!location.hash")
    p.wait_for_timeout(450)
    def check(tag):
        print(tag,p.evaluate('[innerWidth,document.documentElement.scrollWidth]'))
        p.screenshot(path=app.Path(folder)/(tag+'.png'))
    check('desktop')
    p.set_viewport_size(dict(width=390,height=844))
    for width in (320,390,768,1024,1280,390):
        p.set_viewport_size(dict(width=width,height=844))
        assert p.evaluate('''[...document.querySelectorAll(".nav button,#newTask,#refresh,.hero button")].every(el=>{const r=el.getBoundingClientRect();return r.left>=0&&r.right<=innerWidth})'''),width
    check('mobile')
    p.click('#newTask')
    p.fill('#taskTitle','本地验收测试')
    p.select_option('#mode','manual')
    check('dialog')
    p.click('#submit')
    p.wait_for_selector('#formDialog',state='hidden')
    p.wait_for_timeout(300)
    check('created')
    assert app.api('state')['tasks'][0]['title']=='本地验收测试'
    p.click('.nav [data-page="tasks"]')
    for action in ['dispatch','manual_start','manual_result','accept']:
        p.click('[data-act="'+action+'"]')
        if action=='manual_result':p.fill('#evidence','隔离操作记录')
        if action in ('manual_result','accept'):
            p.click('#submit')
            p.wait_for_selector('#formDialog',state='hidden')
    assert app.api('state')['tasks'][0]['state']=='done'
    print('Edge manual workflow OK')
    p.click('.nav [data-page="settings"]')
    p.click('[data-act="export"]')
    assert '不会自动脱敏' in p.inner_text('#formDesc')
    p.click('#cancel')
    p.click('[data-act="export"]')
    with p.expect_download() as d:p.click('#submit')
    content=d.value.path().read_text(encoding='utf8')
    assert '隔离操作记录' in content
    assert not any(x in content for x in (app.admin,'token_hash','lease_hash'))
    print('Export cancel and contents OK')
    assert not errors,errors
    b.close()

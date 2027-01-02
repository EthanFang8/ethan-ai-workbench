import acceptance as app,tempfile,subprocess,sys,sqlite3,contextlib
from playwright.sync_api import sync_playwright
with tempfile.TemporaryDirectory() as folder, app.running(folder) as original, sync_playwright() as pw:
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
    title='跨部门项目进度复核与每月工作简报——'+'X'*50+'第一阶段'
    p.fill('#taskTitle',title)
    p.select_option('#mode','manual')
    check('dialog')
    p.click('#submit')
    p.wait_for_selector('#formDialog',state='hidden')
    p.wait_for_timeout(300)
    check('created')
    assert app.api('state')['tasks'][0]['title']==title
    p.click('.nav [data-page="tasks"]')
    for width in (320,360,390,414,480,481,540,768,851,1024,1280,390):
        p.set_viewport_size(dict(width=width,height=844))
        assert p.locator('.task-title').inner_text().endswith(title)
        assert p.locator('.task').evaluate("""card=>{
            const box=card.getBoundingClientRect();
            const title=card.querySelector('.task-title');
            const info=card.querySelector('.info').getBoundingClientRect();
            const actions=card.querySelector('.task-actions').getBoundingClientRect();
            const inside=[title,...card.querySelectorAll('.task-actions > *')].every(el=>{
                const r=el.getBoundingClientRect();
                return r.left>=box.left && r.right<=box.right && el.scrollWidth<=el.clientWidth+1;
            });
            const layout=innerWidth<=480 ? actions.top>=info.bottom :
                innerWidth>=1024 ? actions.left>=info.right : true;
            return inside && layout && info.width>=Math.min(200,box.width-30) &&
                box.left>=0 && box.right<=innerWidth && card.scrollWidth<=card.clientWidth;
        }"""),width
    p.locator('#search').focus()
    for selector in ('#filter','[data-act="copyId"]','[data-act="dispatch"]'):
        p.keyboard.press('Tab')
        assert p.locator(selector).evaluate("el=>el.matches(':focus-visible') && getComputedStyle(el).outlineStyle!=='none'")
    print('Edge task card widths and keyboard focus OK')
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
    member = app.api('agents', {'name': 'backup test'})['id']
    old = app.api('agent-token', {'agent_id': member, 'confirmed': True})['token']
    task = app.api('tasks', {'title': 'queued test', 'owner': member})
    app.api('task-action', {'task_id': task['id'], 'action': 'dispatch', 'version': task['version']})
    p.click('[data-act="backup"]')
    path = app.Path(p.inner_text('#formFields pre'))
    assert path.is_file() and path.parent.resolve() == (app.Path(folder) / 'backups').resolve()
    p.click('#submit')
    # A background renewal must not invalidate a stop dialog already on screen.
    claim = app.api('worker/claim', {'task_id': task['id']}, old)
    lease = {'task_id': task['id'], 'lease': claim['lease']}
    app.api('worker/ack', lease, old)
    p.click('.nav [data-page="tasks"]')
    p.click('#refresh')
    p.click('[data-act="stop"]')
    p.check('#stopConfirm')
    app.api('worker/renew', lease, old)
    p.click('#submit')
    p.wait_for_selector('#formDialog', state='hidden')
    held = next(t for t in app.api('state')['tasks'] if t['id'] == task['id'])
    assert held['state'] == 'blocked'
    app.api('worker/result', dict(lease, evidence='late'), old, 403)
    print('Edge stop during renewal and rejected late result OK')
    # Exercise the real exit dialog with a separate SQLite writer.
    p.click('.nav [data-page="settings"]')
    p.click('[data-act="shutdown"]')
    p.check('#exitConfirm')
    with contextlib.closing(sqlite3.connect(app.Path(folder) / 'workbench.sqlite3')) as writer:
        writer.execute('BEGIN IMMEDIATE')
        with p.expect_response('**/api/shutdown', timeout=12000) as response:
            p.click('#submit')
        assert response.value.status == 503
        p.wait_for_selector('#formError', state='visible')
        assert '退出未完成' in p.inner_text('#formError')
        assert p.is_checked('#exitConfirm') and p.is_enabled('#submit')
    assert app.api('state')['tasks']
    p.click('#submit')
    p.get_by_text('本机服务已停止', exact=True).wait_for()
    original.wait(timeout=8)
    assert original.returncode == 0
    print('Edge exit conflict, visible error and retry OK')
    assert not errors,errors
    b.close()
    with tempfile.TemporaryDirectory() as tmp:
        recovered = app.Path(tmp) / 'recovered'
        subprocess.run([sys.executable, str(app.root / 'restore_backup.py'), str(path), str(recovered)],
                       check=True, timeout=15, stdout=subprocess.DEVNULL)
        with app.running(str(recovered)):
            state = app.api('state')
            assert {t['state'] for t in state['tasks']} == {'done', 'blocked'}
            assert not state['agents'][0]['connected']
            app.api('worker/claim', {}, old, 401)
            print('Edge backup, CLI restore, queue hold and old token rejection OK')

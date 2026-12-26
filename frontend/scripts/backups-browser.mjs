import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createServer } from 'vite';
import react from '@vitejs/plugin-react';
import { chromium } from 'playwright';

// Real query/mutation/form hooks and the production schedule modal. Only HTTP,
// current workspace, toast output and translation are controlled boundaries.
const root = fileURLToPath(new URL('../', import.meta.url));
const fixture = `
import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import {WorkspaceTestContext} from '/src/contexts/useWorkspace.js';
import {useBackupSchedules} from '/src/hooks/useBackupSchedules.js';
import {MemoryRouter,Routes,Route} from 'react-router-dom';
import {PageTopbarContext} from '/src/hooks/useTopbarActions.js';
import {ConfirmProvider} from '/src/contexts/ConfirmContext.jsx';
import Backups from '/src/pages/Backups.jsx';
import {getBackups,backupDatabase,restoreDatabase} from '/src/services/api/system.js';
import AddScheduleModal from '/src/components/backups/AddScheduleModal.jsx';
import ProtectionStatusCard from '/src/components/backups/ProtectionStatusCard.jsx';
import {runBackupDrill} from '/src/services/api/backupProtection.js';
window.calls=[];window.messages=[];window.workspace='one';
window.toast={error:value=>window.messages.push(['error',value]),success:value=>window.messages.push(['success',value])};
window.rows={one:[{id:1,name:'Daily',enabled:true,next_run_at:'2026-09-06T02:00:00-04:00',timezone:'America/New_York'}],two:[{id:2,name:'Other workspace',enabled:true}]};
window.testApi={
 getBackups,backupDatabase,restoreDatabase,
 async request(url,{method='GET',body}={}){
    const res=await fetch('/controlled-api'+url,{method,body:JSON.stringify(body)});
    const payload=await res.json();
    if(!res.ok)throw new Error(payload.error);
    return payload;
 },
 getViews:async()=>({views:[]}),getApps:async()=>({apps:[]}),
 getBackupStats:async()=>({}),getBackupConfig:async()=>({}),
 getStorageConfig:async()=>({provider:'local'}),getBackupCostSummary:async()=>null,getBackupCostRates:async()=>null,
 getBackupSchedules:()=>{window.calls.push(['get',window.workspace]);const result={schedules:window.rows[window.workspace].map(row=>({...row})),timezone:'America/New_York'};return window.holdRead?new Promise(resolve=>window.finishRead=()=>resolve(result)):Promise.resolve(result)},
 addBackupSchedule:(...args)=>{window.calls.push(['create',...args]);return new Promise((resolve,reject)=>{window.finishCreate=()=>{window.rows.one.push({id:3,name:args[0],enabled:true});resolve({id:3})};window.failCreate=()=>reject(Object.assign(new Error('Please fix the field'),{fieldErrors:{name:'Already exists'}}))})},
 updateBackupSchedule:(id,body)=>{window.calls.push(['toggle',id,body]);window.rows[window.workspace]=window.rows[window.workspace].map(row=>row.id===id?{...row,...body}:row);return Promise.resolve({})},
 removeBackupSchedule:id=>{window.calls.push(['remove',id]);window.rows[window.workspace]=window.rows[window.workspace].filter(row=>row.id!==id);return Promise.resolve({})}
};
function Screen(){const store=useBackupSchedules();const [open,setOpen]=useState(true);const [badge,setBadge]=useState('never');return <>
 <output id="rows">{JSON.stringify(store.schedules)}</output>
 <button id="toggle" onClick={()=>store.toggle(store.schedules[0])}>Toggle</button>
 <button id="remove" onClick={()=>store.remove(store.schedules[0].id)}>Remove</button>
 <button id="open" onClick={()=>setOpen(true)}>Create</button>
 <ProtectionStatusCard policyView={{policy:{enabled:true,last_status:'degraded'},restore_proof:{badge,can_drill:true}}}
 onRunDrill={()=>runBackupDrill.call({request:(url,options)=>{window.calls.push(['drill',url,options.method]);setBadge('ok')}},'application',17)} />
 <AddScheduleModal open={open} onClose={()=>setOpen(false)} onCreate={store.create} onCreated={()=>setOpen(false)} remoteEnabled timezone={store.timezone}/>
 </>}
function Archive(){
 const [topbar,setTopbarActions]=useState(null);
 return <MemoryRouter initialEntries={['/backups/snapshots']}>
   <PageTopbarContext.Provider value={{setTopbarActions}}>
     {topbar}
     <ConfirmProvider><Routes><Route path="/backups/:tab" element={<Backups/>}/></Routes></ConfirmProvider>
   </PageTopbarContext.Provider>
 </MemoryRouter>;
}
function App(){const [workspace,setWorkspace]=useState('one');window.changeWorkspace=()=>{window.workspace='two';setWorkspace('two')};return <WorkspaceTestContext.Provider value={{activeWorkspaceId:workspace}}>{location.search==='?archive'?<Archive/>:<Screen/>}</WorkspaceTestContext.Provider>}
createRoot(document.getElementById('root')).render(<React.StrictMode><App/></React.StrictMode>);
`;
const server = await createServer({
    root, configFile: false, logLevel: 'error', resolve: { alias: { '@': path.join(root, 'src') } },
    cacheDir: path.join(root, 'node_modules/.vite-backups-regression'),
    optimizeDeps: { entries: [] }, server: { host: '127.0.0.1', port: 0 },
    plugins: [{
        name: 'backup-regression-fixtures', enforce: 'pre',
        resolveId(id) {
            if (id === 'react-i18next') return '\0test-i18n';
            if (id.endsWith('/backups-fixture.jsx')) return path.join(root, 'backups-fixture.jsx');
        },
        load(id) {
            const normalized = id.replaceAll('\\', '/');
            if (id === '\0test-i18n') return `const t=(key,fallback,values)=>typeof fallback==='string'?fallback.replaceAll('{{name}}',values?.name??''):key;export const useTranslation=()=>({t});export const Trans=({defaults})=>defaults;`;
            if (normalized.endsWith('/src/contexts/useWorkspace.js')) return `import {createContext,useContext} from 'react';export const WorkspaceTestContext=createContext({});export const useWorkspace=()=>useContext(WorkspaceTestContext);`;
            if (normalized.endsWith('/src/contexts/useToast.js')) return `export const useToast=()=>window.toast;`;
            // No extensions are installed in this workspace.
            if (normalized.endsWith('/src/plugins/contributions.js')) return 'export const useContributions=()=>({}),resolveComponent=()=>null,getPluginModule=()=>null;';
            if (normalized.endsWith('/src/services/api.js') || normalized.endsWith('/src/services/api/index.js')) return `export default new Proxy({}, {get:(_,key)=>(...args)=>window.testApi[key](...args)});`;
            if (normalized.endsWith('/backups-fixture.jsx')) return fixture;
        },
        configureServer(vite) {
            vite.middlewares.use('/backups-check', async (_req, res) => {
                res.setHeader('Content-Type', 'text/html');
                res.end(await vite.transformIndexHtml('/backups-check', '<div id="root"></div><script type="module" src="/backups-fixture.jsx"></script>'));
            });
        },
    }, react()],
});
const executablePath = [process.env.CHROME_PATH, chromium.executablePath(), 'C:/Program Files/Google/Chrome/Application/chrome.exe', 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'].find(candidate => candidate && existsSync(candidate));

async function checkDatabaseArchive(page) {
    // The controlled store survives a full page reload. Its archive names
    // deliberately give no hint about the source or the intended destination.
    const legacy = { name: 'mysql_wrong_name_20260729.sql.gz', type: 'database', metadata_missing: true,
        path: '/fixture/legacy.sql.gz', size: 128, timestamp: '2026-07-29T01:00:00Z' };
    const rows = [legacy];
    const calls = [];
    await page.route('**/controlled-api/**', async route => {
        const request = route.request();
        const endpoint = new URL(request.url()).pathname;
        if (request.method() === 'GET' && endpoint === '/controlled-api/backups') {
            return route.fulfill({ json: { backups: rows } });
        }
        const body = request.postDataJSON();
        calls.push([request.method(), endpoint, body]);
        if (endpoint === '/controlled-api/backups/database') {
            const name = `snapshot-${rows.length}.sql.gz.enc`;
            rows.push({ ...legacy, name, path: '/fixture/' + name, encrypted: true, metadata_missing: false,
                database_type: body.db_type, database_name: body.db_name, database_host: body.host, database_port: body.port });
            return route.fulfill({ json: { backup: rows.at(-1) } });
        }
        if (endpoint === '/controlled-api/backups/restore/database') return route.fulfill({ json: { success: true } });
        return route.fulfill({ status: 404, json: { error: 'Unexpected request' } });
    });
    await page.goto(page.url() + '?archive');
    const choose = async (id, label) => {
        await page.locator(id).click();
        await page.getByRole('option', { name: label, exact: true }).click();
    };
    const restore = page.getByRole('button', { name: 'Restore backup', exact: true });
    const warning = page.getByRole('alertdialog');
    for (const [engine, label, port] of [['mysql', 'MySQL', 13306], ['postgresql', 'PostgreSQL', 15432]]) {
        await page.getByRole('button', { name: 'Back up now' }).click();
        await choose('#backup-type', 'Database only');
        if (engine !== 'mysql') await choose('#backup-db-type', label);
        await page.locator('#backup-db-name').fill('demo_source');
        const form = page.locator('[data-walkthrough="backup-create-form"]');
        await form.getByLabel('Username').fill('demo_reader');
        await form.getByLabel('Password').fill('dummy-source');
        await form.getByLabel('Host').fill('source.invalid');
        await form.getByLabel('Port').fill(String(port));
        await page.locator('[data-walkthrough="backup-create-submit"]').click();
        await form.waitFor({ state: 'hidden' });
        assert.deepEqual(calls.pop(), ['POST', '/controlled-api/backups/database', {
            db_type: engine, db_name: 'demo_source', user: 'demo_reader', password: 'dummy-source', host: 'source.invalid', port,
        }]);
        const snapshot = rows.at(-1);
        const open = page.getByRole('button', { name: 'Restore ' + snapshot.name, exact: true });
        await open.waitFor();
        await page.reload();
        await open.click();
        assert.equal(await page.locator('#restore-db-type').innerText(), label);
        for (const [key, value] of Object.entries({ name: 'demo_source', host: 'source.invalid', port: String(port), user: '', password: '' })) {
            assert.equal(await page.locator('#restore-db-' + key).inputValue(), value);
        }

        await page.locator('#restore-db-name').fill('demo_scratch');
        await page.locator('#restore-db-host').fill('scratch.invalid');
        await page.locator('#restore-db-port').fill('65536');
        await restore.click();
        assert.equal(await warning.count(), 0);
        await page.locator('#restore-db-port').fill(String(port + 1));
        await page.locator('#restore-db-user').fill('demo_writer');
        await page.locator('#restore-db-password').fill('dummy-target');
        await restore.click();
        await warning.getByText(`${engine} · scratch.invalid:${port + 1} / demo_scratch`, { exact: false }).waitFor();
        assert.doesNotMatch(await warning.innerText(), /dummy-|source\.invalid/);
        await warning.getByRole('button', { name: 'Cancel' }).click();
        assert.deepEqual(calls, []);
        await restore.click();
        await warning.getByRole('button', { name: 'Confirm' }).click();
        await page.locator('#restore-database-target').waitFor({ state: 'hidden' });
        assert.deepEqual(calls.splice(0), [['POST', '/controlled-api/backups/restore/database', {
            backup_path: snapshot.path, db_type: engine, db_name: 'demo_scratch', host: 'scratch.invalid',
            port: port + 1, user: 'demo_writer', password: 'dummy-target', container: null,
        }]]);
        console.log(`PASS ${label} create, reload, explicit destination, cancel and confirmed restore request`);
    }

    await page.getByRole('button', { name: 'Restore ' + legacy.name }).click();
    assert.equal(await restore.isDisabled(), true);
    assert.equal(await page.locator('#restore-db-type').innerText(), '');
    for (const key of ['name', 'host', 'port', 'user', 'password']) {
        assert.equal(await page.locator('#restore-db-' + key).inputValue(), '');
    }
    await choose('#restore-db-type', 'PostgreSQL');
    await page.locator('#restore-db-name').fill('manual_scratch');
    assert.equal(await restore.isDisabled(), true);
    await page.locator('#restore-db-host').fill('scratch.invalid');
    await restore.click();
    await warning.getByText('postgresql · scratch.invalid:5432 / manual_scratch', { exact: false }).waitFor();
    await warning.getByRole('button', { name: 'Confirm' }).click();
    await page.locator('#restore-database-target').waitFor({ state: 'hidden' });
    assert.deepEqual(calls, [['POST', '/controlled-api/backups/restore/database', {
        backup_path: legacy.path, db_type: 'postgresql', db_name: 'manual_scratch', host: 'scratch.invalid',
        port: null, user: null, password: null, container: null,
    }]]);
    console.log('PASS legacy backup requires an explicit target and ignores misleading filenames');

    // A dump taken inside a Docker container goes back into that container,
    // never to host:port, where a same-named host database could be overwritten.
    calls.splice(0);
    rows.push({ ...legacy, name: 'container-1.sql.gz', path: '/fixture/container-1.sql.gz', metadata_missing: false,
        database_type: 'postgresql', database_name: 'shop', database_host: 'localhost', database_container: 'shop-db-1' });
    await page.reload();
    await page.getByRole('button', { name: 'Restore container-1.sql.gz', exact: true }).click();
    assert.equal(await page.locator('#restore-db-container').inputValue(), 'shop-db-1');
    assert.equal(await page.locator('#restore-db-host').count(), 0);
    assert.equal(await page.locator('#restore-db-port').count(), 0);
    await restore.click();
    await warning.getByText('postgresql · container shop-db-1 / shop', { exact: false }).waitFor();
    await warning.getByRole('button', { name: 'Confirm' }).click();
    await page.locator('#restore-database-target').waitFor({ state: 'hidden' });
    assert.deepEqual(calls, [['POST', '/controlled-api/backups/restore/database', {
        backup_path: '/fixture/container-1.sql.gz', db_type: 'postgresql', db_name: 'shop', host: 'localhost',
        port: null, user: null, password: null, container: 'shop-db-1',
    }]]);
    console.log('PASS container backup restores into its container, shown in the form and the confirmation');
}

let browser;
try {
    await server.listen();
    browser = await chromium.launch({ ...(executablePath ? { executablePath } : {}), headless: true });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => { errors.push(error.message); console.error(error.message); });
    await page.goto(`http://127.0.0.1:${server.httpServer.address().port}/backups-check`);
    await page.getByLabel('Schedule name', { exact: false }).fill('Daily 2');
    await page.getByLabel('Service name', { exact: false }).fill('my-app');
    assert.equal(await page.locator('.form-field__hint').textContent(), 'America/New_York');
    await page.evaluate(() => {
        const form = document.querySelector('[data-walkthrough="backup-schedule-form"]');
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
        form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });
    await page.waitForFunction(() => window.calls.filter(([type]) => type === 'create').length === 1);
    assert.equal(await page.locator('[data-walkthrough="backup-schedule-submit"]').isDisabled(), true);
    await page.evaluate(() => window.failCreate());
    await page.getByText('Already exists', { exact: true }).waitFor();
    assert.equal(await page.getByLabel('Schedule name', { exact: false }).inputValue(), 'Daily 2');
    await page.getByLabel('Schedule name', { exact: false }).fill('Unique schedule');
    await page.locator('[data-walkthrough="backup-schedule-submit"]').click();
    await page.waitForFunction(() => window.calls.filter(([type]) => type === 'create').length === 2);
    await page.evaluate(() => window.finishCreate());
    await page.locator('[data-walkthrough="backup-schedule-form"]').waitFor({ state: 'hidden' });
    await page.waitForFunction(() => document.querySelector('#rows').textContent.includes('Unique schedule'));
    console.log('PASS duplicate-submit guard, inline server errors, preserved input, retry and creation cache invalidation');

    await page.getByText('Local backup saved. The remote copy could not be confirmed.').waitFor();
    await page.getByText('Never run', { exact: true }).waitFor();
    await page.getByRole('button', { name: 'Run drill now' }).click();
    await page.getByText('Passed', { exact: true }).waitFor();
    assert.deepEqual(await page.evaluate(() => window.calls.filter(([type]) => type === 'drill')),
        [['drill', '/apps/17/backups/drill', 'POST']]);
    console.log('PASS offsite warning, app drill control, request and proof badge');

    await page.locator('#toggle').click();
    await page.waitForFunction(() => JSON.parse(document.querySelector('#rows').textContent)[0].enabled === false);
    await page.locator('#remove').click();
    await page.waitForFunction(() => JSON.parse(document.querySelector('#rows').textContent).length === 1);
    assert.equal(await page.evaluate(() => window.messages.filter(([type]) => type === 'success').length), 2);
    await page.evaluate(() => { window.holdRead = true; window.changeWorkspace(); });
    await page.waitForFunction(() => Boolean(window.finishRead));
    assert.deepEqual(JSON.parse(await page.locator('#rows').textContent()), []);
    await page.evaluate(() => window.finishRead());
    await page.waitForFunction(() => document.querySelector('#rows').textContent.includes('Other workspace'));
    assert.deepEqual(errors, []);
    console.log('PASS toggle/delete query invalidation and workspace isolation while a new workspace request is pending');
    await checkDatabaseArchive(page);
    assert.deepEqual(errors, []);
} finally {
    await browser?.close();
    await server.close();
}

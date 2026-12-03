import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import {webcrypto} from 'node:crypto';
const source = fs.readFileSync(new URL('../assets/guest-demo.js', import.meta.url),'utf8');
const api = 'https://jzk7fbck01.execute-api.us-east-1.amazonaws.com';
const token = 'a'.repeat(64), job = 'b'.repeat(32);
const root = 'https://sample.s3.us-east-1.amazonaws.com/reports/free/owner/'+job+'/';
const report = {job_id:job,schema_version:'strokesense-free-report-v1',report_html:'<p>Saved report</p>'};
const mp4 = new Blob([new Uint8Array([0,0,0,24,102,116,121,112,105,115,111,109])],{type:'video/mp4'});
function setup(durable = new Map(), initial = null, {offline=false, withCache=true}={}) {
  const ids = new Map(), calls = [], session = new Map(), blobs = new Map(), pending = [];
  let record = initial, count=0, invalid=false;
  const element = () => ({hidden:true, textContent:'', listeners:{}, currentTime:0, paused:true,
    addEventListener(name,fn){this.listeners[name]=fn}, removeAttribute(k){delete this[k]}, pause(){}, load(){}, play(){return Promise.resolve()}});
  const document = {getElementById(id){if(!ids.has(id))ids.set(id,element());return ids.get(id)}, dispatchEvent(){}};
  const store = map => ({getItem:k=>map.get(k)||null,setItem:(k,v)=>map.set(k,v),removeItem:k=>map.delete(k)});
  const cache={read:async()=>record, save:async(t,r)=>{record={token:t,report:r,video:null}},
    saveVideo:async(t,j,v)=>{if(record?.token!==t||record.report.job_id!==j)return false;record.video=v;return true},
    remove:async()=>{record=null}, downloadVideo:async()=>mp4};
  const window={STROKESENSE_AWS_CONFIG:{apiBaseUrl:api,cpuAnalysisEnabled:true},crypto:webcrypto,
    addEventListener(){},localStorage:store(durable),sessionStorage:store(session),...(withCache?{StrokeSenseGuestCache:cache}:{})};
  class LocalURL extends URL {static createObjectURL(blob){const url='blob:test-'+(++count);blobs.set(url,blob);return url}static revokeObjectURL(url){blobs.delete(url)}}
  const fetch=async(url,options)=>{
    calls.push({url,options});if(offline)throw Error('Offline');
    const data=url===root+'report.json?signature=1'?{...report}
      :{sample:'rowing-20s-v1',mode:'per-visitor-v1',status:options.method==='POST'||durable.get('strokesense.guest-demo.completed.v1')?'succeeded':'ready',job_id:job,
        report_url:root+'report.json?signature=1',video_url:(invalid?root+'../other/':root)+'annotated.mp4?link='+calls.length};
    return {ok:true,headers:{get:()=>null},json:async()=>data};
  };
  vm.runInNewContext(source,{window,document,fetch,URL:LocalURL,Blob,AbortController,Event,setTimeout,clearTimeout});
  return {ids,calls,blobs,window,durable,cache,getRecord:()=>record,setInvalid:()=>{invalid=true}};
}
test('saved report and MP4 reopen offline across browser sessions and delete without AWS calls',async()=>{
  const durable=new Map([['strokesense.guest-demo.completed.v1',token]]);
  const app=setup(durable,{token,report:{...report},video:mp4},{offline:true});
  await app.window.StrokeSenseGuestDemo.restore();
  assert.equal(app.calls.length,0);
  assert.equal(app.ids.get('guest-demo-frame').srcdoc,report.report_html);
  assert.equal(app.blobs.get(app.ids.get('guest-demo-video').src),mp4);
  assert.equal(app.ids.get('run-free-demo').textContent,'Run a new demo');
  assert.equal(app.ids.get('guest-demo-delete').hidden,false);
  await app.ids.get('guest-demo-delete').listeners.click();
  assert.equal(app.getRecord(),null);
  assert.equal(app.durable.has('strokesense.guest-demo.completed.v1'),false);
  assert.equal(app.ids.get('guest-demo-output').hidden,true);
  assert.equal(app.blobs.size,0);
  await app.window.StrokeSenseGuestDemo.restore();
  assert.equal(app.calls.length,0);
});
test('guest playback error renews the same completed job without replacing the report or submitting',async()=>{
  const durable=new Map([['strokesense.guest-demo.completed.v1',token]]);
  const app=setup(durable,null,{withCache:false});
  await app.window.StrokeSenseGuestDemo.restore();
  const video=app.ids.get('guest-demo-video'), old=video.src, link=app.ids.get('guest-demo-download').href;
  video.currentTime=8;
  await video.listeners.error();
  assert.notEqual(video.src,old);
  video.currentTime=0; video.listeners.loadedmetadata();
  assert.equal(video.currentTime,8);
  assert.equal(app.ids.get('guest-demo-download').href,link);
  assert.equal(app.ids.get('guest-demo-frame').srcdoc,report.report_html);
  const n=app.calls.length;
  await video.listeners.error();
  assert.equal(app.calls.length,n);
  app.setInvalid();
  await app.ids.get('guest-demo-video-refresh').listeners.click();
  assert.match(app.ids.get('guest-demo-video-note').textContent,/No verified annotated video/);
  assert.ok(app.calls.every(c=>c.options.method!=='POST'));
  assert.ok(app.calls.filter(c=>c.url==='/guest-sample/').every(c=>c.options.headers['X-StrokeSense-Demo-Token']===token));
});
test('new public demo saves report and annotated video without persisting signed URLs',async()=>{
  const app=setup();
  await app.window.StrokeSenseGuestDemo.start();
  await new Promise(resolve=>setImmediate(resolve));
  const saved=app.getRecord();
  assert.equal(saved.report.job_id,job);
  assert.equal(saved.video,mp4);
  assert.equal(saved.token,app.durable.get('strokesense.guest-demo.completed.v1'));
  assert.equal(app.calls.filter(c=>c.options.method==='POST').length,1);
  assert.ok(!JSON.stringify(saved.report).includes('signature='));
  const reopened=setup(app.durable,saved,{offline:true});
  await reopened.window.StrokeSenseGuestDemo.restore();
  assert.equal(reopened.calls.length,0);
  assert.equal(reopened.ids.get('guest-demo-frame').srcdoc,report.report_html);
});

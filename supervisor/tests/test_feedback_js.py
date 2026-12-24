"""Run the shipped feedback controls against small DOM stubs, as the other web JS tests do."""
import subprocess
import unittest
from pathlib import Path

from supervisor.tests.node_helpers import NODE, NODE_TIMEOUT_S, requires_node

JS = (Path(__file__).resolve().parents[1] / "web_static" / "web.js").read_text()


@requires_node
class FeedbackJsTest(unittest.TestCase):
    def test_down_sheet_cancel_keep_and_delegation_after_refresh(self):
        """Issue #486: one tap rates and sends fixed delivery feedback from either sheet."""
        source = JS[JS.index('  // Feedback stays in the supervisor.'):JS.index("  // A message's actions as a menu")]
        script = r'''
const assert = require('node:assert/strict');
const listeners = {}, requests = [], dialogs = [];
let refreshes = 0, focused = 0, modal = null, finish, fail = false;
const feed = {_tick:()=>refreshes++};
const csrf = ()=>'token', pairAgain = ()=>false, textOf = t=>t, toast = ()=>{}, syncSheets = ()=>{};
const document = {
  addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
  querySelector(sel) {return sel === '.feed[data-poll]' ? feed : modal;},
  body:{appendChild(d){modal=d;dialogs.push(d);}},
  createElement(tag) {
    assert.equal(tag, 'dialog');
    const handlers = {}, save = {}, reason = {value:'',focus(){focused++;}}, cancel = {}, delivery = {};
    const form = {addEventListener(t,fn){handlers[t]=fn;},querySelector(){return save;}};
    cancel.addEventListener = (t,fn)=>{handlers.cancel=fn;};
    delivery.addEventListener = (t,fn)=>{handlers.delivery=fn;};
    return {handlers, reason, save, setAttribute(){},
      querySelector(sel){return sel==='form'?form:sel==='textarea'?reason:sel==='[data-feedback-delivery]'?delivery:cancel;},
      addEventListener(t,fn){handlers[t]=fn;},showModal(){},
      close(){handlers.close();},remove(){modal=null;}};
  }
};
const fetch = async (url, opts) => {
  requests.push({url,opts});
  await new Promise(resolve=>{finish=resolve;});
  return {headers:{get:()=> 'f-new'},ok:!fail,status:fail?409:200,text:async()=>fail?'bad target':'Feedback kept.'};
};
function controls(pressed='false') {
  const group = {dataset:{feedbackName:'wisp',feedbackTarget:JSON.stringify({kind:'chat',cid:'web-abc',k:1}),
    feedbackId:'f-1',feedbackReason:'earlier reason'},querySelectorAll(){return [up,down];}};
  const button = thumb=>({dataset:{thumb},getAttribute(){return pressed;},closest(){return group;},
    isConnected:true,focus(){focused++;}});
  const up=button('up'),down=button('down');
  return {group,up,down};
}
const click = b=>listeners.click.forEach(fn=>fn({target:{closest:()=>b}}));
const settle = async()=>{finish();await new Promise(resolve=>setImmediate(resolve));};
eval(process.argv[1]);
(async()=>{
  assert.equal(listeners.click.length,1,'one delegated binding on the stable document');
  let {down} = controls();
  click(down);
  assert.match(modal.innerHTML,/What was wrong\? \(optional\)/);
  assert.match(modal.innerHTML,/Just keep it/);
  assert.match(modal.innerHTML,/Cancel/);
  assert.match(modal.innerHTML,/Send to wisp/);
  assert.equal(modal.reason.value,'earlier reason');
  assert.equal(requests.length,0,'opening the sheet stores nothing');
  modal.handlers.cancel();
  assert.equal(modal,null);
  assert.equal(requests.length,0,'Cancel stores nothing');
  click(down);
  modal.reason.value='wrong answer';
  const dialog=modal;
  const sending=dialog.handlers.submit({preventDefault(){},submitter:{value:"keep"}});
  await dialog.handlers.submit({preventDefault(){},submitter:{value:"keep"}});
  assert.equal(requests.length,1,'double submit produces one post');
  assert.equal(dialog.save.disabled,true);
  assert.equal(requests[0].url,'/feedback/wisp');
  assert.equal(requests[0].opts.headers['X-CSRF-Token'],'token');
  assert.equal(requests[0].opts.body.get('thumb'),'down');
  assert.equal(requests[0].opts.body.get('reason'),'wrong answer');
  assert.equal(requests[0].opts.body.get('cid'),'web-abc');
  assert.equal(requests[0].opts.body.get('k'),'1');
  await settle();await sending;
  assert.equal(modal,null);
  assert.equal(refreshes,1);
  // New nodes from a keyed feed refresh use the same listener.
  let {up} = controls();
  click(up);
  click(controls().up); // a refresh during the request must not duplicate it
  assert.equal(requests.length,2);
  assert.equal(requests[1].opts.body.get('op'),'rate');
  assert.equal(requests[1].opts.body.get('thumb'),'up');
  await settle();
  click(controls('true').down);
  assert.equal(modal,null,'tapping a lit down clears without a sheet');
  assert.equal(requests[2].opts.body.get('op'),'clear');
  assert.equal(requests[2].opts.body.get('id'),'f-1');
  await settle();
  fail=true;
  click(controls().down);
  const refused=modal;
  const saving=refused.handlers.submit({preventDefault(){},submitter:{value:"keep"}});
  await settle();await saving;
  assert.equal(modal,refused,'a refused rating keeps the reason editable');
  assert.equal(refused.save.disabled,false);
  refused.handlers.cancel();
  fail=false;
  const lit = controls();
  lit.group.dataset.feedbackThumb='up';
  const sendLink={dataset:{feedbackSend:''},closest:()=>lit.group,isConnected:true,focus(){}};
  click(sendLink);
  assert.match(modal.innerHTML,/What was good\? \(optional\)/);
  assert.doesNotMatch(modal.innerHTML,/Notification not needed/);
  assert.match(modal.innerHTML,/Send to wisp/);
  assert.doesNotMatch(modal.innerHTML,/Just keep it/);
  assert.equal(modal.reason.value,'earlier reason');
  let count=requests.length;
  let sendingUp=modal.handlers.submit({preventDefault(){},submitter:{value:'send'}});
  assert.equal(requests.length,count+1);
  assert.equal(requests[count].opts.body.get('op'),'send');
  assert.equal(requests[count].opts.body.get('id'),'f-1');
  await settle();await sendingUp;
  click(controls().down);
  count=requests.length;
  const sendingDown=modal.handlers.submit({preventDefault(){},submitter:{value:'send'}});
  assert.equal(requests[count].opts.body.get('op'),'rate');
  await settle();
  assert.equal(requests[count+1].opts.body.get('op'),'send');
  assert.equal(requests[count+1].opts.body.get('id'),'f-new');
  await settle();await sendingDown;
  assert.equal(modal,null);
  for (const kind of ['chat', 'message']) {
    const {group,down} = controls(kind === 'chat' ? 'true' : 'false');
    if (kind === 'chat') {
      group.dataset.feedbackThumb='down';
      click({dataset:{feedbackSend:''},closest:()=>group,focus(){}});
    } else {
      group.dataset.feedbackTarget=JSON.stringify({kind,file:'note.md'});
      click(down);
    }
    assert.match(modal.innerHTML,/Notification not needed/);
    modal.reason.value='ignored';
    count=requests.length;
    const sendingDelivery=modal.handlers.delivery();
    assert.equal(requests[count].opts.body.get('op'),'rate');
    assert.equal(requests[count].opts.body.get('reason'),'Notification not needed');
    assert.equal(requests[count].opts.body.get('about'),'delivery');
    await settle();
    assert.equal(requests[count+1].opts.body.get('op'),'send');
    assert.equal(requests[count+1].opts.body.get('id'),'f-new');
    assert.equal(requests[count+1].opts.body.get('reason'),'Notification not needed');
    await settle();await sendingDelivery;
    assert.equal(modal,null);
  }
  const cycle = controls();
  cycle.group.dataset.feedbackTarget=JSON.stringify({kind:'cycle',ts:'2026-12-24T12:00:00'});
  click(cycle.down);
  assert.doesNotMatch(modal.innerHTML,/Notification not needed/);
  modal.handlers.cancel();
  assert.equal(listeners.click.length,1);
})().then(()=>console.log('ok')).catch(e=>{console.error(e);process.exitCode=1;});
'''
        result = subprocess.run([NODE, "-e", script, source], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_message_action_menu_dispatches_both_thumbs(self):
        from supervisor.tests.test_web_review_js import function
        script = r'''
const assert = require('node:assert/strict');
let clicks = [], buttons = [];
const act = (dataset,pressed='false')=>({dataset,innerHTML:'icon',
  getAttribute:()=>pressed,click:()=>clicks.push(dataset)});
const acts = [act({copy:''}),act({thumb:'up'}),act({thumb:'down'},'true'),act({feedbackSend:''})];
const turn={querySelectorAll:selector=>{
  assert.match(selector,/\.who \[data-thumb\]/,'sent-card controls must enter the menu');return acts;
},classList:{add(){}}};
const menu={style:{},offsetWidth:100,offsetHeight:100,appendChild:b=>buttons.push(b)};
const document={createElement:()=>({setAttribute(){},append(t){this.label=t;},
  addEventListener(t,fn){this.click=fn;}}),createTextNode:t=>t};
const msgMenuBox=()=>menu,closeMsgMenu=()=>{},touchOnly=()=>false;
const window={innerWidth:800,innerHeight:600};
eval(process.argv[1]);
assert.equal(openMsgMenu(turn,10,10,false),true);
assert.deepEqual(buttons.map(b=>b.label),['Copy','Thumbs up','Clear thumbs down','Send feedback…']);
buttons[1].click();buttons[2].click();
assert.deepEqual(clicks,[{thumb:'up'},{thumb:'down'}]);
console.log('ok');
'''
        result = subprocess.run([NODE, "-e", script, function("openMsgMenu")], capture_output=True,
                                text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        self.assertEqual(result.stdout.strip(), "ok")

    def test_cycle_feedback_sends_one_quoted_note_and_keeps_refusals(self):
        start = JS.index('  document.addEventListener("submit", async (ev) => {')
        source = JS[start:JS.index("  // The thread this page is on", start)]
        script = r'''
const assert = require('node:assert/strict');
const requests = [], notices = [];
let submit, finish, fail = true, count = 0;
const document = {
  addEventListener(type, fn) { assert.equal(type, 'submit'); submit = fn; },
  dispatchEvent() {},
};
const box = {value: '  Check the source.  '}, mid = {value: ''}, button = {disabled: false, dataset: {}};
const background = {value: '', dataset: {always: '1'}};
const fields = {'textarea[name=text]': box, 'input[name=mid]': mid, 'input[name=background]': background};
const form = {
  dataset: {post: '/chat/example/send', cycleFeedback: 'About your cycle of 2026-12-10 09:00: A & B  \nCheck totals',
    multipart: '1', reset: '1'},
  closest: sel => sel === 'form[data-post]' ? form : null,
  querySelector: sel => fields[sel],
  querySelectorAll: () => [button],
  reset() { box.value = ''; mid.value = ''; background.value = ''; },
};
const dictation = null, csrf = () => 'token', pairAgain = () => false, textOf = text => text;
const filesRefused = () => '', pageCid = () => '', waitMsFor = () => 1000, chatSend = () => true;
const savePasted = () => {}, picked = () => {}, grow = () => {}, addDeckLooking = () => {};      // no deck beside it
const toast = (text, bad) => notices.push([text, bad]);
const crypto = {randomUUID: () => 'mid-' + ++count};
class FormData extends Map {
  constructor() { super([['text', box.value], ['mid', mid.value], ['background', background.value]]); }
}
async function fetch(url, opts) {
  requests.push({url, opts});
  await new Promise(resolve => { finish = resolve; });
  return {ok: !fail, status: fail ? 409 : 200, text: async () => fail ? 'Try again.' : 'For the next cycle.',
    headers: new Map()};
}
const send = () => submit({target: form, submitter: button, preventDefault() {}});
eval(process.argv[1]);
(async () => {
  const first = send();
  await send();
  assert.equal(requests.length, 1);
  assert.equal(button.disabled, true);
  assert.equal(requests[0].url, '/chat/example/send');
  assert.equal(requests[0].opts.headers['X-CSRF-Token'], 'token');
  assert.equal(requests[0].opts.body.get('text'),
    '> About your cycle of 2026-12-10 09:00: A & B\n> Check totals\n\nCheck the source.');
  assert.equal(requests[0].opts.body.get('background'), '1');
  assert.equal(requests[0].opts.body.get('mid'), 'mid-1');
  finish(); await first;
  assert.equal(box.value, '  Check the source.  ');
  assert.equal(button.disabled, false);
  assert.deepEqual(notices[0], ['Try again.', true]);
  const same = send();
  assert.equal(requests[1].opts.body.get('mid'), 'mid-1');
  finish(); await same;
  fail = false;
  box.value = 'Check the source twice.';        // the first answer may have been lost after it was saved
  const retry = send();
  assert.equal(requests[2].opts.body.get('mid'), 'mid-2');
  finish(); await retry;
  assert.equal(box.value, '');
  assert.deepEqual(notices[2], ['For the next cycle.', false]);
  box.value = 'Another note.';
  const next = send();
  assert.equal(requests[3].opts.body.get('mid'), 'mid-3');
  finish(); await next;
})().catch(err => { console.error(err); process.exitCode = 1; });
'''
        result = subprocess.run([NODE, "-e", script, source], capture_output=True, text=True, timeout=NODE_TIMEOUT_S)
        self.assertEqual(result.returncode, 0, result.stderr)

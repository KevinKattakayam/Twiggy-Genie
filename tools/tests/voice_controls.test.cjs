'use strict';
const {test} = require('node:test');
const assert = require('node:assert/strict');
const createVoice = require('../../frontend/voice.js');

class Control {
  constructor() { this.disabled = false; this.value = ''; this.textContent = ''; this.handlers = {}; this.events = []; }
  addEventListener(name, fn) { (this.handlers[name] ||= []).push(fn); }
  fire(name) { for (const fn of this.handlers[name] || []) fn({type:name}); }
  dispatchEvent(event) { this.events.push(event.type); }
}
function setup(overrides = {}) {
  const elements = Object.fromEntries(['start', 'stop', 'play', 'stopPlayback', 'language', 'message', 'status', 'partial', 'composer', 'mode', 'panel', 'cancel'].map(name => [name, new Control()]));
  elements.language.value = 'hi-IN';
  elements.language.options = ['en-IN','hi-IN','auto'].map(value=>({value}));
  elements.mode.value = 'browser';
  elements.mode.options = ['browser','groq'].map(value=>({value}));
  const instances = [];
  class Recognition {
    constructor() { instances.push(this); }
    start() { this.started = true; }
    stop() { this.stopped = true; }
    abort() { this.aborted = true; }
  }
  class Utterance { constructor(text) { this.text = text; } }
  const synthesis = {spoken: [], cancels: 0, speak(item) { this.spoken.push(item); }, cancel() { this.cancels++; }};
  const controller = createVoice({elements, Recognition, Utterance, synthesis, lastReply: () => 'A response', ...overrides});
  return {elements, instances, synthesis, controller};
}
function result(text, final) { const entry = [{transcript: text}]; entry.isFinal = final; return entry; }

test('unsupported and insecure browsers retain text fallback', () => {
  const {elements} = setup({Recognition: null, synthesis: null, Utterance: null});
  assert.equal(elements.start.disabled, true);
  assert.equal(elements.play.disabled, true);
  assert.match(elements.status.textContent, /type your request/);
  const insecure = setup({secureContext: false});
  assert.equal(insecure.elements.start.disabled, true);
  assert.match(insecure.elements.status.textContent, /secure connection/);
});
test('speech remains editable and requires explicit message submission', () => {
  const {elements:e, instances} = setup();
  e.message.value = 'existing';
  e.start.fire('click');
  const recognition = instances[0];
  assert.equal(recognition.lang, 'hi-IN');
  assert.equal(recognition.interimResults, true);
  recognition.onresult({resultIndex:0, results:[result('two', false)]});
  assert.match(e.partial.textContent, /two/);
  assert.equal(e.message.value, 'existing');
  recognition.onresult({resultIndex:0, results:[result('two meals', true)]});
  e.message.value = 'edited';
  e.stop.fire('click');
  assert.equal(recognition.stopped, true);
  recognition.onend();
  assert.equal(e.message.value, 'edited two meals');
  assert.deepEqual(e.message.events, ['input']);
  assert.match(e.status.textContent, /Review and edit/);
});
test('submitting typed content cancels recognition and rejects late transcript', () => {
  const {elements:e, instances} = setup();
  e.message.value = 'typed by customer';
  e.start.fire('click');
  const recognition = instances[0];
  recognition.onresult({resultIndex:0, results:[result('unreviewed words', true)]});
  e.composer.fire('submit');
  assert.equal(recognition.aborted, true);
  recognition.onend();
  assert.equal(e.message.value, 'typed by customer');
  assert.deepEqual(e.message.events, []);
});
test('permission errors preserve finalized text and provide a fallback', () => {
  const {elements:e, instances} = setup();
  e.start.fire('click');
  instances[0].onresult({resultIndex:0, results:[result('review me', true)]});
  instances[0].onerror({error:'not-allowed'});
  assert.equal(e.message.value, 'review me');
  assert.match(e.status.textContent, /denied/);
  assert.equal(e.start.disabled, false);
});
test('playback is explicit, can stop and replay, and ignores stale callbacks', () => {
  const {elements:e, synthesis} = setup();
  assert.equal(synthesis.spoken.length, 0);
  e.play.fire('click');
  const first = synthesis.spoken[0];
  assert.equal(first.text, 'A response');
  assert.equal(first.lang, 'hi-IN');
  first.onstart();
  e.play.fire('click');
  const second = synthesis.spoken[1];
  second.onstart();
  first.onend();
  assert.equal(e.stopPlayback.disabled, false);
  e.stopPlayback.fire('click');
  second.onend();
  assert.match(e.status.textContent, /stopped/);
  assert.equal(e.stopPlayback.disabled, true);
});
test('playback stops recognition and preserves only finalized editable speech', () => {
  const {elements:e, instances, synthesis} = setup();
  e.message.value = 'typed'; e.start.fire('click');
  const recognition=instances[0];
  recognition.onresult({resultIndex:0,results:[result('finished',true),result('unfinished',false)]});
  e.play.fire('click');
  assert.equal(recognition.aborted,true);
  assert.equal(e.message.value,'typed finished');
  recognition.onresult({resultIndex:0,results:[result('late response audio',true)]});
  recognition.onend();
  assert.equal(e.message.value,'typed finished');
  assert.equal(synthesis.spoken.length,1);
  assert.deepEqual(e.message.events,['input']);
});
test('starting recognition interrupts playback and ignores stale playback events', t => {
  const {elements:e, instances, synthesis, controller} = setup();
  t.after(()=>controller.dispose());
  e.play.fire('click'); const utterance=synthesis.spoken[0]; utterance.onstart();
  e.start.fire('click');
  assert.equal(instances.length,1);
  assert.equal(e.stopPlayback.disabled,true);
  assert.equal(synthesis.cancels,2);
  instances[0].onstart(); utterance.onend();
  assert.match(e.status.textContent,/Listening/);
});

const tick = () => new Promise(resolve=>setImmediate(resolve));

function setupGroq(overrides={}) {
  const events=[];
  const audio=new Blob([new Uint8Array(80)], {type:'audio/wav'});
  const fixture=setup({
    capture:{supported:true, async start(signal) {
      events.push('recording');
      signal.addEventListener('abort',()=>events.push('released'),{once:true});
      return {async stop(){events.push('stopped');return audio;}};
    }},
    serverOptions:async()=>({server_transcription:true,provider:'groq',recording_binding:'a'.repeat(64)}),
    async transcribe(blob, language, signal) {
      assert.equal(blob, audio);
      assert.equal(signal.aborted, false);
      events.push(language);
      return {text:'दो wraps'};
    },
    ...overrides
  });
  fixture.elements.panel.open=true;
  fixture.elements.panel.fire('toggle');
  return {...fixture, events};
}

test('Groq mode records on click and sends audio only when the user requests transcription',async t => {
  const {elements:e, events, instances, controller}=setupGroq();
  t.after(()=>controller.dispose());
  await tick();
  assert.equal(e.mode.value,'groq');
  assert.equal(e.language.value,'auto');
  assert.match(e.start.textContent,/Groq/);
  assert.deepEqual(events,[]);
  e.start.fire('click');
  await tick();
  assert.deepEqual(events,['recording']);
  assert.match(e.status.textContent,/Recording/);
  assert.equal(e.message.value,'');
  e.stop.fire('click');
  await tick();
  assert.deepEqual(events,['recording','stopped','auto','released']);
  assert.equal(e.message.value,'दो wraps');
  assert.deepEqual(e.message.events,['input']);
  assert.deepEqual(instances,[]);
});

test('voice refuses an overlength append without dropping exclusions from the transcript',async t=>{
  const groq=setupGroq({transcribe:async()=>({text:'three Jain wraps, without peanuts'})});
  t.after(()=>groq.controller.dispose());
  await tick();
  const draft='x'.repeat(3980);
  groq.elements.message.value=draft;
  groq.elements.start.fire('click');
  await tick();
  groq.elements.stop.fire('click');
  await tick();
  assert.equal(groq.elements.message.value,draft);
  assert.deepEqual(groq.elements.message.events,[]);
  assert.match(groq.elements.status.textContent,/transcript will not fit/);

  const browser=setup();
  browser.elements.message.value=draft;
  browser.elements.start.fire('click');
  browser.instances[0].onresult({resultIndex:0,results:[result('three Jain wraps, without peanuts',true)]});
  browser.instances[0].onend();
  assert.equal(browser.elements.message.value,draft);
  assert.deepEqual(browser.elements.message.events,[]);
  assert.match(browser.elements.status.textContent,/transcript will not fit/);
});

test('multiline transcription preserves word boundaries in the chat composer',async t=>{
  const {elements:e,controller}=setupGroq({transcribe:async()=>({text:'तीन wraps\r\nwithout peanuts'})});
  t.after(()=>controller.dispose());
  await tick();
  e.start.fire('click');
  await tick();
  e.stop.fire('click');
  await tick();
  assert.equal(e.message.value,'तीन wraps without peanuts');
  assert.deepEqual(e.message.events,['input']);
});

test('canceling permission or processing ignores late audio and leaves typed text editable',async t => {
  let settlePermission, settleTranscript;
  const signalList=[];
  const {elements:e, controller}=setupGroq({
    capture:{supported:true, start(signal){
      signalList.push(signal);
      return new Promise(resolve=>{ settlePermission=resolve; });
    }},
    transcribe:(_, language, signal)=>{
      assert.equal(language,'hi');
      signalList.push(signal);
      return new Promise(resolve=>{ settleTranscript=resolve; });
    },
  });
  t.after(()=>controller.dispose());
  await tick();
  e.start.fire('click');
  e.cancel.fire('click');
  assert.equal(signalList[0].aborted,true);
  const handle={async stop(){return new Blob([new Uint8Array(80)]);}};
  settlePermission(handle);
  await tick();
  assert.equal(e.stop.disabled,true);
  e.language.value='hi-IN';
  e.start.fire('click');
  settlePermission(handle);
  await tick();
  e.stop.fire('click');
  await tick();
  assert.match(e.status.textContent,/Processing/);
  e.message.value='My typed message';
  e.composer.fire('submit');
  assert.equal(signalList[2].aborted,true);
  settleTranscript({text:'Old recording'});
  await tick();
  assert.equal(e.message.value,'My typed message');
});

test('rate-limited Groq does not send to browser recognition and the customer can switch explicitly',async t=>{
  const {elements:e, instances, controller}=setupGroq({
    transcribe:async()=>{throw Object.assign(new Error('Unavailable'),{status:429,retryAfter:17});}
  });
  t.after(()=>controller.dispose());
  await tick();
  e.start.fire('click');
  await tick();
  e.stop.fire('click');
  await tick();
  assert.match(e.status.textContent,/17 seconds/);
  assert.equal(e.message.value,'');
  assert.equal(instances.length,0);
  e.mode.value='browser';
  e.mode.fire('change');
  e.start.fire('click');
  assert.equal(instances.length,1);
});

test('playback prefers a matching Hindi voice when the reply uses Devanagari', () => {
  const {elements:e, synthesis}=setup({lastReply:()=> 'आपका खाना तैयार है'});
  synthesis.getVoices=()=>[{lang:'en-US'},{lang:'hi-IN'}];
  e.language.value='en-IN';
  e.play.fire('click');
  assert.equal(synthesis.spoken[0].lang,'hi-IN');
  assert.equal(synthesis.spoken[0].voice.lang,'hi-IN');
});

test('voice worklet resamples microphone audio to the authenticated upload format', () => {
  const vm=require('node:vm');
  const fs=require('node:fs');
  const worklet=fs.readFileSync(require.resolve('../../frontend/voice-capture-worklet.js'),'utf8');
  for(const sourceRate of [44100,48000]){
    let processor;
    const blocks=[];
    vm.runInNewContext(worklet,{
      sampleRate:sourceRate,
      AudioWorkletProcessor:class {constructor(){this.port={postMessage:message=>blocks.push(message)};}},
      registerProcessor(name, implementation){
        assert.equal(name,'twiggy-voice-capture');
        processor=new implementation();
      }
    });
    const input=new Float32Array(sourceRate).fill(0.5);
    for(let index=0;index<input.length;index+=128) processor.process([[input.subarray(index,index+128)]]);
    processor.port.onmessage();
    assert.ok(blocks.at(-1).final);
    assert.equal(blocks.reduce((sum, block)=>sum+block.samples.length,0),16000);
    assert.equal(blocks[0].samples[0],16384);
  }
});

test('recording captures a bounded WAV and releases the microphone when stopped',async () => {
  const voiceCapture=require('../../frontend/voice-capture.js');
  let stopped=false, closed=false;
  const microphone={getTracks:()=>[{stop(){stopped=true;}}]};
  const capture=voiceCapture({
    navigator:{mediaDevices:{async getUserMedia(){return microphone;}}},
    AudioContext:class{
      constructor(){this.audioWorklet={async addModule(path){assert.equal(path,'/assets/voice-capture-worklet.js');}};}
      async resume(){}
      createMediaStreamSource(){return {connect(){},disconnect(){}};}
      async close(){closed=true;}
    },
    AudioWorkletNode:class{
      connect(){}
      disconnect(){}
      constructor(){this.port={postMessage:()=>this.port.onmessage({data:{samples:new Int16Array([4,-8]),final:true}})};}
    }
  });
  const recording=await capture.start(new AbortController().signal);
  const wav=await recording.stop();
  const header=new DataView(await wav.arrayBuffer());
  assert.equal(wav.type,'audio/wav');
  assert.equal(wav.size,48);
  assert.equal(header.getUint32(0),0x52494646);
  assert.equal(header.getUint32(24,true),16000);
  assert.equal(header.getUint32(40,true),4);
  assert.equal(header.getInt16(46,true),-8);
  assert.equal(stopped,true);
  assert.equal(closed,true);
});

const test=require('node:test');
const assert=require('node:assert/strict');
const read=require('../../frontend/chat-stream.js');
const encoder=new TextEncoder();
function stream(...chunks){return new ReadableStream({start(c){for(const chunk of chunks)c.enqueue(encoder.encode(chunk));c.close();}})}
test('handles split frames and multibyte text with explicit completion',async()=>{
 const bytes=encoder.encode('event: text\r\ndata: {"text":"नमस्ते"}\r\n\r\nevent: done\ndata: {}\n\n');
 const pieces=new ReadableStream({start(c){for(let i=0;i<bytes.length;i+=2)c.enqueue(bytes.slice(i,i+2));c.close();}});
 const seen=[];const result=await read(pieces,(name,data)=>seen.push([name,data]));
 assert.deepEqual(seen,[['text',{text:'नमस्ते'}],['done',{}]]);assert.equal(result.applicationError,false);
});
test('truncation never reports completion',async()=>{
 await assert.rejects(read(stream('event: text\ndata: {"text":"partial"}\n\n'),()=>{}),/before completion/);
 await assert.rejects(read(stream('event: done\ndata: {}'),()=>{}),/before completion/);
});
test('application error is preserved even if done arrives',async()=>{
 const events=[];const result=await read(stream('event: error\ndata: {"message":"failed"}\n\nevent: done\ndata: {}\n\n'),(name)=>events.push(name));
 assert.equal(result.applicationError,true);assert.deepEqual(events,['error','done']);
});
test('comments can keep the connection open around real MCP activity and completion',async()=>{
 const events=[];
 await read(stream(': keep-alive\n\nevent: mcp_started\ndata: {"tool":"view_cart"}\n\n',
  ': keep-alive\r\n\r\nevent: mcp_completed\ndata: {"tool":"view_cart","status":"OK"}\n\n',
  'event: done\ndata: {}\n\n'),name=>events.push(name));
 assert.deepEqual(events,['mcp_started','mcp_completed','done']);
});
test('cancels the transport when a queued frame is malformed',async()=>{
 let cancelled=false;
 const body=new ReadableStream({
  start(controller){controller.enqueue(encoder.encode('data: invalid json\n\n'));},
  cancel(){cancelled=true;}
 });
 await assert.rejects(read(body,()=>{}),SyntaxError);
 assert.equal(cancelled,true);
});
test('rejects oversized incomplete frames and post-completion events',async()=>{
 await assert.rejects(read(stream('x'.repeat(1024*1024+1)),()=>{}),/size limit/);
 await assert.rejects(read(stream('data: '+JSON.stringify('x'.repeat(1024*1024))+'\n\n'),()=>{}),/size limit/);
 await assert.rejects(read(stream('event: done\ndata: {}\n\nevent: text\ndata: {}\n\n'),()=>{}),/after completion/);
});

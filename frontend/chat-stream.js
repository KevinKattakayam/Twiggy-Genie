/* Bounded SSE reader for Genie chat. A closed connection is not completion:
   only the application's explicit done event establishes a finished stream. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.readTwiggyChatStream = factory;
})(typeof globalThis === 'object' ? globalThis : this, async function readTwiggyChatStream(stream, onEvent) {
  'use strict';
  if (!stream || typeof stream.getReader !== 'function') throw Error('Chat response has no stream');
  const reader=stream.getReader(), decoder=new TextDecoder('utf-8',{fatal:true});
  let buffer='', completed=false, applicationError=false;
  const MAX_BUFFER=1024*1024;
  async function frame(block) {
    if (block.length>MAX_BUFFER) throw Error('Chat event exceeds the safe size limit');
    let name='message'; const lines=[];
    for (const line of block.split('\n')) {
      if (!line || line[0]===':') continue;
      const split=line.indexOf(':'), key=split<0?line:line.slice(0,split);
      let value=split<0?'':line.slice(split+1); if(value.startsWith(' '))value=value.slice(1);
      if(key==='event')name=value; else if(key==='data')lines.push(value);
    }
    if (!lines.length) return;
    if (completed) throw Error('Unexpected event after completion');
    const payload=JSON.parse(lines.join('\n'));
    if (name==='error') applicationError=true;
    if (name==='done') completed=true;
    await onEvent(name,payload);
  }
  try {
    while (true) {
      const part=await reader.read();
      if (part.done) { buffer+=decoder.decode(); break; }
      buffer+=decoder.decode(part.value,{stream:true});
      // CRLF may be split across chunks. Normalize only complete pairs.
      buffer=buffer.replace(/\r\n/g,'\n');
      let at;
      while ((at=buffer.indexOf('\n\n'))>=0) {
        const block=buffer.slice(0,at);buffer=buffer.slice(at+2);await frame(block);
      }
      if(buffer.length>MAX_BUFFER)throw Error('Chat event exceeds the safe size limit');
    }
    buffer=buffer.replace(/\r\n/g,'\n');
    // An unterminated last frame may be partial. Do not interpret it as done.
    if (!completed) throw Error('Chat stream ended before completion');
    if (buffer.trim()) throw Error('Unexpected incomplete chat event');
    return {applicationError};
  } catch(error) {
    // Stop consuming after framing, decoding or presentation failure.
    // The caller still refreshes the authoritative cart independently.
    await reader.cancel().catch(()=>{});
    throw error;
  } finally { reader.releaseLock(); }
});

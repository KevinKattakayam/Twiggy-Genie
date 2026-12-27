/* A stop request blocks later admitted steps when possible; it cannot undo an
   in-flight tool. Losing the stream alone is never proof of cancellation. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory;
  else root.createTwiggyChatCancellation = factory;
})(typeof globalThis === 'object' ? globalThis : this, function createTwiggyChatCancellation(stopServer, stopPresentation) {
  'use strict';
  let id=null, requested=null, closed=false;
  return {
    register(data) {
      if (!closed && data && data.cancellation_available === true && typeof data.workflow_id === 'string'
          && /^[A-Za-z0-9_-]{16,100}$/.test(data.workflow_id)) id=data.workflow_id;
    },
    close() { closed=true; },
    stop() {
      if (requested) return requested;
      if (closed) return Promise.resolve('ALREADY_FINISHED');
      requested=(async()=>{
        let status='PRESENTATION_ONLY';
        try {
          if(id) {
            const result=await stopServer(id);
            status=result && result.status==='CANCELLATION_REQUESTED' ? 'REQUESTED' :
                   result && result.status==='ALREADY_ENDED' ? 'ALREADY_FINISHED' : 'UNCONFIRMED';
          }
        } catch (_) { status='UNCONFIRMED'; }
        finally { stopPresentation(); }
        return status;
      })();
      return requested;
    }
  };
});

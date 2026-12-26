// Classify only the application's explicitly marked startup session probe.
// Request IDs bind responses to their initiating request, not the current UI.
export class BrowserRequestMonitor {
  constructor(origin, results) { this.origin=origin; this.results=results; this.requests=new Map(); this.probeAllowed=false; }
  beginNavigation() { this.probeAllowed=true; }
  finishStartup() { this.probeAllowed=false; }
  request(id, request) {
    const u=new URL(request.url);
    if (u.origin!==this.origin || !u.pathname.startsWith('/api/')) return;
    const headers=Object.fromEntries(Object.entries(request.headers || {}).map(([k,v])=>[k.toLowerCase(),v]));
    const probe=this.probeAllowed && request.method==='GET' && u.pathname==='/api/genie/state' && headers['x-twiggy-session-probe']==='1';
    if(probe)this.probeAllowed=false;
    this.requests.set(id,{path:u.pathname,probe});
  }
  response(id, response) {
    const entry=this.requests.get(id);
    if(!entry || response.status<400)return;
    if(entry.probe && response.status===401) this.results.expected_auth_responses.push({path:entry.path,status:401,reason:'startup_session_probe_without_cookie'});
    else this.results.failed_requests.push({path:entry.path,status:response.status});
  }
  failed(id,canceled) {const entry=this.requests.get(id);if(entry && !canceled)this.results.failed_requests.push({path:entry.path,status:'network_failure'});this.requests.delete(id)}
  finished(id) {this.requests.delete(id)}
}

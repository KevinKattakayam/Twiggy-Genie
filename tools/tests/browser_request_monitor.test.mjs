import test from 'node:test';
import assert from 'node:assert/strict';
import {BrowserRequestMonitor} from '../browser_request_monitor.mjs';
const url='http://127.0.0.1:18884/api/genie/state';
const req=(headers={},method='GET',target=url)=>({url:target,method,headers});
function fixture(){const results={failed_requests:[],expected_auth_responses:[]};return {results,monitor:new BrowserRequestMonitor('http://127.0.0.1:18884',results)}}
test('only the explicitly marked fresh navigation probe may return 401',()=>{
 const {results,monitor:m}=fixture();m.beginNavigation();m.request('a',req({'X-Twiggy-Session-Probe':'1'}));m.response('a',{status:401});m.finished('a');m.finishStartup();
 assert.equal(results.expected_auth_responses.length,1);assert.deepEqual(results.failed_requests,[]);
 m.request('b',req());m.response('b',{status:401});assert.deepEqual(results.failed_requests,[{path:'/api/genie/state',status:401}]);
});
test('marked 401 after startup, unmarked startup and a second probe fail',()=>{
 const {results,monitor:m}=fixture();m.beginNavigation();m.request('unmarked',req());m.response('unmarked',{status:401});
 m.request('first',req({'X-Twiggy-Session-Probe':'1'}));m.response('first',{status:401});
 m.request('second',req({'X-Twiggy-Session-Probe':'1'}));m.response('second',{status:401});m.finishStartup();
 m.request('later',req({'X-Twiggy-Session-Probe':'1'}));m.response('later',{status:401});
 assert.equal(results.expected_auth_responses.length,1);assert.equal(results.failed_requests.length,3);
});
test('expired sessions, other endpoints, network failures and authenticated errors remain failures',()=>{
 const {results,monitor:m}=fixture();m.beginNavigation();m.request('expired',req({'X-Twiggy-Session-Probe':'1'}));m.response('expired',{status:410});m.finishStartup();
 m.request('cart',req({},'GET','http://127.0.0.1:18884/api/genie/cart'));m.response('cart',{status:401});
 m.request('net',req());m.failed('net',false);m.request('ok',req());m.response('ok',{status:200});m.finished('ok');
 assert.deepEqual(results.failed_requests.map(x=>x.status),[410,401,'network_failure']);assert.equal(results.expected_auth_responses.length,0);
});
test('successful restored session is not classified as a 401',()=>{
 const {results,monitor:m}=fixture();m.beginNavigation();m.request('restored',req({'x-twiggy-session-probe':'1'}));m.response('restored',{status:200});m.finished('restored');m.finishStartup();
 assert.deepEqual(results.failed_requests,[]);assert.deepEqual(results.expected_auth_responses,[]);
});

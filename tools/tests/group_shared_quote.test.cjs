const test=require('node:test');const assert=require('node:assert/strict');
const {build}=require('../../frontend/group-shared-quote.js');
test('builds an explicitly weighted non-mutating quote request',()=>{
 const request=build(4,'dish-a',2,[{member_id:'a',weight:2},{member_id:'b',weight:1},{member_id:'c',weight:0}]);
 assert.deepEqual(request,{expected_revision:4,dish_id:'dish-a',quantity:2,shares:[{member_id:'a',weight:2},{member_id:'b',weight:1}]});
});
test('rejects invalid participants, quantities and noninteger weights',()=>{
 for(const args of [[4,'dish',1,[{member_id:'a',weight:1}]], [4,'dish',21,[{member_id:'a',weight:1},{member_id:'b',weight:1}]], [4,'dish',1,[{member_id:'a',weight:1.1},{member_id:'b',weight:1}]], [4,'dish',1,[{member_id:'a',weight:1},{member_id:'a',weight:2}]]]) assert.throws(()=>build(...args));
});

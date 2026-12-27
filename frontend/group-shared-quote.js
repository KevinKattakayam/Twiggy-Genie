/* Builds a quote request only. Cost weights are not physical serving sizes. */
(function(root,factory){
  if(typeof module==='object' && module.exports) module.exports=factory();
  else root.twiggySharedQuote=factory();
})(typeof globalThis==='object'?globalThis:this,function(){
  'use strict';
  function build(revision,dishId,quantity,rows){
    if(!Number.isSafeInteger(revision)||revision<0 || typeof dishId!=='string'||!dishId.trim()||dishId.length>120 ||
       !Number.isSafeInteger(quantity)||quantity<1||quantity>20 || !Array.isArray(rows)) throw Error('Invalid quote');
    const shares=[],seen=new Set();
    for(const row of rows){
      if(typeof row.member_id!=='string'||!row.member_id||seen.has(row.member_id) ||
         !Number.isSafeInteger(row.weight)||row.weight<0||row.weight>10000)throw Error('Invalid cost weights');
      seen.add(row.member_id);if(row.weight>0)shares.push({member_id:row.member_id,weight:row.weight});
    }
    if(shares.length<2||shares.length>20)throw Error('Select at least two people');
    return {expected_revision:revision,dish_id:dishId,quantity,shares};
  }
  return {build};
});

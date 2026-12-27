function providerLabel(provider) {
  return { demo: 'DEMO MODE', openai: 'AI ASSISTANT', groq: 'AI ASSISTANT' }[provider] || 'NOT CONFIGURED';
}
(() => {
  const $ = id => document.getElementById(id);
  const product = window.twiggyProduct;
  let mealChoices = [];
  let currentMealIntent = null;
  let mealRender = 0;
  // Display labels come only from dishes already returned by the catalog path.
  const knownGroupDishes = new Map();
  const groupDishLabel = id => knownGroupDishes.get(id) || `Dish ${id}`;
  fetch('/api/catalog/source').then(r => { if (!r.ok) throw Error('Catalog source unavailable'); return r.json(); }).then(info => {
    if (!info || typeof info.source !== 'string' || !info.source) throw Error('Catalog source unavailable');
    const label = info.source === 'organizer-v1' ? 'Organizer catalog' :
      info.source === 'synthetic-development-only' ? 'Sample catalog' :
      info.source.toLowerCase().includes('synthetic') ? 'Sample catalog' : 'Imported catalog';
    $('catalog-notice').textContent = `${label} · Listed data only · Availability ${info.availability_policy === 'listed' ? 'simulated' : 'is not live stock'} · No payment or delivery`;
  }).catch(() => { $('catalog-notice').textContent = 'Catalog source unavailable · Simulated orders · No payment or delivery'; });
  const money = n => n == null ? 'Unavailable' : `₹${(n / 100).toFixed(n % 100 ? 2 : 0)}`;
  const node = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const announce = text => { $('status').textContent = text; };
  const decisionExecutionText = verification => {
    if (verification.execution === 'CART_CHANGE_COMMITTED') return 'The reviewed allocation was applied to the cart.';
    if (verification.execution === 'OUTCOME_EVIDENCE_UNAVAILABLE') return 'The recorded cart change could not be verified.';
    return 'This receipt does not establish a committed cart change.';
  };
  const post = async (path, body = {}) => {
    let response;
    try { response = await fetch('/api/genie/' + path, {method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify(body)}); }
    catch (error) {
      if (['proposals/apply', 'continuation/spice'].includes(path)) {
        showContractRecovery();
        throw Error('The change may still be in flight. Check its outcome before continuing.');
      }
      throw error;
    }
    const result = await response.json(); if (!response.ok) throw Error(result.detail || 'Request failed'); if (['proposals/apply', 'continuation/spice'].includes(path) && result.status === 'UNKNOWN') showContractRecovery(); return result;
  };
  let recoveryActive = false, contractUnresolved = false, cartEditUnknown = false, currentCartScope = null, voice = null;
  let cart = null, busy = false, approval = null, lastOrder = null;
  const cartMarker = () => 'twiggy-cart-edit:' + currentCartScope;
  const requestMarker = () => 'twiggy-request:' + currentCartScope;
  async function restoreRequestDraft(force=false, requestId=null, checkpoint=null) {
    if (!currentCartScope) return;
    let id=requestId; if (!id) { try { id=localStorage.getItem(requestMarker()); } catch (_) { return; } }
    if (!id) return;
    const scope=currentCartScope;
    try {
      const response=await fetch('/api/genie/requests/'+encodeURIComponent(id),{cache:'no-store'});
      if (scope !== currentCartScope) return;
      if (response.status === 404) { localStorage.removeItem(requestMarker()); return; }
      if (!response.ok) return;
      const draft=await response.json(), root=$('recommendations');
      if (checkpoint && draft.revision!==checkpoint.request_revision) { announce('The saved request changed. Refresh it before editing.');return; }
      if (root.childNodes.length && !force) return;
      root.replaceChildren(node('p',force ? 'Edit this search and check current choices again. Your existing cart and approvals do not change.' : 'An earlier request is available for reference. Search again for current choices; previous recommendations and approvals have expired.','fine'));
      const names={diet:'Diet',allergens:'Exclusions',quantity:'Portions',min_spice_level:'Minimum spice',max_spice_level:'Maximum spice',max_eta_minutes:'ETA limit',budget_paise:'Budget (paise)',budget_scope:'Budget scope',cuisine:'Cuisine',restaurant:'Restaurant',required_kind:'Dish type'};
      for (const item of draft.state.requirements) {
        if (names[item.field]) root.append(node('p',names[item.field]+': '+(Array.isArray(item.value) ? item.value.join(', ') : item.value),'fine'));
      }
      if (draft.state.unresolved?.includes('qualitative_spice'))
        root.append(node('p','Your earlier spicy request still needs an explicit minimum listed spice level before it can be searched.','fine'));
      root.append(node('p','This draft does not change your account or order settings.','fine'));
      // Refinement edits only the request draft; reviewed order and cart policy
      // remain authoritative and are changed through their existing controls.
      const current=Object.fromEntries(draft.state.requirements.map(item=>[item.field,item.value]));
      const form=node('form',undefined,'fine');
      form.append(node('p','Change this search. Your cart and account rules stay unchanged until you review an order change.'));
      const qtyLabel=node('label','Portions '), qty=node('input');
      qty.type='number'; qty.min='1'; qty.max='20'; qty.value=current.quantity == null ? '' : String(current.quantity); qtyLabel.append(qty); form.append(qtyLabel);
      const dietLabel=node('label',' Additional diet '), diet=node('select');
      for (const [value,label] of [['','No additional diet'],['veg','Vegetarian'],['jain','Jain'],['eggetarian','Eggetarian'],['nonveg','Unrestricted diet (not meat-only)']]) {
        const option=node('option',label); option.value=value; diet.append(option);
      }
      diet.value=current.diet || ''; dietLabel.append(diet); form.append(dietLabel);
      const allergenLabel=node('label',' Additional exclusions (comma separated) '), allergens=node('input');
      allergens.type='text'; allergens.maxLength=500; allergens.value=Array.isArray(current.allergens) ? current.allergens.join(', ') : '';
      allergenLabel.append(allergens); form.append(allergenLabel);
      const numericField=(label,field,min,max)=>{
        const wrap=node('label',label), input=node('input'); input.type='number'; input.min=String(min); input.max=String(max);
        input.step='1'; input.inputMode='numeric'; input.value=current[field] == null ? '' : String(current[field]);
        wrap.append(input); form.append(wrap); return input;
      };
      const minSpice=numericField(' Minimum listed spice (1–5) ','min_spice_level',1,5);
      const maxSpice=numericField(' Maximum listed spice (1–5) ','max_spice_level',1,5);
      const eta=numericField(' Maximum listed ETA in minutes ','max_eta_minutes',0,1440);
      const budgetLabel=node('label','Food budget in ₹ '),requestBudget=node('input');requestBudget.type='number';requestBudget.min='0';requestBudget.max='10000000';requestBudget.step='0.01';requestBudget.value=current.budget_paise==null?'':(current.budget_paise/100).toFixed(2);budgetLabel.append(requestBudget);form.append(budgetLabel);
      const scopeLabel=node('label','Budget scope '),requestScope=node('select');
      for(const [value,label] of [['','None'],['food_subtotal','Whole food subtotal'],['per_item','Per dish'],['unknown','Clarification needed']]){const option=node('option',label);option.value=value;requestScope.append(option);}requestScope.value=current.budget_scope||'';scopeLabel.append(requestScope);form.append(scopeLabel);
      const kindLabel=node('label','Dish type '),requestKind=node('select');
      for(const [value,label] of [['','Any'],['veg','Vegetarian'],['egg','Egg'],['meat','Meat']]){const option=node('option',label);option.value=value;requestKind.append(option);}requestKind.value=current.required_kind||'';kindLabel.append(requestKind);form.append(kindLabel);
      const cuisineLabel=node('label','Cuisine '),requestCuisine=node('input');requestCuisine.maxLength=120;requestCuisine.value=current.cuisine||'';cuisineLabel.append(requestCuisine);form.append(cuisineLabel);
      const restaurantLabel=node('label','Restaurant '),requestRestaurant=node('input');requestRestaurant.maxLength=120;requestRestaurant.value=current.restaurant||'';restaurantLabel.append(requestRestaurant);form.append(restaurantLabel);
      form.append(node('p','A numeric bound excludes unknown values. These changes affect the search draft only.','fine'));
      const save=node('button','Update search request','secondary'); save.type='submit'; form.append(save);
      form.onsubmit=async event=>{
        event.preventDefault(); const edits=[];
        const update=(field,value)=>{
          const exists=Object.prototype.hasOwnProperty.call(current,field);
          const empty=value===null || value==='' || (Array.isArray(value) && value.length===0);
          if (empty && exists) edits.push({operation:'remove',field});
          else if (!empty && (!exists || JSON.stringify(current[field])!==JSON.stringify(value)))
            edits.push({operation:exists?'replace':'add',field,value});
        };
        if (qty.value && (!Number.isInteger(Number(qty.value)) || Number(qty.value)<1 || Number(qty.value)>20)) { announce('Choose between 1 and 20 portions.'); return; }
        for (const [input,min,max,label] of [[minSpice,1,5,'Minimum spice'],[maxSpice,1,5,'Maximum spice'],[eta,0,1440,'ETA']]) {
          if (input.value!=='' && (!Number.isInteger(Number(input.value)) || Number(input.value)<min || Number(input.value)>max)) { announce(`${label} must be a whole number from ${min} to ${max}.`); return; }
        }
        if (minSpice.value!=='' && maxSpice.value!=='' && Number(minSpice.value)>Number(maxSpice.value)) { announce('Minimum spice cannot exceed maximum spice.'); return; }
        update('quantity',qty.value ? Number(qty.value) : null); update('diet',diet.value);
        update('allergens',allergens.value.split(',').map(value=>value.trim()).filter(Boolean));
        update('min_spice_level',minSpice.value==='' ? null : Number(minSpice.value));
        update('max_spice_level',maxSpice.value==='' ? null : Number(maxSpice.value));
        update('max_eta_minutes',eta.value==='' ? null : Number(eta.value));
        if (requestBudget.value!=='' && (!/^\d+(?:\.\d{1,2})?$/.test(requestBudget.value) || Number(requestBudget.value)>10000000)) { announce('Enter a valid food budget.'); return; }
        if ((requestBudget.value==='') !== (requestScope.value==='')) { announce('Enter both a budget and its scope, or clear both.'); return; }
        update('budget_paise',requestBudget.value==='' ? null : Math.round(Number(requestBudget.value)*100));
        update('budget_scope',requestScope.value);update('required_kind',requestKind.value);
        update('cuisine',requestCuisine.value.trim());update('restaurant',requestRestaurant.value.trim());
        if (!edits.length) { announce('No changes to the search request.'); return; }
        save.disabled=true;
        try {
          if (checkpoint) await post('request-checkpoints/'+encodeURIComponent(id)+'/clarify',{
            expected_checkpoint_revision:checkpoint.checkpoint_revision,batch:{expected_revision:draft.revision,edits}});
          else await post('requests/'+encodeURIComponent(id)+'/refine',{expected_revision:draft.revision,edits});
          if (scope!==currentCartScope) return;
          if(checkpoint){$('preview').hidden=true;$('proposal').hidden=true;approval=null;}
          root.replaceChildren(); await restoreRequestDraft(true,id); announce('Search updated. Review current choices and any order changes separately.');
        } catch(error) { announce(error.message); save.disabled=false; }
      };
      root.append(form);
      if (draft.state.search) {
        const resume=node('button','Search this request again','secondary'); resume.type='button';
        resume.onclick=async()=>{resume.disabled=true;try {
          const result=await post('requests/'+encodeURIComponent(id)+'/resume',{expected_revision:draft.revision});
          if (result.status==='OK') { groundedRecommendations(result); announce('Current choices checked.'); }
          else { announce(result.message || 'No current choices were established.'); resume.disabled=false; }
        } catch(error) { announce(error.message); resume.disabled=false; }};
        root.append(resume);
      }
      return true;
    } catch (_) { /* A failed recovery never grants cart or checkout authority. */ }
  }
  function cartControlsBlocked(blocked) {
    cartEditUnknown = blocked;
    for (const id of ['composer', 'proposal', 'preview', 'profile-form', 'budgets', 'spice-form', 'order-restriction-controls']) $(id).inert = blocked;
    $('history').disabled = blocked;
    $('recommendations').inert = blocked || recoveryActive;
    $('review-clear-eta').disabled = blocked;
    $('review-clear-spice').disabled = blocked;
    if (cart) renderCart(cart);
  }
  function showCartRecovery() {
    cartControlsBlocked(true);
    $('preview').hidden = true; approval = null;
    const root = $('cart-recovery');
    let action = 'cart edit';
    try {
      const saved = JSON.parse(localStorage.getItem(cartMarker()) || '{}');
      action = {add:'add to cart', quantity:'quantity change', remove:'item removal'}[saved.action] || action;
    } catch (error) { /* A malformed marker remains unresolved. */ }
    root.replaceChildren(node('h2', 'Cart edit outcome unknown'),
      node('p', 'The earlier ' + action + ' may or may not have applied. Check the current cart before continuing. This check will not repeat the edit.'));
    const check = node('button', 'Check current cart', 'primary');
    check.onclick = async () => {
      check.disabled = true;
      try {
        const marker = localStorage.getItem(cartMarker());
        let saved; try { saved=JSON.parse(marker || '{}'); } catch (_) { saved={}; }
        if (saved.identified) {
          const outcome=await post('cart/operations/'+encodeURIComponent(saved.id)+'/reconcile');
          if (!['COMMITTED','NOT_COMMITTED'].includes(outcome.status)) { announce('The edit outcome is still unconfirmed. Check again later.'); return; }
        }
        const result = await post('cart/settle', {cart_scope:currentCartScope});
        if (result.status !== 'OK' || !result.cart) { announce(result.message || 'The check is incomplete. Try again.'); return; }
        if (localStorage.getItem(cartMarker()) !== marker) { showCartRecovery(); announce('Another edit is pending. Check the cart again.'); return; }
        localStorage.removeItem(cartMarker());
        root.hidden = true;
        cartControlsBlocked(false);
        renderCart(result.cart);
        announce(result.message + ' Review the cart before making another change.');
      } catch (error) { announce(error.message.toLowerCase().includes('session changed') ? 'Your session changed. Sign back into the original account to check that cart. Temporary sessions cannot be recovered after replacement.' : 'The cart check did not complete. Check again before editing.'); }
      finally { check.disabled = false; }
    };
    root.append(check); root.hidden = false;
    root.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function checkCartMarker(scope) {
    const scopeChanged = scope !== currentCartScope;
    currentCartScope = scope;
    if (scopeChanged) {
      voice?.sessionChanged();
      clearContextDisplay();
    }
    try {
      if (scope && localStorage.getItem(cartMarker())) { showCartRecovery(); return true; }
      if (Object.keys(localStorage).some(key => key.startsWith('twiggy-cart-edit:') && key !== cartMarker())) {
        announce('A cart edit from another session remains unconfirmed. Sign back into its original account to check it; a lost temporary session cannot be recovered.');
        return true;
      }
    } catch (error) { announce('Browser storage is unavailable. Cart edits are disabled until it is available.'); cartControlsBlocked(true); return true; }
    return false;
  }
  async function refreshPendingCartOperations() {
    const root=$('journal-recovery'), scope=currentCartScope;
    if (!scope) { root.hidden=true; root.replaceChildren(); return; }
    try {
      const response=await fetch('/api/genie/cart/operations/pending',
        {headers:{'X-Twiggy-Request':'1'},cache:'no-store'});
      if (scope!==currentCartScope) return;
      if (!response.ok) throw Error('unavailable');
      const data=await response.json();
      if (scope!==currentCartScope) return;
      if (!Array.isArray(data.operations)) throw Error('invalid');
      if (!data.operations.length) { root.hidden=true;root.replaceChildren();return; }
      root.replaceChildren(node('h2','Earlier cart edit needs a check'),
        node('p','An earlier edit may still be pending or may have completed. Checking its outcome will not repeat it. If it has not committed, the check can prevent it from applying later.','fine'));
      for (const operation of data.operations) {
        if (typeof operation.operation_id!=='string' || !/^[A-Za-z0-9_-]{16,80}$/.test(operation.operation_id)) continue;
        const button=node('button','Check earlier edit','secondary');button.type='button';
        button.onclick=async()=>{
          button.disabled=true;
          try {
            const result=await post('cart/operations/'+encodeURIComponent(operation.operation_id)+'/reconcile');
            if (scope!==currentCartScope) return;
            if (!['COMMITTED','NOT_COMMITTED'].includes(result.status)) {
              announce('The earlier edit remains unconfirmed. Check again before making changes.');return;
            }
            const state=await fetch('/api/genie/state',{cache:'no-store'});
            if (scope!==currentCartScope) return;
            if (!state.ok) throw Error('unavailable');
            const current=await state.json();
            if (scope!==currentCartScope || current.cart_scope!==scope) return;
            renderCart(current.cart); await refreshPendingCartOperations();
            announce(result.status==='COMMITTED' ? 'The earlier edit was committed. Review your current cart.' : 'The earlier edit did not commit and can no longer apply. Review your current cart.');
          } catch (_) { if (scope===currentCartScope) announce('The earlier edit could not be checked. Try again before making changes.'); }
          finally { button.disabled=false; }
        };
        root.append(button);
      }
      if (data.has_more) root.append(node('p','More earlier edits remain; check them in batches.','fine'));
      root.hidden=false;
    } catch (_) {
      if (scope!==currentCartScope) return;
      root.replaceChildren(node('p','Could not check earlier cart edits. An earlier outcome may still be pending.','fine'));
      const retry=node('button','Check again','secondary');retry.type='button';retry.onclick=()=>void refreshPendingCartOperations();root.append(retry);root.hidden=false;
    }
  }
  async function renderMealState(root, version) {
    const render = ++mealRender;
    try {
      const [intentResponse, allocationResponse] = await Promise.all([
        fetch('/api/genie/meal-intent', {cache:'no-store'}),
        fetch('/api/genie/meal-intent/allocation', {cache:'no-store'})
      ]);
      if (!intentResponse.ok || !allocationResponse.ok) return;
      const intent = await intentResponse.json(), allocation = await allocationResponse.json();
      if (render !== mealRender || !root.isConnected || cart?.cart_version !== version || !Array.isArray(intent.slots)) return;
      currentMealIntent = intent;
      const section = node('details', undefined, 'constraint-evidence');
      section.open = intent.slots.length > 0;
      section.setAttribute('aria-label', 'Meal planning');
      section.append(node('summary', 'Meal planning'));
      if (!intent.slots.length) section.append(node('p', 'Add meals to review a complete basket.', 'fine'));
      for (const slot of intent.slots) {
        const req = slot.requirements || {};
        const details = [slot.quantity + ' portion(s)', slot.locked ? 'locked' : null,
          req.diet || null, req.required_kind ? 'listed class ' + req.required_kind : null, req.allergens?.length ? 'excludes ' + req.allergens.join(', ') : null,
          req.budget_paise != null ? 'meal subtotal limit ' + money(req.budget_paise) : null,
          req.min_spice_level != null || req.max_spice_level != null ? 'listed spice ' + (req.min_spice_level ?? 1) + '–' + (req.max_spice_level ?? 5) + '/5' : null].filter(Boolean);
        section.append(node('p', slot.id + ': ' + details.join(' · '), 'fine'));
        const editSlot = async change => {
          if (allocation.status !== 'NONE') {
            const review=await post('meal-intent/review/batch',{expected_revision:intent.revision,expected_cart_version:version,
              operations:[{expected_revision:intent.revision,slot_id:slot.id,...change}]});
            showMealBatchReview(review); announce('Review this meal change before applying it.'); return;
          }
          await post('meal-intent',{expected_revision:intent.revision,slot_id:slot.id,...change});
          const response=await fetch('/api/genie/state',{cache:'no-store'});
          if(!response.ok) throw Error('Could not refresh the cart.');
          renderCart((await response.json()).cart);
          announce('Meal updated. Review a new basket before checkout.');
        };
        const lock = node('button', slot.locked ? 'Unlock ' + slot.id : 'Lock selected ' + slot.id, 'secondary');
        lock.type='button'; lock.disabled=!slot.locked && !slot.dish_id && !allocation.assignment?.[slot.id];
        lock.onclick=async () => { lock.disabled=true; try { await editSlot({operation:slot.locked ? 'unlock' : 'lock'}); }
          catch(error) { announce(error.message); lock.disabled=false; } };
        section.append(lock);
        const quantityForm=node('form',undefined,'form-grid'); quantityForm.setAttribute('aria-label','Change portions for '+slot.id);
        const quantityLabel=node('label','Portions for '+slot.id), quantityInput=node('input');
        quantityInput.type='number'; quantityInput.min='1'; quantityInput.max='20'; quantityInput.value=String(slot.quantity); quantityInput.required=true;
        quantityLabel.append(quantityInput); const changeQuantity=node('button','Update portions','secondary'); changeQuantity.type='submit';
        changeQuantity.disabled=slot.locked && allocation.status==='NONE'; quantityForm.append(quantityLabel,changeQuantity);
        quantityForm.onsubmit=async event => { event.preventDefault(); changeQuantity.disabled=true;
          try { await editSlot({operation:'set_quantity',quantity:Number(quantityInput.value)}); }
          catch(error) { announce(error.message); changeQuantity.disabled=false; } };
        section.append(quantityForm);
        const editRequirements = node('details');
        editRequirements.append(node('summary', 'Review requirements for ' + slot.id));
        const reqForm = node('form', undefined, 'form-grid');
        const dietLabel = node('label', 'Diet for this meal');
        const diet = node('select');
        for (const [value,label] of [['','No extra diet'],['veg','Vegetarian'],['jain','Jain'],['eggetarian','Eggetarian']]) {
          const option=node('option',label); option.value=value; option.selected=(req.diet || '')===value; diet.append(option);
        }
        dietLabel.append(diet);
        const kindLabel=node('label','Required listed dish class');
        const kind=node('select');
        for (const [value,label] of [['','No required class'],['veg','Vegetarian'],['egg','Egg'],['meat','Meat']]) {
          const option=node('option',label); option.value=value; option.selected=(req.required_kind || '')===value; kind.append(option);
        }
        kindLabel.append(kind);
        const allergenLabel=node('label','Additional exclusions, comma separated');
        const allergens=node('input'); allergens.value=(req.allergens || []).join(', '); allergens.maxLength=200; allergenLabel.append(allergens);
        const budgetLabel=node('label','Meal subtotal limit ₹');
        const budget=node('input'); budget.type='number'; budget.min='0'; budget.max='10000000'; budget.step='0.01'; budget.value=req.budget_paise == null ? '' : String(req.budget_paise/100); budgetLabel.append(budget);
        const save=node('button','Apply meal requirements','secondary'); save.type='submit';
        reqForm.append(dietLabel,kindLabel,allergenLabel,budgetLabel,save);
        reqForm.onsubmit=async event => {
          event.preventDefault(); save.disabled=true;
          try {
            const review=await post('meal-intent/review/batch',{expected_revision:intent.revision,expected_cart_version:version,
              operations:[{expected_revision:intent.revision,operation:'set_requirements',slot_id:slot.id,
              requirements:{diet:diet.value || null,required_kind:kind.value || null,allergens:allergens.value.split(',').map(x=>x.trim()).filter(Boolean),
                budget_paise:budget.value === '' ? null : Math.round(Number(budget.value)*100),
                min_spice_level:req.min_spice_level ?? null,max_spice_level:req.max_spice_level ?? null}}]});
            showMealBatchReview(review); announce('Review the meal requirement change before applying it.');
          } catch(error) { announce(error.message); save.disabled=false; }
        };
        editRequirements.append(reqForm); section.append(editRequirements);
        if (req.min_spice_level == null) {
          const compare=node('button','Compare minimum spice choices','secondary');compare.type='button';
          compare.onclick=async()=>{compare.disabled=true;try {
            const ids=[...new Set(mealChoices.map(d=>d.id))].slice(0,20);
            if (!ids.length) {announce('Search for dishes before comparing spice choices.');return;}
            const candidates=Object.fromEntries(intent.slots.map(meal=>[meal.id,
              [...new Set([...(meal.locked && meal.dish_id ? [meal.dish_id] : []),...ids])].slice(0,20)]));
            const result=await post('meal-intent/spice-impact',{expected_revision:intent.revision,slot_id:slot.id,candidates});
            if (!result.complete) {announce(result.classification==='MERCHANT_INFORMATION_REQUIRED' ?
              'The catalog lacks information needed for this comparison. Do not guess ingredient or spice facts.' :
              'The available choices or evaluation limit are insufficient for this comparison.');return;}
            const root=$('proposal');root.replaceChildren(node('h2','Choose a minimum spice level'));root.hidden=false;
            root.append(node('p',result.classification==='DECISION_CHANGING' ?
              'Your answer changes the verified choices in this search.' :
              'These answers give the same verified choices in this search. Choose the requirement you want; other menu choices may exist.'));
            for (const outcome of result.outcomes) {
              const button=node('button',`Minimum ${outcome.minimum_spice} · ${outcome.verified_count} verified combinations`,'secondary');
              button.type='button';button.disabled=outcome.verified_count===0;
              button.onclick=async()=>{button.disabled=true;try {
                const review=await post('meal-intent/spice-impact/answer',{clarification_id:result.clarification_id,minimum_spice:outcome.minimum_spice});
                if (review.status!=='REVIEW_REQUIRED') {announce(review.message);return;}
                showMealBatchReview(review);
              } catch(error){announce(error.message);} finally {button.disabled=false;}};
              root.append(button);
            }
            root.append(node('p','Choices are limited to dishes you supplied. Your answer requires review; no basket or order is approved.','fine'));
            root.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
          } catch(error){announce(error.message);} finally {compare.disabled=false;}};
          section.append(compare);
        }
      }
      const labels = {NONE:'No meal allocation approved.', CONSISTENT:'Approved meal allocation matches the cart.',
        REQUIRES_REVALIDATION:'Meal allocation needs review before checkout.',
        REQUIRES_RECONCILIATION:'Cart changes need meal reconciliation before checkout.',
        SUPERSEDED:'Meal requirements changed; review the allocation before checkout.',
        UNAVAILABLE:'Meal allocation cannot currently be verified.'};
      section.append(node('p', labels[allocation.status] || 'Meal allocation status is unavailable.', 'fine'));
      const retained=allocation.dependencies?.preserved_slots;
      if (allocation.status!=='CONSISTENT' && retained?.length) {
        section.append(node('p','Selections with unchanged evidence: '+retained.join(', ')+'.','fine'));
      }
      const plan = node('button', 'Review a complete meal basket', 'secondary');
      plan.type = 'button';
      plan.onclick = async () => {
        plan.disabled = true;
        try {
          if (allocation.status !== 'NONE') {
            await requestProposal('meal_repair', null, version, false, {meal_revision:intent.revision});
            return;
          }
          const ids = [...new Set(mealChoices.map(d => d.id))].slice(0,20);
          if (!ids.length) { announce('Search for dishes first, then review your meals.'); return; }
          const candidates = Object.fromEntries(intent.slots.map(slot => [slot.id,
            [...new Set([...(slot.locked && slot.dish_id ? [slot.dish_id] : []), ...ids])].slice(0,20)]));
          const draft = await post('meal-intent/plan', {expected_revision:intent.revision, candidates});
          if (draft.status !== 'FEASIBLE' || draft.verification?.status !== 'VERIFIED') {
            await requestProposal('meal_allocation',null,version,true,{meal_revision:intent.revision,meal_candidates:candidates},{...draft,proposals:[]}); return;
          }
          const meal_assignment = Object.fromEntries(intent.slots.map((slot,index) => [slot.id,draft.slot_assignments[index]]));
          await requestProposal('meal_allocation', null, draft.cart_version, false, {meal_revision:intent.revision, meal_assignment,meal_candidates:candidates});
        } catch (error) { announce(error.message); }
        finally { plan.disabled = false; }
      };
      if (intent.slots.length) section.append(plan);
      if (intent.slots.length < 4) {
        const form = node('form', undefined, 'form-grid');
        form.setAttribute('aria-label', 'Add a meal');
        const quantityLabel = node('label', 'Portions');
        const quantity = node('input'); quantity.type = 'number'; quantity.min = '1'; quantity.max = '20'; quantity.value = '1'; quantity.required = true;
        quantityLabel.append(quantity);
        const add = node('button', 'Add meal', 'secondary'); add.type = 'submit';
        form.append(quantityLabel, add);
        form.onsubmit = async event => {
          event.preventDefault(); add.disabled = true;
          try {
            const used = new Set(intent.slots.map(slot => slot.id));
            let index = 1; while (used.has('meal' + index)) index++;
            await post('meal-intent', {expected_revision:intent.revision, operation:'add_slot', slot_id:'meal'+index, quantity:Number(quantity.value)});
            const response = await fetch('/api/genie/state', {cache:'no-store'});
            if (!response.ok) throw Error('Could not refresh the cart.');
            renderCart((await response.json()).cart); announce('Meal added. Search for dishes to review a complete basket.');
          } catch (error) { announce(error.message); add.disabled = false; }
        };
        section.append(form);
      }
      const exit = node('button', 'Exit meal planning and keep cart', 'secondary');
      exit.type = 'button';
      exit.onclick = async () => {
        exit.disabled = true;
        try {
          await post('meal-intent/exit', {expected_revision:intent.revision, expected_cart_version:version, confirm_exit:true});
          const response = await fetch('/api/genie/state', {cache:'no-store'});
          if (!response.ok) throw Error('Cart state unavailable');
          renderCart((await response.json()).cart);
          announce('Meal planning ended. Your cart and restrictions remain. Review a new checkout preview.');
        } catch (error) { announce(error.message); exit.disabled = false; }
      };
      section.append(exit); root.append(section);
    } catch (_) { /* The cart remains usable; checkout verifies the server state. */ }
  }
  function renderCart(data) {
    cart = data;
    const root = $('cart');
    const focused = root.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
    root.replaceChildren();
    void renderMealState(root, data.cart_version);
    if (data.review_reason) root.append(node('p', data.review_reason + ' Reduce or remove affected items to continue.', 'fine'));
    if (data.checkout_ready === false && data.listed_subtotal_paise != null) root.append(node('p', 'Current listed item subtotal: ' + money(data.listed_subtotal_paise) + '. This is not a checkout quote; availability and restrictions need attention.', 'fine'));
    $('count').textContent = data.items.reduce((sum, i) => sum+i.quantity, 0); $('header-count').textContent = $('count').textContent; $('total').textContent = money(data.total_paise); $('review').disabled = !data.items.length || data.checkout_ready === false || busy || recoveryActive || contractUnresolved || cartEditUnknown;
    $('repair-cart').hidden = !data.items.length;
    $('repair-cart').disabled = busy || recoveryActive || contractUnresolved || cartEditUnknown;
    const c=data.constraints; $('preferences').textContent = `Profile: ${c.diet} · ${c.profile_allergens.join(', ') || 'no allergens specified'}${c.request_diet ? ' · This order: ' + c.request_diet : ''}${c.request_allergens.length ? ' · This order excludes: ' + c.request_allergens.join(', ') : ''} · Order budget ${money(c.budget_paise)} (${c.budget_source === 'request' ? 'this order' : 'default'})${c.per_item_budget_paise == null ? '' : ' · Per dish ' + money(c.per_item_budget_paise)}${c.max_eta_minutes == null ? '' : ' · ETA limit ' + c.max_eta_minutes + ' min'}${c.min_spice_level != null || c.max_spice_level != null ? ' · This order listed spice ' + (c.min_spice_level ?? '1') + '–' + (c.max_spice_level ?? '5') + '/5' : ''}`;
    if (data.constraint_evidence) {
      const statusText = {met:'Met from listed data', conflict:'Conflict', unknown:'Unknown', not_requested:'Not requested'};
      const evidence = node('details', undefined, 'constraint-evidence');
      evidence.setAttribute('aria-label', 'Order requirement evidence');
      evidence.append(node('summary', 'What the catalog can verify'));
      const labels = {diet:'Diet', allergens:'Allergens', budget:'Budget', per_item_budget:'Per-dish budget',
        eta:'Delivery estimate', spice:'Spice', availability:'Availability'};
      for (const [key, fact] of Object.entries(data.constraint_evidence)) {
        evidence.append(node('p', `${labels[key] || key}: ${statusText[fact.status] || 'Unknown'}${key === 'allergens' ? ' · kitchen cross-contact unknown' : ''}${key === 'availability' ? ' · live stock unknown' : ''}`, 'fine'));
      }
      root.append(evidence);
    }
    const restrictionControls = $('order-restriction-controls');
    restrictionControls.replaceChildren();
    if (c.request_diet) {
      const change = node('button', 'Review removing this-order ' + c.request_diet + ' diet', 'secondary');
      change.type = 'button'; change.onclick = () => reviewRestrictionRemoval('clear_diet');
      restrictionControls.append(change);
    }
    (c.request_allergens || []).forEach(allergen => {
      const change = node('button', 'Review removing this-order ' + allergen + ' exclusion', 'secondary');
      change.type = 'button'; change.onclick = () => reviewRestrictionRemoval('remove_allergen', allergen);
      restrictionControls.append(change);
    });
    $('review-clear-eta').hidden = c.max_eta_minutes == null;
    $('review-clear-spice').hidden = !c.spice_required && c.min_spice_level == null && c.max_spice_level == null;
    if (c.spice_required) $('preferences').append(document.createTextNode(' · Spice requirement: unverified'));
    if (!data.items.length) { const empty = node('div',undefined,'empty'); empty.append(node('strong','Your cart is empty'), product.link('Explore menus','/restaurants')); root.append(empty); if (focused) empty.querySelector('a').focus({preventScroll:true}); return; }
    data.items.forEach(item => {const row=node('div',undefined,'cart-item'), left=node('div'), controls=node('div',undefined,'qty'); const listed = data.checkout_ready === false && item.listed_unit_price_paise != null; left.append(node('strong',item.name),node('div',listed ? money(item.listed_unit_price_paise)+' each · current listing' : item.unit_price_paise == null ? 'Price unavailable' : money(item.unit_price_paise)+' each','fine')); const minus=node('button','−'); minus.setAttribute('aria-label','Remove one '+item.name); const plus=node('button','+'); plus.setAttribute('aria-label','Add one '+item.name); minus.disabled = cartEditUnknown; minus.onclick=()=>edit(item.dish_id,item.quantity-1,'set'); plus.disabled = data.checkout_ready === false || cartEditUnknown; plus.onclick=()=>edit(item.dish_id,item.quantity+1,'set'); controls.append(minus,node('span',String(item.quantity)),plus); left.append(controls); const replace=node('button','Review replacement','secondary'); replace.type='button'; replace.disabled=cartEditUnknown || recoveryActive || contractUnresolved; replace.onclick=()=>showTargetedReplacement(item); left.append(replace); row.append(left,node('strong',money(item.unit_price_paise == null ? null : item.unit_price_paise*item.quantity))); root.append(row);});
    if (focused) {
      const replacement = [...root.querySelectorAll('button:not(:disabled)')].find(button => button.getAttribute('aria-label') === focused);
      (replacement || root.querySelector('button:not(:disabled)') || $('message')).focus({preventScroll:true});
    }
  }
  async function edit(dish_id, quantity, operation='add', recommendationContext=null) {
    if (recoveryActive || contractUnresolved || cartEditUnknown || !currentCartScope || !Number.isInteger(cart?.cart_version)) return;
    const focusLabel = $('cart').contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
    let marker;
    try {
      if (localStorage.getItem(cartMarker())) { showCartRecovery(); return; }
      marker = JSON.stringify({id:crypto.randomUUID(), workflow:crypto.randomUUID(), identified:operation !== 'add', action:operation === 'add' ? 'add' : quantity === 0 || operation === 'remove' ? 'remove' : 'quantity'});
      localStorage.setItem(cartMarker(), marker);
    } catch (error) { announce('Browser storage is unavailable. Cart edits are disabled.'); return; }
    cartControlsBlocked(true); $('preview').hidden=true; approval=null;
    try {
      const payload={dish_id,quantity,operation,expected_cart_version:cart.cart_version,cart_scope:currentCartScope};
      if (recommendationContext) payload.recommendation_context=recommendationContext;
      // Direct additions use the version fence. Identified add workflows
      // require a server-issued lease and are handled by the assistant path.
      if (operation !== 'add') {
        const saved = JSON.parse(marker);
        payload.operation_id = saved.id;
        payload.workflow_id = saved.workflow;
      }
      const data=await post('cart',payload);
      if (!data.result || !data.cart) throw Error('Unconfirmed cart response');
      // A rejected edit does not advance the version. Fence it before
      // releasing the marker in case another tab sent an earlier edit.
      if (data.result.status !== 'OK') {
        const settled = await post('cart/settle', {cart_scope:currentCartScope});
        if (settled.status !== 'OK' || !settled.cart) throw Error('Cart check incomplete');
        data.cart = settled.cart;
      }
      if (localStorage.getItem(cartMarker()) !== marker) { showCartRecovery(); return; }
      localStorage.removeItem(cartMarker());
      cartControlsBlocked(false); renderCart(data.cart);
      if (focusLabel) [...$('cart').querySelectorAll('button:not(:disabled)')].find(button => button.getAttribute('aria-label') === focusLabel)?.focus({preventScroll:true});
      announce(data.result.message || 'Cart updated.');
    } catch (error) { showCartRecovery(); announce('Cart edit outcome unknown. Check the current cart before continuing.'); }
  }
  function showBudgetReview(result, form = null) {
      if (!result.proposals?.length) { announce(result.message || 'Budget review is unavailable.'); return; }
      const proposal = result.proposals[0], before = proposal.review.before.constraints, after = proposal.review.snapshot.constraints;
      const root = $('proposal'), card = node('article', undefined, 'card');
      root.replaceChildren(node('h2', 'Review budget changes'));
      card.append(node('p', 'Whole-order budget: ' + money(before.budget_paise) + ' → ' + money(after.budget_paise)),
        node('p', 'Per-dish budget: ' + (before.per_item_budget_paise == null ? 'None' : money(before.per_item_budget_paise)) + ' → ' +
          (after.per_item_budget_paise == null ? 'None' : money(after.per_item_budget_paise))),
        node('p', 'Fees and taxes are not modelled. No item or order will be placed.', 'fine'));
      const impact=proposal.review.requirement_impact;
      if (impact) {
        const text={COMPATIBLE:'The current cart meets the independent checks.',RECONCILIATION_REQUIRED:'The current cart needs repair before checkout.',NEEDS_INFORMATION:'Some information needed to verify the cart is unknown.',EMPTY_CART:'Your cart is empty.'};
        card.append(node('p',text[impact.outcome] || 'The cart needs review.','fine'));
        const names=new Map(proposal.review.before.items.map(item=>[item.dish_id,item.name]));
        for (const item of impact.individual_items) {
          const status=item.status==='VERIFIED' ? 'meets individual checks' : item.status==='UNKNOWN' ? 'needs information' : 'needs review';
          card.append(node('p',(names.get(item.dish_id) || 'Current item')+': '+status+' ('+item.quantity+' portion(s)).','fine'));
        }
        card.append(node('p','Confirming changes the order limit only. Cart items stay in place; replacement choices require a separate review.','fine'));
      }
      const next = proposal.review.food_continuation;
      if (next) card.append(node('p', 'After confirmation: search ' + (next.food_query ? 'dish name “' + next.food_query + '”' : 'eligible dishes') +
        (next.restaurant_query ? ' at restaurant name “' + next.restaurant_query + '”' : '') +
        (next.requested_diet ? ' · diet: ' + next.requested_diet : '') +
        (next.request_allergens?.length ? ' · exclude: ' + next.request_allergens.join(', ') : '') +
        (next.max_eta_minutes != null ? ' · ETA at most ' + next.max_eta_minutes + ' min' : '') +
        ' · quantity: ' + next.quantity + '. Literal matching; no item will be added.' +
        ' Request diet, exclusions and ETA will also be saved as current-order restrictions.' +
        (next.spice_required ? ' Spice data is unavailable; a separate choice is required before searching without that requirement.' : ''), 'fine'));
      const approve = node('button', 'Confirm budget changes', 'primary'), decline = node('button', 'Not now', 'secondary');
      approve.onclick = async () => {
        approve.disabled = true;
        try {
          const applied = await post('proposals/apply', {proposal_id:proposal.proposal_id});
          if (applied.cart) renderCart(applied.cart);
          root.hidden = true;
          if (applied.status === 'OK' && form) form.reset();
          if (applied.status === 'OK' && applied.continuation?.status === 'OK') {
            if (applied.continuation.grounded_evidence) groundedRecommendations(applied.continuation.grounded_evidence);
            else recommendations(applied.continuation.data);
            if (product.route().page === 'cart') product.go('/genie', {focus: false});
            $('recommendations').setAttribute('tabindex', '-1');
            $('recommendations').focus({preventScroll:true});
            $('recommendations').scrollIntoView({behavior:'instant',block:'start'});
            announce(applied.continuation.message);
          } else if (applied.status === 'OK' && applied.continuation?.status === 'SPICE_UNKNOWN') {
            announce(applied.continuation.message);
            showSpiceChoice(applied.continuation);
          } else {
            announce(applied.status === 'OK' && !applied.continuation ? (applied.cart?.checkout_ready === false ? 'Budget updated. Review cart replacements before checkout.' : 'Budgets updated. Review a fresh preview before ordering.') : applied.message);
          }
        } catch (error) { root.hidden = true; announce(error.message); }
      };
      decline.onclick = async () => {
        try { const declined = await post('proposals/decline', {proposal_id:proposal.proposal_id}); root.hidden = true; announce(declined.message); }
        catch (error) { root.hidden = true; announce(error.message); }
      };
      card.append(approve, decline); root.append(card); root.hidden = false;
      root.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showSpiceChoice(review) {
    const root = $('proposal'), card = node('article', undefined, 'card');
    root.replaceChildren(node('h2', 'Choose a listed spice range'));
    card.append(node('p', 'Choose numeric bounds from 1 to 5, or explicitly search without a spice requirement. Missing and zero values cannot satisfy a numeric bound. Your other restrictions remain in force.'));
    const form = node('form', undefined, 'form-grid');
    const minimumLabel=node('label','Minimum listed spice (1–5)'), minimum=node('input');
    const maximumLabel=node('label','Maximum listed spice (1–5)'), maximum=node('input');
    for (const input of [minimum,maximum]) { input.type='number'; input.min='1'; input.max='5'; input.step='1'; input.inputMode='numeric'; }
    minimumLabel.append(minimum); maximumLabel.append(maximum);
    const numeric=node('button','Review numeric spice range','secondary'); numeric.type='submit';
    form.append(minimumLabel,maximumLabel,numeric);
    const search = node('button', 'Search without spice requirement', 'primary');
    const cancel = node('button', 'Cancel search', 'secondary');
    search.type='button'; cancel.type='button';
    async function decide(decision, bounds={}) {
      search.disabled = true; cancel.disabled = true; numeric.disabled=true;
      try {
        const result = await post('continuation/spice', {review_id:review.review_id, decision,...bounds});
        if (result.status === 'REVIEW_REQUIRED' && result.review) { showNumericSpiceContinuationReview(result.review); return; }
        root.hidden = true;
        if (result.cart) renderCart(result.cart);
        if (result.status === 'OK' && result.data) {
          recommendations(result.data);
          if (product.route().page === 'cart') product.go('/genie', {focus: false});
          $('recommendations').setAttribute('tabindex', '-1');
          $('recommendations').focus({preventScroll:true});
          $('recommendations').scrollIntoView({behavior:'instant',block:'start'});
        }
        announce(result.message);
      } catch (error) { root.hidden = true; announce(error.message); }
    }
    form.onsubmit = event => {
      event.preventDefault();
      if (!form.reportValidity()) return;
      if (!minimum.value && !maximum.value) { announce('Enter a minimum or maximum spice level.'); return; }
      if (minimum.value && maximum.value && Number(minimum.value)>Number(maximum.value)) { announce('Minimum spice cannot exceed maximum spice.'); return; }
      decide('specify_spice', {min_spice_level:minimum.value ? Number(minimum.value) : null,
                               max_spice_level:maximum.value ? Number(maximum.value) : null});
    };
    search.onclick = () => decide('search_without_spice');
    cancel.onclick = () => decide('cancel');
    card.append(form,search, cancel); root.append(card); root.hidden = false;
    minimum.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showNumericSpiceContinuationReview(review) {
    const root=$('proposal'), proposal=review.proposals?.[0];
    if (!proposal) { root.hidden=true; announce('The numeric spice review is unavailable.'); return; }
    const after=proposal.review.snapshot.constraints, card=node('article',undefined,'card');
    root.replaceChildren(node('h2','Review spice requirement'));
    card.append(node('p',`Listed spice: ${after.min_spice_level ?? '1'}–${after.max_spice_level ?? '5'} / 5.`),
      node('p','Your existing budget, diet and allergen restrictions remain in force. Approving will continue the search; it will not add an item or place an order.','fine'));
    const approve=node('button','Approve and continue search','primary'), decline=node('button','Cancel review','secondary');
    approve.type='button'; decline.type='button';
    approve.onclick=async()=>{approve.disabled=true;decline.disabled=true;try {
      const result=await post('proposals/apply',{proposal_id:proposal.proposal_id});
      root.hidden=true; if(result.cart) renderCart(result.cart);
      if(result.status==='OK' && result.continuation?.status==='OK') {
        if(result.continuation.grounded_evidence) groundedRecommendations(result.continuation.grounded_evidence);
        else recommendations(result.continuation.data);
        $('recommendations').setAttribute('tabindex','-1'); $('recommendations').focus({preventScroll:true});
        $('recommendations').scrollIntoView({behavior:'instant',block:'start'});
      }
      announce(result.continuation?.message || result.message);
    } catch(error) {root.hidden=true;announce(error.message);}};
    decline.onclick=async()=>{approve.disabled=true;decline.disabled=true;try {
      const result=await post('proposals/decline',{proposal_id:proposal.proposal_id});root.hidden=true;announce(result.message);
    } catch(error) {root.hidden=true;announce(error.message);}};
    card.append(approve,decline);root.append(card);root.hidden=false;
    approve.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  async function reviewRestrictionRemoval(kind, target = null) {
    try {
      const result = await post('proposals', {kind, target});
      showRestrictionReview(result, kind, target);
    } catch (error) { announce(error.message); }
  }
  function showRestrictionReview(result, kind, target) {
      if (!result.proposals?.length) { announce(result.message || 'Restriction review unavailable.'); return; }
      const proposal = result.proposals[0], before = proposal.review.before.constraints, after = proposal.review.snapshot.constraints;
      const root = $('proposal'), card = node('article', undefined, 'card');
      const describe = c => {
        const ranks = {nonveg:0, eggetarian:1, veg:2, jain:3};
        const effectiveDiet = c.request_diet && ranks[c.request_diet] > ranks[c.diet] ? c.request_diet : c.diet;
        const exclusions = [...new Set(c.profile_allergens.concat(c.request_allergens))];
        return 'Effective diet: ' + effectiveDiet + '; effective exclusions: ' + (exclusions.join(', ') || 'none specified') +
          '. Profile diet: ' + c.diet + '; profile allergens: ' + (c.profile_allergens.join(', ') || 'none specified') +
          '; this-order diet: ' + (c.request_diet || 'none') + '; this-order allergens: ' + (c.request_allergens.join(', ') || 'none');
      };
      root.replaceChildren(node('h2', 'Review order restriction change'));
      card.append(node('p', 'Before: ' + describe(before)), node('p', 'After: ' + describe(after)),
        node('p', kind === 'clear_diet' ? 'Only the current-order diet will be removed. Your profile diet still applies.' :
          'Only the current-order ' + target + ' exclusion will be removed. Profile allergen exclusions still apply.', 'fine'),
        node('p', 'No dish or order will be placed. A fresh checkout preview is required.', 'fine'));
      const approve = node('button', 'Confirm removal', 'primary'), decline = node('button', 'Keep restriction', 'secondary');
      approve.onclick = async () => { approve.disabled = true; try {
        const applied = await post('proposals/apply', {proposal_id:proposal.proposal_id});
        root.hidden = true; if (applied.cart) renderCart(applied.cart); announce(applied.status === 'OK' ? 'Order restriction removed. Profile restrictions still apply.' : applied.message);
      } catch (error) { root.hidden = true; announce(error.message); } };
      decline.onclick = async () => { try { const result = await post('proposals/decline', {proposal_id:proposal.proposal_id});
        root.hidden = true; announce(result.message); } catch (error) { root.hidden = true; announce(error.message); } };
      card.append(approve, decline); root.append(card); root.hidden = false;
      announce('Review the current-order restriction change.');
      approve.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
  }
  $('review-clear-spice').onclick = async () => {
    try {
      const result = await post('proposals', {kind:'clear_spice'});
      if (!result.proposals?.length) { announce(result.message || 'No spice review available.'); return; }
      const proposal = result.proposals[0], root = $('proposal'), card = node('article', undefined, 'card');
      root.replaceChildren(node('h2', 'Review removing spice requirement'));
      const before = proposal.review.before.constraints;
      card.append(node('p', 'Current-order spice: ' + (before.spice_required ? 'unverified qualitative request' : (before.min_spice_level ?? '1') + '–' + (before.max_spice_level ?? '5') + '/5') + ' → no spice requirement.'),
        node('p', 'Profile, diet, allergens, ETA and budgets remain unchanged. No item or order will be placed.', 'fine'));
      const approve = node('button', 'Remove spice requirement', 'primary'), decline = node('button', 'Keep spice requirement', 'secondary');
      approve.onclick = async () => { approve.disabled = true; try {
        const applied = await post('proposals/apply', {proposal_id:proposal.proposal_id});
        root.hidden = true; if (applied.cart) renderCart(applied.cart); announce(applied.message);
      } catch (error) { root.hidden = true; announce(error.message); } };
      decline.onclick = async () => { try { const result = await post('proposals/decline', {proposal_id:proposal.proposal_id});
        root.hidden = true; announce(result.message); } catch (error) { root.hidden = true; announce(error.message); } };
      card.append(approve, decline); root.append(card); root.hidden = false;
      approve.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
    } catch (error) { announce(error.message); }
  };
  $('spice-form').onsubmit = async event => {
    event.preventDefault();
    if (!cart || recoveryActive || contractUnresolved || cartEditUnknown) { announce('Start a session and resolve any pending cart outcome first.'); return; }
    const values = new FormData(event.target), min = values.get('minimum'), max = values.get('maximum');
    if (min === '' && max === '') { announce('Enter a minimum or maximum listed spice level from 1 to 5.'); return; }
    if (min !== '' && max !== '' && Number(min) > Number(max)) { announce('Minimum spice cannot exceed maximum spice.'); return; }
    try {
      const result = await post('proposals', {kind:'spice', min_spice_level:min === '' ? null : Number(min), max_spice_level:max === '' ? null : Number(max)});
      if (!result.proposals?.length) { announce(result.message || 'Spice review unavailable.'); return; }
      const proposal = result.proposals[0], review = proposal.review, before = review.before.constraints, after = review.snapshot.constraints;
      const root = $('proposal'), card = node('article', undefined, 'card');
      root.replaceChildren(node('h2', 'Review current-order spice requirement'));
      card.append(node('p', 'Listed spice range: ' + (before.min_spice_level ?? '1') + '–' + (before.max_spice_level ?? '5') + '/5 → ' + (after.min_spice_level ?? '1') + '–' + (after.max_spice_level ?? '5') + '/5.'),
        node('p', 'Only this order changes. Profile, diet, allergen, budget and ETA restrictions stay active. Numeric level is source-backed; it does not establish ingredients or kitchen cross-contact.', 'fine'));
      if (review.snapshot.review_reason) card.append(node('p', 'Current cart needs attention under this requirement: ' + review.snapshot.review_reason + ' Remove or replace affected items before checkout.', 'fine'));
      const approve = node('button', 'Apply this spice requirement', 'primary'), decline = node('button', 'Keep current requirements', 'secondary');
      approve.onclick = async () => { approve.disabled = true; try { const applied = await post('proposals/apply', {proposal_id:proposal.proposal_id});
        root.hidden = true; if (applied.cart) renderCart(applied.cart); announce(applied.message + (applied.cart?.checkout_ready === false ? ' The restriction is saved; the cart is not ready to order.' : ' No item was added and no order was placed.'));
      } catch (error) { announce(error.message); } finally { approve.disabled = false; } };
      decline.onclick = async () => { try { const declined = await post('proposals/decline', {proposal_id:proposal.proposal_id}); root.hidden = true; announce(declined.message); } catch (error) { announce(error.message); } };
      card.append(approve, decline); root.append(card); root.hidden = false; approve.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
    } catch (error) { announce(error.message); }
  };
  $('review-clear-eta').onclick = async () => {
    try {
      const result = await post('proposals', {kind:'clear_eta'});
      if (!result.proposals?.length) { announce(result.message || 'No ETA review available.'); return; }
      const proposal = result.proposals[0], root = $('proposal'), card = node('article', undefined, 'card');
      root.replaceChildren(node('h2', 'Review removing ETA limit'));
      card.append(node('p', 'Current order ETA limit: ' + proposal.review.before.constraints.max_eta_minutes + ' minutes → no ETA limit.'),
        node('p', 'Diet, allergens and budgets remain unchanged. No item or order will be placed.', 'fine'));
      const approve = node('button', 'Remove ETA limit', 'primary'), decline = node('button', 'Keep ETA limit', 'secondary');
      approve.onclick = async () => { approve.disabled = true; try {
        const applied = await post('proposals/apply', {proposal_id:proposal.proposal_id});
        root.hidden = true; if (applied.cart) renderCart(applied.cart); announce(applied.message);
      } catch (error) { root.hidden = true; announce(error.message); } };
      decline.onclick = async () => { try { const result = await post('proposals/decline', {proposal_id:proposal.proposal_id});
        root.hidden = true; announce(result.message); } catch (error) { root.hidden = true; announce(error.message); } };
      card.append(approve, decline); root.append(card); root.hidden = false;
      approve.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
    } catch (error) { announce(error.message); }
  };
  $('budgets').onsubmit = async e => {
    e.preventDefault();
    if (!cart || recoveryActive || contractUnresolved || busy) { announce('Start a session and resolve any pending order first.'); return; }
    const form = e.target, values = new FormData(form), whole = values.get('whole'), item = values.get('item');
    if (whole === '' && item === '' && !values.has('clear')) { announce('Enter a budget change first.'); return; }
    if (item !== '' && values.has('clear')) { announce('Enter a per-dish budget or remove it, not both.'); return; }
    try {
      const path=e.submitter?.value === 'reconcile' ? 'budget-reconciliation/review' : 'budgets';
      const result = await post(path, {budget_paise:whole === '' ? null : Number(whole)*100,
        per_item_budget_paise:item === '' ? null : Number(item)*100,
        clear_per_item_budget:values.has('clear'), expected_cart_version:cart.cart_version});
      $('preview').hidden = true; approval = null;
      showBudgetReview(result, form);
    } catch (error) { announce(error.message); }
  };
  function bubble(text, cls) {const b=node('div',text,'bubble '+cls); $('messages').append(b); $('messages').scrollTop=$('messages').scrollHeight; return b;}
  function showMealOperationReview(review) {
    const root=$('proposal'), edit=review.edit, before=review.before;
    root.replaceChildren(node('h2','Review meal change')); root.hidden=false;
    const card=node('article',undefined,'card');
    const labels={add_slot:'Add meal',remove_slot:'Remove meal',set_quantity:'Change portions',select:'Select dish',lock:'Lock selection',unlock:'Unlock selection',set_requirements:'Change meal requirements'};
    card.append(node('p',(labels[edit.operation] || 'Meal change') + ': ' + edit.slot_id));
    if(before) {
      const r=before.requirements || {};
      card.append(node('p','Current portions: '+before.quantity+' · '+(before.locked?'locked':'unlocked')+
        ' · diet: '+(r.diet || 'none')+' · required class: '+(r.required_kind || 'none')+' · exclusions: '+((r.allergens || []).join(', ') || 'none')+
        ' · meal subtotal limit: '+(r.budget_paise == null ? 'none' : money(r.budget_paise))+
        ' · listed spice: '+(r.min_spice_level == null && r.max_spice_level == null ? 'none' : (r.min_spice_level ?? 1)+'–'+(r.max_spice_level ?? 5)+'/5'),'fine'));
    }
    if(edit.quantity != null) card.append(node('p','New portions: '+edit.quantity));
    if(edit.dish_id) card.append(node('p','Selected catalog item: '+edit.dish_id));
    if(edit.requirements) {
      const r={...(before?.requirements || {}), ...edit.requirements};
      card.append(node('p','Requested diet: '+(r.diet || 'none')+' · required class: '+(r.required_kind || 'none')+' · exclusions: '+((r.allergens || []).join(', ') || 'none')+
        ' · meal subtotal limit: '+(r.budget_paise == null ? 'none' : money(r.budget_paise))+
        ' · listed spice: '+(r.min_spice_level == null && r.max_spice_level == null ? 'none' : (r.min_spice_level ?? 1)+'–'+(r.max_spice_level ?? 5)+'/5'),'fine'));
    }
    card.append(node('p','Profile and current-order restrictions remain active. This does not place an order.','fine'));
    const accept=node('button','Apply meal change','primary'), decline=node('button','Keep current meals','secondary');
    accept.onclick=async()=>{ accept.disabled=true; try {
      const result=await post('meal-intent/review/apply',{review_id:review.review_id});
      root.hidden=true; announce(result.status==='OK'?'Meal change applied. Review a new basket.':result.message);
      const state=await fetch('/api/genie/state',{cache:'no-store'}); if(state.ok) renderCart((await state.json()).cart);
    } catch(error) { announce(error.message); } finally { accept.disabled=false; } };
    decline.onclick=async()=>{ decline.disabled=true; try {
      const result=await post('meal-intent/review/decline',{review_id:review.review_id}); root.hidden=true; announce(result.message);
    } catch(error) { announce(error.message); } finally { decline.disabled=false; } };
    card.append(accept,decline); root.append(card); root.focus({preventScroll:true}); root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showMealBatchReview(review) {
    const root=$('proposal'); root.replaceChildren(node('h2','Review meal requirements')); root.hidden=false;
    const card=node('article',undefined,'card');
    if (review.witness) {
      const w=review.witness;
      const shared=review.scope==='order';
      const current=shared ? w.current_shared_budget_paise : w.current_slot_budget_paise;
      card.append(node('p',`${shared ? 'Shared food budget' : 'Meal '+review.slot_id}: ${money(current)} → ${money(w.sufficient_for_witness_paise)} (+${money(w.additional_for_witness_paise)}).`));
      card.append(node('p',`Verified witness food subtotal: ${money(w.verified_food_subtotal_paise)}. This amount is sufficient for that choice; a smaller increase may also work.`, 'fine'));
      card.append(node('p','Approving changes only this food budget. Your cart stays unchanged; a basket and checkout require separate approvals.','fine'));
    }
    const describe=slot => {
      const r=slot.requirements || {};
      return slot.id+': '+slot.quantity+' portion(s) · '+(r.diet || 'no extra diet')+' · required class: '+(r.required_kind || 'none')+
        ' · exclusions: '+((r.allergens || []).join(', ') || 'none')+
        ' · meal subtotal limit: '+(r.budget_paise == null ? 'none' : money(r.budget_paise))+
        ' · listed spice: '+(r.min_spice_level == null && r.max_spice_level == null ? 'none' : (r.min_spice_level ?? 1)+'–'+(r.max_spice_level ?? 5)+'/5')+
        (slot.dish_id ? ' · selected item: '+((review.selected_names || {})[slot.dish_id] || slot.dish_id) : '')+
        (slot.locked ? ' · locked' : '');
    };
    card.append(node('p','Current meals:'));
    if (!review.before.slots.length) card.append(node('p','None','fine'));
    for (const slot of review.before.slots) card.append(node('p',describe(slot),'fine'));
    card.append(node('p','Proposed meals:'));
    for (const slot of review.after.slots) card.append(node('p',describe(slot),'fine'));
    for (const item of review.after.draft_selection_impact || []) {
      const name=(review.selected_names || {})[item.dish_id] || item.dish_id;
      const outcome=item.status==='LOCKED_CONFLICT' ? 'stays locked and needs review' : 'will be cleared from this draft';
      card.append(node('p',item.slot_id+': '+name+' '+outcome+'. '+item.verification.reasons.join(', '),'fine'));
    }
    const draftBasket=review.after.draft_basket_verification;
    if (draftBasket && draftBasket.status!=='VERIFIED')
      card.append(node('p','The draft choices need review as a basket. '+draftBasket.reasons.join(', '),'fine'));
    card.append(node('p','Proposed order budget: '+(review.after.budget_paise == null ? 'profile default' : money(review.after.budget_paise))+
      ' · current-order exclusions: '+((review.after.request_allergens || []).join(', ') || 'none'),'fine'));
    if (review.after.impact) {
      const impact=review.after.impact;
      const labels={COMPATIBLE:'Your accepted basket meets these requirements.',
        REQUIRES_RECONCILIATION:'Your current basket needs a reviewed replacement before checkout.',
        LOCKED_CONFLICT:'A locked selection conflicts with these requirements. It will remain locked until you explicitly change it.',
        MISSING_INFORMATION:'Some catalog information is missing; the basket cannot be verified for checkout.'};
      card.append(node('p',labels[impact.status] || 'Your basket must be reviewed before checkout.'));
      for (const item of impact.assignments) {
        const name=(review.selected_names || {})[item.dish_id] || item.dish_id;
        card.append(node('p',item.slot_id+': '+name+' · '+(item.quantity_delta ? item.accepted_quantity+' → '+item.quantity : item.quantity)+' portion(s)'+(item.locked?' · locked':'')+
          ' · '+(item.verification.status==='VERIFIED'?'meets this meal’s requirements':'needs review: '+item.verification.reasons.join(', ')),'fine'));
      }
      card.append(node('p','Your current cart and assignments will be kept. Any replacement needs a separate approval.','fine'));
    }
    card.append(node('p','Profile restrictions remain active. This does not add dishes or place an order.','fine'));
    const accept=node('button','Apply meal requirements','primary'), decline=node('button','Keep current meals','secondary');
    accept.onclick=async()=>{accept.disabled=true;try {
      const result=await post('meal-intent/review/apply',{review_id:review.review_id}); root.hidden=true;
      announce(result.status==='OK'?(result.intent?.impact && result.intent.impact.status!=='COMPATIBLE' ?
        'Requirements saved. Your cart is unchanged; review a replacement before checkout.' :
        'Meal requirements saved. Search for dishes or request a basket.'):result.message);
      const state=await fetch('/api/genie/state',{cache:'no-store'}); if(state.ok) renderCart((await state.json()).cart);
    } catch(error){announce(error.message);} finally{accept.disabled=false;}};
    decline.onclick=async()=>{decline.disabled=true;try {const result=await post('meal-intent/review/decline',{review_id:review.review_id});root.hidden=true;announce(result.message);}
      catch(error){announce(error.message);} finally{decline.disabled=false;}};
    card.append(accept,decline);root.append(card);root.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showConversationalSpiceImpact(result) {
    const root=$('proposal');root.replaceChildren(node('h2','Choose a minimum spice level'));root.hidden=false;
    root.append(node('p',result.classification==='DECISION_CHANGING' ?
      'Your answer changes the verified choices in this search.' :
      'These answers give the same verified choices in this search; your explicit answer is still required.'));
    for (const outcome of result.outcomes || []) {
      const button=node('button',`Minimum ${outcome.minimum_spice} · ${outcome.verified_count} verified combinations`,'secondary');
      button.type='button';button.disabled=outcome.verified_count===0;
      button.onclick=async()=>{button.disabled=true;try {
        const review=await post('meal-intent/spice-impact/answer',{clarification_id:result.clarification_id,minimum_spice:outcome.minimum_spice});
        if (review.status!=='REVIEW_REQUIRED') {announce(review.message);return;}
        showMealBatchReview(review);
      } catch(error){announce(error.message);} finally {button.disabled=false;}};
      root.append(button);
    }
    root.append(node('p','These results cover only supplied choices. The requirement, basket, and checkout each need your approval.','fine'));
    root.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function saveCartReviewButton(proposal,kind,scope) {
    const save=node('button','Save this review for later','secondary');save.type='button';save.hidden=true;
    fetch('/api/genie/cart-review-checkpoints',{cache:'no-store'}).then(response=>{
      if(response.ok&&scope===currentCartScope)save.hidden=false;
    }).catch(()=>{});
    save.onclick=async()=>{save.disabled=true;try{
      if(scope!==currentCartScope)return;
      await post('cart-review-checkpoints',{kind,proposal_id:proposal.proposal_id});
      announce('Review saved. Resuming creates a fresh review and does not apply or approve a change.');
      void loadSavedCartReviews();
    }catch(error){announce(error.message || 'The review could not be saved.');}finally{save.disabled=false;}};
    return save;
  }

  function showConversationalRequirements(result) {
    const proposal=result?.proposals?.[0],review=proposal?.review,before=review?.before?.constraints,after=review?.snapshot?.constraints;
    if(!proposal||!before||!after){announce('The requirements could not be reviewed.');return;}
    const scope=currentCartScope,root=$('proposal'),card=node('article',undefined,'card');
    root.replaceChildren(node('h2','Review order requirements'));root.hidden=false;
    const line=(label,a,b)=>card.append(node('p',`${label}: ${a} → ${b}.`));
    const exclusions=values=>Array.isArray(values)&&values.length?values.join(', '):'none';
    const budget=value=>Number.isInteger(value)?money(value):'none';
    const spice=c=>c.min_spice_level==null&&c.max_spice_level==null?'none':`${c.min_spice_level??1}–${c.max_spice_level??5}/5`;
    line('Order diet',before.request_diet||'none',after.request_diet||'none');
    line('Order exclusions',exclusions(before.request_allergens),exclusions(after.request_allergens));
    line('Food subtotal limit',budget(before.budget_paise),budget(after.budget_paise));
    line('Per-dish limit',budget(before.per_item_budget_paise),budget(after.per_item_budget_paise));
    line('ETA limit',before.max_eta_minutes==null?'none':before.max_eta_minutes+' minutes',after.max_eta_minutes==null?'none':after.max_eta_minutes+' minutes');
    line('Listed spice range',spice(before),spice(after));
    card.append(node('p',result.applied_revision
      ? 'Apply the listed current-order changes. Your account preferences stay in force.'
      : 'Review the additional requirements for this order. Your account preferences stay in force.','fine'));
    if(review.snapshot.checkout_ready===false)card.append(node('p','The current cart needs attention under these requirements: '+(review.snapshot.review_reason||'verification unavailable')+'.','fine'));
    const accept=node('button','Apply order requirements','primary'),decline=node('button','Keep current requirements','secondary');accept.type=decline.type='button';
    accept.onclick=async()=>{accept.disabled=true;try{if(scope!==currentCartScope)return;
      const applied=await post('proposals/apply',{proposal_id:proposal.proposal_id});root.hidden=true;if(applied.cart)renderCart(applied.cart);
      if(applied.status==='UNKNOWN')showContractRecovery();announce(applied.message || (applied.status==='OK'?'Order requirements updated.':'The outcome was not confirmed.'));
    }catch(_){root.hidden=true;showContractRecovery();announce('The outcome could not be confirmed. Check the order change before retrying.');}finally{accept.disabled=false;}};
    decline.onclick=async()=>{decline.disabled=true;try{const result=await post('proposals/decline',{proposal_id:proposal.proposal_id});root.hidden=true;announce(result.message);}
      catch(_){announce('The review could not be declined. Check the order.');}finally{decline.disabled=false;}};
    card.append(accept,decline,saveCartReviewButton(proposal,'conversational_requirements',scope));root.append(card);accept.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showCompoundCartReview(result) {
    const proposal=result?.proposals?.[0],review=proposal?.review;
    if(!proposal || !Array.isArray(review?.before?.items) || !Array.isArray(review?.snapshot?.items)) {announce('The cart changes could not be reviewed.');return;}
    const scope=currentCartScope,root=$('proposal'),card=node('article',undefined,'card');
    root.replaceChildren(node('h2','Review all cart changes'));root.hidden=false;
    if(typeof result.request_text==='string')card.append(node('p',result.request_text,'fine'));
    if(Array.isArray(result.operations)&&result.operations.length){
      const edits=node('ol');
      for(const operation of result.operations){
        const effect=operation.negated?'Keep unchanged':operation.operation;
        const detail=operation.replacement?' → '+operation.replacement:operation.quantity!=null?' · '+operation.quantity+' portions':'';
        edits.append(node('li',effect+' · '+operation.target+detail));
      }
      card.append(edits,node('p','To revise a pending edit, send “Edit” and its number or dish name, then a colon and your correction.','fine'));
    }
    const before=new Map(review.before.items.map(item=>[item.dish_id,item])),after=new Map(review.snapshot.items.map(item=>[item.dish_id,item]));
    for(const id of new Set([...before.keys(),...after.keys()])) {
      const old=before.get(id),next=after.get(id),a=old?.quantity||0,b=next?.quantity||0;
      if(a!==b)card.append(node('p',`${(next||old).name}: ${a} → ${b} portions.`));
    }
    for(const [label,items] of [['Current cart',review.before.items],['Proposed cart',review.snapshot.items]]) {
      const section=node('section');section.append(node('strong',label));
      if(!items.length)section.append(node('p','Empty','fine'));
      for(const item of items)section.append(node('p',`${item.quantity} × ${item.name}${item.restaurant_name?' · '+item.restaurant_name:''}`,'fine'));
      card.append(section);
    }
    const oldLimits=review.before.constraints||{},newLimits=review.snapshot.constraints||{};
    const limits=[['budget_paise','Whole-order food budget',money],['per_item_budget_paise','Per-item budget',money],
      ['request_diet','Order diet',String],['request_allergens','Order exclusions',value=>(value||[]).join(', ')||'none'],
      ['max_eta_minutes','Maximum ETA (minutes)',String],['spice_required','Qualitative spice requirement',value=>value?'yes':'no'],['min_spice_level','Minimum spice',String],['max_spice_level','Maximum spice',String]];
    for(const [field,label,format] of limits){const before=oldLimits[field],after=newLimits[field];
      if(JSON.stringify(before)!==JSON.stringify(after))card.append(node('p',`${label}: ${before==null?'not set':format(before)} → ${after==null?'not set':format(after)}.`,'fine'));
      else if(after!=null)card.append(node('p',`${label}: ${format(after)} (unchanged).`,'fine'));}
    card.append(node('p',`Proposed food subtotal ${money(review.snapshot.total_paise)}. Profile restrictions remain in force. No checkout is authorized.`,'fine'));
    const accept=node('button','Apply all changes','primary'),decline=node('button','Keep cart unchanged','secondary');
    accept.type=decline.type='button';accept.onclick=async()=>{accept.disabled=true;try{
      if(scope!==currentCartScope)return;const applied=await post('proposals/apply',{proposal_id:proposal.proposal_id});root.hidden=true;
      if(applied.cart)renderCart(applied.cart);if(applied.status==='UNKNOWN')showContractRecovery();
      announce(applied.message || (applied.status==='OK'?'Cart updated.':'The changes were not confirmed.'));
    }catch(_){root.hidden=true;showContractRecovery();announce('The outcome could not be confirmed. Check the cart before retrying.');}finally{accept.disabled=false;}};
    decline.onclick=async()=>{decline.disabled=true;try{const response=await post('proposals/decline',{proposal_id:proposal.proposal_id});root.hidden=true;announce(response.message);}catch(_){announce('The review could not be declined.');}finally{decline.disabled=false;}};
    card.append(accept,decline);root.append(card);accept.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showConversationalCartEdit(result) {
    const proposal=result?.proposals?.[0],review=proposal?.review,change=review?.cart_change;
    if (!proposal || !change || !Array.isArray(review.before?.items) || !Array.isArray(review.snapshot?.items)) {
      announce('The cart change could not be reviewed.');return;
    }
    const scope=currentCartScope,root=$('proposal'),card=node('article',undefined,'card');
    const target=review.before.items.find(item=>item.dish_id===change.dish_id);
    if(!target){announce('The cart change could not be reviewed.');return;}
    root.replaceChildren(node('h2','Review cart change'));root.hidden=false;
    card.append(node('p',`${target.name}: ${change.before_quantity} → ${change.after_quantity} portions.`));
    card.append(node('p','Only this quantity or removal will change. Other selections and current requirements remain unchanged; no new requirements are added. No checkout is authorized.','fine'));
    const restrictions=review.snapshot.constraints;
    if(restrictions){const exclusions=[...new Set([...(restrictions.profile_allergens||[]),...(restrictions.request_allergens||[])])];
      card.append(node('p',`Current diet: ${restrictions.diet}${restrictions.request_diet?' · order diet: '+restrictions.request_diet:''}; exclusions: ${exclusions.join(', ')||'none specified'}.`,'fine'));}
    if(Number.isInteger(review.snapshot.total_paise))card.append(node('p','Proposed food subtotal '+money(review.snapshot.total_paise)+'.'));
    else card.append(node('p','The resulting cart still needs attention; its checkout total cannot be verified.','fine'));
    if(review.snapshot.review_reason)card.append(node('p',review.snapshot.review_reason,'fine'));
    const accept=node('button','Apply cart change','primary'),decline=node('button','Keep cart unchanged','secondary');
    accept.type=decline.type='button';accept.onclick=async()=>{accept.disabled=true;try{
      if(scope!==currentCartScope)return;
      const applied=await post('proposals/apply',{proposal_id:proposal.proposal_id});root.hidden=true;
      if(applied.cart)renderCart(applied.cart);
      if(applied.status==='UNKNOWN')showContractRecovery();
      announce(applied.message || (applied.status==='OK'?'Cart change applied.':'The cart change was not confirmed.'));
    }catch(_){root.hidden=true;showContractRecovery();announce('The outcome could not be confirmed. Check the order change before retrying.');}finally{accept.disabled=false;}};
    decline.onclick=async()=>{decline.disabled=true;try{const result=await post('proposals/decline',{proposal_id:proposal.proposal_id});root.hidden=true;announce(result.message);}
      catch(_){announce('The review could not be declined. Check the current cart.');}finally{decline.disabled=false;}};
    card.append(accept,decline,saveCartReviewButton(proposal,'cart_edit',scope));root.append(card);accept.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }
  function showTargetedReplacement(item) {
    if (!Number.isInteger(cart?.cart_version) || recoveryActive || contractUnresolved || cartEditUnknown) return;
    const version=cart.cart_version, scope=currentCartScope, root=$('proposal');
    root.replaceChildren(node('h2','Review a replacement for '+item.name));root.hidden=false;
    const form=node('form',undefined,'form-grid');
    const cheaper=node('input');cheaper.type='checkbox';const cheaperLabel=node('label',' Lower listed item price');cheaperLabel.prepend(cheaper);
    const milder=node('input');milder.type='checkbox';const milderLabel=node('label',' Lower listed spice level');milderLabel.prepend(milder);
    const cuisine=node('input');cuisine.maxLength=120;const cuisineLabel=node('label','Listed cuisine (optional) ');cuisineLabel.append(cuisine);
    const submit=node('button','Find verified choices','primary');submit.type='submit';
    form.append(cheaperLabel,milderLabel,cuisineLabel,node('p','Only saved profile and current-order requirements apply. Add any new restriction before searching. The complete basket is checked; nothing changes until you approve.','fine'),submit);
    form.onsubmit=async event=>{event.preventDefault();submit.disabled=true;try{
      const result=await post('cart/replacement-review',{target_dish_id:item.dish_id,expected_cart_version:version,
        lower_price:cheaper.checked,lower_spice:milder.checked,cuisine:cuisine.value.trim()});
      if(scope!==currentCartScope)return;
      await requestProposal('repair',null,null,false,{},result);
    }catch(error){announce(error.message);}finally{submit.disabled=false;}};
    root.append(form);root.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});
  }

  async function requestProposal(kind, slots, expectedCartVersion = null, boundedChoices = false, extra = {}, existingResult = null) {
    try {
      const result = existingResult || await post('proposals', {kind, slots, expected_cart_version:expectedCartVersion, ...extra});
      if (Number.isInteger(result.meal_revision)) extra = {...extra,meal_revision:result.meal_revision};
      if (kind === 'meal_repair' && result.discovery) {
        extra = {...extra, meal_candidates:result.discovery.slot_candidates};
        boundedChoices ||= result.discovery.truncated || !result.search_complete;
      }
      const root = $('proposal');
      root.replaceChildren(node('h2', kind === 'alternatives' ? 'Possible limit changes' : 'Review basket'));
      root.hidden = false;
      if (boundedChoices && (kind === 'meal_allocation' || kind === 'meal_repair'))
        root.append(node('p', 'Only a bounded subset of available dishes was considered; other options may exist.', 'fine'));
      if (kind === 'repair') root.append(node('p', 'Suggestions use available choices and current restrictions. Review every change before applying it; no order will be placed.' + (boundedChoices ? ' Only the first 19 available choices were considered.' : ''), 'fine'));
      if (kind === 'repair' && result.replacement_request) {
        const request=result.replacement_request, selected=(cart?.items||[]).find(item=>item.dish_id===request.target_dish_id);
        const filters=[request.lower_price?'lower listed price':null,request.lower_spice?'lower listed spice':null,request.cuisine?`cuisine ${request.cuisine}`:null].filter(Boolean);
        root.append(node('p',`Interpreted replacement: ${selected?.name || request.target_dish_id}; ${filters.length ? filters.join(', ') : 'no extra replacement filters'}. Check this interpretation before choosing. Only saved and current-order restrictions apply; add any new restriction before searching.`,'fine'));
      }
      if (kind === 'repair' && result.search_complete === false && result.proposals.length)
        root.append(node('p','The search was bounded; other eligible choices may exist.','fine'));
      if (kind === 'repair' && result.missing_evidence && result.proposals.length)
        root.append(node('p','Some catalog facts were unavailable; choices shown were independently checked.','fine'));
      if (kind === 'alternatives') root.append(node('p', 'Options use the last tool search and your saved cart limits. Matching is literal, not semantic.', 'fine'));
      if (!result.proposals.length) {
        const messages = {
          EXACT_MATCH: 'An item fits the saved cart limits. Search the menu again.',
          UNKNOWN: 'Available information or search limits are insufficient to establish an alternative.',
          INFEASIBLE: 'No basket fits the choices checked and your saved constraints.',
          NEEDS_USER_DECISION: 'A locked meal is unavailable or conflicts with your requirements. Review it and explicitly unlock it before requesting a replacement.',
          NO_ALTERNATIVE: 'No single whole-order budget or ETA change produced an eligible option. The per-dish limit was kept.',
        };
        root.append(node('p', result.message || messages[result.status] || 'No proposal is available.'));
        if (result.diagnosis?.status === 'SUBSET_MINIMAL_CONFLICT') {
          root.append(node('p', 'These meal requirements conflict with the other requirements among the supplied choices:', 'fine'));
          for (const id of result.diagnosis.conflict || []) {
            if (id==='order:budget_paise') { root.append(node('p','Shared food budget','fine')); continue; }
            const match=/^slot:(.*):(budget_paise|diet|allergens|required_kind|min_spice_level|max_spice_level)$/.exec(id);
            const labels={budget_paise:'food budget',diet:'dietary requirement',allergens:'allergen exclusions',required_kind:'dish class',min_spice_level:'minimum spice',max_spice_level:'maximum spice'};
            if (match) root.append(node('p', `Meal ${match[1]}: ${labels[match[2]]}`, 'fine'));
          }
          root.append(node('p', 'Account restrictions and locked selections remain protected. Any changes require review.', 'fine'));
          const conflicts=result.diagnosis.minimal_conflicts || [];
          if (conflicts.length>1) root.append(node('p', `${conflicts.length} distinct conflicts were found among these choices. Resolving one may leave another.`, 'fine'));
          if (conflicts.length && !result.diagnosis.conflict_enumeration_complete)
            root.append(node('p', 'The conflict search was limited; other conflicts may exist.', 'fine'));
          if (result.diagnosis.informational_counterfactuals?.length)
            root.append(node('p', 'A basket was verified with a listed meal budget removed; this is informational and does not change your requirements.', 'fine'));
          for (const witness of result.diagnosis.informational_counterfactuals || []) {
            if (Number.isInteger(witness.additional_for_witness_paise)) {
              root.append(node('p', `An additional ${money(witness.additional_for_witness_paise)} would cover this verified choice; a smaller increase may also work.`, 'fine'));
              const match=/^slot:(.*):budget_paise$/.exec(witness.hypothetical_removed_constraint || '');
              const budgetScope=witness.hypothetical_removed_constraint==='order:budget_paise' ? 'order' : match?.[1];
              if (budgetScope && extra.meal_candidates && Number.isInteger(extra.meal_revision)) {
                const review=node('button','Review this meal budget change','secondary');
                review.type='button';review.onclick=async()=>{review.disabled=true;try {
                  const proposal=await post('meal-intent/counterfactual/review',{expected_revision:extra.meal_revision,candidates:extra.meal_candidates,slot_id:budgetScope,scope:witness.hypothetical_removed_constraint==='order:budget_paise' ? 'order' : 'slot'});
                  showMealBatchReview(proposal);
                } catch(error){announce(error.message);} finally {review.disabled=false;}};
                root.append(review);
              }
            }
          }
        }
        const conflictLabels = {budget:'Some choices exceed a saved budget.', eta_limit:'Some choices exceed the ETA limit.',
          eta_unknown:'Some choices lack an ETA estimate.', restaurant_intersection:'Some choices are from different restaurants.',
          availability:'Some choices are unavailable.', diet_or_allergen:'Some choices conflict with restrictions or lack required dietary facts.',
          spice:'Some choices do not satisfy the listed spice requirement.'};
        for (const [reason, count] of Object.entries(result.conflicts || {})) {
          if (conflictLabels[reason]) root.append(node('p', `${conflictLabels[reason]} (${count} checked)`, 'fine'));
        }
        if (result.missing_evidence) root.append(node('p', 'Some required catalog facts are unknown.', 'fine'));
        if (!result.search_complete) root.append(node('p', 'The search did not cover every candidate combination.', 'fine'));
        root.focus({preventScroll:true});
        root.scrollIntoView({behavior:'instant',block:'start'});
        return;
      }
      if ((kind==='meal_allocation' || kind==='meal_repair') && result.proposals.length>1 && extra.meal_candidates) {
        const compared=result.proposals.slice(0,3).filter(p=>p.review?.meal_assignment && Array.isArray(p.review.snapshot?.items));
        const assignments=compared.map(p=>p.review.meal_assignment), dishes=new Map(), restaurants=new Map();
        for (const proposal of compared) for (const item of proposal.review.snapshot.items) {
          if (item.dish_id) dishes.set(item.dish_id,item.name || item.dish_id);
          if (item.restaurant_id) restaurants.set(item.restaurant_id,item.restaurant_name || item.restaurant_id);
        }
        if (assignments.length>1 && dishes.size) {
          const panel=node('details'); panel.append(node('summary','Compare choices under hypotheticals'));
          panel.append(node('p','Compare up to three explicit scenarios across these verified choices. This does not change your cart or approve an order.','fine'));
          const form=node('form',undefined,'form-grid'), rows=node('div'), entries=[];
          const add=node('button','Add another scenario','secondary');add.type='button';
          const addRow=()=>{
            if (entries.length>=3) return;
            const row=node('fieldset'), legend=node('legend','Hypothetical scenario');row.append(legend);
            const kindLabel=node('label','Scenario '), kindInput=node('select');
            for (const [value,label] of [['DISH_UNAVAILABLE','Dish unavailable'],['DISH_PRICE_INCREASE','Dish price increase'],['RESTAURANT_UNAVAILABLE','Restaurant closed']]) {
              const option=node('option',label);option.value=value;kindInput.append(option);
            }
            kindLabel.append(kindInput);row.append(kindLabel);
            const targetLabel=node('label','Affected selection '), target=node('select');targetLabel.append(target);row.append(targetLabel);
            const amountLabel=node('label','Price increase ₹ '), amount=node('input');amount.type='number';amount.min='0.01';amount.max='1000000';amount.step='0.01';amount.inputMode='decimal';amountLabel.append(amount);row.append(amountLabel);
            const refresh=()=>{target.replaceChildren();const options=kindInput.value==='RESTAURANT_UNAVAILABLE' ? restaurants : dishes;
              for (const [id,name] of options) {const option=node('option',`${name} (${id})`);option.value=id;target.append(option);}
              amountLabel.hidden=kindInput.value!=='DISH_PRICE_INCREASE';amount.required=!amountLabel.hidden;};
            kindInput.onchange=refresh;refresh();
            const remove=node('button','Remove scenario','secondary');remove.type='button';remove.onclick=()=>{
              const index=entries.findIndex(x=>x.row===row);if(index>=0)entries.splice(index,1);row.remove();add.disabled=false;
            };row.append(remove);entries.push({row,kindInput,target,amount});rows.append(row);add.disabled=entries.length>=3;
          };
          add.onclick=addRow;addRow();form.append(rows,add);
          const submit=node('button','Compare verified choices','secondary');submit.type='submit';form.append(submit);
          const output=node('div');output.setAttribute('aria-live','polite');form.append(output);
          form.onsubmit=async event=>{
            event.preventDefault();if(!entries.length){announce('Add at least one scenario.');return;}
            const scenarios=[],seen=new Set();
            for(const entry of entries){
              const type=entry.kindInput.value,id=entry.target.value;if(!id){announce('Choose an affected selection.');return;}
              const spec={type};if(type==='RESTAURANT_UNAVAILABLE')spec.restaurant_id=id;else spec.dish_id=id;
              if(type==='DISH_PRICE_INCREASE'){
                const match=/^(\d{1,7})(?:\.(\d{1,2}))?$/.exec(entry.amount.value.trim());
                if(!match){announce('Enter a positive price increase with at most two decimal places.');return;}
                const paise=Number(match[1])*100+Number((match[2] || '').padEnd(2,'0'));
                if(!Number.isSafeInteger(paise)||paise<=0||paise>100000000){announce('Enter a price increase between ₹0.01 and ₹10,00,000.');return;}
                spec.increase_paise=paise;
              }
              const key=JSON.stringify(spec);if(seen.has(key)){announce('Choose distinct scenarios.');return;}seen.add(key);scenarios.push(spec);
            }
            submit.disabled=true;output.replaceChildren();
            try {
              const evidence=await post('meal-intent/repairability/compare',{expected_revision:extra.meal_revision,
                candidates:extra.meal_candidates,assignments,scenarios});
              if(evidence.actionable!==false || !Array.isArray(evidence.baskets))throw Error('Comparison could not be verified.');
              const labels={NO_REPAIR_NEEDED:'no repair needed',VERIFIED_REPAIR:'verified repair',LOCKED_CUSTOMER_INTERVENTION_REQUIRED:'locked selection requires your intervention',NO_VERIFIED_REPAIR:'no verified repair in these choices',UNKNOWN_OR_INCOMPLETE:'unknown or incomplete'};
              evidence.baskets.forEach((basket,index)=>{
                const group=node('section');group.append(node('strong',`Choice ${index+1} · current food subtotal ${money(basket.initial_subtotal_paise)}`));
                basket.scenarios.forEach((item,i)=>{
                  let line=`Scenario ${i+1}: ${item.applies_to_basket ? (labels[item.status] || 'outcome unavailable') : 'does not affect this basket'}`;
                  if(Number.isInteger(item.preserved_portions))line+=` · ${item.preserved_portions} portions preserved`;
                  if(Number.isInteger(item.food_subtotal_delta_paise))line+=` · food subtotal change ${money(item.food_subtotal_delta_paise)}`;
                  if(item.search_complete===false)line+=' · search incomplete';group.append(node('p',line+'.','fine'));
                });
                if(evidence.ranking_status==='PARETO_WITHIN_COMPARED_SET')group.append(node('p',`Verified coverage ${basket.verified_coverage}/${basket.applicable_scenarios}; ${basket.nondominated_in_compared_set ? 'a cost and coverage trade-off' : 'another compared choice dominates on cost and coverage'}.`,'fine'));
                output.append(group);
              });
              output.append(node('p',evidence.ranking_status==='PARETO_WITHIN_COMPARED_SET' ? 'Trade-offs are limited to these choices and scenarios.' : 'Not ranked: applicability differs or evidence is incomplete.','fine'));
              output.append(node('p','Hypothetical only; no probabilities, global optimum, cart change or approval are implied.','fine'));
              announce('Hypothetical comparison complete; your cart is unchanged.');
            } catch(error){announce(error.message || 'Comparison could not be completed.');}
            finally{submit.disabled=false;}
          };
          panel.append(form);root.append(panel);
        }
      }
      for (const proposal of result.proposals) {
        const card = node('article', undefined, 'card');
        const review = proposal.review;
        if ((kind==='meal_allocation' || kind==='meal_repair') && review.meal_assignment && extra.meal_candidates) {
          const scenario=node('button','Explore hypothetical dish loss','secondary');scenario.type='button';
          scenario.onclick=async()=>{scenario.disabled=true;try {
            const evidence=await post('meal-intent/repairability',{expected_revision:extra.meal_revision,
              candidates:extra.meal_candidates,assignment:review.meal_assignment});
            const details=node('details');details.open=true;details.append(node('summary','Hypothetical replacement evidence'));
            details.append(node('p','These are simulated dish losses, not live predictions. Results cover only supplied choices.','fine'));
            for(const item of evidence.scenarios) {
              const label=item.status==='NO_REPAIR_NEEDED' ? `no replacement needed, food subtotal change ${money(item.food_subtotal_delta_paise)}` : item.status==='VERIFIED_REPAIR' ? `verified replacement, ${item.preserved_portions} portions kept, food subtotal change ${money(item.food_subtotal_delta_paise)}` :
                item.status==='LOCKED_CUSTOMER_INTERVENTION_REQUIRED' ? 'locked selection requires your review' : 'no verified replacement established';
              details.append(node('p',`${item.dish_id}: ${label}.`,'fine'));
            }
            if (!evidence.scenario_set_complete)details.append(node('p','Only the first three distinct selected dishes were considered.','fine'));
            card.append(details);scenario.remove();
          } catch(error){announce(error.message);} finally{scenario.disabled=false;}};
          card.append(scenario);
          const listed=Array.isArray(review.snapshot?.items) ? review.snapshot.items : [];
          if (listed.length) {
            const form=node('form',undefined,'form-grid'), heading=node('strong','Explore another hypothetical'); form.append(heading);
            const typeLabel=node('label','Scenario '), type=node('select');
            for (const [value,label] of [['DISH_UNAVAILABLE','Dish unavailable'],['DISH_PRICE_INCREASE','Dish price increase'],['RESTAURANT_UNAVAILABLE','Restaurant closed']]) {
              const option=node('option',label); option.value=value; type.append(option);
            }
            typeLabel.append(type); form.append(typeLabel);
            const targetLabel=node('label','Affected selection '), target=node('select'); targetLabel.append(target); form.append(targetLabel);
            const increaseLabel=node('label','Price increase ₹ '), increase=node('input');
            increase.type='number'; increase.min='0.01'; increase.max='1000000'; increase.step='0.01'; increase.inputMode='decimal';
            increaseLabel.append(increase); form.append(increaseLabel);
            const refreshTargets=()=>{
              target.replaceChildren(); const restaurants=type.value==='RESTAURANT_UNAVAILABLE', seen=new Set();
              for (const item of listed) {
                const id=restaurants ? item.restaurant_id : item.dish_id, label=restaurants ? item.restaurant_name : item.name;
                if (typeof id!=='string' || !id || seen.has(id)) continue;
                seen.add(id); const option=node('option',label || id); option.value=id; target.append(option);
              }
              increaseLabel.hidden=type.value!=='DISH_PRICE_INCREASE'; increase.required=!increaseLabel.hidden;
            };
            type.onchange=refreshTargets; refreshTargets();
            const submit=node('button','Check hypothetical','secondary'); submit.type='submit'; form.append(submit);
            const output=node('div'); output.setAttribute('aria-live','polite'); form.append(output);
            form.append(node('p','A hypothetical only: no cart change or order is made. Results cover the supplied choices.','fine'));
            form.onsubmit=async event=>{
              event.preventDefault(); if (!target.value) { announce('No eligible selection is available for that scenario.'); return; }
              const spec={type:type.value};
              if (type.value==='RESTAURANT_UNAVAILABLE') spec.restaurant_id=target.value; else spec.dish_id=target.value;
              if (type.value==='DISH_PRICE_INCREASE') {
                const match=/^(\d{1,7})(?:\.(\d{1,2}))?$/.exec(increase.value.trim());
                if (!match) { announce('Enter a positive price increase with at most two decimal places.'); return; }
                const paise=Number(match[1])*100+Number((match[2] || '').padEnd(2,'0'));
                if (!Number.isSafeInteger(paise) || paise<=0 || paise>100000000) { announce('Enter a price increase between ₹0.01 and ₹10,00,000.'); return; }
                spec.increase_paise=paise;
              }
              submit.disabled=true; output.replaceChildren();
              try {
                const result=await post('meal-intent/repairability',{expected_revision:extra.meal_revision,
                  candidates:extra.meal_candidates,assignment:review.meal_assignment,scenarios:[spec]});
                const outcome=result.scenarios?.[0]; if (!outcome) throw Error('No hypothetical result was established.');
                const status={NO_REPAIR_NEEDED:'The current basket remains verified.',VERIFIED_REPAIR:'A replacement was verified among the supplied choices.',
                  LOCKED_CUSTOMER_INTERVENTION_REQUIRED:'A locked selection needs your review.',
                  UNKNOWN_OR_INCOMPLETE:'A verified outcome could not be established.'};
                output.append(node('p',status[outcome.status] || 'No verified replacement was established.','fine'));
                if (Number.isInteger(outcome.food_subtotal_delta_paise)) output.append(node('p','Food subtotal change: '+money(outcome.food_subtotal_delta_paise)+'.','fine'));
                if (Number.isInteger(outcome.preserved_portions)) output.append(node('p','Portions preserved: '+outcome.preserved_portions+'.','fine'));
                if (outcome.search_complete===false) output.append(node('p','The replacement search was incomplete.','fine'));
                announce('Hypothetical checked; your cart is unchanged.');
              } catch(error) { announce(error.message || 'The hypothetical could not be checked.'); }
              finally { submit.disabled=false; }
            };
            card.append(form);
          }
        }
        if ((kind==='meal_allocation' || kind==='meal_repair') && review.meal_assignment && Number.isInteger(extra.meal_revision)) {
          const evidence=node('button','Check decision evidence','secondary');evidence.type='button';
          evidence.onclick=async()=>{evidence.disabled=true;try {
            const receipt=await post('meal-intent/receipt',{expected_revision:extra.meal_revision,assignment:review.meal_assignment});
            const details=node('details');details.open=true;details.append(node('summary','Decision evidence'));
            details.append(node('p',`Captured requirements and listed catalog facts: ${receipt.verification.status.replaceAll('_',' ').toLowerCase()}. State: ${(receipt.verification.freshness || 'unavailable').toLowerCase()}.`,'fine'));
            details.append(node('p',decisionExecutionText(receipt.verification),'fine'));
            details.append(node('p','Save this decision reference to retrieve the evidence later:','fine'),node('code',receipt.receipt_id,'receipt-reference'));
            details.append(node('p','This unsigned evidence does not establish authenticity or approve a basket or order.','fine'));
            const open=node('button','Open saved-evidence search','secondary'); open.type='button';
            open.onclick=()=>{ $('receipt-id').value=receipt.receipt_id; $('receipt-recovery').open=true; $('receipt-id').focus(); };
            details.append(open);
            card.append(details);evidence.remove();
          } catch(error){announce(error.message);} finally{evidence.disabled=false;}};
          card.append(evidence);
        }
        if ((kind === 'meal_allocation' || kind === 'meal_repair') && review.slot_impact) {
          if (kind === 'meal_repair' && Array.isArray(review.objectives)) {
            const labels={existing_bounded_repair:'Current repair ranking',maximum_preserved_quantities:'Most portions preserved among choices checked',
              fewest_changed_assignments:'Fewest meal changes among choices checked',lowest_known_subtotal:'Lowest listed subtotal among choices checked',
              nondominated_in_checked_space:'A trade-off not dominated by another verified choice checked'};
            for (const objective of review.objectives) if (labels[objective]) card.append(node('p',labels[objective],'fine'));
            if (Number.isInteger(review.preserved_quantities)) card.append(node('p',`Preserved portions: ${review.preserved_quantities} · meals kept: ${review.preserved_assignments} · meals changed: ${review.changed_assignments}`, 'fine'));
            if (Number.isInteger(review.snapshot?.total_paise)) card.append(node('p','Verified food subtotal: '+money(review.snapshot.total_paise),'fine'));
            if (Number.isInteger(review.snapshot?.constraints?.budget_paise) && Number.isInteger(review.snapshot?.total_paise))
              card.append(node('p','Remaining food budget: '+money(review.snapshot.constraints.budget_paise-review.snapshot.total_paise),'fine'));
            if (review.verification?.status === 'VERIFIED') card.append(node('p','The complete basket passed the current requirement checks.','fine'));
            if (Number.isInteger(review.impact?.listed_subtotal_delta_paise)) card.append(node('p','Listed subtotal change: '+money(review.impact.listed_subtotal_delta_paise),'fine'));
            if (Number.isInteger(review.eta_change_minutes)) card.append(node('p','Estimated timing change: '+review.eta_change_minutes+' minutes.','fine'));
            if (!review.search_complete) card.append(node('p','The search did not cover all combinations of the supplied choices.','fine'));
            card.append(node('p','Trade-offs are limited to supplied choices; other menu options may exist.','fine'));
            if (review.pareto_returned_truncated) card.append(node('p','Only part of the discovered trade-off set is shown.','fine'));
            if (review.solver_contract) {
              const solver=review.solver_contract;
              const details=node('details');
              details.append(node('summary','Search and verification details'));
              details.append(node('p',`Strategy: ${solver.solver_mode}. Checked ${solver.explored_combinations} of ${solver.declared_search_space} supplied combinations; ${solver.pruned_combinations} were ruled out by the known food budget. Catalog coverage is not complete.`,'fine'));
              details.append(node('p',`Search: ${solver.search_complete ? 'complete for supplied choices' : 'limited'}. Trade-off set: ${solver.pareto_completeness}. Verification: ${review.verification?.status || 'not recorded'}.`,'fine'));
              card.append(details);
            }

          }
          const names = new Map([...review.before.items, ...review.snapshot.items].map(item => [item.dish_id,item.name]));
          const repairReason={availability:'listing unavailable',dish_missing:'listing missing',
            dish_identity_ambiguous:'listing identity unclear',slot_budget:'meal budget exceeded',
            per_item_budget:'per-item budget exceeded',spice:'spice limit not met',
            DIET_MISMATCH:'diet requirement not met',JAIN_NOT_CONFIRMED:'Jain suitability unconfirmed',
            ALLERGEN_MATCH:'listed allergen conflicts with restrictions',ALLERGEN_DATA_UNKNOWN:'allergen information missing',
            eta_limit:'delivery estimate exceeds the limit',eta_unknown:'delivery estimate unavailable'};
          for (const slot of review.slot_impact) {
            const old = names.get(slot.before) || (slot.before ? 'Previous selection' : 'None');
            const next = names.get(slot.after) || (slot.after ? 'Selected dish' : 'Removed');
            const portions=slot.quantity_delta ? `${slot.before_quantity} → ${slot.quantity}` : String(slot.quantity);
            const issues=(slot.before_check?.reasons || []).map(reason=>repairReason[reason]).filter(Boolean);
            const why=issues.length ? ` · Previous selection: ${issues.join(', ')}` : '';
            card.append(node('p', `${slot.slot_id}: ${old} → ${next} · ${portions} portion(s)${slot.locked ? ' · locked' : ''}${why}`, 'fine'));
          }
          card.append(node('p', 'Food subtotal only; fees and taxes are not modelled. Applying this basket requires your approval.', 'fine'));
        }
        if (kind === 'repair' && review.impact) {
          const impact = review.impact;
          const preserved = impact.changes.reduce((sum, item) => sum + item.preserved_quantity, 0);
          card.append(node('p', `Preserved portions: ${preserved} · ${impact.search_checked} candidate baskets checked.`, 'fine'));
          const oldNames=new Map(review.before.items.map(item=>[item.dish_id,item.name]));
          for (const item of impact.individual_checks || []) {
            const label=item.status==='VERIFIED' ? 'meets individual checks' : item.status==='UNKNOWN' ? 'needs information' : 'conflicts with an order requirement';
            card.append(node('p',(oldNames.get(item.dish_id) || 'Previous item')+': '+label+' ('+item.quantity+' portion(s)).','fine'));
          }
          if (impact.whole_cart_status==='REQUIRES_REVIEW') card.append(node('p','Individual checks do not establish whether the whole cart meets shared limits.','fine'));
          if (Number.isInteger(impact.listed_subtotal_delta_paise)) card.append(node('p','Listed food subtotal change: '+money(impact.listed_subtotal_delta_paise)+'.','fine'));
          card.append(node('p', 'Food subtotal only; fees and taxes are not modelled. Applying this change requires your approval.', 'fine'));
        }
        const unchanged = kind === 'repair' && JSON.stringify(review.before.items.map(item => [item.dish_id, item.quantity]).sort()) ===
          JSON.stringify(review.snapshot.items.map(item => [item.dish_id, item.quantity]).sort());
        if (kind === 'alternatives') {
          const option = review.candidate;
          const isBudget = option.limit === 'budget_paise';
          const intent = review.intent || {};
          if (intent.query) card.append(node('p', 'Search: ' + intent.query, 'fine'));
          if (intent.food_query) card.append(node('p', 'Dish name contains: ' + intent.food_query, 'fine'));
          if (intent.restaurant_query) card.append(node('p', 'Restaurant name contains: ' + intent.restaurant_query, 'fine'));
          if (intent.cuisine) card.append(node('p', 'Cuisine: ' + intent.cuisine, 'fine'));
          const matchLabels = {
            dish: 'The search matched the dish name.',
            restaurant: 'The search matched the restaurant name.',
            both: 'The search matched both restaurant and dish names.',
            combined: 'The search matched across the restaurant and dish names.',
          };
          if (matchLabels[option.query_match]) card.append(node('p', matchLabels[option.query_match], 'fine'));
          card.append(node('p', 'One possible option: ' + option.name + ' · ' + option.restaurant_name),
            node('p', (isBudget ? 'Order budget ' : 'ETA limit ') +
              (isBudget ? money(option.current) : option.current + ' min') + ' → ' +
              (isBudget ? money(option.proposed) : option.proposed + ' min')),
            node('p', 'Candidate total with ' + option.quantity + ' additional portion' +
              (option.quantity === 1 ? '' : 's') + ': ' + money(option.total_paise) +
              ' · ' + (option.eta_minutes == null ? 'ETA unknown' : 'Demo ETA ' + option.eta_minutes + ' min'), 'fine'));
        } else {
          if (unchanged) card.append(node('p', 'Your current cart still meets the checked restrictions. No replacement is needed.'));
          card.append(node('p', kind === 'repair' && review.minimum_change_proven ?
            'Fewest quantity changes among the choices checked.' : 'A feasible basket for the selected choices.'));
          const before = review.before;
          const previous = before.items.length ? before.items.map(item => item.quantity + ' × ' + item.name).join(', ') : 'Empty cart';
          card.append(node('p', 'Current cart: ' + previous + ' · ' + (before.total_paise == null ? 'checkout total unavailable' : money(before.total_paise))));
          if (before.review_reason) card.append(node('p', 'Why the cart needs attention: ' + before.review_reason, 'fine'));
          card.append(node('p', 'Proposed cart:'));
          for (const item of review.snapshot.items) {
            card.append(node('p', item.quantity + ' × ' + item.name + ' · ' + money(item.unit_price_paise) + ' each'));
          }
          card.append(node('strong', 'Modelled total ' + money(review.snapshot.total_paise)));
          const restrictions = review.snapshot.constraints;
          card.append(node('p', 'Checked with profile diet ' + restrictions.diet +
            (restrictions.request_diet ? ' and this-order diet ' + restrictions.request_diet : '') +
            '; exclusions: ' + ([...new Set(restrictions.profile_allergens.concat(restrictions.request_allergens))].join(', ') || 'none specified') +
            '; order budget ' + money(restrictions.budget_paise) +
            (restrictions.per_item_budget_paise == null ? '' : '; per dish ' + money(restrictions.per_item_budget_paise)) +
            (restrictions.max_eta_minutes == null ? '' : '; ETA limit ' + restrictions.max_eta_minutes + ' min') +
            (restrictions.min_spice_level == null && restrictions.max_spice_level == null ? '' : '; listed spice ' + (restrictions.min_spice_level ?? '1') + '–' + (restrictions.max_spice_level ?? '5') + '/5') +
            '. ' + (review.snapshot.eta_minutes == null ? 'ETA is unknown.' : 'Demo ETA: ' + review.snapshot.eta_minutes + ' min.'), 'fine'));
          if (kind === 'repair') {
            const oldItems = new Map(before.items.map(item => [item.dish_id, item]));
            const newItems = new Map(review.snapshot.items.map(item => [item.dish_id, item]));
            for (const evidence of review.repair_evidence || []) {
              const replacement = newItems.get(evidence.replacement_dish_id);
              const original = oldItems.get(evidence.original_dish_id);
              const facts = [];
              if (evidence.shared_words.length) facts.push('names share the word' + (evidence.shared_words.length === 1 ? ' ' : 's ') + evidence.shared_words.join(', ') + ' (literal only)');
              else facts.push('food similarity could not be established from the names');
              if (evidence.same_restaurant) facts.push('same restaurant');
              else if (evidence.same_cuisine) facts.push('same listed cuisine');
              if (Number.isInteger(evidence.original_spice_level) && Number.isInteger(evidence.replacement_spice_level)) facts.push('listed spice ' + evidence.original_spice_level + '/5 → ' + evidence.replacement_spice_level + '/5');
              if (evidence.unit_price_change_paise != null) {
                const delta = evidence.unit_price_change_paise;
                facts.push('current menu unit price ' + (delta > 0 ? '+' : delta < 0 ? '−' : '') + money(Math.abs(delta)) + ' compared with the original');
              }
              card.append(node('p', (replacement?.name || 'Replacement') + (original ? ' compared with ' + original.name : '') + ': ' + facts.join('; ') + '. This does not establish ingredients' + (Number.isInteger(evidence.original_spice_level) && Number.isInteger(evidence.replacement_spice_level) ? '.' : ' or spice.') , 'fine'));
            }
            for (const id of new Set([...oldItems.keys(), ...newItems.keys()])) {
              const oldItem = oldItems.get(id);
              const newItem = newItems.get(id);
              const oldQuantity = oldItem?.quantity || 0;
              const newQuantity = newItem?.quantity || 0;
              if (oldQuantity !== newQuantity) {
                card.append(node('p', (newItem || oldItem).name + ': ' + oldQuantity + ' → ' + newQuantity, 'fine'));
              }
            }
            if (before.total_paise != null) {
              const difference = review.snapshot.total_paise - before.total_paise;
              card.append(node('p', 'Total change: ' + (difference > 0 ? '+' : difference < 0 ? '−' : '') + money(Math.abs(difference)), 'fine'));
            } else if (before.listed_subtotal_paise != null) {
              const difference = review.snapshot.total_paise - before.listed_subtotal_paise;
              card.append(node('p', 'Current listed item subtotal: ' + money(before.listed_subtotal_paise) + ' (not a checkout quote). Proposed item total compared with current listings: ' + (difference > 0 ? '+' : difference < 0 ? '−' : '') + money(Math.abs(difference)) + '. The earlier price is not known.', 'fine'));
            } else {
              card.append(node('p', 'Previous total unavailable, so the price change cannot be calculated.', 'fine'));
            }
          }
          if (!review.search_complete) card.append(node('p', 'Search was incomplete; this is not an optimality claim.', 'fine'));
        }
        card.append(node('p', 'Development catalog. Fees and taxes are not modelled. Kitchen cross-contact cannot be ruled out.', 'fine'));
        const approve = node('button', kind === 'alternatives' ? 'Accept this limit change' : 'Replace cart with this basket', 'primary');
        approve.onclick = async () => {
          const decisionScope=currentCartScope;
          approve.disabled = true;
          try {
            const applied = await post('proposals/apply', {proposal_id: proposal.proposal_id});
            if (applied.cart) renderCart(applied.cart);
            root.hidden = true;
            $('preview').hidden = true;
            announce(applied.status === 'OK' ? (kind === 'alternatives' ? 'Limit changed. No item was added. Review a fresh preview before ordering.' : 'Cart updated. Review a fresh preview before ordering.') : applied.message);
            if (applied.status==='OK' && decisionScope===currentCartScope && (kind==='meal_allocation' || kind==='meal_repair')
                && review.meal_assignment && Number.isInteger(extra.meal_revision)) {
              const saved=$('receipt-result'), save=node('button','Save applied meal evidence','secondary');
              save.type='button';
              save.onclick=async()=>{
                if (decisionScope!==currentCartScope) return;
                save.disabled=true;
                try {
                  const receipt=await post('meal-intent/receipt',{expected_revision:extra.meal_revision,assignment:review.meal_assignment});
                  if (decisionScope!==currentCartScope || !save.isConnected) return;
                  $('receipt-id').value=receipt.receipt_id;
                  saved.replaceChildren(node('p',decisionExecutionText(receipt.verification),'fine'),
                    node('code',receipt.receipt_id,'receipt-reference'));
                } catch (error) { announce(error.message); }
                finally { save.disabled=false; }
              };
              saved.replaceChildren(save);
              $('receipt-recovery').open=true;
            }
          } catch (error) {
            root.hidden = true;
            announce(error.message);
          } finally { approve.disabled = false; }
        };
        const decline = node('button', 'Not now', 'secondary');
        decline.onclick = async () => {
          decline.disabled = true;
          try {
            const result = await post('proposals/decline', {proposal_id: proposal.proposal_id});
            root.hidden = true;
            announce(result.message);
          } catch (error) {
            root.hidden = true;
            announce(error.message);
          } finally { decline.disabled = false; }
        };
        if (!unchanged) card.append(approve);
        card.append(decline);
        if(kind==='repair' && review.targeted_replacement)card.append(saveCartReviewButton(proposal,'targeted_repair',currentCartScope));
        root.append(card);
      }
      root.focus({preventScroll:true});
      root.scrollIntoView({behavior:'instant',block:'start'});
    } catch (error) { announce(error.message); }
  }

  $('repair-cart').onclick = async () => {
    const button = $('repair-cart'); button.disabled = true;
    try {
      const result = await post('repair-choices');
      if (result.status !== 'OK') { announce(result.message); return; }
      const ids = result.choices.map(choice => choice.id);
      const slots = result.items.flatMap(item => Array.from({length:item.quantity}, () => [...new Set([item.dish_id, ...ids])]));
      await requestProposal('repair', slots, result.cart_version, result.choices_truncated);
    } catch (error) { announce(error.message); }
    finally { if (cart) renderCart(cart); }
  };

  async function updateFavorite(dishId, removeOnly=false) {
    const scope=currentCartScope;
    if (!scope || typeof dishId!=='string' || !dishId) throw Error('Sign in and select a listed dish first.');
    const response=await fetch('/api/genie/preferences',{cache:'no-store'});
    if(!response.ok)throw Error('Sign in to manage preferences.');
    const saved=await response.json();
    if(scope!==currentCartScope || !Array.isArray(saved.favorite_dish_ids) || !Number.isInteger(saved.revision)) throw Error('Preferences unavailable; load them again.');
    if(saved.expired)throw Error('Saved preferences have expired. Load and update them before changing favorites.');
    const exists=saved.favorite_dish_ids.includes(dishId);
    if(removeOnly && !exists){announce('That favorite has already been removed.');return;}
    const next=exists?saved.favorite_dish_ids.filter(id=>id!==dishId):removeOnly?saved.favorite_dish_ids:[...saved.favorite_dish_ids,dishId];
    if(next.length>20)throw Error('Remove a favorite before adding another.');
    await post('preferences',{expected_revision:saved.revision,enabled:saved.enabled,cuisines:saved.cuisines,
      preferred_spice:saved.preferred_spice,preferred_budget_paise:saved.preferred_budget_paise,
      expires_at:saved.expires_at,favorite_dish_ids:next});
    preferenceRevision=null;preferenceScope=null;
    if(scope!==currentCartScope)return;
    announce((exists?'Favorite removed.':'Favorite saved.')+(saved.enabled?'':' Preference ranking is currently disabled.'));
  }

  function recommendations(data) {
    const root = $('recommendations');
    root.replaceChildren();
    const clarification = data.grounded_evidence?.request_intelligence?.clarification || data.clarification;
    if (clarification?.status === 'MANDATORY' && clarification.question) {
      root.append(node('p', 'Before selecting: ' + clarification.question, 'fine'));
    }
    const contextId = data.grounded_evidence?.context_id || data.clarification_context;
    if (clarification?.reason === 'quantity_provenance' && contextId && clarification.clarification_id) {
      const form=node('form');
      const label=node('label','Portions');
      const input=node('input'); input.type='number'; input.min='1'; input.max='20'; input.step='1'; input.value='1'; input.required=true;
      label.append(input); const confirm=node('button','Confirm portions'); confirm.type='submit'; form.append(label,confirm);
      form.onsubmit=async event=>{
        event.preventDefault(); const quantity=Number(input.value);
        if (!Number.isInteger(quantity) || quantity<1 || quantity>20) { announce('Enter between 1 and 20 portions.'); return; }
        confirm.disabled=true;
        try {
          const result=await post('recommendations/clarification/quantity',{
            context_id:contextId,request_id:clarification.request_id,
            expected_revision:clarification.expected_revision,clarification_id:clarification.clarification_id,quantity});
          if (result.status !== 'OK') throw Error('This request has changed or expired. Please search again.');
          groundedRecommendations(result); announce('Portions confirmed. Review the updated results.');
        } catch(error) { announce(error.message); confirm.disabled=false; }
      };
      root.append(form);
    }
    const evidence=data.grounded_evidence;
    if(evidence?.saved_review)root.append(node('p',evidence.saved_review.status==='SAVED'?'A read-only review was saved temporarily.':'This review could not be saved for later.','fine'));
    if (evidence?.request_id && currentCartScope) {
      try { localStorage.setItem(requestMarker(),evidence.request_id); } catch (_) { /* Optional recovery only. */ }
      const scope=currentCartScope, refine=node('button','Refine this search','secondary'); refine.type='button';
      refine.onclick=async()=>{refine.disabled=true; const opened=await restoreRequestDraft(true,evidence.request_id);
        if (scope!==currentCartScope) return;
        if (opened) announce('Search editor opened. Your cart is unchanged.');
        else { refine.disabled=false; announce('Could not open this search. Please search again.'); }
      };
      root.append(refine);
    }
    if (evidence?.read_only && !evidence.resumed_review && evidence.request_requirements?.review === 'restrictions_not_established_as_saved'
        && evidence.request_intelligence?.composition?.status === 'READY' && evidence.request_id) {
      const review=node('button','Review order requirements','secondary'); review.type='button';
      review.onclick=()=>reviewRequestRequirements(evidence); root.append(review);
    }
    const restaurants = data.restaurants || [];
    if (restaurants.length && data.notice) root.append(node('p', data.notice, 'fine'));
    const choices = [];
    restaurants.forEach(restaurant => restaurant.matching_dishes.forEach(dish => {
      choices.push(dish);
      if (typeof dish.id === 'string' && typeof dish.name === 'string') knownGroupDishes.set(dish.id, dish.name);
      const card = node('article', undefined, 'card dish-result');
      const art = product.art(restaurant.cuisine); art.classList.add('dish-art');
      const body = node('div', undefined, 'dish-body');
      const venueLabel = evidence?.context_id ? 'Option '+choices.length+' · '+restaurant.name : restaurant.name;
      const venue = node('div', undefined, 'eyebrow');
      if (restaurant.id) venue.append(product.link(venueLabel, '/restaurants/' + encodeURIComponent(restaurant.id), 'recommendation-venue'));
      else venue.textContent = venueLabel;
      body.append(venue, node('strong', dish.name, 'dish-name'));
      const facts = node('div', undefined, 'dish-facts');
      facts.append(node('span', dish.kind ? 'Diet: ' + dish.kind : 'Diet not provided'));
      if (dish.jain_friendly === true) facts.append(node('span', 'Jain listed'));
      facts.append(node('span', Number.isInteger(dish.spice_level) && dish.spice_level >= 1 && dish.spice_level <= 5 ? 'Listed spice ' + dish.spice_level + '/5' : 'Spice unknown'));
      facts.append(node('span', Number.isFinite(dish.eta_minutes) ? 'Demo ETA ' + dish.eta_minutes + ' min' : 'ETA unknown'));
      body.append(facts, node('p', Array.isArray(dish.allergens) ?
        (dish.allergens.length ? 'Listed allergens: ' + dish.allergens.join(', ') : 'No allergens listed in menu data') :
        'Allergen information unavailable', 'dish-allergens'));
      if (dish.grounding_status === 'CONDITIONAL') body.append(node('p', 'Conditional match: a request detail or catalog fact needs confirmation.', 'fine'));
      if (dish.unknown_facts?.includes('quantity_provenance')) body.append(node('p', 'The portion count may be a default; confirm it before ordering.', 'fine'));
      if (dish.unknown_facts?.includes('meal_category_unavailable')) body.append(node('p', 'The menu does not identify the requested meal category.', 'fine'));
      if (dish.grounded_quantity) body.append(node('p', dish.grounded_quantity + ' portion(s) · food subtotal ' + money(dish.grounded_subtotal), 'fine'));
      if (dish.ranking_reason) body.append(node('p', 'Ranking: ' + dish.ranking_reason, 'fine'));
      if (dish.available === false || restaurant.open === false) body.append(node('p', 'Currently unavailable', 'fine'));
      if (dish.availability_source === 'simulated-listed') body.append(node('p', 'Availability is assumed for this simulation; live stock is unknown.', 'fine'));
      body.append(node('p', money(dish.price_paise) + ' · item price', 'dish-price'));
      card.append(art, body);
      const details = node('details');
      details.append(node('summary', 'Why this match?'));
      const checks = node('ul');
      (dish.eligibility_checks || []).forEach(check => checks.append(node('li', check)));
      details.append(checks); body.append(details);
      if(typeof dish.id==='string' && dish.id){
        const favorite=node('button','Save or remove favorite','secondary');favorite.type='button';
        favorite.onclick=async()=>{favorite.disabled=true;try{await updateFavorite(dish.id);}catch(error){announce(error.message);}finally{favorite.disabled=false;}};
        body.append(favorite);
      }
      if (!data.read_only && dish.available !== false && restaurant.open !== false) {
        const hasRequest = Boolean(data.grounded_evidence?.request_id || data.request_id);
        const button = node('button', hasRequest ? 'Review selection' : 'Add to cart');
        button.onclick = () => hasRequest ? reviewGroundedSelection(dish) : edit(dish.id, 1, 'add', dish.recommendation_context || null);
        body.append(button);
        const groupButton=node('button','Add to my group basket','secondary'); groupButton.type='button';
        groupButton.onclick = async () => {
          groupButton.disabled = true;
          try { await addGroupDish(dish.id); }
          finally { groupButton.disabled = false; }
        }; body.append(groupButton);
        if (currentMealIntent?.slots?.some(slot => !slot.locked)) {
          const selectionRevision=currentMealIntent.revision;
          const label=node('label','Select for meal');
          const select=node('select');
          for (const slot of currentMealIntent.slots.filter(slot => !slot.locked)) {
            const option=node('option',slot.id); option.value=slot.id; select.append(option);
          }
          label.append(select); const assign=node('button','Select for meal','secondary'); assign.type='button';
          assign.onclick=async () => {
            assign.disabled=true;
            try {
              await post('meal-intent',{expected_revision:selectionRevision,operation:'select',slot_id:select.value,dish_id:dish.id});
              const refreshed=await fetch('/api/genie/state',{cache:'no-store'});
              if(!refreshed.ok) throw Error('Could not refresh your meals.');
              renderCart((await refreshed.json()).cart); announce('Meal selection saved. Review a complete basket before applying it.');
            } catch(error) { announce(error.message); assign.disabled=false; }
          };
          body.append(label,assign);
        }
      }
      root.append(card);
    }));
    mealChoices = data.read_only ? [] : choices.filter(d => typeof d.id === 'string');
    if (!restaurants.length) {
      root.append(node('p', data.notice || 'No eligible sample dishes were returned. Menu data or constraints may be incomplete.'));
      if (data.allow_alternatives !== false) {
        const alternatives = node('button', 'Review possible limit changes', 'secondary');
        alternatives.onclick = () => requestProposal('alternatives', null);
        root.append(alternatives);
      }
    }
    if (data.read_only) root.append(node('p', 'These results are read-only because some requested restrictions or quantity are not saved to the cart. Set the applicable constraints and review before adding.', 'fine'));
    if (choices.length && !data.read_only) {
      const planner = node('details');
      planner.append(node('summary', 'Plan a basket'));
      planner.append(node('p', 'Choose one or more candidates per slot. Up to four slots and 20 choices per slot.', 'fine'));
      const selects = [];
      function addSlot() {
        if (selects.length >= 4) return;
        const label = node('label', 'Item ' + (selects.length + 1));
        const select = node('select');
        select.multiple = true;
        select.size = Math.min(choices.length, 3);
        for (const dish of choices.slice(0, 20)) {
          const option = node('option', dish.name + ' · ' + money(dish.price_paise));
          option.value = dish.id;
          select.append(option);
        }
        select.options[0].selected = true;
        label.append(select); slotsContainer.append(label);
        selects.push(select);
        addSlotButton.disabled = selects.length >= 4;
      }
      const slotsContainer = node('div');
      planner.append(slotsContainer);
      const addSlotButton = node('button', 'Add item slot', 'secondary');
      addSlotButton.type = 'button';
      addSlotButton.onclick = addSlot;
      addSlot(); addSlot();
      planner.append(addSlotButton);
      const slots = () => selects.map(select => [...select.selectedOptions].map(option => option.value));
      const review = node('button', 'Review selected basket', 'secondary');
      review.onclick = () => requestProposal('basket', slots());
      planner.append(review);
      const repair = node('button', 'Review repair using these choices', 'secondary');
      repair.onclick = () => requestProposal('repair', slots());
      planner.append(repair); root.append(planner);
    }
  }

  function renderCityCheck(data) {
    const root = $('city-check-results');
    if (data.status !== 'OK' || data.authorization !== 'NOT_GRANTED') throw Error('The comparison could not be verified.');
    const quantity = data.quantity;
    root.replaceChildren(node('p', 'Listed matches in ' + data.city + ' · ' + quantity + (quantity === 1 ? ' portion' : ' portions'), 'fine'));
    const byId = new Map(data.candidates.map(candidate => [candidate.candidate_id, candidate]));
    if (!data.ranking.length) root.append(node('p', 'No verified matches were found for this check.'));
    if (data.ranking.length > 20) root.append(node('p', 'Showing the first 20 of ' + data.ranking.length + ' verified matches.', 'fine'));
    for (const id of data.ranking.slice(0, 20)) {
      const listing = data.listings[id], candidate = byId.get(id);
      if (!listing || !candidate || candidate.status !== 'VERIFIED') throw Error('The comparison could not be verified.');
      const card = node('article', undefined, 'card');
      card.append(node('strong', listing.dish_name), node('p', listing.restaurant_name),
        node('p', 'Food subtotal: ' + money(candidate.food_subtotal_paise)));
      if (data.selection_reference) {
        const review=node('button','Review selection','secondary');review.type='button';
        review.onclick=async()=>{
          if (recoveryActive || contractUnresolved || cartEditUnknown || !Number.isInteger(cart?.cart_version)) {
            announce('Resolve the current cart or order check first.');return;
          }
          review.disabled=true;
          try {
            const fresh=await post('recommendations/city-selection/context',{
              selection_reference:data.selection_reference,candidate_id:id,expected_cart_version:cart.cart_version});
            if (fresh.status!=='OK' || fresh.authorization!=='NOT_GRANTED') throw Error('This selection could not be reviewed.');
            await reviewGroundedSelection({id,recommendation_context:fresh.context_id,grounded_quantity:fresh.quantity});
          } catch(error) { announce(error.message); }
          finally { review.disabled=false; }
        };
        card.append(review);
      }
      root.append(card);
    }
    const unknown = data.candidates.filter(candidate => candidate.status === 'UNKNOWN').length;
    if (unknown) root.append(node('p', unknown + ' listing(s) could not be verified from the available facts.', 'fine'));
    root.append(node('p', data.selection_reference ?
      'These results were checked at this moment and ordered by food subtotal. Review a selection before changing the cart; checkout is separate. Fees, taxes and cross-contact are not established here.' :
      'These results are informational and ordered by food subtotal. Review any additional comparison restrictions as order requirements before selecting. This check does not change your cart.', 'fine'));
  }

  $('city-check-form').onsubmit = async event => {
    event.preventDefault();
    if (recoveryActive || contractUnresolved || cartEditUnknown || !currentCartScope) {
      announce('Resolve the pending order or cart check before continuing.'); return;
    }
    const form = event.currentTarget, button = form.querySelector('button');
    const quantity = Number(form.elements.quantity.value);
    const rawBudget = form.elements.budget.value;
    const budget = rawBudget === '' ? null : Math.round(Number(rawBudget) * 100);
    if (!Number.isInteger(quantity) || quantity < 1 || quantity > 20 ||
        (budget !== null && (!Number.isSafeInteger(budget) || budget < 0 || budget > 1000000000))) {
      announce('Check the portions and food subtotal.'); return;
    }
    const scope = currentCartScope, root = $('city-check-results');
    button.disabled = true;
    root.replaceChildren(node('p', 'Checking current listings…', 'fine'));
    try {
      const data = await post('recommendations/city-recompute', {quantity, budget_paise:budget});
      if (scope !== currentCartScope) return;
      renderCityCheck(data);
    } catch (error) {
      if (scope === currentCartScope) root.replaceChildren(node('p', error.message + ' You can still search with Genie.', 'fine'));
    } finally { button.disabled = false; }
  };

  async function reviewRequestRequirements(evidence) {
    try {
      $('preview').hidden=true; approval=null;
      const result=await post('recommendations/requirements/review',{
        context_id:evidence.context_id,request_id:evidence.request_id,
        expected_revision:evidence.draft_revision,expected_cart_version:evidence.cart_version});
      const proposal=result.proposals?.[0];
      if (!proposal) throw Error('Could not review these requirements. Search again.');
      const before=proposal.review.before.constraints, after=proposal.review.snapshot.constraints;
      const root=$('proposal'); root.replaceChildren(node('h2','Review order requirements'));
      const card=node('article',undefined,'card');
      card.append(node('p','Diet for this order: '+(before.request_diet || 'none')+' → '+(after.request_diet || 'none')),
        node('p','Order exclusions: '+(before.request_allergens.join(', ') || 'none')+' → '+(after.request_allergens.join(', ') || 'none')),
        node('p','Food subtotal limit: '+money(after.budget_paise)),
        node('p','Per dish limit: '+(after.per_item_budget_paise == null ? 'none' : money(after.per_item_budget_paise))),
        node('p','Required listed spice: '+(after.min_spice_level == null && after.max_spice_level == null ? 'none' : (after.min_spice_level ?? '1')+'–'+(after.max_spice_level ?? '5')+'/5')),
        node('p','ETA limit: '+(after.max_eta_minutes == null ? 'none' : after.max_eta_minutes+' minutes')),
        node('p','These requirements apply to this order. Your account settings stay unchanged. No item or order will be placed.','fine'));
      if (proposal.review.snapshot.checkout_ready === false)
        card.append(node('p','The current cart needs review under these requirements before checkout. No items will be removed.','fine'));
      const impact=proposal.review.requirement_impact;
      if (impact) {
        const labels={COMPATIBLE:'The current cart meets the independent checks.',RECONCILIATION_REQUIRED:'The current cart needs reconciliation.',NEEDS_INFORMATION:'Some cart information is unknown.',EMPTY_CART:'The cart is empty.'};
        card.append(node('p',labels[impact.outcome] || 'The current cart needs review.','fine'));
        const names=new Map(proposal.review.before.items.map(item=>[item.dish_id,item.name]));
        for (const item of impact.individual_items) {
          const label=item.status==='VERIFIED' ? 'meets individual checks' : item.status==='UNKNOWN' ? 'needs information' : 'needs review';
          card.append(node('p',(names.get(item.dish_id) || 'Current item')+': '+label+' ('+item.quantity+' portion(s)).','fine'));
        }
        card.append(node('p','Replacement choices have not yet been searched. Locked choices require separate review.','fine'));
      }
      const confirm=node('button','Confirm order requirements','primary'), cancel=node('button','Not now','secondary');
      confirm.onclick=async()=>{
        confirm.disabled=true;
        try { const applied=await post('proposals/apply',{proposal_id:proposal.proposal_id});
          if (applied.cart) renderCart(applied.cart); root.hidden=true;
          if (applied.continuation?.grounded_evidence) groundedRecommendations(applied.continuation.grounded_evidence);
          announce(applied.continuation?.message || applied.message);
        } catch(error) { root.hidden=true; announce(error.message); }
      };
      cancel.onclick=async()=>{ try { await post('proposals/decline',{proposal_id:proposal.proposal_id}); root.hidden=true; }
                               catch(error) { announce(error.message); } };
      card.append(confirm,cancel); root.append(card); root.hidden=false; root.focus({preventScroll:true});
    } catch(error) { announce(error.message); }
  }

  async function reviewGroundedSelection(dish) {
    try {
      $('preview').hidden=true; approval=null;
      const result=await post('recommendations/selection/review',{
        context_id:dish.recommendation_context,candidate_id:dish.id,
        quantity:dish.grounded_quantity,expected_cart_version:cart.cart_version});
      const proposal=result.proposals?.[0];
      if (!proposal) throw Error('This choice could not be reviewed. Search again.');
      const root=$('proposal'); root.replaceChildren(node('h2','Review cart selection'));
      const card=node('article',undefined,'card');
      for (const item of proposal.review.snapshot.items) card.append(node('p',item.quantity+' × '+item.name+' · '+money(item.unit_price_paise*item.quantity)));
      card.append(node('p','Food subtotal: '+money(proposal.review.snapshot.total_paise)),
                  node('p','Confirming updates the cart. Ordering requires a separate review and approval.','fine'));
      const confirm=node('button','Confirm cart selection','primary'), cancel=node('button','Not now','secondary');
      confirm.onclick=async()=>{
        confirm.disabled=true;
        try { const applied=await post('proposals/apply',{proposal_id:proposal.proposal_id});
          if (applied.cart) renderCart(applied.cart); root.hidden=true; announce(applied.message);
        } catch(error) { root.hidden=true; announce(error.message); }
      };
      cancel.onclick=async()=>{ try { await post('proposals/decline',{proposal_id:proposal.proposal_id}); root.hidden=true; }
                               catch(error) { announce(error.message); } };
      card.append(confirm,cancel); root.append(card); root.hidden=false; root.focus({preventScroll:true});
    } catch(error) { announce(error.message); }
  }

  function groundedRecommendations(evidence) {
    if (evidence.status !== 'OK') {
      const root=$('recommendations'); root.replaceChildren(node('p','Could not verify these recommendations. Please search again.'));
      return;
    }
    const groups=new Map();
    for (const item of evidence.candidates || []) {
      if (!['VERIFIED','CONDITIONAL'].includes(item.status)) continue;
      if (!groups.has(item.restaurant_id)) groups.set(item.restaurant_id,{id:item.restaurant_id,name:item.restaurant_name,matching_dishes:[]});
      groups.get(item.restaurant_id).matching_dishes.push({id:item.candidate_id,name:item.name,kind:item.kind,
        jain_friendly:item.jain_friendly,allergens:item.allergens,spice_level:item.spice_level,
        eta_minutes:item.eta_minutes,price_paise:item.unit_price_paise,available:true,
        availability_source:item.availability_source,recommendation_context:evidence.context_id,
        grounding_status:item.status,grounded_quantity:item.quantity,grounded_subtotal:item.food_subtotal_paise,unknown_facts:item.unknown_facts,
        eligibility_checks:[item.status === 'CONDITIONAL' ? 'A request detail or catalog fact needs confirmation; this match is conditional.' : 'Checked against current catalog and applicable constraints.',
          'Food subtotal for this selection: '+money(item.food_subtotal_paise)+'.',
          'Ranking: '+item.ranking_reason+'.', 'Kitchen cross-contact and live stock are unknown.']});
    }
    recommendations({restaurants:[...groups.values()],read_only:evidence.read_only,
      grounded_evidence:evidence,
      clarification:evidence.request_intelligence?.clarification,
      clarification_context:evidence.context_id,
      request_id:evidence.request_id,
      allow_alternatives:false,notice:evidence.request_requirements && evidence.read_only ?
        'Saved constraints and supported request details were checked. These results are read-only; review unknowns before proceeding.' : evidence.read_only ?
        'Catalog facts checked against saved constraints only. Other request details have not been verified.' :
        'Catalog facts checked against saved constraints. Selecting is not checkout approval.'});
    if(evidence.resumed_review) $('recommendations').append(node('p','Saved choices were rechecked for reference. Search again and review a current selection before changing your cart.','fine'));
  }
  $('receipt-form').onsubmit=async event=>{
    event.preventDefault(); const id=$('receipt-id').value.trim(), root=$('receipt-result');
    if (!/^[a-f0-9]{64}$/.test(id)) { announce('Enter a 64-character decision reference.'); return; }
    const scope=currentCartScope, button=event.currentTarget.querySelector('button');
    if (!scope) { announce('Start a session before retrieving decision evidence.'); return; }
    button.disabled=true; root.replaceChildren();
    try {
      const response=await fetch('/api/genie/meal-intent/receipt/'+encodeURIComponent(id),
        {headers:{'X-Twiggy-Request':'1'},cache:'no-store'});
      if (scope!==currentCartScope) return;
      if (!response.ok) throw Error('Evidence is unavailable for this account or session.');
      const value=await response.json();
      if (scope!==currentCartScope) return;
      if (!value.verification || !value.receipt?.payload || value.receipt_id!==id) throw Error('Evidence could not be read.');
      const check=value.verification, payload=value.receipt.payload;
      root.append(node('p','Captured evidence: '+String(check.status || 'unavailable').replaceAll('_',' ').toLowerCase()+'.','fine'));
      root.append(node('p','Current-state comparison: '+String(check.freshness || 'not checked').replaceAll('_',' ').toLowerCase()+'.','fine'));
      root.append(node('p',decisionExecutionText(check),'fine'));
      if (Number.isInteger(payload.food_subtotal_paise)) root.append(node('p','Captured food subtotal: '+money(payload.food_subtotal_paise)+'.','fine'));
      root.append(node('p','This unsigned historical evidence is not a signature, current approval, or permission to place an order.','fine'));
      const captured=node('details'); captured.append(node('summary','Inspect captured evidence'));
      captured.append(node('p','This contains your decision requirements and captured menu facts. Share it only if you intend to disclose those details.','fine'));
      captured.append(node('pre',JSON.stringify(value.receipt,null,2),'receipt-payload')); root.append(captured);
      announce('Decision evidence retrieved.');
    } catch(error) { if (scope===currentCartScope) announce(error.message || 'Evidence could not be retrieved.'); }
    finally { button.disabled=false; }
  };
  $('entry').onsubmit = async event => {
    event.preventDefault();
    const fields = new FormData(event.target);
    const submit = event.target.querySelector('button[type=submit]');
    submit.disabled = true;
    try {
      const data = await post('session', {
        city: String(fields.get('city')).trim(),
        diet: fields.get('diet'),
        allergens: String(fields.get('allergens')).split(',').map(value => value.trim()).filter(Boolean),
        budget: Number(fields.get('budget')),
        use_demo_location: fields.has('use_demo_location')
      });
      showAccountState({...data, account: false});
      if (!cartEditUnknown) announce('Guest session started.');
    } catch (error) { announce(error.message); }
    finally { submit.disabled = false; }
  };
  const savedCartReviews=node('div');let savedReviewsScope=null;savedCartReviews.hidden=true;
  $('checkpoint-list').insertAdjacentElement('afterend',savedCartReviews);
  async function loadSavedCartReviews(){
    const scope=currentCartScope;if(!scope)return;
    if(savedReviewsScope!==scope){savedCartReviews.hidden=true;savedCartReviews.replaceChildren();savedReviewsScope=scope;}
    try{
      const response=await fetch('/api/genie/cart-review-checkpoints',{cache:'no-store'});
      if(!response.ok)throw Error();const data=await response.json();if(scope!==currentCartScope)return;
      if(!Array.isArray(data.reviews))throw Error();
      savedCartReviews.hidden=false;savedCartReviews.replaceChildren(node('h3','Saved cart reviews'),
        node('p','A fresh review uses current cart and menu facts. No earlier approval is restored.','fine'));
      if(!data.reviews.length)savedCartReviews.append(node('p','No saved cart reviews are available.','fine'));
      for(const review of data.reviews){
        const label={cart_edit:'Cart change',targeted_repair:'Replacement search',conversational_requirements:'Order requirements'}[review.kind]||'Cart review';
        const row=node('div');row.append(node('p',label+' · '+new Date(review.created_at*1000).toLocaleString(),'fine'));
        const resume=node('button','Review again','secondary'),remove=node('button','Delete saved review','secondary');resume.type=remove.type='button';
        resume.onclick=async()=>{resume.disabled=true;try{
          const response=await post('cart-review-checkpoints/'+encodeURIComponent(review.checkpoint_id)+'/resume',{expected_revision:review.revision});
          if(scope!==currentCartScope)return;
          if(response.kind==='cart_edit')showConversationalCartEdit(response.result);
          else if(response.kind==='conversational_requirements')showConversationalRequirements(response.result);
          else if(response.kind==='targeted_repair')await requestProposal('repair',null,null,false,{},response.result);
          announce(response.state_changed?'Cart, profile or catalog changed. Review the new result before applying.':'Review the fresh result before applying; no earlier approval was restored.');
          await loadSavedCartReviews();
        }catch(error){announce(error.message||'The saved review could not be resumed.');}finally{resume.disabled=false;}};
        remove.onclick=async()=>{remove.disabled=true;try{await post('cart-review-checkpoints/'+encodeURIComponent(review.checkpoint_id)+'/delete',{expected_revision:review.revision});await loadSavedCartReviews();}
          catch(error){announce(error.message||'The saved review could not be deleted.');}finally{remove.disabled=false;}};
        row.append(resume,remove);savedCartReviews.append(row);
      }
    }catch(_){if(scope===currentCartScope){savedCartReviews.hidden=true;savedCartReviews.replaceChildren();}}
  }
  $('checkpoint-refresh').addEventListener('click',()=>void loadSavedCartReviews());
  $('checkpoint-purge').onclick=async()=>{
    try {
      const result=await post('request-checkpoints/purge-expired');
      announce(`Removed ${result.deleted} expired saved search(es).`+(result.has_more ? ' More remain; repeat to remove them.' : ''));
      $('checkpoint-refresh').click();
    } catch(error){announce(error.message);}
  };
  $('checkpoint-refresh').onclick=async()=>{
    const root=$('checkpoint-list'),scope=currentCartScope;
    if (!scope) { announce('Start a session first.');return; }
    try {
      const response=await fetch('/api/genie/request-checkpoints',{cache:'no-store'});
      if (!response.ok) throw Error('Saved searches are unavailable.');
      const data=await response.json();if(scope!==currentCartScope)return;
      root.replaceChildren();
      if (!data.checkpoints.length) root.append(node('p','No saved searches are available.','fine'));
      for (const checkpoint of data.checkpoints) {
        const row=node('div');
        row.append(node('p',(checkpoint.stage==='AWAITING_CLARIFICATION' ? 'Needs a detail' : 'Ready for a fresh search')+
          ' · '+new Date(checkpoint.created_at*1000).toLocaleString(),'fine'));
        const resume=node('button','Search again','secondary'), remove=node('button','Delete saved search','secondary');
        resume.type='button';remove.type='button';
        resume.onclick=async()=>{resume.disabled=true;try {
          const result=await post('request-checkpoints/'+encodeURIComponent(checkpoint.request_id)+'/resume',
            {expected_checkpoint_revision:checkpoint.checkpoint_revision});
          if(scope!==currentCartScope)return;
          if(result.status==='OK') groundedRecommendations(result);
          if(result.previous_provider_unresolved) root.append(node('p','An earlier assistant request remains unconfirmed. This fresh search did not repeat it.','fine'));
          announce(result.status==='OK' ? (result.checkpoint_state_changed ?
            'Your account, cart or menu changed. Current information was checked; review any choice again.' :
            'Search refreshed using current information. Review any choice again.') : result.message);
        } catch(error){announce(error.message);} finally{resume.disabled=false;}};
        remove.onclick=async()=>{remove.disabled=true;try {
          const result=await post('request-checkpoints/'+encodeURIComponent(checkpoint.request_id)+'/delete',
            {expected_checkpoint_revision:checkpoint.checkpoint_revision});
          if(scope===currentCartScope){announce(result.message);$('checkpoint-refresh').click();}
        } catch(error){announce(error.message);remove.disabled=false;}};
        if(checkpoint.stage==='AWAITING_CLARIFICATION'){
          const clarify=node('button','Continue saved clarification','secondary');clarify.type='button';
          clarify.onclick=async()=>{if(scope!==currentCartScope)return;await restoreRequestDraft(true,checkpoint.request_id,checkpoint);};row.append(clarify);
        }
        row.append(resume,remove);root.append(row);
      }
      const multilingual=await fetch('/api/genie/multilingual-checkpoints',{cache:'no-store'});
      if(scope!==currentCartScope)return;
      if(multilingual.ok){
        const items=await multilingual.json();
        for(const review of items.reviews){
          const row=node('div');row.append(node('p','Saved reviewed interpretation · expires '+new Date(review.expires_at*1000).toLocaleString(),'fine'));
          const reopen=node('button','Review saved interpretation','secondary');reopen.type='button';
          reopen.onclick=async()=>{reopen.disabled=true;try{
            await post('multilingual-checkpoints/'+encodeURIComponent(review.request_id)+'/resume',{expected_review_revision:review.review_revision});
            if(scope!==currentCartScope)return;$('preview').hidden=true;$('proposal').hidden=true;approval=null;
            await restoreRequestDraft(true,review.request_id);announce('Review the saved requirements and current choices again; no order approval was restored.');$('checkpoint-refresh').click();
          }catch(error){announce(error.message);reopen.disabled=false;}};row.append(reopen);root.append(row);
        }
      }else root.append(node('p','Saved interpretations are unavailable.','fine'));
      const saved=await fetch('/api/genie/recommendation-checkpoints',{cache:'no-store'});
      if(scope!==currentCartScope)return;
      if(!saved.ok){root.append(node('p','Saved recommendation reviews are unavailable.','fine'));return;}
      const reviews=await saved.json();if(scope!==currentCartScope)return;
      for(const review of reviews.reviews){const row=node('div');row.append(node('p','Saved recommendation review · expires '+new Date(review.expires_at*1000).toLocaleString(),'fine'));
        const reopen=node('button','Recheck saved choices','secondary');reopen.type='button';reopen.onclick=async()=>{reopen.disabled=true;try{
          const result=await post('recommendation-checkpoints/'+encodeURIComponent(review.request_id)+'/resume',{expected_review_revision:review.review_revision});
          if(scope!==currentCartScope)return;$('preview').hidden=true;$('proposal').hidden=true;approval=null;groundedRecommendations(result);
          announce('Saved choices rechecked. Search again and review a current selection before changing your cart.');$('checkpoint-refresh').click();
        }catch(error){announce(error.message);reopen.disabled=false;}};row.append(reopen);root.append(row);}
    } catch(error){if(scope===currentCartScope)announce(error.message);}
  };
  $('workflow-refresh').onclick=async()=>{
    const root=$('workflow-list'),scope=currentCartScope;
    if (!scope) { announce('Start a session first.');return; }
    try {
      const response=await fetch('/api/genie/provider-workflows',{cache:'no-store'});
      if (!response.ok) throw Error('Recent requests are unavailable.');
      const data=await response.json();if(scope!==currentCartScope)return;
      root.replaceChildren();
      if (!data.workflows.length) root.append(node('p','No recorded assistant requests.','fine'));
      for(const workflow of data.workflows) {
        const row=node('div');
        const label=workflow.cancellation_status==='COMPLETED' ? 'Stopped; check your cart and orders' :
          workflow.cancellation_status==='RECONCILIATION_REQUIRED' ? 'Stop requested; an earlier outcome needs checking' :
          workflow.cancellation_requested ? 'Stop requested' : workflow.state==='ACTIVE' ? 'Started; status may need checking' : workflow.state==='FINISHED' ? 'Finished' : 'Interrupted; outcome may need checking';
        row.append(node('p',label+' · '+new Date(workflow.created*1000).toLocaleString(),'fine'));
        const usage=node('button','Check request usage','secondary');usage.type='button';
        usage.onclick=async()=>{usage.disabled=true;try{
          const response=await fetch('/api/genie/provider-workflows/'+encodeURIComponent(workflow.workflow_id)+'/usage',{cache:'no-store'});
          if(!response.ok)throw Error('Usage evidence unavailable.');const value=await response.json();
          if(scope!==currentCartScope)return;
          const detail=node('div');detail.append(node('p','Estimates support admission and are not a bill or guaranteed spending limit.','fine'));
          for(const attempt of value.attempts){const reported=attempt.usage_known?`Reported input ${attempt.reported_input}, output ${attempt.reported_output}.`:'Actual usage is unknown.';
            detail.append(node('p',`Estimated input ${attempt.estimated_input}; reserved output ${attempt.reserved_output}. ${reported}`,'fine'));}
          if(!value.attempts.length)detail.append(node('p','No provider attempt was recorded.','fine'));
          if(value.unknown_usage)detail.append(node('p','An unresolved attempt is retained for safety; it is not automatically released.','fine'));
          row.append(detail);
        }catch(error){announce(error.message);}finally{usage.disabled=false;}};row.append(usage);
        if(workflow.state==='ACTIVE'&&!workflow.cancellation_requested){
          const stop=node('button','Stop later steps','secondary');stop.type='button';
          stop.onclick=async()=>{stop.disabled=true;try {
            const result=await post('provider-workflows/'+encodeURIComponent(workflow.workflow_id)+'/cancel');
            announce(result.message);$('workflow-refresh').click();
          } catch(error){announce(error.message);stop.disabled=false;}};
          row.append(stop);
        }
        root.append(row);
      }
    } catch(error){if(scope===currentCartScope)announce(error.message);}
  };
  document.querySelectorAll('.quick-prompts [data-prompt]').forEach(button => {
    button.addEventListener('click', () => { $('message').value = button.dataset.prompt; $('message').focus(); });
  });
  // Re-read authoritative cart after the stream; never retry a model request or
  // infer whether an interrupted mutation succeeded from assistant text.
  async function syncChatCart(scope) {
    const controller=new AbortController(), timer=setTimeout(()=>controller.abort(),5000);
    try {
      const response=await fetch('/api/genie/state',{cache:'no-store',signal:controller.signal});
      if (!response.ok) return false;
      const state=await response.json();
      if (scope!==currentCartScope || state.cart_scope!==scope || !Number.isInteger(state.cart?.cart_version)) return false;
      if (!Number.isInteger(cart?.cart_version) || state.cart.cart_version>=cart.cart_version) renderCart(state.cart);
      return true;
    } catch (_) { return false; } finally { clearTimeout(timer); }
  }
  let cartRefreshPending=null, cartRefreshRetry=null, cartRefreshing=false;
  async function refreshCartAfterReconnect() {
    const scope=cartRefreshPending;
    if (!scope || scope!==currentCartScope || cartRefreshing || busy || navigator.onLine===false) return;
    cartRefreshing=true;
    try {
      if (await syncChatCart(scope) && cartRefreshPending===scope) {
        cartRefreshPending=null;
        await refreshPendingCartOperations();
      }
    } finally { cartRefreshing=false; }
  }
  window.addEventListener('online',()=>void refreshCartAfterReconnect());
  document.addEventListener('visibilitychange',()=>{
    if (document.visibilityState==='visible') void refreshCartAfterReconnect();
  });
  let activeChatStop=null;
  $('chat-stop').onclick=async()=>{
    const active=activeChatStop;if(!active)return;
    $('chat-stop').disabled=true;
    const status=await active.stop();
    if(active!==activeChatStop)return;
    announce(status==='REQUESTED' ? 'Stop requested. Already dispatched work may still finish; check your cart and recent requests.' :
      status==='ALREADY_FINISHED' ? 'The request already ended. Check your cart and recent requests.' :
      'The response was stopped, but server cancellation was not confirmed. Check your cart and recent requests.');
  };
  $('composer').onsubmit=async e=>{
    e.preventDefault();if(busy)return;
    const message=$('message').value.trim();if(!message)return;
    const scope=currentCartScope;
    $('message').value='';$('recommendations').replaceChildren();announce('Processing your request.');
    bubble(message,'user');const reply=bubble('','genie');$('proposal').hidden=true;$('preview').hidden=true;approval=null;
    busy=true;$('composer').setAttribute('aria-busy','true');$('composer').querySelector('button').disabled=true;$('review').disabled=true;
    let finished=false, streamingDraft=false;
    const controller=new AbortController();
    let stopStatus=null;
    const cancellation=window.createTwiggyChatCancellation(async id=>{
      const cancelController=new AbortController(), timer=setTimeout(()=>cancelController.abort(),5000);
      try {
        const response=await fetch('/api/genie/provider-workflows/'+encodeURIComponent(id)+'/cancel',{
          method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:'{}',signal:cancelController.signal});
        if(!response.ok)throw Error('Stop unavailable');return await response.json();
      } finally {clearTimeout(timer);}
    },()=>controller.abort());
    const active={stop:async()=>{stopStatus=await cancellation.stop();return stopStatus;}};
    activeChatStop=active;$('chat-stop').disabled=false;
    try {
      const response=await fetch('/api/genie/chat',{method:'POST',headers:{'Content-Type':'application/json','X-Twiggy-Request':'1'},body:JSON.stringify({message}),signal:controller.signal});
      if(!response.ok)throw Error('Chat unavailable.');
      const result=await window.readTwiggyChatStream(response.body,async(type,data)=>{
        if (scope!==currentCartScope) throw Error('Session changed');
        if(type==='workflow_status')cancellation.register(data);
        if(type==='provider_draft'){
          if(!streamingDraft){reply.textContent='Draft response (not an order confirmation): ';streamingDraft=true;}
          if(typeof data.text==='string')reply.textContent+=data.text;
        }
        if(type==='provider_draft_clear' && streamingDraft){reply.textContent='';streamingDraft=false;}
        if(type==='text')reply.textContent+=data.text;
        if(type==='tool_started'){$('trace').append(node('li',data.label+'…'));announce(data.label+'…');}
        if(type==='tool_completed')$('trace').append(node('li',data.label+': '+(data.status==='OK'?'done':data.status==='UNKNOWN'?'outcome unconfirmed':'not completed')));
        if(type==='mcp_started')$('trace').append(node('li','MCP · '+data.tool+' started'));
        if(type==='mcp_completed')$('trace').append(node('li','MCP · '+data.tool+': '+(data.status==='OK'?'done':data.status==='UNKNOWN'?'outcome unconfirmed':'not completed')));
        if(type==='city_recommendations'){product.revealTool($('city-check'));renderCityCheck(data);}
        if(type==='recommendations')recommendations(data);
        if(type==='grounded_recommendations')groundedRecommendations(data);
        if(type==='spice_continuation_review')showNumericSpiceContinuationReview(data);
        if(type==='spice_impact')showConversationalSpiceImpact(data);
        if(type==='budget_review')showBudgetReview(data);
        if(type==='meal_operation_review')showMealOperationReview(data);
        if(type==='meal_batch_review')showMealBatchReview(data);
        if(type==='meal_basket_review')await requestProposal(data.kind,null,null,Boolean(data.choices_truncated),{},data);
        if(type==='replacement_review')await requestProposal('repair',null,null,false,{},data);
        if(type==='cart_edit_review')showConversationalCartEdit(data);
        if(type==='checkout_review' && data.status==='OK')showPreview(data.preview,data.approval);
        if(type==='compound_cart_review')showCompoundCartReview(data);
        if(type==='search_interpretation_review'){
          const panel=$('multilingual-review'),root=$('multilingual-results'),status=$('multilingual-status');
          product.revealTool(panel);
          root.replaceChildren();
          root.append(node('p','Your request: '+message,'fine'));
          renderInitialSearchInterpretation(data,scope,root,status);
        }
        if(type==='order_requirements_review')showConversationalRequirements(data);
        if(type==='restriction_review')showRestrictionReview(data,data.kind,data.target);
        if(type==='cart' && Number.isInteger(data?.cart_version) &&
           (!Number.isInteger(cart?.cart_version) || data.cart_version>=cart.cart_version))renderCart(data);
        if(type==='error')reply.textContent+=(reply.textContent?' ':'')+data.message;
      });
      if(result.applicationError) throw Error('Chat reported an error');
      finished=true;
      if(!reply.textContent)reply.textContent='No response received.';
    } catch (_) {
      if(scope===currentCartScope){
        $('proposal').hidden=true;$('preview').hidden=true;approval=null;
        reply.textContent+=(reply.textContent?'\n\n':'')+'The response did not finish. Check the cart and recent requests before trying again; work already sent may still complete.';
      }
    } finally {
      cancellation.close();
      if(activeChatStop===active){activeChatStop=null;$('chat-stop').disabled=true;}
      if(scope===currentCartScope){
        const synchronized=await syncChatCart(scope);
        busy=false;$('composer').querySelector('button').disabled=false;$('composer').setAttribute('aria-busy','false');
        if(cart)renderCart(cart);
        clearTimeout(cartRefreshRetry);
        cartRefreshPending=!finished || !synchronized ? scope : null;
        if (cartRefreshPending) cartRefreshRetry=setTimeout(()=>void refreshCartAfterReconnect(),1000);
        if (!finished) void refreshPendingCartOperations();
        announce(!finished?(stopStatus==='REQUESTED'?'Stop requested. Already dispatched work may still finish; check the cart and recent requests.':'Response interrupted. Check the cart and recent requests before trying again.'):
          synchronized?'Response ready.':'Response finished, but the cart could not be refreshed. Check it before continuing.');
      } else { busy=false;$('composer').querySelector('button').disabled=false;$('composer').setAttribute('aria-busy','false'); }
    }
  };
  function showPreview(data, stage) {const root=$('preview');root.replaceChildren();root.hidden=false;approval=stage;const snap=data.preview;root.append(node('p','REVIEW YOUR ORDER','eyebrow'),node('h2',stage==='AWAITING_HIGH_VALUE_APPROVAL'?'One more confirmation':'Please review your cart'),node('p','Synthetic order · no payment or real delivery'));if(snap.items.some(i=>i.availability_source==='simulated-listed'))root.append(node('p','Availability is assumed for this simulation; live stock is unknown.','fine'));snap.items.forEach(i=>{const line=node('div',undefined,'preview-item');line.append(node('span',`${i.quantity} × ${i.name}` + (Object.hasOwn(i,'spice_level') ? (Number.isInteger(i.spice_level) && i.spice_level >= 1 && i.spice_level <= 5 ? ` · listed spice ${i.spice_level}/5` : ' · spice unknown') : '')),node('strong',money(i.unit_price_paise*i.quantity)));root.append(line)});root.append(node('h3','Modelled item total '+money(snap.total_paise)),node('p',`Budget ${money(snap.constraints.budget_paise)} · profile ${snap.constraints.diet}${snap.constraints.request_diet ? ' · this order ' + snap.constraints.request_diet : ''} · allergens: ${[...new Set(snap.constraints.profile_allergens.concat(snap.constraints.request_allergens))].join(', ')||'none specified'}${snap.constraints.min_spice_level == null && snap.constraints.max_spice_level == null ? '' : ' · listed spice ' + (snap.constraints.min_spice_level ?? '1') + '–' + (snap.constraints.max_spice_level ?? '5') + '/5'}`),node('p','Fees and taxes are not modelled. '+(snap.eta_minutes == null ? 'ETA is unavailable.' : 'Demo ETA: '+snap.eta_minutes+' minutes.')+' Cross-contact cannot be ruled out. Expires '+new Date(data.expires_at).toLocaleTimeString(), 'fine'));if(stage==='AWAITING_HIGH_VALUE_APPROVAL')root.append(node('p','This total is above ₹2,000. Please confirm the amount a second time.'));const actions=node('div',undefined,'actions'),approve=node('button',stage==='AWAITING_HIGH_VALUE_APPROVAL'?'Confirm amount and place simulated order':'Approve simulated order','primary'), decline=node('button','Not now','secondary');approve.onclick=async()=>{approve.disabled=true;try{const result=await post('approve',{stage:stage==='AWAITING_HIGH_VALUE_APPROVAL'?'high_value':'order',review_id:data.review_id});if(result.status!=='OK'){announce(result.message+(result.recovery_expires_at?' Recovery window ends '+new Date(result.recovery_expires_at).toLocaleString()+'.':''));if(result.status==='UNKNOWN'){root.hidden=true;showRecovery({stage:stage==='AWAITING_HIGH_VALUE_APPROVAL'?'high_value':'order',review_id:data.review_id})}else if(!result.message.includes('no longer current'))root.hidden=true;return}if(result.approval==='AWAITING_HIGH_VALUE_APPROVAL'){showPreview(result.preview,result.approval);return}root.hidden=true;approval=null;if(result.cart)renderCart(result.cart);product.completedOrder(result.order);announce('Simulated order placed.');}catch(e){root.hidden=true;showRecovery({stage:stage==='AWAITING_HIGH_VALUE_APPROVAL'?'high_value':'order',review_id:data.review_id});announce('The placement response was interrupted. Check its outcome before continuing.')}finally{approve.disabled=false}};decline.onclick=async()=>{try{const result=await post('decline',{review_id:data.review_id});root.hidden=true;approval=null;announce(result.status==='OK'?'Preview declined. Your cart is unchanged.':result.message)}catch(e){root.hidden=true;announce('Could not confirm the decline. Review the cart again.')}};actions.append(approve,decline);root.append(actions);approve.focus({preventScroll:true});root.scrollIntoView({behavior:'instant',block:'start'});}
  $('review').onclick=async()=>{$('preview').hidden=true;approval=null;try{const data=await post('preview');if(data.status!=='OK'){announce(data.message);return}product.openCheckout();showPreview(data.preview,data.approval)}catch(e){announce(e.message)}};
  function showContractRecovery() {
    contractUnresolved = true;
    if (cart) renderCart(cart);
    const root = $('contract-recovery');
    root.replaceChildren(node('h2', 'Order change outcome unknown'),
      node('p', 'The change may still be in flight. Check the current state before continuing; checking will not repeat the change.'));
    const check = node('button', 'Check order change', 'secondary');
    check.onclick = async () => {
      check.disabled = true;
      try {
        const result = await post('contract/recover');
        if (result.cart) renderCart(result.cart);
        announce(result.message);
        if (['APPLIED','REJECTED','NOT_APPLIED','NONE'].includes(result.status)) {
          contractUnresolved = false; root.hidden = true; if (cart) renderCart(cart);
        }
      } catch (error) { announce(error.message); }
      finally { check.disabled = false; }
    };
    root.append(check); root.hidden = false; check.focus({preventScroll:true});
    root.scrollIntoView({behavior:'instant',block:'center'});
  }
  function showRecovery(retry=null){
    stopTracking();
    recoveryActive = true;
    product.mountRecovery();
    $('cart').inert = true;
    $('recommendations').inert = true;
    $('review').disabled = true;
    const root=$('order');root.replaceChildren(node('p','PLACEMENT OUTCOME UNKNOWN','eyebrow'),node('h2','Check your order status'),node('p','The response was lost. Do not place another order while the outcome is unknown.'));root.hidden=false;const check=node('button','Check outcome','secondary');check.onclick=async()=>{try{let retried=null;if(retry){try{retried=await post('approve/retry',retry);}catch(_){/* Check the authoritative recovery path below. */}}const result=['OK','NOT_COMMITTED'].includes(retried?.status)?retried:await post('recover');if(result.status==='NOT_COMMITTED'){const state=await fetch('/api/genie/state',{cache:'no-store'});if(!state.ok){announce('The placement did not commit, but the cart could not be refreshed. Check again.');return;}const current=await state.json();if(!current.cart || current.cart_scope!==currentCartScope){announce('The session changed. Sign back into the original account to check the cart.');return;}recoveryActive=false;$('cart').inert=false;$('recommendations').inert=false;renderCart(current.cart);root.replaceChildren(node('p','NO ORDER PLACED','eyebrow'),node('h2','No placement committed'),node('p','The previous approval is no longer valid. Review a new preview before placing a simulated order.'));approval=null;announce('No placement committed. Review a new preview before ordering.');}else if(result.status==='OK'){if(result.read_only){const root=$('order');root.replaceChildren(node('p','READ-ONLY RECOVERY','eyebrow'),node('h2','Simulated order: '+result.order.state),node('p','This check is read-only. No new order was placed.'));root.hidden=false}else {
      const state = await fetch('/api/genie/state');
      if (state.ok) {
        recoveryActive = false;
        $('cart').inert = false;
        $('recommendations').inert = false;
        renderCart((await state.json()).cart);
      }
    }
    announce('Simulated order found.')}else announce(result.message+(result.recovery_expires_at?' Recovery window ends '+new Date(result.recovery_expires_at).toLocaleString()+'.':''))}catch(e){announce(e.message)}};root.append(check);}
  let trackingTimer = null;
  let trackingStream = null;
  let trackingGeneration = 0;
  function stopTracking() {
    trackingGeneration += 1;
    if (trackingStream) trackingStream.close();
    trackingStream = null;
    clearTimeout(trackingTimer);
    trackingTimer = null;
  }

  function showOrder(order) {
    stopTracking();
    lastOrder = order.order_id;
    const generation = trackingGeneration;
    const root = $('order');
    const stateLabel = order.state.toLowerCase().replaceAll('_', ' ');
    root.dataset.orderId = order.order_id;
    root.replaceChildren(node('p', 'SIMULATED ORDER', 'eyebrow'),
      node('h2', 'Order ' + stateLabel));
    root.hidden = false;
    const description = node('p', 'No food will be delivered and no payment was taken.');
    const trackingStatus = node('p', 'Status updates automatically while this page is open.', 'fine');
    trackingStatus.setAttribute('role', 'status');
    const timeline = node('ol');
    const evidenceStatus = node('p', undefined, 'fine');
    function renderDecisionEvidence(evidence) {
      if (!evidence || evidence.status==='NOT_CAPTURED') {
        evidenceStatus.hidden=true;
        return;
      }
      evidenceStatus.hidden=false;
      if (evidence.status==='VERIFIED_AGAINST_REVIEWED_CHECKOUT') {
        const placement=evidence.approval==='EXACT_TOTAL_ACKNOWLEDGED'
          ? 'The recorded order matches the checkout with the confirmed total.'
          : 'The recorded order matches the reviewed checkout.';
        evidenceStatus.textContent=evidence.execution==='CANCELLED' ? placement+' Cancellation is recorded.' : placement;
      } else {
        evidenceStatus.textContent='The checkout evidence could not be verified.';
      }
    }
    renderDecisionEvidence(order.decision_evidence);
    timeline.setAttribute('aria-label', 'Simulated order timeline');
    function renderTimeline(entries) {
      timeline.replaceChildren();
      for (const entry of entries || []) {
        const step = node('li');
        step.append(node('strong', entry.state.toLowerCase().replaceAll('_', ' ')),
          node('span', new Date(entry.at).toLocaleTimeString()));
        timeline.append(step);
      }
    }
    renderTimeline(order.timeline);
    const actions = node('div', undefined, 'actions');
    const refresh = node('button', 'Refresh status', 'secondary');
    const cancel = node('button', 'Cancel order', 'secondary');
    const terminal = ['DELIVERED', 'CANCELLED'].includes(order.state);
    cancel.disabled = terminal || (order.state !== 'PLACED' && order.state !== 'available to track');

    async function updateStatus(action, automatic = false) {
      try {
        const result = await post('order/' + action, {order_id: order.order_id});
        if (generation !== trackingGeneration) return;
        if (result.status !== 'OK') {
          if (automatic) trackingStatus.textContent = 'Status unavailable. Retrying shortly.';
          else announce(result.message || 'Check the cancellation outcome before retrying.');
          return;
        }
        if (automatic && result.data.state === order.state) {
          renderDecisionEvidence(result.data.decision_evidence);
          trackingStatus.textContent = 'Status updates automatically while this page is open.';
          return;
        }
        showOrder(result.data);
        announce('Simulated status: ' + result.data.state);
      } catch (error) {
        if (generation !== trackingGeneration) return;
        if (automatic) trackingStatus.textContent = 'Status unavailable. Retrying shortly.';
        else announce(error.message);
      } finally {
        if (automatic && generation === trackingGeneration) {
          trackingTimer = setTimeout(() => updateStatus('track', true), 10000);
        }
      }
    }

    refresh.onclick = () => updateStatus('track');
    cancel.onclick = async () => {
      cancel.disabled = true;
      try { await updateStatus('cancel'); }
      finally { if (generation === trackingGeneration) cancel.disabled = false; }
    };
    const recoverCancel=node('button','Check cancellation outcome','secondary');recoverCancel.type='button';
    recoverCancel.onclick=async()=>{recoverCancel.disabled=true;try{
      const response=await fetch('/api/genie/orders/cancellations',{cache:'no-store'});if(!response.ok)throw Error('Cancellation recovery unavailable.');
      const recent=(await response.json()).operations.filter(item=>item.order_id===order.order_id);
      if(!recent.length){announce('No identified cancellation is recorded. Check the order before trying again.');return;}
      const recovered=await post(`orders/cancellations/${encodeURIComponent(recent[0].operation_id)}/reconcile`);
      if(recovered.status==='UNKNOWN'){announce('Cancellation outcome is unconfirmed. Check again before retrying.');return;}
      announce(recovered.status==='COMMITTED'?'Cancellation was recorded.':'The identified cancellation did not commit.');
      await updateStatus('track');
    }catch(_){announce('Cancellation outcome is unavailable. Check again before retrying.');}finally{recoverCancel.disabled=false;}};
    actions.append(refresh,cancel,recoverCancel);
    root.append(description, trackingStatus, timeline, evidenceStatus, actions);
    if (!terminal) {
      // Start polling even when the browser cannot construct an SSE client.
      trackingTimer = setTimeout(() => updateStatus('track', true), 10000);
      try {
        if (typeof EventSource === 'function') {
          trackingStream = new EventSource('/api/genie/order/events?order_id=' + encodeURIComponent(order.order_id));
        }
      } catch {
        trackingStream = null;
      }
      if (!trackingStream) {
        trackingStatus.textContent = 'Checking order status automatically.';
        return;
      }
      trackingStream.addEventListener('status', event => {
        if (generation !== trackingGeneration) return;
        try {
          const update = JSON.parse(event.data);
          if (update.order_id !== order.order_id || !update.simulated) return;
          if (update.state === order.state) {
            renderTimeline(update.timeline);
            renderDecisionEvidence(update.decision_evidence);
            trackingStatus.textContent = 'Live order updates are connected.';
          }
          else {
            showOrder(update);
            announce('Simulated status: ' + update.state);
          }
        } catch {
          trackingStatus.textContent = 'Status update unavailable. Checking again shortly.';
        }
      });
      trackingStream.onerror = () => {
        if (generation === trackingGeneration) {
          trackingStatus.textContent = 'Live updates unavailable. Checking status automatically.';
        }
      };
    }
  }
  let accountActive = false;
  function showAccountState(data) {
    accountActive = data.account;
    $('city-check-results').replaceChildren();
    $('location-mode').hidden = data.account || !data.profile.use_demo_location;
    document.body.classList.add('in-session');
    $('session-label').textContent = data.account ? 'ACCOUNT' : 'TEMPORARY SESSION';
    $('profile-link').hidden = !data.account;
    $('settings').hidden = false;
    $('logout').hidden = !data.account;
    $('history').hidden = !data.account;
    $('chat-panel').hidden = false;
    $('provider').textContent = providerLabel(data.provider);
    if (data.account) {
      for (const field of $('profile-form').elements) {
        if (field.name in data.profile) field.value = data.profile[field.name] ?? '';
      }
    }
    renderCart(data.cart);
    checkCartMarker(data.cart_scope);
    void loadSavedCartReviews();
    void refreshPendingCartOperations();
    void restoreRequestDraft();
    if (data.preview && !cartEditUnknown) showPreview(data.preview, data.approval);
    if (data.contract_recovery === 'UNKNOWN') showContractRecovery();
    if (data.approval === 'PLACEMENT_UNKNOWN') showRecovery();
    const route = product.route();
    if (pendingInvite && data.account && route.page === 'home') {
      product.setSession(data);
      product.go('/group', {replace: true});
    } else {
      product.setSession(data);
    }
  }

  window.addEventListener('storage', async event => {
    if (!currentCartScope || event.key !== cartMarker()) return;
    if (event.newValue) { showCartRecovery(); return; }
    try {
      const response = await fetch('/api/genie/state', {cache:'no-store'});
      if (!response.ok) return;
      const data = await response.json();
      if (data.cart_scope !== currentCartScope || localStorage.getItem(cartMarker())) return;
      $('cart-recovery').hidden = true; cartControlsBlocked(false); renderCart(data.cart);
      announce('Cart checked in another tab. Review its current contents.');
    } catch (error) { announce('Could not refresh the cart. Check it before editing.'); }
  });

  $('credentials').onsubmit = async event => {
    event.preventDefault();
    const fields = Object.fromEntries(new FormData(event.target));
    const submit = event.target.querySelector('button[type=submit]');
    submit.disabled = true;
    try {
      await post('login', fields);
      location.assign(product.nextPath(pendingInvite ? '/group' : '/genie'));
    } catch (error) { announce(error.message); }
    finally { submit.disabled = false; }
  };
  $('profile-form').onsubmit = async e => {
    e.preventDefault();
    const {username, password, ...profile} = Object.fromEntries(new FormData(e.target));
    const submit = $('profile-submit');
    submit.disabled = true;
    profile.budget = Number(profile.budget);
    profile.allergens = profile.allergens.split(',').map(value => value.trim()).filter(Boolean);
    for (const key of ['latitude','longitude']) profile[key] = profile[key] === '' ? null : Number(profile[key]);
    try {
      if (accountActive) {
        const result = await post('profile', profile);
        $('preview').hidden = true;
        const state = await fetch('/api/genie/state');
        if (state.ok) showAccountState(await state.json());
        announce(result.cart_needs_review ? 'Profile saved. Your cart is unchanged and needs review before checkout.' : result.cart_cleared ? 'Profile saved. The cart was cleared.' : 'Profile saved.');
      } else {
        const result = await post('signup', {username, password, profile});
        e.target.elements.password.value = '';
        $('credentials').elements.username.value = username;
        product.go(product.authPath('/login', product.nextPath('/genie')));
        announce(result.message);
      }
    } catch (error) { announce(error.message); }
    finally { submit.disabled = false; }
  };
  $('logout').onclick = async () => {
    voice?.dispose();
    try { await post('logout'); location.assign('/'); }
    catch (error) { announce(error.message); }
  };
  $('history').onclick = async () => {
    const list = $('recent-orders');
    const refresh = $('history');
    refresh.disabled = true;
    list.replaceChildren(node('li', 'Loading order history…'));
    try {
      const response = await fetch('/api/genie/orders');
      if (!response.ok) throw Error('Order history is unavailable.');
      const {orders} = await response.json();
      list.replaceChildren();
      const usualResponse = await fetch('/api/genie/usual');
      if (usualResponse.ok) {
        const {suggestion} = await usualResponse.json();
        if (suggestion) {
          const row = node('li');
          row.append(node('p', 'Your usual: ' + suggestion.quantity + ' × ' + suggestion.name +
            ' · ordered ' + suggestion.count + ' times · last ordered ' +
            new Date(suggestion.last_ordered_at).toLocaleDateString()));
          const add = node('button', 'Add usual to cart', 'secondary');
          add.onclick = () => edit(suggestion.dish_id, suggestion.quantity);
          row.append(add, node('p', 'Current availability, restrictions and price are checked when added. Review the cart before ordering.', 'fine'));
          list.append(row);
        }
      }
      if (!orders.length) list.append(node('li','No simulated orders yet.'));
      for (const order of orders) {
        const row = node('li');
        const title = node('strong', order.state.toLowerCase().replaceAll('_', ' ') + ' · ' + money(order.snapshot.total_paise));
        const details = node('p', order.snapshot.items.map(item => item.quantity + ' × ' + item.name).join(', '), 'fine');
        const button = product.link('Track order', '/orders/' + encodeURIComponent(order.order_id), 'secondary');
        row.append(title, details, button);
        list.append(row);
      }
    } catch (error) { list.replaceChildren(node('li', error.message)); }
    finally { refresh.disabled = cartEditUnknown; }
  };
  const contextForm=$('context-form');
  const contextSubmit=contextForm.querySelector('button[type=submit]');
  const contextLocation=$('context-location');
  const contextWithdraw=$('context-withdraw');
  let contextGeneration=0;
  function clearContextDisplay() {
    contextGeneration++;
    contextForm.reset();
    contextForm.elements.timezone.value=window.twiggyContextLocation.localTimezone(window.Intl);
    contextLocation.disabled=false;
    contextSubmit.disabled=false;
    contextWithdraw.disabled=false;
    $('context-result').textContent='';
  }
  clearContextDisplay();
  contextLocation.onclick=async()=>{
    const generation=++contextGeneration;
    contextLocation.disabled=true;
    $('context-result').textContent='Requesting approximate device location…';
    try {
      const position=await window.twiggyContextLocation.approximate(navigator.geolocation);
      if(generation!==contextGeneration)return;
      contextForm.elements.latitude.value=String(position.latitude);contextForm.elements.longitude.value=String(position.longitude);
      $('context-result').textContent='Approximate coordinates are ready. Select Request weather and submit to send them to the provider.';
    } catch (_) {
      if(generation===contextGeneration)$('context-result').textContent='Device location unavailable. You can enter coordinates or continue without weather.';
    } finally {if(generation===contextGeneration)contextLocation.disabled=false;}
  };
  contextWithdraw.addEventListener('click', async () => {
    const generation=++contextGeneration;
    contextWithdraw.disabled=true;contextSubmit.disabled=true;contextLocation.disabled=true;
    try {
      await post('context',{timezone_name:'UTC'});
      if(generation!==contextGeneration)return;
      contextForm.elements.weather.checked=false;contextForm.elements.rank.checked=false;
      contextForm.elements.latitude.value='';contextForm.elements.longitude.value='';
      $('context-result').textContent='Weather consent and temporary context preferences withdrawn.';
    } catch (_) {
      if(generation===contextGeneration)$('context-result').textContent='Could not confirm withdrawal. Try again.';
    } finally {
      if(generation===contextGeneration){contextWithdraw.disabled=false;contextSubmit.disabled=false;contextLocation.disabled=false;}
    }
  });
  $('context-form').addEventListener('submit', async event => {
    event.preventDefault(); const form=event.currentTarget, weather=form.elements.weather.checked;
    const lat=form.elements.latitude.value, lon=form.elements.longitude.value;
    if (weather && (lat === '' || lon === '')) { $('context-result').textContent='Enter both coordinates to request weather.'; return; }
    const cuisine=form.elements.cuisine.value.trim();
    if (form.elements.rank.checked && !cuisine) { $('context-result').textContent='Enter a cuisine to use the temporary ranking rule.'; return; }
    const generation=++contextGeneration;
    contextSubmit.disabled=true;contextWithdraw.disabled=true;contextLocation.disabled=true;
    try {
      const context=await post('context',{timezone_name:form.elements.timezone.value,weather_consent:weather,
        latitude:weather ? Number(lat) : null, longitude:weather ? Number(lon) : null,
        ranking_rules:form.elements.rank.checked ? [{trigger:form.elements.trigger.value,cuisine}] : []});
      if(generation!==contextGeneration)return;
      let detail=`Local time: ${context.local_time}. Meal period: ${context.meal_period.replace('_',' ')}.`;
      if (weather) detail += context.weather.status === 'FRESH' ? ` Weather: ${context.weather.temperature_c}°C, provider ${context.weather.source}, reported ${context.weather.valid_at}.` : ` Weather: ${context.weather.status.toLowerCase().replaceAll('_',' ')}.`;
      if(context.ranking_rule_count) detail+=' Your temporary cuisine rule applies only when its context is current.';
      $('context-result').textContent=detail;
      if (weather && context.weather.status === 'FRESH' && context.weather.source === 'Open-Meteo') {
        const attribution=node('a',' Weather data by Open-Meteo'); attribution.href='https://open-meteo.com/';
        attribution.target='_blank'; attribution.rel='noopener noreferrer'; $('context-result').append(attribution);
        const license=node('a',' (CC BY 4.0)');license.href='https://creativecommons.org/licenses/by/4.0/';
        license.target='_blank';license.rel='noopener noreferrer';$('context-result').append(license);
      }
    } catch (error) {
      if(generation===contextGeneration)$('context-result').textContent='Context is unavailable. You can continue ordering.';
    } finally {
      if(generation===contextGeneration){contextSubmit.disabled=false;contextWithdraw.disabled=false;contextLocation.disabled=false;}
    }
  });
  let groupState=null, groupScope=null, groupInviteId=null, groupRender=0;
  let invitationStorage=null;
  try {invitationStorage=window.sessionStorage;} catch (_) { /* The URL fragment remains until joining. */ }
  const pendingInvite=window.twiggyGroupInvitation.capture(location,history,invitationStorage);
  if (pendingInvite) { $('group-token').value=pendingInvite; $('group-planning').open=true; }
  const discardInvite=node('button','Discard invitation','secondary');discardInvite.type='button';
  discardInvite.onclick=()=>{window.twiggyGroupInvitation.clear(location,history,invitationStorage);$('group-token').value='';$('group-status').textContent='Invitation discarded.';};
  $('group-token').parentElement.insertAdjacentElement('afterend',discardInvite);
  function groupReady() { return groupState && groupScope===currentCartScope; }
  function rememberedGroup() {
    if (!currentCartScope) return null;
    try { return sessionStorage.getItem('twiggy-open-group:' + currentCartScope); }
    catch (_) { return null; }
  }
  function rememberGroup(id) {
    const key = 'twiggy-open-group:' + currentCartScope;
    try {
      if (id) sessionStorage.setItem(key, id);
      else sessionStorage.removeItem(key);
    } catch (_) { /* The group remains usable without tab storage. */ }
  }
  async function addGroupDish(dishId) {
    if (!groupReady()) {
      const remembered = rememberedGroup();
      if (!remembered) { product.go('/group'); return; }
      try { await showGroup(remembered); }
      catch (error) { announce(error.message); return; }
    }
    const scope = groupScope;
    const id = groupState.group_id;
    const mine = groupState.members.find(member => member.mine);
    try {
      const items = window.twiggyGroupSelection.add(mine?.items, dishId);
      if (items === null) {
        announce('That dish is already in your group basket. Change its quantity in the group controls.');
        return;
      }
      await post(`groups/${encodeURIComponent(id)}/selections`, {
        expected_revision: groupState.revision, expected_selection_revision: groupState.selection_revision, items
      });
      if (scope !== currentCartScope) return;
      await showGroup(id);
      announce('Dish added to your group. Review the basket before checkout.');
    } catch (_) {
      if (scope === currentCartScope) announce('The selection change could not be confirmed. Refresh the group before retrying.');
    }
  }
  function showGroupRoute(id) {
    product.go('/group?' + new URLSearchParams({id}), {focus: false});
  }
  async function showGroup(id) {
    const render = ++groupRender;
    const scope=currentCartScope; groupState=null; groupScope=null;
    const response=await fetch('/api/genie/groups/'+encodeURIComponent(id),{cache:'no-store'});
    if (!response.ok) throw Error('Group unavailable. Sign in or check the reference.');
    const state=await response.json(); if (!scope || scope!==currentCartScope) throw Error('Your session changed. Open the group again.');
    const missing = [...new Set(state.members.flatMap(member => member.items.map(item => item.dish_id)))]
      .filter(dishId => !knownGroupDishes.has(dishId)).slice(0, 100);
    if (missing.length) {
      try {
        const query = new URLSearchParams(missing.map(dishId => ['id', dishId]));
        const labels = await fetch('/api/catalog/dish-labels?' + query);
        if (labels.ok) {
          for (const [dishId, name] of Object.entries((await labels.json()).dishes)) knownGroupDishes.set(dishId, name);
        }
      } catch (_) { /* Use listing references when display names are unavailable. */ }
    }
    if (render !== groupRender || scope !== currentCartScope) return;
    groupState=state; groupScope=scope; $('group-id').value=state.group_id;
    rememberGroup(state.group_id);
    const root=$('group-details'); root.replaceChildren();
    root.append(node('p',`Group ${state.role.toLowerCase()} · Basket ${state.budget_status.toLowerCase().replaceAll('_',' ')} · Checkout requires host review`));
    root.append(node('p',state.allow_multiple_restaurants?'Multiple restaurants enabled for simulated group orders.':'This group currently uses one restaurant.','fine'));
    if(state.role==='PARTICIPANT'){
      const leave=node('button','Leave this group','secondary');leave.type='button';
      root.append(node('p','To leave, remove your own selections and unlock your shares. If a shared basket includes you, the group must review and approve a basket without your shares first. Leaving invalidates the current checkout review.','fine'),leave);
      leave.onclick=async()=>{if(!groupReady())return;leave.disabled=true;try{
        const result=await post(`groups/${encodeURIComponent(state.group_id)}/leave`,{expected_revision:groupState.revision});
        if(result.status!=='LEFT')throw Error();groupState=null;groupScope=null;rememberGroup(null);root.replaceChildren(node('p','You left the group.','fine'));$('group-id').value='';product.go('/group',{replace:true,focus:false});$('group-status').textContent='You left. The remaining group must review its basket again.';
      }catch(error){$('group-status').textContent=error.message||'Leave could not be completed. Review your selections and shared portions first.';}finally{leave.disabled=false;}};
    }
    if(state.role==='HOST'){
      const policy=node('button',state.allow_multiple_restaurants?'Use one restaurant':'Allow multiple restaurants','secondary');policy.type='button';
      policy.onclick=async()=>{if(!groupReady())return;try{
        await post(`groups/${state.group_id}/restaurant-policy`,{expected_revision:groupState.revision,allow_multiple:!state.allow_multiple_restaurants});
        await showGroup(state.group_id);$('group-status').textContent='Restaurant policy changed. Review selections and checkout again.';
      }catch(_){$('group-status').textContent='Could not change restaurant policy. Refresh the group.';}};root.append(policy);
    }
    const participants = node('div', undefined, 'participant-grid');
    root.append(participants);
    for (const member of [...state.members].sort((a, b) => Number(b.mine) - Number(a.mine))) {
      const box=node('article', undefined, 'participant-card');
      box.append(node('h3', member.mine ? 'You' : 'Participant'),
        node('p', member.status.toLowerCase().replaceAll('_',' '), 'pill'));
      if (!member.items.length) box.append(node('p', 'No individual dishes selected.', 'fine'));
      for (const item of member.items) box.append(node('p',`${groupDishLabel(item.dish_id)} × ${item.quantity}${item.locked?' (locked)':''}`,'fine'));
      if (state.role==='HOST' && !member.mine) {
        const reviewRemoval=node('button','Review participant removal','secondary');
        reviewRemoval.type='button';reviewRemoval.onclick=()=>requestDepartureReview(reviewRemoval,member.member_id);
        const remove=node('button','Remove participant','secondary');remove.type='button';
        remove.onclick=async()=>{if(!groupReady())return;remove.disabled=true;try{
          await post(`groups/${encodeURIComponent(state.group_id)}/members/${encodeURIComponent(member.member_id)}/remove`,
            {expected_revision:groupState.revision});
          await showGroup(state.group_id);
          announce('Participant removed. Review the remaining basket again before checkout.');
        }catch(error){$('group-status').textContent=error.message||'Could not remove participant. Refresh the group.';}finally{remove.disabled=false;}};
        box.append(reviewRemoval,remove);
      }
      participants.append(box);
    }
    const requirementsPanel = node('details');
    requirementsPanel.append(node('summary', 'Your group requirements'));
    const requirementForm=node('form',undefined,'form-grid'), savedRequirements=state.own_requirements?.values || {};
    requirementForm.append(node('p','Your additional group requirements remain private to your account. Your account restrictions still apply. Saving changes requires the basket to be checked again.','fine'));
    const dietLabel=node('label','Additional diet '),groupDiet=node('select');
    for(const [value,label] of [['','None'],['veg','Vegetarian'],['jain','Jain'],['eggetarian','Eggetarian'],['nonveg','No additional diet']]){const option=node('option',label);option.value=value;groupDiet.append(option);} groupDiet.value=savedRequirements.diet||'';dietLabel.append(groupDiet);requirementForm.append(dietLabel);
    const groupFields={};
    for(const [key,label,type] of [['allergens','Additional allergen exclusions, comma separated','text'],['quantity','Total portions','number'],['min_spice_level','Minimum listed spice (1–5)','number'],['max_spice_level','Maximum listed spice (1–5)','number'],['max_eta_minutes','Maximum ETA in minutes','number'],['cuisine','Preferred cuisine','text']]) {
      const wrap=node('label',label+' '),input=node('input');input.type=type;
      input.value=Array.isArray(savedRequirements[key])?savedRequirements[key].join(', '):String(savedRequirements[key]??'');
      input.maxLength=500;wrap.append(input);requirementForm.append(wrap);groupFields[key]=input;
    }
    requirementForm.append(node('button','Save my group requirements','secondary'));
    requirementForm.onsubmit=async event=>{event.preventDefault();if(!groupReady())return;try{
      const requirements={};if(groupDiet.value)requirements.diet=groupDiet.value;
      for(const [key,input] of Object.entries(groupFields)){
        const value=input.value.trim();if(!value)continue;
        if(key==='allergens')requirements[key]=value.split(',').map(x=>x.trim()).filter(Boolean);
        else if(input.type==='number'){if(!/^(0|[1-9]\d*)$/.test(value))throw Error('Use whole numbers.');requirements[key]=Number(value);}
        else requirements[key]=value;
      }
      await post(`groups/${state.group_id}/requirements`,{expected_revision:groupState.revision,expected_requirements_revision:state.own_requirements?.revision||0,requirements});
      await showGroup(state.group_id);$('group-status').textContent='Requirements saved. Review the basket.';
    }catch(_){$('group-status').textContent='Requirements could not be saved. Check values and refresh the group.';}};
    requirementsPanel.append(requirementForm);
    root.append(requirementsPanel, product.link('Browse dishes to add', '/restaurants', 'secondary'));
    const mine=state.members.find(x=>x.mine); const form=node('form',undefined,'form-grid');
    if (mine?.items?.length) {
      const controls=node('div'); controls.append(node('h3','Your group selections'));
      for (const item of mine.items) {
        const line=node('div'); line.append(node('span',`${groupDishLabel(item.dish_id)} × ${item.quantity}${item.locked?' (locked)':''} `));
        for (const [action,label] of [['decrease','−'],['increase','+'],['remove','Remove'],['lock',item.locked?'Unlock':'Lock']]) {
          const button=node('button',label,'secondary'); button.type='button';
          button.setAttribute('aria-label',`${label} ${groupDishLabel(item.dish_id)}`);
          button.disabled=item.locked && action!=='lock';
          button.onclick=async()=>{if(!groupReady())return;
            if(action==='lock' && item.locked && !window.confirm('Unlock this protected selection? It can then be changed in a separate step.'))return;
            try {
              const items=window.twiggyGroupSelection.change(mine.items,item.dish_id,action);
              button.disabled=true;
              await post(`groups/${state.group_id}/selections`,{expected_revision:groupState.revision,expected_selection_revision:groupState.selection_revision,items});
              await showGroup(state.group_id);$('group-status').textContent='Group selections saved. Review the basket.';
            } catch (_) {$('group-status').textContent='The selection change could not be confirmed. Refresh the group before retrying.';}
            finally {button.disabled=false;}
          }; line.append(button);
        }
        controls.append(line);
      }
      root.append(controls);
    }
    form.append(node('p','Advanced editor: one selection per line as dish ID, quantity, locked (yes or no). Unlock a protected selection in a separate save before changing it.'));
    const choices=node('textarea');choices.rows=3;choices.maxLength=4000;choices.setAttribute('aria-label','My group selections');
    choices.value=(mine?.items || []).map(item=>`${item.dish_id},${item.quantity},${item.locked?'yes':'no'}`).join('\n');
    form.append(choices,node('button','Save my selections','secondary'));
    form.onsubmit=async event=>{event.preventDefault();if(!groupReady())return;try{
      const items=choices.value.split('\n').map(x=>x.trim()).filter(Boolean).map(line=>{
        const parts=line.split(',').map(x=>x.trim());
        if(parts.length!==3 || !parts[0] || !/^[1-9]\d*$/.test(parts[1]) || !['yes','no'].includes(parts[2].toLowerCase())) throw Error('Invalid selection');
        return {dish_id:parts[0],quantity:Number(parts[1]),locked:parts[2].toLowerCase()==='yes'};
      });
      await post(`groups/${state.group_id}/selections`,{expected_revision:groupState.revision,expected_selection_revision:groupState.selection_revision,items});
      await showGroup(state.group_id);$('group-status').textContent='Selections saved.';
    }catch(_){$('group-status').textContent='Selections could not be saved. Check the format, refresh and review requirements.';}};
    const advancedSelections=node('details');advancedSelections.append(node('summary','Advanced selection editor'),form);root.append(advancedSelections);
    const budgetForm=node('form',undefined,'form-grid');
    const budgetLabel=node('label','Budget in rupees (blank removes the selected limit) '),budgetInput=node('input');
    budgetInput.type='number';budgetInput.min='0';budgetInput.max='10000000';budgetInput.step='0.01';budgetLabel.append(budgetInput);
    const sharedLabel=node('label','Shared group budget '),shared=node('input');shared.type='checkbox';shared.disabled=state.role!=='HOST';sharedLabel.append(shared);
    budgetForm.append(budgetLabel,sharedLabel,node('button','Save budget','secondary'));
    budgetForm.onsubmit=async event=>{event.preventDefault();if(!groupReady())return;try{
      const budget=budgetInput.value===''?null:Math.round(Number(budgetInput.value)*100);
      await post(`groups/${state.group_id}/budget`,{expected_revision:groupState.revision,budget_paise:budget,shared:shared.checked});
      await showGroup(state.group_id);$('group-status').textContent='Budget saved. Review the group basket.';
    }catch(_){$('group-status').textContent='Budget could not be saved. Refresh the group.';}};
    root.append(budgetForm);
    // The quote is an additional hypothetical dish, not a selection or order.
    // All restrictions and budgets are checked by the authoritative endpoint.
    if(state.role==='HOST') {
      const sharedQuote=node('details');sharedQuote.append(node('summary','Preview a shared-dish cost split'),
        node('p','This is a quote for an additional dish on top of saved selections. Cost weights split its listed price; they are not nutritional serving sizes. The quote does not change the basket or authorize checkout.','fine'));
      const quoteForm=node('form',undefined,'form-grid'), quoteResult=node('div');quoteResult.setAttribute('aria-live','polite');
      const dishLabel=node('label','Dish from group selections '),dishSelect=node('select');
      const dishIds=[...new Set(state.members.flatMap(member=>(member.items||[]).map(item=>item.dish_id)))];
      for(const id of dishIds){const option=node('option',groupDishLabel(id));option.value=id;dishSelect.append(option);}
      dishLabel.append(dishSelect);quoteForm.append(dishLabel);
      const quantityLabel=node('label','Additional dish quantity '),quantity=node('input');
      quantity.type='number';quantity.min='1';quantity.max='20';quantity.step='1';quantity.value='1';quantity.required=true;quantityLabel.append(quantity);quoteForm.append(quantityLabel);
      const members=state.members.map((member,index)=>{
        const label=node('label',(member.mine?'You':'Participant '+(index+1))+' cost weight (0 excludes) '),weight=node('input');
        weight.type='number';weight.min='0';weight.max='10000';weight.step='1';weight.value='0';weight.required=true;label.append(weight);quoteForm.append(label);return {member,weight};
      });
      const submit=node('button','Check cost split','secondary');submit.type='submit';submit.disabled=!dishIds.length;
      if(!dishIds.length)quoteForm.append(node('p','Add a group selection to choose a dish for this preview.','fine'));
      quoteForm.append(submit,quoteResult);
      quoteForm.onsubmit=async event=>{event.preventDefault();if(!groupReady())return;submit.disabled=true;
        const revision=groupState.revision,scope=currentCartScope;
        try{
          const body=window.twiggySharedQuote.build(revision,dishSelect.value,Number(quantity.value),members.map(({member,weight})=>({member_id:member.member_id,weight:Number(weight.value)})));
          const result=await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/quote`,body);
          if(scope!==currentCartScope||!groupReady()||groupState.revision!==revision)return;
          quoteResult.replaceChildren();
          if(result.status!=='VERIFIED_QUOTE'){quoteResult.append(node('p','The split could not be verified. Refresh the group, check requirements and budgets, and try again.','fine'));return;}
          quoteResult.append(node('p',`Additional dish subtotal ${money(result.subtotal_paise)} · Proposed group subtotal ${money(result.proposed_group_subtotal_paise)}.`));
          for(const share of result.shares){const index=members.findIndex(row=>row.member.member_id===share.member_id);if(index<0)throw Error('Unexpected participant');
            quoteResult.append(node('p',`${members[index].member.mine?'You':'Participant '+(index+1)}: ${money(share.cost_paise)}`,'fine'));}
          quoteResult.append(node('p','Quote only. Your basket is unchanged and shared-dish checkout is not available from this preview.','fine'));
          const requestReview=node('button','Request participant planning review','secondary');requestReview.type='button';
          requestReview.onclick=async()=>{if(!groupReady()||scope!==currentCartScope||groupState.group_id!==state.group_id||groupState.revision!==revision)return;requestReview.disabled=true;let created=false;
            try{const saved=await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/reviews`,{...body,quote_id:result.quote_id,expected_bindings:result.bindings});
              if(scope!==currentCartScope)return;
              if(saved.status!=='PREPARED')throw Error('Review unavailable');
              created=true;
              quoteResult.append(node('p','Planning review created. Participants can review their own cost below. The basket is unchanged; the host must apply the approved selection and review a separate checkout.','fine'));
            }catch(_){quoteResult.append(node('p','Review could not be created or the quote changed. Check the group before trying again.','fine'));}
            finally{requestReview.disabled=created;}};
          quoteResult.append(requestReview);
          const replaceReview=node('button','Review replacement of active shared dish','secondary');replaceReview.type='button';
          replaceReview.onclick=async()=>{replaceReview.disabled=true;try{
            const old=await fetch(`/api/genie/groups/${encodeURIComponent(state.group_id)}/shared-dish/selection`,{cache:'no-store'});
            if(!old.ok)throw Error();const selected=await old.json();
            if(!['ACTIVE','STALE'].includes(selected.status)||typeof selected.selection_id!=='string')throw Error();
            const saved=await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/replacement-reviews`,{...body,selection_id:selected.selection_id,quote_id:result.quote_id,expected_bindings:result.bindings});
            if(saved.status!=='PREPARED')throw Error();
            quoteResult.append(node('p','Replacement review created. All affected participants must approve before the host applies it. The current shared dish stays in place until then.','fine'));
          }catch(_){quoteResult.append(node('p','Replacement review unavailable. Check the active selection, participant shares and current group state.','fine'));}finally{replaceReview.disabled=false;}};
          quoteResult.append(replaceReview);
          if(body.shares.reduce((sum,share)=>sum+share.weight,0)===body.quantity){
            const propose=node('button','Propose whole purchased units','secondary');propose.type='button';
            quoteResult.append(node('p','The weights add up to the quantity, so each weight can represent whole purchased units. This is not a nutritional serving size. Participants must review and approve the group proposal before the host can apply it.','fine'),propose);
            propose.onclick=async()=>{if(!groupReady()||scope!==currentCartScope||groupState.group_id!==state.group_id||groupState.revision!==revision)return;propose.disabled=true;let created=false;
              try{const proposal=await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/whole-units/propose`,{...body,quote_id:result.quote_id,expected_bindings:result.bindings});
                if(scope!==currentCartScope)return;
                if(proposal.status!=='PREPARED'||typeof proposal.proposal_id!=='string')throw Error();
                created=true;quoteResult.append(node('p','Group proposal created. Open group reviews to inspect and approve it. The basket is unchanged until the host applies it; no checkout was authorized.','fine'));
              }catch(_){quoteResult.append(node('p','Proposal could not be created. Check selections, locked items, requirements and the current group state.','fine'));}
              finally{propose.disabled=created;}};
          }
        }catch(_){quoteResult.replaceChildren(node('p','The quote is unavailable. Check the dish, at least two positive whole-number weights, and the current group state.','fine'));}
        finally{submit.disabled=!dishIds.length;}
      };
      sharedQuote.append(quoteForm);root.append(sharedQuote);
    }
    const sharedReviews=node('div'),listShared=node('button','Show shared-dish planning reviews','secondary');listShared.type='button';
    const sharedBase=`groups/${encodeURIComponent(state.group_id)}/shared-dish/reviews`;
    async function showSharedReview(id){
      const response=await fetch('/api/genie/'+sharedBase+'/'+encodeURIComponent(id),{cache:'no-store'});
      if(!response.ok)throw Error('Review unavailable');const value=await response.json();
      if(scope!==currentCartScope||!groupReady()||groupState.group_id!==state.group_id)return;
      sharedReviews.replaceChildren(node('p',`Planning review ${value.status}. This review does not change the basket or authorize checkout.`, 'fine'),
        node('p',`${groupDishLabel(value.dish_id)} × ${value.quantity} · subtotal ${money(value.subtotal_paise)}`));
      if(value.replacement){let detail=`This replaces ${groupDishLabel(value.replacement.dish_id)} × ${value.replacement.quantity}.`;
        if(value.replacement.my_cost_paise!==null)detail+=` Your previous share was ${money(value.replacement.my_cost_paise)}.`;
        sharedReviews.append(node('p',detail,'fine'));}
      const own=(value.shares||[]).find(share=>share.mine);
      if(own)sharedReviews.append(node('p',`Your cost share ${money(own.cost_paise)}${own.approved?' · approved':''}. Cost weights are not nutritional serving sizes.`, 'fine'));
      if(value.approval_required){const approve=node('button','Approve my planning share','secondary');approve.type='button';approve.onclick=async()=>{approve.disabled=true;try{
        await post(sharedBase+'/'+encodeURIComponent(id)+'/approve');await showSharedReview(id);
      }catch(_){$('group-status').textContent='The review changed or approval could not be confirmed. Open it again.';}finally{approve.disabled=false;}};sharedReviews.append(approve);}
      if(own?.approved){const revoke=node('button','Revoke my planning approval','secondary');revoke.type='button';revoke.onclick=async()=>{revoke.disabled=true;try{
        const response=await fetch('/api/genie/'+sharedBase+'/'+encodeURIComponent(id)+'/approval',{method:'DELETE',headers:{'X-Twiggy-Request':'1'}});
        if(!response.ok)throw Error();await showSharedReview(id);
      }catch(_){$('group-status').textContent='Approval could not be revoked. Check the review again.';}finally{revoke.disabled=false;}};sharedReviews.append(revoke);}
      if(state.role==='HOST' && value.all_approved){
        const apply=node('button','Apply approved shared selection','secondary');apply.type='button';apply.onclick=async()=>{
          if(!groupReady()||scope!==currentCartScope)return;apply.disabled=true;
          try{const result=value.replacement ? await post(sharedBase+'/'+encodeURIComponent(id)+'/replace',{selection_id:value.replacement.selection_id}) : await post(sharedBase+'/'+encodeURIComponent(id)+'/apply');
            if(result.status!==(value.replacement?'REPLACED':'APPLIED'))throw Error();await showGroup(state.group_id);
            $('group-status').textContent='Shared selection applied. Review a separate checkout before ordering.';
          }catch(_){$('group-status').textContent='The selection could not be applied. Check the group and approvals before retrying.';}
          finally{apply.disabled=false;}
        };sharedReviews.append(apply);
      }
      if(state.role==='HOST' && value.status==='PREPARED'){const withdraw=node('button','Withdraw planning review','secondary');withdraw.type='button';withdraw.onclick=async()=>{withdraw.disabled=true;try{
        const outcome=await post(sharedBase+'/'+encodeURIComponent(id)+'/withdraw');
        if(outcome.status!=='WITHDRAWN')throw Error();
        if(scope===currentCartScope&&groupReady()&&groupState.group_id===state.group_id)
          sharedReviews.replaceChildren(node('p','Planning review withdrawn. The basket is unchanged.','fine'));
      }catch(_){$('group-status').textContent='Review could not be withdrawn. Check it again.';}finally{withdraw.disabled=false;}};sharedReviews.append(withdraw);}
    }
    listShared.onclick=async()=>{listShared.disabled=true;try{
      const response=await fetch('/api/genie/'+sharedBase,{cache:'no-store'});if(!response.ok)throw Error();const value=await response.json();
      if(scope!==currentCartScope||!groupReady()||groupState.group_id!==state.group_id)return;sharedReviews.replaceChildren();
      if(!Array.isArray(value.review_ids))throw Error();
      if(!value.review_ids.length)sharedReviews.append(node('p','No shared-dish planning reviews.','fine'));
      for(const id of value.review_ids){const open=node('button','Open shared-dish review','secondary');open.type='button';open.onclick=()=>showSharedReview(id).catch(()=>{$('group-status').textContent='Review unavailable or stale.';});sharedReviews.append(open);
        const revoke=node('button','Revoke my approval for this review','secondary');revoke.type='button';revoke.onclick=async()=>{revoke.disabled=true;try{
          const response=await fetch('/api/genie/'+sharedBase+'/'+encodeURIComponent(id)+'/approval',{method:'DELETE',headers:{'X-Twiggy-Request':'1'}});
          if(!response.ok)throw Error();$('group-status').textContent='Your planning approval was revoked, if present. The basket is unchanged.';
        }catch(_){$('group-status').textContent='Approval could not be revoked. Check your group session.';}finally{revoke.disabled=false;}};sharedReviews.append(revoke);
      }
    }catch(_){$('group-status').textContent='Shared-dish planning reviews are unavailable.';}finally{listShared.disabled=false;}};
    root.append(listShared,sharedReviews);
    const basketBase=`groups/${encodeURIComponent(state.group_id)}/shared-basket`, basketArea=node('div');
    const basketOpen=node('button','Check combined shared basket','secondary');basketOpen.type='button';
    basketOpen.onclick=async()=>{basketOpen.disabled=true;try{
      const response=await fetch('/api/genie/'+basketBase,{cache:'no-store'});if(!response.ok)throw Error();const value=await response.json();
      if(scope!==currentCartScope)return;basketArea.replaceChildren();
      if(!['ACTIVE','STALE'].includes(value.status)||!Array.isArray(value.items)){basketArea.append(node('p',value.status==='STALE'?'Shared basket needs a new review.':'No combined shared basket is active.','fine'));return;}
      basketArea.append(node('p',`${value.status==='STALE'?'Historical total; current facts need review: ':'Combined basket total '}${money(value.total_paise)}.`));
      if(value.individual_only)basketArea.append(node('p','All remaining selections are individual. Review the revised group basket before checkout.','fine'));
      for(const item of value.items){basketArea.append(node('p',`${groupDishLabel(item.dish_id)} × ${item.quantity} · ${money(item.subtotal_paise)}${item.my_share?' · your cost '+money(item.my_share.cost_paise):''}${item.lock_count?' · '+item.lock_count+' participant lock(s)':''}`,'fine'));
        if(item.my_share){const lock=node('button',`${item.my_lock?'Unlock':'Lock'} my share of ${groupDishLabel(item.dish_id)}`,'secondary');lock.type='button';
          lock.disabled=!item.my_lock&&value.status!=='ACTIVE';lock.onclick=async()=>{lock.disabled=true;try{
            await post(basketBase+'/selections/'+encodeURIComponent(item.selection_id)+'/lock',{expected_revision:groupState.revision,locked:!item.my_lock});
            await showGroup(state.group_id);announce('Lock updated. Review the basket again before checkout.');
          }catch(_){announce('Lock could not be changed. Refresh the group and review.');}finally{lock.disabled=false;}};basketArea.append(lock);}}
      if(state.role==='HOST'){
        if(value.status==='STALE'){
          const rereview=node('button','Request a fresh basket review','secondary');rereview.type='button';
          rereview.onclick=async()=>{rereview.disabled=true;try{
            await post(basketBase+'/rereview',{expected_revision:groupState.revision});
            announce('Fresh basket review requested. Every current participant must approve.');
          }catch(_){announce('The current basket needs explicit repair before it can be reviewed.');}finally{rereview.disabled=false;}};
          basketArea.append(rereview);
        }
        const repair=node('button','Find a verified basket repair','secondary');repair.type='button';repair.onclick=async()=>{repair.disabled=true;try{
          const result=await post(basketBase+'/repair',{expected_revision:groupState.revision});
          if(result.status==='PREPARED'&&Array.isArray(result.alternatives)){
            const choices=node('div');choices.append(node('p','Choose a repair to inspect. Every participant must approve the selected basket.','fine'));
            result.alternatives.forEach((alternative,index)=>{const choice=node('button',`Inspect repair ${index+1} · ${money(alternative.total_paise)} · ${alternative.changed_selections} dishes changed · ${alternative.changed_allocations||0} cost allocations changed`,'secondary');choice.type='button';choice.onclick=async()=>{
              await listBasket.onclick();const target=[...basketReviews.querySelectorAll('button')].find(button=>button.dataset.reviewId===alternative.review_id);
              if(target)target.click();else announce('This review is no longer available.');};choices.append(choice);});basketArea.append(choices);
            announce('Repair choices are ready for review.');
          }else announce(result.message||'No verified repair found.');
        }catch(_){announce('Repair could not be checked. Refresh the group and review its requirements.');}finally{repair.disabled=false;}};if(!value.individual_only)basketArea.append(repair);
        const remove=node('button',value.individual_only?'Retire this basket review':'Remove combined shared basket','secondary');remove.type='button';remove.onclick=async()=>{try{
          await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/selection/${encodeURIComponent(value.basket_id)}/remove`,{expected_revision:groupState.revision});await showGroup(state.group_id);
        }catch(_){announce('Could not remove the basket. Refresh and review.');}};basketArea.append(remove);
        const preview=node('button','Review combined simulated checkout','secondary');preview.type='button';preview.disabled=value.status!=='ACTIVE';preview.onclick=async()=>{try{
          const draft=await post(`groups/${encodeURIComponent(state.group_id)}/fractional-checkout`,{expected_revision:groupState.revision});
          basketArea.append(node('p',`Review ${money(draft.snapshot.total_paise)} for a simulated order. No payment or delivery.`));
          const confirm=node('button','Approve simulated combined order','secondary');confirm.type='button';confirm.onclick=async()=>{confirm.disabled=true;try{
            const marker='twiggy-fractional-checkout:'+scope;if(localStorage.getItem(marker)){announce('Check the earlier shared checkout before starting another.');return;}
            localStorage.setItem(marker,JSON.stringify({group_id:state.group_id,checkout_id:draft.checkout_id}));
            const result=await post(`groups/${encodeURIComponent(state.group_id)}/fractional-checkout/${encodeURIComponent(draft.checkout_id)}/approve`,{stage:'order'});
            if(result.status==='COMMITTED'){localStorage.removeItem(marker);announce('Simulated order placed. Check shared orders for your receipt.');}
            else if(result.status==='HIGH_VALUE_APPROVAL_REQUIRED'){
              const amount=node('input');amount.type='number';amount.min='0';amount.step='0.01';amount.setAttribute('aria-label','Confirm exact combined order total in rupees');
              const high=node('button','Confirm high-value order','secondary');high.type='button';high.onclick=async()=>{high.disabled=true;try{
                if(!/^\d+(?:\.\d{1,2})?$/.test(amount.value.trim()))throw Error();
                const placed=await post(`groups/${encodeURIComponent(state.group_id)}/fractional-checkout/${encodeURIComponent(draft.checkout_id)}/approve`,{stage:'high_value',acknowledgement:Math.round(Number(amount.value)*100)});
                if(placed.status!=='COMMITTED')throw Error();localStorage.removeItem(marker);announce('Simulated order placed. Check shared orders.');
              }catch(_){announce('Order outcome is unconfirmed. Check shared orders before retrying.');}};basketArea.append(node('p',`Additional approval for ${money(result.total_paise)}.`),amount,high);
            }else announce('Order outcome is unconfirmed. Check shared orders.');
          }catch(_){announce('Order outcome is unconfirmed. Check shared orders before retrying.');}};basketArea.append(confirm);
        }catch(_){announce('Combined checkout needs a fresh review.');}};basketArea.append(preview);
      }
    }catch(_){announce('Combined shared basket unavailable.');}finally{basketOpen.disabled=false;}};
    root.append(basketOpen,basketArea);
    const mixedBase=`groups/${encodeURIComponent(state.group_id)}/mixed-basket/reviews`,mixedArea=node('div');
    if(state.role==='HOST'){
      const discover=node('button','Find group basket repairs','secondary');discover.type='button';
      discover.onclick=async()=>{discover.disabled=true;try{
        if(scope!==currentCartScope||!groupReady()||groupState.revision!==state.revision)return;
        const result=await post(`groups/${encodeURIComponent(state.group_id)}/mixed-basket/repair`,{expected_revision:state.revision});
        mixedArea.replaceChildren();
        if(!Array.isArray(result.alternatives)||!result.alternatives.length){mixedArea.append(node('p','No verified repair was found within the search limit. Review unavailable items, locks and participant requirements.','fine'));return;}
        mixedArea.append(node('p','Review the new costs and which approvals are still needed. Purchased quantities, weights and locks stay fixed.','fine'));
        for(const [index,option] of result.alternatives.entries()){
          const changes=option.review_reason==='updated_price_or_evidence' ? 'same selections, updated evidence' :
            `${option.changed_personal} personal and ${option.changed_shared} shared changes`;
          const button=node('button',`Inspect repair ${index+1} · ${money(option.total_paise)} · ${changes}`,'secondary');button.type='button';
          button.onclick=async()=>{await showMixed.onclick();const open=[...mixedArea.querySelectorAll('button')].find(item=>item.dataset.reviewId===option.review_id);if(open)await open.onclick();else announce('This review is no longer available.');};mixedArea.append(button);
        }
        if(!result.search_complete)mixedArea.append(node('p','This bounded search did not examine every possible basket.','fine'));
      }catch(_){announce('Mixed repair could not be verified. Review the basket and try again.');}finally{discover.disabled=false;}};
      root.append(discover);
      const editor=node('details');editor.append(node('summary','Review personal and shared replacements together'),
        node('p','Enter listed dish references for the selections to repair. Quantities and existing shared weights stay unchanged. Each participant reviews their own before-and-after cost and must approve; no order is placed.','fine'));
      const prepare=node('button','Prepare replacement fields','secondary'),fields=node('div');prepare.type='button';
      prepare.onclick=async()=>{prepare.disabled=true;try{
        const response=await fetch('/api/genie/'+basketBase,{cache:'no-store'});if(!response.ok)throw Error();const current=await response.json();
        if(scope!==currentCartScope||!groupReady()||groupState.revision!==state.revision)return;
        if(!['ACTIVE','STALE'].includes(current.status)||!Array.isArray(current.items)||!current.items.length)throw Error();
        fields.replaceChildren();const people=[];
        for(const [index,member] of state.members.entries()){
          const choices=[];for(const item of (member.items||[])){
            const label=node('label',`${member.mine?'Your':'Participant '+(index+1)+'’s'} ${groupDishLabel(item.dish_id)} × ${item.quantity}${item.locked?' (locked)':''}: listed replacement reference `),input=node('input');
            input.value=item.dish_id;input.required=true;input.disabled=Boolean(item.locked);label.append(input);fields.append(label);choices.push({item,input});
          }people.push({member,choices});
        }
        const shared=current.items.map(item=>{const label=node('label',`Shared ${groupDishLabel(item.dish_id)} × ${item.quantity}${item.lock_count?' (participant locked)':''}: listed replacement reference `),input=node('input');
          input.value=item.dish_id;input.required=true;input.disabled=Boolean(item.lock_count);label.append(input);fields.append(label);return {item,input};});
        const submit=node('button','Request mixed basket review','secondary');submit.type='button';submit.onclick=async()=>{submit.disabled=true;try{
          if(scope!==currentCartScope||!groupReady()||groupState.revision!==state.revision)return;
          const personal=people.map(({member,choices})=>({member_id:member.member_id,items:choices.map(({item,input})=>({dish_id:input.value.trim(),quantity:item.quantity}))}));
          const replacements=shared.map(({item,input})=>({selection_id:item.selection_id,dish_id:input.value.trim()}));
          const review=await post(mixedBase,{expected_revision:state.revision,personal,shared:replacements});
          if(review.status!=='PREPARED')throw Error();announce('Mixed review prepared. Every participant must inspect and approve it.');
        }catch(_){announce('The complete replacement could not be verified. Check dish references, locks and budgets.');}finally{submit.disabled=false;}};fields.append(submit);
      }catch(_){announce('An existing shared basket is needed for mixed repair.');}finally{prepare.disabled=false;}};
      editor.append(prepare,fields);root.append(editor);
    }
    const showMixed=node('button','Show mixed basket reviews','secondary');showMixed.type='button';
    showMixed.onclick=async()=>{showMixed.disabled=true;try{
      const response=await fetch('/api/genie/'+mixedBase,{cache:'no-store'});if(!response.ok)throw Error();const data=await response.json();mixedArea.replaceChildren();
      if(!Array.isArray(data.review_ids))throw Error();if(!data.review_ids.length)mixedArea.append(node('p','No pending mixed reviews.','fine'));
      for(const id of data.review_ids){const open=node('button','Inspect mixed review','secondary');open.type='button';open.dataset.reviewId=id;open.onclick=async()=>{try{
        const result=await fetch('/api/genie/'+mixedBase+'/'+encodeURIComponent(id),{cache:'no-store'});if(!result.ok)throw Error();const review=await result.json();
        if(scope!==currentCartScope||review.status!=='PREPARED')return;
        mixedArea.replaceChildren(node('p',`Proposed group subtotal ${money(review.total_paise)}. Your cost: ${review.my_before_paise==null?'unavailable':money(review.my_before_paise)} → ${review.my_after_paise==null?'unavailable':money(review.my_after_paise)}. Earlier personal amounts use current listings; shared amounts use the previous review.`));
        if(review.host_removal){
          const index=state.members.findIndex(member=>member.member_id===review.departure_member_id);
          if(index>=0) mixedArea.append(node('p',state.members[index].mine?
            'The host requested this reallocation before removing you from the group.':
            `The host requested this reallocation before removing participant ${index+1} from the group.`));
        }
        for(const [label,items] of [['Your previous selections',review.before_personal],['Your proposed selections',review.after_personal]]){
          mixedArea.append(node('strong',label));for(const item of items)mixedArea.append(node('p',`${groupDishLabel(item.dish_id)} × ${item.quantity}${item.locked?' · locked':''}`,'fine'));
        }
        for(const change of (review.personal_changes||[]).filter(change=>!change.mine)){
          const index=state.members.findIndex(member=>member.member_id===change.member_id);
          const describe=items=>items.length?items.map(item=>`${groupDishLabel(item.dish_id)} × ${item.quantity}${item.locked?' (locked)':''}`).join(', '):'none';
          mixedArea.append(node('p',`Participant ${index+1}: ${describe(change.before_items)} → ${describe(change.after_items)}.`,'fine'));
        }
        for(const conversion of (review.conversions||[])){
          const index=state.members.findIndex(member=>member.member_id===conversion.member_id);
          mixedArea.append(node('p',`Shared selection ${groupDishLabel(conversion.dish_id)} × ${conversion.quantity} becomes participant ${index+1}'s individual selection. Review the revised costs before approval.`,'fine'));
        }
        for(const [label,items] of [['Previous shared',review.before_shared],['Proposed shared',review.after_shared]])for(const item of items)
          mixedArea.append(node('p',`${label}: ${groupDishLabel(item.dish_id)} × ${item.quantity} · ${money(item.subtotal_paise)}${item.my_share?' · your cost '+money(item.my_share.cost_paise)+' · your weight '+item.my_share.weight+' of '+item.total_weight:''}`,'fine'));
        if(review.approval_required){
          const allowEquivalent=node('input');allowEquivalent.type='checkbox';
          if(review.equivalent_scope_available){
            const label=node('label');
            label.append(allowEquivalent,document.createTextNode(' Keep my approval for another pending review if my selections, shared allocations, safety facts, costs and restaurant totals stay the same.'));
            mixedArea.append(label);
          }
          const approve=node('button','Approve this complete mixed basket','secondary');approve.type='button';approve.onclick=async()=>{approve.disabled=true;try{
          await post(mixedBase+'/'+encodeURIComponent(id)+'/approve'+(allowEquivalent.checked?'?allow_equivalent=true':''));announce('Mixed basket approval recorded.');await open.onclick();
        }catch(_){announce('Approval is unavailable; review the current basket.');}finally{approve.disabled=false;}};mixedArea.append(approve);}
        else {if(review.approval_carried)mixedArea.append(node('p','Your earlier approval applies because your reviewed obligations are unchanged.'));
          const revoke=node('button','Revoke my mixed basket approval','secondary');revoke.type='button';revoke.onclick=async()=>{revoke.disabled=true;try{
          const response=await fetch('/api/genie/'+mixedBase+'/'+encodeURIComponent(id)+'/approval',{method:'DELETE',headers:{'X-Twiggy-Request':'1'}});
          if(!response.ok)throw Error();announce('Mixed basket approval revoked.');await open.onclick();
        }catch(_){announce('Approval could not be revoked.');}finally{revoke.disabled=false;}};mixedArea.append(revoke);}
        if(state.role==='HOST'&&review.all_approved){const apply=node('button','Apply approved mixed basket','secondary');apply.type='button';apply.onclick=async()=>{apply.disabled=true;try{
          await post(mixedBase+'/'+encodeURIComponent(id)+'/apply');await showGroup(state.group_id);announce('Mixed basket applied. Review checkout separately.');
        }catch(_){announce('The mixed review changed or needs renewed approval.');}finally{apply.disabled=false;}};mixedArea.append(apply);}
      }catch(_){announce('Mixed review is unavailable or stale.');}};mixedArea.append(open);}
    }catch(_){announce('Mixed reviews are unavailable.');}finally{showMixed.disabled=false;}};
    root.append(showMixed,mixedArea);
    async function requestDepartureReview(button,targetMemberId){
      button.disabled=true;try{
        if(scope!==currentCartScope||!groupReady()||groupState.revision!==state.revision)return;
        const request={expected_revision:state.revision};
        if(targetMemberId)request.target_member_id=targetMemberId;
        const result=await post(`groups/${encodeURIComponent(state.group_id)}/mixed-basket/departure-repair`,request);
        if(scope!==currentCartScope||!groupReady()||groupState.revision!==state.revision)return;
        mixedArea.replaceChildren();
        if(!Array.isArray(result.alternatives)||!result.alternatives.length){
          announce(result.message||'No reallocation is required or the group needs another decision.');return;
        }
        mixedArea.append(node('p','Choose a reallocation to review. All current participants must approve. Membership changes separately after the approved review is applied.','fine'));
        for(const [index,option] of result.alternatives.entries()){
          const button=node('button',`Inspect departure option ${index+1} · ${money(option.total_paise)}`,'secondary');button.type='button';
          button.onclick=async()=>{await showMixed.onclick();const open=[...mixedArea.querySelectorAll('button')].find(item=>item.dataset.reviewId===option.review_id);if(open)await open.onclick();else announce('This review is no longer available.');};
          mixedArea.append(button);
        }
        mixedArea.scrollIntoView({block:'nearest'});
      }catch(error){announce(error.message||'Departure reallocation could not be verified. Check the participant locks and the current basket.');}finally{button.disabled=false;}
    }
    if(state.role==='PARTICIPANT'){
      const departure=node('button','Review my departure allocations','secondary');departure.type='button';
      departure.onclick=()=>requestDepartureReview(departure);
      root.append(departure);
    }
    if(state.role==='HOST'){
      const editor=node('details');editor.append(node('summary','Propose multiple shared dishes'),node('p','Each row purchases the listed quantity once. Weights divide cost, not nutritional portions. All group members review the complete basket.','fine'));
      const rows=node('div'),add=node('button','Add shared dish','secondary'),submit=node('button','Request combined basket review','secondary');add.type='button';submit.type='button';const entries=[];
      add.onclick=async()=>{const row=node('div'),identity=node('select'),dish=node('select'),quantity=node('input');
        identity.setAttribute('aria-label','Existing selection to change');const fresh=node('option','New selection');fresh.value='';identity.append(fresh);
        try{const current=await fetch('/api/genie/'+basketBase,{cache:'no-store'});if(current.ok){const currentBasket=await current.json();
          if(['ACTIVE','STALE'].includes(currentBasket.status)&&Array.isArray(currentBasket.items))for(const item of currentBasket.items){const option=node('option','Edit '+groupDishLabel(item.dish_id));option.value=item.selection_id;identity.append(option);}}}catch(_){/* New selections remain available. */}
        for(const id of [...new Set([...knownGroupDishes.keys(),...state.members.flatMap(member=>(member.items||[]).map(item=>item.dish_id))])]){const option=node('option',groupDishLabel(id));option.value=id;dish.append(option);}
        dish.setAttribute('aria-label','Shared dish');quantity.type='number';quantity.min='1';quantity.max='20';quantity.value='1';quantity.setAttribute('aria-label','Purchased quantity');row.append(identity,dish,quantity);
        const weights=state.members.map((member,index)=>{const label=node('label',(member.mine?'Your':'Participant '+(index+1))+' weight '),input=node('input');input.type='number';input.min='0';input.max='10000';input.value='0';label.append(input);row.append(label);return {member,input};});
        const remove=node('button','Remove row','secondary');remove.type='button';const entry={identity,dish,quantity,weights};remove.onclick=()=>{entries.splice(entries.indexOf(entry),1);row.remove();};row.append(remove);entries.push(entry);rows.append(row);};
      submit.onclick=async()=>{submit.disabled=true;try{
        const items=entries.map(entry=>({selection_id:entry.identity.value||null,dish_id:entry.dish.value,quantity:Number(entry.quantity.value),shares:entry.weights.filter(x=>Number(x.input.value)>0).map(x=>({member_id:x.member.member_id,weight:Number(x.input.value)}))}));
        await post(basketBase+'/reviews',{expected_revision:groupState.revision,items});announce('Combined basket review created. Every participant must approve it.');
      }catch(_){announce('Basket review could not be created. Check shares, limits and requirements.');}finally{submit.disabled=false;}};
      editor.append(add,rows,submit);root.append(editor);
    }
    const basketReviews=node('div'),listBasket=node('button','Show combined basket reviews','secondary');listBasket.type='button';
    listBasket.onclick=async()=>{try{const response=await fetch('/api/genie/'+basketBase+'/reviews',{cache:'no-store'});if(!response.ok)throw Error();const data=await response.json();basketReviews.replaceChildren();
      for(const id of data.review_ids){const open=node('button','Inspect combined basket review','secondary');open.type='button';open.dataset.reviewId=id;open.onclick=async()=>{try{
        const r=await fetch('/api/genie/'+basketBase+'/reviews/'+encodeURIComponent(id),{cache:'no-store'});if(!r.ok)throw Error();const value=await r.json();basketReviews.replaceChildren(node('p',`Combined total ${money(value.total_paise)}; this review does not authorize checkout.`));
        for(const item of (value.personal_items||[]))basketReviews.append(node('p',`Individual selections: ${groupDishLabel(item.dish_id)} × ${item.quantity} · ${money(item.subtotal_paise)}`,'fine'));
        for(const item of (value.previous_items||[]))basketReviews.append(node('p',`Before: ${groupDishLabel(item.dish_id)} × ${item.quantity} · ${money(item.subtotal_paise)}${item.my_share?' · your cost '+money(item.my_share.cost_paise)+' · your weight '+item.my_share.weight+' of '+item.total_weight:''}`,'fine'));
        for(const item of value.items)basketReviews.append(node('p',`Proposed: ${groupDishLabel(item.dish_id)} × ${item.quantity} · ${money(item.subtotal_paise)}${item.my_share?' · your cost '+money(item.my_share.cost_paise)+' · your weight '+item.my_share.weight+' of '+item.total_weight:''}${item.my_lock?' · locked by you':''}`,'fine'));
        if(value.approval_required){
          const consent=node('label'), equivalent=node('input');equivalent.type='checkbox';
          consent.append(equivalent,document.createTextNode(' Keep this approval if group membership changes and my selections, allocations, costs and restrictions stay the same.'));
          const yes=node('button','Approve combined basket','secondary');yes.type='button';
          yes.onclick=async()=>{try{
            await post(basketBase+'/reviews/'+encodeURIComponent(id)+'/approve'+(equivalent.checked?'?allow_equivalent=true':''));
            announce('Basket approval recorded.');
          }catch(_){announce('Approval needs a fresh review.');}};
          basketReviews.append(consent,yes);
        }
        if(state.role==='HOST'&&value.all_approved){const apply=node('button','Apply approved basket','secondary');apply.type='button';apply.onclick=async()=>{try{await post(basketBase+'/reviews/'+encodeURIComponent(id)+'/apply');await showGroup(state.group_id);announce('Basket applied. Review checkout separately.');}catch(_){announce('Basket changed; review again.');}};basketReviews.append(apply);}
      }catch(_){announce('Basket review unavailable.');}};basketReviews.append(open);}
    }catch(_){announce('Basket reviews unavailable.');}};root.append(listBasket,basketReviews);
    const sharedSelection=node('div'),checkSelection=node('button','Check shared selection','secondary');checkSelection.type='button';
    checkSelection.onclick=async()=>{checkSelection.disabled=true;try{
      const response=await fetch(`/api/genie/groups/${encodeURIComponent(state.group_id)}/shared-dish/selection`,{cache:'no-store'});
      if(!response.ok)throw Error();const value=await response.json();
      if(scope!==currentCartScope||!groupReady()||groupState.group_id!==state.group_id)return;
      sharedSelection.replaceChildren();
      if(value.status==='NONE'){sharedSelection.append(node('p','No shared selection is active.','fine'));return;}
      if(!['ACTIVE','STALE'].includes(value.status) || typeof value.selection_id!=='string')throw Error();
      sharedSelection.append(node('p',value.status==='ACTIVE' ? `${groupDishLabel(value.dish_id)} × ${value.quantity} · shared subtotal ${money(value.subtotal_paise)}.` : 'The shared selection is stale and needs a new review.','fine'));
      if(value.my_share)sharedSelection.append(node('p',`Your declared share: weight ${value.my_share.weight} of ${value.total_weight}; cost ${money(value.my_share.cost_paise)}. This is not a nutritional serving size.`,'fine'));
      if(state.role==='HOST'){
        const remove=node('button','Remove shared selection','secondary');remove.type='button';remove.onclick=async()=>{remove.disabled=true;try{
          await post(`groups/${encodeURIComponent(state.group_id)}/shared-dish/selection/${encodeURIComponent(value.selection_id)}/remove`,{expected_revision:groupState.revision});
          await showGroup(state.group_id);$('group-status').textContent='Shared selection removed. The ordinary group basket is unchanged.';
        }catch(_){$('group-status').textContent='Removal could not be confirmed. Refresh and check the group.';}finally{remove.disabled=false;}};sharedSelection.append(remove);
        if(value.status==='ACTIVE'){
          const preview=node('button','Review shared simulated checkout','secondary');preview.type='button';
          preview.onclick=async()=>{preview.disabled=true;try{
            if(localStorage.getItem('twiggy-fractional-checkout:'+scope)){announce('Check the earlier shared checkout before starting another.');return;}
            const draft=await post(`groups/${encodeURIComponent(state.group_id)}/fractional-checkout`,{expected_revision:groupState.revision});
            if(scope!==currentCartScope||draft.status!=='REVIEW')throw Error();
            const panel=node('div');panel.append(node('h3','Review simulated shared checkout'));
            for(const item of draft.snapshot.items)panel.append(node('p',`${item.quantity} × ${item.name} · ${item.restaurant_name}`,'fine'));
            panel.append(node('p',`Food subtotal ${money(draft.snapshot.total_paise)}. No payment or delivery is performed.`));
            const approve=node('button','Approve simulated shared order','secondary');approve.type='button';
            async function submit(stage,acknowledgement=null){
              approve.disabled=true;if(scope!==currentCartScope)return;
              try{localStorage.setItem('twiggy-fractional-checkout:'+scope,JSON.stringify({group_id:state.group_id,checkout_id:draft.checkout_id}));}
              catch(_){announce('Browser storage is unavailable. Checkout is paused so its outcome can be checked.');return;}
              try{const result=await post(`groups/${encodeURIComponent(state.group_id)}/fractional-checkout/${encodeURIComponent(draft.checkout_id)}/approve`,{stage,acknowledgement});
                if(result.status==='HIGH_VALUE_APPROVAL_REQUIRED'){
                  panel.append(node('p',`Additional approval required for ${money(result.total_paise)}.`));
                  const amount=node('input');amount.type='number';amount.min='0';amount.step='0.01';amount.setAttribute('aria-label','Confirm exact shared order total in rupees');
                  const confirm=node('button','Confirm high-value shared order','secondary');confirm.type='button';confirm.onclick=()=>{
                    const value=amount.value.trim();if(!/^\d+(?:\.\d{1,2})?$/.test(value)){announce('Enter the exact total.');return;}
                    confirm.disabled=true;void submit('high_value',Math.round(Number(value)*100));};panel.append(amount,confirm);
                }else if(result.status==='COMMITTED'){
                  localStorage.removeItem('twiggy-fractional-checkout:'+scope);
                  panel.replaceChildren(node('p','Simulated shared order placed. Use Check shared orders for status and your receipt.'));
                }else announce('Checkout outcome is unconfirmed. Check shared orders before trying again.');
              }catch(_){announce('Checkout outcome is unconfirmed. Check shared orders before trying again.');}
            }
            approve.onclick=()=>void submit('order');panel.append(approve);sharedSelection.append(panel);
          }catch(_){announce('Shared checkout is unavailable or needs a fresh review.');}finally{preview.disabled=false;}};
          sharedSelection.append(preview);
        }
      }
    }catch(_){$('group-status').textContent='Shared selection could not be checked.';}finally{checkSelection.disabled=false;}};
    root.append(checkSelection,sharedSelection);
    const reviews=node('div'),listReviews=node('button','Show group reviews','secondary');listReviews.type='button';
    async function showReview(proposalId){
      const response=await fetch(`/api/genie/groups/${encodeURIComponent(state.group_id)}/proposals/${encodeURIComponent(proposalId)}`,{cache:'no-store'});
      if(!response.ok)throw Error('Review unavailable or stale.');const data=await response.json();
      reviews.replaceChildren(node('p',`Review ${data.status}. ${data.status==='COMMITTED'?'Already applied; no checkout was authorized.':'Changes require each affected participant’s approval.'}`));
      const describeItems=items=>items.length?items.map(item=>`${item.dish_id} × ${item.quantity}${item.locked?' (locked)':''}`).join(', '):'none';
      for(const change of data.changes||[]){const before=change.before_items||[change.before].filter(Boolean),after=change.after_items||[change.after].filter(Boolean);reviews.append(node('p',`${change.mine?'Your selections':'Participant'}: ${describeItems(before)} → ${describeItems(after)}${change.approved?' · approved':''}`,'fine'));}
      if(data.approval_required){const approve=node('button','Approve my selection change','secondary');approve.type='button';approve.onclick=async()=>{try{await post(`groups/${state.group_id}/proposals/${proposalId}/approve`);await showReview(proposalId);}catch(_){$('group-status').textContent='Review expired or changed. Refresh the group.';}};reviews.append(approve);}
      if(state.role==='HOST' && data.all_approved){const apply=node('button','Apply approved group changes','secondary');apply.type='button';apply.onclick=async()=>{try{const outcome=await post(`groups/${state.group_id}/proposals/${proposalId}/apply`);await showGroup(state.group_id);$('group-status').textContent=outcome.replayed?'Changes were already applied.':'Approved group selections applied. No order was placed.';}catch(_){$('group-status').textContent='Outcome is unavailable or review changed. Check the review before retrying.';}};reviews.append(apply);}
    }
    listReviews.onclick=async()=>{try{const response=await fetch(`/api/genie/groups/${encodeURIComponent(state.group_id)}/proposals`,{cache:'no-store'});if(!response.ok)throw Error();const data=await response.json();reviews.replaceChildren();if(!data.proposal_ids.length)reviews.append(node('p','No recent group reviews.','fine'));for(const id of data.proposal_ids){const button=node('button','Open group review','secondary');button.type='button';button.onclick=()=>showReview(id).catch(()=>{$('group-status').textContent='Review unavailable or stale.';});reviews.append(button);}}catch(_){$('group-status').textContent='Group reviews unavailable.';}};
    root.append(listReviews,reviews);
    if (state.role==='HOST') {
      const allocation=node('form',undefined,'form-grid'), rows=[];
      allocation.append(node('h3','Compare a group basket'),node('p','Check the selections each person has saved. The bounded check supports up to 20 slots and 20 portions. It does not change selections or authorize checkout.','fine'));
      const candidateEditor=node('details');candidateEditor.append(node('summary','Customize candidate dishes (advanced)'),node('p','For each participant, enter one meal slot per line: quantity, followed by candidate dish IDs separated by commas. Search can be incomplete.','fine'));
      for(const [index,member] of state.members.entries()){
        const label=node('label',`${member.mine?'You':'Participant '+(index+1)} meal slots `), candidates=node('textarea');
        candidates.value=member.items.map(item=>`${item.quantity}, ${item.dish_id}`).join('\n')||'1, ';candidates.maxLength=1000;candidates.rows=2;label.append(candidates);
        candidateEditor.append(label);rows.push({member,candidates});
      }
      allocation.append(candidateEditor);
      const resultArea=node('div');resultArea.setAttribute('aria-live','polite');
      const planButton=node('button','Check allocation','secondary');planButton.value='allocation';const repairButton=node('button','Check repair','secondary');repairButton.value='repair';
      const automatic=node('button','Find individual selection repair','secondary');automatic.type='button';automatic.onclick=async()=>{automatic.disabled=true;try{
        const result=await post(`groups/${state.group_id}/repair/automatic`,{expected_revision:groupState.revision});
        resultArea.replaceChildren(node('p',`Individual repair: ${result.status}. ${result.reason||''}`));
        if(result.status==='FEASIBLE'){
          resultArea.append(node('p',`Independently checked · ${money(result.subtotal_paise)} · ${result.catalog_exhaustive?'Catalog candidates checked within solver bounds':'Candidate search was bounded'}.`,'fine'));
          if(result.shared_basket_requires_fresh_review)resultArea.append(node('p','Any applied individual change makes the shared basket require a fresh review before checkout.','fine'));
          for(const item of result.repair_review?.changes||[]){const before=item.before?`${groupDishLabel(item.before.dish_id)} × ${item.before.quantity}`:'none';resultArea.append(node('p',`${item.member_id===state.member_id?'You':'Participant'}: ${before} → ${groupDishLabel(item.after.dish_id)} × ${item.after.quantity}`,'fine'));}
          const review=node('button','Request participant review','secondary');review.type='button';review.onclick=async()=>{try{
            const proposal=await post(`groups/${state.group_id}/proposals`,{expected_revision:result.group_revision,slots:result.slots,assignment:result.assignments.map(item=>item.dish_id),expected_bindings:result.bindings});await showReview(proposal.proposal_id);
          }catch(_){announce('Repair changed or is unavailable. Refresh and try again.');}};resultArea.append(review);
        }
      }catch(_){resultArea.replaceChildren(node('p','Individual repair could not be checked. Refresh the group and its selections.'));}finally{automatic.disabled=false;}};
      allocation.append(planButton,repairButton,automatic,resultArea);
      allocation.onsubmit=async event=>{event.preventDefault();if(!groupReady())return;try{
        const slots=rows.flatMap(({member,candidates})=>{const lines=candidates.value.split('\n').map(x=>x.trim()).filter(Boolean);if(!lines.length)throw Error('Include every participant.');return lines.map(line=>{const [quantity,...choices]=line.split(',').map(x=>x.trim());if(!/^[1-9]\d*$/.test(quantity)||!choices.length||choices.some(x=>!x))throw Error('Invalid meal slot.');return {member_id:member.member_id,quantity:Number(quantity),candidates:choices};});});
        const mode=event.submitter?.value==='repair'?'repair':'allocation';
        const result=await post(`groups/${state.group_id}/${mode}`,{expected_revision:groupState.revision,slots,max_combinations:1000});
        resultArea.replaceChildren(node('p',`Allocation: ${result.status}. ${result.reason||''}`));
        if(result.status==='FEASIBLE'){
          resultArea.append(node('p',`Independently checked · Food subtotal ${money(result.subtotal_paise)} · Scope: ${result.solver_contract?.optimality_scope||'bounded search'}`,'fine'));
          for(const item of result.assignments)resultArea.append(node('p',`${item.member_id===state.member_id?'You':'Participant'}: ${item.dish_id} × ${item.quantity}`,'fine'));
          for(const [index,alternative] of (result.alternatives||[]).entries()){
            const summary=alternative.assignments.map(item=>`${item.member_id===state.member_id?'You':'Participant'}: ${item.dish_id} × ${item.quantity}`).join(' · ');
            resultArea.append(node('p',`Alternative ${index+1} · ${money(alternative.subtotal_paise)} · ${summary}`,'fine'));
          }
          if(result.repair_review){
            const repair=result.repair_review,delta=repair.current_listed_subtotal_delta_paise;
            resultArea.append(node('p',delta==null?'Earlier items cannot be priced from current listings.':`Change using current listed prices: ${money(delta)}. Historical prices are not inferred.`,'fine'));
            for(const item of repair.changes){const before=item.before?`${item.before.dish_id} × ${item.before.quantity}`:'none';resultArea.append(node('p',`${item.member_id===state.member_id?'You':'Participant'}: ${before} → ${item.after.dish_id} × ${item.after.quantity} (${item.outcome.toLowerCase().replaceAll('_',' ')})`,'fine'));}
          }
          const createReview=node('button','Request participant review','secondary');createReview.type='button';createReview.onclick=async()=>{try{const proposal=await post(`groups/${state.group_id}/proposals`,{expected_revision:result.group_revision,slots,assignment:result.assignments.map(item=>item.dish_id),expected_bindings:result.bindings});await showReview(proposal.proposal_id);}catch(_){$('group-status').textContent='Unable to create review. Refresh the group and check again.';}};resultArea.append(createReview);
          const verify=node('button','Check this basket again','secondary');verify.type='button';verify.onclick=async()=>{try{const checked=await post(`groups/${state.group_id}/allocation/verify`,{expected_revision:result.group_revision,slots,assignment:result.assignments.map(item=>item.dish_id),expected_bindings:result.bindings});$('group-status').textContent=checked.status==='VERIFIED'?'Basket rechecked; this does not authorize checkout.':'Basket needs a fresh review.';}catch(_){$('group-status').textContent='Could not recheck. Refresh the group.';}};resultArea.append(verify);
        }
      }catch(_){resultArea.replaceChildren(node('p','Allocation could not be checked. Ask each participant to save at least one selection, check the candidate choices, and refresh the group.'));}};
      root.append(allocation);
      const checkout=node('button','Review simulated group checkout','secondary');checkout.type='button';
      checkout.onclick=async()=>{if(!groupReady())return;const checkoutScope=currentCartScope;checkout.disabled=true;try{
        const preview=await post(`groups/${state.group_id}/checkout`,{expected_revision:groupState.revision});
        if(checkoutScope!==currentCartScope)return;
        const panel=node('div');panel.append(node('h3','Review simulated group order'));
        for(const item of preview.snapshot.items)panel.append(node('p',`${item.name} × ${item.quantity} · ${item.restaurant_name}`,'fine'));
        if(preview.snapshot.restaurant_partitions)panel.append(node('p','Restaurant orders are persisted together in this simulator. No external merchant order is placed.','fine'));
        panel.append(node('p',`Food subtotal ${money(preview.snapshot.total_paise)}. No payment or delivery is performed.`));
        const approve=node('button','Approve simulated group order','secondary');approve.type='button';
        async function submitApproval(stage,acknowledgement=null){
          approve.disabled=true;
          if(checkoutScope!==currentCartScope){$('group-status').textContent='Your session changed. Review the group again.';return;}
          try {localStorage.setItem('twiggy-group-checkout:'+checkoutScope,JSON.stringify({group_id:state.group_id,checkout_id:preview.checkout_id}));}
          catch(_){$('group-status').textContent='Browser storage unavailable. Checkout is paused so its outcome can be recovered.';return;}
          try{
            const result=await post(`groups/${state.group_id}/checkout/${preview.checkout_id}/approve`,{stage,acknowledgement});
            if(result.status==='HIGH_VALUE_APPROVAL_REQUIRED'){
              panel.append(node('p',`Additional approval required. Enter the exact total ${money(result.total_paise)} in rupees.`));
              const total=node('input');total.type='number';total.min='0';total.step='0.01';total.setAttribute('aria-label','Confirm exact group total in rupees');
              const confirm=node('button','Confirm high-value simulated order','secondary');confirm.type='button';confirm.onclick=()=>{const value=total.value.trim();if(!/^\d+(?:\.\d{1,2})?$/.test(value)){announce('Enter the exact total.');return;}confirm.disabled=true;submitApproval('high_value',Math.round(Number(value)*100));};panel.append(total,confirm);
            } else if(result.status==='COMMITTED'){
              try{localStorage.removeItem('twiggy-group-checkout:'+checkoutScope);}catch(_){}
              panel.replaceChildren(node('p','Simulated group order placed. No payment or delivery was performed.'));$('group-status').textContent='Group order placed. Use Check group orders for tracking.';
            } else {$('group-status').textContent='Checkout outcome is unconfirmed. Check the previous group checkout.';}
          }catch(_){$('group-status').textContent='Checkout outcome is unconfirmed. Check the previous group checkout before trying again.';}
        }
        approve.onclick=()=>submitApproval('order');panel.append(approve);root.prepend(panel);
      }catch(_){$('group-status').textContent='Checkout requires a current, verified selection for every participant. Refresh and review the group.';}finally{checkout.disabled=false;}};
      root.append(checkout);
      const invite=node('button','Create invitation','secondary');invite.type='button';invite.onclick=async()=>{if(!groupReady())return;try{const result=await post(`groups/${state.group_id}/invitations`,{expected_revision:groupState.revision});groupInviteId=result.invite_id;await showGroup(state.group_id);const link=node('input');link.readOnly=true;link.value=location.origin+'/group#group-invite='+result.token;link.setAttribute('aria-label','Invitation link');$('group-details').prepend(link);$('group-status').textContent='Share this one-use link privately.';}catch(_){$('group-status').textContent='Invitation unavailable. Refresh the group.';}};root.append(invite);
      if(groupInviteId){const revoke=node('button','Revoke latest invitation','secondary');revoke.type='button';revoke.onclick=async()=>{if(!groupReady())return;try{await post(`groups/${state.group_id}/invitations/${groupInviteId}/revoke`,{expected_revision:groupState.revision});groupInviteId=null;await showGroup(state.group_id);$('group-status').textContent='Invitation revoked.';}catch(_){$('group-status').textContent='Could not revoke invitation. Refresh the group.';}};root.append(revoke);}
    }
  }
  $('group-create').onclick=async()=>{try{const g=await post('groups',{});showGroupRoute(g.group_id);}catch(_){$('group-status').textContent='Sign in to create a group.';}};
  $('group-load').onclick=async()=>{try{const id = $('group-id').value.trim();if(!id) throw Error('Enter a group reference.');showGroupRoute(id);}catch(error){$('group-status').textContent=error.message;}};
  let closeGroupTracking=null, groupTrackingStatus=null;
  function stopGroupTracking(){
    closeGroupTracking?.();closeGroupTracking=null;
    groupTrackingStatus=null;
  }
  function watchGroupOrder(url, status, scope, extract, onStatus=()=>{}){
    if(groupTrackingStatus && groupTrackingStatus!==status && groupTrackingStatus.isConnected)
      groupTrackingStatus.textContent='Tracking paused. Select Track this order to resume.';
    stopGroupTracking();groupTrackingStatus=status;
    function showState(value){status.textContent=`Simulated order: ${value}. No payment or delivery.`;}
    closeGroupTracking=window.watchTwiggyGroupTracking({
      events:typeof EventSource==='undefined' ? null : new EventSource(url+'/events'),
      isActive:()=>scope===currentCartScope && status.isConnected,
      async read(signal){
        const response=await fetch(url,{cache:'no-store',signal});
        if(!response.ok)throw Error();
        return response.json();
      },
      onPush:showState,
      onSnapshot(result){
        const value=extract(result);
        if(typeof value!=='string')throw Error();
        showState(value);onStatus(result);
        if(value==='CANCELLED' || value==='DELIVERED')stopGroupTracking();
      },
      onFallback(){status.textContent='Live updates unavailable. Checking status automatically.';},
      onUnavailable(){status.textContent='Group status unavailable. Checking again shortly.';}
    });
  }
  window.addEventListener('pagehide',stopGroupTracking);
  $('group-orders').onclick=async()=>{stopGroupTracking();const root=$('group-order-results');root.replaceChildren();try{
    let groupId=$('group-id').value.trim(),marker=null;
    try{marker=JSON.parse(localStorage.getItem('twiggy-group-checkout:'+currentCartScope)||'null');}catch(_){}
    if(!groupId && marker)groupId=marker.group_id;
    if(!groupId)throw Error('Enter a group reference.');
    if(marker && marker.group_id===groupId){const pending=await fetch(`/api/genie/groups/${encodeURIComponent(groupId)}/checkout/${encodeURIComponent(marker.checkout_id)}`,{cache:'no-store'});if(!pending.ok)throw Error('Checkout outcome unavailable.');const status=await pending.json();
      if(status.status==='UNKNOWN')root.append(node('p','Previous checkout is not confirmed. Do not repeat it without reviewing its outcome.','fine'));
      else if(status.status==='COMMITTED'){try{localStorage.removeItem('twiggy-group-checkout:'+currentCartScope);}catch(_){}root.append(node('p','Previous checkout was committed.','fine'));}}
    const response=await fetch(`/api/genie/groups/${encodeURIComponent(groupId)}/orders`,{cache:'no-store'});if(!response.ok)throw Error('Group orders unavailable.');
    const data=await response.json();if(!data.orders.length)root.append(node('p','No committed group order is available.','fine'));
    for(const entry of data.orders){if(entry.status!=='COMMITTED'){root.append(node('p','An order needs reconciliation.','fine'));continue;}
      const button=node('button','Track simulated group order','secondary');button.type='button';button.onclick=async()=>{try{const scope=currentCartScope,url=`/api/genie/groups/${encodeURIComponent(groupId)}/orders/${encodeURIComponent(entry.order_id)}`;const tracked=await fetch(url,{cache:'no-store'});if(!tracked.ok)throw Error();const info=await tracked.json();if(scope!==currentCartScope)return;const localEvent={pending:'Local order history update pending.',recorded:'Local order history recorded.',intervention_required:'Local order history needs attention.',unknown:'Local order history unavailable.'}[info.local_lifecycle_event]||'Local order history unavailable.';const panel=node('div'),status=node('p',`Simulated order: ${info.state}. No payment or delivery.`);status.setAttribute('role','status');panel.append(status,node('p',localEvent,'fine'));const parts=node('div');panel.append(parts);const renderParts=order=>{parts.replaceChildren();for(const part of (order.restaurant_orders||[]))parts.append(node('p',`Restaurant ${part.restaurant_id}: ${part.state}, subtotal ${money(part.subtotal_paise)}. Simulated.`, 'fine'));};renderParts(info);root.append(panel);watchGroupOrder(url,status,scope,value=>value.state,renderParts);}catch(_){announce('Group order status unavailable.');}};root.append(button);}
  }catch(error){announce(error.message||'Group order status unavailable.');}};
  const fractionalOrders=node('button','Check shared orders','secondary');fractionalOrders.type='button';
  $('group-orders').insertAdjacentElement('afterend',fractionalOrders);
  fractionalOrders.onclick=async()=>{
    stopGroupTracking();
    const root=$('group-order-results'),scope=currentCartScope,groupId=$('group-id').value.trim();
    if(!scope||!groupId){announce('Sign in and enter a group reference.');return;}
    fractionalOrders.disabled=true;root.replaceChildren();
    const base=`groups/${encodeURIComponent(groupId)}/fractional-checkout`;
    function clearMarker(id){try{const key='twiggy-fractional-checkout:'+scope;const saved=JSON.parse(localStorage.getItem(key)||'null');
      if(saved?.group_id===groupId&&saved?.checkout_id===id)localStorage.removeItem(key);}catch(_){/* Keep an uncertain marker. */}}
    async function show(id){
      const response=await fetch('/api/genie/'+base+'/'+encodeURIComponent(id),{cache:'no-store'});if(!response.ok)throw Error();
      const value=await response.json();if(scope!==currentCartScope)return;
      const status=node('p',`Simulated order: ${value.order.state}. No payment or delivery.`,'fine');status.setAttribute('role','status');
      root.append(status,node('p','Historical receipt is unsigned; current menu facts are not checked.','fine'));
      const parts=node('div');root.append(parts);const renderParts=result=>{parts.replaceChildren();for(const part of (result.order.restaurant_orders||[]))parts.append(node('p',`Restaurant ${part.restaurant_id}: ${part.state}, subtotal ${money(part.subtotal_paise)}. Simulated.`, 'fine'));};renderParts(value);
      const track=node('button','Track this order','secondary');track.type='button';
      track.onclick=()=>watchGroupOrder('/api/genie/'+base+'/'+encodeURIComponent(id),status,scope,result=>result.order.state,renderParts);
      root.append(track);track.onclick();
      for(const item of (value.my_items||[]))root.append(node('p',`${item.quantity} × ${groupDishLabel(item.dish_id)} · ${money(item.subtotal_paise)}`,'fine'));
      for(const share of (value.my_shared_shares||[]))root.append(node('p',`${groupDishLabel(share.dish_id)} · ${share.purchased_quantity} purchased · your declared shared weight ${share.weight} of ${share.total_weight}; cost ${money(share.cost_paise)}${share.locked_by_me?' · locked by you':''}. Not a nutritional serving size.`,'fine'));
      root.append(node('p',`Your captured subtotal ${money(value.my_subtotal_paise)}.`,'fine'));
      if(value.order.state==='PLACED'){
        const cancel=node('button','Cancel shared order (host only)','secondary');cancel.type='button';cancel.onclick=async()=>{cancel.disabled=true;try{
          const result=await post(base+'/'+encodeURIComponent(id)+'/cancel');
          if(result.status==='OK')announce('Cancellation recorded. Check shared orders for the current status.');
          else announce('Cancellation is unconfirmed. Check the order before trying again.');
        }catch(_){announce('Cancellation could not be confirmed. Check the order before trying again.');}finally{cancel.disabled=false;}};root.append(cancel);
      }
    }
    try{
      const response=await fetch(`/api/genie/groups/${encodeURIComponent(groupId)}/fractional-checkouts`,{cache:'no-store'});
      if(!response.ok)throw Error();const data=await response.json();if(scope!==currentCartScope)return;
      if(!Array.isArray(data.checkouts))throw Error();
      if(!data.checkouts.length)root.append(node('p','No shared checkout is available.','fine'));
      for(const item of data.checkouts){
        if(typeof item.checkout_id!=='string')continue;
        if(item.status==='COMMITTED'){
          clearMarker(item.checkout_id);const open=node('button','Inspect shared order and my receipt','secondary');open.type='button';
          open.onclick=()=>show(item.checkout_id).catch(()=>announce('Shared order evidence is unavailable.'));root.append(open);
        }else if(item.status==='UNKNOWN'){
          const resolve=node('button','Check and close earlier shared approval','secondary');resolve.type='button';resolve.onclick=async()=>{resolve.disabled=true;try{
            const result=await post(base+'/'+encodeURIComponent(item.checkout_id)+'/resolve');
            if(result.status==='COMMITTED'){clearMarker(item.checkout_id);announce('Order found. Check shared orders to inspect it.');}
            else if(result.status==='NOT_COMMITTED'){clearMarker(item.checkout_id);announce('No order committed. The old approval is fenced; review a new checkout.');}
            else announce('The outcome is still unknown. Do not place another order.');
          }catch(_){announce('The outcome could not be checked. Do not place another order.');}finally{resolve.disabled=false;}};root.append(resolve);
        }else if(item.status==='NOT_COMMITTED'){
          clearMarker(item.checkout_id);root.append(node('p','A previous shared approval was fenced without an order.','fine'));
        }else if(item.status==='INCONSISTENT'){
          root.append(node('p','Shared order evidence needs reconciliation. Ask the host to check the outcome.','fine'));
        }
      }
    }catch(_){announce('Shared orders are unavailable.');}finally{fractionalOrders.disabled=false;}
  };
  $('group-receipts').onclick=async()=>{stopGroupTracking();const root=$('group-order-results'),scope=currentCartScope,groupId=$('group-id').value.trim();root.replaceChildren();
    if(!scope || !groupId){announce('Sign in and enter a group reference.');return;}
    try{const response=await fetch(`/api/genie/groups/${encodeURIComponent(groupId)}/receipts`,{cache:'no-store'});
      if(!response.ok)throw Error('Group evidence is unavailable.');const data=await response.json();if(scope!==currentCartScope)return;
      root.append(node('p','Historical evidence is unsigned and does not approve an order.','fine'));
      if(!data.receipts.length)root.append(node('p','No group evidence is available.','fine'));
      for(const receipt of data.receipts){const label=receipt.event==='ORDER_PLACED'?'Inspect order evidence':
        receipt.event==='CHECKOUT_PREPARED'?'Inspect checkout review evidence':'Inspect selection evidence';
        const button=node('button',label,'secondary');button.type='button';
        button.onclick=async()=>{button.disabled=true;try{const result=await fetch(`/api/genie/groups/${encodeURIComponent(groupId)}/receipts/${encodeURIComponent(receipt.receipt_id)}`,{cache:'no-store'});
          if(!result.ok)throw Error('Group evidence is unavailable.');const evidence=await result.json();if(scope!==currentCartScope)return;
          const message=evidence.status==='VERIFIED_AGAINST_CAPTURED_EVIDENCE'?`Captured facts checked for ${evidence.participant_count} participants; food subtotal ${money(evidence.subtotal_paise)}.`:'The captured evidence or operation could not be verified.';
          root.append(node('p',message,'fine'));
          if (evidence.status==='VERIFIED_AGAINST_CAPTURED_EVIDENCE') {
            const operation=evidence.event==='ORDER_PLACED'?'The simulated order was recorded.':
              evidence.event==='CHECKOUT_PREPARED'?'The checkout review was recorded.':'The approved selections were applied.';
            const catalog=evidence.menu_revision_freshness==='CURRENT'?'The catalog revision matches today’s.' :
              'The captured catalog revision is no longer current or could not be checked.';
            root.append(node('p',operation+' '+catalog,'fine'));
          }
          if(evidence.status==='VERIFIED_AGAINST_CAPTURED_EVIDENCE' && Array.isArray(evidence.my_items)){
            root.append(node('p','Your captured order items','fine'));
            for(const item of evidence.my_items){
              if(typeof item.dish_id!=='string'||!Number.isInteger(item.quantity)||!Number.isInteger(item.subtotal_paise))continue;
              root.append(node('p',`${item.quantity} × ${groupDishLabel(item.dish_id)} · ${money(item.subtotal_paise)}`,'fine'));
            }
            if(Number.isInteger(evidence.my_subtotal_paise))root.append(node('p',`Your captured subtotal ${money(evidence.my_subtotal_paise)}.`,'fine'));
          }
          if(evidence.change_summary){const c=evidence.change_summary;
            root.append(node('p',`Captured change: ${c.participants_changed} participant selections changed; ${c.portions_preserved} portions preserved, ${c.portions_added} added, ${c.portions_removed} removed, including ${c.locked_portions_preserved} protected portions preserved.`, 'fine'));}
        }catch(error){announce(error.message);}finally{button.disabled=false;}};root.append(button);
        const remove=node('button','Remove shared evidence','secondary');remove.type='button';remove.onclick=async()=>{
          if(!window.confirm('Remove this evidence for every participant? This does not change the order. Backup copies may retain the evidence until their retention period expires.'))return;
          remove.disabled=true;try{await post(`groups/${encodeURIComponent(groupId)}/receipts/${encodeURIComponent(receipt.receipt_id)}/delete`,{});
            if(scope!==currentCartScope)return;button.remove();remove.remove();root.append(node('p','Shared evidence removed from the active database. Orders are unchanged; backups may retain copies.','fine'));
          }catch(_){if(scope===currentCartScope)announce('Group evidence could not be removed.');}finally{remove.disabled=false;}};root.append(remove);}
    }catch(error){if(scope===currentCartScope)announce(error.message);}};
  $('group-join').onclick=async()=>{let joined=false;try{const g=await post('groups/join',{token:$('group-token').value.trim()});joined=true;$('group-id').value=g.group_id;window.twiggyGroupInvitation.clear(location,history,invitationStorage);$('group-token').value='';showGroupRoute(g.group_id);}catch(_){$('group-status').textContent=joined?'Joined the group, but it could not be opened. Use the saved group reference to try again.':'Joining could not be confirmed. Sign in and ask the host for the group reference before retrying.';}};
  const multilingualFollowupLabel=node('label',' Interpret as a follow-up to my saved search draft ');
  const multilingualFollowup=node('input');multilingualFollowup.type='checkbox';multilingualFollowupLabel.prepend(multilingualFollowup);
  $('multilingual-form').append(multilingualFollowupLabel);
  function renderInitialSearchInterpretation(draft,scope,root,status) {
    root.append(node('p','This is an AI interpretation, not an order. Check the original wording and edit or omit every incorrect detail.','fine'));
    const unresolved=(draft.state.unresolved||[]).filter(x=>x!=='interpretation_review');
    if(unresolved.length)root.append(node('p','Additional clarification remains: '+unresolved.join(', ')+'. This draft may need a new search.','fine'));
    const form=node('form',undefined,'form-grid'),fields=[];
    for(const item of draft.review_items){
      const req=item.requirement,box=node('div');
      const labelNames={diet:'diet',required_kind:'dish type',allergens:'allergen exclusions',quantity:'portions',budget_paise:'food budget in ₹',budget_scope:'budget scope (food_subtotal or per_item)',min_spice_level:'minimum spice',max_spice_level:'maximum spice',max_eta_minutes:'maximum ETA in minutes',cuisine:'cuisine',restaurant:'restaurant'};
      box.append(node('p',`Proposed ${item.action}: ${labelNames[req.field]||req.field} · Your words: ${item.evidence}`,'fine'));
      if(item.action!=='add'){box.append(node('p','A change or removal needs separate review; it will not be applied here.','fine'));form.append(box);continue;}
      const selected=node('input');selected.type='checkbox';selected.checked=false;
      const label=node('label',' Include after review ');label.append(selected);
      const input=node('input');input.value=Array.isArray(req.value)?req.value.join(', '):req.field==='budget_paise' ? (req.value/100).toFixed(2) : String(req.value);
      input.maxLength=500;input.setAttribute('aria-label','Reviewed '+(labelNames[req.field]||req.field));box.append(label,input);form.append(box);fields.push({field:req.field,selected,input});
    }
    const foodLabel=node('label','Dish or food to search (optional) '),food=node('input');food.maxLength=80;foodLabel.append(food);
    const restaurantLabel=node('label','Restaurant to search (optional) '),restaurant=node('input');restaurant.maxLength=120;restaurantLabel.append(restaurant);
    form.append(foodLabel,restaurantLabel,node('button','Save reviewed search draft','secondary'));
    form.onsubmit=async saveEvent=>{
      saveEvent.preventDefault();if(scope!==currentCartScope){status.textContent='Your session changed. Interpret again.';return;}
      try {
        const numeric=new Set(['quantity','min_spice_level','max_spice_level','max_eta_minutes']);
        const requirements=fields.filter(x=>x.selected.checked).map(x=>{
          let value=x.input.value.trim();
          if(x.field==='allergens')value=value.split(',').map(a=>a.trim()).filter(Boolean);
          else if(x.field==='budget_paise'){if(!/^\d+(?:\.\d{1,2})?$/.test(value))throw Error('Enter a valid food budget.');value=Math.round(Number(value)*100);}
          else if(numeric.has(x.field)){if(!/^(0|[1-9]\d*)$/.test(value))throw Error('Enter a whole number for '+x.field+'.');value=Number(value);}
          return {field:x.field,value};
        });
        const result=await post('multilingual/review',{review_id:draft.review_id,requirements,food_query:food.value,restaurant_query:restaurant.value});
        if(scope!==currentCartScope)return;
        try{localStorage.setItem(requestMarker(),result.request_id);}catch(_){}
        root.replaceChildren();status.textContent='Search draft saved. It did not change your cart or authorize an order.';
        await restoreRequestDraft(true,result.request_id);
      }catch(error){status.textContent=error.message||'Could not save this review.';}
    };
    root.append(form);status.textContent='Review the interpretation and select each detail you want to keep.';
  }
  $('multilingual-form').addEventListener('submit', async event=>{
    event.preventDefault();const scope=currentCartScope,root=$('multilingual-results'),status=$('multilingual-status');
    if(!scope){status.textContent='Start a session first.';return;}
    root.replaceChildren();status.textContent='Interpreting your request for review…';
    const button=event.currentTarget.querySelector('button');button.disabled=true;
    try {
      const payload={message:$('multilingual-message').value};
      if(multilingualFollowup.checked){
        try{payload.request_id=localStorage.getItem(requestMarker());}catch(_){}
        if(!payload.request_id)throw Error('Save a search draft before requesting a follow-up.');
      }
      const draft=await post('multilingual/interpret',payload);
      if(scope!==currentCartScope)return;
      if(draft.base_revision){
        root.append(node('p','Review proposed changes. Saved requirements not selected here remain unchanged. This does not authorize an order.','fine'));
        const form=node('form',undefined,'form-grid'),choices=[];
        for(const [index,item] of draft.review_items.entries()){
          const label=node('label'),selected=node('input');selected.type='checkbox';
          const before=item.previous_value===null?'not specified':JSON.stringify(item.previous_value);
          const after=item.action==='remove'?'remove':JSON.stringify(item.requirement.value);
          label.append(selected,document.createTextNode(` ${item.requirement.field}: ${before} → ${after} · Your words: ${item.evidence}`));
          form.append(label);choices.push({index,selected});
        }
        const unresolved=(draft.state.unresolved||[]).filter(x=>!['interpretation_review','correction'].includes(x));
        if(unresolved.length)form.append(node('p','Further clarification may be needed: '+unresolved.join(', ')+'.','fine'));
        if((draft.provider_clarifications||[]).length){
          form.append(node('p','Please clarify: '+draft.provider_clarifications.join(', ')+'. Then interpret your follow-up again.','fine'));
          root.append(form);status.textContent='Clarification is needed before applying these changes.';return;
        }
        if(!choices.length){status.textContent='No changes proposed. Please clarify your request.';return;}
        form.append(node('button','Apply selected draft changes','secondary'));
        form.onsubmit=async e=>{e.preventDefault();if(scope!==currentCartScope){status.textContent='Your session changed. Interpret again.';return;}
          const approved_indices=choices.filter(x=>x.selected.checked).map(x=>x.index);
          if(!approved_indices.length){status.textContent='Select a change to apply.';return;}
          try{const result=await post('multilingual/followup-review',{review_id:draft.review_id,approved_indices});
            if(scope!==currentCartScope)return;root.replaceChildren();status.textContent='Draft updated. Review a fresh search before choosing food.';
            await restoreRequestDraft(true,result.request_id);
          }catch(error){status.textContent=error.message||'Could not apply the review.';}
        };
        root.append(form);status.textContent='Select only the changes you approve.';return;
      }
      renderInitialSearchInterpretation(draft,scope,root,status);
    }catch(error){status.textContent=error.message||'Interpretation unavailable. You can use the normal text interface.';}
    finally{button.disabled=false;}
  });
  let learningRevision=null, learningScope=null;
  async function loadLearning() {
    learningRevision=null; learningScope=null; const scope=currentCartScope;
    const response=await fetch('/api/genie/preferences/learning',{cache:'no-store'});
    if (!response.ok) throw Error('Sign in to manage learning.');
    const result=await response.json();
    if (!scope || scope!==currentCartScope) throw Error('Your session changed. Check learning again.');
    learningScope=scope; learningRevision=result.settings.revision;
    $('learning-status').textContent=result.settings.enabled ? `Learning is on. ${result.order_count} eligible recent orders considered.` : 'Learning is off.';
  }
  $('learning-load').addEventListener('click',async()=>{try{await loadLearning();}catch(error){$('learning-status').textContent=error.message;}});
  async function setLearning(enabled) {
    if (learningRevision===null || learningScope!==currentCartScope) { $('learning-status').textContent='Check learning first.'; return; }
    try { await post('preferences/learning',{expected_revision:learningRevision,enabled}); await loadLearning(); }
    catch (_) { learningRevision=null; $('learning-status').textContent='Settings could not be changed. Check learning again.'; }
  }
  $('learning-on').addEventListener('click',()=>setLearning(true));
  $('learning-off').addEventListener('click',()=>setLearning(false));
  let preferenceRevision = null, preferenceScope = null;
  const preferenceForm = $('preference-form');
  const favoriteList=node('div');favoriteList.setAttribute('aria-live','polite');preferenceForm.append(favoriteList);
  function renderFavorites(value){
    favoriteList.replaceChildren(node('p','Saved favorite dishes','fine'));
    if(!Array.isArray(value.favorite_dish_ids))return;
    if(!value.favorite_dish_ids.length)favoriteList.append(node('p','No favorite dishes saved.','fine'));
    for(const id of value.favorite_dish_ids){
      if(typeof id!=='string')continue;
      const remove=node('button','Remove '+groupDishLabel(id),'secondary');remove.type='button';
      remove.onclick=async()=>{remove.disabled=true;try{await updateFavorite(id,true);await loadPreferences();}catch(error){$('preference-status').textContent=error.message;}finally{remove.disabled=false;}};
      favoriteList.append(remove);
    }
  }

  async function loadPreferences() {
    preferenceRevision = null; preferenceScope = null;
    const scope = currentCartScope;
    const response = await fetch('/api/genie/preferences', {cache:'no-store'});
    if (!response.ok) throw Error('Sign in to manage saved preferences.');
    const value = await response.json();
    if (!scope || scope !== currentCartScope) throw Error('Your session changed. Load preferences again.');
    preferenceScope = scope; preferenceRevision = value.revision;
    preferenceForm.elements.enabled.checked = value.enabled;
    renderFavorites(value);
    preferenceForm.elements.cuisines.value = value.cuisines.join(', ');
    preferenceForm.elements.spice.value = value.preferred_spice ?? '';
    preferenceForm.elements.budget.value = value.preferred_budget_paise == null ? '' : (value.preferred_budget_paise / 100).toFixed(2);
    $('preference-status').textContent = 'Preferences loaded.';
  }
  $('preference-load').addEventListener('click', async () => {
    try { await loadPreferences(); } catch (error) { $('preference-status').textContent = error.message; }
  });
  preferenceForm.addEventListener('submit', async event => {
    event.preventDefault();
    if (preferenceRevision === null || preferenceScope !== currentCartScope) { $('preference-status').textContent = 'Load your preferences first.'; return; }
    const spice = preferenceForm.elements.spice.value, budget = preferenceForm.elements.budget.value;
    try {
      await post('preferences', {expected_revision:preferenceRevision, enabled:preferenceForm.elements.enabled.checked,
        cuisines:preferenceForm.elements.cuisines.value.split(',').map(x=>x.trim()).filter(Boolean),
        preferred_spice:spice === '' ? null : Number(spice), preferred_budget_paise:budget === '' ? null : Math.round(Number(budget)*100)});
      await loadPreferences(); $('preference-status').textContent = 'Preferences saved.';
    } catch (error) { preferenceRevision=null; $('preference-status').textContent = 'Could not save. Load your current preferences and try again.'; }
  });
  $('preference-delete').addEventListener('click', async () => {
    if (preferenceRevision === null || preferenceRevision === 0 || preferenceScope !== currentCartScope) { $('preference-status').textContent = 'Load saved preferences first.'; return; }
    try { await post('preferences/delete',{expected_revision:preferenceRevision}); await loadPreferences(); $('preference-status').textContent='Preferences deleted.'; }
    catch (error) { preferenceRevision=null; $('preference-status').textContent='Could not delete. Load your current preferences and try again.'; }
  });
  voice = window.createTwiggyVoice({
    elements:{start:$('voice-start'),stop:$('voice-stop'),cancel:$('voice-cancel'),play:$('voice-play'),stopPlayback:$('voice-stop-playback'),
      mode:$('voice-mode'),panel:$('voice-controls'),
      language:$('voice-language'),message:$('message'),status:$('voice-status'),partial:$('voice-partial'),composer:$('composer')},
    Recognition:window.SpeechRecognition || window.webkitSpeechRecognition,
    synthesis:window.speechSynthesis,Utterance:window.SpeechSynthesisUtterance,secureContext:window.isSecureContext,
    capture:window.twiggyVoiceCapture(window),sessionScope:()=>currentCartScope,
    async serverOptions(){
      const response=await fetch('/api/genie/voice/options',{cache:'no-store',headers:{'X-Twiggy-Request':'1'}});
      if(!response.ok) throw new Error('Speech unavailable');
      return response.json();
    },
    async transcribe(audio,language,signal,binding){
      const upload=new AbortController();
      const cancel=()=>upload.abort();
      const deadline=setTimeout(()=>upload.abort(new DOMException('Speech timed out','TimeoutError')),32_000);
      if(signal.aborted) cancel();
      signal.addEventListener('abort',cancel,{once:true});
      try {
        const response=await fetch('/api/genie/voice/transcribe',{method:'POST',cache:'no-store',body:audio,signal:upload.signal,
          headers:{'Content-Type':'audio/wav','X-Twiggy-Request':'1','X-Twiggy-Voice-Language':language,'X-Twiggy-Voice-Binding':binding}});
        if(!response.ok){
          const seconds=Number(response.headers.get('Retry-After'));
          throw Object.assign(new Error('Speech unavailable'),{status:response.status,retryAfter:seconds>0&&seconds<=300?seconds:0});
        }
        const result=await response.json();
        if(typeof result.text!=='string' || !result.text.trim()) throw new Error('Speech unavailable');
        return result;
      } finally {
        clearTimeout(deadline);
        signal.removeEventListener('abort',cancel);
      }
    },
    lastReply:()=>[...$('messages').querySelectorAll('.bubble.genie')].reverse().find(item=>item.textContent.trim())?.textContent || ''
  });
  window.addEventListener('pagehide',()=>voice.dispose());
  product.connect({
    addDish(id) {
      if (recoveryActive || contractUnresolved || cartEditUnknown) {
        announce('A previous change needs to be checked. Open your cart to continue.');
        return;
      }
      return edit(id, 1);
    },
    hasGroup: () => groupReady() || Boolean(rememberedGroup()),
    addGroupDish,
    rememberDish(dish) { knownGroupDishes.set(dish.id, dish.name); },
    loadHistory: () => $('history').onclick(),
    loadPreferences: () => $('preference-load').click(),
    async readUsual() {
      const response = await fetch('/api/genie/usual', {cache: 'no-store'});
      return response.ok ? (await response.json()).suggestion : null;
    },
    async openGroup(id) {
      $('group-planning').open = true;
      if (!id && !$('group-token').value && rememberedGroup()) {
        product.go('/group?' + new URLSearchParams({id: rememberedGroup()}), {replace: true, focus: false});
        return;
      }
      if (!id || (groupReady() && groupState.group_id === id)) return;
      $('group-details').replaceChildren();
      $('group-status').textContent = 'Opening group…';
      try { await showGroup(id); $('group-status').textContent = 'Group opened.'; }
      catch (error) { $('group-status').textContent = error.message; }
    },
    async readOrder(id) {
      const result = await post('order/track', {order_id: id});
      if (result.status !== 'OK') throw Error(result.message || 'Order unavailable in this session.');
      return result.data;
    },
    showTrackedOrder: showOrder,
    stopTracking,
    recovering: () => recoveryActive
  });
  fetch('/api/genie/state', {headers:{'X-Twiggy-Session-Probe':'1'}, cache:'no-store'}).then(r => {
    if (r.status === 410) {
      announce('Your session ended. Sign in again or check the outcome of an earlier placement.');
      showRecovery();
    }
    if (r.status === 401 || r.status === 410) {
      try {
        if (Object.keys(localStorage).some(key => key.startsWith('twiggy-cart-edit:'))) {
          announce('A previous cart edit is unconfirmed. Sign back into the original account to check it. A lost temporary session cannot be recovered.');
        }
      } catch (error) { /* Storage is unavailable; never infer an outcome. */ }
    }
    if (!r.ok && ![401, 410].includes(r.status)) throw Error('Session unavailable.');
    return r.ok ? r.json() : null;
  }).then(data => {
    if (data) showAccountState(data);
    else if (pendingInvite && product.route().page === 'home') {
      product.setSession(null);
      product.go('/group', {replace: true});
    } else product.setSession(null);
  }).catch(() => { product.setSession(null, true); });
})();

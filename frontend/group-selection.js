/* Customer controls prepare a proposed selection only. The server revalidates
   membership, revisions, locks, catalog and participant constraints. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.twiggyGroupSelection = factory();
})(typeof globalThis === 'object' ? globalThis : this, function () {
  function copy(items) {
    if (!Array.isArray(items)) throw Error('Selections unavailable. Refresh the group.');
    const seen = new Set();
    return items.map(item => {
      if (!item || typeof item.dish_id !== 'string' || !item.dish_id || seen.has(item.dish_id) ||
          !Number.isInteger(item.quantity) || item.quantity < 1 || item.quantity > 20 || typeof item.locked !== 'boolean')
        throw Error('Selections unavailable. Refresh the group.');
      seen.add(item.dish_id);
      return {dish_id:item.dish_id, quantity:item.quantity, locked:item.locked};
    });
  }
  function add(items, dishId) {
    if (typeof dishId !== 'string' || !dishId || dishId.length > 120) throw Error('Dish unavailable.');
    const result = copy(items);
    if (result.some(item => item.dish_id === dishId)) return null;
    result.push({dish_id:dishId, quantity:1, locked:false});
    return result;
  }
  function change(items, dishId, action) {
    const result = copy(items), index = result.findIndex(item => item.dish_id === dishId);
    if (index < 0) throw Error('Selection changed. Refresh the group.');
    const item = result[index];
    if (action === 'lock') { item.locked = !item.locked; return result; }
    if (item.locked) throw Error('Unlock this selection before changing it.');
    if (action === 'remove') result.splice(index,1);
    else if (action === 'increase' && item.quantity < 20) item.quantity++;
    else if (action === 'decrease' && item.quantity > 1) item.quantity--;
    else throw Error('Choose a supported quantity.');
    return result;
  }
  return {add, change};
});

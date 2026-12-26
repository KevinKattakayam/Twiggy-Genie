(() => {
  let quantity = 0;
  const $ = id => document.getElementById(id);
  const format = value => `₹${value}`;
  function render() {
    $('count').textContent = quantity;
    $('empty').hidden = quantity > 0;
    $('store').hidden = quantity === 0;
    $('item').hidden = quantity === 0;
    $('qty').textContent = quantity;
    $('subtotal').textContent = format(quantity * 249);
    $('total').textContent = format(quantity * 249);
    $('item-price').textContent = format(quantity * 249);
    $('review').disabled = quantity === 0;
    $('add').textContent = quantity ? 'Add another ＋' : 'Add to cart ＋';
  }
  $('add').addEventListener('click', () => { quantity++; render(); });
  $('plus').addEventListener('click', () => { quantity++; render(); });
  $('minus').addEventListener('click', () => { quantity = Math.max(0, quantity - 1); render(); });
  $('review').addEventListener('click', () => {
    $('modal-item').textContent = `${quantity} × Smoky paneer bowl`;
    $('modal-total').textContent = format(quantity * 249);
    $('budget-alert').hidden = quantity * 249 <= 300;
    $('modal').showModal();
  });
  $('close').addEventListener('click', () => $('modal').close());
  $('done').addEventListener('click', () => $('modal').close());
  document.querySelectorAll('[data-prompt]').forEach(button => button.addEventListener('click', () => {
    $('message').value = button.dataset.prompt; $('message').focus();
  }));
  $('composer').addEventListener('submit', event => {
    event.preventDefault();
    if (!$('message').value.trim()) return;
    const p = document.createElement('p');
    p.textContent = 'Chat is not connected in this design prototype. Your message was not sent.';
    p.className = 'prototype-response';
    p.setAttribute('role', 'status');
    const old = document.querySelector('.prototype-response');
    if (old) old.remove();
    $('composer').after(p);
  });
  render();
})();

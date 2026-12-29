"""A one-page demo shop (PRD section 11): place a COD order and reply to it.

It asks for a merchant API key in the browser, so it is for demonstrations with
test keys only. A real store calls the API from its server.
"""

SHOP_HTML = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Demo shop - PreCourier</title>
<style>
body{font:15px/1.5 system-ui,sans-serif;max-width:560px;margin:24px auto;padding:0 16px;color:#10233f}
label{display:block;margin:10px 0 2px;font-size:13px}
input,button{font:inherit;padding:8px;border:1px solid #cbd8e8;border-radius:6px;box-sizing:border-box}
input:not([type=checkbox]){width:100%}button{background:#1464f4;color:#fff;margin-top:12px;cursor:pointer}
.box{background:#f5f8fc;border-radius:8px;padding:12px;margin-top:16px;white-space:pre-wrap}
.note{color:#61738d;font-size:13px}
</style></head><body>
<h1>Demo shop</h1>
<p class="note">Demonstration only. Use a test key. Messages are simulated unless the demo was started with Telegram.</p>
<form id="order">
<label>Test API key<input id="key" type="password" required></label>
<label>Mobile<input id="phone" value="9876543210" required></label>
<label>Order value (rupees)<input id="value" value="1200" required></label>
<label>Street address<input id="raw" value="near temple"></label>
<label>City<input id="city" value="Bangalore"></label>
<label>PIN code<input id="pincode" value="560001"></label>
<label><input id="consent" type="checkbox" checked> You may message me about this delivery</label>
<button>Place COD order</button>
</form>
<div id="out" class="box" hidden></div>
<form id="reply" hidden>
<label>Your reply (an address detail, YES, or CANCEL)<input id="body" required></label>
<button>Send reply</button>
</form>
<p><a href="/console">Open the merchant console</a></p>
<script>
(() => {
  const $ = (id) => document.getElementById(id);
  let order = '';
  let timer;
  async function call(method, path, payload) {
    const response = await fetch(path, {method, body: payload && JSON.stringify(payload),
      headers: {'Authorization': `Bearer ${$('key').value.trim()}`, 'Content-Type': 'application/json'}});
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || body.error);
    return body;
  }
  async function show(result) {
    const messages = await call('GET', `/v1/orders/${order}/messages`);
    const thread = messages.map((m) => `${m.direction === 'inbound' ? 'You' : 'Shop'}: ${m.body}`).join('\n\n');
    $('out').hidden = false;
    $('out').textContent = `Order ${order}\nState: ${result.state}\n${result.release ? 'Label may be printed.' : 'Do not print the label yet.'}\n\n${thread}`;
    $('reply').hidden = result.state !== 'awaiting_buyer';
    // A reply can arrive from the phone, so keep checking while the order waits.
    clearTimeout(timer);
    if (result.state === 'awaiting_buyer') timer = setTimeout(refresh, 3000);
  }
  async function refresh() {
    try {
      const found = await call('GET', `/v1/orders/${order}`);
      const printable = ['released_for_dispatch', 'shipped', 'delivered', 'rto'];
      await show({state: found.state, release: printable.includes(found.state)});
    } catch (error) { fail(error); }
  }
  const fail = (error) => { $('out').hidden = false; $('out').textContent = error.message; };
  $('order').addEventListener('submit', async (event) => { event.preventDefault(); try {
    const result = await call('POST', '/v1/orders', {phone: $('phone').value, value: $('value').value,
      consent: {simulated: $('consent').checked},
      address: {raw: $('raw').value, city: $('city').value, pincode: $('pincode').value}});
    order = result.order_id; await show(result);
  } catch (error) { fail(error); } });
  $('reply').addEventListener('submit', async (event) => { event.preventDefault(); try {
    const result = await call('POST', `/v1/orders/${order}/messages/inbound`,
      {channel: 'simulated', body: $('body').value});
    $('body').value = ''; await show(result);
  } catch (error) { fail(error); } });
})();
</script></body></html>'''

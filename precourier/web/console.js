(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) => `&#${c.charCodeAt(0)};`);
  const money = (paise) => `${paise < 0 ? '-' : ''}₹${(Math.abs(Number(paise || 0)) / 100).toLocaleString('en-IN', {maximumFractionDigits: 2})}`;
  const percent = (ppm) => `${(ppm / 10000).toFixed(1)}%`;
  const when = (ts) => ts ? new Date(ts).toLocaleString('en-IN', {dateStyle: 'medium', timeStyle: 'short'}) : '';
  const words = (name) => { const t = String(name || '').replaceAll('_', ' '); return t.charAt(0).toUpperCase() + t.slice(1); };
  const state = {key: sessionStorage.getItem('precourier_api_key') || '', me: null, role: 'owner', order: '', page: 'orders'};
  const say = (text, kind = '') => { $('status').textContent = text; $('status').className = kind; };
  const fail = (error) => say(error.message, 'error');

  async function api(method, path, payload) {
    const headers = state.key ? {Authorization: `Bearer ${state.key}`} : {'X-PreCourier-App': '1'};
    if (payload !== undefined) headers['Content-Type'] = 'application/json';
    const response = await fetch(path, {method, headers, body: payload === undefined ? undefined : JSON.stringify(payload)});
    const body = await response.json().catch(() => ({}));
    if (response.status === 401) { state.key = ''; sessionStorage.removeItem('precourier_api_key'); signIn(); throw new Error('Sign in to continue.'); }
    if (!response.ok) throw new Error(body.detail || body.error || `The server answered ${response.status}.`);
    return body;
  }
  const get = (path) => api('GET', path), post = (path, payload = {}) => api('POST', path, payload);
  const table = (head, rows, empty = 'Nothing here yet.') => rows.length
    ? `<table><tr>${head.map((h) => `<th${h.endsWith('#') ? ' class="num"' : ''}>${esc(h.replace('#', ''))}</th>`).join('')}</tr>${rows.map((r) => `<tr>${r.map((c, i) =>
      `<td${head[i].endsWith('#') ? ' class="num"' : ''}>${c && c.html !== undefined ? c.html : esc(c)}</td>`).join('')}</tr>`).join('')}</table>` : `<p>${esc(empty)}</p>`;
  const panel = (html) => `<section class="panel">${html}</section>`;
  const input = (name, label, value = '', more = '') => `<div><label for="f-${name}">${esc(label)}</label><input id="f-${name}" name="${name}" value="${esc(value)}" ${more}></div>`;

  const ASKED = {address_repair: 'asked the buyer to complete the address', contact_verify: 'asked the buyer to confirm', prepaid_conversion: 'offered online payment'};
  // The stored reason is written for the audit trail; this says the same in words.
  const because = (d, p) => ASKED[d.action] && p !== undefined && String(d.reason).includes('is justified')
    ? `The chance of a return is ${percent(p)}. Acting pays off above ${percent(d.threshold_ppm)}, so PreCourier ${ASKED[d.action]}.` : d.reason || 'No decision recorded.';
  const STATES = {awaiting_buyer: ['Waiting for buyer', 'hold'], escalated: ['Needs your decision', 'hold'], released_for_dispatch: ['Ready to ship', 'go'], delivered: ['Delivered', 'go'], shipped: ['Shipped', 'go'], cancelled: ['Cancelled', 'stop'], rto: ['Returned', 'stop']};
  const tag = (s) => { const [text, kind] = STATES[s] || [words(s), '']; return `<span class="tag ${kind}">${esc(text)}</span>`; };

  const COSTS = [['forward_freight', 'Shipping out'], ['return_freight', 'Shipping back'], ['packaging', 'Packaging'], ['failed_attempt_fee', 'Failed delivery fee'], ['goodwill_cost', 'Goodwill cost'], ['max_incentive', 'Largest discount offered'], ['monthly_incentive_budget', 'Monthly budget for messages and discounts']];
  const NUMBERS = [['max_hold_minutes', 'Longest hold, in minutes'], ['reply_window_hours', 'Wait for a reply, in hours'], ['quiet_hours_start', 'Quiet from (hour, 0 to 23)'], ['quiet_hours_end', 'Quiet until (hour, 0 to 23)'], ['max_messages_per_buyer_24h', 'Messages to one buyer per day'], ['holdout_rate_percent', 'Control group, percent of risky orders'], ['retention_days', 'Erase buyer data after, in days (0 keeps it)']];
  const CONNECT = {
    shopify: ['Shopify', 'Brings in new orders, holds risky ones, and puts corrected addresses back.', 'In Shopify, add an "Order creation" webhook to this address.'],
    woocommerce: ['WooCommerce', 'Brings in new orders, holds risky ones, and puts corrected addresses back.', 'In WooCommerce, add an "Order created" webhook to this address, using the same secret.'],
    whatsapp: ['WhatsApp', 'Messages buyers from your own business number, using templates Meta has approved.', 'In your Meta app, set the webhook to this address and subscribe to "messages".'],
    sms: ['SMS (MSG91)', 'Sends your DLT-registered template with a link where the buyer answers. The template needs the variables ref and link.', ''],
    razorpay: ['Razorpay', 'Lets buyers pay online instead of in cash.', 'In Razorpay, add a webhook to this address for payment_link.paid.'],
    courier: ['Courier tracking', 'Records deliveries and returns, which is how the risk model learns. Works with Shiprocket and Delhivery updates.', 'In your courier panel, send tracking updates to this address with the token as x-api-key.'],
  };

  async function openOrder(id) {
    state.order = id; const box = $('detail'); if (!box) return;
    document.querySelectorAll('.list button').forEach((b) => b.setAttribute('aria-current', b.dataset.order === id));
    const o = await get(`/v1/orders/${encodeURIComponent(id)}`), last = (list) => (list || []).slice(-1)[0] || {};
    const decision = last(o.decisions), score = last(o.risk_scores), why = last(o.diagnoses), gate = decision.gate_inputs || {};
    const waiting = ['awaiting_buyer', 'escalated'].includes(o.state), act = state.role !== 'viewer';
    const wrote = (o.messages || []).some((m) => m.direction === 'inbound' && m.channel === 'whatsapp');
    box.innerHTML = panel(`<h2>${esc(o.external_id || o.order_id)}</h2><p>${tag(o.state)} ${money(o.value_paise)}, placed ${esc(when(o.placed_at))}${o.held_until ? `. Ships by itself ${esc(when(o.held_until))}` : ''}</p>
      ${act && waiting ? '<div class="actions"><button data-act="release">Release for shipping</button><button class="plain" data-act="cancel">Cancel order</button></div>' : ''}
      <div class="pair"><div><h3>Address</h3><p>${esc(o.address.text)}</p>${o.address_revisions.length > 1 ? `<p class="hint">Was: ${esc(o.address_revisions[0].text)}</p>` : ''}</div>
      <div><h3>Payment</h3><p>${o.payment ? (o.payment.paid_at ? `Paid online, ${money(o.payment.amount_paise)}` : 'Payment link sent, not paid') : words(o.payment_method === 'cod' ? 'Cash on delivery' : o.payment_method)}</p>
        ${o.payment && o.payment.paid_at && state.role === 'owner' ? '<button class="plain" data-refund>Refund in full</button>' : ''}</div></div>`)
      + panel(`<h2>Why</h2><p>${esc(because(decision, score.p_rto_ppm))}</p>${table(['Gate arithmetic', '#'], [
        ['Chance of return', score.p_rto_ppm === undefined ? 'not scored' : percent(score.p_rto_ppm)], ['Act above', percent(decision.threshold_ppm || 0)],
        ['Earned if delivered', money(gate.margin_paise)], ['Lost if returned', money(gate.loss_paise)], ['Main cause', words(why.cause || 'uncertain')], ['Action', words(decision.action || 'no_action')]])}
        ${(why.evidence || []).length ? `<h3>What it noticed</h3><ul>${why.evidence.map((e) => `<li>${esc(e.detail || words(e.code))}</li>`).join('')}</ul>` : ''}`)
      + panel(`<h2>Messages</h2>${(o.messages || []).length ? `<div class="talk">${o.messages.map((m) => `<div class="${m.direction === 'outbound' ? 'out' : ''}">${esc(m.body)}<small>${esc(words(m.channel))}, ${esc(when(m.created_at))}</small></div>`).join('')}</div>` : '<p>No messages.</p>'}
        ${act && wrote ? `<form data-form="reply">${input('body', 'Reply on WhatsApp', '', 'required maxlength="2000"')}<div class="actions"><button>Send reply</button></div></form>` : ''}`)
      + panel(`<details><summary>Full history</summary><ol class="trail">${o.transitions.map((t) => `<li>${esc(words(t.to))}, ${esc(when(t.at))}<br><span class="hint">${esc(t.reason)}</span></li>`).join('')}</ol></details>`);
  }

  const PAGES = {
    orders: ['Orders', async () => {
      const [found, info] = await Promise.all([get('/v1/orders'), get('/v1/status')]);
      if (!found.orders.length) return panel(`<h2>Get your first order in</h2><ol><li>Connect your store.</li><li>Set your real costs under Decision rules.</li><li>Leave the mode on shadow for two weeks and see what it would have done.</li></ol><div class="actions"><button data-go="connections">Connect a store</button><button class="plain" data-go="policy">Set your costs</button></div>`);
      setTimeout(() => openOrder(state.order || found.orders[0].order_id).catch(fail));
      return `<p class="hint">Decision queue, ${found.awaiting.length} waiting. Audit record: ${esc(info.audit)}.</p><div class="split"><section class="panel list">${found.orders.map((o) =>
        `<button type="button" data-order="${esc(o.order_id)}"><span>${esc(o.external_id || o.order_id.slice(0, 14))}</span><span>${money(o.value_paise)}</span><small>${esc((STATES[o.state] || [words(o.state)])[0])}</small></button>`).join('')}</section><div id="detail"></div></div>`;
    }],
    conversations: ['Conversations', async () => {
      const {conversations: list} = await get('/v1/conversations');
      if (!list.length) return panel('<p>No messages yet. They appear here once an order needs a buyer\'s answer.</p>');
      setTimeout(() => openOrder(list[0].order_id).catch(fail));
      return `<div class="split"><section class="panel list">${list.map((c) => `<button type="button" data-order="${esc(c.order_id)}"><span>${esc(c.external_id || c.order_id.slice(0, 14))}</span><span>${c.direction === 'inbound' ? 'Buyer wrote' : ''}</span><small>${esc(c.body)}</small></button>`).join('')}</section><div id="detail"></div></div>`;
    }],
    results: ['Results', async () => {
      const [roi, wrong, test] = await Promise.all([get('/v1/reports/roi'), get('/v1/reports/mistakes'), get('/v1/reports/incrementality')]);
      const groups = [['Acted on', test.acted, ''], ['Control', test.control, 'b']];
      const most = Math.max(1, ...groups.map(([, g]) => g.rto_rate_ppm || 0));
      return panel(`<h2>So far</h2><div class="figures"><div><b>${money(roi.net_paise)}</b>earned after costs</div><div><b>${money(roi.action_spend_paise)}</b>spent on messages and discounts</div></div>`)
        + panel(`<h2>Does it help?</h2><p>${test.holdout_rate_percent}% of risky orders are left alone for comparison. ${test.enough_data ? `Acting earned ${money(test.net_gain_per_order_paise)} more per order. ${esc(test.note)}` : 'There are not enough finished orders in both groups to compare yet.'}</p><h3>Orders that came back</h3>
          ${groups.map(([name, g, c]) => `<div class="bar"><span>${name} (${g.orders})</span><span><i class="${c}" style="width:${100 * (g.rto_rate_ppm || 0) / most}%"></i></span><span>${g.rto_rate_ppm === null ? 'none yet' : percent(g.rto_rate_ppm)}</span></div>`).join('')}`)
        + panel(`<h2>Where the money went</h2>${table(['Reason', 'Amount#'], Object.entries(roi.ledger_by_reason_paise).map(([k, v]) => [words(k), money(v)]))}`)
        + panel(`<h2>Where it was wrong</h2><p class="hint">The returns that cost the most.</p>${table(['Order', 'Value#', 'Result#', 'What it did', 'Why'], wrong.orders.map((o) => [o.order_id, money(o.value_paise), money(o.net_paise), words(o.action), o.reason]), 'No returns yet.')}`);
    }],
    policy: ['Decision rules', async () => {
      const c = await get('/v1/merchant/config'), off = state.role === 'owner' ? '' : 'disabled';
      const pick = (name, label, options) => `<div><label for="f-${name}">${label}</label><select id="f-${name}" name="${name}" data-was="${esc(c[name])}">${options.map(([v, t]) => `<option value="${v}" ${v === c[name] ? 'selected' : ''}>${t}</option>`).join('')}</select></div>`;
      const box = (name, label) => `<div><label><input type="checkbox" name="${name}" data-was="${c[name]}" ${c[name] ? 'checked' : ''}>${label}</label></div>`;
      const field = (name, label, value) => input(name, label, value, `data-was="${esc(value)}"`);
      return `<form data-form="policy"><fieldset ${off} style="border:0;padding:0;margin:0">${panel(`<h2>How much it may do</h2><div class="fields">
        ${pick('mode', 'Mode', [['shadow', 'Shadow: only watch'], ['advisory', 'Advisory: message, never hold'], ['gateway', 'Gateway: message and hold']])}
        ${pick('default_channel', 'Message buyers by', [['whatsapp', 'WhatsApp'], ['sms', 'SMS'], ['email', 'Email'], ...(['simulated', 'telegram'].includes(c.default_channel) ? [[c.default_channel, 'Nothing chosen yet']] : [])])}
        ${box('prepaid_enabled', 'Offer online payment')}${box('auto_cancel_enabled', 'Cancel hopeless orders without asking me')}</div>`)}
        ${panel(`<h2>Your costs, in rupees</h2><p class="hint">Decisions are only as good as these. They start as example values.</p><div class="fields">${field('gross_margin_rate', 'Margin, as a fraction (0.30 is 30%)', c.gross_margin_bps / 10000)}${COSTS.map(([n, l]) => field(n, l, (c[`${n}_paise`] || 0) / 100)).join('')}</div>`)}
        ${panel(`<h2>Limits</h2><div class="fields">${NUMBERS.map(([n, l]) => field(n, l, c[n])).join('')}</div>`)}
        ${off ? '<p>Only an owner can change these.</p>' : '<button>Save rules</button>'}</fieldset></form>`;
    }],
    connections: ['Connections', async () => {
      const found = await get('/v1/connections'), owner = state.role === 'owner';
      return `${found.email_ready ? '' : panel('<p>Email is not set up on this server, so buyers cannot be messaged by email.</p>')}${found.connections.map((c) => { const [name, what, how] = CONNECT[c.kind];
        return panel(`<h2>${name} ${c.connected ? '<span class="tag go">Connected</span>' : ''}</h2><p>${what}</p>
          ${c.kind === 'shopify' && found.shopify_sign_in && owner ? `<form data-form="shopify">${input('shop', 'Shop address', '', 'placeholder="your-store.myshopify.com" required')}<div class="actions"><button>Connect Shopify</button></div></form>` : ''}
          ${owner ? `<details ${c.kind === 'shopify' && found.shopify_sign_in ? '' : ''}><summary>${c.connected ? 'Change settings' : c.kind === 'shopify' && found.shopify_sign_in ? 'Or enter a token by hand' : 'Set up'}</summary>
          ${c.webhook_url ? `<p>${how}</p><p class="copy">${esc(c.webhook_url)}</p>` : ''}
          <form data-form="connection" data-kind="${c.kind}"><div class="fields">${c.fields.map((f) => f.name === 'checkout_consent' ? `<div><label><input type="checkbox" name="${f.name}" ${f.value ? 'checked' : ''}>My checkout asks buyers for permission to message them</label></div>`
            : input(f.name, words(f.name) + (f.required ? '' : ' (optional)'), f.value, `${f.secret ? 'type="password" autocomplete="off"' : ''} ${f.saved && f.secret ? 'placeholder="Saved. Leave blank to keep it."' : ''}`)).join('')}</div>
          <div class="actions"><button>Save</button>${c.connected ? `<button type="button" class="plain" data-disconnect="${c.kind}">Disconnect</button>` : ''}</div></form></details>` : ''}`); }).join('')}`;
    }],
    history: ['Try your past orders', async () => panel(`<p>Paste past orders to estimate what PreCourier would have changed. This is an estimate from a model, not proof.</p>
      <form data-form="history"><label for="csv">CSV with external_id, value, outcome, phone, line1, city, pincode, placed_at</label><textarea id="csv" name="csv" rows="8" required></textarea><div class="actions"><button>Estimate</button></div></form><div id="projection"></div>`)],
    model: ['Risk model', async () => {
      const m = await get('/v1/models'), active = m.models.find((x) => x.active), bins = active ? active.metrics[active.kind].reliability : [];
      const health = {no_model: 'Using fixed rules until there is enough to learn from.', collecting: `Checking the model against results: ${m.drift.orders} of ${m.drift.needed} orders.`, ok: 'The model matches what is happening.', drifted: 'The model no longer matches what is happening. It will be retrained tonight.'}[m.drift.state];
      return panel(`<h2>${active ? 'Learned from your orders' : 'Fixed rules'}</h2><p>${health}</p><p>${m.labels_available} of ${m.labels_required} finished orders needed to train. Training runs by itself each day.</p>
        ${state.role === 'owner' ? '<div class="actions"><button data-model="train">Train now</button><button class="plain" data-model="rollback">Go back to fixed rules</button></div>' : ''}`)
        + (active ? panel(`<h2>Predicted against actual</h2>${table(['Predicted return rate#', 'Actual#', 'Orders#'], bins.map((b) => [percent(b.predicted_ppm), percent(b.observed_ppm), b.n]))}`) : '')
        + panel(`<h2>Versions</h2>${table(['Version', 'Orders#', 'In use'], m.models.map((x) => [x.version, x.n_labels, x.active ? 'Yes' : '']), 'None trained yet.')}`);
    }],
    team: ['Team', async () => {
      const t = await get('/v1/team'), roles = [['owner', 'Owner: everything'], ['ops', 'Operations: orders and messages'], ['viewer', 'Viewer: read only']];
      const pick = (id, now) => `<select ${id} aria-label="Role">${roles.map(([v, l]) => `<option value="${v}" ${v === now ? 'selected' : ''}>${l}</option>`).join('')}</select>`;
      return panel(table(['Person', 'Role', ''], t.members.map((m) => [m.email, {html: pick(`data-role="${m.id}"`, m.role)}, {html: `<button class="plain" data-remove="${m.id}">Remove</button>`}])))
        + (t.invitations.length ? panel(`<h2>Invited</h2>${table(['Email', 'Role', 'Expires'], t.invitations.map((i) => [i.email, words(i.role), when(i.expires_at)]))}`) : '')
        + panel(`<h2>Invite someone</h2><form data-form="invite"><div class="fields">${input('email', 'Email', '', 'type="email" required')}<div><label for="role">Role</label>${pick('id="role" name="role"', 'ops')}</div></div><div class="actions"><button>Send invitation</button></div></form><p id="link"></p>`);
    }],
    privacy: ['Privacy', async () => panel(`<h2>One buyer's data</h2><form data-form="privacy">${input('phone', 'Mobile number', '', 'required inputmode="tel"')}
        <div class="actions"><button value="export">Download their data</button><button class="plain" value="optout">Never message them</button><button class="danger" value="erase">Erase their data</button></div></form>
        <p class="hint">Erasing removes their phone, email, street address and messages for good. Order values, city and results stay, with nobody's identity attached. Encrypted backups keep a copy for up to 14 days.</p>`)],
    keys: ['API and webhooks', async () => {
      const [keys, hooks] = await Promise.all([get('/v1/merchant/api-keys'), get('/v1/webhooks')]);
      return panel(`<h2>API keys</h2>${table(['Key', 'Name', 'Role', 'Last used', ''], keys.map((k) => [`${k.key_prefix}…`, k.label, words(k.role), k.revoked_at ? 'Revoked' : '', {html: k.revoked_at ? '' : `<button class="plain" data-revoke="${esc(k.id)}">Revoke</button>`}]))}
        <form data-form="key"><div class="fields">${input('label', 'Name', '', 'required maxlength="80"')}</div><div class="actions"><button>Create key</button><a class="button plain" href="/docs">API reference</a></div></form><p id="newkey"></p>`)
        + panel(`<h2>Webhooks</h2>${table(['Address', ''], hooks.endpoints.filter((e) => !e.url.startsWith('store:')).map((e) => [e.url, {html: `<button class="plain" data-unhook="${esc(e.id)}">Remove</button>`}]))}
        <form data-form="hook">${input('url', 'Send decisions to', '', 'type="url" required placeholder="https://"')}<div class="actions"><button>Add webhook</button></div></form><p id="newhook"></p>`)
        + panel(`<h2>Recent deliveries</h2>${table(['When', 'Event', 'Result', 'Tries#', ''], hooks.deliveries.map((d) => [when(d.created_at), d.event, d.delivered_at ? 'Delivered' : d.error || d.status_code || 'Waiting', d.attempts, {html: d.delivered_at ? '' : `<button class="plain" data-replay="${esc(d.id)}">Try again</button>`}]))}`);
    }],
    billing: ['Plan', async () => {
      const b = await get('/v1/billing'), p = b.plan;
      return panel(`<div class="figures"><div><b>${b.orders_this_month}</b>orders this month</div></div>`) + (p ? panel(`<h2>${esc(p.price)}</h2><p>${p.in_trial ? `Your trial runs until ${esc(when(p.trial_ends_at))}.` : p.active ? `Paid until ${esc(when(p.paid_until))}.` : 'Your trial has ended. PreCourier is only watching: nothing is held and nobody is messaged until you subscribe.'}</p>
        ${state.role === 'owner' && !(p.active && !p.in_trial) ? '<button data-subscribe>Subscribe</button>' : ''}`) : panel('<p>There is no charge on this server.</p>'));
    }],
    account: ['Your account', async () => {
      if (!state.me) return panel('<p>You are using an API key. Sign in with an account to manage it.</p>');
      return panel(`<h2>${esc(state.me.email)}</h2><h3>Two-step login</h3>${state.me.two_step ? `<p>On.</p><form data-form="two-off">${input('code', 'Code', '', 'required autocomplete="one-time-code"')}<div class="actions"><button class="plain">Turn off</button></div></form>` : '<p>Ask for a code from your phone as well as your password.</p><button data-two>Set up two-step login</button>'}<div id="two"></div>`)
        + panel(`<h2>Add another store</h2><form data-form="store">${input('name', 'Store name', '', 'required minlength="2" maxlength="80"')}<div class="actions"><button class="plain">Add store</button></div></form>`);
    }],
  };
  const OWNER = ['team', 'privacy', 'keys'], MENU = ['orders', 'conversations', 'results', null, 'policy', 'connections', 'history', 'model', null, 'team', 'keys', 'privacy', 'billing', 'account'];

  function menu() {
    const stores = state.me ? state.me.stores : [];
    $('side').innerHTML = `<span class="brand">PreCourier</span>${stores.length > 1 ? `<select id="store" aria-label="Store">${stores.map((s) => `<option value="${esc(s.merchant_id)}" ${s.merchant_id === state.me.merchant_id ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select>` : ''}
      ${MENU.map((name) => name === null ? '<hr>' : OWNER.includes(name) && state.role !== 'owner' ? '' : `<button type="button" data-go="${name}" ${name === state.page ? 'aria-current="page"' : ''}>${PAGES[name][0]}</button>`).join('')}<div class="foot"><button type="button" data-out>Sign out</button></div>`;
  }
  async function go(name, keep = false) {
    state.page = name; $('title').textContent = PAGES[name][0]; menu(); if (!keep) say('');
    try { const html = await PAGES[name][1](); if (state.page === name) $('page').innerHTML = html; } catch (error) { fail(error); }
  }
  function signIn() {
    $('side').innerHTML = '<span class="brand">PreCourier</span>'; $('title').textContent = 'Sign in';
    $('page').innerHTML = panel(`<div class="actions"><a class="button" href="/login">Sign in</a></div><details><summary>Use an API key instead</summary><form data-form="apikey">${input('key', 'API key', '', 'type="password" autocomplete="off" required')}<div class="actions"><button>Open console</button></div></form></details>`);
  }
  async function start() {
    if (!state.key) state.me = await get('/v1/account');
    if (state.me && !state.me.stores.length) { $('side').innerHTML = '<span class="brand">PreCourier</span><div class="foot"><button data-out>Sign out</button></div>'; $('title').textContent = 'Name your store';
      $('page').innerHTML = panel(`<form data-form="store">${input('name', 'Store name', '', 'required minlength="2"')}<div class="actions"><button>Create store</button></div></form>`); return; }
    const info = await get('/v1/status'); state.role = info.role;
    $('mode').textContent = `${info.store}: ${info.mode} mode`;
    const [page, note] = location.hash.slice(1).split(':');
    await go(PAGES[page] ? page : 'orders'); if (note) say('Shopify did not finish connecting. Try again.', 'error');
  }
  function download(name, value) {
    const link = document.createElement('a'); link.href = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], {type: 'application/json'}));
    link.download = name; link.click(); URL.revokeObjectURL(link.href);
  }

  const FORMS = {
    async apikey(v) { state.key = v.key.trim(); sessionStorage.setItem('precourier_api_key', state.key); await start(); },
    async policy(v, form) {
      const changes = {};
      form.querySelectorAll('[data-was]').forEach((f) => { const now = f.type === 'checkbox' ? String(f.checked) : f.value; if (now === f.dataset.was) return;
        changes[f.name] = f.type === 'checkbox' ? f.checked : NUMBERS.some(([n]) => n === f.name) ? Number(f.value) : f.value; });
      if (!Object.keys(changes).length) return say('Nothing changed.');
      const c = await api('PATCH', '/v1/merchant/config', changes); $('mode').textContent = $('mode').textContent.replace(/: \w+ mode/, `: ${c.mode} mode`); await go('policy', true); say('Rules saved.', 'good'); },
    async connection(v, form) { form.querySelectorAll('[type=checkbox]').forEach((f) => { v[f.name] = f.checked; });
      await api('PUT', `/v1/connections/${form.dataset.kind}`, v); await go('connections', true); say(`${CONNECT[form.dataset.kind][0]} saved.`, 'good'); },
    async shopify(v) { location.href = (await post('/v1/connections/shopify/start', v)).url; },
    async reply(v) { await post(`/v1/orders/${encodeURIComponent(state.order)}/messages`, v); await openOrder(state.order); say('Reply sent.', 'good'); },
    async history(v) { const r = await post('/v1/backtest', {csv_text: v.csv});
      $('projection').innerHTML = table(['', '#'], [['Orders', r.orders], ['Came back', percent(r.observed_rto_rate_ppm)], ['You earned', r.observed_net_rupees], ['Estimated change', r.modeled_uplift_rupees]]); },
    async invite(v) { const r = await post('/v1/team/invite', v); await go('team', true); say(r.emailed ? 'Invitation sent.' : 'Invitation created. Send them this link:', 'good');
      if (r.link) { $('link').textContent = r.link; $('link').className = 'copy'; } },
    async privacy(v, form, choice) {
      if (choice === 'export') return download('buyer-data.json', await post('/v1/privacy/export', v));
      if (choice === 'optout') { await post('/v1/buyers/consent', {phone: v.phone, never_contact: true}); return say('They will not be messaged again.', 'good'); }
      if (!confirm('Erase this buyer\'s data? This cannot be undone.')) return;
      await post('/v1/privacy/erase', v); form.reset(); say('Erased.', 'good'); },
    async key(v) { const k = await post('/v1/merchant/api-keys', {label: v.label, mode: 'live', role: 'ops'}); await go('keys', true); $('newkey').textContent = k.plaintext; $('newkey').className = 'copy'; say('Key created. Copy it now: it is not shown again.', 'good'); },
    async hook(v) { const h = await post('/v1/webhooks', v); await go('keys', true); $('newhook').textContent = h.secret; $('newhook').className = 'copy'; say('Webhook added. Copy its signing secret now: it is not shown again.', 'good'); },
    async store(v) { await post('/v1/account/stores', v); location.reload(); },
    async 'two-on'(v) { const r = await post('/v1/account/two-step/confirm', v); state.me.two_step = true;
      $('two').innerHTML = `<p><b>Two-step login is on.</b> Keep these recovery codes somewhere safe. Each works once if you lose your phone.</p><p class="copy">${r.recovery_codes.join('<br>')}</p>`; },
    async 'two-off'(v) { await post('/v1/account/two-step/end', v); state.me.two_step = false; await go('account', true); say('Two-step login is off.', 'good'); },
  };
  document.addEventListener('submit', async (event) => {
    const form = event.target; if (!FORMS[form.dataset.form]) return; event.preventDefault();
    const button = event.submitter; if (button) button.disabled = true; say('');
    try { await FORMS[form.dataset.form](Object.fromEntries(new FormData(form)), form, button && button.value); } catch (error) { fail(error); }
    if (button) button.disabled = false; });
  document.addEventListener('change', async (event) => {
    const {role} = event.target.dataset;
    try {
      if (event.target.id === 'store') { await post('/v1/account/switch', {merchant_id: event.target.value}); location.reload(); }
      else if (role) { await post(`/v1/team/${role}`, {role: event.target.value}); say('Role changed.', 'good'); }
    } catch (error) { await go('team', true); fail(error); } });
  document.addEventListener('click', async (event) => {
    const b = event.target.closest('button'); if (!b) return; const d = b.dataset;
    try {
      if (d.go) await go(d.go);
      else if (d.order) await openOrder(d.order);
      else if (d.act) { const reason = prompt(d.act === 'release' ? 'Why release it? This is kept in the order\'s history.' : 'Why cancel it? This is kept in the order\'s history.'); if (!reason) return;
        await post(`/v1/orders/${encodeURIComponent(state.order)}/${d.act}`, {reason}); await go(state.page, true); say(d.act === 'release' ? 'Released.' : 'Cancelled.', 'good'); }
      else if ('refund' in d) { if (!confirm('Refund the full online payment?')) return; const r = await post(`/v1/orders/${encodeURIComponent(state.order)}/refund`); say(`Refunded ${money(r.amount_paise)}.`, 'good'); }
      else if (d.model) { say('Working…'); await post(`/v1/models/${d.model}`); await go('model', true); say('Done.', 'good'); }
      else if (d.disconnect) { if (!confirm('Disconnect? Its saved settings are deleted.')) return; await api('DELETE', `/v1/connections/${d.disconnect}`); await go('connections', true); say('Disconnected.', 'good'); }
      else if (d.remove) { if (!confirm('Remove this person from the store?')) return; await post(`/v1/team/${d.remove}`, {role: null}); await go('team', true); say('Removed.', 'good'); }
      else if (d.revoke) { if (!confirm('Revoke this key? Anything using it stops working.')) return; await post(`/v1/merchant/api-keys/${d.revoke}/revoke`); await go('keys', true); say('Key revoked.', 'good'); }
      else if (d.unhook) { await api('DELETE', `/v1/webhooks/${d.unhook}`); await go('keys', true); say('Webhook removed.', 'good'); }
      else if (d.replay) { await post(`/v1/webhooks/deliveries/${d.replay}/replay`); say('Queued. It is sent within a minute.', 'good'); }
      else if ('subscribe' in d) location.href = (await post('/v1/billing/subscribe')).url;
      else if ('two' in d) { const t = await post('/v1/account/two-step/begin'); b.hidden = true;
        $('two').innerHTML = `<p>Scan this with an authenticator app, then enter the code it shows.</p><img src="${esc(t.qr)}" alt="QR code for your authenticator app" width="180"><p>Cannot scan it? Enter this key: <span class="copy">${esc(t.secret)}</span></p><form data-form="two-on">${input('code', 'Code', '', 'required autocomplete="one-time-code" inputmode="numeric"')}<div class="actions"><button>Turn on</button></div></form>`; }
      else if ('out' in d) { if (state.key) sessionStorage.removeItem('precourier_api_key'); else await post('/v1/account/logout'); location.href = '/login'; }
    } catch (error) { fail(error); } });
  start().catch((error) => { if ($('title').textContent !== 'Sign in') fail(error); });
})();

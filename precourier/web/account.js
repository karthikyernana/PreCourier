(() => {
  const page = document.body.dataset.page, box = document.getElementById('body');
  const google = document.body.dataset.google === '1', open = document.body.dataset.signup === '1';
  const token = location.hash.slice(1);
  async function send(path, payload) {
    const response = await fetch(path, {method: 'POST', body: JSON.stringify(payload),
      headers: {'Content-Type': 'application/json', 'X-PreCourier-App': '1'}});
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail || 'That did not work. Try again.');
    return body;
  }
  const field = (name, text, type, more = '') => `<label for="${name}">${text}</label><input id="${name}" name="${name}" type="${type}" ${more}>`;
  const newPassword = field('password', 'Password', 'password', 'required minlength="10" autocomplete="new-password" aria-describedby="rule"') + '<p class="hint" id="rule">At least 10 characters.</p>';
  function show(title, intro, form, button, links, submit) {
    document.title = `${title} - PreCourier`;
    box.innerHTML = `<h1>${title}</h1><p class="hint">${intro}</p>${form === null ? '' : `<form>${form}<p id="say" role="alert"></p><button>${button}</button></form>`}<div class="links">${links}</div>`;
    const node = box.querySelector('form'); if (!node) return;
    node.addEventListener('submit', async (event) => {
      event.preventDefault(); const say = document.getElementById('say'), go = node.querySelector('button');
      go.disabled = true; say.textContent = '';
      try { await submit(Object.fromEntries(new FormData(node)), node); }
      catch (error) { say.className = 'error'; say.textContent = error.message; }
      go.disabled = false; });
  }
  const done = (title, text, link = '<a href="/login">Sign in</a>') => show(title, text, null, '', link);
  const pages = {
    login() {
      show('Sign in', '', field('email', 'Email', 'email', 'required autocomplete="username"') + field('password', 'Password', 'password', 'required autocomplete="current-password"')
        + '<div id="second" hidden>' + field('code', 'Code from your authenticator app, or a recovery code', 'text', 'autocomplete="one-time-code"') + '</div>',
        'Sign in', `<a href="/forgot">Forgot password</a>${open ? '<a href="/signup">Create an account</a>' : ''}`,
        async (values, form) => {
          const found = await send('/v1/account/login', values);
          if (!found.code_needed) { sessionStorage.removeItem('precourier_api_key'); location.href = '/console'; return; }
          document.getElementById('second').hidden = false; form.code.required = true; form.code.focus(); });
      if (google) box.insertAdjacentHTML('beforeend', '<a class="button plain" href="/auth/google">Continue with Google</a>');
      const note = {google: 'Google sign-in did not finish. Try again, or use your password.', 'two-step': 'Your account uses two-step login. Sign in with your password and code.'}[token];
      if (note) { const say = document.getElementById('say'); say.className = 'error'; say.textContent = note; }
    },
    signup() {
      if (!open) return done('Sign-up is by invitation', 'Ask the person who runs this service for an invitation.');
      show('Create your account', 'Your store starts in shadow mode: nobody is contacted and nothing is held until you say so.',
        field('store', 'Store name', 'text', 'required minlength="2" maxlength="80" autocomplete="organization"') + field('email', 'Email', 'email', 'required autocomplete="username"') + newPassword,
        'Create account', '<a href="/login">I have an account</a>', async (values) => {
          const found = await send('/v1/account/signup', values);
          if (found.check_email) return done('Check your email', 'We sent you a link. Open it to finish creating your account.');
          await send('/v1/account/login', {email: values.email, password: values.password}); location.href = '/console'; });
      if (google) box.insertAdjacentHTML('beforeend', '<a class="button plain" href="/auth/google">Continue with Google</a>');
      box.insertAdjacentHTML('beforeend', '<p class="hint">By creating an account you accept the <a href="/terms">terms</a> and <a href="/privacy">privacy notice</a>.</p>');
    },
    forgot() {
      show('Reset your password', 'We will email you a link to choose a new one.', field('email', 'Email', 'email', 'required autocomplete="username"'), 'Send the link', '<a href="/login">Back to sign in</a>',
        async (values) => { const found = await send('/v1/account/forgot', values);
          if (found.sent) done('Check your email', 'If that address has an account, a link is on its way. It works for an hour.');
          else done('Email is not set up', 'This server cannot send email. Ask the person who runs it to reset your password.'); });
    },
    reset() {
      show('Choose a new password', 'This signs you out everywhere else.', newPassword, 'Change password', '<a href="/login">Back to sign in</a>',
        async (values) => { await send('/v1/account/reset', {token, password: values.password}); done('Password changed', 'Sign in with your new password.'); });
    },
    invite() {
      show('Join the store', 'New here? Choose a password. If you already have an account, enter its password.', field('password', 'Password', 'password', 'required autocomplete="current-password"'), 'Join', '',
        async (values) => { await send('/v1/account/accept-invite', {token, password: values.password}); done('You have joined', 'Sign in to open the store.'); });
    },
    verify() {
      show('Confirm your email', 'One click and your account is ready.', '', 'Confirm', '', async () => {
        await send('/v1/account/verify', {token}); done('Email confirmed', 'You can sign in now.'); });
    },
  };
  pages[page]();
})();

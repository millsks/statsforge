// Tells the session when someone is using it, and warns them before it stops.
//
// JupyterLab normally builds extensions with Node.js. This one is small enough to write in the form that JupyterLab
// loads, so there is nothing to build.
(() => {
  let shared;

  const library = async (name) => {
    const versions = Object.values(shared[name]);
    return (await versions[0].get())();
  };

  const activate = async (app) => {
    const { Notification } = await library('@jupyterlab/apputils');
    const server = app.serviceManager.serverSettings;
    let used = true;
    let shown = null;

    const ask = async (method) => {
      const token = document.cookie.match(/(?:^|; )_xsrf=([^;]*)/);
      const headers = { ...(token && { 'X-XSRFToken': token[1] }), ...(server.token && { Authorization: `token ${server.token}` }) };
      const { fetch } = server; // browsers refuse to run it as server.fetch()
      const answer = await fetch(`${server.baseUrl}statsforge/time-left`, { method, headers });
      return answer.ok ? answer.json() : {};
    };

    const hide = () => {
      if (shown) Notification.dismiss(shown);
      shown = null;
    };

    const warn = ({ seconds, reason }) => {
      const minutes = Math.max(1, Math.round(seconds / 60));
      const when = `in about ${minutes} minute${minutes === 1 ? '' : 's'}`;
      const idle = reason === 'idle';
      const message = idle
        ? `Nobody has used this session for a while, so it stops ${when}. Your files are kept.`
        : `This session has reached the longest time it may run, so it stops ${when}. Your files are kept.`;
      if (shown) {
        Notification.update({ id: shown, message });
        return;
      }
      const actions = idle ? [{ label: 'Keep it running', callback: () => { used = true; check(); } }] : [];
      shown = Notification.warning(message, { autoClose: false, actions });
    };

    let timer;
    const check = async () => {
      clearTimeout(timer);
      let again = 60;
      const method = used ? 'POST' : 'GET';
      used = false;
      try {
        const left = await ask(method);
        again = left.again ?? again;
        if (!left.warn) return hide();
        warn(left);
        // The kernel's memory goes, but nothing typed into a notebook should.
        if (app.commands.hasCommand('docmanager:save-all')) await app.commands.execute('docmanager:save-all');
      } catch (error) {
        console.warn('Statsforge: could not ask how long this session has left', error);
      } finally {
        clearTimeout(timer);
        timer = setTimeout(check, again * 1000);
      }
    };

    // Being open in a tab isn't use. Typing, clicking and scrolling are.
    for (const event of ['keydown', 'pointerdown', 'wheel']) {
      window.addEventListener(event, () => {
        used = true;
        if (shown) check();
      }, { capture: true, passive: true });
    }
    check();
  };

  const extension = {
    __esModule: true,
    default: { id: 'statsforge:time-left', autoStart: true, activate: (app) => void activate(app) },
  };

  window._JUPYTERLAB = window._JUPYTERLAB || {};
  window._JUPYTERLAB.statsforge = {
    init: (scope) => { shared = scope; },
    get: async () => () => extension,
  };
})();

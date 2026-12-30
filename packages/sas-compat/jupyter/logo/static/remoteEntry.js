// The Statsforge logo in the corner and on the loading screen.
//
// Like the idle warning, this is written in the form that JupyterLab loads, so there is nothing to build. It does
// nothing outside a Statsforge session: logo.py says when it is one, and turns off JupyterLab's own corner logo.
(() => {
  let shared;
  const here = document.currentScript.src.replace(/[^/]*$/, '');
  const settings = document.getElementById('jupyter-config-data');
  const wanted = JSON.parse(settings?.textContent || '{}').statsforge === true;

  if (wanted) {
    // The loading screen stays JupyterLab's own, with its offer to clear a workspace that doesn't open. Only the
    // picture changes. This runs before the screen appears.
    const picture = (name) => `url("${here}statsforge-${name}.svg")`;
    const style = document.createElement('style');
    style.textContent = `
#jupyterlab-splash #galaxy{display:none}
#jupyterlab-splash.light{background:#fff ${picture('logo')} no-repeat center / min(260px,70vw) auto}
#jupyterlab-splash.dark{background:#111 ${picture('logo-dark')} no-repeat center / min(260px,70vw) auto}
#jp-MainLogo.sf-logo{width:20px;height:20px;margin:3px 4px 3px 8px;background:${picture('mark')} no-repeat center / contain}
[data-jp-theme-light="false"] #jp-MainLogo.sf-logo{background-image:${picture('mark-dark')}}
`;
    document.head.append(style);
    for (const name of ['logo', 'logo-dark']) new Image().src = `${here}statsforge-${name}.svg`;
  }

  const activate = async (app) => {
    if (!wanted) return;
    const versions = Object.values(shared['@lumino/widgets']);
    const { Widget } = (await versions[0].get())();
    const corner = new Widget();
    corner.id = 'jp-MainLogo'; // as in JupyterLab, which makes room for it
    corner.addClass('sf-logo');
    corner.node.setAttribute('role', 'img');
    corner.node.setAttribute('aria-label', 'Statsforge');
    app.shell.add(corner, 'top', { rank: 0 });
  };

  const extension = {
    __esModule: true,
    default: { id: 'statsforge-logo:corner', autoStart: true, activate: (app) => void activate(app).catch((error) => console.error('Statsforge: the logo can’t be shown', error)) },
  };

  window._JUPYTERLAB = window._JUPYTERLAB || {};
  window._JUPYTERLAB['statsforge-logo'] = {
    init: (scope) => { shared = scope; },
    get: async () => () => extension,
  };
})();

// A side panel with the lessons of the course, and what someone has finished.
//
// Like the data viewer, this is written in the form that JupyterLab loads, so there is nothing to build.
(() => {
  let shared;

  const library = async (name) => {
    const versions = Object.values(shared[name]);
    return (await versions[0].get())();
  };

  const ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="16" viewBox="0 0 24 24"><path class="jp-icon3" fill="#616161" d="M12 3 1 9l11 6 9-4.91V17h2V9L12 3zM5 13.18v4L12 21l7-3.82v-4L12 17l-7-3.82z"/></svg>';
  const STYLE = `
.sf-learn{height:100%;overflow:hidden auto;min-width:0;padding:10px 12px 24px;box-sizing:border-box;color:var(--jp-ui-font-color1);background:var(--jp-layout-color1);font-size:var(--jp-ui-font-size1);line-height:1.45}
.sf-learn [hidden]{display:none!important}
.sf-learn h2{margin:0 0 6px;font-size:var(--jp-ui-font-size2);font-weight:600}
.sf-learn h3{margin:18px 0 4px;font-size:var(--jp-ui-font-size1);font-weight:600}
.sf-learn p{margin:0 0 8px}
.sf-learn ul{list-style:none;margin:0;padding:0}
.sf-learn li{border-bottom:1px solid var(--jp-border-color2)}
.sf-learn button,.sf-learn input{font:inherit;color:inherit;background:var(--jp-layout-color1);border:1px solid var(--jp-border-color1);border-radius:3px;padding:4px 8px;min-height:28px;box-sizing:border-box}
.sf-learn button{cursor:pointer}
.sf-learn button:hover{background:var(--jp-layout-color2)}
.sf-learn :focus-visible{outline:2px solid var(--jp-brand-color1);outline-offset:1px}
.sf-learn .sfl-lesson{display:block;width:100%;border:0;border-radius:0;text-align:left;padding:7px 4px;background:none}
.sf-learn .sfl-lesson:hover{background:var(--jp-layout-color2)}
.sfl-quiet{display:block;color:var(--jp-ui-font-color2);font-size:var(--jp-ui-font-size0)}
.sf-learn .sfl-again{border:0;padding:0 4px 6px;min-height:0;background:none;color:var(--jp-content-link-color);font-size:var(--jp-ui-font-size0)}
.sfl-open{padding:2px 4px 12px}
.sf-learn ol{margin:0 0 10px;padding-left:20px}
.sf-learn ol li{border:0;padding:3px 0}
.sfl-ask{display:grid;grid-template-columns:minmax(0,1fr);gap:5px;margin:0 0 12px}
.sfl-ask div{display:flex;gap:6px}
.sfl-ask input{flex:1 1 0;width:0;min-width:0}
.sfl-problem{padding:8px 10px;border-left:3px solid var(--jp-error-color1)}
`;

  const make = (tag, options = {}, ...inside) => {
    const { on = {}, attributes = {}, ...rest } = options;
    const made = Object.assign(document.createElement(tag), rest);
    for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
    for (const [name, what] of Object.entries(on)) made.addEventListener(name, what);
    made.append(...inside);
    return made;
  };
  // Text with **bold** parts.
  const words = (text) => text.split('**').map((part, place) => (place % 2 ? make('b', { textContent: part }) : part));

  const activate = async (app) => {
    const [{ Widget }, { LabIcon }, { Dialog, showDialog }] = await Promise.all(
      ['@lumino/widgets', '@jupyterlab/ui-components', '@jupyterlab/apputils'].map(library),
    );
    const server = app.serviceManager.serverSettings;
    const ask = async (body) => {
      const token = document.cookie.match(/(?:^|; )_xsrf=([^;]*)/);
      const headers = { ...(token && { 'X-XSRFToken': token[1] }), ...(server.token && { Authorization: `token ${server.token}` }) };
      const { fetch } = server; // browsers refuse to run it as server.fetch()
      let answer;
      try {
        answer = await fetch(`${server.baseUrl}statsforge/course`, { headers, ...(body && { method: 'POST', body: JSON.stringify(body) }) });
      } catch {
        throw new Error('Your session isn’t answering. Try again in a moment.');
      }
      const said = await answer.json().catch(() => ({}));
      if (!answer.ok) throw new Error(said.message || `Your session answered ${answer.status}.`);
      return said;
    };
    document.head.append(make('style', { textContent: STYLE }));

    const node = make('div', { className: 'sf-learn' });
    class Panel extends Widget {
      onAfterShow() { refresh(); } // exercises may have been finished in a notebook
    }
    const panel = new Panel({ node });
    panel.id = 'statsforge-learn';
    panel.title.icon = new LabIcon({ name: 'statsforge:learn', svgstr: ICON });
    panel.title.caption = 'Learn';
    const problem = make('div', { attributes: { role: 'alert' } });
    const body = make('div');
    node.append(
      make('h2', { textContent: 'Learn Statsforge' }),
      make('p', { textContent: 'Short lessons for people who know SAS. They use made-up data, so you can’t break anything.' }),
      problem, body,
    );

    const attempt = async (what) => {
      problem.replaceChildren();
      try {
        return await what();
      } catch (error) {
        problem.replaceChildren(make('p', { className: 'sfl-problem', textContent: error.message }));
        return undefined;
      }
    };
    // The made-up data appears in the data viewer once it's there.
    const prepared = () => window.dispatchEvent(new Event('statsforge-libraries'));
    const openLesson = (one, again = false) => attempt(async () => {
      if (again) {
        const buttons = [Dialog.cancelButton(), Dialog.okButton({ label: 'Start over' })];
        const sure = await showDialog({ title: 'Start this lesson over?', body: 'You get a fresh notebook. Yours stays beside it, as an earlier copy.', buttons });
        if (!sure.button.accept) return;
      }
      const { path } = await ask({ lesson: one.name, again });
      if (again) for (const open of [...app.shell.widgets('main')]) if (open.context?.path === path) open.dispose(); // it shows the earlier one
      prepared();
      await app.commands.execute('docmanager:open', { path });
      refresh();
    });

    let unfolded = '';
    const counted = (done, all, word) => (done === all ? 'Finished' : `${done} of ${all} ${word}`);
    const line = (one) => {
      const row = make('li', {}, make('button', { className: 'sfl-lesson', on: { click: () => openLesson(one) } }, one.title,
        make('span', { className: 'sfl-quiet', textContent: `${one.minutes} minutes · ${counted(one.done, one.exercises, 'exercises done')}` })));
      if (one.opened) row.append(make('button', { className: 'sfl-again', textContent: 'Start over', attributes: { 'aria-label': `Start over: ${one.title}` }, on: { click: () => openLesson(one, true) } }));
      return row;
    };
    const question = (one) => {
      const said = make('span', { className: 'sfl-quiet', textContent: one.done ? 'You got this one right.' : '', attributes: { role: 'status' } });
      const field = make('input', { required: true, attributes: { 'aria-label': `Answer ${one.number}` } });
      return make('form', { className: 'sfl-ask', on: { submit: (event) => {
        event.preventDefault();
        attempt(async () => {
          const { right } = await ask({ number: one.number, answer: field.value });
          said.textContent = right ? 'That’s right.' : 'Not yet. Look at the steps again, and check your filters.';
          if (right) one.done = true;
        });
      } } }, make('span', {}, ...words(one.text)), make('div', {}, field, make('button', { type: 'submit', textContent: 'Check' })), said);
    };
    const menu = (one) => {
      const inside = make('div', { className: 'sfl-open', hidden: unfolded !== one.name },
        make('p', { textContent: one.intro }), make('ol', {}, ...one.steps.map((step) => make('li', {}, ...words(step)))), ...one.questions.map(question));
      const done = one.questions.filter((each) => each.done).length;
      const head = make('button', { className: 'sfl-lesson', attributes: { 'aria-expanded': String(!inside.hidden) }, on: { click: () => {
        inside.hidden = !inside.hidden;
        unfolded = inside.hidden ? '' : one.name;
        head.setAttribute('aria-expanded', String(!inside.hidden));
        if (!inside.hidden) attempt(async () => { await ask({}); prepared(); });
      } } }, one.title, make('span', { className: 'sfl-quiet', textContent: `${one.minutes} minutes · ${counted(done, one.questions.length, 'questions done')}` }));
      return make('li', {}, head, inside);
    };
    const refresh = () => attempt(async () => {
      if (body.contains(document.activeElement) && document.activeElement.tagName === 'INPUT') return; // someone is typing
      const found = await ask();
      body.replaceChildren(
        make('h3', { textContent: 'If you work in menus' }), make('ul', {}, ...found.menus.map(menu)),
        ...found.levels.flatMap((level) => [make('h3', { textContent: `If you write code: ${level.name}` }), make('ul', {}, ...level.lessons.map(line))]),
      );
    });
    app.shell.add(panel, 'left', { rank: 160 });
    refresh();
  };

  const extension = {
    __esModule: true,
    default: { id: 'statsforge-learn:panel', autoStart: true, activate: (app) => void activate(app).catch((error) => console.error('Statsforge: the course can’t start', error)) },
  };

  window._JUPYTERLAB = window._JUPYTERLAB || {};
  window._JUPYTERLAB['statsforge-learn'] = {
    init: (scope) => { shared = scope; },
    get: async () => () => extension,
  };
})();

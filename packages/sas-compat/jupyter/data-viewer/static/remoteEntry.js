// A side panel with the team's libraries, and a tab that shows a table with its labels and filters.
//
// Like the idle warning, this is written in the form that JupyterLab loads, so there is nothing to build.
// Everything from the data is set as text, never as HTML.
(() => {
  let shared;

  const library = async (name) => {
    const versions = Object.values(shared[name]);
    return (await versions[0].get())();
  };

  // As in viewer.py. The last two take no value.
  const CHOICES = [
    ['=', 'is'], ['!=', 'is not'], ['<', 'is less than'], ['<=', 'is at most'], ['>', 'is greater than'],
    ['>=', 'is at least'], ['contains', 'contains'], ['missing', 'is missing'], ['present', 'is not missing'],
  ];
  const HINTS = {
    number: 'Such as 1000', date: 'Such as 2026-01-31', 'date and time': 'Such as 2026-01-31 14:30',
    time: 'Such as 14:30', 'length of time': 'Such as 30:15:00', 'yes or no': 'yes or no', text: 'Upper and lower case matter',
  };
  const ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="16" viewBox="0 0 24 24"><path class="jp-icon3" fill="#616161" d="M4 4h16v16H4V4zm2 2v3h5V6H6zm7 0v3h5V6h-5zm-7 5v3h5v-3H6zm7 0v3h5v-3h-5zm-7 5v2h5v-2H6zm7 0v2h5v-2h-5z"/></svg>';

  const STYLE = `
.sf-data{display:flex;flex-direction:column;height:100%;overflow:auto;color:var(--jp-ui-font-color1);background:var(--jp-layout-color1);font-size:var(--jp-ui-font-size1)}
.sf-data [hidden]{display:none!important}
.sf-data button,.sf-data select,.sf-data input{font:inherit;color:inherit;background:var(--jp-layout-color1);border:1px solid var(--jp-border-color1);border-radius:3px;padding:4px 8px;min-height:28px;box-sizing:border-box}
.sf-data button{cursor:pointer}
.sf-data button:hover{background:var(--jp-layout-color2)}
.sf-data :focus-visible{outline:2px solid var(--jp-brand-color1);outline-offset:1px}
.sf-head{display:flex;align-items:center;gap:8px;padding:8px 10px}
.sf-head h2{flex:1;margin:0;font-size:var(--jp-ui-font-size1);font-weight:600}
.sf-find{margin:0 10px 8px}
.sf-data .sf-row{display:flex;align-items:baseline;gap:6px;width:100%;border:0;border-radius:0;text-align:left;padding:5px 10px;background:none}
.sf-data .sf-row:hover{background:var(--jp-layout-color2)}
.sf-row .sf-name{overflow-wrap:anywhere}
.sf-arrow{display:inline-block;width:10px;flex:none}
.sf-quiet{color:var(--jp-ui-font-color2);font-size:var(--jp-ui-font-size0);margin-left:auto;white-space:nowrap}
.sf-data ul{list-style:none;margin:0;padding:0}
.sf-tables .sf-row{padding-left:26px}
.sf-data .sf-found{display:block}
.sf-found span{display:block;overflow-wrap:anywhere}
.sf-found .sf-quiet{margin:2px 0 0;white-space:normal}
.sf-about{padding:8px 12px 4px}
.sf-about p{margin:0 0 6px;max-width:80ch;overflow-wrap:anywhere}
.sf-about form{display:grid;gap:8px;max-width:560px;padding:6px 0}
.sf-about label{display:grid;gap:3px}
.sf-about textarea{font:inherit;color:inherit;background:var(--jp-layout-color1);border:1px solid var(--jp-border-color1);border-radius:3px;padding:4px 8px;min-height:60px}
.sf-say{padding:5px 10px 5px 26px;margin:0;color:var(--jp-ui-font-color2)}
.sf-problem{margin:0;padding:8px 12px;border-left:3px solid var(--jp-error-color1);overflow-wrap:anywhere}
.sf-table{overflow:hidden}
.sf-bar{display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:8px 12px;border-bottom:1px solid var(--jp-border-color2)}
.sf-bar h2{margin:0 auto 0 0;font-size:var(--jp-ui-font-size2);font-weight:600;overflow-wrap:anywhere}
.sf-bar form{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.sf-bar select{max-width:220px}
.sf-data .sf-chip{border-radius:14px;padding:3px 10px;background:var(--jp-layout-color2)}
.sf-status{padding:6px 12px;margin:0;color:var(--jp-ui-font-color2)}
.sf-note{padding:4px 12px;margin:0;border-left:3px solid var(--jp-warn-color1);overflow-wrap:anywhere}
.sf-grid{flex:1;overflow:auto;min-height:60px;border-top:1px solid var(--jp-border-color2)}
.sf-grid table{border-collapse:separate;border-spacing:0;font-variant-numeric:tabular-nums}
.sf-grid th,.sf-grid td{padding:4px 10px;text-align:left;border-bottom:1px solid var(--jp-border-color2);border-right:1px solid var(--jp-border-color3);white-space:pre;max-width:360px;overflow:hidden;text-overflow:ellipsis;vertical-align:top}
.sf-grid thead th{position:sticky;top:0;background:var(--jp-layout-color2);z-index:1;font-weight:600}
.sf-grid thead th span{display:block;font-weight:400;color:var(--jp-ui-font-color2);font-size:var(--jp-ui-font-size0)}
.sf-grid tbody th{position:sticky;left:0;background:var(--jp-layout-color2);font-weight:400;color:var(--jp-ui-font-color2);text-align:right}
.sf-grid thead th:first-child{left:0;z-index:2}
.sf-grid .sf-number{text-align:right}
.sf-grid .sf-gone{color:var(--jp-ui-font-color2)}
.sf-grid .sf-more{margin:10px 12px}
`;

  const make = (tag, options = {}, ...inside) => {
    const { on = {}, attributes = {}, ...rest } = options;
    const made = Object.assign(document.createElement(tag), rest);
    for (const [name, value] of Object.entries(attributes)) made.setAttribute(name, value);
    for (const [name, what] of Object.entries(on)) made.addEventListener(name, what);
    made.append(...inside);
    return made;
  };

  const activate = async (app) => {
    const [{ Widget }, { LabIcon }, { MainAreaWidget, Notification }] = await Promise.all(
      ['@lumino/widgets', '@jupyterlab/ui-components', '@jupyterlab/apputils'].map(library),
    );
    const server = app.serviceManager.serverSettings;

    const ask = async (path, body, signal) => {
      const token = document.cookie.match(/(?:^|; )_xsrf=([^;]*)/);
      const headers = { ...(token && { 'X-XSRFToken': token[1] }), ...(server.token && { Authorization: `token ${server.token}` }) };
      const options = { headers, signal, ...(body && { method: 'POST', body: JSON.stringify(body) }) };
      const { fetch } = server; // browsers refuse to run it as server.fetch()
      let answer;
      try {
        answer = await fetch(`${server.baseUrl}statsforge/${path}`, options);
      } catch (error) {
        throw error.name === 'AbortError' ? error : new Error('Your session isn’t answering. Try again in a moment.');
      }
      const said = await answer.json().catch(() => ({}));
      if (!answer.ok) throw new Error(said.message || `Your session answered ${answer.status}.`);
      return said;
    };

    document.head.append(make('style', { textContent: STYLE }));
    const icon = new LabIcon({ name: 'statsforge:data', svgstr: ICON });

    // --- One table -----------------------------------------------------------------------------

    const open = new Map();
    const show = (from, table) => {
      const key = JSON.stringify([from, table]);
      if (open.has(key) && !open.get(key).isDisposed) return app.shell.activateById(open.get(key).id);
      const node = make('div', { className: 'sf-data sf-table' });
      const content = new Widget({ node });
      const tab = new MainAreaWidget({ content });
      tab.id = `statsforge-data-${open.size}-${Date.now()}`;
      tab.title.label = table;
      tab.title.caption = `${table} in ${from}`;
      tab.title.icon = icon;
      tab.title.closable = true;
      open.set(key, tab);
      fill(node, tab, from, table);
      app.shell.add(tab, 'main');
      app.shell.activateById(tab.id);
    };

    const fill = (node, tab, from, table) => {
      const where = [];
      let limit = 500;
      let columns = [];
      let code = '';
      let meanings = {}; // of the columns
      const about = make('div', { className: 'sf-about' });
      let stay = false; // when more rows are added below
      let asking;

      const column = make('select', { attributes: { 'aria-label': 'Column' }, on: { change: () => hint() } });
      const choice = make('select', { attributes: { 'aria-label': 'Condition' }, on: { change: () => hint() } });
      for (const [value, words] of CHOICES) choice.append(new Option(words, value));
      const value = make('input', { size: 24, attributes: { 'aria-label': 'Value' } });
      const add = make('button', { type: 'submit', textContent: 'Add filter' });
      const form = make('form', { on: { submit: (event) => {
        event.preventDefault();
        where.push([column.value, choice.value, value.value]);
        load(() => where.pop(), () => { value.value = ''; });
      } } }, column, choice, value, add);
      const copy = make('button', { textContent: 'Copy Python', title: 'Copy the code that reads these rows in a notebook', on: { click: async () => {
        try {
          await navigator.clipboard.writeText(code);
          Notification.success('Copied. Paste it into a notebook cell.', { autoClose: 3000 });
        } catch {
          Notification.info(code, { autoClose: false }); // the browser may not allow copying
        }
      } } });
      const again = make('button', { textContent: 'Refresh', on: { click: () => load() } });
      const chips = make('div', { className: 'sf-bar', hidden: true, attributes: { role: 'group', 'aria-label': 'Filters' } });
      const status = make('p', { className: 'sf-status', attributes: { role: 'status' } });
      const notes = make('div');
      const problem = make('div', { attributes: { role: 'alert' } });
      const grid = make('div', { className: 'sf-grid', tabIndex: 0, attributes: { role: 'region', 'aria-label': `Rows of ${table}` } });
      node.append(
        make('div', { className: 'sf-bar' }, make('h2', { textContent: `${from}.${table}` }), again, copy),
        about, make('div', { className: 'sf-bar' }, form), chips, problem, notes, status, grid,
      );
      copy.disabled = add.disabled = true;

      // What the team wrote about it. The table shows without this, so a problem here stays quiet.
      const tell = async () => {
        let known;
        try {
          known = await ask(`about?library=${encodeURIComponent(from)}&table=${encodeURIComponent(table)}`);
        } catch {
          return;
        }
        const now = known.about;
        meanings = Object.fromEntries((now.columns ?? []).map((one) => [one.name, one.description]));
        for (const head of grid.querySelectorAll('thead th[data-name]')) name(head);
        const facts = [now.owner && `Owner: ${now.owner}`, now.sensitivity && `Sensitivity: ${now.sensitivity}`].filter(Boolean);
        const edit = make('button', { textContent: 'Describe', attributes: { 'aria-expanded': 'false' }, on: { click: () => {
          fields.hidden = !fields.hidden;
          edit.setAttribute('aria-expanded', String(!fields.hidden));
        } } });
        const text = make('textarea', { value: now.description ?? '', maxLength: 4000 });
        const owner = make('input', { value: now.owner ?? '', maxLength: 255 });
        const level = make('select', {}, new Option('Not said', ''), ...known.sensitivity.map((one) => new Option(one, one)));
        level.value = now.sensitivity ?? '';
        const fault = make('p', { attributes: { role: 'alert' } });
        const fields = make('form', { hidden: true, on: { submit: async (event) => {
          event.preventDefault();
          const given = { description: text.value, owner: owner.value, sensitivity: level.value };
          const changed = Object.entries(given).filter(([key, value]) => value !== (now[key] ?? ''));
          try {
            if (changed.length) await ask('about', { library: from, table, ...Object.fromEntries(changed) });
            await tell();
          } catch (error) {
            fault.textContent = error.message;
          }
        } } }, make('label', {}, 'Description', text), make('label', {}, 'Owner', owner), make('label', {}, 'Sensitivity', level), fault,
        make('div', {}, make('button', { type: 'submit', textContent: 'Save' })));
        about.replaceChildren(
          make('p', { textContent: now.description || 'Nobody has described this table yet.' }),
          ...(facts.length ? [make('p', { className: 'sf-facts', textContent: facts.join(' · ') })] : []), edit, fields,
        );
      };
      const name = (head) => {
        const one = columns.find((each) => each.name === head.dataset.name);
        const words = meanings[one.name] || one.label;
        head.title = [one.name, words, one.format && `Format ${one.format}`, one.kind].filter(Boolean).join('\n');
        head.replaceChildren(one.name, ...(words ? [make('span', { textContent: words })] : []));
      };

      const hint = () => {
        const kind = columns.find((one) => one.name === column.value)?.kind;
        const words = ['missing', 'present'].includes(choice.value);
        value.hidden = words;
        value.required = !words;
        value.placeholder = HINTS[kind] || '';
      };

      const draw = (found) => {
        const chosen = column.value;
        if (JSON.stringify(columns) !== JSON.stringify(found.columns)) {
          columns = found.columns;
          column.replaceChildren(...columns.map((one) => new Option(one.name, one.name)));
          if (columns.some((one) => one.name === chosen)) column.value = chosen;
        }
        hint();
        ({ code } = found);
        const rows = found.rows.map((row, place) => make('tr', {},
          make('th', { scope: 'row', textContent: place + 1 }),
          ...row.map((text, at) => {
            const cell = make('td', { textContent: text ?? '.' });
            if (columns[at].kind === 'number') cell.className = 'sf-number';
            if (text === null) { cell.classList.add('sf-gone'); cell.title = 'Missing'; } else if (text.length > 40) cell.title = text;
            return cell;
          })));
        const heads = columns.map((one) => {
          const head = make('th', { scope: 'col', className: one.kind === 'number' ? 'sf-number' : '' });
          head.dataset.name = one.name;
          name(head);
          return head;
        });
        const shown = make('table', {}, make('thead', {}, make('tr', {}, make('th', { scope: 'col', textContent: 'Row' }), ...heads)), make('tbody', {}, ...rows));
        const left = grid.scrollLeft;
        const top = grid.scrollTop;
        grid.replaceChildren(shown);
        if (found.more && !found.searched && limit < found.most) {
          grid.append(make('button', { className: 'sf-more', textContent: 'Show more rows', on: { click: () => { limit = Math.min(found.most, limit * 3); stay = true; load(); } } }));
        }
        grid.scrollTo(left, stay ? top : 0);
        stay = false;

        const count = found.rows.length.toLocaleString();
        const all = found.total?.toLocaleString();
        let words = found.more ? `The first ${count} rows` : `${count} ${found.rows.length === 1 ? 'row' : 'rows'}`;
        if (found.more && all) words += ` of ${all}`;
        if (where.length) words += ' that match';
        if (found.searched) words += `. Stopped after looking at ${found.searched.toLocaleString()} rows. Use a notebook to search them all.`;
        else if (found.more && limit >= found.most) words += '. Add a filter or use a notebook to see others.';
        status.textContent = words;
        notes.replaceChildren(...found.notes.map((text) => make('p', { className: 'sf-note', textContent: text })));
      };

      const list = () => {
        chips.hidden = !where.length;
        chips.replaceChildren(...where.map(([name, chosen, text], place) => {
          const words = `${name} ${CHOICES.find(([one]) => one === chosen)[1]}${['missing', 'present'].includes(chosen) ? '' : ` ${text}`}`;
          return make('button', {
            className: 'sf-chip', textContent: `${words} ✕`, attributes: { 'aria-label': `Remove the filter: ${words}` },
            on: { click: () => { const [gone] = where.splice(place, 1); load(() => where.splice(place, 0, gone)); column.focus(); } },
          });
        }));
      };

      // If it fails, the filter that was just changed goes back to what it was.
      const load = async (undo, done) => {
        asking?.abort();
        const mine = asking = new AbortController();
        problem.replaceChildren();
        status.textContent = 'Reading…';
        node.setAttribute('aria-busy', 'true');
        try {
          const found = await ask('rows', { library: from, table, where, limit }, mine.signal);
          if (asking !== mine) return;
          done?.();
          draw(found);
          copy.disabled = add.disabled = false;
        } catch (error) {
          if (error.name === 'AbortError') return;
          undo?.();
          problem.replaceChildren(make('p', { className: 'sf-problem', textContent: error.message }));
          status.textContent = '';
        } finally {
          if (asking === mine) node.removeAttribute('aria-busy');
        }
        list();
      };
      tab.disposed.connect(() => asking?.abort());
      load();
      tell();
    };

    // --- The side panel ------------------------------------------------------------------------

    const side = make('div', { className: 'sf-data' });
    const panel = new Widget({ node: side });
    panel.id = 'statsforge-data';
    panel.title.icon = icon;
    panel.title.caption = 'Data libraries';
    const find = make('input', { className: 'sf-find', type: 'search', placeholder: 'Search tables and columns', attributes: { 'aria-label': 'Search tables and columns' }, on: { input: () => soon() } });
    const said = make('p', { className: 'sf-say', hidden: true, attributes: { role: 'status' } });
    const results = make('ul', { hidden: true });
    const names = make('ul');
    const expanded = new Set();

    let timer;
    let searching;
    const soon = () => { clearTimeout(timer); timer = setTimeout(search, 300); };
    const search = async (again = false) => {
      searching?.abort();
      const words = find.value.trim();
      names.hidden = Boolean(words);
      said.hidden = results.hidden = !words;
      if (!words) {
        said.textContent = '';
        return;
      }
      const mine = searching = new AbortController();
      said.textContent = 'Searching…';
      try {
        const found = await ask(`search?words=${encodeURIComponent(words)}${again ? '&again=1' : ''}`, undefined, mine.signal);
        if (searching !== mine) return;
        const all = found.tables.length + found.more;
        const count = `${all.toLocaleString()} ${all === 1 ? 'table' : 'tables'}.${found.more ? ` The first ${found.tables.length} are here.` : ''}`;
        said.textContent = [all ? count : 'No table has all of these words.', ...found.notes].join(' ');
        results.replaceChildren(...found.tables.map((one) => {
          const more = [one.description, one.matches.length && `Columns: ${one.matches.join(', ')}`, one.sensitivity].filter(Boolean);
          return make('li', {}, make('button', { className: 'sf-row sf-found', on: { click: () => show(one.library, one.table) } },
            make('span', { className: 'sf-name', textContent: `${one.library}.${one.table}` }),
            ...more.map((text) => make('span', { className: 'sf-quiet', textContent: text }))));
        }));
      } catch (error) {
        if (error.name === 'AbortError') return;
        said.textContent = error.message;
        results.replaceChildren();
      }
    };

    const branch = ({ name, kind }) => {
      const under = make('ul', { className: 'sf-tables', hidden: true });
      const arrow = make('span', { className: 'sf-arrow', textContent: '▸', attributes: { 'aria-hidden': 'true' } });
      let filled = false;
      const turn = async () => {
        under.hidden = !under.hidden;
        head.setAttribute('aria-expanded', String(!under.hidden));
        arrow.textContent = under.hidden ? '▸' : '▾';
        expanded[under.hidden ? 'delete' : 'add'](name);
        if (under.hidden || filled) return;
        filled = true;
        under.replaceChildren(make('li', { className: 'sf-say', textContent: 'Reading…' }));
        try {
          const { tables } = await ask(`tables?library=${encodeURIComponent(name)}`);
          under.replaceChildren(...tables.map((table) => make('li', {}, make('button', { className: 'sf-row', on: { click: () => show(name, table) } }, make('span', { className: 'sf-name', textContent: table })))));
          if (!tables.length) under.replaceChildren(make('li', { className: 'sf-say', textContent: 'No tables' }));
        } catch (error) {
          filled = false; // so that opening it again asks again
          under.replaceChildren(make('li', {}, make('p', { className: 'sf-problem', textContent: error.message, attributes: { role: 'alert' } })));
        }
      };
      const head = make('button', { className: 'sf-row', attributes: { 'aria-expanded': 'false' }, on: { click: turn } },
        arrow, make('span', { className: 'sf-name', textContent: name }), make('span', { className: 'sf-quiet', textContent: kind }));
      if (expanded.has(name)) turn();
      return make('li', {}, head, under);
    };

    const refresh = async () => {
      try {
        const { libraries } = await ask('libraries');
        names.replaceChildren(...libraries.map(branch));
        find.hidden = !libraries.length;
        if (!libraries.length) names.replaceChildren(make('li', { className: 'sf-say', textContent: 'Your team has no libraries yet.' }));
      } catch (error) {
        names.replaceChildren(make('li', {}, make('p', { className: 'sf-problem', textContent: error.message, attributes: { role: 'alert' } })));
      }
    };
    side.append(make('div', { className: 'sf-head' }, make('h2', { textContent: 'Data libraries' }), make('button', { textContent: 'Refresh', on: { click: () => { refresh(); search(true); } } })), find, said, results, names);
    app.shell.add(panel, 'left', { rank: 150 });
    refresh();
  };

  const extension = {
    __esModule: true,
    default: { id: 'statsforge-data:viewer', autoStart: true, activate: (app) => void activate(app).catch((error) => console.error('Statsforge: the data viewer can’t start', error)) },
  };

  window._JUPYTERLAB = window._JUPYTERLAB || {};
  window._JUPYTERLAB['statsforge-data'] = {
    init: (scope) => { shared = scope; },
    get: async () => () => extension,
  };
})();

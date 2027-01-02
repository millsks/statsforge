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
.sf-views{display:flex}
.sf-data .sf-views button{border-radius:0;margin-left:-1px}
.sf-data .sf-views button[aria-pressed=true]{background:var(--jp-brand-color1);border-color:var(--jp-brand-color1);color:var(--jp-ui-inverse-font-color1)}
.sf-task{flex:1;min-height:0;display:flex;flex-wrap:wrap;overflow:auto;border-top:1px solid var(--jp-border-color2)}
.sf-left{flex:1 1 260px;max-width:360px;max-height:100%;overflow:auto;box-sizing:border-box;padding:10px 12px}
.sf-left,.sf-task form{display:flex;flex-direction:column;gap:12px}
.sf-join{border:1px solid var(--jp-border-color2);border-radius:3px;padding:8px 10px;display:grid;gap:8px}
.sf-join label{display:grid;gap:3px;min-width:0}
.sf-pair{display:grid;grid-template-columns:minmax(0,1fr) auto minmax(0,1fr);gap:6px;align-items:center}
.sf-data .sf-plain{justify-self:start;align-self:start}
.sf-save{display:flex;flex-wrap:wrap;gap:6px}
.sf-fields{display:contents}
.sf-left>label,.sf-task form>label,.sf-fields>label,.sf-task fieldset{display:grid;gap:3px;border:0;margin:0;padding:0;min-width:0}
.sf-task legend{padding:0 0 3px}
.sf-fields>label.sf-check,.sf-task form>label.sf-check{display:flex;align-items:center;gap:6px}
.sf-data .sf-check input,.sf-data .sf-list input{min-height:0;margin:0}
.sf-task select{width:100%;min-width:0}
.sf-list{max-height:170px;overflow:auto;border:1px solid var(--jp-border-color1);border-radius:3px;padding:4px 8px;display:grid;gap:4px}
.sf-list label{display:flex;gap:6px;align-items:center;overflow-wrap:anywhere}
.sf-task form .sf-quiet{margin:0;white-space:normal}
.sf-data .sf-run{background:var(--jp-brand-color1);border-color:var(--jp-brand-color1);color:var(--jp-ui-inverse-font-color1);font-weight:600;position:sticky;bottom:0;flex:none}
.sf-data .sf-run:hover{background:var(--jp-brand-color0)}
.sf-result{flex:3 1 400px;min-height:380px;max-height:100%;display:flex;flex-direction:column;border-left:1px solid var(--jp-border-color2);min-width:0}
.sf-result iframe{flex:1;border:0;background:#fff;min-height:200px}
.sf-result pre{margin:0;padding:8px 12px;max-height:150px;overflow:auto;font-family:var(--jp-code-font-family);font-size:var(--jp-code-font-size);background:var(--jp-layout-color2)}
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
    const [{ Widget }, { LabIcon }, { Dialog, MainAreaWidget, Notification, showDialog }] = await Promise.all(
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
      if (!answer.ok) throw Object.assign(new Error(said.message || `Your session answered ${answer.status}.`), { status: answer.status });
      return said;
    };

    const copyCode = async (code) => {
      try {
        await navigator.clipboard.writeText(code);
        Notification.success('Copied. Paste it into a notebook cell.', { autoClose: 3000 });
      } catch {
        Notification.info(code, { autoClose: false }); // the browser may not allow copying
      }
    };

    document.head.append(make('style', { textContent: STYLE }));
    const icon = new LabIcon({ name: 'statsforge:data', svgstr: ICON });

    // --- Tasks that were saved -----------------------------------------------------------------

    const kept = { saved: [], share: false, notes: [] };
    const told = new Set(); // what to draw again when they change
    const readKept = async () => {
      try {
        Object.assign(kept, await ask('saved-tasks'));
      } catch (error) {
        kept.notes = [error.message];
      }
      for (const tell of told) tell();
    };
    const sure = async (title, body, label) => (await showDialog({ title, body, buttons: [Dialog.cancelButton(), Dialog.warnButton({ label })] })).button.accept;

    // --- One table -----------------------------------------------------------------------------

    const open = new Map();
    const show = (from, table, saved) => {
      const key = JSON.stringify([from, table]);
      if (open.has(key) && !open.get(key).tab.isDisposed) {
        app.shell.activateById(open.get(key).tab.id);
        if (saved) open.get(key).use(saved);
        return;
      }
      const node = make('div', { className: 'sf-data sf-table' });
      const content = new Widget({ node });
      const tab = new MainAreaWidget({ content });
      tab.id = `statsforge-data-${open.size}-${Date.now()}`;
      tab.title.label = table;
      tab.title.caption = `${table} in ${from}`;
      tab.title.icon = icon;
      tab.title.closable = true;
      open.set(key, { tab, ...fill(node, tab, from, table) });
      if (saved) open.get(key).use(saved);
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
      const copy = make('button', { textContent: 'Copy Python', title: 'Copy the code that reads these rows in a notebook', on: { click: () => copyCode(code) } });
      const again = make('button', { textContent: 'Refresh', on: { click: () => load() } });
      const chips = make('div', { className: 'sf-bar', hidden: true, attributes: { role: 'group', 'aria-label': 'Filters' } });
      const status = make('p', { className: 'sf-status', attributes: { role: 'status' } });
      const notes = make('div');
      const problem = make('div', { attributes: { role: 'alert' } });
      const tasks = analyze(from, table, where, () => columns, async (wanted) => {
        const before = [...where];
        if (JSON.stringify(before) === JSON.stringify(wanted)) return true;
        where.splice(0, Infinity, ...wanted);
        await load(() => where.splice(0, Infinity, ...before));
        return JSON.stringify(where) === JSON.stringify(wanted);
      });
      const turn = (working) => {
        for (const [button, on] of [[toRows, !working], [toTasks, working]]) button.setAttribute('aria-pressed', String(on));
        for (const one of [status, grid, again, copy]) one.hidden = working;
        tasks.node.hidden = !working;
        if (working) tasks.start();
      };
      const toRows = make('button', { textContent: 'Rows', on: { click: () => turn(false) } });
      const toTasks = make('button', { textContent: 'Analyze', title: 'Summarize or chart these rows, without writing code', on: { click: () => turn(true) } });
      const views = make('div', { className: 'sf-views', attributes: { role: 'group', 'aria-label': 'View' } }, toRows, toTasks);
      const grid = make('div', { className: 'sf-grid', tabIndex: 0, attributes: { role: 'region', 'aria-label': `Rows of ${table}` } });
      node.append(
        make('div', { className: 'sf-bar' }, make('h2', { textContent: `${from}.${table}` }), views, again, copy),
        about, make('div', { className: 'sf-bar' }, form), chips, problem, notes, status, grid, tasks.node,
      );
      copy.disabled = add.disabled = true;
      turn(false);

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
          tasks.changed();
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
      tab.disposed.connect(() => { asking?.abort(); tasks.close(); });
      const first = load();
      tell();
      const use = async (saved) => {
        await first;
        if (!columns.length) return; // the table can't be read, and it says why
        turn(true);
        await tasks.use(saved);
      };
      return { use };
    };

    // --- Forms that write Python ---------------------------------------------------------------

    let libraryNames = [];
    let forms; // tasks.py says what each one asks
    const analyze = (from, table, where, columns, refilter) => {
      const node = make('div', { className: 'sf-task' });
      const given = {}; // what was chosen, for each task
      let known = ''; // the columns that the form was drawn with
      let task;
      let code = '';
      let ran = ''; // what the result on the screen was made from
      let asking;

      const pick = make('select', { on: { change: () => { task = forms.find((one) => one.name === pick.value); draw(); } } });
      const fields = make('div', { className: 'sf-fields' });
      const go = make('button', { type: 'submit', className: 'sf-run', textContent: 'Run' });
      const form = make('form', { attributes: { 'aria-label': 'Task' }, on: { submit: (event) => { event.preventDefault(); run(); } } });
      const status = make('p', { className: 'sf-status', textContent: 'Make your choices, then click Run.', attributes: { role: 'status' } });
      const problem = make('div', { attributes: { role: 'alert' } });
      const notes = make('div');
      // No scripts run in it, and nothing in it can reach JupyterLab.
      const frame = make('iframe', { hidden: true, title: 'Result', attributes: { sandbox: '' } });
      const text = make('pre', { tabIndex: 0, attributes: { role: 'region', 'aria-label': 'Python' } });
      const notebook = make('button', { textContent: 'Open in a notebook', on: { click: () => toNotebook() } });
      const copy = make('button', { textContent: 'Copy Python', on: { click: () => copyCode(code) } });
      const made = make('div', { hidden: true }, make('div', { className: 'sf-bar' }, make('h2', { textContent: 'The Python that made this' }), notebook, copy), text);

      let loaded; // the saved task that the form was filled with
      const same = (one, other) => one && other && one.name === other.name && one.shared === other.shared;
      const fromHere = (one) => one.library === from && one.table === table;
      const choose = make('select', { on: { change: () => { if (choose.value) use(kept.saved[choose.value]); } } });
      const later = make('label', { hidden: true }, 'Saved tasks', choose);
      const title = make('input', { required: true, maxLength: 80 });
      const team = make('input', { type: 'checkbox' });
      const share = make('label', { className: 'sf-check' }, team, 'Share it with the team');
      const fault = make('p', { className: 'sf-problem', hidden: true, attributes: { role: 'alert' } });
      const saving = make('form', { hidden: true, attributes: { 'aria-label': 'Save this task' }, on: { submit: (event) => { event.preventDefault(); save(); } } },
        make('label', {}, 'Name', title), share, fault,
        make('div', { className: 'sf-save' }, make('button', { type: 'submit', textContent: 'Save' }), make('button', { type: 'button', textContent: 'Cancel', on: { click: () => naming(false) } })));
      const naming = (wanted) => {
        saving.hidden = !wanted;
        buttons.hidden = wanted;
        fault.hidden = true;
        if (wanted) { title.value = loaded?.name ?? ''; team.checked = kept.share && Boolean(loaded?.shared); title.focus(); } else toSave.focus();
      };
      const toSave = make('button', { textContent: 'Save this task', on: { click: () => naming(true) } });
      const drop = make('button', { textContent: 'Delete', hidden: true, on: { click: async () => {
        const gone = loaded;
        if (!await sure('Delete the saved task?', `“${gone.name}” goes away${gone.shared ? ' for everyone on your team' : ''}. Your data stays.`, 'Delete')) return;
        try {
          await ask('saved-tasks', { name: gone.name, shared: gone.shared, remove: true });
          loaded = undefined;
        } catch (error) {
          Notification.error(error.message, { autoClose: 5000 });
        }
        readKept();
      } } });
      const buttons = make('div', { className: 'sf-save' }, toSave, drop);
      const left = make('div', { className: 'sf-left', hidden: true }, later, form, buttons, saving);

      const save = async (replace) => {
        const about = { name: title.value.trim(), shared: team.checked, library: from, table, task: task.name, choices: choices(), where, joins: plainJoins() };
        try {
          await ask('saved-tasks', { ...about, replace: replace ?? Boolean(same(about, loaded)) });
        } catch (error) {
          if (error.status === 409 && await sure('Replace the saved task?', `${error.message} Saving this one replaces it.`, 'Replace')) return save(true);
          fault.textContent = error.message;
          fault.hidden = false;
          return;
        }
        loaded = structuredClone(about);
        naming(false);
        Notification.success(`Saved. ${about.shared ? 'Your team finds it' : 'It’s'} under Saved tasks.`, { autoClose: 3000 });
        readKept();
      };
      const listKept = () => {
        const group = (label, fits) => {
          const found = kept.saved.map((one, place) => [one, place]).filter(([one]) => fits(one));
          return found.length ? [make('optgroup', { label }, ...found.map(([one, place]) => new Option(`${one.name}${one.shared ? ' (team)' : ''}${fromHere(one) ? '' : `, from ${one.library}.${one.table}`}`, place)))] : [];
        };
        choose.replaceChildren(new Option('Choose one to run it', ''), ...group('For this table', fromHere), ...group('From other tables', (one) => !fromHere(one)));
        const place = kept.saved.findIndex((one) => same(one, loaded));
        choose.value = place < 0 ? '' : String(place);
        later.hidden = !kept.saved.length;
        share.hidden = !kept.share;
        drop.hidden = place < 0 || (loaded.shared && !kept.share);
      };
      told.add(listKept);

      // Fill in the form from a saved task, which may be from a table with other columns.
      const use = async (one) => {
        await start();
        if (!task) return;
        if (asking) stop();
        const missing = new Set();
        joins.length = 0;
        const match = (name, numbers) => {
          const all = allColumns();
          const found = all.find((each) => each.name === name) ?? all.find((each) => each.name.toLowerCase() === name.toLowerCase());
          if (found && (!numbers || found.kind === 'number')) return found.name;
          missing.add(name);
          return '';
        };
        const filters = one.where.map(([name, ...rest]) => [match(name), ...rest]).filter(([name]) => name);
        for (const { on, ...rest } of structuredClone(one.joins)) {
          const join = { ...rest, on: [] };
          await readColumns(join);
          join.on = on.map(([ours, theirs]) => [match(ours), join.columns?.some((each) => each.name === theirs) ? theirs : '']);
          joins.push(join);
        }
        const broken = joins.find((join) => join.problem || join.on.some((pair) => pair.includes('')));
        task = forms.find((each) => each.name === one.task);
        pick.value = task.name;
        delete given[task.name];
        const chosen = choices();
        for (const field of task.fields) {
          const value = one.choices[field.name];
          if (value === undefined || value === null) continue;
          if (field.kind === 'columns') chosen[field.name] = value.map((name) => match(name, field.numbers)).filter(Boolean);
          else if (field.kind === 'column') chosen[field.name] = value && match(value, field.numbers);
          else chosen[field.name] = Array.isArray(value) ? [...value] : value;
        }
        loaded = one;
        listKept();
        drawJoins();
        draw();
        if (!await refilter(filters)) return; // the message is above the form
        if (loaded !== one) return;
        if (!missing.size && !broken) return run();
        changed();
        problem.replaceChildren(make('p', { className: 'sf-problem', textContent: broken && !missing.size ? `Columns from ${broken.table} can’t be added as they were. Check how the tables match, then click Run.` : `This table has no ${missing.size === 1 ? 'column' : 'columns'} ${[...missing].join(', ')} of the right kind, so that part of the task was left out. Check the form and the filters, then click Run.` }));
      };

      node.append(left, make('div', { className: 'sf-result' }, problem, notes, status, frame, made));

      // Other tables whose columns are added to this one, before the task starts.
      const joins = [];
      const plainJoins = () => joins.map((join) => ({ library: join.library, table: join.table, on: join.on, keep: join.keep }));
      // As _together in tasks.py does it. ``until`` leaves out that join and those after it.
      const allColumns = (until = joins.length) => {
        const all = [...columns()];
        for (const join of joins.slice(0, until)) {
          const taken = new Set(all.map((one) => one.name.toLowerCase()));
          const used = join.on.map((pair) => pair[1]);
          const added = (join.columns ?? []).filter((one) => !used.includes(one.name));
          all.push(...added.map((one) => ({ ...one, name: taken.has(one.name.toLowerCase()) ? `${one.name}_${join.table}` : one.name })));
        }
        return all;
      };
      const joined = make('div', { className: 'sf-fields' });
      const addJoin = make('button', { type: 'button', className: 'sf-plain', textContent: 'Add columns from another table', on: { click: () => {
        joins.push({ library: from, table: '', on: [['', '']], keep: 'left' });
        drawJoins();
        joined.lastElementChild.querySelector('select').focus();
      } } });
      const readColumns = async (join) => {
        Object.assign(join, { problem: '', columns: undefined });
        const wanted = join.table;
        if (!wanted) return;
        try {
          const found = await ask(`columns?library=${encodeURIComponent(join.library)}&table=${encodeURIComponent(wanted)}`);
          if (join.table === wanted) join.columns = found.columns;
        } catch (error) {
          if (join.table === wanted) join.problem = error.message;
        }
      };
      const tablesOf = {}; // the names in each library, once they're known
      const reading = {};
      const readTables = async (join) => {
        const wanted = join.library; // someone may choose another one before the answer comes
        try {
          reading[wanted] ??= ask(`tables?library=${encodeURIComponent(wanted)}`);
          tablesOf[wanted] = (await reading[wanted]).tables;
        } catch (error) {
          if (join.library === wanted) join.problem = error.message;
        }
        delete reading[wanted];
        drawJoins();
      };
      const redraw = () => { drawJoins(); draw(); changed(); };
      const list = (label, options, value, change) => {
        const made = make('select', { attributes: { 'aria-label': label }, on: { change: (event) => change(event.target.value) } }, ...options.map(([each, words]) => new Option(words ?? each, each)));
        made.value = value;
        return made;
      };
      const drawJoins = () => {
        joined.replaceChildren(...joins.map((join, place) => {
          const there = tablesOf[join.library];
          if (!there && !join.problem) readTables(join);
          const pickLibrary = list('Library', libraryNames.map((name) => [name]), join.library, (value) => {
            Object.assign(join, { library: value, table: '', columns: undefined, on: [['', '']], problem: '' });
            redraw();
          });
          const pickTable = list('Table', [['', there ? 'Choose a table' : 'Reading…'], ...(there ?? [join.table].filter(Boolean)).map((name) => [name])], join.table, async (value) => {
            Object.assign(join, { table: value, on: [['', '']] });
            await readColumns(join);
            // If one column has the same name in both, that is most likely the one that matches.
            const ours = allColumns(place);
            const both = (join.columns ?? []).flatMap((one) => ours.filter((own) => own.name.toLowerCase() === one.name.toLowerCase() && own.kind === one.kind).map((own) => [own.name, one.name]));
            if (both.length === 1) join.on = both;
            redraw();
          });
          const named = ({ name, label }) => [name, label ? `${name} (${label})` : name];
          const pairs = join.on.map((pair) => make('div', { className: 'sf-pair' },
            list('Your column', [['', 'Your column'], ...allColumns(place).map(named)], pair[0], (value) => { pair[0] = value; redraw(); }), '=',
            list(`Column in ${join.table}`, [['', 'Its column'], ...(join.columns ?? []).map(named)], pair[1], (value) => { pair[1] = value; redraw(); })));
          const matching = join.columns ? [
            make('span', { textContent: 'Rows match where' }), ...pairs,
            make('button', { type: 'button', className: 'sf-plain', textContent: 'Match another column too', on: { click: () => { join.on.push(['', '']); drawJoins(); } } }),
            make('label', {}, 'Keep', list('Keep', [['left', 'Every row of this table'], ['inner', 'Only rows that have a match']], join.keep, (value) => { join.keep = value; changed(); })),
          ] : [];
          return make('div', { className: 'sf-join', attributes: { role: 'group', 'aria-label': `Added table ${place + 1}` } },
            make('label', {}, 'Library', pickLibrary), make('label', {}, 'Table', pickTable), ...matching,
            ...(join.problem ? [make('p', { className: 'sf-problem', textContent: join.problem, attributes: { role: 'alert' } })] : []),
            make('button', { type: 'button', className: 'sf-plain', textContent: 'Remove this table', on: { click: () => { joins.splice(place, 1); redraw(); addJoin.focus(); } } }));
        }));
        addJoin.hidden = joins.length >= 5;
      };

      const choices = () => given[task.name] ??= Object.fromEntries(task.fields.map((one) => [one.name, one.kind.endsWith('s') ? [...one.start ?? []] : one.start ?? '']));
      const asked = () => JSON.stringify([task.name, choices(), where, plainJoins()]);

      const many = (one, chosen, options) => make('fieldset', {}, make('legend', { textContent: one.label }),
        make('div', { className: 'sf-list' }, ...options.map(([value, words]) => make('label', {}, make('input', {
          type: 'checkbox', checked: chosen.includes(value),
          on: { change: (event) => { // in the order that they were chosen
            if (event.target.checked) chosen.push(value); else chosen.splice(chosen.indexOf(value), 1);
            changed();
          } },
        }), words)), ...(options.length ? [] : ['No column fits'])));

      const draw = () => {
        const chosen = choices();
        const fits = (one) => allColumns().filter(({ kind }) => !one.numbers || kind === 'number').map(({ name, label }) => [name, label ? `${name} (${label})` : name]);
        fields.replaceChildren(...task.fields.map((one) => {
          if (one.only.length && !one.only[1].includes(chosen[one.only[0]])) return '';
          const set = (value, again) => { chosen[one.name] = value; if (again) draw(); changed(); };
          const hint = one.hint ? [make('p', { className: 'sf-quiet', textContent: one.hint })] : [];
          if (one.kind.endsWith('s')) {
            const made = many(one, chosen[one.name], one.options ? Object.entries(one.options) : fits(one));
            made.append(...hint);
            return made;
          }
          if (one.kind === 'check') {
            return make('label', { className: 'sf-check' }, make('input', { type: 'checkbox', checked: chosen[one.name] === true, on: { change: (event) => set(event.target.checked) } }), one.label);
          }
          if (one.kind === 'text' || one.kind === 'value') return make('label', {}, one.label, make('input', { value: chosen[one.name], maxLength: 200, required: one.needed, on: { input: (event) => set(event.target.value) } }), ...hint);
          // Another field may depend on this one, so the form is drawn again and the focus comes back.
          const leads = task.fields.some((other) => other.only[0] === one.name);
          const list = make('select', { required: one.needed, on: { change: (event) => {
            set(event.target.value, leads);
            if (leads) fields.querySelector(`[data-name="${one.name}"]`)?.focus();
          } } });
          list.dataset.name = one.name;
          if (one.kind === 'column') list.append(new Option(one.needed ? 'Choose a column' : 'None', ''));
          list.append(...(one.options ? Object.entries(one.options) : fits(one)).map(([value, words]) => new Option(words, value)));
          list.value = chosen[one.name];
          return make('label', {}, one.label, list, ...hint);
        }));
      };

      const changed = () => {
        if (!task || asking) return;
        if (known !== JSON.stringify(columns())) { known = JSON.stringify(columns()); drawJoins(); draw(); }
        if (ran) status.textContent = ran === asked() ? '' : 'You changed something since this ran. Click Run for a new result.';
      };

      const stop = () => { asking?.abort(); asking = undefined; go.textContent = 'Run'; node.removeAttribute('aria-busy'); };
      const run = async () => {
        if (asking) { stop(); status.textContent = 'Stopped.'; return; }
        const mine = asking = new AbortController();
        const now = asked();
        problem.replaceChildren();
        notes.replaceChildren();
        status.textContent = 'Working…';
        go.textContent = 'Stop';
        node.setAttribute('aria-busy', 'true');
        try {
          const found = await ask('tasks', { library: from, table, task: task.name, choices: choices(), where, joins: plainJoins() }, mine.signal);
          if (asking !== mine) return;
          ({ code } = found);
          ran = now;
          frame.srcdoc = `<!DOCTYPE html><html lang="en"><meta charset="utf-8"><title>Result</title><body style="margin:0">${found.html}</body></html>`;
          frame.hidden = made.hidden = false;
          text.textContent = code;
          notes.replaceChildren(...found.notes.map((words) => make('p', { className: 'sf-note', textContent: words })));
          status.textContent = `Done. ${found.said}`.trim();
        } catch (error) {
          if (asking !== mine) return;
          ran = code = '';
          frame.hidden = made.hidden = true;
          status.textContent = '';
          problem.replaceChildren(make('p', { className: 'sf-problem', textContent: error.message }));
        }
        stop();
        if (ran && ran !== asked()) changed();
      };

      const toNotebook = async () => {
        const mine = code;
        try {
          const kernelName = app.serviceManager.kernelspecs.specs?.default;
          const panel = await app.commands.execute('notebook:create-new', { kernelName });
          await panel.context.ready;
          panel.content.widgets[0].model.sharedModel.setSource(mine.trimEnd());
        } catch (error) {
          console.error('Statsforge: no new notebook', error);
          Notification.error('A notebook can’t be opened here. Use Copy Python, and paste it into one.', { autoClose: 5000 });
        }
      };

      const start = async () => {
        if (task) return;
        try {
          forms ??= (await ask('tasks')).tasks;
        } catch (error) {
          problem.replaceChildren(make('p', { className: 'sf-problem', textContent: error.message }));
          return;
        }
        if (task) return;
        pick.replaceChildren(...forms.map((one) => new Option(`${one.title} (${one.sas})`, one.name)));
        [task] = forms;
        form.replaceChildren(make('label', {}, 'Task', pick), joined, addJoin, fields, go);
        known = JSON.stringify(columns());
        draw();
        listKept();
        left.hidden = false;
      };
      return { node, start, stop, changed, use, close: () => { stop(); told.delete(listKept); } };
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
        libraryNames = libraries.map((one) => one.name);
        names.replaceChildren(...libraries.map(branch));
        find.hidden = !libraries.length;
        if (!libraries.length) names.replaceChildren(make('li', { className: 'sf-say', textContent: 'Your team has no libraries yet.' }));
      } catch (error) {
        names.replaceChildren(make('li', {}, make('p', { className: 'sf-problem', textContent: error.message, attributes: { role: 'alert' } })));
      }
    };
    const keptList = make('ul');
    const keptPart = make('div', { hidden: true }, make('div', { className: 'sf-head' }, make('h2', { textContent: 'Saved tasks' })), keptList);
    told.add(() => {
      keptPart.hidden = !kept.saved.length && !kept.notes.length;
      keptList.replaceChildren(...kept.saved.map((one) => make('li', {}, make('button', { className: 'sf-row sf-found', on: { click: () => show(one.library, one.table, one) } },
        make('span', { className: 'sf-name', textContent: one.name }),
        make('span', { className: 'sf-quiet', textContent: `${one.library}.${one.table}${one.shared ? ', shared with the team' : ''}` })))),
      ...kept.notes.map((text) => make('li', { className: 'sf-say', textContent: text })));
    });
    side.append(make('div', { className: 'sf-head' }, make('h2', { textContent: 'Data libraries' }), make('button', { textContent: 'Refresh', on: { click: () => { refresh(); search(true); readKept(); } } })), find, said, results, names, keptPart);
    app.shell.add(panel, 'left', { rank: 150 });
    refresh();
    readKept();
    window.addEventListener('statsforge-libraries', refresh); // the course adds one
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

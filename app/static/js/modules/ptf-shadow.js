// Shadow scoreboard for the new PTF model (templates/shadow/ptf.html).
// Standalone page: not started by app.js and not part of the hash router.
import { baseLayout, PLOT_CONFIG, mw } from '../utils/plot-theme.js';

const COLORS = {
    actual: '#1B2B3A',   // ink
    model: '#1F5F99',    // accent
    band: 'rgba(31, 95, 153, 0.14)',
    ours: '#C2702E',     // amber
    meteo: '#3E9C8F',    // teal
};

const endpoints = JSON.parse(document.getElementById('endpoints-data').textContent);
const fmtPct = (v) => (v == null ? '–' : `${v.toFixed(1)}%`);
const fmtTl = (v) => (v == null ? '–' : mw.format(v));

function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
}

function stat(label, value, className) {
    const box = document.createElement('div');
    box.append(el('dt', label), el('dd', value, className));
    return box;
}

// Every forecast on the page, in the order the tables list them
const FORECASTS = [
    { key: 'new', label: 'New model' },
    { key: 'ours', label: '"Our model"' },
    { key: 'meteo', label: 'Meteologica' },
];
const labelOf = (key) => FORECASTS.find((f) => f.key === key).label;

function renderStats(data) {
    const row = document.getElementById('shadow-stats');
    row.replaceChildren();
    const s = data.summary;
    const p = data.promotion;
    if (!p) {
        row.append(stat('Live days scored', '0'));
        return;
    }
    row.append(
        stat('Live days scored', `${p.days} / ${p.needed_days}`),
        stat('New model: lowest WMAPE', p.lowest_error ? 'Yes' : 'No'),
        stat('New model: closest on the most days', p.most_days_best ? 'Yes' : 'No'),
        stat('New model: P10-P90 band holds actual', fmtPct(s.new.coverage)),
        stat('Promotion rule', p.met ? 'Met' : 'Not yet', p.met ? 'up' : ''),
    );
}

function renderBoard(data) {
    const s = data.summary;
    const p = data.promotion;
    if (!p) {
        table('shadow-board', ['Forecast', 'WMAPE', 'MAE (TL/MWh)', 'Closest on'], [['No scored days yet', '', '', '']]);
        return;
    }
    const rows = [...FORECASTS].sort((a, b) => s[a.key].wmape - s[b.key].wmape).map((f) => [
        f.label, fmtPct(s[f.key].wmape), fmtTl(s[f.key].mae), `${p.best_days[f.key]} of ${p.days} days`,
    ]);
    table('shadow-board', ['Forecast', 'WMAPE', 'MAE (TL/MWh)', 'Closest on'], rows);
}

function renderChart(data) {
    const box = document.getElementById('shadow-chart');
    const h = data.hourly;
    if (!h.time.length) {
        const target = data.horizon === 1 ? 'the next day' : 'the day after next';
        box.replaceChildren(el('div', null, 'placeholder-note'));
        box.firstChild.append(el('p',
            `No live forecasts yet. The first one is written at about ${data.scored_written} for ${target}.`));
        return;
    }
    box.replaceChildren();
    const traces = [
        { name: 'P10', x: h.time, y: h.p10, mode: 'lines', line: { width: 0 }, showlegend: false, hoverinfo: 'skip' },
        { name: 'P10-P90', x: h.time, y: h.p90, mode: 'lines', line: { width: 0 }, fill: 'tonexty',
          fillcolor: COLORS.band, hoverinfo: 'skip' },
        { name: 'New model', x: h.time, y: h.p50, mode: 'lines', line: { color: COLORS.model, width: 2 } },
        { name: '"Our model"', x: h.time, y: h.ours, mode: 'lines', line: { color: COLORS.ours, width: 1.4 } },
        { name: 'Meteologica', x: h.time, y: h.meteo, mode: 'lines', line: { color: COLORS.meteo, width: 1.4, dash: 'dot' } },
        { name: 'Actual PTF', x: h.time, y: h.actual, mode: 'lines', line: { color: COLORS.actual, width: 2 } },
    ].map((t) => ({ type: 'scatter', hovertemplate: '%{y:,.0f} TL', ...t }));
    Plotly.react(box, traces, baseLayout({ height: 420, yaxis: { ...baseLayout().yaxis, title: 'TL/MWh', rangemode: 'tozero' } }),
        PLOT_CONFIG);
}

function table(id, head, rows, foot) {
    const t = document.getElementById(id);
    const thead = el('thead');
    const tr = el('tr');
    head.forEach((c) => tr.append(el('th', c)));
    thead.append(tr);
    const tbody = el('tbody');
    rows.forEach((cells) => {
        const r = el('tr');
        // A cell is its text, or { text, className }
        cells.forEach((c) => r.append(typeof c === 'object' && c !== null ? el('td', c.text, c.className) : el('td', c)));
        tbody.append(r);
    });
    t.replaceChildren(thead, tbody);
    if (foot) {
        const tfoot = el('tfoot');
        const r = el('tr');
        foot.forEach((c) => r.append(el('td', c)));
        tfoot.append(r);
        t.append(tfoot);
    }
}

const LATEST_COLS = ['p10', 'p50', 'p90', 'ours', 'meteo', 'actual'];

function renderLatest(data) {
    const title = document.getElementById('shadow-latest-title');
    const note = document.getElementById('shadow-latest-note');
    const f = data.latest;
    if (!f) {
        title.textContent = 'Latest forecast';
        note.textContent = 'No live forecast yet.';
        document.getElementById('shadow-latest').replaceChildren();
        return;
    }
    const day = new Date(`${f.day}T00:00:00`).toLocaleDateString('en-GB',
        { weekday: 'long', day: 'numeric', month: 'long' });
    title.textContent = `D+${data.horizon} forecast for ${day}`;
    const hh = (h) => `${String(h).padStart(2, '0')}:00`;
    const scored = data.scored_cutoff;
    const notes = [
        `Issued ${f.issued} by the ${hh(f.cutoff_hour)} run.`,
        f.cutoff_hour === scored ? 'This is the forecast that is scored.'
            : f.cutoff_hour < scored ? `The ${hh(scored)} run updates it at about ${data.scored_written}; that one is scored.`
                : `Not scored: the scored forecast is the ${hh(scored)} one.`,
        'P10 and P90: the price should fall between them in 8 hours out of 10.',
    ];
    if (f.fallback) notes.push('Meteologica\'s price forecast was missing, so the model without it was used.');
    if (f.degraded) notes.push('Some inputs were missing for this run.');
    note.textContent = notes.join(' ');
    const rows = f.rows.map((r) => [`${String(r.hour).padStart(2, '0')}:00`, ...LATEST_COLS.map((k) => fmtTl(r[k]))]);
    table('shadow-latest', ['Hour', 'P10', 'New model (P50)', 'P90', '"Our model"', 'Meteologica', 'Actual PTF'],
        rows, ['Average', ...LATEST_COLS.map((k) => fmtTl(f.mean[k]))]);
}

function renderDaily(data) {
    const rows = [...data.daily].reverse().map((d) => [
        d.day,
        ...FORECASTS.map((f) => ({ text: fmtTl(d[`mae_${f.key}`]), className: d.best === f.key ? 'is-best' : '' })),
        labelOf(d.best),
        [d.degraded ? 'degraded inputs' : '', d.fallback ? 'fallback model' : ''].filter(Boolean).join(', ') || '–',
    ]);
    table('shadow-daily', ['Day', ...FORECASTS.map((f) => f.label), 'Closest', 'Notes'],
        rows.length ? rows : [['No scored days yet', '', '', '', '', '']]);
}

function renderRuns(data) {
    const rows = data.runs.map((r) => [
        r.started_at, r.delivery_day, `${String(r.cutoff_hour).padStart(2, '0')}:00`, r.status,
        r.ours_present == null ? '–' : (r.ours_present ? 'yes' : 'no'), r.notes || '–',
    ]);
    table('shadow-runs', ['Started', 'Delivery day', 'Cut-off', 'Status', '"Our model" already stored', 'Notes'],
        rows.length ? rows : [['No runs yet', '', '', '', '', '']]);
}

// Period buttons per horizon; the first is the promotion rule's length
const PERIODS = { 1: [14, 30, 90], 2: [28, 60, 90] };
const state = { horizon: 1, days: PERIODS[1][0] };
let loadSeq = 0;

async function load() {
    const box = document.getElementById('shadow-chart');
    const seq = ++loadSeq;
    try {
        const res = await fetch(`${endpoints.data}?horizon=${state.horizon}&days=${state.days}`,
            { credentials: 'same-origin' });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (seq !== loadSeq) return;   // a newer choice is loading
        renderLatest(data);
        renderStats(data);
        renderBoard(data);
        renderChart(data);
        renderDaily(data);
        renderRuns(data);
    } catch (err) {
        if (seq !== loadSeq) return;
        console.error(err);
        box.replaceChildren(el('div', null, 'placeholder-note is-error'));
        box.firstChild.append(el('p', 'The scoreboard could not be loaded. Reload the page to try again.'));
    }
}

function press(group, btn) {
    group.querySelectorAll('button').forEach((b) => b.setAttribute('aria-pressed', String(b === btn)));
}

function setHorizon(horizon) {
    state.horizon = horizon;
    state.days = PERIODS[horizon][0];
    const group = document.getElementById('shadow-horizon');
    press(group, group.querySelector(`button[data-horizon="${horizon}"]`));
    document.querySelectorAll('.shadow-rule[data-horizon]').forEach((p) => {
        p.hidden = Number(p.dataset.horizon) !== horizon;
    });
    const periods = document.getElementById('shadow-period');
    periods.replaceChildren(...PERIODS[horizon].map((d, i) => {
        const b = el('button', `Last ${d} days`);
        b.type = 'button';
        b.dataset.days = d;
        b.setAttribute('aria-pressed', String(i === 0));
        return b;
    }));
    // #d2 links straight to the D+2 board
    history.replaceState(null, '', horizon === 2 ? '#d2' : window.location.pathname + window.location.search);
    load();
}

document.getElementById('shadow-horizon').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-horizon]');
    if (btn && Number(btn.dataset.horizon) !== state.horizon) setHorizon(Number(btn.dataset.horizon));
});

document.getElementById('shadow-period').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-days]');
    if (!btn) return;
    press(btn.parentElement, btn);
    state.days = Number(btn.dataset.days);
    load();
});

setHorizon(window.location.hash === '#d2' ? 2 : 1);

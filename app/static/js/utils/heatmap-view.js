// Draws an hour-by-row heatmap (the five DPP heatmap tabs, SFC Price). On a desktop it is the
// module's own Plotly heatmap, as before. On a phone the same trace and layout become a table
// that fits a narrow screen: one row per plant, source or day with its name pinned on the left,
// one column per hour under a pinned header, each cell coloured the way Plotly would colour it
// and holding the same text.
//
// It reads what the modules already build:
//   trace.z[hour][row], trace.colorscale ('RdBu', 'Reds' or [[stop, colour], ...]), zmin/zmax/zmid;
//   layout.xaxis/yaxis ticktext for the labels (else trace.x / trace.y);
//   layout.annotations for each cell's text and text colour, placed by index or by axis value;
//   layout.shapes: a filled shape on one cell recolours it (NET), a column frame marks a total;
//   layout.title.text as the caption.
import { isPhone } from './phone.js';

// Plotly 2.29's built-in scales used by the heatmap modules
const NAMED_SCALES = {
    RdBu: [[0, 'rgb(5,10,172)'], [0.35, 'rgb(106,137,247)'], [0.5, 'rgb(190,190,190)'],
        [0.6, 'rgb(220,170,132)'], [0.7, 'rgb(230,145,90)'], [1, 'rgb(178,10,28)']],
    Reds: [[0, 'rgb(220,220,220)'], [0.2, 'rgb(245,195,157)'], [0.4, 'rgb(245,160,105)'], [1, 'rgb(178,10,28)']],
};

const rgbCache = new Map();

function toRgb(colour) {
    if (!rgbCache.has(colour)) {
        // Let the browser resolve names and hex: it reports every colour as rgb()/rgba()
        const probe = document.createElement('span');
        probe.style.color = colour;
        document.body.appendChild(probe);
        const parsed = getComputedStyle(probe).color.match(/[\d.]+/g).slice(0, 3).map(Number);
        probe.remove();
        rgbCache.set(colour, parsed);
    }
    return rgbCache.get(colour);
}

function colourAt(scale, t) {
    const stops = (NAMED_SCALES[scale] || scale).map(([at, c]) => [at, toRgb(c)]);
    const x = Math.min(1, Math.max(0, t));
    let i = 1;
    while (i < stops.length - 1 && stops[i][0] < x) i += 1;
    const [a0, c0] = stops[i - 1];
    const [a1, c1] = stops[i];
    const f = a1 === a0 ? 0 : (x - a0) / (a1 - a0);
    const mix = c0.map((v, k) => Math.round(v + (c1[k] - v) * f));
    return `rgb(${mix.join(',')})`;
}

// Plotly's colour domain: zmin/zmax when both are given, else the data range,
// widened to be symmetric around zmid when there is one
function colourDomain(trace) {
    if (Number.isFinite(trace.zmin) && Number.isFinite(trace.zmax)) return [trace.zmin, trace.zmax];
    const values = trace.z.flat().filter(Number.isFinite);
    let lo = values.length ? Math.min(...values) : 0;
    let hi = values.length ? Math.max(...values) : 1;
    if (Number.isFinite(trace.zmid)) {
        const half = Math.max(hi - trace.zmid, trace.zmid - lo);
        lo = trace.zmid - half;
        hi = trace.zmid + half;
    }
    // as Plotly does: one value everywhere (an all-zero difference) sits mid-scale
    if (lo === hi) return [lo - 0.5, hi + 0.5];
    return [lo, hi];
}

function labels(axis, fallback, count) {
    const text = axis?.ticktext;
    if (Array.isArray(text) && text.length === count) return text.map(String);
    return Array.from({ length: count }, (_, i) => String(fallback?.[i] ?? i));
}

// "05:00" -> "05", so 24 hour columns stay narrow
function hourLabel(text) {
    const m = /^(\d{1,2}):\d{2}/.exec(text);
    return m ? m[1].padStart(2, '0') : text;
}

function escapeHtml(text) {
    return String(text).replace(/[&<>"']/g, (c) => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
}

// A plant label "ACWA (927 MW)" puts the capacity on its own muted line, so the name
// column stays narrow and every plant row has the same height
function rowHeader(label) {
    const parts = /^(.*\S)\s*\((\d[\d.,]*\s*MW)\)$/.exec(String(label));
    if (!parts) return escapeHtml(label);
    return `${escapeHtml(parts[1])}<span class="heatmap-cap">${escapeHtml(parts[2])}</span>`;
}

function buildTable(trace, layout) {
    const z = trace.z;
    const hourCount = z.length;
    const rowCount = z[0]?.length || 0;
    const rowLabels = labels(layout.xaxis, trace.x, rowCount);
    const hours = labels(layout.yaxis, trace.y, hourCount).map(hourLabel);
    const [lo, hi] = colourDomain(trace);
    const span = hi - lo;
    const blank = layout.plot_bgcolor || 'transparent';

    // an annotation sits at a cell index (x: j) or at the axis value itself (x: '2026-12-01')
    const at = (v, values) => (typeof v === 'number' ? v : (values || []).indexOf(v));
    const notes = new Map();
    (layout.annotations || []).forEach((a) => notes.set(`${at(a.y, trace.y)},${at(a.x, trace.x)}`, a));

    const cellFill = new Map();
    const totalColumns = new Set();
    (layout.shapes || []).forEach((s) => {
        const col = Math.round((s.x0 + s.x1) / 2);
        if (s.yref === 'y' && s.fillcolor) cellFill.set(`${Math.round((s.y0 + s.y1) / 2)},${col}`, s.fillcolor);
        else if (s.yref === 'paper') totalColumns.add(col);
    });

    const head = hours.map((h) => `<th scope="col">${escapeHtml(h)}</th>`).join('');
    const rows = rowLabels.map((rowLabel, j) => {
        const cells = hours.map((_, i) => {
            const value = z[i]?.[j];
            const note = notes.get(`${i},${j}`);
            const hasValue = Number.isFinite(value);
            const fill = cellFill.get(`${i},${j}`)
                || (hasValue ? colourAt(trace.colorscale, (value - lo) / span) : blank);
            const text = note ? note.text : (hasValue ? Math.round(value) : '');
            const ink = note?.font?.color || 'inherit';
            return `<td style="background:${fill};color:${ink}">${escapeHtml(text ?? '')}</td>`;
        }).join('');
        const total = totalColumns.has(j) ? ' class="heatmap-total"' : '';
        return `<tr${total}><th scope="row">${rowHeader(rowLabel)}</th>${cells}</tr>`;
    }).join('');

    const title = layout.title?.text || (typeof layout.title === 'string' ? layout.title : '');
    // The title sits outside the scrolling box so it stays in view
    return `
        ${title ? `<p class="heatmap-table-title">${escapeHtml(title)}</p>` : ''}
        <div class="heatmap-table" role="region" tabindex="0" aria-label="${escapeHtml(title || 'Heatmap')}">
            <table>
                <thead><tr><th scope="col" class="corner">Hour</th>${head}</tr></thead>
                <tbody>${rows}</tbody>
            </table>
        </div>`;
}

export function drawHeatmap(element, trace, layout, config) {
    if (!element) return Promise.resolve(null);
    if (!isPhone()) {
        // a table left from a phone-sized window is not Plotly's to clear
        if (element.querySelector(':scope > .heatmap-table')) element.replaceChildren();
        return Plotly.newPlot(element, [trace], layout, config);
    }
    if (element.classList.contains('js-plotly-plot')) Plotly.purge(element);
    element.innerHTML = buildTable(trace, layout);
    return Promise.resolve(element);
}

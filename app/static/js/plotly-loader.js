// Loads Plotly (3.5 MB) without holding up the dashboard. Until it has loaded,
// window.Plotly is a stand-in whose methods wait for it and then call the real
// one, in call order, returning the real call's promise. Plotly's own script
// replaces the stand-in once it runs, so later calls go straight to it.
// Code that needs the chart element afterwards (gd.on, gd._fullLayout) must
// wait for the promise newPlot/react returns, as it already has to for Plotly.
//
// On phones it also adapts every chart (see forPhone), so the modules need no phone code.
(function () {
    const SRC = 'https://cdn.plot.ly/plotly-2.29.1.min.js';

    // The phone layout's breakpoint, as in utils/phone.js (this file is not a module)
    const phoneScreen = window.matchMedia('(max-width: 768px)');
    const PHONE_MAX_HEIGHT = 360;

    // A phone chart fits the screen and never traps the page: no toolbar, no zoom or pan
    // (a drag scrolls the page, a tap shows the values), no fixed width, small margins with
    // room made for the axis labels, at most 5 x labels, the legend in a row under the chart,
    // and line charts no taller than PHONE_MAX_HEIGHT. Heatmaps keep their height: their rows need it.
    // A chart that asks for scroll zoom (the hydro map, which drills down by zooming) is
    // explored by panning and zooming, so it keeps all of that and its toolbar's zoom
    // buttons, and is only fitted to the screen width.
    function forPhone(data, layout, config) {
        const out = { ...layout, autosize: true };
        delete out.width;
        if (config && config.scrollZoom) return [data, out, config];
        out.dragmode = false;
        for (const key of ['xaxis', 'yaxis', ...Object.keys(out).filter((k) => /^[xy]axis\d+$/.test(k))]) {
            const axis = out[key] || {};
            // a range slider is the one way to move along a long series on a phone
            out[key] = { ...axis, automargin: true, fixedrange: !axis.rangeslider };
            // few enough x labels to sit level instead of turning on their side
            if (key.startsWith('x') && axis.nticks === undefined) out[key].nticks = 5;
        }
        const heatmap = data.some((trace) => trace && trace.type === 'heatmap');
        if (!heatmap && (out.height || 450) > PHONE_MAX_HEIGHT) out.height = PHONE_MAX_HEIGHT;
        const m = out.margin || {};
        out.margin = { ...m, l: Math.min(m.l ?? 80, 40), r: Math.min(m.r ?? 80, 12), b: Math.min(m.b ?? 80, 40),
            t: out.title ? Math.min(Math.max(m.t ?? 100, 36), 56) : Math.min(m.t ?? 100, 24) };
        if (out.title) {
            const title = typeof out.title === 'string' ? { text: out.title } : out.title;
            out.title = { ...title, font: { ...title.font, size: 14 } };
        }
        out.legend = { ...out.legend, orientation: 'h', x: 0, xanchor: 'left', y: 0, yanchor: 'bottom', yref: 'container' };
        return [data, out, { ...(config || {}), displayModeBar: false, scrollZoom: false, responsive: true }];
    }

    function adaptForPhones(plotly) {
        for (const name of ['newPlot', 'react']) {
            const original = plotly[name];
            plotly[name] = function (gd, data, layout, config) {
                // the one-figure-object form (newPlot(gd, { data, layout })) is not used here
                if (!phoneScreen.matches || !Array.isArray(data)) return original.apply(this, arguments);
                return original.call(this, gd, ...forPhone(data, layout, config));
            };
        }
    }

    const failed = () => {
        const box = document.getElementById('alert_messages');
        if (box) box.innerHTML = '<div class="alert alert-danger" role="alert">'
            + 'The chart library could not be loaded. Reload the page to try again.</div>';
        return new Error('Plotly failed to load');
    };

    const ready = new Promise((resolve, reject) => {
        const script = document.createElement('script');
        script.src = SRC;
        script.async = true;
        // the stand-in still in place means the script ran without defining Plotly
        script.onload = () => {
            if (window.Plotly === standIn) return reject(failed());
            adaptForPhones(window.Plotly);
            resolve();
        };
        script.onerror = () => reject(failed());
        document.head.appendChild(script);
    });

    const whenLoaded = (name) => (...args) => ready.then(() => window.Plotly[name](...args));

    const standIn = {
        newPlot: whenLoaded('newPlot'),
        react: whenLoaded('react'),
        relayout: whenLoaded('relayout'),
        restyle: whenLoaded('restyle'),
        purge: whenLoaded('purge'),
        downloadImage: whenLoaded('downloadImage'),
        Plots: { resize: (...args) => ready.then(() => window.Plotly.Plots.resize(...args)) },
    };
    window.Plotly = standIn;
})();

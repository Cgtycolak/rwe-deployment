// The phone layout applies at this width and below (mobile.css uses the same breakpoint,
// and plotly-loader.js repeats it because it is not a module).
export const PHONE_QUERY = '(max-width: 768px)';

export function isPhone() {
    return window.matchMedia(PHONE_QUERY).matches;
}

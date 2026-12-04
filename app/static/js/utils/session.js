// Keeps an open dashboard honest about its sign-in and its data.
// - A data request answered 401 (login_required: the session ended) sends the page to the
//   login, carrying the tab in the hash so signing in comes back to it (static/js/login.js).
//   An embedded report (Gas & GM iframes) that lands on the login page does the same.
// - On a phone, a page left in the background for over 30 minutes reloads when it is shown
//   again. A home-screen app has no reload button, and reopening it often resumes the old
//   page with old data. The reload also runs the sign-in check.
import { isPhone } from './phone.js';

const STALE_AFTER_MS = 30 * 60 * 1000;
let leaving = false;

function toLogin() {
    if (leaving) return;
    leaving = true;
    window.location.assign(`/login${window.location.hash}`);
}

function isSameOrigin(input) {
    const url = input instanceof Request ? input.url : String(input);
    return new URL(url, window.location.href).origin === window.location.origin;
}

export function watchSession() {
    // Modules call fetch() directly, so the check sits on fetch itself
    const nativeFetch = window.fetch.bind(window);
    window.fetch = async (input, init) => {
        const response = await nativeFetch(input, init);
        if (response.status === 401 && isSameOrigin(input)) toLogin();
        return response;
    };
    // jQuery requests (helpers.postData and older modules) are all same-origin
    $(document).ajaxError((_event, xhr) => {
        if (xhr.status === 401) toLogin();
    });
    // iframe loads are page loads, so an ended session shows the login inside the frame.
    // 'load' does not bubble; listening in the capture phase sees every iframe's.
    document.addEventListener('load', (e) => {
        if (e.target.tagName !== 'IFRAME') return;
        try {
            if (e.target.contentWindow.location.pathname === '/login') toLogin();
        } catch {
            // a cross-origin frame: not ours to check
        }
    }, true);

    let hiddenAt = null;
    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'hidden') {
            hiddenAt = Date.now();
            return;
        }
        if (hiddenAt !== null && isPhone() && Date.now() - hiddenAt > STALE_AFTER_MS) {
            window.location.reload();
        }
        hiddenAt = null;
    });
}

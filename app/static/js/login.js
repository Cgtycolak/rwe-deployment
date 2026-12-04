// Carries the dashboard tab (the #hash, set by utils/session.js when a session ends) through
// signing in. The server opens that tab after a successful sign-in (routes/pages.py accepts
// only real tab ids), and the form action keeps the hash so a failed attempt does not lose it.
(function () {
    const form = document.querySelector('.login-form form');
    if (!form || !window.location.hash) return;
    form.elements.next.value = decodeURIComponent(window.location.hash.slice(1));
    form.action = form.action.split('#')[0] + window.location.hash;
})();

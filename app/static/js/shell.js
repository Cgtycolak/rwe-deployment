// Page chrome that is not tied to a tab: the sidebar, the phone top bar and the searchable
// option lists.
import { PHONE_QUERY } from './utils/phone.js';

// Wide screens: the sidebar's own button collapses it to icons.
// Phones (mobile.css): the sidebar is a drawer, opened from the top bar's menu button and
// closed by its own button, the backdrop, Escape, or picking a tab.
export function setupSidebar() {
    const sidebar = document.querySelector('.sidebar');
    const main = document.querySelector('.main-content');
    const toggle = document.querySelector('.toggle-sidebar');
    const menuButton = document.querySelector('[data-menu-open]');
    const backdrop = document.querySelector('[data-menu-close]');
    if (!sidebar || !toggle) return;
    const phone = window.matchMedia(PHONE_QUERY);
    const drawerOpen = () => phone.matches && sidebar.classList.contains('expanded');

    const sync = () => {
        const open = phone.matches ? drawerOpen() : !sidebar.classList.contains('collapsed');
        toggle.setAttribute('aria-expanded', String(open));
        menuButton?.setAttribute('aria-expanded', String(drawerOpen()));
        document.body.classList.toggle('nav-open', drawerOpen());
        if (backdrop) backdrop.hidden = !drawerOpen();
    };

    const setDrawer = (open) => {
        sidebar.classList.toggle('expanded', open);
        sync();
        if (open) (sidebar.querySelector('.nav-link.active') || sidebar.querySelector('.nav-link'))?.focus();
        else menuButton?.focus();
    };

    toggle.addEventListener('click', () => {
        if (phone.matches) {
            setDrawer(false);
        } else {
            const collapsed = sidebar.classList.toggle('collapsed');
            main?.classList.toggle('expanded', collapsed);
            sync();
        }
    });
    menuButton?.addEventListener('click', () => setDrawer(true));
    backdrop?.addEventListener('click', () => setDrawer(false));
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && drawerOpen()) setDrawer(false);
    });

    // Picking a tab closes the drawer
    sidebar.addEventListener('click', (e) => {
        if (drawerOpen() && e.target.closest('a[data-section]')) {
            sidebar.classList.remove('expanded');
            sync();
        }
    });

    // The drawer starts closed and always shows labels, whatever the wide layout was doing
    phone.addEventListener('change', () => {
        sidebar.classList.remove('expanded');
        if (phone.matches) {
            sidebar.classList.remove('collapsed');
            main?.classList.remove('expanded');
        }
        sync();
    });
    sync();
}

// Phone top bar: the open tab's name, and a refresh button. A home-screen app has no reload
// button of its own; reloading keeps the #tab, and each tab loads its data again.
export function setupTopbar() {
    const title = document.getElementById('topbar_title');
    document.addEventListener('section:activated', (e) => {
        const label = document.querySelector(`.sidebar .nav-link[data-section="${e.detail.section}"] span`);
        if (title && label) title.textContent = label.textContent;
    });
    document.querySelector('[data-refresh]')?.addEventListener('click', () => window.location.reload());
}

// <input data-filter-select="id"> filters the options of <select id="id">;
// <input type="checkbox" data-select-all="id"> selects or clears all of them.
export function setupSelectFilters() {
    document.addEventListener('input', (e) => {
        const id = e.target.dataset?.filterSelect;
        if (!id) return;
        const select = document.getElementById(id);
        const query = e.target.value.toLowerCase();
        Array.from(select?.options || []).forEach((option) => {
            const haystack = [option.text, option.value, option.title || ''].join(' ').toLowerCase();
            option.style.display = haystack.includes(query) ? '' : 'none';
        });
    });

    document.addEventListener('change', (e) => {
        const id = e.target.dataset?.selectAll;
        if (!id) return;
        const select = document.getElementById(id);
        Array.from(select?.options || []).forEach((option) => { option.selected = e.target.checked; });
    });
}

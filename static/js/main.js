const mobileMenu = document.getElementById('mobileMenu');
const mainNav = document.getElementById('mainNav');

if (mobileMenu && mainNav) {
    mobileMenu.addEventListener('click', () => {
        const open = mainNav.classList.toggle('open');
        mobileMenu.setAttribute('aria-expanded', String(open));
        mobileMenu.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
    });
    mainNav.querySelectorAll('a').forEach(link => {
        link.addEventListener('click', () => {
            mainNav.classList.remove('open');
            mobileMenu.setAttribute('aria-expanded', 'false');
        });
    });
}

document.querySelectorAll('.flash').forEach(flash => {
    window.setTimeout(() => {
        flash.classList.add('fade-out');
        window.setTimeout(() => flash.remove(), 300);
    }, 4200);
});

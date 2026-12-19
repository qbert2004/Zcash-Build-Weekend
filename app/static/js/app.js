/* ZecPay AI — minimal client-side interactivity */
document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('[data-auto-refresh]').forEach(el => {
        const interval = parseInt(el.dataset.autoRefresh, 10) || 15000;
        setInterval(() => { location.reload(); }, interval);
    });
});

// The header's megaphone: a badge with the entries newer than the visitor's last visit to /new,
// which this browser alone remembers. On a first visit it counts the last data-days days.
(() => {
  const link = document.querySelector(".news-link");
  if (!link || !link.dataset.news) return;
  const dates = link.dataset.news.split(" "), key = "govbot-news-seen";
  try {
    if (link.hasAttribute("aria-current")) return localStorage.setItem(key, dates[0]);
    const seen = localStorage.getItem(key);
    const since = new Date(Date.now() - link.dataset.days * 864e5).toISOString().slice(0, 10);
    const n = dates.filter((d) => (seen ? d > seen : d >= since)).length;
    if (!n) return;
    link.querySelector(".news-badge").textContent = n;
    link.querySelector(".news-badge").hidden = false;
    link.setAttribute("aria-label", n === 1 ? link.dataset.one : link.dataset.many.replace("{n}", n));
  } catch {} // no localStorage: the icon shows without a badge
})();

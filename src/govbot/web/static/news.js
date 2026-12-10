// The header's megaphone: a badge with the entries added since the visitor's last visit to /new.
// This browser alone remembers how many entries there were then; entries are only ever added.
// On a first visit it counts the entries of the last data-days days.
(() => {
  const link = document.querySelector(".news-link");
  if (!link || !link.dataset.news) return;
  const dates = link.dataset.news.split(" "), key = "govbot-news-count";
  try {
    if (link.hasAttribute("aria-current")) return localStorage.setItem(key, dates.length);
    const stored = localStorage.getItem(key);
    const since = new Date(Date.now() - link.dataset.days * 864e5).toISOString().slice(0, 10);
    const n = /^\d+$/.test(stored ?? "")
      ? dates.length - Number(stored)
      : dates.filter((d) => d >= since).length;
    if (n < 1) return;
    link.querySelector(".news-badge").textContent = n;
    link.querySelector(".news-badge").hidden = false;
    link.setAttribute("aria-label", n === 1 ? link.dataset.one : link.dataset.many.replace("{n}", n));
  } catch {} // no localStorage: the icon shows without a badge
})();

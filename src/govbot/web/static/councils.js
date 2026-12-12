// The councils page filters while you type, by the rule of Bodies.matches (countries/nl/council.py):
// the query without a kind word in front, within the full name, ignoring case and accents.
// A city shows with a matching stadsdeel; a block without a match hides. Without JS, ?q= works.
const PREFIX = /^(gemeente|provincie|waterschap|wetterskip|hoogheemraadschap)( van)? /;
const plain = (text) =>
  text.normalize("NFKD").replace(/[^\x00-\x7f]/g, "").toLowerCase()
    .replace(/[-_']/g, " ").split(/\s+/).filter(Boolean).join(" ");
const matches = (query, name) => plain(name).includes(plain(query).replace(PREFIX, ""));

if (typeof document === "undefined") module.exports = matches; // for the tests, under node
else (() => {
  const input = document.querySelector("#q"), status = document.querySelector("#councils-status");
  if (!input || !status) return;
  // shortcut: filters only the bodies the page holds, so after a ?q= search a wider query needs the button
  const filter = () => {
    const query = input.value.trim();
    let found = 0;
    for (const section of document.querySelectorAll("section[aria-labelledby]")) {
      const list = section.querySelector(".councils");
      let shown = 0;
      for (const city of list ? list.children : []) {
        const districts = [...city.querySelectorAll("li")];
        const own = matches(query, city.dataset.name);
        let hit = own ? 1 : 0;
        for (const d of districts) {
          const m = matches(query, d.dataset.name);
          d.hidden = !own && !m;
          hit += m && !own ? 1 : 0;
        }
        city.hidden = !hit;
        shown += hit;
      }
      // an empty query shows the page as served, with its "no match" lines
      section.hidden = !shown && !!query;
      found += shown;
    }
    status.textContent = query ? status.dataset.found.replace("{n}", found) : "";
  };
  input.addEventListener("input", filter);
  if (input.value.trim()) filter();
})();

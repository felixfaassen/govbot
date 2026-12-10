// Streams the answer into the chat. Without this script the form posts and the page reloads.
(() => {
  const form = document.querySelector("form[data-chat]");
  // The home page hands its question to the chat page, which streams it
  for (const home of document.querySelectorAll("form[data-home]")) {
    home.addEventListener("submit", (event) => {
      const q = event.submitter && event.submitter.name === "try" ? event.submitter.value : home.elements.q.value.trim();
      if (!q) return;
      event.preventDefault();
      sessionStorage.setItem("govbot-ask", q);
      location.href = home.action;
    });
  }
  // A footnote marker whose source sits in a closed disclosure (a fact card) opens it first,
  // so the link lands on the source. Without this script the visitor opens it by hand.
  document.addEventListener("click", (event) => {
    const link = event.target.closest('a[href^="#s"]');
    const target = link && document.getElementById(link.hash.slice(1));
    const details = target && target.closest("details");
    if (details) details.open = true;
  });
  if (!form) return;

  const main = document.querySelector("main");
  const input = form.querySelector("#question");
  let busy = false;
  const announce = document.getElementById("announce");

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text) node.textContent = text;
    return node;
  }

  function pendingTurn(q) {
    const id = "q-pending-" + Date.now();
    const article = el("article", "turn");
    article.setAttribute("aria-labelledby", id);
    const h2 = el("h2", "visually-hidden", form.dataset.question + ": " + q);
    h2.id = id;
    const you = el("div", "msg from-you");
    const youAvatar = el("span", "avatar you");
    youAvatar.setAttribute("aria-hidden", "true");
    const bubble = el("div", "question");
    bubble.append(el("p", "who", form.dataset.you), el("p", "", q));
    you.append(youAvatar, bubble);
    const bot = el("div", "msg from-govbot");
    const botAvatar = el("span", "avatar govbot busy");
    botAvatar.setAttribute("aria-hidden", "true");
    botAvatar.append(document.getElementById("avatar-busy").content.cloneNode(true));
    const answer = el("div", "answer");
    const status = el("p", "meta", form.dataset.busy);
    const steps = el("ol");
    steps.setAttribute("role", "list");
    const stepsBox = el("div", "trail");
    stepsBox.append(steps);
    const text = el("div");
    answer.append(el("p", "who", "Govbot"), status, stepsBox, text);
    bot.append(botAvatar, answer);
    article.append(h2, you, bot);
    main.append(article);
    return { article, status, steps, text, avatar: botAvatar };
  }

  async function ask(q) {
    const view = pendingTurn(q);
    busy = true;
    input.value = "";
    announce.textContent = form.dataset.busy;
    view.article.scrollIntoView({ block: "end" });
    try {
      const response = await fetch(form.action, {
        method: "POST",
        headers: { Accept: "text/event-stream" },
        body: new URLSearchParams({ q, history: form.elements.history.value }),
      });
      if (!response.ok || !response.body) throw new Error(String(response.status));
      const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
      let buffer = "";
      let finished = false;
      while (!finished) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += value;
        let cut;
        while ((cut = buffer.indexOf("\n\n")) >= 0) {
          const block = buffer.slice(0, cut);
          buffer = buffer.slice(cut + 2);
          const kind = (block.match(/^event: (.*)$/m) || [])[1];
          const data = JSON.parse((block.match(/^data: (.*)$/m) || [])[1] || "{}");
          if (kind === "step") {
            // one line per tool call, appended; the live region says each new step once
            const li = el("li", "", data.label);
            li.dataset.id = data.id;
            view.steps.append(li);
            announce.textContent = data.label;
          } else if (kind === "step_done") {
            const li = view.steps.querySelector(`li[data-id="${Number(data.id)}"]`);
            if (li) {
              li.classList.add("done");
              if (data.outcome) li.append(" ", el("span", "meta", "· " + data.outcome));
            }
          } else if (kind === "text") {
            // the server's escaped HTML of the blocks that are complete so far
            view.text.innerHTML = data.html;
          } else if (kind === "html") {
            const holder = document.createElement("div");
            holder.innerHTML = data.html;
            view.article.replaceWith(holder.firstElementChild);
            form.elements.history.value = data.history;
            announce.textContent = "Govbot: " + data.plain;
            finished = true;
          }
        }
      }
      if (!finished) throw new Error("stream ended");
    } catch (error) {
      // back to the still design avatar: Govbot is no longer working
      view.avatar.classList.remove("busy");
      view.avatar.replaceChildren();
      view.status.textContent = form.dataset.error;
      view.text.textContent = "";
      announce.textContent = form.dataset.error;
    } finally {
      busy = false;
    }
  }

  form.addEventListener("submit", (event) => {
    const q = input.value.trim();
    if (!q || busy) {
      event.preventDefault();
      return;
    }
    event.preventDefault();
    ask(q);
  });

  const handed = sessionStorage.getItem("govbot-ask");
  if (handed) {
    sessionStorage.removeItem("govbot-ask");
    ask(handed);
  }
})();

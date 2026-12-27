(() => {
  const root = document.documentElement;

  // Install tabs: html[data-os] drives the visuals from first paint; this keeps ARIA in step.
  const tabs = [...document.querySelectorAll('[role="tab"]')];
  const select = (os, focus) => {
    root.dataset.os = os;
    for (const tab of tabs) {
      const on = tab.dataset.os === os;
      tab.setAttribute("aria-selected", String(on));
      tab.tabIndex = on ? 0 : -1;
      if (on && focus) tab.focus();
    }
  };
  for (const tab of tabs) {
    const panel = document.getElementById(tab.getAttribute("aria-controls"));
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tab.id);
    tab.addEventListener("click", () => select(tab.dataset.os));
    tab.addEventListener("keydown", (e) => {
      const i = tabs.indexOf(tab);
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select(tabs[(next + tabs.length) % tabs.length].dataset.os, true);
    });
  }
  select(root.dataset.os === "win" ? "win" : "unix");

  // The count in the HTML is the fallback when GitHub is unreachable or rate limited.
  fetch("https://api.github.com/repos/aiedwardyi/claude-usage-monitor")
    .then((r) => (r.ok ? r.json() : Promise.reject(r.status)))
    .then((repo) => { document.getElementById("stars").textContent = repo.stargazers_count.toLocaleString("en-US"); })
    .catch(() => {});

  const copy = document.querySelector(".copy");
  const status = document.getElementById("copy-status");
  let reset;
  const announce = (label, message) => {
    copy.textContent = label;
    status.textContent = "";
    requestAnimationFrame(() => { status.textContent = message; });
    clearTimeout(reset);
    reset = setTimeout(() => { copy.textContent = "Copy"; status.textContent = ""; }, 2000);
  };
  copy.addEventListener("click", async () => {
    const code = document.querySelector("#panel-" + root.dataset.os + " code");
    try {
      await navigator.clipboard.writeText(code.textContent);
      announce("Copied", "Copied");
    } catch {
      getSelection().selectAllChildren(code);
      announce("Copy", "Copy failed. The command is selected, so press Ctrl+C or Cmd+C.");
    }
  });

  // Showcase: cycle the states until the visitor picks one; hold still on hover, focus or reduced motion.
  const showcase = document.querySelector(".showcase");
  const buttons = [...showcase.querySelectorAll(".states button")];
  const states = buttons.map((b) => b.dataset.state);
  const reduce = matchMedia("(prefers-reduced-motion: reduce)");
  let current = 0, timer = null, pinned = false, held = false;
  const show = (i) => {
    current = i;
    for (const out of showcase.querySelectorAll(".term-out")) {
      out.classList.toggle("is-active", out.dataset.state === states[i]);
    }
    buttons.forEach((b, j) => b.setAttribute("aria-pressed", String(j === i)));
  };
  const stop = () => { clearInterval(timer); timer = null; };
  const start = () => {
    if (timer || pinned || held || reduce.matches || document.hidden) return;
    timer = setInterval(() => show((current + 1) % states.length), 3500);
  };
  buttons.forEach((b, i) => b.addEventListener("click", () => { pinned = true; stop(); show(i); }));
  showcase.addEventListener("pointerenter", () => { held = true; stop(); });
  showcase.addEventListener("pointerleave", () => { held = false; start(); });
  showcase.addEventListener("focusin", () => { held = true; stop(); });
  showcase.addEventListener("focusout", (e) => {
    if (showcase.contains(e.relatedTarget)) return;
    held = false;
    start();
  });
  document.addEventListener("visibilitychange", () => (document.hidden ? stop() : start()));
  reduce.addEventListener("change", () => { if (reduce.matches) { stop(); show(0); } else start(); });
  start();
})();

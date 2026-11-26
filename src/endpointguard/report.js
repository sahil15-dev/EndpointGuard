(() => {
  const root = document.documentElement;
  const theme = document.querySelector("#theme");
  try {
    const saved = localStorage.getItem("endpointguard-report-theme");
    if (saved === "light" || saved === "dark") root.dataset.theme = saved;
  } catch { /* Local file storage can be unavailable. */ }
  theme.hidden = false;
  theme.addEventListener("click", () => {
    const current = root.dataset.theme ??
      (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");
    root.dataset.theme = current === "dark" ? "light" : "dark";
    try { localStorage.setItem("endpointguard-report-theme", root.dataset.theme); } catch {}
  });

  const controls = document.querySelector("#controls");
  if (!controls) return;
  const list = document.querySelector("#endpoint-list");
  const query = document.querySelector("#query");
  const filter = document.querySelector("#filter");
  const sort = document.querySelector("#sort");
  const empty = document.querySelector("#empty-filter");
  const count = document.querySelector("#count");
  const panels = Array.from(list.children);
  const name = panel => panel.querySelector(".endpoint-name").textContent.trim();
  const number = (panel, key) => Number(panel.dataset[key]);
  const collator = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });
  const match = panel => {
    const value = filter.value;
    return name(panel).toLocaleLowerCase().includes(query.value.trim().toLocaleLowerCase()) &&
      (value === "all" || value === panel.dataset.outcome ||
       (value === "warnings" && number(panel, "warnings") > 0) ||
       (value === "drift" && number(panel, "drift") > 0));
  };
  const updateVisibility = () => {
    let visible = 0;
    for (const panel of panels) {
      panel.hidden = !match(panel);
      if (!panel.hidden) visible++;
    }
    count.textContent = `Showing ${visible} of ${panels.length} endpoints`;
    empty.hidden = visible !== 0;
  };
  const updateOrder = () => {
    const byName = (a, b) => collator.compare(name(a), name(b));
    const byOutcome = (a, b) =>
      Number(b.dataset.outcome === "failed") - Number(a.dataset.outcome === "failed");
    const comparators = {
      name: byName,
      latency: (a, b) => number(b, "latency") - number(a, "latency") || byName(a, b),
      severity: (a, b) =>
        byOutcome(a, b) || number(b, "severity") - number(a, "severity") || byName(a, b),
    };
    for (const panel of [...panels].sort(comparators[sort.value])) list.append(panel);
  };
  for (const panel of panels) panel.open = panel.dataset.outcome === "failed";
  controls.hidden = false;
  query.addEventListener("input", updateVisibility);
  filter.addEventListener("change", updateVisibility);
  sort.addEventListener("change", updateOrder);
  for (const action of ["expand", "collapse"]) {
    document.querySelector(`#${action}`).addEventListener("click", () => {
      for (const panel of panels) if (!panel.hidden) panel.open = action === "expand";
    });
  }
  updateOrder();
  updateVisibility();
  let previouslyOpen = new Set();
  addEventListener("beforeprint", () => {
    const details = [...document.querySelectorAll("details")];
    previouslyOpen = new Set(details.filter(panel => panel.open));
    for (const panel of details) panel.open = true;
  });
  addEventListener("afterprint", () => {
    for (const panel of document.querySelectorAll("details")) panel.open = previouslyOpen.has(panel);
  });
})();

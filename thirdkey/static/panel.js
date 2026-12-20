const live = document.getElementById("live");
let shown = null;
let pressing = false;
addEventListener("pointerdown", () => { pressing = true; });
addEventListener("pointerup", () => { setTimeout(() => { pressing = false; }, 300); });
addEventListener("pointercancel", () => { pressing = false; });

// Redraw only on a real change, so a button never moves under the pointer.
async function refresh() {
  if (!document.hidden) {
    try {
      const r = await fetch(live.dataset.src, { headers: { "X-Part": "1" } });
      if (r.status === 401) return location.assign("/login");
      if (r.ok) {
        const html = await r.text();
        if (!pressing && html !== shown) {
          const open = [...live.querySelectorAll("details")].map((d) => d.open);
          if (shown !== null) live.innerHTML = html;
          live.querySelectorAll("details").forEach((d, i) => { if (open[i]) d.open = true; });
          shown = html;
          const steps = live.querySelector(".steps");
          if (steps) steps.scrollTop = steps.scrollHeight;
        }
      }
    } catch {}
  }
  setTimeout(refresh, live.querySelector("[data-busy]") ? 700 : 2500);
}
if (live) refresh();

// Public page: which two keys open the vault.
const vault = document.querySelector("[data-vault]");
if (vault) {
  const answers = {
    "": "Closed.",
    d: "Closed. One key spends nothing.",
    a: "Closed. One key spends nothing, even in a thief’s hands.",
    t: "Closed. ThirdKey cannot spend alone.",
    da: "Opens for any payment. ThirdKey cannot stop the two people.",
    dt: "Opens for payments that pass every rule.",
    at: "Opens for payments that pass every rule. The director does not have to wait by the phone.",
  };
  const keys = [...vault.querySelectorAll("[data-key]")];
  let order = ["a", "t"];
  for (const key of keys) {
    key.addEventListener("click", () => {
      const id = key.dataset.key;
      order = order.includes(id) ? order.filter((k) => k !== id) : [...order, id].slice(-2);
      for (const k of keys) k.setAttribute("aria-pressed", order.includes(k.dataset.key));
      vault.querySelector(".answer").textContent = answers[["d", "a", "t"].filter((k) => order.includes(k)).join("")];
    });
  }
}

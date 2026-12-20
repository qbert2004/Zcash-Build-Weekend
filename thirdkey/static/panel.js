const board = document.getElementById("board");
let shown = null;
let pressing = false;
addEventListener("pointerdown", () => { pressing = true; });
addEventListener("pointerup", () => { setTimeout(() => { pressing = false; }, 300); });
addEventListener("pointercancel", () => { pressing = false; });

// Redraw only on a real change, so a button never moves under the pointer.
setInterval(async () => {
  if (document.hidden) return;
  try {
    const r = await fetch("/board");
    if (r.status === 401) return location.reload();
    if (!r.ok) return;
    const html = await r.text();
    if (pressing || board.contains(document.activeElement)) return;
    if (shown !== null && html !== shown) board.innerHTML = html;
    shown = html;
  } catch {}
}, 3000);

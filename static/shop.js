const $ = (id) => document.getElementById(id);
const panel = $("panel");
const csrf = document.querySelector("meta[name=csrf]").content;
const esc = (text) =>
  String(text ?? "").replace(/[&<>"']/g, (c) => "&#" + c.charCodeAt(0) + ";");
const money = (n) => "RM " + Number(n).toFixed(2);
const path = (id) => "/api/products/" + id;
let products = [],
  cart = {},
  category = "",
  timer,
  busy = false;

async function api(url, method = "GET", data) {
  // During a target failure the ALB can return HTML before it stops routing
  // to the failed server. Only safe reads are eligible for a bounded retry.
  const delays = method === "GET" ? [0, 250, 750, 1500] : [0];
  for (const delay of delays) {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    let res;
    try {
      res = await fetch(url, {
        method,
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: data === undefined ? undefined : JSON.stringify(data),
        signal: method === "GET" ? AbortSignal.timeout(3500) : undefined,
      });
    } catch (error) {
      if (method === "GET") continue;
      throw error;
    }
    if (method === "GET" && [502, 503, 504].includes(res.status)) continue;
    if (res.status === 204) return;
    const result = await res.json().catch(() => null);
    if (!res.ok || result === null)
      throw new Error(result?.error || "Request interrupted. Refresh to check the result.");
    return result;
  }
  throw new Error("The catalogue is temporarily unavailable. Please retry.");
}

function notify(message) {
  $("toast").textContent = message;
  clearTimeout(timer);
  timer = setTimeout(() => ($("toast").textContent = ""), 3500);
}

async function run(action) {
  if (busy) return;
  busy = true;
  $("error").textContent = "";
  try {
    await action();
  } catch (e) {
    if (panel.open) $("error").textContent = e.message;
    else notify(e.message);
  } finally {
    busy = false;
  }
}

function show(content) {
  $("body").innerHTML = content;
  $("error").textContent = "";
  if (!panel.open) panel.showModal();
  panel.scrollTop = 0;
  panel.querySelector("input")?.focus();
}

function art(p) {
  return `<div class="art">${p.image_url ? `<img alt="" src="${esc(p.image_url)}">` : "Folio"}</div>`;
}

function render() {
  const categories = ["", ...new Set(products.map((p) => p.category))];
  if (!categories.includes(category)) category = "";
  $("tabs").innerHTML = categories
    .map(
      (c) =>
        `<button data-category="${esc(c)}" aria-pressed="${c === category}">${esc(c || "All items")}</button>`,
    )
    .join("");
  const q = $("query").value.trim().toLowerCase();
  const matches = products.filter(
    (p) =>
      (!category || category === p.category) &&
      [p.product_name, p.description, p.category]
        .join(" ")
        .toLowerCase()
        .includes(q),
  );
  if ($("sort").value !== "name")
    matches.sort(
      (a, b) => (a.price - b.price) * ($("sort").value === "low" ? 1 : -1),
    );
  $("grid").innerHTML =
    matches
      .map(
        (p) => `<article>
    <button class="tile" data-detail="${p.product_id}">${art(p)}
    <b>${esc(p.product_name)}</b><span>${money(p.price)}</span>
    <small>${p.stock_quantity ? p.stock_quantity + " in stock" : "Sold out"}</small></button>
    ${p.stock_quantity ? `<button class="add" data-add="${p.product_id}" aria-label="Add ${esc(p.product_name)} to bag">+</button>` : ""}
    </article>`,
      )
      .join("") || "<p>No products found.</p>";
  $("count").textContent = Object.values(cart).reduce((n, v) => n + v.qty, 0);
}

async function refresh() {
  [products, cart] = await Promise.all([
    api("/api/products"),
    api("/api/cart"),
  ]);
  render();
}

async function detail(id) {
  const p = await api(path(id));
  show(`${art(p)}<div class="kicker">${esc(p.category)}</div>
    <h2 id="title">${esc(p.product_name)}</h2><p>${esc(p.description)}</p>
    <div class="row"><b>${money(p.price)}</b>${p.stock_quantity} in stock</div>
    <button class="dark full" data-add="${id}" ${p.stock_quantity ? "" : "disabled"}>Add to bag</button>`);
}

async function change(id, qty) {
  cart = await api("/api/cart/" + id, "PUT", { qty });
  render();
}

function bag() {
  let total = 0,
    blocked = false;
  const lines = Object.entries(cart)
    .map(([id, { qty, price }]) => {
      const p = products.find((x) => x.product_id === id);
      const changed = p && p.price !== price;
      const invalid = !p || p.stock_quantity < qty || changed;
      blocked ||= invalid;
      total += Math.round(price * 100) * qty;
      return `<div class="row line"><div><b>${p ? esc(p.product_name) : "Unavailable"}</b><br>
      <small>${money(price)} each</small>
      ${invalid ? `<div class="danger">${changed ? "Now " + money(p.price) : "Insufficient stock"}</div>` : ""}
      ${changed ? `<button data-qty="${qty}" data-id="${id}">Accept price</button>` : ""}
      <button data-qty="0" data-id="${id}">Remove</button></div>
      <div class="qty"><button aria-label="Decrease" data-qty="${qty - 1}" data-id="${id}">−</button>${qty}
      <button aria-label="Increase" data-qty="${qty + 1}" data-id="${id}" ${!p || qty >= p.stock_quantity || qty >= 99 ? "disabled" : ""}>+</button></div></div>`;
    })
    .join("");
  show(`<h2 id="title">Your bag</h2>${lines || "Your bag is empty."}
    ${
      lines
        ? `<div class="row line"><b>Total</b><b>${money(total / 100)}</b></div>
    <small>Checkout reserves these items and reduces available stock. No payment is taken.</small>
    <button class="dark full" id="checkout" ${blocked ? "disabled" : ""}>Reserve items</button>`
        : ""
    }`);
}

function inventory() {
  show(`<h2 id="title">Inventory</h2><button class="dark" id="new">+ New product</button>
    ${products
      .map(
        (
          p,
        ) => `<div class="row line"><div>${esc(p.product_name)}<br><small>${p.stock_quantity} in stock · ${money(p.price)}</small></div>
    <button data-edit="${p.product_id}">Edit</button></div>`,
      )
      .join("")}`);
}

function editor(p = {}) {
  show(`<h2 id="title">${p.product_id ? "Edit" : "New"} product</h2>
  <form id="edit">
    <label>Name<input name="product_name" maxlength="80" required value="${esc(p.product_name)}"></label>
    <label>Category<input name="category" maxlength="40" required value="${esc(p.category)}"></label>
    <div class="row"><label>Price (RM)<input type="number" min=".01" max="999999" step=".01" required name="price" value="${esc(p.price)}"></label>
    <label>Stock<input type="number" min="0" max="999999" required name="stock_quantity" value="${p.stock_quantity ?? 0}"></label></div>
    <label>Description<textarea maxlength="800" name="description">${esc(p.description)}</textarea></label>
    <label>Image · up to 5 MB<input type="file" name="image" accept="image/png,image/jpeg,image/webp"></label>
    <button class="dark">Save product</button>
    ${p.product_id ? '<button type="button" id="remove" class="danger">Delete product</button>' : ""}
  </form>`);
  $("edit").onsubmit = (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(e.target));
    run(async () => {
      const file = data.image;
      delete data.image;
      data.stock_quantity = Number(data.stock_quantity);
      data.updated_at = p.updated_at;
      if (file.name) {
        const { url, key } = await api("/api/uploads", "POST", {
          type: file.type,
          size: file.size,
        });
        const res = await fetch(url, {
          method: "PUT",
          body: file,
          headers: { "Content-Type": file.type },
        });
        if (!res.ok) throw new Error("Upload failed. Select the image again.");
        data.upload = key;
      }
      await api(
        p.product_id ? path(p.product_id) : "/api/products",
        p.product_id ? "PUT" : "POST",
        data,
      );
      await refresh();
      inventory();
    });
  };
  if (p.product_id)
    $("remove").onclick = () =>
      run(async () => {
        if (!confirm("Delete " + p.product_name + "?")) return;
        await api(path(p.product_id), "DELETE", { updated_at: p.updated_at });
        await refresh();
        inventory();
      });
}

function login() {
  show(`<h2 id="title">Staff login</h2><form id="auth">
    <label>Username<input name="username" required autocomplete="username"></label>
    <label>Password<input name="password" type="password" required autocomplete="current-password"></label>
    <button class="dark">Sign in</button></form>`);
  $("auth").onsubmit = (e) => {
    e.preventDefault();
    run(async () => {
      await api(
        "/api/login",
        "POST",
        Object.fromEntries(new FormData(e.target)),
      );
      location.reload();
    });
  };
}

document.addEventListener("click", (e) => {
  const button = e.target.closest("button");
  if (!button || (button.type === "submit" && button.form)) return;
  const { add, detail: id, category: cat, edit, qty } = button.dataset;
  run(async () => {
    if (cat !== undefined) {
      category = cat;
      render();
    }
    if (id) await detail(id);
    if (add) {
      await change(add, (cart[add]?.qty || 0) + 1);
      panel.close();
      notify("Added to bag");
    }
    if (qty !== undefined) {
      await change(button.dataset.id, Number(qty));
      bag();
    }
    if (edit) editor(await api(path(edit)));
    switch (button.id) {
      case "bag":
        await refresh();
        bag();
        break;
      case "close":
        panel.close();
        break;
      case "login":
        login();
        break;
      case "logout":
        await api("/api/logout", "POST", {});
        location.reload();
        break;
      case "manage":
        await refresh();
        inventory();
        break;
      case "new":
        editor();
        break;
      case "checkout": {
        let receipt;
        try {
          receipt = await api("/api/checkout", "POST", {});
        } catch (err) {
          await refresh();
          bag();
          throw err;
        }
        cart = {};
        render();
        show(
          `<h2 id="title">Items reserved</h2><p>Reservation ${esc(receipt.reservation)}</p><p>No payment was taken.</p>`,
        );
        await refresh();
        break;
      }
    }
  });
});
$("query").oninput = render;
$("sort").onchange = render;
run(refresh);
setInterval(() => {
  if (!document.hidden && !panel.open) run(refresh);
}, 30000);

"use strict";
const setupMode = location.pathname === "/setup";
const $ = (s) => document.querySelector(s);

if (setupMode) {
  $("#intro").textContent = "First start: create the account that will protect this app.";
  $("#confirm-row").hidden = false;
  $("#confirm").required = true;
  $("#form").action = "/api/auth/setup";
  $("#password").setAttribute("autocomplete", "new-password");
  $("#password").minLength = 8;
  $("#submit").textContent = "Create account";
  $("#footnote").textContent = "Stored hashed (scrypt) in /config/auth.json. Forgot it? Delete that file and reload.";
} else {
  $("#intro").textContent = "Sign in to continue.";
  $("#submit").textContent = "Sign in";
}

$("#form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#error").textContent = "";
  const username = $("#username").value.trim();
  const password = $("#password").value;
  if (setupMode && password !== $("#confirm").value) {
    $("#error").textContent = "Passwords don't match";
    return;
  }
  $("#submit").disabled = true;
  try {
    const r = await fetch(setupMode ? "/api/auth/setup" : "/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await r.json().catch(() => ({}));
    if (r.ok) { location.replace("/"); return; }
    if (r.status === 409) { location.href = "/login"; return; }
    $("#error").textContent = typeof data.detail === "string" ? data.detail : "Something went wrong";
  } catch (err) {
    $("#error").textContent = err.message;
  } finally {
    $("#submit").disabled = false;
  }
});

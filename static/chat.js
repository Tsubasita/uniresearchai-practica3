"use strict";

const element = (id) => document.getElementById(id);
const ui = Object.fromEntries([
  "access", "workspace", "auth-title", "auth-description", "auth-form", "auth-submit",
  "auth-toggle", "auth-status", "username", "password", "profile-name", "new-chat",
  "history", "logout", "chat-title", "delete-chat", "messages", "empty", "transcript",
  "question-form", "question", "send", "chat-status", "pdf-file", "pdf-list",
].map((id) => [id, element(id)]));
let registering = false;
let activeId = null;
let busy = false;
let retry = null;
let items = [];
let view = 0;

async function request(path, data, file, method) {
  const options = file ? {
    method: "POST",
    headers: {"Content-Type": "application/octet-stream", "X-Document-Name": encodeURIComponent(file.name)},
    body: file,
  } : data === undefined ? {} : {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify(data),
  };
  if (method) options.method = method;
  const response = await fetch(path, options);
  if (response.status === 204) return null;
  let body;
  try {
    body = await response.json();
  } catch {
    throw new Error("El servidor no respondió. Intenta de nuevo.");
  }
  if (!response.ok) {
    const error = new Error(typeof body.detail === "string" ? body.detail : "Revisa los datos ingresados.");
    error.status = response.status;
    throw error;
  }
  return body;
}

function status(text = "", error = false) {
  ui["chat-status"].textContent = text;
  ui["chat-status"].toggleAttribute("data-error", error);
}

function setBusy(value) {
  ui["pdf-file"].disabled = value;
  busy = value;
  ui.send.disabled = value;
  ui["delete-chat"].disabled = value;
  ui["new-chat"].disabled = value;
  ui.logout.disabled = value;
  ui.history.querySelectorAll("button").forEach((button) => { button.disabled = value; });
}

function showAccess() {
  view += 1;
  setAccessMode(false);
  activeId = null;
  retry = null;
  items = [];
  ui.history.replaceChildren();
  ui.transcript.replaceChildren();
  ui.question.value = "";
  window.sessionStorage.removeItem("uni-p3-thread");
  ui.workspace.hidden = true;
  ui.access.hidden = false;
}

function renderHistory() {
  const buttons = items.map((item) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "history-item";
    button.textContent = item.title;
    button.title = item.title;
    button.disabled = busy;
    button.setAttribute("aria-current", String(item.id === activeId));
    button.addEventListener("click", () => selectChat(item.id));
    return button;
  });
  ui.history.replaceChildren(...buttons);
}

function render(data) {
  ui["delete-chat"].hidden = !activeId;
  if (data.documents) ui["pdf-list"].textContent = data.documents.join(" · ");
  ui["chat-title"].textContent = data.title;
  ui.empty.hidden = data.messages.length > 0;
  const articles = data.messages.map((message) => {
    const article = document.createElement("article");
    article.className = message.role === "user" ? "turn user" : "turn";
    const name = document.createElement("b");
    name.textContent = message.role === "user" ? "Tú" : "UniResearchAI";
    const body = document.createElement("p");
    body.textContent = message.text;
    article.append(name, body);
    if (message.sources?.length) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = message.evidence + " · " + message.sources.length;
      details.append(summary);
      const references = document.createElement("ol");
      message.sources.forEach((source) => {
        const item = document.createElement("li");
        if (source.url && /^https:\/\/(?:(?:es|en)\.wikipedia\.org\/wiki\/|doi\.org\/10\.)/.test(source.url)) {
          const link = document.createElement("a");
          link.href = source.url;
          link.target = "_blank";
          link.rel = "noopener noreferrer";
          link.textContent = source.label;
          item.append(link);
        } else {
          item.textContent = source.label;
        }
        const quote = document.createElement("blockquote");
        quote.textContent = source.excerpt;
        item.append(quote);
        references.append(item);
      });
      details.append(references);
      article.append(details);
    }
    if (message.chart?.length) {
      const chart = document.createElement("figure");
      const caption = document.createElement("figcaption");
      caption.textContent = "Gráfico de los valores analizados";
      chart.append(caption);
      const values = message.chart.map(({valor}) => valor);
      const min = Math.min(0, ...values);
      const max = Math.max(0, ...values) || (min === 0 ? 1 : 0);
      message.chart.forEach(({etiqueta, valor}) => {
        const label = document.createElement("label");
        label.textContent = `${etiqueta}: ${valor} `;
        const meter = document.createElement("meter");
        meter.min = min;
        meter.max = max;
        meter.value = valor;
        label.append(meter);
        const row = document.createElement("div");
        row.append(label);
        chart.append(row);
      });
      article.append(chart);
    }
    if (message.role === "assistant") {
      const save = document.createElement("button");
      save.type = "button";
      save.className = "link";
      save.textContent = "Descargar respuesta";
      save.addEventListener("click", () => {
        const sources = (message.sources || []).map(({label, url}) => url ? label + " · " + url : label);
        const text = [message.text, ...sources].join("\n\n");
        const url = URL.createObjectURL(new Blob([text], {type: "text/plain;charset=utf-8"}));
        const download = document.createElement("a");
        download.href = url;
        download.download = "uniresearchai-respuesta.txt";
        download.click();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      });
      article.append(save);
    }
    if (message.weather) {
      const weather = document.createElement("div");
      weather.className = "weather";
      weather.textContent = message.weather.fuente + " · "
        + message.weather.ciudad + " · " + message.weather.temperatura_c + " °C";
      article.append(weather);
    }
    return article;
  });
  ui.transcript.replaceChildren(...articles);
  ui.messages.scrollTop = ui.messages.scrollHeight;
}

function failure(error) {
  if (error.status === 401) {
    showAccess();
    ui["auth-status"].textContent = error.message;
  } else {
    status(error.message || "Ocurrió un error de conexión.", true);
  }
}

async function refresh() {
  items = await request("/api/chats");
  renderHistory();
}

async function selectChat(id) {
  ui["pdf-list"].textContent = "";
  const generation = ++view;
  activeId = id;
  retry = null;
  ui.question.value = "";
  window.sessionStorage.setItem("uni-p3-thread", id);
  renderHistory();
  render({title: "Cargando conversación…", messages: []});
  status();
  setBusy(true);
  try {
    const data = await request("/api/chats/" + id);
    if (view === generation) render(data);
  } catch (error) {
    if (view === generation) {
      activeId = null;
      window.sessionStorage.removeItem("uni-p3-thread");
      render({title: "Chat académico", messages: []});
      renderHistory();
      failure(error);
    }
  } finally {
    if (view === generation || ui.workspace.hidden) setBusy(false);
  }
}

async function openWorkspace(username) {
  ui["profile-name"].textContent = username;
  ui.access.hidden = true;
  ui.workspace.hidden = false;
  render({title: "Chat académico", messages: []});
  await refresh();
  const previous = window.sessionStorage.getItem("uni-p3-thread");
  const selected = items.find((item) => item.id === previous) || items[0];
  if (selected) await selectChat(selected.id);
}

function setAccessMode(mode) {
  registering = mode;
  ui["auth-title"].textContent = registering ? "Crear una cuenta" : "Iniciar sesión";
  ui["auth-description"].textContent = registering
    ? "Elige un usuario y una contraseña de al menos 12 caracteres."
    : "Accede a tus conversaciones privadas.";
  ui["auth-submit"].textContent = registering ? "Registrarme" : "Entrar";
  ui["auth-toggle"].textContent = registering ? "Volver al inicio de sesión" : "Crear una cuenta";
  ui.password.autocomplete = registering ? "new-password" : "current-password";
  ui["auth-status"].textContent = "";
}
ui["auth-toggle"].addEventListener("click", () => setAccessMode(!registering));

ui["auth-form"].addEventListener("submit", async (event) => {
  event.preventDefault();
  ui["auth-status"].textContent = "";
  ui["auth-submit"].disabled = true;
  ui["auth-toggle"].disabled = true;
  try {
    const user = await request(registering ? "/api/register" : "/api/login",
                               {username: ui.username.value, password: ui.password.value});
    if (user.confirmation_required) {
      ui.password.value = "";
      setAccessMode(false);
      ui["auth-status"].textContent = "Revisa tu correo para confirmar el registro. Luego, inicia sesión.";
      return;
    }
    ui.password.value = "";
    try {
      await openWorkspace(user.username);
    } catch (error) {
      failure(error);
    }
  } catch (error) {
    ui["auth-status"].textContent = error.message;
  } finally {
    ui["auth-submit"].disabled = false;
    ui["auth-toggle"].disabled = false;
  }
});

ui.logout.addEventListener("click", async () => {
  setBusy(true);
  try {
    await request("/api/logout", {});
    showAccess();
  } catch (error) {
    failure(error);
  } finally {
    setBusy(false);
  }
});

async function createChat() {
  ui["pdf-list"].textContent = "";
  const item = await request("/api/chats", {});
  activeId = item.id;
  window.sessionStorage.setItem("uni-p3-thread", activeId);
  items.unshift(item);
  renderHistory();
  render({title: item.title, messages: []});
  return item.id;
}

ui["pdf-file"].addEventListener("change", async () => {
  const file = ui["pdf-file"].files[0];
  ui["pdf-file"].value = "";
  if (!file || busy) return;
  setBusy(true);
  status("Procesando archivo…");
  try {
    const id = activeId || await createChat();
    await request("/api/chats/" + id + "/documents", undefined, file);
    render(await request("/api/chats/" + id));
    status("Archivo listo. Escribe una pregunta sobre el documento.");
  } catch (error) {
    failure(error);
  } finally {
    setBusy(false);
  }
});

ui["delete-chat"].addEventListener("click", async () => {
  if (busy || !activeId) return;
  const id = activeId;
  if (!window.confirm("¿Borrar esta conversación, sus mensajes y sus adjuntos? Esta acción es permanente.")) return;
  setBusy(true);
  status();
  try {
    await request("/api/chats/" + id, undefined, undefined, "DELETE");
    items = items.filter((item) => item.id !== id);
    activeId = null;
    retry = null;
    window.sessionStorage.removeItem("uni-p3-thread");
    ui.question.value = "";
    ui["pdf-list"].textContent = "";
    renderHistory();
    render({title: "Chat académico", messages: []});
    status("Conversación borrada.");
  } catch (error) {
    failure(error);
  } finally {
    setBusy(false);
  }
});

ui["new-chat"].addEventListener("click", async () => {
  status();
  setBusy(true);
  try {
    await createChat();
    retry = null;
    ui.question.value = "";
    ui.question.focus();
  } catch (error) {
    failure(error);
  } finally {
    setBusy(false);
  }
});

ui.question.addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  if (!event.repeat && !busy && ui.question.value.trim()) {
    ui["question-form"].requestSubmit();
  }
});

ui["question-form"].addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = ui.question.value.trim();
  if (busy || !question) return;
  setBusy(true);
  status("Consultando…");
  try {
    const id = activeId || await createChat();
    if (!retry || retry.id !== id || retry.content !== question) {
      retry = {id, content: question, request_id: crypto.randomUUID()};
    }
    const data = await request("/api/chats/" + id + "/messages",
                               {content: retry.content, request_id: retry.request_id});
    retry = null;
    ui.question.value = "";
    status();
    render(data);
    await refresh();
  } catch (error) {
    failure(error);
  } finally {
    setBusy(false);
    if (!ui.workspace.hidden) ui.question.focus();
  }
});

document.querySelectorAll("button[data-query]").forEach((button) => {
  button.addEventListener("click", () => {
    ui.question.value = button.dataset.query;
    ui.question.focus();
  });
});

request("/api/auth-config").then(({provider}) => {
  if (provider === "supabase") {
    document.querySelector('label[for="username"]').textContent = "Correo electrónico";
    ui.username.type = "email";
    ui.username.maxLength = 254;
  }
  return request("/api/me");
}).then((user) => openWorkspace(user.username)).catch((error) => {
  if (!ui.workspace.hidden) failure(error);
  else if (error.status !== 401) ui["auth-status"].textContent = error.message;
});

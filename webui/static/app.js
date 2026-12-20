(() => {
  "use strict";

  const statusEl = document.getElementById("status");
  const statusText = document.getElementById("status-text");
  const modelSelect = document.getElementById("model");
  const clearButton = document.getElementById("clear");
  const chatEl = document.getElementById("chat");
  const emptyEl = document.getElementById("empty");
  const messagesEl = document.getElementById("messages");
  const composer = document.getElementById("composer");
  const prompt = document.getElementById("prompt");
  const sendButton = document.getElementById("send");
  const sendLabel = document.getElementById("send-label");

  const state = {
    messages: [],
    models: [],
    modelsLoaded: false,
    busy: false,
  };

  function setStatus(kind, text) {
    statusEl.className = `status status-${kind}`;
    statusText.textContent = text;
    statusEl.title = text;
  }

  function scrollToBottom() {
    chatEl.scrollTop = chatEl.scrollHeight;
  }

  function autoGrow() {
    prompt.style.height = "auto";
    prompt.style.height = `${Math.min(prompt.scrollHeight, 200)}px`;
  }

  function setBusy(busy) {
    state.busy = busy;
    sendButton.disabled = busy;
    clearButton.disabled = busy;
    sendLabel.textContent = busy ? "Sending..." : "Send";
    modelSelect.disabled = busy || state.models.length === 0;
  }

  async function checkHealth() {
    try {
      const response = await fetch("/healthz", { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (response.ok) {
        setStatus("online", "Gateway online");
        if (!state.modelsLoaded) {
          loadModels();
        }
      } else if (data.status === "degraded") {
        setStatus("degraded", "Gateway degraded");
      } else {
        setStatus("offline", "Gateway unreachable");
      }
    } catch (error) {
      setStatus("offline", "Gateway unreachable");
    }
  }

  async function loadModels() {
    try {
      const response = await fetch("/api/models", { cache: "no-store" });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(data?.error?.message || `HTTP ${response.status}`);
      }
      state.models = Array.isArray(data.models) ? data.models : [];
      state.modelsLoaded = true;

      modelSelect.replaceChildren();
      for (const id of state.models) {
        const option = document.createElement("option");
        option.value = id;
        if (id === "free-chat") {
          option.textContent = "free-chat (primary)";
        } else if (id === "free-chat-backup") {
          option.textContent = "free-chat-backup (free fallback)";
        } else if (id === "free-chat-local") {
          option.textContent = "free-chat-local (local Ollama fallback)";
        } else {
          option.textContent = id;
        }
        modelSelect.appendChild(option);
      }
      if (data.default && state.models.includes(data.default)) {
        modelSelect.value = data.default;
      }
      modelSelect.disabled = state.busy || state.models.length === 0;
      if (state.models.length === 0) {
        setStatus("degraded", "No models available");
      }
    } catch (error) {
      state.models = [];
      state.modelsLoaded = false;
      modelSelect.disabled = true;
      setStatus("offline", "Gateway unavailable");
    }
  }

  function createMessage(role, content, options = {}) {
    emptyEl.hidden = true;

    const article = document.createElement("article");
    article.className = `msg msg-${role}`;
    if (options.streaming) {
      article.classList.add("streaming");
    }

    const avatar = document.createElement("div");
    avatar.className = "avatar";
    avatar.setAttribute("aria-hidden", "true");
    avatar.textContent = role === "user" ? "You" : role === "error" ? "!" : "AI";

    const bubbleWrap = document.createElement("div");
    bubbleWrap.className = "bubble-wrap";

    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent =
      options.meta || (role === "user" ? "You" : role === "error" ? "Error" : "Assistant");

    const bubble = document.createElement("div");
    bubble.className = "bubble";

    const text = document.createElement("div");
    text.className = "content";
    text.textContent = content;

    bubble.appendChild(text);
    bubbleWrap.append(meta, bubble);
    article.append(avatar, bubbleWrap);
    messagesEl.appendChild(article);
    scrollToBottom();

    return { article, meta, text };
  }

  function parseSseLine(rawLine, assistant, context) {
    const line = rawLine.trim();
    if (!line.startsWith("data:")) {
      return;
    }
    const payload = line.slice(5).trim();
    if (!payload) {
      return;
    }
    if (payload === "[DONE]") {
      context.done = true;
      return;
    }

    let data;
    try {
      data = JSON.parse(payload);
    } catch (error) {
      return;
    }

    if (data && data.error) {
      const message =
        typeof data.error === "string"
          ? data.error
          : data.error.message || "Upstream error";
      throw new Error(message);
    }

    if (typeof data.model === "string" && data.model) {
      context.servedModel = data.model;
    }

    const choice = Array.isArray(data.choices) ? data.choices[0] : null;
    const delta = choice && choice.delta ? choice.delta : null;
    if (delta && typeof delta.content === "string" && delta.content) {
      context.content += delta.content;
      assistant.text.textContent = context.content;
      scrollToBottom();
    }
  }

  async function sendMessage(rawText) {
    const text = String(rawText || "").trim();
    if (!text || state.busy) {
      return;
    }
    if (state.models.length === 0) {
      await loadModels();
      if (state.models.length === 0) {
        return;
      }
    }

    const model = modelSelect.value || "free-chat";
    setBusy(true);
    prompt.value = "";
    autoGrow();

    state.messages.push({ role: "user", content: text });
    createMessage("user", text);

    const assistant = createMessage("assistant", "", {
      streaming: true,
      meta: `Assistant - ${model}`,
    });
    const context = { content: "", servedModel: "", done: false };

    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model, messages: state.messages }),
      });

      if (!response.ok) {
        const data = await response.json().catch(() => ({}));
        throw new Error(
          data?.error?.message || `Gateway returned HTTP ${response.status}`
        );
      }
      if (!response.body) {
        throw new Error("Streaming is not supported by this browser.");
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (!context.done) {
        const { value, done } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || "";
        for (const line of lines) {
          parseSseLine(line, assistant, context);
        }
      }
      buffer += decoder.decode();
      if (buffer.trim()) {
        parseSseLine(buffer, assistant, context);
      }
    } catch (error) {
      assistant.article.classList.remove("streaming");
      if (context.content) {
        assistant.article.classList.add("msg-error");
        assistant.meta.textContent = `Assistant - ${model} (stream interrupted)`;
        context.content += `\n\n[Stream error: ${error.message || error}]`;
        assistant.text.textContent = context.content;
        state.messages.push({ role: "assistant", content: context.content });
      } else {
        assistant.article.remove();
        createMessage("error", error.message || String(error));
      }
      await checkHealth();
      setBusy(false);
      prompt.focus();
      return;
    }

    assistant.article.classList.remove("streaming");
    if (!context.content) {
      assistant.article.remove();
      createMessage("error", "The model returned an empty response.");
    } else {
      if (context.servedModel && context.servedModel !== model) {
        assistant.meta.textContent = `Assistant - served by ${context.servedModel}`;
      }
      state.messages.push({ role: "assistant", content: context.content });
    }

    setBusy(false);
    prompt.focus();
  }

  function clearChat() {
    if (state.busy) {
      return;
    }
    state.messages = [];
    messagesEl.replaceChildren();
    emptyEl.hidden = false;
    prompt.focus();
  }

  composer.addEventListener("submit", (event) => {
    event.preventDefault();
    sendMessage(prompt.value);
  });

  prompt.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      sendMessage(prompt.value);
    }
  });

  prompt.addEventListener("input", autoGrow);
  clearButton.addEventListener("click", clearChat);

  document.querySelectorAll(".suggestion").forEach((button) => {
    button.addEventListener("click", () => {
      sendMessage(button.dataset.prompt || "");
    });
  });

  setBusy(false);
  checkHealth();
  loadModels();
  prompt.focus();
  setInterval(checkHealth, 20000);
})();

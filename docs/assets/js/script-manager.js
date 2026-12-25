document.addEventListener("DOMContentLoaded", () => {
  const BOT_API_BASE = (window.SMOKEBOT_API_BASE || "https://botapi.sm0ke.org").replace(/\/$/, "");
  const DISCORD_CLIENT_ID = "1375925201191178300";
  const TOKEN_STORAGE_KEY = "smokebot-discord-access-token-v2";
  const SELECTED_GUILD_STORAGE_KEY = "smokebot-selected-guild-v1";

  const configForm = document.getElementById("api-config-form");
  const loginGate = document.getElementById("login-gate");
  const workspaceGate = document.getElementById("workspace-gate");
  const scriptForm = document.getElementById("script-form");
  const list = document.getElementById("script-list");
  const refreshBtn = document.getElementById("refresh-list");
  const resetFormBtn = document.getElementById("reset-form");
  const loginBtn = document.getElementById("discord-login");
  const logoutBtn = document.getElementById("discord-logout");
  const guildSelect = document.getElementById("guild_id");
  const userField = document.getElementById("discord_user");
  const loginStatus = document.getElementById("login-status");
  const sessionStatus = document.getElementById("session-status");
  const editorStatus = document.getElementById("editor-status");
  const codeLength = document.getElementById("code-length");
  const templateSelect = document.getElementById("quick_template");
  const searchInput = document.getElementById("script_search");

  const fields = {
    name: document.getElementById("name"),
    event: document.getElementById("event"),
    pattern: document.getElementById("pattern"),
    matchType: document.getElementById("match_type"),
    channelIds: document.getElementById("channel_ids"),
    enabled: document.getElementById("enabled"),
    code: document.getElementById("code"),
  };

  if (
    !configForm ||
    !loginGate ||
    !workspaceGate ||
    !scriptForm ||
    !list ||
    !refreshBtn ||
    !resetFormBtn ||
    !loginBtn ||
    !logoutBtn ||
    !guildSelect ||
    !userField ||
    !loginStatus ||
    !sessionStatus ||
    !editorStatus ||
    !codeLength ||
    !templateSelect ||
    !searchInput
  ) {
    return;
  }

  let editingName = null;
  let cachedScripts = {};
  let loadedGuildId = null;
  let loadGeneration = 0;

  const templateLibrary = {
    send_message: {
      event: "message",
      match_type: "contains",
      pattern: "hello bot",
      code: "send('Hey there!')",
    },
    send_in_thread: {
      event: "message",
      match_type: "contains",
      pattern: "!thread",
      code: "send_in_thread('Your request has been moved to a thread!', 'Support: ' + author.display_name)",
    },
    auto_react: {
      event: "message",
      match_type: "contains",
      pattern: "nice",
      code: "react('🔥')",
    },
    mod_ping: {
      event: "message",
      match_type: "regex",
      pattern: "help|mod",
      code: "send('<@&ROLE_ID_HERE> new request in ' + channel.mention)",
    },
    pin_message: {
      event: "message",
      match_type: "contains",
      pattern: "!pin",
      code: "pin_message()",
    },
    fetch_member: {
      event: "message",
      match_type: "contains",
      pattern: "!whois",
      code: [
        "async def run():",
        "    info = await fetch_member_info(author.id)",
        "    if info:",
        "        roles = ', '.join(r['name'] for r in info['roles'][1:])",
        "        send(f\"{info['display_name']} joined {info['joined_at'][:10]}. Roles: {roles or 'none'}\")",
        "",
        "__script_async_entry__ = run()",
      ].join("\n"),
    },
    http_post: {
      event: "message",
      match_type: "contains",
      pattern: "!notify",
      code: [
        "async def run():",
        "    result = await http_request(",
        "        'https://example.com/webhook',",
        "        method='POST',",
        "        json_body={'text': content, 'user': str(author)},",
        "    )",
        "    send('Sent!' if result['ok'] else 'Failed: ' + result['text'][:100])",
        "",
        "__script_async_entry__ = run()",
      ].join("\n"),
    },
    lock_thread: {
      event: "message",
      match_type: "contains",
      pattern: "!lock",
      code: [
        "lock_thread('Locked by moderator')",
        "send('🔒 Thread locked.')",
      ].join("\n"),
    },
    welcome_message: {
      event: "member_join",
      match_type: "contains",
      pattern: "",
      code: [
        "# Replace with the destination channel ID before saving.",
        "WELCOME_CHANNEL_ID = 0",
        "if not WELCOME_CHANNEL_ID:",
        "    raise ValueError('Configure WELCOME_CHANNEL_ID first')",
        "send(f'Welcome {member.mention}!', channel_id=WELCOME_CHANNEL_ID)",
      ].join("\n"),
    },
  };

  const oauthRedirectUri = `${window.location.origin}${window.location.pathname}`;

  const applyStatus = (element, message, isError = false) => {
    element.textContent = message;
    element.classList.toggle("text-red-400", isError);
    element.classList.toggle("text-green-400", !isError);
  };

  const setLoginStatus = (message, isError = false) => {
    applyStatus(loginStatus, message, isError);
  };

  const setSessionStatus = (message, isError = false) => {
    applyStatus(sessionStatus, message, isError);
  };

  const setEditorStatus = (message, isError = false) => {
    applyStatus(editorStatus, message, isError);
  };

  const setAllStatuses = (message, isError = false) => {
    [loginStatus, sessionStatus, editorStatus].forEach((element) => {
      element.textContent = message;
      element.classList.toggle("text-red-400", isError);
      element.classList.toggle("text-green-400", !isError);
    });
  };

  const getOAuthResultFromHash = () => {
    const hash = window.location.hash.replace(/^#/, "");
    if (!hash) {
      return { accessToken: "", scope: "" };
    }

    const params = new URLSearchParams(hash);
    return {
      accessToken: params.get("access_token") || "",
      scope: params.get("scope") || "",
    };
  };

  const getStoredToken = () => localStorage.getItem(TOKEN_STORAGE_KEY) || "";

  const setToken = (token) => {
    if (token) {
      localStorage.setItem(TOKEN_STORAGE_KEY, token);
      return;
    }

    localStorage.removeItem(TOKEN_STORAGE_KEY);
  };

  const getSelectedGuild = () => localStorage.getItem(SELECTED_GUILD_STORAGE_KEY) || "";

  const setSelectedGuild = (guildId) => {
    if (guildId) {
      localStorage.setItem(SELECTED_GUILD_STORAGE_KEY, guildId);
      return;
    }

    localStorage.removeItem(SELECTED_GUILD_STORAGE_KEY);
  };

  const loginWithDiscord = () => {
    const authUrl = new URL(`${BOT_API_BASE}/api/script-auth/login`);
    authUrl.searchParams.set("return_to", oauthRedirectUri);
    window.location.href = authUrl.toString();
  };

  const apiRequest = async (path, options = {}) => {
    const token = getStoredToken();
    if (!token) {
      throw new Error("You must sign in with Discord first.");
    }

    const response = await fetch(`${BOT_API_BASE}${path}`, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        ...(options.headers || {}),
      },
    });

    const json = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (
        response.status === 401 &&
        (json.error === "Discord authentication failed" || json.error === "Unauthorized")
      ) {
        setToken("");
        setSelectedGuild("");
        resetWorkspace();
        setAuthenticatedView(false);
        throw new Error("Discord sign-in expired or is missing required access. Sign in again.");
      }
      throw new Error(json.error || `Request failed (${response.status})`);
    }
    return json;
  };

  const parseChannelIds = (value) => {
    const ids = value.split(",").map((part) => part.trim()).filter(Boolean).map((part) => {
      const match = part.match(/^(?:<#)?([1-9][0-9]{0,19})>?$/);
      if (!match || BigInt(match[1]) > 18446744073709551615n) {
        throw new Error("Use comma-separated channel IDs or channel mentions.");
      }
      return match[1];
    });
    return [...new Set(ids)];
  };

  const channelIdsToText = (ids = []) => ids.map((id) => String(id)).join(", ");

  const updateCodeLength = () => {
    const length = fields.code.value.length;
    const exceedsDiscordModal = length > 4000;
    codeLength.textContent = exceedsDiscordModal
      ? `${length} characters. This is fine in the web editor; the 4000-character cap only applies to the Discord modal.`
      : `${length} characters. The web editor can save scripts longer than 4000 characters.`;
    codeLength.classList.toggle("text-red-400", false);
    codeLength.classList.toggle("text-green-400", true);
  };

  const setFormEnabled = (enabled) => {
    scriptForm.querySelectorAll("input,select,textarea,button").forEach((element) => {
      element.disabled = !enabled;
    });
    searchInput.disabled = !enabled;
  };

  const setAuthenticatedView = (authenticated) => {
    loginGate.classList.toggle("hidden", authenticated);
    workspaceGate.classList.toggle("hidden", !authenticated);
  };

  const clearGuildEditor = () => {
    cachedScripts = {};
    loadedGuildId = null;
    loadGeneration += 1;
    resetForm();
    renderList();
    setFormEnabled(false);
  };

  const resetWorkspace = () => {
    guildSelect.innerHTML = '<option value="">Select a server</option>';
    userField.value = "";
    clearGuildEditor();
  };

  const resetForm = () => {
    scriptForm.reset();
    fields.enabled.checked = true;
    fields.event.value = "message";
    fields.matchType.value = "contains";
    templateSelect.value = "";
    editingName = null;
    updateCodeLength();
  };

  const loadIntoForm = (name, entry) => {
    fields.name.value = name;
    fields.event.value = entry.event || "message";
    fields.pattern.value = entry.pattern || "";
    fields.matchType.value = entry.match_type || "contains";
    fields.channelIds.value = channelIdsToText(entry.channel_ids || []);
    fields.enabled.checked = entry.enabled !== false;
    fields.code.value = entry.code || "";
    templateSelect.value = "";
    editingName = name;
    updateCodeLength();
    scriptForm.scrollIntoView({ behavior: "smooth", block: "start" });
  };

  const renderGuildOptions = (guilds) => {
    const preferredGuild = getSelectedGuild();
    guildSelect.innerHTML = '<option value="">Select a server</option>';

    guilds.forEach((guild) => {
      const option = document.createElement("option");
      option.value = guild.id;
      option.textContent = guild.name;
      guildSelect.appendChild(option);
    });

    if (preferredGuild && guilds.some((guild) => guild.id === preferredGuild)) {
      guildSelect.value = preferredGuild;
      return;
    }

    if (guilds.length > 0) {
      guildSelect.value = guilds[0].id;
      setSelectedGuild(guilds[0].id);
      return;
    }

    setSelectedGuild("");
  };

  const renderList = () => {
    const query = searchInput.value.trim().toLowerCase();
    const names = Object.keys(cachedScripts)
      .filter((name) => {
        if (!query) {
          return true;
        }

        const entry = cachedScripts[name] || {};
        const haystack = `${name} ${entry.event || ""} ${entry.pattern || ""}`.toLowerCase();
        return haystack.includes(query);
      })
      .sort((a, b) => a.localeCompare(b));

    if (!names.length) {
      list.innerHTML =
        '<div class="band"><p class="text-subtle">No script triggers found for this server.</p></div>';
      return;
    }

    list.innerHTML = "";
    names.forEach((name) => {
      const entry = cachedScripts[name];
      const wrapper = document.createElement("article");
      wrapper.className = "band";
      const title = document.createElement("h3");
      title.className = "text-lg text-white font-semibold";
      title.textContent = name;
      const details = document.createElement("p");
      details.className = "text-subtle";
      details.textContent = `event: ${entry.event || "message"} • match: ${entry.match_type || "contains"} • enabled: ${entry.enabled !== false ? "yes" : "no"}`;
      const pattern = document.createElement("p");
      pattern.className = "text-subtle";
      pattern.textContent = `pattern: ${entry.pattern || "(none)"}`;
      wrapper.appendChild(title);
      wrapper.appendChild(details);
      wrapper.appendChild(pattern);
      for (const action of ["edit", "delete"]) {
        const button = document.createElement("button");
        button.className = "btn-retro secondary hover-crt text-sm";
        button.type = "button";
        button.dataset.action = action;
        button.dataset.name = name;
        button.textContent = action === "edit" ? "Edit" : "Delete";
        wrapper.appendChild(button);
      }
      list.appendChild(wrapper);
    });
  };

  const ensureGuildSelected = () => {
    const guildId = guildSelect.value;
    if (!guildId) {
      throw new Error("Choose a server first.");
    }
    return guildId;
  };

  const requireLoadedGuild = () => {
    const guildId = ensureGuildSelected();
    if (guildId !== loadedGuildId) throw new Error("Load this server before editing scripts.");
    return guildId;
  };

  const workspaceIsCurrent = (guildId, generation) =>
    guildId === loadedGuildId && guildId === guildSelect.value && generation === loadGeneration;

  const fetchScripts = async () => {
    const guildId = ensureGuildSelected();
    const generation = ++loadGeneration;
    const response = await apiRequest(`/api/script-triggers/${guildId}`);
    if (generation !== loadGeneration || guildId !== guildSelect.value) return;
    loadedGuildId = guildId;
    cachedScripts = response.triggers || {};
    renderList();
    setSessionStatus("Loaded scripts from hosted bot API.");
    setEditorStatus("Editing workspace is ready.");
  };

  const fetchIdentity = async () => {
    const token = getStoredToken();
    if (!token) {
      userField.value = "";
      return;
    }

    const response = await fetch("https://discord.com/api/v10/users/@me", {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) {
      setToken("");
      throw new Error("Discord session expired. Please sign in again.");
    }

    const user = await response.json();
    const discriminator =
      user.discriminator && user.discriminator !== "0" ? `#${user.discriminator}` : "";
    userField.value = `${user.username}${discriminator}`;
  };

  const fetchManageableGuilds = async () => {
    const response = await apiRequest("/api/script-triggers/guilds");
    const previousGuild = guildSelect.value;
    renderGuildOptions(response.guilds || []);
    // Rebuilding the select can change the server without a change event.
    if (previousGuild !== guildSelect.value) clearGuildEditor();
  };

  configForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    try {
      setSelectedGuild(guildSelect.value);
      await fetchScripts();
      setFormEnabled(loadedGuildId === guildSelect.value);
    } catch (error) {
      setSessionStatus(error.message, true);
    }
  });

  refreshBtn.addEventListener("click", async () => {
    try {
      await fetchManageableGuilds();
      if (guildSelect.value) {
        await fetchScripts();
        setFormEnabled(loadedGuildId === guildSelect.value);
        return;
      }

      cachedScripts = {};
      renderList();
      setFormEnabled(false);
      setSessionStatus("Choose a server to load scripts.");
    } catch (error) {
      setSessionStatus(error.message, true);
    }
  });

  loginBtn.addEventListener("click", () => {
    loginWithDiscord();
  });

  logoutBtn.addEventListener("click", () => {
    setToken("");
    setSelectedGuild("");
    resetWorkspace();
    setAuthenticatedView(false);
    setAllStatuses("Signed out.");
  });

  guildSelect.addEventListener("change", () => {
    setSelectedGuild(guildSelect.value);
    clearGuildEditor();
    setSessionStatus("Load this server before editing scripts.");
  });

  scriptForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const name = fields.name.value.trim();
    if (!name) {
      setEditorStatus("Script name is required.", true);
      return;
    }

    const operationGuild = loadedGuildId;
    let generation = loadGeneration;
    try {
      const guildId = requireLoadedGuild();
      const originalName = editingName;
      const payload = {
        event: fields.event.value,
        pattern: fields.pattern.value.trim(),
        match_type: fields.matchType.value,
        channel_ids: parseChannelIds(fields.channelIds.value),
        enabled: Boolean(fields.enabled.checked),
        code: fields.code.value,
      };

      await apiRequest(`/api/script-triggers/${guildId}/${encodeURIComponent(name)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });

      if (!workspaceIsCurrent(guildId, generation)) return;
      if (originalName && originalName !== name) {
        await apiRequest(`/api/script-triggers/${guildId}/${encodeURIComponent(originalName)}`, {
          method: "DELETE",
        });
      }

      if (!workspaceIsCurrent(guildId, generation)) return;
      editingName = name;
      const refresh = fetchScripts();
      generation = loadGeneration;
      await refresh;
      if (!workspaceIsCurrent(guildId, generation)) return;
      setEditorStatus(`Saved script trigger "${name}".`);
    } catch (error) {
      if (!operationGuild || workspaceIsCurrent(operationGuild, generation)) setEditorStatus(error.message, true);
    }
  });

  list.addEventListener("click", async (event) => {
    const button = event.target.closest("button[data-action]");
    if (!button) {
      return;
    }

    const action = button.dataset.action;
    const name = button.dataset.name;
    if (!name) {
      return;
    }

    if (loadedGuildId !== guildSelect.value) return;
    if (action === "edit") {
      const entry = cachedScripts[name];
      if (entry) {
        loadIntoForm(name, entry);
      }
      return;
    }

    if (action === "delete") {
      const operationGuild = loadedGuildId;
      let generation = loadGeneration;
      try {
        const confirmed = window.confirm(`Delete "${name}"? This cannot be undone.`);
        if (!confirmed) {
          return;
        }

        const guildId = requireLoadedGuild();
        await apiRequest(`/api/script-triggers/${guildId}/${encodeURIComponent(name)}`, {
          method: "DELETE",
        });
        if (!workspaceIsCurrent(guildId, generation)) return;
        if (editingName === name) {
          resetForm();
        }
        const refresh = fetchScripts();
        generation = loadGeneration;
        await refresh;
        if (!workspaceIsCurrent(guildId, generation)) return;
        setEditorStatus(`Deleted script trigger "${name}".`);
      } catch (error) {
        if (workspaceIsCurrent(operationGuild, generation)) setEditorStatus(error.message, true);
      }
    }
  });

  resetFormBtn.addEventListener("click", () => {
    resetForm();
  });

  templateSelect.addEventListener("change", () => {
    const selected = templateLibrary[templateSelect.value];
    if (!selected) {
      return;
    }

    fields.event.value = selected.event;
    fields.matchType.value = selected.match_type;
    fields.pattern.value = selected.pattern;
    fields.code.value = selected.code;
    updateCodeLength();
  });

  searchInput.addEventListener("input", () => {
    renderList();
  });

  fields.code.addEventListener("input", () => {
    updateCodeLength();
  });

  resetForm();
  renderList();

  (async () => {
    setAuthenticatedView(false);
    setFormEnabled(false);

    const oauthResult = getOAuthResultFromHash();
    const oauthError = new URLSearchParams(window.location.hash.replace(/^#/, "")).get("oauth_error");
    if (oauthError) {
      setToken("");
      setSelectedGuild("");
      resetWorkspace();
      history.replaceState({}, document.title, oauthRedirectUri);
      setLoginStatus("Discord sign-in failed. Sign in again.", true);
      return;
    }

    if (oauthResult.accessToken) {
      setToken(oauthResult.accessToken);
      history.replaceState({}, document.title, oauthRedirectUri);
    }

    if (!getStoredToken()) {
      resetWorkspace();
      setLoginStatus("Sign in with Discord to begin.");
      return;
    }

    try {
      await fetchIdentity();
      setAuthenticatedView(true);
      await fetchManageableGuilds();
      if (guildSelect.value) {
        await fetchScripts();
        setFormEnabled(loadedGuildId === guildSelect.value);
      } else {
        setSessionStatus("Choose a server to load scripts.");
      }
    } catch (error) {
      setAuthenticatedView(false);
      setLoginStatus(error.message, true);
    }
  })();
});

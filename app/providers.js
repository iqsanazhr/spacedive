"use strict";

(() => {
  const bridge = window.spacediveBridge;

  const btnClosePref = document.getElementById("btnClosePref");
  const vaultChip = document.getElementById("vaultChip");
  const navOAuthDot = document.getElementById("navOAuthDot");
  const navKeysCount = document.getElementById("navKeysCount");
  const navModelsCount = document.getElementById("navModelsCount");
  const sidebarModelName = document.getElementById("sidebarModelName");
  const sidebarModelSpec = document.getElementById("sidebarModelSpec");

  const paneHeading = document.getElementById("paneHeading");
  const headerMeta = document.getElementById("headerMeta");
  const headerMetaText = document.getElementById("headerMetaText");

  const navButtons = Array.from(document.querySelectorAll(".nav-item[data-pane]"));
  const panes = {
    google: document.getElementById("paneGoogle"),
    keys: document.getElementById("paneKeys"),
    models: document.getElementById("paneModels"),
  };

  const oauthStatusText = document.getElementById("oauthStatusText");
  const btnOAuthLogin = document.getElementById("btnOAuthLogin");
  const btnOAuthVerify = document.getElementById("btnOAuthVerify");

  const geminiKeyStatus = document.getElementById("geminiKeyStatus");
  const openaiKeyStatus = document.getElementById("openaiKeyStatus");
  const inpGeminiKey = document.getElementById("inpGeminiKey");
  const inpOpenaiKey = document.getElementById("inpOpenaiKey");
  const inpOpenaiBase = document.getElementById("inpOpenaiBase");
  const btnToggleGemEye = document.getElementById("btnToggleGemEye");
  const btnToggleOaiEye = document.getElementById("btnToggleOaiEye");
  const btnClearGemini = document.getElementById("btnClearGemini");
  const btnClearOpenai = document.getElementById("btnClearOpenai");
  const btnGetGeminiKey = document.getElementById("btnGetGeminiKey");
  const btnSaveKeys = document.getElementById("btnSaveKeys");

  const vendorSegControl = document.getElementById("vendorSegControl");
  const vendorSegThumb = document.getElementById("vendorSegThumb");
  const vendorButtons = Array.from(document.querySelectorAll(".seg-btn[data-vendor]"));
  const inpCustomId = document.getElementById("inpCustomId");
  const inpCustomName = document.getElementById("inpCustomName");
  const btnAddCustom = document.getElementById("btnAddCustom");
  const customModelsList = document.getElementById("customModelsList");
  const savedModelsMeta = document.getElementById("savedModelsMeta");
  const prefToast = document.getElementById("prefToast");

  let toastTimer = 0;
  let activePane = "keys";
  let selectedVendor = "gemini";
  let lastSnapshot = null;
  let activeModelSpec = "";

  const PANE_TITLES = {
    google: "Google Ultra",
    keys: "API Keys",
    models: "Custom Models",
  };

  function showToast(msg) {
    if (!prefToast) return;
    prefToast.textContent = msg;
    prefToast.classList.add("show");
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
      prefToast.classList.remove("show");
    }, 2200);
  }

  /* Emil Design Eng: blur-masked state label swap so transitions never feel jarring */
  function swapButtonLabel(btn, nextText, restoreAfterMs = 0) {
    if (!btn) return;
    const lbl = btn.querySelector(".btn-label");
    if (!lbl) {
      btn.textContent = nextText;
      return;
    }
    const origText = lbl.dataset.origText || lbl.textContent;
    if (!lbl.dataset.origText) lbl.dataset.origText = origText;
    lbl.classList.add("is-swapping");
    setTimeout(() => {
      lbl.textContent = nextText;
      lbl.classList.remove("is-swapping");
    }, 95);
    if (restoreAfterMs > 0) {
      setTimeout(() => {
        lbl.classList.add("is-swapping");
        setTimeout(() => {
          lbl.textContent = origText;
          lbl.classList.remove("is-swapping");
        }, 95);
      }, restoreAfterMs);
    }
  }

  function applyTheme(light) {
    document.body.classList.toggle("dark-theme", !light);
  }

  function formatFriendlyModelName(spec, customList) {
    const raw = String(spec || "").trim();
    if (!raw) return "Auto Smart";
    if (Array.isArray(customList)) {
      const hit = customList.find((m) => String(m.spec || "").toLowerCase() === raw.toLowerCase());
      if (hit && hit.name) return hit.name;
    }
    const tail = raw.includes(":") ? raw.split(":").slice(1).join(":") : raw;
    return tail
      .replace(/[-_]+/g, " ")
      .replace(/\b\w/g, (ch) => ch.toUpperCase());
  }

  function syncHeaderMeta() {
    if (!paneHeading || !headerMeta || !headerMetaText) return;
    paneHeading.textContent = PANE_TITLES[activePane] || "Providers";
    const data = lastSnapshot;
    if (activePane === "google") {
      const ok = Boolean(data && data.oauth && data.oauth.installed && data.oauth.signedIn);
      headerMeta.classList.toggle("warn", !ok);
      headerMetaText.textContent = ok
        ? "Connected (Ultra)"
        : data && data.oauth && data.oauth.installed
        ? "Sign in required"
        : "CLI not installed";
    } else if (activePane === "keys") {
      const dpapi = Boolean(data && data.dpapiAvailable);
      headerMeta.classList.toggle("warn", !dpapi);
      headerMetaText.textContent = dpapi ? "DPAPI Encrypted" : "Local Config";
    } else {
      const n = data && Array.isArray(data.customModels) ? data.customModels.length : 0;
      headerMeta.classList.remove("warn");
      headerMetaText.textContent = `${n} ${n === 1 ? "model" : "models"} saved`;
    }
  }

  function switchPane(paneId, instant = false) {
    if (!panes[paneId] || paneId === activePane) return;
    activePane = paneId;

    navButtons.forEach((btn) => {
      const isAct = btn.dataset.pane === paneId;
      btn.classList.toggle("active", isAct);
      btn.setAttribute("aria-selected", isAct ? "true" : "false");
    });

    Object.entries(panes).forEach(([id, el]) => {
      if (!el) return;
      if (id === paneId) {
        el.dataset.instant = instant ? "true" : "false";
        el.classList.add("is-active");
        if (!instant) {
          el.classList.add("is-entering");
          requestAnimationFrame(() => {
            requestAnimationFrame(() => {
              el.classList.remove("is-entering");
            });
          });
        } else {
          el.classList.remove("is-entering");
        }
      } else {
        el.classList.remove("is-active", "is-entering");
      }
    });

    syncHeaderMeta();
  }

  function setVendor(vendor, idx) {
    selectedVendor = vendor;
    vendorButtons.forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.vendor === vendor);
    });
    if (vendorSegThumb) {
      const safeIdx = Number.isFinite(idx) ? idx : 1;
      vendorSegThumb.style.transform = `translateX(${safeIdx * 100}%)`;
    }
    if (inpCustomId) {
      const placeholders = {
        "google-oauth": "gemini-4-helium-minimal",
        gemini: "gemini-2.5-pro",
        openai: "gpt-5.4-mini",
        anthropic: "claude-sonnet-4-5",
        ollama: "qwen2.5-vl:7b",
      };
      inpCustomId.placeholder = placeholders[vendor] || "model-id";
    }
  }

  function renderSnapshot(data) {
    if (!data) return;
    lastSnapshot = data;
    applyTheme(data.lightTheme !== false);
    activeModelSpec = data.modelProvider || "";

    const customList = Array.isArray(data.customModels) ? data.customModels : [];

    if (vaultChip) {
      vaultChip.textContent = data.dpapiAvailable ? "DPAPI Encrypted" : "Local Config";
    }

    if (sidebarModelName && sidebarModelSpec) {
      sidebarModelName.textContent = formatFriendlyModelName(activeModelSpec, customList);
      sidebarModelSpec.textContent = activeModelSpec || "auto";
    }

    if (data.oauth) {
      const ok = Boolean(data.oauth.installed && data.oauth.signedIn);
      if (navOAuthDot) navOAuthDot.classList.toggle("warn", !ok);
      if (oauthStatusText) {
        oauthStatusText.textContent = ok
          ? "Connected · Ultra session active"
          : data.oauth.installed
          ? "Session expired · Sign in to reconnect"
          : "Antigravity CLI not detected on this PC";
      }
      if (btnOAuthLogin) {
        const lbl = btnOAuthLogin.querySelector(".btn-label");
        if (lbl) lbl.textContent = ok ? "Reconnect Account" : "Sign In with Google";
      }
    }

    if (data.keys) {
      const setCount = (data.keys.geminiSet ? 1 : 0) + (data.keys.openaiSet ? 1 : 0);
      if (navKeysCount) navKeysCount.textContent = `${setCount}/2`;

      if (geminiKeyStatus) {
        geminiKeyStatus.classList.toggle("is-set", Boolean(data.keys.geminiSet));
        geminiKeyStatus.textContent = data.keys.geminiSet
          ? `${data.keys.geminiPreview} · ${data.keys.geminiSource}`
          : "Not configured";
      }
      if (btnClearGemini) btnClearGemini.disabled = !data.keys.geminiSet;

      if (openaiKeyStatus) {
        openaiKeyStatus.classList.toggle("is-set", Boolean(data.keys.openaiSet));
        openaiKeyStatus.textContent = data.keys.openaiSet
          ? `${data.keys.openaiPreview} · ${data.keys.openaiSource}`
          : "Not configured";
      }
      if (btnClearOpenai) btnClearOpenai.disabled = !data.keys.openaiSet;

      if (inpOpenaiBase && document.activeElement !== inpOpenaiBase) {
        inpOpenaiBase.value = data.keys.openaiBaseUrl || "";
      }
    }

    if (navModelsCount) navModelsCount.textContent = String(customList.length);
    if (savedModelsMeta) {
      savedModelsMeta.textContent = `${customList.length} configured`;
    }

    renderCustomModels(customList);
    syncHeaderMeta();
  }

  function renderCustomModels(list) {
    if (!customModelsList) return;
    customModelsList.innerHTML = "";
    if (!list.length) {
      const emp = document.createElement("div");
      emp.className = "custom-empty";
      emp.textContent = "No custom models added yet. Add any provider model ID above.";
      customModelsList.appendChild(emp);
      return;
    }

    list.forEach((m) => {
      const row = document.createElement("div");
      row.className = "custom-row";

      const meta = document.createElement("div");
      meta.className = "custom-meta";
      const nm = document.createElement("span");
      nm.className = "custom-name";
      nm.textContent = m.name || m.spec;
      const sp = document.createElement("span");
      sp.className = "custom-spec";
      sp.textContent = m.spec;
      meta.appendChild(nm);
      meta.appendChild(sp);

      const acts = document.createElement("div");
      acts.className = "custom-acts";

      const isCurrent = activeModelSpec.toLowerCase() === String(m.spec || "").toLowerCase();
      if (isCurrent) {
        const activeTag = document.createElement("span");
        activeTag.className = "active-tag";
        activeTag.textContent = "✓ Active";
        acts.appendChild(activeTag);
      } else {
        const useBtn = document.createElement("button");
        useBtn.type = "button";
        useBtn.className = "row-use-btn";
        useBtn.textContent = "Use";
        useBtn.addEventListener("click", async () => {
          if (!bridge || !bridge.invokeProviders) return;
          const res = await bridge.invokeProviders("select_model", { spec: m.spec });
          if (res && res.ok) {
            renderSnapshot(res.data);
            showToast(`Active model: ${m.name || m.spec}`);
          }
        });
        acts.appendChild(useBtn);
      }

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "row-del-btn";
      delBtn.title = "Remove custom model";
      delBtn.setAttribute("aria-label", `Remove ${m.name || m.spec}`);
      delBtn.innerHTML = `<svg width="11" height="11" viewBox="0 0 12 12" fill="none"><path d="M2.5 2.5L9.5 9.5M9.5 2.5L2.5 9.5" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg>`;
      delBtn.addEventListener("click", async () => {
        if (!bridge || !bridge.invokeProviders) return;
        const res = await bridge.invokeProviders("remove_custom_model", { spec: m.spec });
        if (res && res.ok) {
          renderSnapshot(res.data);
          showToast("Custom model removed");
        }
      });

      acts.appendChild(delBtn);
      row.appendChild(meta);
      row.appendChild(acts);
      customModelsList.appendChild(row);
    });
  }

  async function refresh(probeOAuth = false) {
    if (!bridge || !bridge.invokeProviders) return;
    const res = await bridge.invokeProviders(probeOAuth ? "check_oauth" : "get_snapshot", { probeOAuth });
    if (res && res.ok && res.data) {
      renderSnapshot(res.data);
    }
  }

  /* Sidebar Click Navigation */
  navButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
      switchPane(btn.dataset.pane, false);
    });
  });

  /* Keyboard Navigation (0ms instant per Emil Design Eng Decision Framework!) */
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (bridge && bridge.invokeProviders) bridge.invokeProviders("close_window");
      else window.close();
      return;
    }
    const tag = document.activeElement && document.activeElement.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA") return;
    if (e.key === "1") switchPane("google", true);
    else if (e.key === "2") switchPane("keys", true);
    else if (e.key === "3") switchPane("models", true);
  });

  /* Segmented Control Provider Picker */
  if (vendorSegControl) {
    vendorButtons.forEach((btn) => {
      btn.addEventListener("click", () => {
        setVendor(btn.dataset.vendor || "gemini", Number(btn.dataset.idx || 0));
      });
    });
  }

  if (btnClosePref) {
    btnClosePref.addEventListener("click", () => {
      if (bridge && bridge.invokeProviders) bridge.invokeProviders("close_window");
      else window.close();
    });
  }

  if (btnOAuthLogin) {
    btnOAuthLogin.addEventListener("click", async () => {
      if (!bridge || !bridge.invokeProviders) return;
      const res = await bridge.invokeProviders("login_oauth");
      if (res && res.ok) {
        showToast("Google OAuth opened in browser — click Verify once signed in");
      } else {
        showToast((res && res.error) || "Failed to launch Google OAuth");
      }
    });
  }

  if (btnOAuthVerify) {
    btnOAuthVerify.addEventListener("click", async () => {
      swapButtonLabel(btnOAuthVerify, "Checking…");
      await refresh(true);
      swapButtonLabel(btnOAuthVerify, "Verified ✓", 1500);
      showToast("Google OAuth status refreshed");
    });
  }

  if (btnToggleGemEye && inpGeminiKey) {
    btnToggleGemEye.addEventListener("click", () => {
      const showing = inpGeminiKey.type === "password";
      inpGeminiKey.type = showing ? "text" : "password";
      btnToggleGemEye.setAttribute("aria-pressed", showing ? "true" : "false");
    });
  }
  if (btnToggleOaiEye && inpOpenaiKey) {
    btnToggleOaiEye.addEventListener("click", () => {
      const showing = inpOpenaiKey.type === "password";
      inpOpenaiKey.type = showing ? "text" : "password";
      btnToggleOaiEye.setAttribute("aria-pressed", showing ? "true" : "false");
    });
  }

  function bindEnterAction(inputEl, buttonEl) {
    if (!inputEl || !buttonEl) return;
    inputEl.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        buttonEl.click();
      }
    });
  }
  bindEnterAction(inpGeminiKey, btnSaveKeys);
  bindEnterAction(inpOpenaiKey, btnSaveKeys);
  bindEnterAction(inpOpenaiBase, btnSaveKeys);
  bindEnterAction(inpCustomId, btnAddCustom);
  bindEnterAction(inpCustomName, btnAddCustom);

  if (btnSaveKeys) {
    btnSaveKeys.addEventListener("click", async () => {
      if (!bridge || !bridge.invokeProviders) return;
      const payload = {
        geminiApiKey: inpGeminiKey ? inpGeminiKey.value.trim() : "",
        openaiApiKey: inpOpenaiKey ? inpOpenaiKey.value.trim() : "",
        openaiBaseUrl: inpOpenaiBase ? inpOpenaiBase.value.trim() : "",
      };
      const res = await bridge.invokeProviders("save_keys", payload);
      if (res && res.ok) {
        if (inpGeminiKey) inpGeminiKey.value = "";
        if (inpOpenaiKey) inpOpenaiKey.value = "";
        renderSnapshot(res.data);
        swapButtonLabel(btnSaveKeys, "Saved ✓", 1600);
        const dpapiOk = Boolean(res.data && res.data.dpapiAvailable);
        showToast(dpapiOk ? "API keys encrypted in local DPAPI vault" : "API keys saved to local config");
      } else {
        showToast((res && res.error) || "Failed to save keys");
      }
    });
  }

  if (btnClearGemini) {
    btnClearGemini.addEventListener("click", async () => {
      if (!bridge || !bridge.invokeProviders) return;
      const res = await bridge.invokeProviders("save_keys", { clearGemini: true });
      if (res && res.ok) {
        if (inpGeminiKey) inpGeminiKey.value = "";
        renderSnapshot(res.data);
        showToast("Gemini API key cleared");
      }
    });
  }

  if (btnClearOpenai) {
    btnClearOpenai.addEventListener("click", async () => {
      if (!bridge || !bridge.invokeProviders) return;
      const res = await bridge.invokeProviders("save_keys", { clearOpenai: true });
      if (res && res.ok) {
        if (inpOpenaiKey) inpOpenaiKey.value = "";
        renderSnapshot(res.data);
        showToast("OpenAI/OmniAI key cleared");
      }
    });
  }

  if (btnGetGeminiKey) {
    btnGetGeminiKey.addEventListener("click", () => {
      if (bridge && bridge.invokeProviders) {
        bridge.invokeProviders("open_external", { url: "https://aistudio.google.com/apikey" });
      }
    });
  }

  if (btnAddCustom) {
    btnAddCustom.addEventListener("click", async () => {
      if (!bridge || !bridge.invokeProviders) return;
      const vendor = selectedVendor || "gemini";
      const modelId = inpCustomId ? inpCustomId.value.trim() : "";
      const name = inpCustomName ? inpCustomName.value.trim() : "";
      if (!modelId) {
        showToast("Enter a Model ID first");
        if (inpCustomId) inpCustomId.focus();
        return;
      }
      const res = await bridge.invokeProviders("add_custom_model", { vendor, modelId, name });
      if (res && res.ok) {
        if (inpCustomId) inpCustomId.value = "";
        if (inpCustomName) inpCustomName.value = "";
        renderSnapshot(res.data);
        swapButtonLabel(btnAddCustom, "Added ✓", 1400);
        showToast(`Added "${name || modelId}" to AI Model menu`);
      } else {
        showToast((res && res.error) || "Failed to add custom model");
      }
    });
  }

  if (bridge && bridge.onState) {
    bridge.onState((cfg) => {
      if (cfg && typeof cfg.lightTheme === "boolean") applyTheme(cfg.lightTheme);
      if (cfg && typeof cfg.modelProvider === "string") {
        activeModelSpec = cfg.modelProvider;
        if (lastSnapshot) {
          lastSnapshot.modelProvider = cfg.modelProvider;
          renderSnapshot(lastSnapshot);
        }
      }
      if (cfg && Array.isArray(cfg.customModels) && lastSnapshot) {
        lastSnapshot.customModels = cfg.customModels;
        renderSnapshot(lastSnapshot);
      }
    });
  }

  /* Expose hook for Playwright visual showcase verification */
  window.__spacediveSwitchPane = (id) => switchPane(id, true);

  setVendor("gemini", 1);
  refresh(false);
})();

(() => {
  const previewTimers = new WeakMap();
  const previewSeq = new WeakMap();

  function cnDate(value) {
    const shifted = new Date(new Date(value).getTime() + 8 * 3600 * 1000);
    return shifted.toISOString().slice(0, 10);
  }

  function node(tag, className, textContent) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (textContent !== undefined) element.textContent = textContent;
    return element;
  }

  function showPreviewError(box, message) {
    box.replaceChildren(node("p", "sub-warning", message));
    box.dataset.state = "error";
  }

  function renderPreview(box, quote) {
    box.replaceChildren();
    box.dataset.state = "ready";

    const head = node("div", "sub-preview-head");
    head.append(
      node("span", "sub-state " + (quote.mode === "immediate_reset" ? "warn" : "ok"), quote.mode_label),
      node("strong", "", quote.summary)
    );
    box.append(head);

    const metrics = node("div", "sub-metrics");
    const addMetric = (label, value) => {
      const item = node("div", "sub-metric");
      item.append(node("span", "", label), node("strong", "", value));
      metrics.append(item);
    };
    addMetric("当前到期日", quote.chain_end_before ? cnDate(quote.chain_end_before) : "未开通");
    addMetric("办理后到期日", quote.chain_end_after ? cnDate(quote.chain_end_after) : "—");
    addMetric("剩余有效天数", quote.remaining_before_days + " → " + quote.remaining_after_days + " 天");
    box.append(metrics);

    if (quote.reason) box.append(node("p", "sub-reason", quote.reason));

    const gained = quote.gained || [];
    const lost = quote.lost || [];
    if (gained.length || lost.length) {
      const diff = node("div", "sub-diff");
      gained.forEach((item) => diff.append(node("span", "diff-chip gain", "+ " + item)));
      lost.forEach((item) => diff.append(node("span", "diff-chip loss", "− " + item)));
      box.append(diff);
    }
    (quote.warnings || []).forEach((item) => box.append(node("p", "sub-warning", "⚠ " + item)));
    (quote.notes || []).forEach((item) => box.append(node("p", "sub-note", item)));
  }

  function applyAllowedModes(form, quote) {
    const grid = form.querySelector("[data-mode-grid]");
    if (!grid) return false;
    const allowed = new Map((quote.allowed_modes || []).map((item) => [item.value, item]));
    grid.querySelectorAll("[data-mode]").forEach((card) => {
      const info = allowed.get(card.dataset.mode);
      card.hidden = !info;
      if (!info) return;
      card.classList.toggle("danger", Boolean(info.danger));
      const label = card.querySelector("[data-mode-label]");
      const hint = card.querySelector("[data-mode-hint]");
      if (label) label.textContent = info.label;
      if (hint) hint.textContent = info.hint;
    });
    let checked = grid.querySelector("input[name=mode]:checked");
    let reset = false;
    if (!checked || checked.closest("[data-mode]").hidden) {
      const fallback = grid.querySelector("[data-mode]:not([hidden]) input[name=mode]");
      if (fallback) {
        fallback.checked = true;
        checked = fallback;
        reset = true;
      }
    }
    grid.querySelectorAll("[data-mode]").forEach((card) => {
      const input = card.querySelector("input[name=mode]");
      card.classList.toggle("is-checked", Boolean(input && input.checked));
    });
    return reset;
  }

  async function refreshPreview(form) {
    const box = form.querySelector("[data-sub-preview]");
    if (!box) return;
    const params = new URLSearchParams();
    params.set("plan_id", form.querySelector("[name=plan_id]").value);
    const daysInput = form.querySelector("[data-days-input]");
    params.set("days", daysInput ? daysInput.value : "365");
    const checked = form.querySelector("input[name=mode]:checked");
    params.set("mode", checked ? checked.value : "auto");
    const seq = (previewSeq.get(form) || 0) + 1;
    previewSeq.set(form, seq);
    box.dataset.state = "loading";
    try {
      const response = await fetch(form.dataset.previewUrl, {
        method: "POST",
        body: params,
        credentials: "same-origin",
        headers: { Accept: "application/json" },
      });
      const payload = await response.json().catch(() => ({ ok: false, error: "服务端返回了无法识别的结果" }));
      if (previewSeq.get(form) !== seq) return;
      if (!payload.ok) {
        showPreviewError(box, payload.error || "预览失败，请检查输入的套餐与天数");
        return;
      }
      if (applyAllowedModes(form, payload.quote)) {
        await refreshPreview(form);
        return;
      }
      renderPreview(box, payload.quote);
    } catch (error) {
      if (previewSeq.get(form) !== seq) return;
      showPreviewError(box, "无法获取预览，请检查网络后重试；仍可直接提交，由服务端重新校验。");
    }
  }

  function schedulePreview(form, delay = 180) {
    window.clearTimeout(previewTimers.get(form));
    previewTimers.set(
      form,
      window.setTimeout(() => refreshPreview(form), delay)
    );
  }

  function syncDayChips(form) {
    const input = form.querySelector("[data-days-input]");
    form.querySelectorAll("[data-days]").forEach((chip) => {
      chip.classList.toggle("active", Boolean(input) && chip.dataset.days === input.value);
    });
  }

  async function copyText(text, button) {
    let ok = false;
    try {
      if (navigator.clipboard && window.isSecureContext) {
        await navigator.clipboard.writeText(text);
        ok = true;
      }
    } catch (error) {
      ok = false;
    }
    if (!ok) {
      const scratch = document.createElement("textarea");
      scratch.value = text;
      scratch.setAttribute("readonly", "");
      scratch.className = "sr-only";
      document.body.append(scratch);
      scratch.select();
      try {
        ok = document.execCommand("copy");
      } catch (error) {
        ok = false;
      }
      scratch.remove();
    }
    if (!button.dataset.originalLabel) button.dataset.originalLabel = button.textContent;
    button.textContent = ok ? "已复制" : "复制失败";
    window.clearTimeout(Number(button.dataset.copyTimer || 0));
    button.dataset.copyTimer = String(window.setTimeout(() => {
      button.textContent = button.dataset.originalLabel;
    }, 1600));
  }

  document.addEventListener("click", (event) => {
    const chip = event.target.closest("[data-days]");
    if (chip) {
      const form = chip.closest("[data-sub-form]");
      const input = form?.querySelector("[data-days-input]");
      if (form && input) {
        input.value = chip.dataset.days;
        syncDayChips(form);
        schedulePreview(form, 0);
      }
      return;
    }
    const reveal = event.target.closest("[data-reveal]");
    if (reveal) {
      const input = document.getElementById(reveal.dataset.reveal);
      if (input) {
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        reveal.textContent = show ? "隐藏" : "显示";
        reveal.setAttribute("aria-pressed", String(show));
      }
      return;
    }
    const copier = event.target.closest("[data-copy-target]");
    if (copier) {
      const source = document.getElementById(copier.dataset.copyTarget);
      if (source) copyText(source.textContent.trim(), copier);
      return;
    }
    const opener = event.target.closest("[data-open]");
    if (opener) {
      const dialog = document.getElementById(opener.dataset.open);
      dialog?.showModal();
      const subForm = dialog?.querySelector("[data-sub-form]");
      if (subForm) {
        dialog.querySelector("[data-plan-select]")?.focus();
        syncDayChips(subForm);
        schedulePreview(subForm, 0);
      } else {
        dialog?.querySelector("input:not([type=hidden]), textarea")?.focus();
      }
    }
    const closer = event.target.closest("[data-close]");
    if (closer) {
      event.preventDefault();
      closer.closest("dialog")?.close();
    }
    const navToggle = event.target.closest("[data-nav-toggle]");
    if (navToggle) {
      const sidebar = document.getElementById("admin-sidebar");
      const open = sidebar.classList.toggle("nav-open");
      navToggle.setAttribute("aria-expanded", String(open));
      navToggle.textContent = open ? "收起" : "菜单";
    }
  });

  function handleSubInput(event) {
    const target = event.target;
    if (!(target instanceof HTMLElement)) return;
    const form = target.closest("[data-sub-form]");
    if (!form) return;
    if (target.matches("[data-days-input]")) syncDayChips(form);
    if (target.matches("[data-days-input], [data-plan-select], input[name=mode]")) schedulePreview(form);
  }
  document.addEventListener("input", handleSubInput);
  document.addEventListener("change", handleSubInput);

  document.addEventListener("submit", (event) => {
    const form = event.target;
    if (form.matches("form[data-confirm]") && !window.confirm(form.dataset.confirm)) {
      event.preventDefault();
      return;
    }
    const submitter = event.submitter instanceof HTMLButtonElement ? event.submitter : null;
    const button = submitter && !submitter.disabled
      ? submitter
      : form.querySelector("button[type=submit]:not([disabled]), button:not([type]):not([disabled])");
    if (button && !form.matches("[data-no-pending]")) {
      button.disabled = true;
      button.dataset.originalText = button.textContent;
      button.textContent = "正在处理…";
      button.setAttribute("aria-busy", "true");
      window.setTimeout(() => {
        button.disabled = false;
        button.textContent = button.dataset.originalText;
        button.removeAttribute("aria-busy");
      }, 15000);
    }
  });

  document.querySelectorAll("dialog").forEach((dialog) => {
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) {
        const box = dialog.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
      }
    });
  });
})();

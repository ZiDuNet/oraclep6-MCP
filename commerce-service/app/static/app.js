document.addEventListener("click", (event) => {
  const opener = event.target.closest("[data-open]");
  if (opener) {
    const dialog = document.getElementById(opener.dataset.open);
    dialog?.showModal();
    dialog?.querySelector("input:not([type=hidden]), textarea")?.focus();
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
document.addEventListener("submit", (event) => {
  const form = event.target;
  if (form.matches("form[data-confirm]") && !window.confirm(form.dataset.confirm)) {
    event.preventDefault();
    return;
  }
  const button = form.querySelector("button[type=submit]:not([disabled]), button:not([type]):not([disabled])");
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

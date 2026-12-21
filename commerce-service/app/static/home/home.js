(function () {
  "use strict";

  var data = window.PRIMAPILOT_DATA || { tools: [], skills: [] };
  var tones = ["tone-blue", "tone-teal", "tone-violet", "tone-amber"];

  function createCard(item, index, kind) {
    var el = document.createElement("article");
    el.className = (kind === "tool" ? "tool-card" : "skill-card") + " " + tones[index % tones.length];
    el.dataset.group = item.group;
    el.dataset.search = [item.name, item.group, item.slug || ""].join(" ").toLowerCase();

    var head = document.createElement("div");
    head.className = "card-head";
    var number = document.createElement("span");
    number.textContent = String(index + 1).padStart(2, "0");
    var dot = document.createElement("i");
    head.append(number, dot);

    var title = document.createElement("h3");
    title.textContent = item.name;
    var group = document.createElement("p");
    group.textContent = item.group;
    el.append(head, title, group);
    return el;
  }

  function setupBrowser(config) {
    var items = data[config.kind + "s"] || [];
    var grid = document.getElementById(config.grid);
    var search = document.getElementById(config.search);
    var filters = document.getElementById(config.filters);
    var count = document.getElementById(config.count);
    var empty = document.getElementById(config.empty);
    if (!grid || !search || !filters || !count || !empty) return;

    var cards = [];
    items.forEach(function (item, index) {
      var card = createCard(item, index, config.kind);
      grid.appendChild(card);
      cards.push(card);
    });

    var active = "全部";
    var groups = ["全部"];
    cards.forEach(function (card) {
      if (groups.indexOf(card.dataset.group) === -1) groups.push(card.dataset.group);
    });

    groups.forEach(function (group) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "chip" + (group === "全部" ? " active" : "");
      button.textContent = group;
      button.setAttribute("aria-pressed", group === "全部" ? "true" : "false");
      button.addEventListener("click", function () {
        active = group;
        Array.prototype.forEach.call(filters.children, function (child) {
          var selected = child === button;
          child.classList.toggle("active", selected);
          child.setAttribute("aria-pressed", selected ? "true" : "false");
        });
        update();
      });
      filters.appendChild(button);
    });

    function update() {
      var query = search.value.trim().toLowerCase();
      var shown = 0;
      cards.forEach(function (card) {
        var matchGroup = active === "全部" || card.dataset.group === active;
        var matchSearch = !query || card.dataset.search.indexOf(query) !== -1;
        var visible = matchGroup && matchSearch;
        card.hidden = !visible;
        if (visible) shown += 1;
      });
      count.textContent = shown + " / " + cards.length;
      empty.hidden = shown !== 0;
    }

    search.addEventListener("input", update);
    update();
  }

  setupBrowser({ kind: "tool", grid: "toolGrid", search: "toolSearch", filters: "toolFilters", count: "toolCount", empty: "toolEmpty" });
  setupBrowser({ kind: "skill", grid: "skillGrid", search: "skillSearch", filters: "skillFilters", count: "skillCount", empty: "skillEmpty" });

  var menu = document.querySelector(".menu-btn");
  var nav = document.getElementById("home-nav");
  if (menu && nav) {
    function setMenu(open) {
      nav.classList.toggle("open", open);
      menu.setAttribute("aria-expanded", open ? "true" : "false");
      menu.setAttribute("aria-label", open ? "关闭导航" : "打开导航");
    }
    menu.addEventListener("click", function () {
      setMenu(!nav.classList.contains("open"));
    });
    Array.prototype.forEach.call(nav.querySelectorAll("a"), function (link) {
      link.addEventListener("click", function () {
        setMenu(false);
      });
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && nav.classList.contains("open")) {
        setMenu(false);
        menu.focus();
      }
    });
  }

  var video = document.getElementById("demoVideo");
  var videoShell = document.querySelector(".video-shell");
  var play = document.getElementById("videoPlay");
  if (video && videoShell && play) {
    play.addEventListener("click", function () {
      videoShell.classList.add("playing");
      var result = video.play();
      if (result && typeof result.catch === "function") {
        result.catch(function () {
          videoShell.classList.remove("playing");
        });
      }
    });
    video.addEventListener("ended", function () {
      videoShell.classList.remove("playing");
    });
  }
})();

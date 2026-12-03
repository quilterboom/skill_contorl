// 控制台交互：表单确认、侧边栏、时钟、轻提示、自动刷新。
(function () {
  "use strict";

  // 顶栏时钟
  var clock = document.getElementById("clock");
  function tickClock() {
    if (!clock) return;
    var d = new Date();
    clock.textContent = [d.getHours(), d.getMinutes(), d.getSeconds()]
      .map(function (n) { return String(n).padStart(2, "0"); }).join(":");
  }
  tickClock();
  setInterval(tickClock, 1000);

  // 移动端侧边栏
  var menuBtn = document.getElementById("menuBtn");
  if (menuBtn) {
    menuBtn.addEventListener("click", function () {
      document.body.classList.toggle("sidebar-open");
    });
  }

  // 删除等危险操作的二次确认
  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (!window.confirm(form.getAttribute("data-confirm"))) event.preventDefault();
    });
  });

  // 执行详情页自动刷新
  var autoRefresh = document.querySelector("[data-auto-refresh]");
  if (autoRefresh && autoRefresh.getAttribute("data-auto-refresh") === "1") {
    setTimeout(function () { window.location.reload(); }, 5000);
  }

  // 轻提示
  var toastTimer = null;
  function toast(message, isError) {
    var el = document.getElementById("toast");
    if (!el) {
      el = document.createElement("div");
      el.id = "toast";
      el.className = "toast";
      el.innerHTML = '<svg class="icon"><use href="#i-check"/></svg><span></span>';
      document.body.appendChild(el);
    }
    el.classList.toggle("error", !!isError);
    el.querySelector("use").setAttribute("href", isError ? "#i-alert" : "#i-check");
    el.querySelector("span").textContent = message;
    el.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { el.classList.remove("show"); }, 3200);
  }

  // 手动触发任务
  window.skillCtrlManualRun = function (skillId) {
    fetch("/api/tasks/manual/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skill_id: skillId, params: {} })
    }).then(function (r) { return r.json(); }).then(function (data) {
      if (data.ok) {
        toast("任务已创建");
        setTimeout(function () { window.location.href = "/tasks/"; }, 600);
      } else {
        toast("创建失败：" + (data.error || "未知错误"), true);
      }
    }).catch(function (err) {
      toast("请求失败：" + err, true);
    });
  };

  // ---------- 文件夹选择器（Runner 根目录） ----------
  var modal = document.getElementById("folderPicker");
  if (modal) {
    var listEl = document.getElementById("pickerList");
    var pathEl = document.getElementById("pickerPath");
    var currentEl = document.getElementById("pickerCurrent");
    var upBtn = document.getElementById("pickerUp");
    var confirmBtn = document.getElementById("pickerConfirm");
    var targetId = null;
    var pickerMode = "single";
    var state = { current: "", parent: null, dirs: [] };

    function appendRoot(path) {
      var target = document.getElementById("skills_roots");
      if (!target) return;
      var lines = target.value.split(/\r?\n/).map(function (s) { return s.trim(); }).filter(Boolean);
      if (lines.indexOf(path) === -1) lines.push(path);
      target.value = lines.join("\n");
      toast("已添加：" + path);
    }

    function renderList() {
      listEl.innerHTML = "";
      if (!state.dirs.length) {
        var empty = document.createElement("div");
        empty.className = "picker-empty";
        empty.textContent = "这里没有子文件夹";
        listEl.appendChild(empty);
      }
      state.dirs.forEach(function (dir) {
        var row = document.createElement("div");
        row.className = "picker-row";
        var icon = document.createElement("span");
        icon.innerHTML = '<svg class="icon"><use href="#i-folder"/></svg>';
        var name = document.createElement("span");
        name.className = "name";
        name.textContent = dir.name;
        var full = document.createElement("span");
        full.className = "full";
        full.textContent = dir.path;
        var pick = document.createElement("button");
        pick.type = "button";
        pick.className = "btn small pick";
        pick.textContent = "选择";
        row.appendChild(icon);
        row.appendChild(name);
        row.appendChild(full);
        row.appendChild(pick);
        row.addEventListener("click", function () { loadDir(dir.path); });
        pick.addEventListener("click", function (event) {
          event.stopPropagation();
          applyPath(dir.path);
        });
        listEl.appendChild(row);
      });
      currentEl.textContent = state.current ? "当前目录：" + state.current : "当前位置：控制端根目录（点击文件夹进入）";
      pathEl.value = state.current;
      upBtn.disabled = !state.parent;
    }

    function loadDir(path) {
      listEl.innerHTML = '<div class="picker-loading">加载中…</div>';
      fetch("/api/fs/dirs/?path=" + encodeURIComponent(path || ""))
        .then(function (r) { return r.json(); })
        .then(function (data) {
          if (!data.ok) throw new Error(data.error || "读取目录失败");
          state = { current: data.current || "", parent: data.parent, dirs: data.dirs || [] };
          renderList();
        })
        .catch(function (err) {
          listEl.innerHTML = '<div class="picker-empty">读取失败：' + String(err.message || err) + '</div>';
          toast("读取目录失败：" + err, true);
        });
    }

    function applyPath(path) {
      var target = document.getElementById(targetId);
      if (!target) return;
      if (pickerMode === "append") {
        var lines = target.value.split(/\r?\n/).map(function (s) { return s.trim(); }).filter(Boolean);
        if (lines.indexOf(path) === -1) lines.push(path);
        target.value = lines.join("\n");
      } else {
        target.value = path;
      }
      modal.hidden = true;
      toast("已选择：" + path);
    }

    document.querySelectorAll("[data-folder-picker]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        targetId = btn.getAttribute("data-folder-picker");
        pickerMode = btn.getAttribute("data-picker-mode") || "single";
        var target = document.getElementById(targetId);
        var initial = target ? target.value.split(/\r?\n/)[0].trim() : "";
        modal.hidden = false;
        loadDir(initial);
      });
    });
    document.querySelectorAll("[data-picker-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { modal.hidden = true; });
    });
    modal.addEventListener("click", function (event) {
      if (event.target === modal) modal.hidden = true;
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !modal.hidden) modal.hidden = true;
    });
    upBtn.addEventListener("click", function () { if (state.parent) loadDir(state.parent); });
    pathEl.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); loadDir(pathEl.value.trim()); }
    });
    document.getElementById("pickerGo").addEventListener("click", function () {
      loadDir(pathEl.value.trim());
    });
    confirmBtn.addEventListener("click", function () {
      if (!state.current) {
        toast("请先点进一个文件夹", true);
        return;
      }
      applyPath(state.current);
    });
    document.querySelectorAll("[data-picker-root]").forEach(function (chip) {
      chip.addEventListener("click", function () { loadDir(chip.getAttribute("data-picker-root")); });
    });
    document.querySelectorAll("[data-root]").forEach(function (chip) {
      chip.addEventListener("click", function () { appendRoot(chip.getAttribute("data-root")); });
    });
  }
})();

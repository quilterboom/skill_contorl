// 轻量前端脚本：表单确认、定时刷新、手动触发。
(function () {
  "use strict";

  function confirmPost(form, message) {
    if (!form) return;
    form.addEventListener("submit", function (event) {
      if (message && !window.confirm(message)) event.preventDefault();
    });
  }

  document.querySelectorAll("form[data-confirm]").forEach(function (form) {
    confirmPost(form, form.getAttribute("data-confirm"));
  });

  // 执行详情页自动刷新
  var autoRefresh = document.querySelector("[data-auto-refresh]");
  if (autoRefresh && autoRefresh.getAttribute("data-auto-refresh") === "1") {
    setTimeout(function () { window.location.reload(); }, 5000);
  }

  window.skillCtrlManualRun = function (skillId) {
    fetch("/api/tasks/manual/", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ skill_id: skillId, params: {} })
    }).then(function (r) { return r.json(); }).then(function (data) {
      if (data.ok) {
        window.location.href = "/tasks/";
      } else {
        window.alert("创建失败：" + (data.error || "未知错误"));
      }
    }).catch(function (err) {
      window.alert("请求失败：" + err);
    });
  };
})();

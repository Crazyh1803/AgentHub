// The task form's tool hint (D3): "Run it as a tool" picks the tool as the
// agent and previews it; "Make a plan instead" copies the task into the
// plan form. Neither sends anything.
document.addEventListener("click", function (event) {
  const tool = event.target.closest("[data-nudge-tool]");
  const plan = event.target.closest("[data-nudge-plan]");
  if (!tool && !plan) return;
  const form = document.querySelector("#task form");
  if (!form) return;
  if (tool) {
    form.elements.agent.value = tool.dataset.nudgeTool;
    htmx.trigger(form.elements.agent, "change");
    form.requestSubmit();
    return;
  }
  const box = document.querySelector("#plan-form textarea[name=description]");
  const tab = document.querySelector('[data-tabs] > nav [data-tab="plan"]');
  if (!box || !tab) return;
  box.value = [form.elements.title.value, form.elements.description.value].filter(Boolean).join("\n\n");
  tab.click();
  box.focus();
});

const root = document.documentElement;

function load(key) {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

function store(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch {}
}

function press(buttons, isPressed) {
  for (const button of buttons) button.setAttribute("aria-pressed", String(isPressed(button)));
}

function showGoal(goal) {
  for (const section of document.querySelectorAll("[data-goal]")) section.hidden = section.dataset.goal !== goal;
  press(document.querySelectorAll("[data-goal-tab]"), (button) => button.dataset.goalTab === goal);
  const address = new URL(location);
  if (!address.searchParams.has("id")) return;
  address.searchParams.set("goal", goal);
  history.replaceState(history.state, "", address);
}

function showPlan(button) {
  const goal = button.closest("[data-goal]");
  for (const panel of goal.querySelectorAll("[data-panel]")) panel.hidden = panel.dataset.panel !== button.dataset.show;
  press(goal.querySelectorAll("[data-show]"), (other) => other === button);
}

function showLineup(view) {
  root.dataset.view = view;
  press(document.querySelectorAll("[data-lineup]"), (button) => button.dataset.lineup === view);
}

function useLocalTime(times) {
  const format = { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" };
  for (const time of times) time.textContent = new Date(time.dateTime).toLocaleString("en-GB", format);
}

function prepare(element) {
  useLocalTime(element.querySelectorAll("time"));
  showLineup(load("lineup") || "pitch");
  const team = document.querySelector("[data-team-id]");
  if (team) store("team", team.dataset.teamId);
}

if (load("theme")) root.dataset.theme = load("theme");

document.addEventListener("DOMContentLoaded", () => {
  prepare(document);
  const input = document.querySelector("#team-id");
  if (input && !input.value) input.value = load("team") || "";
});

document.addEventListener("htmx:afterSwap", () => prepare(document.querySelector("main")));

document.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;

  if (button.dataset.goalTab) showGoal(button.dataset.goalTab);
  if (button.dataset.show) showPlan(button);
  if (button.dataset.lineup) {
    store("lineup", button.dataset.lineup);
    showLineup(button.dataset.lineup);
  }
  if ("themeToggle" in button.dataset) {
    const dark = root.dataset.theme
      ? root.dataset.theme === "dark"
      : matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "light" : "dark";
    store("theme", root.dataset.theme);
  }
});

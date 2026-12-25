// Chunk 2 host page, extended in chunk 3: the backend (app/server.py) now
// owns reading and writing the container, and creating a new one. This file
// only drives the widget and the side panels from whatever the backend last
// returned. See PHASE2-SCOPE.md.

import widget from "../../plugins/platemap/platemap-widget.mjs";
import vizarrWidget from "../../plugins/vizarr/vizarr-viewer.mjs";
import { createEditor } from "./vendor/codemirror.js";

// The experiment opened when the address names none: the first bundled
// example, or the first experiment found if a data folder lacks it.
let DEFAULT_CONTAINER = "examples/20260506-cytosol-lifetime-1-preincubation";
if (!new URLSearchParams(location.search).get("container")) {
  try {
    const listed = await (await fetch("/api/experiments")).json();
    if (listed.length && !listed.some((e) => e.container === DEFAULT_CONTAINER)) {
      DEFAULT_CONTAINER = listed[0].container;
    }
  } catch {
    // keep the preferred one; the screens report their own load errors
  }
}
const CONTAINER = new URLSearchParams(location.search).get("container") ?? DEFAULT_CONTAINER;

function gotoContainer(container) {
  location.search = `?container=${encodeURIComponent(container)}`;
}

// A plain stand-in for anywidget's JS-side model. Real anywidget fires
// `change:<name>` per attribute once a batch of `set()` calls is pushed
// with `save_changes()`; this mirrors that contract closely enough that
// platemap-widget.mjs needs no knowledge of which host it is running in.
function makeModel(initial) {
  const state = { ...initial };
  const pending = new Set();
  const listeners = new Map();
  return {
    get(key) { return state[key]; },
    set(key, value) { state[key] = value; pending.add(key); },
    save_changes() {
      const changed = Array.from(pending);
      pending.clear();
      for (const key of changed) {
        for (const cb of listeners.get(`change:${key}`) ?? []) cb();
      }
    },
    on(event, cb) {
      if (!listeners.has(event)) listeners.set(event, new Set());
      listeners.get(event).add(cb);
    },
    off(event, cb) {
      listeners.get(event)?.delete(cb);
    },
  };
}

const WELL_RE = /^([A-Pa-p])0?(\d{1,2})$/;
function wellKeyFromId(well) {
  const m = WELL_RE.exec((well ?? "").trim());
  if (!m) return null;
  return `${m[1].toUpperCase()}${parseInt(m[2], 10)}`;
}

async function api(path, options) {
  const res = await fetch(path, options);
  if (!res.ok) {
    // FastAPI sends {"detail": "..."}; show that text, which says what to do,
    // instead of a bare "400 Bad Request for /api/push".
    let detail = "";
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : "";
    } catch (err) {}
    throw new Error(detail || `${res.status} ${res.statusText} for ${path}`);
  }
  return res.json();
}

// Paths like "figures/fig-01.svg" or "_drafts/draft.svg" that the backend
// returns are relative to the container directory, not to this page's own
// ./app/web/ location, so every reference to a file *inside* a container
// needs this prefix to resolve against the repo-root static mount.
function containerUrl(relativePath) {
  return `/${CONTAINER}/${relativePath}`;
}

let toastTimer = null;
function showToast(text, ms = 9000) {
  const el = document.getElementById("toast");
  el.textContent = text;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), ms);
}

// Asks for a title and the kind of data (plate reader or microscopy). The
// kind is fixed at creation, and decides which Analyze tools the experiment
// shows, so it is asked here once instead of being guessed later.
function askNewExperiment() {
  return new Promise((resolve) => {
    const dialog = document.getElementById("new-experiment-dialog");
    const form = document.getElementById("new-experiment-form");
    const titleInput = document.getElementById("new-experiment-title");
    titleInput.value = "";
    let result = null;
    const onSubmit = (event) => {
      event.preventDefault();
      const title = titleInput.value.trim();
      if (!title) return;
      result = {
        title,
        readout: form.querySelector('input[name="new-experiment-readout"]:checked').value,
      };
      dialog.close();
    };
    const onCancel = () => dialog.close();
    form.addEventListener("submit", onSubmit);
    document.getElementById("new-experiment-cancel").addEventListener("click", onCancel);
    dialog.addEventListener("close", () => {
      form.removeEventListener("submit", onSubmit);
      document.getElementById("new-experiment-cancel").removeEventListener("click", onCancel);
      resolve(result);
    }, { once: true });
    dialog.showModal();
    titleInput.focus();
  });
}

async function main() {
  document.getElementById("container-label").textContent = CONTAINER;

  // Set by refreshCredentialStatus, below, and read by each chat pane's
  // connect function so a missing key skips the connection attempt
  // entirely, rather than opening a doomed websocket that only duplicates
  // what the credential banner already says.
  let anthropicConfigured = false;

  // The toolbar's own quick-switch dropdown, kept alongside the Experiments
  // catalog overlay below (added 2026-10-19) rather than replaced by it: this
  // is faster once a scientist already knows which container they want.
  const experimentPicker = document.getElementById("experiment-picker");
  let currentReadout = "platereader";
  try {
    const experiments = await api("/api/experiments");
    for (const exp of experiments) {
      if (exp.container === CONTAINER && exp.readout) currentReadout = exp.readout;
      const option = document.createElement("option");
      option.value = exp.container;
      option.textContent = `${exp.title ?? exp.container} (v${exp.version ?? "?"})`;
      if (exp.container === CONTAINER) option.selected = true;
      experimentPicker.appendChild(option);
    }
  } catch (err) {
    console.error("Could not load the experiment list:", err);
  }
  // The declared kind of data decides which Analyze tools show (the image
  // viewer only for microscopy) and what a newly attached measurement is.
  document.getElementById("analyze-screen").dataset.readout = currentReadout;
  document.getElementById("measurement-instrument-class").value =
    currentReadout === "microscopy" ? "microscope" : "platereader";
  experimentPicker.addEventListener("change", () => {
    if (experimentPicker.value) gotoContainer(experimentPicker.value);
  });

  const newExperimentBtn = document.getElementById("new-experiment-btn");
  newExperimentBtn.addEventListener("click", async () => {
    const choice = await askNewExperiment();
    if (!choice) return;
    newExperimentBtn.disabled = true;
    try {
      const created = await api("/api/experiments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(choice),
      });
      gotoContainer(created.container);
    } catch (err) {
      alert(`Could not create experiment: ${err.message}`);
      newExperimentBtn.disabled = false;
    }
  });

  // Added 2026-10-19: one persistent global toolbar instead of each screen
  // carrying its own "back to Design" link, so switching between Design,
  // Analyze, Write, and Pack & share (or picking a different experiment)
  // never requires detouring through Design first. The Experiments catalog
  // is reached through "Browse all" rather than this segmented group, same
  // as it is not one of the per-experiment screens.
  const NAV_SCREENS = ["design", "analyze", "write", "pack"];
  function showScreen(name) {
    for (const screen of [...NAV_SCREENS, "experiments"]) {
      document.getElementById(`${screen}-screen`).classList.toggle("active", screen === name);
    }
    for (const screen of NAV_SCREENS) {
      document.getElementById(`nav-${screen}-btn`).classList.toggle("active", screen === name);
    }
  }

  document.getElementById("nav-design-btn").addEventListener("click", () => showScreen("design"));

  // Added 2026-10-19: the Experiments catalog screen from the original
  // six-screen wireframe, a confirmed scope addition past this MVP's
  // original three-screen boundary (see list_experiments in server.py). The
  // findability readout (sharing tiers) stays cut per PHASE4-SCOPE.md's
  // 2026-10-18 decision, so this table reports nothing about sharing.
  const browseExperimentsBtn = document.getElementById("browse-experiments-btn");
  const experimentsStatus = document.getElementById("experiments-status");
  const experimentsSearch = document.getElementById("experiments-search");
  const experimentsFilterGroup = document.getElementById("experiments-filter-group");
  const experimentsTbody = document.getElementById("experiments-tbody");
  const experimentsEmpty = document.getElementById("experiments-empty");
  const experimentsProjectList = document.getElementById("experiments-project-list");
  const experimentsNewProjectBtn = document.getElementById("experiments-new-project-btn");
  const libCountAll = document.getElementById("lib-count-all");
  const libCountUnassigned = document.getElementById("lib-count-unassigned");
  let experimentsCatalog = [];
  let projectsRegistry = [];
  let experimentsFilter = "All";
  let experimentsLibrary = "all";

  // Added 2026-10-19, from a wireframe the user supplied directly (not one
  // of the original six): grouping experiments into projects. Membership is
  // a plain list of project names on each experiment's own manifest, per
  // that wireframe's own caption ("a tag on the experiment, not a copy"),
  // matching this project's existing decision that projects are links and
  // queries, not bigger files. The projects registry (name + color) is
  // separate, repo-wide state read from /api/projects.
  function projectByName(name) {
    return projectsRegistry.find((p) => p.name === name);
  }

  function renderProjectSidebar() {
    libCountAll.textContent = experimentsCatalog.length;
    libCountUnassigned.textContent = experimentsCatalog.filter((e) => !e.projects?.length).length;

    experimentsProjectList.innerHTML = "";
    for (const project of projectsRegistry) {
      const count = experimentsCatalog.filter((e) => e.projects?.includes(project.name)).length;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "lib-item";
      btn.title = `Open ${project.name}`;
      const dot = document.createElement("span");
      dot.className = "lib-dot";
      dot.style.background = project.color;
      btn.appendChild(dot);
      btn.append(` ${project.name} `);
      const countEl = document.createElement("span");
      countEl.className = "lib-count";
      countEl.textContent = count;
      btn.appendChild(countEl);
      btn.addEventListener("click", () => openProjectHome(project.name));
      experimentsProjectList.appendChild(btn);
    }
  }

  function closeProjectTagPopover() {
    projectTagPopover.classList.remove("open");
  }

  function openProjectTagPopover(anchorEl, exp) {
    projectTagList.innerHTML = "";
    projectTagPopoverEmpty.style.display = projectsRegistry.length ? "none" : "block";
    for (const project of projectsRegistry) {
      const label = document.createElement("label");
      label.className = "project-tag-option";
      const checkbox = document.createElement("input");
      checkbox.type = "checkbox";
      checkbox.checked = (exp.projects ?? []).includes(project.name);
      checkbox.addEventListener("change", async () => {
        const current = new Set(exp.projects ?? []);
        if (checkbox.checked) current.add(project.name);
        else current.delete(project.name);
        exp.projects = [...current];
        try {
          await api("/api/experiments/tag", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ container: exp.container, projects: exp.projects }),
          });
          renderProjectSidebar();
          renderExperimentsTable();
        } catch (err) {
          alert(`Could not update projects: ${err.message}`);
        }
      });
      label.appendChild(checkbox);
      const dot = document.createElement("span");
      dot.className = "lib-dot";
      dot.style.background = project.color;
      label.appendChild(dot);
      label.append(project.name);
      projectTagList.appendChild(label);
    }
    const rect = anchorEl.getBoundingClientRect();
    projectTagPopover.style.top = `${rect.bottom + 4}px`;
    projectTagPopover.style.left = `${rect.left}px`;
    projectTagPopover.classList.add("open");
  }

  function isExample(exp) {
    return exp.container.startsWith("examples/");
  }

  function addGroupRow(label, hint) {
    const tr = document.createElement("tr");
    tr.className = "experiment-group";
    const th = document.createElement("th");
    th.colSpan = 7;
    th.scope = "colgroup";
    th.textContent = label;
    if (hint) {
      const span = document.createElement("span");
      span.textContent = hint;
      th.appendChild(span);
    }
    tr.appendChild(th);
    experimentsTbody.appendChild(tr);
  }

  function renderExperimentsTable() {
    const query = experimentsSearch.value.trim().toLowerCase();
    const rows = experimentsCatalog.filter((exp) => {
      if (experimentsFilter !== "All" && exp.status_label !== experimentsFilter) return false;
      if (experimentsLibrary === "unassigned" && exp.projects?.length) return false;
      if (!query) return true;
      const haystack =
        `${exp.id ?? ""} ${exp.title ?? ""} ${exp.container} ${(exp.projects ?? []).join(" ")}`.toLowerCase();
      return haystack.includes(query);
    });
    experimentsTbody.innerHTML = "";
    // Bundled examples are the containers under examples/; everything the
    // user creates lives under experiments/. The two are listed apart, the
    // user's own first.
    const mine = rows.filter((exp) => !isExample(exp));
    const examples = rows.filter(isExample);
    const unfiltered = !query && experimentsFilter === "All" && experimentsLibrary === "all";
    if (mine.length || unfiltered) {
      addGroupRow("My experiments", mine.length ? "" : "None yet. New experiment starts one.");
    }
    for (const exp of [...mine, ...examples]) {
      if (exp === examples[0]) {
        addGroupRow("Examples", "Came with the app, to explore and try things on.");
      }
      const tr = document.createElement("tr");
      tr.className = isExample(exp) ? "experiment-row is-example" : "experiment-row";
      tr.addEventListener("click", () => gotoContainer(exp.container));

      const idCell = document.createElement("td");
      idCell.className = "experiment-id";
      idCell.textContent = exp.id ? exp.id.slice(0, 8) : "—";
      tr.appendChild(idCell);

      const titleCell = document.createElement("td");
      if (isExample(exp)) {
        const badge = document.createElement("span");
        badge.className = "example-badge";
        badge.textContent = "Example";
        titleCell.appendChild(badge);
      }
      titleCell.append(exp.title || exp.container);
      tr.appendChild(titleCell);

      const statusCell = document.createElement("td");
      const pill = document.createElement("span");
      pill.className = `status-pill status-${exp.status_label.toLowerCase()}`;
      pill.textContent = exp.status_label;
      statusCell.appendChild(pill);
      tr.appendChild(statusCell);

      const projectsCell = document.createElement("td");
      const projectsWrap = document.createElement("div");
      projectsWrap.className = "projects-cell";
      for (const name of exp.projects ?? []) {
        const project = projectByName(name);
        const tag = document.createElement("span");
        tag.className = "project-pill";
        tag.textContent = name;
        tag.style.background = `${(project?.color ?? "#888888")}26`;
        tag.style.color = project?.color ?? "inherit";
        projectsWrap.appendChild(tag);
      }
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-sm";
      editBtn.textContent = exp.projects?.length ? "Edit" : "Add";
      editBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        openProjectTagPopover(editBtn, exp);
      });
      projectsWrap.appendChild(editBtn);
      projectsCell.appendChild(projectsWrap);
      tr.appendChild(projectsCell);

      const wellsCell = document.createElement("td");
      wellsCell.textContent = exp.wells_used ? `${exp.wells_used} wells` : "—";
      tr.appendChild(wellsCell);

      const measurementsCell = document.createElement("td");
      measurementsCell.textContent = exp.measurements_count
        ? `${exp.measurements_count} measurement${exp.measurements_count === 1 ? "" : "s"}`
        : "—";
      tr.appendChild(measurementsCell);

      const figuresCell = document.createElement("td");
      figuresCell.textContent = exp.figures_count
        ? `${exp.figures_count} figure${exp.figures_count === 1 ? "" : "s"}`
        : "—";
      tr.appendChild(figuresCell);

      experimentsTbody.appendChild(tr);
    }
    experimentsEmpty.style.display = rows.length ? "none" : "block";
  }

  async function loadExperimentsCatalog() {
    experimentsStatus.textContent = "Loading…";
    try {
      [experimentsCatalog, projectsRegistry] = await Promise.all([
        api("/api/experiments"),
        api("/api/projects"),
      ]);
      renderProjectSidebar();
      renderExperimentsTable();
      experimentsStatus.textContent =
        `${experimentsCatalog.length} experiment${experimentsCatalog.length === 1 ? "" : "s"}`;
    } catch (err) {
      experimentsStatus.textContent = `Could not load: ${err.message}`;
    }
  }

  browseExperimentsBtn.addEventListener("click", () => {
    showScreen("experiments");
    closeProjectHome();
    loadExperimentsCatalog();
  });
  experimentsSearch.addEventListener("input", renderExperimentsTable);
  experimentsFilterGroup.addEventListener("click", (event) => {
    const btn = event.target.closest(".filter-pill");
    if (!btn) return;
    experimentsFilterGroup.querySelectorAll(".filter-pill").forEach((el) => el.classList.remove("active"));
    btn.classList.add("active");
    experimentsFilter = btn.dataset.filter;
    renderExperimentsTable();
  });
  document.querySelector('.lib-item[data-library="all"]').addEventListener("click", () => {
    experimentsLibrary = "all";
    closeProjectHome();
    document.querySelectorAll(".experiments-sidebar-section .lib-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.library === "all");
    });
    renderExperimentsTable();
  });
  document.querySelector('.lib-item[data-library="unassigned"]').addEventListener("click", () => {
    experimentsLibrary = "unassigned";
    closeProjectHome();
    document.querySelectorAll(".experiments-sidebar-section .lib-item").forEach((el) => {
      el.classList.toggle("active", el.dataset.library === "unassigned");
    });
    renderExperimentsTable();
  });
  experimentsNewProjectBtn.addEventListener("click", async () => {
    const name = prompt("Project name:");
    if (!name) return;
    try {
      await api("/api/projects", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      projectsRegistry = await api("/api/projects");
      renderProjectSidebar();
    } catch (err) {
      alert(`Could not create project: ${err.message}`);
    }
  });

  const projectTagPopover = document.getElementById("project-tag-popover");
  const projectTagList = document.getElementById("project-tag-list");
  const projectTagPopoverEmpty = document.getElementById("project-tag-popover-empty");
  // The "Edit"/"Add" button that opens this stops its own click from
  // reaching here (see editBtn's listener above), so this only has to
  // handle an actual click outside the popover.
  document.addEventListener("click", (event) => {
    if (!projectTagPopover.classList.contains("open")) return;
    if (projectTagPopover.contains(event.target)) return;
    closeProjectTagPopover();
  });

  // Project home (wireframe "1c", added 2026-10-19): a project's own page,
  // reached from a sidebar project rather than being a primary nav screen
  // of its own. Working conclusions cite an experiment by ID, not by a
  // plain description -- "orienting this around building a graph" per the
  // user's own framing, the same way a figure record cites its platemap by
  // hash rather than a plain description. Literature and pinned schematics
  // are that wireframe's own "longer vision" items and stay out of this
  // first pass.
  const experimentsBody = document.getElementById("experiments-body");
  const projectHomeView = document.getElementById("project-home-view");
  const projectHomeBackLink = document.getElementById("project-home-back-link");
  const projectHomeCrumb = document.getElementById("project-home-crumb");
  const projectHomeTitle = document.getElementById("project-home-title");
  const projectHomeMeta = document.getElementById("project-home-meta");
  const projectHomeNewExperimentBtn = document.getElementById("project-home-new-experiment-btn");
  const projectHomeExperimentsList = document.getElementById("project-home-experiments-list");
  const projectAddPopover = document.getElementById("project-add-popover");
  const projectHomeAddBtn = document.getElementById("project-home-add-btn");
  const projectNotesView = document.getElementById("project-notes-view");
  const projectNotesGoal = document.getElementById("project-notes-goal");
  const projectNotesConclusions = document.getElementById("project-notes-conclusions");
  const projectNotesEdit = document.getElementById("project-notes-edit");
  const projectNotesEditBtn = document.getElementById("project-notes-edit-btn");
  const projectNotesGoalInput = document.getElementById("project-notes-goal-input");
  const projectNotesConclusionsEditor = document.getElementById("project-notes-conclusions-editor");
  const projectNotesAddConclusionBtn = document.getElementById("project-notes-add-conclusion-btn");
  const projectNotesSaveBtn = document.getElementById("project-notes-save-btn");
  const projectNotesCancelBtn = document.getElementById("project-notes-cancel-btn");

  let currentProject = null; // the full /api/project response, while its home is open

  function openProjectHome(name) {
    experimentsBody.style.display = "none";
    projectHomeView.style.display = "block";
    experimentsStatus.textContent = "";
    loadProjectHome(name);
  }

  function closeProjectHome() {
    currentProject = null;
    projectHomeView.style.display = "none";
    experimentsBody.style.display = "flex";
  }

  function renderProjectHomeExperiments() {
    projectHomeExperimentsList.innerHTML = "";
    if (!currentProject.experiments.length) {
      const empty = document.createElement("p");
      empty.className = "project-home-empty";
      empty.textContent = "No experiments yet. Add an existing one, or create a new one.";
      projectHomeExperimentsList.appendChild(empty);
    }
    for (const exp of currentProject.experiments) {
      const row = document.createElement("div");
      row.className = "project-home-exp-row";

      const left = document.createElement("div");
      const link = document.createElement("div");
      link.className = "project-home-exp-link";
      link.textContent = exp.title || exp.container;
      link.addEventListener("click", () => gotoContainer(exp.container));
      left.appendChild(link);
      const idEl = document.createElement("div");
      idEl.className = "project-home-exp-id";
      idEl.textContent = exp.id ? exp.id.slice(0, 8) : "—";
      left.appendChild(idEl);
      row.appendChild(left);

      const right = document.createElement("div");
      right.className = "project-home-exp-tags";
      for (const otherName of exp.projects ?? []) {
        if (otherName === currentProject.name) continue;
        const pill = document.createElement("span");
        pill.className = "also-in-pill";
        pill.textContent = `Also in ${otherName}`;
        right.appendChild(pill);
      }
      const statusPill = document.createElement("span");
      statusPill.className = `status-pill status-${exp.status_label.toLowerCase()}`;
      statusPill.textContent = exp.status_label;
      right.appendChild(statusPill);
      row.appendChild(right);

      projectHomeExperimentsList.appendChild(row);
    }

  }

  // "+ Add existing experiment" lists every experiment not already in this
  // project; choosing one tags it.
  function openProjectAddPopover() {
    const memberContainers = new Set(currentProject.experiments.map((e) => e.container));
    const candidates = experimentsCatalog.filter((e) => !memberContainers.has(e.container));
    projectAddPopover.innerHTML = "";
    if (!candidates.length) {
      const none = document.createElement("div");
      none.className = "add-empty";
      none.textContent = "Every experiment is already in this project.";
      projectAddPopover.appendChild(none);
    }
    for (const exp of candidates) {
      const item = document.createElement("button");
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.textContent = exp.title || exp.container;
      item.addEventListener("click", () => addExperimentToProject(exp.container));
      projectAddPopover.appendChild(item);
    }
    const rect = projectHomeAddBtn.getBoundingClientRect();
    projectAddPopover.style.top = `${rect.bottom + 4}px`;
    projectAddPopover.style.left = `${rect.left}px`;
    projectAddPopover.classList.add("open");
  }

  function closeProjectAddPopover() {
    projectAddPopover.classList.remove("open");
  }

  function renderProjectNotesView() {
    projectNotesGoal.textContent = currentProject.goal || "No goal set yet.";
    projectNotesConclusions.innerHTML = "";
    if (!currentProject.conclusions.length) {
      const li = document.createElement("li");
      li.textContent = "No working conclusions yet.";
      li.style.listStyle = "none";
      li.style.marginLeft = "-18px";
      projectNotesConclusions.appendChild(li);
    }
    for (const conclusion of currentProject.conclusions) {
      const li = document.createElement("li");
      li.textContent = conclusion.text;
      const exp = currentProject.experiments.find((e) => e.id === conclusion.experiment_id);
      if (exp) {
        const cite = document.createElement("span");
        cite.className = "conclusion-cite";
        const link = document.createElement("a");
        link.textContent = `— ${exp.title || exp.container}`;
        link.addEventListener("click", () => gotoContainer(exp.container));
        cite.appendChild(link);
        li.appendChild(cite);
      }
      projectNotesConclusions.appendChild(li);
    }
  }

  function addConclusionEditorRow(conclusion) {
    const row = document.createElement("div");
    row.className = "conclusion-editor-row";
    const textarea = document.createElement("textarea");
    textarea.value = conclusion?.text ?? "";
    textarea.placeholder = "A conclusion from one experiment, or an open question to test next.";
    row.appendChild(textarea);
    const select = document.createElement("select");
    const noneOption = document.createElement("option");
    noneOption.value = "";
    noneOption.textContent = "No citation";
    select.appendChild(noneOption);
    for (const exp of currentProject.experiments) {
      const option = document.createElement("option");
      option.value = exp.id;
      option.textContent = exp.title || exp.container;
      if (exp.id === conclusion?.experiment_id) option.selected = true;
      select.appendChild(option);
    }
    row.appendChild(select);
    const removeBtn = document.createElement("button");
    removeBtn.type = "button";
    removeBtn.className = "btn btn-sm btn-quiet";
    removeBtn.textContent = "✕";
    removeBtn.addEventListener("click", () => row.remove());
    row.appendChild(removeBtn);
    row.dataset.conclusionId = conclusion?.id ?? "";
    projectNotesConclusionsEditor.appendChild(row);
  }

  function enterProjectNotesEditMode() {
    projectNotesGoalInput.value = currentProject.goal || "";
    projectNotesConclusionsEditor.innerHTML = "";
    for (const conclusion of currentProject.conclusions) addConclusionEditorRow(conclusion);
    projectNotesView.style.display = "none";
    projectNotesEdit.style.display = "block";
  }

  function exitProjectNotesEditMode() {
    projectNotesView.style.display = "block";
    projectNotesEdit.style.display = "none";
  }

  async function loadProjectHome(name) {
    try {
      currentProject = await api(`/api/project?name=${encodeURIComponent(name)}`);
      projectHomeTitle.textContent = currentProject.name;
      projectHomeCrumb.textContent = currentProject.name;
      const extra = currentProject.experiments.filter(
        (e) => (e.projects ?? []).some((p) => p !== currentProject.name)
      ).length;
      projectHomeMeta.textContent = `${currentProject.experiments.length} experiment` +
        `${currentProject.experiments.length === 1 ? "" : "s"}` +
        (extra ? ` · ${extra} also in another project` : "");
      renderProjectHomeExperiments();
      renderProjectSequences();
      exitProjectNotesEditMode();
      renderProjectNotesView();
    } catch (err) {
      projectHomeMeta.textContent = `Could not load: ${err.message}`;
    }
  }

  // Sequences: kept with the project, offered in Write as a map to insert.
  const projectSequencesList = document.getElementById("project-sequences-list");
  const projectSequenceUrl = document.getElementById("project-sequence-url");
  const projectSequenceStatus = document.getElementById("project-sequence-status");
  const projectSequenceFile = document.getElementById("project-sequence-file");

  // Loaded on first use, so the page does not fetch the viewer's code until a
  // project actually has a sequence to draw.
  let seqvizWidgetPromise = null;
  async function mountSequenceThumbnail(el, seq) {
    el.textContent = "…";
    try {
      seqvizWidgetPromise ||= import("../../plugins/seqviz/seqviz-widget.mjs");
      const widget = (await seqvizWidgetPromise).default;
      const text = await (await fetch(
        `/api/project/sequence-file?project=${encodeURIComponent(currentProject.name)}&filename=${encodeURIComponent(seq.filename)}`
      )).text();
      // Drawn at a normal size, then scaled down: the viewer's labels need room.
      const data = { name: "", fileName: seq.filename, file: text, viewer: "circular", height: "440px" };
      el.textContent = "";
      const inner = document.createElement("div");
      inner.style.cssText = "width:440px;height:440px;flex:none;transform:scale(0.38);transform-origin:center;pointer-events:none;";
      el.appendChild(inner);
      await widget.render({ model: { get: (key) => data[key] }, el: inner });
    } catch (err) {
      el.textContent = "No preview";
      el.title = String(err);
    }
  }

  function renderProjectSequences() {
    projectSequencesList.innerHTML = "";
    const sequences = currentProject.sequences || [];
    if (!sequences.length) {
      const empty = document.createElement("p");
      empty.className = "project-home-empty";
      empty.textContent = "No sequences yet. Paste a link or upload a file below.";
      projectSequencesList.appendChild(empty);
    }
    for (const seq of sequences) {
      const row = document.createElement("div");
      row.className = "project-seq-row";
      // A small circular map, drawn by the same widget Write embeds.
      const thumb = document.createElement("div");
      thumb.className = "project-seq-thumb";
      row.appendChild(thumb);
      mountSequenceThumbnail(thumb, seq);
      const left = document.createElement("div");
      left.style.flex = "1";
      const name = document.createElement("div");
      name.className = "project-seq-name";
      name.textContent = seq.filename;
      left.appendChild(name);
      const facts = [
        seq.length ? `${seq.length.toLocaleString()} bp` : null,
        seq.topology || null,
        seq.features !== undefined ? `${seq.features} feature${seq.features === 1 ? "" : "s"}` : null,
      ].filter(Boolean);
      if (facts.length) {
        const factsEl = document.createElement("div");
        factsEl.className = "project-seq-facts";
        factsEl.textContent = facts.join(" · ");
        left.appendChild(factsEl);
      }
      const source = document.createElement("div");
      source.className = "project-seq-source";
      source.textContent = seq.source === "uploaded" ? "Uploaded file" : seq.source;
      left.appendChild(source);
      row.appendChild(left);
      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn-sm";
      removeBtn.textContent = "Remove";
      removeBtn.addEventListener("click", async () => {
        currentProject = {
          ...currentProject,
          ...(await api("/api/project/sequences/remove", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ project: currentProject.name, filename: seq.filename }),
          })),
        };
        renderProjectSequences();
      });
      row.appendChild(removeBtn);
      projectSequencesList.appendChild(row);
    }
  }

  async function addProjectSequence(payload) {
    projectSequenceStatus.textContent = "Adding…";
    try {
      const result = await api("/api/project/sequences", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ project: currentProject.name, ...payload }),
      });
      currentProject = { ...currentProject, ...result.project };
      renderProjectSequences();
      projectSequenceUrl.value = "";
      projectSequenceStatus.textContent = result.already_added
        ? `Already added: ${result.filename} is in this project and has not changed.`
        : `Added ${result.filename}.`;
    } catch (err) {
      projectSequenceStatus.textContent = `Could not add that sequence: ${err.message}`;
    }
  }

  document.getElementById("project-sequence-add-btn").addEventListener("click", () => {
    const url = projectSequenceUrl.value.trim();
    if (!url) {
      projectSequenceStatus.textContent = "Paste a link first, or use Upload file.";
      return;
    }
    addProjectSequence({ url });
  });
  projectSequenceUrl.addEventListener("keydown", (event) => {
    if (event.key === "Enter") document.getElementById("project-sequence-add-btn").click();
  });
  document.getElementById("project-sequence-upload-btn").addEventListener("click", () => projectSequenceFile.click());
  projectSequenceFile.addEventListener("change", async () => {
    const file = projectSequenceFile.files[0];
    projectSequenceFile.value = "";
    if (!file) return;
    addProjectSequence({ filename: file.name, content: await file.text() });
  });

  projectHomeBackLink.addEventListener("click", () => {
    closeProjectHome();
    loadExperimentsCatalog();
  });

  projectHomeNewExperimentBtn.addEventListener("click", async () => {
    const choice = await askNewExperiment();
    if (!choice) return;
    try {
      const created = await api("/api/experiments", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(choice),
      });
      await api("/api/experiments/tag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: created.container, projects: [currentProject.name] }),
      });
      gotoContainer(created.container);
    } catch (err) {
      alert(`Could not create experiment: ${err.message}`);
    }
  });

  projectHomeAddBtn.addEventListener("click", (event) => {
    event.stopPropagation();
    if (projectAddPopover.classList.contains("open")) closeProjectAddPopover();
    else openProjectAddPopover();
  });
  document.addEventListener("click", (event) => {
    if (!projectAddPopover.contains(event.target)) closeProjectAddPopover();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") closeProjectAddPopover();
  });

  async function addExperimentToProject(container) {
    closeProjectAddPopover();
    const exp = experimentsCatalog.find((e) => e.container === container);
    const projects = [...new Set([...(exp?.projects ?? []), currentProject.name])];
    try {
      await api("/api/experiments/tag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container, projects }),
      });
      experimentsCatalog = await api("/api/experiments");
      await loadProjectHome(currentProject.name);
    } catch (err) {
      alert(`Could not add that experiment: ${err.message}`);
    }
  }

  projectNotesEditBtn.addEventListener("click", enterProjectNotesEditMode);
  projectNotesCancelBtn.addEventListener("click", exitProjectNotesEditMode);
  projectNotesAddConclusionBtn.addEventListener("click", () => addConclusionEditorRow(null));
  projectNotesSaveBtn.addEventListener("click", async () => {
    const conclusions = [...projectNotesConclusionsEditor.querySelectorAll(".conclusion-editor-row")]
      .map((row) => ({
        id: row.dataset.conclusionId || undefined,
        text: row.querySelector("textarea").value.trim(),
        experiment_id: row.querySelector("select").value || null,
      }))
      .filter((c) => c.text);
    projectNotesSaveBtn.disabled = true;
    try {
      const updated = await api("/api/project/notes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: currentProject.name, goal: projectNotesGoalInput.value, conclusions }),
      });
      currentProject.goal = updated.goal;
      currentProject.conclusions = updated.conclusions;
      exitProjectNotesEditMode();
      renderProjectNotesView();
    } catch (err) {
      alert(`Could not save notes: ${err.message}`);
    } finally {
      projectNotesSaveBtn.disabled = false;
    }
  });

  // Phase 3, chunk 1's local MyST preview, folded into Write itself
  // (2026-10-19) as a third, side-by-side pane rather than its own screen:
  // seeing the rendered page next to the text being edited reads better
  // than switching screens to check it. A one-shot build, not a live dev
  // server; "Rebuild" exists because nothing here watches the container for
  // changes yet, so the scientist asks for a fresh build after editing.
  const writePreviewFrame = document.getElementById("write-preview-frame");
  const writePreviewStatus = document.getElementById("write-preview-status");
  const writePreviewRebuildBtn = document.getElementById("write-preview-rebuild-btn");

  async function runWritePreviewBuild() {
    writePreviewStatus.textContent = "Building…";
    writePreviewRebuildBtn.disabled = true;
    try {
      const result = await api("/api/preview", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER }),
      });
      writePreviewFrame.src = result.url;
      writePreviewStatus.textContent = result.ok ? "Built." : "Built with warnings — see the app log.";
    } catch (err) {
      writePreviewStatus.textContent = `Build failed: ${err.message}`;
    } finally {
      writePreviewRebuildBtn.disabled = false;
    }
  }

  // Rebuild saves the editor's text first: the build reads the file on disk,
  // and Save is a separate button, so edits not yet saved never showed up.
  // Only the button does this. Opening Write also builds, and at that moment
  // the editor may not have loaded the file yet, so it must not save.
  writePreviewRebuildBtn.addEventListener("click", async () => {
    writePreviewRebuildBtn.disabled = true;
    writePreviewStatus.textContent = "Saving…";
    try {
      await api("/api/write", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, content: experimentMdInput.value }),
      });
      writeStatus.textContent = "Saved.";
    } catch (err) {
      writePreviewStatus.textContent = `Could not save before building: ${err.message}`;
      writePreviewRebuildBtn.disabled = false;
      return;
    }
    await runWritePreviewBuild();
  });

  // Phase 4, chunks 1-3: the completeness and container-contents panel from
  // the wireframe's "Pack & share" screen, plus "Pack" and "Push". Push goes
  // straight to GitHub's REST API with a personal token, no local git.
  const packRunBtn = document.getElementById("pack-run-btn");
  const pushRunBtn = document.getElementById("push-run-btn");
  const packStatus = document.getElementById("pack-status");
  const completenessList = document.getElementById("completeness-list");
  const notesList = document.getElementById("notes-list");
  const contentsList = document.getElementById("contents-list");
  let currentVersion = null;

  function renderCompleteness(data) {
    completenessList.innerHTML = "";
    for (const item of data.items) {
      const row = document.createElement("div");
      row.className = "completeness-item";
      const tag = document.createElement("span");
      tag.className = `completeness-tag ${item.state}`;
      tag.textContent = item.state === "done" ? "DONE" : "TODO";
      row.appendChild(tag);
      const label = document.createElement("span");
      label.textContent = item.label;
      row.appendChild(label);
      completenessList.appendChild(row);
    }

    notesList.innerHTML = "";
    for (const note of data.notes) {
      const row = document.createElement("div");
      row.className = "pack-note";
      row.textContent = `NOTE — ${note}`;
      notesList.appendChild(row);
    }
  }

  function renderContents(contents) {
    contentsList.innerHTML = "";
    for (const [key, value] of Object.entries(contents)) {
      const group = document.createElement("div");
      group.className = "contents-group";
      const label = document.createElement("p");
      label.className = "contents-group-label";
      label.textContent = key;
      group.appendChild(label);
      const paths = Array.isArray(value) ? value : [value];
      if (!paths.length) {
        const row = document.createElement("div");
        row.className = "contents-path";
        row.textContent = key === "figures" ? "None used in the annotation" : "None added yet";
        row.style.opacity = "0.6";
        group.appendChild(row);
      }
      for (const path of paths) {
        const row = document.createElement("div");
        row.className = "contents-path";
        // A link shows as its file name, with the whole link on hover.
        row.textContent = /^https?:\/\//.test(path)
          ? decodeURIComponent(path.replace(/\/+$/, "").split("/").pop())
          : path;
        row.title = path;
        group.appendChild(row);
      }
      contentsList.appendChild(group);
    }
  }

  async function loadCompleteness() {
    packStatus.textContent = "Loading…";
    try {
      const data = await api(`/api/completeness?container=${encodeURIComponent(CONTAINER)}`);
      renderCompleteness(data);
      renderContents(data.contents);
      currentVersion = data.version;
      packRunBtn.disabled = data.id === null;
      packRunBtn.textContent = data.id === null ? "Pack" : `Pack v${data.version}`;
      const lastPacked = data.version - 1;
      pushRunBtn.disabled = data.id === null || lastPacked < 1;
      pushRunBtn.textContent = lastPacked >= 1 ? `Push v${lastPacked}` : "Push";
      packRunBtn.title = data.id === null
        ? "Pack is not available: this experiment has no manifest.json."
        : `Pack v${data.version}: saves a numbered, frozen copy of this experiment (the annotation, platemap, data links, and the figures the annotation uses) inside the experiment folder. Nothing leaves your computer.`;
      pushRunBtn.title = lastPacked >= 1
        ? `Push v${lastPacked}: sends your latest packed snapshot to your GitHub repository. GitHub settings are in Settings.`
        : "Push is off until you Pack once. Push sends a packed snapshot to your GitHub repository.";
      packStatus.textContent = data.id ? `${data.title} — v${data.version}` : "No manifest.json found.";
    } catch (err) {
      packStatus.textContent = `Could not load: ${err.message}`;
    }
  }

  const checkLinksBtn = document.getElementById("check-links-btn");
  const linksList = document.getElementById("links-list");
  checkLinksBtn.addEventListener("click", async () => {
    checkLinksBtn.disabled = true;
    linksList.textContent = "Checking…";
    try {
      const data = await api(`/api/links/check?container=${encodeURIComponent(CONTAINER)}`);
      linksList.textContent = "";
      if (!data.links.length) {
        linksList.textContent = "No data links attached yet.";
      }
      for (const link of data.links) {
        const row = document.createElement("div");
        row.className = "link-row";
        const head = document.createElement("div");
        const tag = document.createElement("span");
        tag.className = `link-tag ${link.status}`;
        tag.textContent = link.status.toUpperCase();
        head.appendChild(tag);
        head.append(`${link.kind}: ${link.detail}`);
        const url = document.createElement("div");
        url.className = "link-url";
        url.textContent = link.link;
        row.appendChild(head);
        row.appendChild(url);
        linksList.appendChild(row);
      }
    } catch (err) {
      linksList.textContent = `Could not check: ${err.message}`;
    } finally {
      checkLinksBtn.disabled = false;
    }
  });

  document.getElementById("nav-pack-btn").addEventListener("click", () => {
    showScreen("pack");
    loadCompleteness();
  });
  packRunBtn.addEventListener("click", async () => {
    packRunBtn.disabled = true;
    packStatus.textContent = `Packing v${currentVersion}…`;
    try {
      const result = await api("/api/pack", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER }),
      });
      await loadCompleteness();
      packStatus.textContent = result.unchanged
        ? `Nothing changed since v${result.version}, so no new version was made.`
        : `Packed as v${result.version}, at ${result.pack_dir}. Now v${result.next_version}.`;
    } catch (err) {
      packStatus.textContent = `Pack failed: ${err.message}`;
      packRunBtn.disabled = false;
    }
  });
  pushRunBtn.addEventListener("click", async () => {
    pushRunBtn.disabled = true;
    packStatus.textContent = "Pushing…";
    try {
      const result = await api("/api/push", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER }),
      });
      packStatus.textContent = `Pushed v${result.version} (${result.files.length} files). `;
      for (const [text, href] of [["View on GitHub", result.url], ["Read the annotation", result.annotation_url]]) {
        if (!href) continue;
        const link = document.createElement("a");
        link.href = href;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = text;
        link.style.marginRight = "12px";
        packStatus.appendChild(link);
      }
    } catch (err) {
      packStatus.textContent = `Push failed: ${err.message}`;
    } finally {
      pushRunBtn.disabled = currentVersion === null || currentVersion - 1 < 1;
    }
  });

  // Phase 3, chunk 2: the annotation editor and the block-insertion panel.
  // `experiment.md` is one raw Markdown file the scientist edits directly.
  // "Insert" only appends a block's Markdown to the textarea; it never
  // touches disk. Only "Save" does that, same separation the Design screen
  // already uses between a local edit and a committed write.
  const writeSaveBtn = document.getElementById("write-save-btn");
  const writeStatus = document.getElementById("write-status");
  const experimentMdInput = document.getElementById("experiment-md");
  const writeBlocksPanel = document.getElementById("write-blocks");

  function renderWriteBlocks(blocks) {
    const list = writeBlocksPanel.querySelectorAll(".block-row");
    list.forEach((el) => el.remove());
    for (const block of blocks) {
      const included = experimentMdInput.value.includes(block.snippet);
      const row = document.createElement("div");
      row.className = "block-row";
      if (block.image) {
        const thumb = document.createElement("img");
        thumb.className = "block-row-thumb";
        thumb.src = containerUrl(block.image);
        thumb.alt = block.label;
        row.appendChild(thumb);
      }
      const label = document.createElement("span");
      label.className = "block-row-label";
      label.textContent = block.label;
      if (block.caption) label.title = block.caption;
      row.appendChild(label);
      const btn = document.createElement("button");
      btn.className = `btn btn-sm block-row-btn${included ? " included" : ""}`;
      btn.textContent = included ? "Included" : "Insert";
      btn.addEventListener("click", () => {
        if (experimentMdInput.value.includes(block.snippet)) return;
        const sep = experimentMdInput.value.endsWith("\n\n") ? "" : "\n\n";
        experimentMdInput.value += `${sep}${block.snippet}\n`;
        renderWriteBlocks(blocks);
      });
      row.appendChild(btn);
      writeBlocksPanel.appendChild(row);
    }
    if (!blocks.some((b) => b.image)) {
      const hint = document.createElement("p");
      hint.className = "note block-row";
      hint.textContent = "No figures yet. Click Keep on a draft in Analyze and it appears here.";
      writeBlocksPanel.appendChild(hint);
    }
    if (!blocks.some((b) => b.kind === "sequence")) {
      const hint = document.createElement("p");
      hint.className = "note block-row";
      hint.textContent = "Sequences from this experiment's project appear here. Add them on the project page.";
      writeBlocksPanel.appendChild(hint);
    }
  }

  async function loadWriteState() {
    writeStatus.textContent = "Loading…";
    try {
      const state = await api(`/api/write?container=${encodeURIComponent(CONTAINER)}`);
      experimentMdInput.value = state.experiment_md;
      renderWriteBlocks(state.blocks);
      writeStatus.textContent = "";
    } catch (err) {
      writeStatus.textContent = `Could not load: ${err.message}`;
    }
  }

  document.getElementById("nav-write-btn").addEventListener("click", () => {
    showScreen("write");
    loadWriteState();
    connectWriteChat();
    runWritePreviewBuild();
  });
  writeSaveBtn.addEventListener("click", async () => {
    writeSaveBtn.disabled = true;
    writeStatus.textContent = "Saving…";
    try {
      await api("/api/write", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, content: experimentMdInput.value }),
      });
      writeStatus.textContent = "Saved.";
    } catch (err) {
      writeStatus.textContent = `Save failed: ${err.message}`;
    } finally {
      writeSaveBtn.disabled = false;
    }
  });

  // Phase 3, chunk 3: Write's own chat session, separate from Design's.
  // Connected lazily, the first time Write opens, rather than eagerly on
  // page load like Design's chat, since this session can run real CDK
  // scripts and there is no reason to start one before it is needed.
  const writeChatLog = document.getElementById("write-chat-log");
  const writeChatForm = document.getElementById("write-chat-form");
  const writeChatInput = document.getElementById("write-chat-input");
  const writeChatSend = document.getElementById("write-chat-send");
  const generateFigureBtn = document.getElementById("generate-figure-btn");
  let writeWs = null;
  let writeAssistantTurnDiv = null;

  function appendWriteChatMsg(role, text) {
    const div = document.createElement("div");
    div.className = `chat-msg ${role}`;
    div.textContent = text;
    writeChatLog.appendChild(div);
    writeChatLog.scrollTop = writeChatLog.scrollHeight;
    return div;
  }

  function connectWriteChat() {
    // Skip the attempt entirely with no key configured: the credential
    // banner above the chat form already says so, and opening a websocket
    // doomed to the server's own "no key configured" error would only
    // duplicate that message as a chat bubble too.
    if (!anthropicConfigured) return;
    // Checks readyState, not just truthiness: a prior attempt with no (or a
    // bad) Anthropic key closes this socket right after the server's own
    // "no key configured" error, so re-opening Write after fixing the key in
    // Settings must retry rather than silently reuse the dead connection.
    if (writeWs && writeWs.readyState !== WebSocket.CLOSED) return;
    writeWs = new WebSocket(
      `${wsProtocol}//${location.host}/ws/write-chat?container=${encodeURIComponent(CONTAINER)}`
    );
    writeWs.addEventListener("open", () => {
      generateFigureBtn.disabled = false;
    });
    writeWs.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "text") {
        if (!writeAssistantTurnDiv) writeAssistantTurnDiv = appendWriteChatMsg("assistant", "");
        writeAssistantTurnDiv.textContent +=
          (writeAssistantTurnDiv.textContent ? "\n" : "") + msg.text;
      } else if (msg.type === "tool_use") {
        appendWriteChatMsg("tool_use", `using ${msg.name}`);
      } else if (msg.type === "done") {
        writeAssistantTurnDiv = null;
        writeChatSend.disabled = false;
        generateFigureBtn.disabled = false;
        // A figure may now exist that did not before. Reload the block
        // panel without touching the scientist's own unsaved text.
        api(`/api/write?container=${encodeURIComponent(CONTAINER)}`).then((state) => {
          renderWriteBlocks(state.blocks);
        });
      } else if (msg.type === "error") {
        appendWriteChatMsg("error", msg.message);
        writeChatSend.disabled = false;
        generateFigureBtn.disabled = false;
      }
    });
    writeWs.addEventListener("error", () =>
      appendWriteChatMsg("error", "Write chat connection failed.")
    );
  }

  writeChatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = writeChatInput.value.trim();
    if (!text) return;
    if (!(await chatSocketReady(connectWriteChat, () => writeWs))) {
      appendWriteChatMsg("error", "Not connected. Add an Anthropic API key in Settings (the ··· menu), then try again.");
      return;
    }
    appendWriteChatMsg("user", text);
    writeChatInput.value = "";
    writeChatSend.disabled = true;
    generateFigureBtn.disabled = true;
    writeWs.send(text);
  });

  // The explicit counterpart to typing a figure request by hand: same chat
  // path, same run_cdk_analysis tool, just a one-click default instruction
  // for the common case. Chat stays the way to direct or customize it.
  generateFigureBtn.addEventListener("click", () => {
    if (!writeWs || writeWs.readyState !== WebSocket.OPEN) return;
    writeChatInput.value =
      "Generate a figure from this experiment's platemap and measurement data.";
    writeChatForm.requestSubmit();
  });

  // Added 2026-10-19: the Analyze screen from the original six-screen
  // wireframe, a confirmed scope addition past this MVP's original
  // three-screen boundary (see run_cdk_draft and get_analyze_state in
  // server.py). A draft is disposable -- every chat turn overwrites it --
  // until "Keep figure" promotes it through the same path Write's own
  // "Generate figure" already uses, so a kept figure shows up in both
  // screens' block panels identically.
  const analyzeStatus = document.getElementById("analyze-status");
  const analyzeChatLog = document.getElementById("analyze-chat-log");
  const analyzeChatForm = document.getElementById("analyze-chat-form");
  const analyzeChatInput = document.getElementById("analyze-chat-input");
  const analyzeChatSend = document.getElementById("analyze-chat-send");
  const analyzeDraftSubtitle = document.getElementById("analyze-draft-subtitle");
  const analyzeFigurePane = document.getElementById("analyze-figure-pane");
  const analyzeNewBtn = document.getElementById("analyze-new-btn");
  const analyzeRunBtn = document.getElementById("analyze-run-btn");
  const analyzeKeepBtn = document.getElementById("analyze-keep-btn");
  const analyzeKeptGrid = document.getElementById("analyze-kept-grid");
  const analyzeKeptEmpty = document.getElementById("analyze-kept-empty");
  const analyzeHistoryGrid = document.getElementById("analyze-history-grid");
  const analyzeHistoryEmpty = document.getElementById("analyze-history-empty");
  const analyzeRecord = document.getElementById("analyze-record");
  const analyzeCodeEmpty = document.getElementById("analyze-code-empty");
  const analyzeEditorMount = document.getElementById("analyze-code-editor");
  const analyzeOutputWrap = document.getElementById("analyze-output-wrap");
  const analyzeRunOutput = document.getElementById("analyze-run-output");
  const analyzeEnlargeBtn = document.getElementById("analyze-enlarge-btn");
  const analyzeEnlargeDialog = document.getElementById("analyze-enlarge");
  // Hidden while the figure shown is not the draft the record describes (a
  // new script, or a reopened kept figure).
  const analyzeRecordWrap = document.getElementById("analyze-record-wrap");
  let editorDirty = false;
  const editor = createEditor({
    parent: analyzeEditorMount,
    onChange: (text) => onEditorChange(text),
    onRun: () => analyzeRunBtn.click(),
  });
  analyzeEnlargeBtn.addEventListener("click", enlargeFigure);
  analyzeEnlargeDialog.addEventListener("click", () => analyzeEnlargeDialog.close());

  // Microscopy mode: a second, independent view inside Analyze, toggled by
  // #analyze-screen's own `data-mode` attribute (see the CSS). vizarr's own
  // viewer renders blank for good if it is created while its container is
  // hidden and never re-measures, so this mounts it only while microscopy
  // mode is the visible one, and tears it down on every switch away -- never
  // just hides it -- so the next switch back always creates it fresh.
  const analyzeScreen = document.getElementById("analyze-screen");
  const analyzeModePlatereaderBtn = document.getElementById("analyze-mode-platereader-btn");
  const analyzeModeMicroscopyBtn = document.getElementById("analyze-mode-microscopy-btn");
  let linkedImageStore = "";
  const analyzeWellPicker = document.getElementById("analyze-well-picker");
  const analyzeWellPickerNote = document.getElementById("analyze-well-picker-note");
  let storeWells = []; // wells the linked image store lists, from /api/microscopy/store-wells
  const analyzeWellList = document.getElementById("analyze-well-list");
  const analyzeWellEmpty = document.getElementById("analyze-well-empty");
  const analyzeStoreInput = document.getElementById("analyze-store-input");
  const analyzeStoreLoadBtn = document.getElementById("analyze-store-load-btn");
  const analyzeVizarrMount = document.getElementById("analyze-vizarr-mount");
  const analyzeVizarrFitBtn = document.getElementById("analyze-vizarr-fit-btn");
  const analyzeVizarrSelectBtn = document.getElementById("analyze-vizarr-select-btn");
  const analyzeVizarrSelectOverlay = document.getElementById("analyze-vizarr-select-overlay");
  const analyzeVizarrSelectRect = document.getElementById("analyze-vizarr-select-rect");
  const analyzeCropExportForm = document.getElementById("analyze-crop-export-form");
  const analyzeCropNameInput = document.getElementById("analyze-crop-name-input");
  const analyzeCropCaptionInput = document.getElementById("analyze-crop-caption-input");
  const analyzeCropCancelBtn = document.getElementById("analyze-crop-cancel-btn");
  const analyzeMicroscopySubtitle = document.getElementById("analyze-microscopy-subtitle");

  let microscopyWells = [];
  let microscopyActiveLabel = null;
  let vizarrTeardown = null; // render()'s own cleanup function, or null while nothing is mounted
  let vizarrMountGeneration = 0; // bumped on every unmount, to catch a render() that resolves late
  let cropSelection = null; // [x0,y0,x1,y1] in the open well's own s0 pixel coordinates, once dragged
  let cropDragStart = null; // {x,y} in screen (clientX/Y) coordinates, while a drag is in progress

  let analyzeWs = null;
  let analyzeAssistantTurnDiv = null;
  // The saved figures, as last loaded, and the figure the chat was asked to
  // change (the one open in the editor when a message was sent).
  let analyzeKept = [];
  let autoOpenedFigure = false;
  let chatTargetName = null;
  const analyzeKeepNewBtn = document.getElementById("analyze-keep-new-btn");
  const analyzeVersionsRow = document.getElementById("analyze-versions");

  function keptFigureNamed(name) {
    return analyzeKept.find((f) => f.output_name === name && f.kind !== "microscopy");
  }

  // The name of the figure the editor is on, saved or not.
  function openFigureName() {
    if (editorText == null) return null;
    return editorEntry === "pending" ? pendingMeta.output_name : currentDraft?.output_name ?? null;
  }

  // Plain words for what the editor holds, shown under "Draft figure".
  function describeDraft(draft) {
    const saved = keptFigureNamed(draft.output_name);
    if (draft.kept_as) return `Saved as ${draft.kept_as}${saved ? ` (v${saved.version})` : ""}`;
    if (saved) return `Edit of ${draft.output_name}, saved as v${saved.version}. Keep saves v${saved.version + 1}.`;
    return `New figure ${draft.output_name}. Not saved yet.`;
  }

  // Earlier versions of the saved figure being edited, each one opens its
  // script in the editor.
  function renderVersionsRow() {
    analyzeVersionsRow.innerHTML = "";
    const name = openFigureName();
    const saved = name && keptFigureNamed(name);
    if (!saved || !saved.earlier_versions?.length) return;
    const label = document.createElement("span");
    label.textContent = "Earlier versions:";
    analyzeVersionsRow.appendChild(label);
    for (const v of saved.earlier_versions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = `v${v.version}`;
      btn.title = `Open version ${v.version} of ${name} in the editor`;
      btn.addEventListener("click", async () => {
        if (!(await mayDiscardEdits())) return;
        try {
          const res = await fetch(containerUrl(v.py));
          if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
          enterCodeEditSession(
            await res.text(),
            { output_name: name, caption: saved.caption || "", conditions_shown: saved.conditions_shown || [] },
            `Viewing v${v.version} of ${name}. Run it, then Keep saves it as v${saved.version + 1}.`,
            v.image
          );
        } catch (err) {
          analyzeStatus.textContent = `Could not open that version: ${err.message}`;
        }
      });
      analyzeVersionsRow.appendChild(btn);
    }
  }
  let analyzeExperimentId = null;
  let analyzeManifestVersion = null;
  let analyzeMode = null;
  let currentDraft = null;
  // Which history entry the big figure and the code editor show. null means
  // "the latest", which is also what a newly added entry switches to.
  let selectedEntry = null;
  let knownHistoryLength = 0;
  let lastHistory = [];
  let analyzeMeasurementsCount = 0;
  // The figure and code panes are both always visible (an IDE-style split,
  // not a toggle), so the editor needs its own notion of what it currently
  // shows: the text in the box right now, which history entry (if any) that
  // text was fetched from, and -- while editorEntry is "pending" (New
  // analysis, or a kept figure reopened to edit) -- the figure to preview
  // above it, since currentDraft's own figure may be a different, unrelated
  // entry at that point.
  let editorText = null;
  let editorEntry = null; // an entry number, "pending", or null (nothing loaded)
  let pendingPreviewSvg = null;
  let runOutput = null; // the last run's own stdout/stderr, shown whether it succeeded or failed
  let runOutputIsError = false;
  // What the next Run should save as while editorEntry is "pending" -- i.e.
  // there is no currentDraft entry the text was loaded from to read
  // output_name/caption/conditions_shown off of instead.
  let pendingMeta = { output_name: "analysis", caption: "", conditions_shown: [] };

  function appendAnalyzeChatMsg(role, text) {
    const div = document.createElement("div");
    div.className = `chat-msg ${role}`;
    div.textContent = text;
    analyzeChatLog.appendChild(div);
    analyzeChatLog.scrollTop = analyzeChatLog.scrollHeight;
    return div;
  }

  // Figure (top) and code (bottom) render independently now, since both are
  // always visible side by side rather than toggled: see the editorEntry
  // comment above for why the figure shown here isn't always currentDraft's.
  function renderAnalyzeFigure() {
    renderVersionsRow();
    analyzeFigurePane.innerHTML = "";
    analyzeEnlargeBtn.disabled = true;
    const svg = editorEntry === "pending" ? pendingPreviewSvg : currentDraft ? currentDraft.svg : null;
    if (!svg) {
      const empty = document.createElement("p");
      empty.id = "analyze-draft-empty";
      if (analyzeMeasurementsCount === 0) {
        // Nothing to analyze yet: say so, and put the way to add data right
        // here, instead of leaving a blank workspace.
        empty.textContent = "No data yet. Add a measurement (a link to a table, or a file) to analyze it here. ";
        const addBtn = document.createElement("button");
        addBtn.type = "button";
        addBtn.className = "btn btn-primary";
        addBtn.textContent = "Add your data";
        addBtn.addEventListener("click", () => document.getElementById("attach-measurement-btn").click());
        empty.appendChild(document.createElement("br"));
        empty.appendChild(addBtn);
      } else {
        empty.textContent = "Ask the assistant for a plot, or click New analysis, to see a figure here.";
      }
      analyzeFigurePane.appendChild(empty);
      return;
    }
    const img = document.createElement("img");
    img.src = `${containerUrl(svg)}?t=${Date.now()}`;
    img.alt = "Figure";
    img.addEventListener("click", enlargeFigure);
    analyzeFigurePane.appendChild(img);
    analyzeEnlargeBtn.disabled = false;
  }

  function enlargeFigure() {
    const shown = analyzeFigurePane.querySelector("img");
    if (!shown) return;
    analyzeEnlargeDialog.querySelector("img").src = shown.src;
    analyzeEnlargeDialog.showModal();
  }

  // An editable script, not a read-only dump: JUPYTER-EDITOR-SCOPE.md first
  // tried a real embedded Jupyter server here, but at the scope this screen
  // actually needs -- one script, re-run fresh each time, no incremental
  // kernel state -- that was a lot of process, dependency, and
  // light-on-dark visual mismatch for what an editor plus Run does with
  // the same run_cdk_draft function chat already calls. The editor is made
  // once and kept, so a re-render does not move the cursor or lose Undo.
  function renderAnalyzeCodeEditor() {
    const empty = editorText == null;
    analyzeCodeEmpty.hidden = !empty;
    analyzeEditorMount.hidden = empty;
    if (!empty) editor.setValue(editorText);
    // Whatever the script printed, success or failure: the backend
    // already captures this as run_cdk_draft's own "log" field, so a
    // plain print(cdk.__version__), or any other exploratory print,
    // shows up here instead of being silently discarded.
    analyzeOutputWrap.hidden = empty || !runOutput;
    analyzeRunOutput.textContent = runOutput || "";
    analyzeRunOutput.className = runOutputIsError ? "error" : "";
    if (runOutput && runOutputIsError) analyzeOutputWrap.open = true;
  }

  // Typing makes this a pending session, so that a reload (a new chat draft,
  // or coming back to this screen) leaves the unrun edits alone.
  function onEditorChange(text) {
    editorText = text;
    editorDirty = true;
    if (editorEntry === "pending" || !currentDraft) return;
    pendingMeta = currentDraft;
    pendingPreviewSvg = currentDraft.svg;
    editorEntry = "pending";
    const savedFigure = keptFigureNamed(pendingMeta.output_name);
    analyzeDraftSubtitle.textContent = savedFigure
      ? `Editing ${savedFigure.output_name} (saved v${savedFigure.version}). Script edited, not run yet.`
      : "Script edited, not run yet";
    updateKeepButtonState();
  }

  // Resolves true only for the action button: Cancel and Escape are both "no".
  const confirmDialog = document.getElementById("confirm-dialog");
  function askToConfirm(title, body, action) {
    document.getElementById("confirm-title").textContent = title;
    document.getElementById("confirm-body").textContent = body;
    document.getElementById("confirm-ok-btn").textContent = action;
    confirmDialog.returnValue = "";
    confirmDialog.showModal();
    return new Promise((resolve) => {
      confirmDialog.addEventListener("close", () => resolve(confirmDialog.returnValue === "ok"), { once: true });
    });
  }

  async function mayDiscardEdits() {
    if (editorDirty && !(await askToConfirm(
      "Discard your edits?", "You have not run the changes to this script. They will be lost.", "Discard edits"
    ))) return false;
    editorDirty = false;
    return true;
  }

  function updateKeepButtonState() {
    // Nothing to keep while the editor is showing a pending, not-yet-run
    // script -- a brand new one has no entry at all, and a reopened kept
    // figure is already kept, so either needs a successful Run first.
    analyzeKeepBtn.disabled =
      editorEntry === "pending" || !currentDraft || !!(currentDraft && currentDraft.kept_as);
    // A draft that changes a saved figure saves as its next version, or as a
    // separate figure if the scientist prefers.
    const saved = currentDraft && !currentDraft.kept_as && editorEntry !== "pending"
      ? keptFigureNamed(currentDraft.output_name)
      : null;
    analyzeKeepBtn.textContent = saved ? `Save as v${saved.version + 1}` : "Keep figure";
    analyzeKeepNewBtn.hidden = !saved;
  }

  function renderAnalyzeRecord() {
    analyzeRecord.innerHTML = "";
    if (!currentDraft) {
      const empty = document.createElement("p");
      empty.id = "analyze-record-empty";
      empty.textContent = "No draft yet. Ask the assistant for a plot.";
      analyzeRecord.appendChild(empty);
      return;
    }
    const rows = [
      ["Figure ID", `${(analyzeExperimentId || "").slice(0, 8)}/${currentDraft.output_name}`],
      [
        "Platemap version",
        `v${analyzeManifestVersion ?? "?"}${analyzeMode ? ` (${analyzeMode})` : ""}`,
      ],
      ["CDK version", currentDraft.cdk_version || "—"],
      ...(currentDraft.sources || []).map((src) => [
        src.role,
        `${src.path}\n${src.sha256 ? `sha256 ${src.sha256}… · ` : ""}${src.size_bytes >= 1e6 ? `${(src.size_bytes / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(src.size_bytes / 1e3))} KB`}` +
          (src.note ? `\n${src.note}` : ""),
      ]),
      ["Conditions shown", (currentDraft.conditions_shown || []).join(", ") || "—"],
    ];
    for (const [label, value] of rows) {
      const row = document.createElement("div");
      row.className = "record-row";
      const l = document.createElement("label");
      l.textContent = label;
      const v = document.createElement("div");
      v.className = "record-value";
      v.textContent = value;
      row.appendChild(l);
      row.appendChild(v);
      analyzeRecord.appendChild(row);
    }
    if (currentDraft.py) {
      // The script that made this figure, so the record points at the exact
      // code and not just the data it read.
      const codeRow = document.createElement("div");
      codeRow.className = "record-row";
      const codeLabel = document.createElement("label");
      codeLabel.textContent = "Code";
      const codeValue = document.createElement("div");
      codeValue.className = "record-value";
      const codeLink = document.createElement("a");
      codeLink.href = containerUrl(currentDraft.py);
      codeLink.target = "_blank";
      codeLink.rel = "noopener";
      codeLink.textContent = currentDraft.py;
      codeLink.title = "Open the script that generated this figure";
      codeValue.appendChild(codeLink);
      codeRow.appendChild(codeLabel);
      codeRow.appendChild(codeValue);
      analyzeRecord.appendChild(codeRow);
    }
    const captionRow = document.createElement("div");
    captionRow.className = "record-row";
    const captionLabel = document.createElement("label");
    captionLabel.textContent = "Caption";
    const captionInput = document.createElement("textarea");
    captionInput.id = "analyze-caption-input";
    captionInput.value = currentDraft.caption || "";
    captionRow.appendChild(captionLabel);
    captionRow.appendChild(captionInput);
    analyzeRecord.appendChild(captionRow);
    const note = document.createElement("p");
    note.className = "note";
    note.style.margin = "0";
    note.textContent = "Edit the caption before you keep the figure.";
    analyzeRecord.appendChild(note);
  }

  // Puts a saved figure's script and image in the editor.
  async function openSavedFigure(fig) {
    analyzeStatus.textContent = "Loading this figure's analysis…";
    try {
      const res = await fetch(containerUrl(fig.py));
      if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
      const script = await res.text();
      analyzeStatus.textContent = "";
      enterCodeEditSession(
        script,
        {
          output_name: fig.output_name,
          caption: fig.caption || "",
          conditions_shown: fig.conditions_shown || [],
        },
        `Editing saved figure ${fig.output_name} (v${fig.version}). Run to preview a change.`,
        fig.image
      );
    } catch (err) {
      analyzeStatus.textContent = `Could not load that figure's script: ${err.message}`;
    }
  }

  function renderAnalyzeKept(kept) {
    // A count on the rail's Figures button, so a closed panel still shows
    // that this experiment has saved figures.
    const figuresBadge = document.getElementById("analyze-figures-badge");
    figuresBadge.textContent = kept.length;
    figuresBadge.hidden = !kept.length;
    figuresBadge.title = `${kept.length} saved figure${kept.length === 1 ? "" : "s"}`;
    analyzeKeptGrid.innerHTML = "";
    analyzeKeptEmpty.style.display = kept.length ? "none" : "block";
    for (const fig of kept) {
      const card = document.createElement("div");
      card.className = "analyze-kept-card";
      if (fig.kind === "microscopy") {
        // No plate-reader code to reopen for a crop -- reopens the same
        // well in the microscopy viewer instead, so clicking it is still
        // useful, just not the plate-reader edit session.
        card.title = `${fig.caption || fig.output_name} (click to reopen this well)`;
        card.addEventListener("click", () => {
          setAnalyzeMode("microscopy");
          microscopyActiveLabel = fig.well_label;
          analyzeStoreInput.value = fig.source || "";
          analyzeMicroscopySubtitle.textContent = fig.well_label || "";
          renderMicroscopyWells();
          mountVizarrSource(fig.source, fig.colors, fig.contrast_limits);
        });
      } else {
        card.title = `${fig.caption || fig.output_name} (click to reopen its analysis)`;
        card.addEventListener("click", async () => {
          if (!(await mayDiscardEdits())) return;
          setAnalyzeMode("platereader");
          openSavedFigure(fig);
        });
      }
      const img = document.createElement("img");
      img.src = containerUrl(fig.image);
      img.alt = fig.caption || fig.output_name;
      card.appendChild(img);
      const label = document.createElement("div");
      label.className = "analyze-kept-card-label";
      label.textContent = fig.output_name;
      if (fig.kind !== "microscopy" && fig.version > 1) {
        const tag = document.createElement("span");
        tag.className = "version-tag";
        tag.textContent = `v${fig.version}`;
        tag.title = `Version ${fig.version}. ${fig.earlier_versions.length} earlier version${fig.earlier_versions.length === 1 ? "" : "s"} kept.`;
        label.appendChild(tag);
      }
      const removeBtn = document.createElement("button");
      removeBtn.className = "btn btn-sm btn-quiet";
      removeBtn.type = "button";
      removeBtn.textContent = "\u2715";
      removeBtn.title = "Remove this figure from the experiment";
      removeBtn.setAttribute("aria-label", `Remove figure ${fig.output_name}`);
      removeBtn.addEventListener("click", (event) => {
        event.stopPropagation();
        removeKeptFigure(fig);
      });
      const footer = document.createElement("div");
      footer.className = "analyze-history-card-footer";
      footer.append(label, removeBtn);
      card.appendChild(footer);
      analyzeKeptGrid.appendChild(card);
    }
  }

  // Every entry but the latest: the latest one is "Draft figure," above,
  // with its own full editor. Earlier entries, from this same back-and-forth
  // with the assistant (or earlier manual Run clicks), stay visible here so
  // keeping #1 does not cost the ability to also look at, or keep, #3 and
  // #4 -- the whole reason run_cdk_draft now appends instead of overwriting.
  function renderAnalyzeHistory(history) {
    const earlier = history;
    analyzeHistoryGrid.innerHTML = "";
    analyzeHistoryEmpty.style.display = earlier.length ? "none" : "block";
    analyzeDiscardAllBtn.hidden = !earlier.length;
    for (const entry of earlier) {
      const card = document.createElement("div");
      card.className = "analyze-history-card";
      if (currentDraft && entry.entry === currentDraft.entry && editorEntry !== "pending") {
        card.classList.add("selected");
      }
      card.title = "Click to show this figure and its code";
      card.style.cursor = "pointer";
      card.addEventListener("click", async (event) => {
        if (event.target.closest("button") || !(await mayDiscardEdits())) return;
        selectedEntry = entry.entry;
        // Leaving a pending session (New analysis, a reopened kept figure):
        // forget it so the refetch below loads this entry's own script.
        editorEntry = null;
        loadAnalyzeState();
      });
      const img = document.createElement("img");
      img.src = containerUrl(entry.svg);
      img.alt = entry.caption || entry.output_name;
      img.title = entry.caption || entry.output_name;
      card.appendChild(img);
      const footer = document.createElement("div");
      footer.className = "analyze-history-card-footer";
      const label = document.createElement("div");
      label.className = "analyze-history-card-label";
      label.textContent = entry.output_name;
      label.title = entry.output_name;
      footer.appendChild(label);
      if (entry.kept_as) {
        const badge = document.createElement("span");
        badge.className = "analyze-history-kept-badge";
        badge.textContent = `Kept as ${entry.kept_as}`;
        footer.appendChild(badge);
      } else {
        const keepBtn = document.createElement("button");
        keepBtn.className = "btn btn-sm analyze-history-keep-btn";
        keepBtn.type = "button";
        keepBtn.textContent = "Keep";
        keepBtn.addEventListener("click", () => keepDraftEntry(entry, keepBtn));
        footer.appendChild(keepBtn);
      }
      const discardBtn = document.createElement("button");
      discardBtn.className = "btn btn-sm btn-quiet";
      discardBtn.type = "button";
      discardBtn.textContent = "\u2715";
      discardBtn.title = "Discard this draft";
      discardBtn.setAttribute("aria-label", `Discard draft ${entry.entry}`);
      discardBtn.addEventListener("click", () => discardDrafts(entry.entry));
      const actions = document.createElement("div");
      actions.className = "analyze-history-actions";
      if (footer.lastChild !== label) actions.appendChild(footer.lastChild);
      actions.appendChild(discardBtn);
      footer.appendChild(actions);
      card.appendChild(footer);
      analyzeHistoryGrid.appendChild(card);
    }
  }

  async function removeKeptFigure(fig) {
    const warning = fig.in_writeup
      ? " Your write-up uses this figure, and will show a missing image until you take it out on the Write screen."
      : "";
    const sure = await askToConfirm(
      `Are you sure you want to remove ${fig.output_name}?`,
      `It leaves this experiment. A copy stays in the _removed folder.${warning}`,
      "Remove figure"
    );
    if (!sure) return;
    let result;
    try {
      result = await api("/api/analyze/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, output_name: fig.output_name }),
      });
    } catch (err) {
      analyzeStatus.textContent = `Could not remove: ${err.message}`;
      return;
    }
    if (editorEntry === "pending" && pendingPreviewSvg === fig.image) pendingPreviewSvg = null;
    await loadAnalyzeState();
    analyzeStatus.textContent = `Removed. A copy is in ${result.moved_to}/ in the experiment folder.`;
  }

  // entry is a draft's number, or null for every draft.
  async function discardDrafts(entry) {
    const sure = await askToConfirm(
      entry == null ? "Are you sure you want to discard all drafts?" : "Are you sure you want to discard this draft?",
      `${entry == null ? "The drafts and their scripts" : "The draft and its script"} cannot be recovered. Kept figures stay.`,
      entry == null ? "Discard all" : "Discard draft"
    );
    if (!sure) return;
    try {
      await api("/api/analyze/discard", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, entry }),
      });
    } catch (err) {
      analyzeStatus.textContent = `Could not discard: ${err.message}`;
      return;
    }
    // If the draft on screen is gone, let the reload choose what to show. A
    // number can be used again, so the old one must not look current. Unrun
    // edits stay in the editor, without the discarded figure beside them.
    const onScreen = currentDraft && (entry == null || entry === currentDraft.entry);
    if (entry == null || entry === selectedEntry) selectedEntry = null;
    if (editorEntry === "pending") {
      if (onScreen && pendingPreviewSvg === currentDraft.svg) {
        pendingPreviewSvg = null;
        analyzeRecordWrap.hidden = true;
      }
    } else if (onScreen) {
      editorEntry = null;
    }
    await loadAnalyzeState();
  }
  const analyzeDiscardAllBtn = document.getElementById("analyze-discard-all-btn");
  analyzeDiscardAllBtn.addEventListener("click", () => discardDrafts(null));

  async function keepDraftEntry(entry, triggerBtn, nameOverride = null) {
    if (triggerBtn) triggerBtn.disabled = true;
    analyzeStatus.textContent = "Keeping…";
    try {
      await api("/api/analyze/keep", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          container: CONTAINER,
          entry: entry.entry,
          output_name: nameOverride || entry.output_name,
          caption: entry.caption,
        }),
      });
      analyzeStatus.textContent = "Kept.";
      await loadAnalyzeState();
    } catch (err) {
      analyzeStatus.textContent = `Could not keep this draft: ${err.message}`;
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  // Always at the top of Analyze, before any draft exists: which data and which
  // platemap an analysis here will be based on.
  function renderAnalyzeInputs(inputs) {
    const box = document.getElementById("analyze-inputs");
    box.innerHTML = "";
    const title = document.createElement("p");
    title.className = "inputs-title";
    title.textContent = "Analysis is based on";
    box.appendChild(title);

    const item = (role, link, metaLines, warn) => {
      const el = document.createElement("div");
      el.className = "inputs-item";
      const r = document.createElement("span");
      r.className = "inputs-role";
      r.textContent = role;
      el.appendChild(r);
      if (link) {
        const l = document.createElement("span");
        l.className = "inputs-link";
        l.textContent = link;
        l.title = link;
        el.appendChild(l);
      }
      for (const line of metaLines) {
        const m = document.createElement("span");
        m.className = "inputs-meta";
        m.textContent = line;
        el.appendChild(m);
      }
      if (warn) {
        const w = document.createElement("span");
        w.className = "inputs-warn";
        w.textContent = warn;
        el.appendChild(w);
      }
      box.appendChild(el);
    };
    const size = (n) => (n >= 1e6 ? `${(n / 1e6).toFixed(0)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`);

    if (!inputs.measurements.length) {
      item("Data", null, ["No data attached yet."]);
    } else if (inputs.measurements.every((m) => !m.link)) {
      item("Data", null, ["No data table attached yet."]);
    }
    for (const m of inputs.measurements) {
      if (!m.link) {
        item("Image store (zarr)", m.image_store, ["Open the Image viewer tab to see its wells."]);
        continue;
      }
      const meta = [m.instrument && m.instrument !== "unspecified" ? `Instrument: ${m.instrument}` : null];
      const marks = [];
      if (m.size_bytes) marks.push(size(m.size_bytes));
      if (m.sha256) marks.push(`sha256 ${m.sha256}…`);
      if (m.has_etag) marks.push("ETag recorded");
      marks.push(m.is_url ? "linked, not copied" : "local file");
      meta.push(marks.join(" · "));
      if (m.note) meta.push(m.note);
      item("Data", m.link, meta.filter(Boolean));
      if (m.image_store) {
        item("Image store (zarr)", m.image_store, ["Open the Image viewer tab to see its wells."]);
      }
    }
    if (inputs.local_files.length) {
      item(
        "Loaded for figures",
        null,
        inputs.local_files.map((f) => `${f.path} (${size(f.size_bytes)})`)
      );
    }
    const linkedOnly = inputs.measurements.some((m) => m.is_url) && !inputs.local_files.length;
    if (linkedOnly) {
      item(
        "Heads up",
        null,
        [],
        "A link is a reference. Figures here cannot read it. Use the desktop app, or put a copy in measurements/."
      );
    }
    if (inputs.platemap) {
      item("Platemap", inputs.platemap.path, [
        `${inputs.platemap.wells} wells · sha256 ${inputs.platemap.sha256}…`,
      ]);
    } else {
      item("Platemap", null, ["No platemap yet. Add one in Design."]);
    }
    const add = document.createElement("button");
    add.type = "button";
    add.className = "btn btn-sm";
    add.textContent = inputs.measurements.length ? "Add more data" : "Add your data";
    add.addEventListener("click", () => document.getElementById("attach-measurement-btn").click());
    box.appendChild(add);
  }

  async function loadAnalyzeState(opts = {}) {
    analyzeStatus.textContent = "Loading…";
    try {
      const state = await api(`/api/analyze?container=${encodeURIComponent(CONTAINER)}`);
      analyzeKept = state.kept || [];
      analyzeExperimentId = state.id;
      analyzeManifestVersion = state.manifest_version;
      analyzeMode = state.mode;
      // The latest entry is "Draft figure," with its own editor; anything
      // earlier shows in the history grid below instead (renderAnalyzeHistory).
      const history = state.history || [];
      const hasNewDraft = history.length > knownHistoryLength;
      if (hasNewDraft) selectedEntry = null;
      knownHistoryLength = history.length;
      lastHistory = history;
      analyzeMeasurementsCount = state.measurements_count ?? 0;
      renderAnalyzeInputs(state.inputs);
      linkedImageStore = state.image_store || "";
      if (state.image_store && !analyzeStoreInput.value) analyzeStoreInput.value = state.image_store;
      currentDraft =
        (selectedEntry != null && history.find((h) => h.entry === selectedEntry)) ||
        (history.length ? history[history.length - 1] : null);
      // A draft the assistant just wrote for the figure that was open takes
      // the editor's place: it is that figure's next edit, not a new figure.
      const latestDraft = history.length ? history[history.length - 1] : null;
      const adopted = hasNewDraft && opts.adoptFor && latestDraft && latestDraft.output_name === opts.adoptFor;
      if (adopted) {
        editorEntry = null;
        editorDirty = false;
        pendingPreviewSvg = null;
      }
      // A pending, not-yet-run edit session (New analysis, or a reopened
      // kept figure) owns the editor until it is run -- any other reload
      // (a fresh chat-written draft, a Keep) refreshes the editor from the
      // server's own copy of whatever is now the current entry instead.
      if (editorEntry !== "pending") {
        if (currentDraft && editorEntry !== currentDraft.entry) {
          const res = await fetch(containerUrl(currentDraft.py));
          editorText = res.ok ? await res.text() : "(could not load the script)";
          editorEntry = currentDraft.entry;
          runOutput = null;
        } else if (!currentDraft) {
          editorText = null;
          editorEntry = null;
          runOutput = null;
        }
      }
      if (editorEntry !== "pending") analyzeRecordWrap.hidden = false;
      analyzeRunBtn.disabled = editorText == null;
      updateKeepButtonState();
      // A pending edit session already has its own, more specific subtitle
      // (set by enterCodeEditSession), unrelated to currentDraft's own
      // status -- leave it alone rather than stomping it with "Kept as X"
      // for some other entry entirely.
      if (editorEntry !== "pending") {
        analyzeDraftSubtitle.textContent = currentDraft ? describeDraft(currentDraft) : "";
      }
      renderAnalyzeFigure();
      renderAnalyzeCodeEditor();
      renderAnalyzeRecord();
      renderAnalyzeHistory(history);
      renderAnalyzeKept(state.kept);
      analyzeStatus.textContent = adopted
        ? `The assistant changed ${opts.adoptFor}. It is not saved until you save it.`
        : hasNewDraft && editorEntry === "pending"
          ? `The assistant made a new figure${latestDraft ? `, ${latestDraft.output_name}` : ""}. The script you have open is unchanged. The new one is under Figures.`
          : "";
      // An experiment that already has saved figures opens on one of them,
      // not on an empty editor. Once per page, and never over something open.
      if (!autoOpenedFigure && editorEntry === null && !currentDraft && analyzeScreen.dataset.mode === "platereader") {
        const first = analyzeKept.find((f) => f.kind !== "microscopy" && f.py);
        if (first) {
          autoOpenedFigure = true;
          await openSavedFigure(first);
        }
      }
    } catch (err) {
      analyzeStatus.textContent = `Could not load: ${err.message}`;
    }
  }

  // Fills the picker with the store's wells that are not added yet.
  function renderWellPicker() {
    const have = new Set(microscopyWells.map((w) => w.label));
    const open = storeWells.filter((w) => !have.has(w.label));
    analyzeWellPicker.length = 1;
    for (const w of open) {
      const opt = document.createElement("option");
      opt.value = w.label;
      opt.textContent = w.label;
      analyzeWellPicker.appendChild(opt);
    }
    analyzeWellPicker.disabled = !open.length;
    analyzeWellPickerNote.textContent = !linkedImageStore
      ? "Link an image store with Add data to pick its wells here."
      : !storeWells.length
        ? "Could not read a well list from the linked image store."
        : open.length
          ? ""
          : "Every well in the store is added.";
  }

  function renderMicroscopyWells() {
    renderWellPicker();
    analyzeWellList.innerHTML = "";
    analyzeWellEmpty.style.display = microscopyWells.length ? "none" : "block";
    for (const well of microscopyWells) {
      const row = document.createElement("div");
      row.className = "analyze-well-row" + (well.label === microscopyActiveLabel ? " active" : "");

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "analyze-well-row-open";
      openBtn.textContent = well.label;
      openBtn.title = well.source;
      openBtn.addEventListener("click", () => openMicroscopyWell(well));
      row.appendChild(openBtn);

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "analyze-well-row-remove";
      removeBtn.textContent = "×";
      removeBtn.setAttribute("aria-label", `Remove well ${well.label}`);
      removeBtn.addEventListener("click", () => removeMicroscopyWell(well.label));
      row.appendChild(removeBtn);

      analyzeWellList.appendChild(row);
    }
  }

  async function loadMicroscopyState() {
    try {
      const state = await api(`/api/microscopy?container=${encodeURIComponent(CONTAINER)}`);
      microscopyWells = state.wells || [];
      renderMicroscopyWells();
      try {
        const sw = await api(`/api/microscopy/store-wells?container=${encodeURIComponent(CONTAINER)}`);
        storeWells = sw.wells || [];
        linkedImageStore = sw.store || linkedImageStore;
      } catch {
        storeWells = [];
      }
      renderMicroscopyWells();
    } catch (err) {
      analyzeWellEmpty.textContent = `Could not load wells: ${err.message}`;
      analyzeWellEmpty.style.display = "block";
    }
  }

  // The vendored vizarr viewer sizes its own canvas against its container's
  // size at the moment it is created, and never measures it again, so a
  // mount while #analyze-main-microscopy is hidden (behind the plate-reader
  // toggle state) would render blank for good. unmountVizarr always runs
  // before a new mount and on every switch away from microscopy mode.
  async function unmountVizarr() {
    vizarrMountGeneration += 1; // supersede any render() still in flight
    if (!vizarrTeardown) return;
    const teardown = vizarrTeardown;
    vizarrTeardown = null;
    await teardown();
    // The wrapper's own cleanup destroys vizarr's canvas but never removes
    // the <div> it created inside el, so this mount would otherwise keep an
    // empty husk element around between viewers.
    analyzeVizarrMount.innerHTML = "";
    analyzeVizarrFitBtn.disabled = true;
    analyzeVizarrSelectBtn.disabled = true;
    exitSelectMode();
  }

  async function mountVizarrSource(source, colors, contrast_limits) {
    await unmountVizarr();
    const generation = vizarrMountGeneration;
    // unmountVizarr only clears the mount once something it tore down was
    // there. The very first call in a session has nothing to tear down, so
    // the mount still carries its static placeholder markup from
    // index.html at that point -- clear it here too, unconditionally,
    // before deciding what belongs in the mount next.
    analyzeVizarrMount.innerHTML = "";
    if (!source) {
      const empty = document.createElement("p");
      empty.id = "analyze-vizarr-empty";
      empty.textContent = "Add a well on the left, or paste a store URL above, to open a viewer here.";
      analyzeVizarrMount.appendChild(empty);
      return;
    }
    try {
      const model = makeModel({ source, height: "100%", menuOpen: true, colors, contrast_limits });
      const teardown = await vizarrWidget.render({ model, el: analyzeVizarrMount });
      // A later switch away (or to a different well) ran while this render()
      // was still in flight: its own unmountVizarr already bumped the
      // generation and cannot have seen this teardown, so run it now instead
      // of leaking a mounted viewer nothing will ever clean up.
      if (generation !== vizarrMountGeneration) {
        await teardown();
        return;
      }
      vizarrTeardown = teardown;
      analyzeVizarrFitBtn.disabled = false;
      // Exporting looks the well up by label (export_microscopy_crop), which
      // a bare Store+Load source does not have. Colors and contrast come
      // from the viewer's own sliders at export time.
      analyzeVizarrSelectBtn.disabled = !microscopyActiveLabel;
    } catch (err) {
      analyzeVizarrMount.innerHTML = "";
      const errorEl = document.createElement("p");
      errorEl.id = "analyze-vizarr-empty";
      errorEl.textContent = `Could not open that store: ${err.message}`;
      analyzeVizarrMount.appendChild(errorEl);
    }
  }

  function openMicroscopyWell(well) {
    microscopyActiveLabel = well.label;
    analyzeStoreInput.value = well.source;
    analyzeMicroscopySubtitle.textContent = well.label;
    renderMicroscopyWells();
    mountVizarrSource(well.source, well.colors, well.contrast_limits);
  }

  // Picking a well adds it at once. Its URL always comes from the store, and
  // its colors and contrast are whatever the viewer's own sliders say.
  analyzeWellPicker.addEventListener("change", async () => {
    const label = analyzeWellPicker.value;
    analyzeWellPicker.value = "";
    const well = storeWells.find((w) => w.label === label);
    if (!well) return;
    try {
      const state = await api("/api/microscopy/well", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, label: well.label, source: well.source }),
      });
      microscopyWells = state.wells || [];
      renderMicroscopyWells();
      const added = microscopyWells.find((w) => w.label === well.label);
      if (added) openMicroscopyWell(added);
    } catch (err) {
      analyzeWellEmpty.textContent = `Could not add that well: ${err.message}`;
      analyzeWellEmpty.style.display = "block";
    }
  });

  async function removeMicroscopyWell(label) {
    const state = await api("/api/microscopy/well", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ container: CONTAINER, label, source: "" }),
    });
    microscopyWells = state.wells || [];
    if (microscopyActiveLabel === label) {
      microscopyActiveLabel = null;
      analyzeMicroscopySubtitle.textContent = "No well open";
      mountVizarrSource(null);
    }
    renderMicroscopyWells();
  }

  analyzeStoreLoadBtn.addEventListener("click", () => {
    microscopyActiveLabel = null;
    const source = analyzeStoreInput.value.trim();
    analyzeMicroscopySubtitle.textContent = source || "No well open";
    renderMicroscopyWells();
    mountVizarrSource(source);
  });

  analyzeVizarrFitBtn.addEventListener("click", () => vizarrTeardown?.fitToView?.());

  // Converts a dragged screen rectangle to the open well's own full-resolution
  // (s0) pixel coordinates, the same space vizarr's own `target` uses (see
  // vizarr-viewer.mjs's getViewState doc comment for the zoom convention this
  // inverts): screenCssPx = dataPx * 2**zoom, origin at the canvas's own
  // CSS-pixel center.
  function screenRectToDataBbox(screenRect) {
    const canvas = analyzeVizarrMount.querySelector("canvas");
    const viewState = vizarrTeardown?.getViewState?.();
    if (!canvas || !viewState) return null;
    const canvasRect = canvas.getBoundingClientRect();
    const cssPxPerDataUnit = 2 ** viewState.zoom;
    const toData = (clientX, clientY) => [
      viewState.target[0] + (clientX - canvasRect.left - canvasRect.width / 2) / cssPxPerDataUnit,
      viewState.target[1] + (clientY - canvasRect.top - canvasRect.height / 2) / cssPxPerDataUnit,
    ];
    const [dataX0, dataY0] = toData(screenRect.left, screenRect.top);
    const [dataX1, dataY1] = toData(screenRect.right, screenRect.bottom);
    return [
      Math.round(Math.min(dataX0, dataX1)),
      Math.round(Math.min(dataY0, dataY1)),
      Math.round(Math.max(dataX0, dataX1)),
      Math.round(Math.max(dataY0, dataY1)),
    ];
  }

  function exitSelectMode() {
    analyzeVizarrSelectOverlay.classList.remove("active");
    analyzeVizarrSelectRect.style.display = "none";
    analyzeCropExportForm.style.display = "none";
    analyzeCropNameInput.value = "";
    analyzeCropCaptionInput.value = "";
    cropSelection = null;
    cropDragStart = null;
    analyzeVizarrSelectBtn.textContent = "Select region";
  }

  analyzeVizarrSelectBtn.addEventListener("click", () => {
    const entering = !analyzeVizarrSelectOverlay.classList.contains("active");
    exitSelectMode();
    if (entering) {
      analyzeVizarrSelectOverlay.classList.add("active");
      analyzeVizarrSelectBtn.textContent = "Cancel selecting";
    }
  });

  analyzeVizarrSelectOverlay.addEventListener("mousedown", (event) => {
    const overlayRect = analyzeVizarrSelectOverlay.getBoundingClientRect();
    cropDragStart = { x: event.clientX, y: event.clientY };
    Object.assign(analyzeVizarrSelectRect.style, {
      left: `${event.clientX - overlayRect.left}px`,
      top: `${event.clientY - overlayRect.top}px`,
      width: "0px",
      height: "0px",
      display: "block",
    });
    analyzeCropExportForm.style.display = "none";
  });

  analyzeVizarrSelectOverlay.addEventListener("mousemove", (event) => {
    if (!cropDragStart) return;
    const overlayRect = analyzeVizarrSelectOverlay.getBoundingClientRect();
    Object.assign(analyzeVizarrSelectRect.style, {
      left: `${Math.min(cropDragStart.x, event.clientX) - overlayRect.left}px`,
      top: `${Math.min(cropDragStart.y, event.clientY) - overlayRect.top}px`,
      width: `${Math.abs(event.clientX - cropDragStart.x)}px`,
      height: `${Math.abs(event.clientY - cropDragStart.y)}px`,
    });
  });

  analyzeVizarrSelectOverlay.addEventListener("mouseup", (event) => {
    if (!cropDragStart) return;
    const start = cropDragStart;
    cropDragStart = null;
    const screenRect = {
      left: Math.min(start.x, event.clientX),
      right: Math.max(start.x, event.clientX),
      top: Math.min(start.y, event.clientY),
      bottom: Math.max(start.y, event.clientY),
    };
    // Too small to be an intentional drag -- a plain click on the overlay,
    // not a selection.
    if (screenRect.right - screenRect.left < 8 || screenRect.bottom - screenRect.top < 8) {
      analyzeVizarrSelectRect.style.display = "none";
      return;
    }
    cropSelection = screenRectToDataBbox(screenRect);
    if (!cropSelection) {
      analyzeStatus.textContent = "Could not read the current view to place that selection.";
      return;
    }
    analyzeCropExportForm.style.display = "flex";
    analyzeCropNameInput.focus();
  });

  analyzeCropCancelBtn.addEventListener("click", () => {
    analyzeVizarrSelectRect.style.display = "none";
    analyzeCropExportForm.style.display = "none";
    cropSelection = null;
  });

  analyzeCropExportForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!cropSelection || !microscopyActiveLabel) return;
    const outputName = analyzeCropNameInput.value.trim();
    if (!outputName) return;
    const caption = analyzeCropCaptionInput.value.trim();
    const exportBtn = document.getElementById("analyze-crop-export-btn");
    exportBtn.disabled = true;
    exportBtn.textContent = "Exporting…";
    analyzeStatus.textContent = "Exporting this region…";
    try {
      await api("/api/microscopy/crop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          container: CONTAINER,
          well_label: microscopyActiveLabel,
          bbox: cropSelection,
          output_name: outputName,
          caption,
          // What the viewer shows right now, so the export matches the screen.
          ...(vizarrTeardown?.getChannelSettings?.() || {}),
        }),
      });
      analyzeStatus.textContent = "";
      exitSelectMode();
      await loadAnalyzeState();
      showToast(`Exported "${outputName}" to Kept figures. Open the Figures tab to see it.`);
    } catch (err) {
      analyzeStatus.textContent = "";
      showToast(`Could not export that region: ${err.message}`);
    } finally {
      exportBtn.disabled = false;
      exportBtn.textContent = "Export";
    }
  });

  function setAnalyzeMode(mode) {
    analyzeScreen.dataset.mode = mode;
    analyzeModePlatereaderBtn.classList.toggle("active", mode === "platereader");
    analyzeModeMicroscopyBtn.classList.toggle("active", mode === "microscopy");
    if (mode !== "microscopy") {
      unmountVizarr();
    } else if (!vizarrTeardown) {
      // Switched into microscopy with nothing open (a fresh session, or a
      // well closed by switching away earlier): show the hint again rather
      // than leaving the mount empty, since nothing else repopulates it.
      mountVizarrSource(null);
    }
  }

  // The side panel: one of "figures", "data", "chat", or "" for closed. A
  // small window starts closed, so the script and figure get the width.
  const PANEL_KEY = "nucleus-bench-analyze-panel";
  const railButtons = [...document.querySelectorAll(".analyze-rail-btn")];
  function setAnalyzePanel(name) {
    analyzeScreen.dataset.panel = name;
    for (const btn of railButtons) btn.setAttribute("aria-pressed", String(btn.dataset.panel === name));
  }
  for (const btn of railButtons) {
    btn.addEventListener("click", () => {
      const name = analyzeScreen.dataset.panel === btn.dataset.panel ? "" : btn.dataset.panel;
      setAnalyzePanel(name);
      try {
        localStorage.setItem(PANEL_KEY, name);
      } catch {}
    });
  }
  let storedPanel = null;
  try {
    storedPanel = localStorage.getItem(PANEL_KEY);
  } catch {}
  setAnalyzePanel(window.innerWidth < 1200 ? "" : (storedPanel ?? "figures"));

  analyzeModePlatereaderBtn.addEventListener("click", () => setAnalyzeMode("platereader"));
  analyzeModeMicroscopyBtn.addEventListener("click", () => setAnalyzeMode("microscopy"));

  function connectAnalyzeChat() {
    // Same reasoning as connectWriteChat: skip a connection attempt doomed
    // to the server's own "no key configured" error, since the credential
    // banner already covers it.
    if (!anthropicConfigured) return;
    if (analyzeWs && analyzeWs.readyState !== WebSocket.CLOSED) return;
    analyzeWs = new WebSocket(
      `${wsProtocol}//${location.host}/ws/analyze-chat?container=${encodeURIComponent(CONTAINER)}`
    );
    analyzeWs.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "text") {
        if (!analyzeAssistantTurnDiv) analyzeAssistantTurnDiv = appendAnalyzeChatMsg("assistant", "");
        analyzeAssistantTurnDiv.textContent +=
          (analyzeAssistantTurnDiv.textContent ? "\n" : "") + msg.text;
      } else if (msg.type === "tool_use") {
        appendAnalyzeChatMsg("tool_use", `using ${msg.name}`);
      } else if (msg.type === "done") {
        analyzeAssistantTurnDiv = null;
        analyzeChatSend.disabled = false;
        const adoptFor = chatTargetName;
        chatTargetName = null;
        loadAnalyzeState({ adoptFor });
      } else if (msg.type === "error") {
        appendAnalyzeChatMsg("error", msg.message);
        analyzeChatSend.disabled = false;
      }
    });
    analyzeWs.addEventListener("error", () =>
      appendAnalyzeChatMsg("error", "Analyze chat connection failed.")
    );
  }

  document.getElementById("nav-analyze-btn").addEventListener("click", () => {
    showScreen("analyze");
    loadAnalyzeState();
    loadMicroscopyState();
    connectAnalyzeChat();
  });

  analyzeChatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = analyzeChatInput.value.trim();
    if (!text) return;
    if (!(await chatSocketReady(connectAnalyzeChat, () => analyzeWs))) {
      appendAnalyzeChatMsg("error", "Not connected. Add an Anthropic API key in Settings (the ··· menu), then try again.");
      return;
    }
    appendAnalyzeChatMsg("user", text);
    analyzeChatInput.value = "";
    analyzeChatSend.disabled = true;
    // Tell the assistant which figure is open, with the script as it is in
    // the editor right now, so "make it red" changes that script.
    const openName = analyzeScreen.dataset.mode === "platereader" ? openFigureName() : null;
    chatTargetName = openName;
    analyzeWs.send(
      openName
        ? JSON.stringify({
            text,
            editing: {
              name: openName,
              script: editor.getValue(),
              saved_version: keptFigureNamed(openName)?.version ?? null,
            },
          })
        : text
    );
  });

  // Shared by New analysis and "reopen a kept figure": both land on the same
  // pending code-edit state with nothing run yet in this session, differing
  // only in which script, output_name/caption/conditions_shown, and preview
  // figure (a kept figure's own; nothing yet for a brand new script) they
  // start from.
  function enterCodeEditSession(script, meta, subtitle, previewSvg = null) {
    pendingMeta = meta;
    analyzeRecordWrap.hidden = true;
    editorText = script;
    editorEntry = "pending";
    pendingPreviewSvg = previewSvg;
    runOutput = null;
    analyzeDraftSubtitle.textContent = subtitle;
    analyzeRunBtn.disabled = false;
    updateKeepButtonState();
    renderAnalyzeFigure();
    renderAnalyzeCodeEditor();
  }

  analyzeNewBtn.addEventListener("click", async () => {
    if (!(await mayDiscardEdits())) return;
    analyzeStatus.textContent = "Loading a starting script…";
    try {
      const result = await api(
        `/api/analyze/template?container=${encodeURIComponent(CONTAINER)}`
      );
      analyzeStatus.textContent = "";
      enterCodeEditSession(
        result.script,
        { output_name: "analysis", caption: "", conditions_shown: [] },
        "New figure, not run yet"
      );
    } catch (err) {
      analyzeStatus.textContent = `Could not load a starting script: ${err.message}`;
    }
  });

  analyzeRunBtn.addEventListener("click", async () => {
    if (editorText == null || analyzeRunBtn.disabled || analyzeScreen.classList.contains("running")) return;
    // Whatever meta this attempt is targeting -- the entry already loaded,
    // or a pending session's own (New analysis' default, or a reopened kept
    // figure's real name) -- save it as pendingMeta regardless of outcome,
    // so a retry after a failed run keeps targeting the same name instead of
    // silently falling back to the "New analysis" default.
    const meta = editorEntry === "pending" ? pendingMeta : currentDraft;
    pendingMeta = {
      output_name: meta.output_name,
      caption: meta.caption,
      conditions_shown: meta.conditions_shown,
    };
    const script = editor.getValue();
    analyzeRunBtn.disabled = true;
    // A run can take many seconds, so count them: a number that moves shows
    // the app has not stalled.
    const runLabel = analyzeRunBtn.textContent;
    analyzeRunBtn.textContent = "Running";
    analyzeScreen.classList.add("running");
    const started = Date.now();
    const showElapsed = () => {
      analyzeStatus.textContent = `Running your script… ${Math.floor((Date.now() - started) / 1000)} s`;
    };
    showElapsed();
    const ticker = setInterval(showElapsed, 1000);
    try {
      const result = await api("/api/analyze/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, script, ...pendingMeta }),
      });
      clearInterval(ticker);
      analyzeStatus.textContent = "";
      const output = result.ok
        ? (result.log || "(no output)")
        : [result.error, result.log].filter(Boolean).join("\n\n");
      const isError = !result.ok;
      // A script can run fine and draw nothing (a print). The figure shown
      // stays as it was, and the script stays unsaved.
      const madeFigure = result.ok && result.entry != null;
      // A successful run always adds a new numbered entry now (run_cdk_draft
      // never overwrites one in place). Forcing "pending" here skips
      // loadAnalyzeState's own auto-refetch (it would just be overwritten
      // below anyway), so the in-progress script and its own fresh output
      // are never lost to a reload, win or lose.
      editorEntry = "pending";
      // Anything typed while the script ran stays, as unrun edits.
      const typedSince = editor.getValue() !== script;
      editorDirty = typedSince || !madeFigure;
      await loadAnalyzeState();
      editorText = editor.getValue();
      editorEntry = madeFigure && currentDraft && !typedSince ? currentDraft.entry : "pending";
      if (madeFigure && currentDraft) {
        pendingMeta = currentDraft;
        pendingPreviewSvg = currentDraft.svg;
        analyzeRecordWrap.hidden = false;
      }
      runOutput = output;
      runOutputIsError = isError;
      analyzeOutputWrap.open = true;
      // loadAnalyzeState's own subtitle update was skipped above (forcing
      // "pending" skips it too, same as the auto-refetch), so a successful
      // run needs it set explicitly here; a failed one leaves whatever
      // subtitle this pending session already had ("Not run yet", "Editing
      // X"), which is still accurate -- nothing new was actually saved.
      if (madeFigure && currentDraft) {
        analyzeDraftSubtitle.textContent = describeDraft(currentDraft);
      } else if (result.ok) {
        analyzeDraftSubtitle.textContent = "Ran, no figure to save";
      }
      updateKeepButtonState();
      renderAnalyzeFigure();
      renderAnalyzeCodeEditor();
      renderAnalyzeHistory(lastHistory);
    } catch (err) {
      analyzeStatus.textContent = `Run failed: ${err.message}`;
    } finally {
      clearInterval(ticker);
      analyzeScreen.classList.remove("running");
      analyzeRunBtn.textContent = runLabel;
      analyzeRunBtn.disabled = false;
    }
  });

  analyzeKeepNewBtn.addEventListener("click", () => {
    if (!currentDraft) return;
    const captionInput = document.getElementById("analyze-caption-input");
    let name = `${currentDraft.output_name}-copy`;
    for (let n = 2; keptFigureNamed(name); n += 1) name = `${currentDraft.output_name}-copy-${n}`;
    keepDraftEntry(
      {
        entry: currentDraft.entry,
        output_name: currentDraft.output_name,
        caption: captionInput ? captionInput.value : currentDraft.caption,
      },
      analyzeKeepNewBtn,
      name
    );
  });

  analyzeKeepBtn.addEventListener("click", () => {
    if (!currentDraft) return;
    const captionInput = document.getElementById("analyze-caption-input");
    keepDraftEntry(
      {
        entry: currentDraft.entry,
        output_name: currentDraft.output_name,
        caption: captionInput ? captionInput.value : currentDraft.caption,
      },
      analyzeKeepBtn
    );
  });

  // Shared by Analyze's three-column layout (metadata+galleries | chat |
  // figure-over-code) and Design's three-column layout (chat | plate widget
  // | selection+checker), both drag-resizable per the user's own request to
  // be able to tune column widths. Each handle drags one adjacent element's
  // explicit width/height; the column that fills remaining space
  // (#analyze-main, #plate-pane) never needs an explicit, stored size.
  // `reverse` is for a handle whose target sits to its right/below rather
  // than its left/above (e.g. #design-resize-side, before #side-pane): there,
  // dragging right/down must shrink the target instead of growing it.
  function makeResizable(handle, target, axis, storageKey, min, max, reverse = false) {
    const prop = axis === "x" ? "width" : "height";
    try {
      const stored = Number(localStorage.getItem(storageKey));
      if (stored) target.style[prop] = `${Math.max(min, Math.min(max, stored))}px`;
    } catch {
      // Private browsing or blocked storage: fall back to the CSS default.
    }
    let dragging = false;
    let startPos = 0;
    let startSize = 0;
    handle.addEventListener("mousedown", (event) => {
      dragging = true;
      startPos = axis === "x" ? event.clientX : event.clientY;
      startSize = axis === "x" ? target.getBoundingClientRect().width : target.getBoundingClientRect().height;
      handle.classList.add("dragging");
      document.body.style.cursor = axis === "x" ? "col-resize" : "row-resize";
      event.preventDefault();
    });
    window.addEventListener("mousemove", (event) => {
      if (!dragging) return;
      const pos = axis === "x" ? event.clientX : event.clientY;
      const delta = reverse ? startPos - pos : pos - startPos;
      const size = Math.max(min, Math.min(max, startSize + delta));
      target.style[prop] = `${size}px`;
    });
    window.addEventListener("mouseup", () => {
      if (!dragging) return;
      dragging = false;
      handle.classList.remove("dragging");
      document.body.style.cursor = "";
      try {
        localStorage.setItem(storageKey, target.style[prop].replace("px", ""));
      } catch {
        // Nothing to persist to; the resize still applies for this session.
      }
    });
  }
  makeResizable(
    document.getElementById("analyze-resize-side"),
    document.getElementById("analyze-side"),
    "x",
    "analyze-col-side-width",
    200,
    600
  );
  makeResizable(
    document.getElementById("analyze-resize-code"),
    document.getElementById("analyze-code-col"),
    "x",
    "analyze-col-code-width",
    300,
    1400
  );
  makeResizable(
    document.getElementById("design-resize-chat"),
    document.getElementById("chat-pane"),
    "x",
    "design-col-chat-width",
    200,
    600
  );
  makeResizable(
    document.getElementById("design-resize-side"),
    document.getElementById("side-pane"),
    "x",
    "design-col-side-width",
    220,
    700,
    true
  );

  const initial = await api(`/api/platemap?container=${encodeURIComponent(CONTAINER)}`);

  let header = initial.header;
  let rows = initial.rows;
  let workbook = null;
  let activeSheet = 0;

  document.getElementById("experiment-title").textContent =
    initial.experiment || "(untitled — empty plate)";

  const model = makeModel({
    experiment: initial.experiment,
    height: "740px",
    plateSize: 384,
    wells: initial.wells,
    selection: [],
    findings: [],
  });

  widget.render({ model, el: document.getElementById("plate-root") });

  const selectionPanel = document.getElementById("selection-panel");
  const checkerPanel = document.getElementById("checker-panel");

  function rowByWell(wellId) {
    return rows.find((r) => (r.Well ?? "").toUpperCase() === wellId);
  }

  function selectedRows() {
    const keys = new Set(model.get("selection") ?? []);
    return rows.filter((r) => keys.has(wellKeyFromId(r.Well)));
  }

  function renderSelectionPanel() {
    const selected = selectedRows();
    selectionPanel.replaceChildren();
    if (!selected.length) {
      const empty = document.createElement("div");
      empty.id = "empty-selection";
      empty.textContent = "No wells selected.";
      selectionPanel.appendChild(empty);
      return;
    }

    const summary = document.createElement("div");
    summary.className = "selection-summary";
    summary.textContent = `Selected: ${selected.map((r) => r.Well).join(", ")} (${selected.length} well${selected.length === 1 ? "" : "s"})`;
    selectionPanel.appendChild(summary);

    const editable = header.filter((c) => c !== "Well");
    const inputs = new Map();
    for (const column of editable) {
      const values = new Set(selected.map((r) => r[column] ?? ""));
      const wrap = document.createElement("div");
      wrap.className = "field-row";
      const label = document.createElement("label");
      label.textContent = column;
      const input = document.createElement("input");
      input.value = values.size === 1 ? [...values][0] : "";
      input.placeholder = values.size > 1 ? "(mixed)" : "";
      wrap.appendChild(label);
      wrap.appendChild(input);
      selectionPanel.appendChild(wrap);
      inputs.set(column, input);
    }

    const apply = document.createElement("button");
    apply.id = "apply-btn";
    apply.textContent = "Apply to selection";
    apply.addEventListener("click", async () => {
      apply.disabled = true;
      apply.textContent = "Checking…";
      const edits = {};
      for (const [column, input] of inputs) {
        if (input.value !== "" || input.placeholder === "") edits[column] = input.value;
      }
      try {
        const result = await api("/api/write-and-check", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ container: CONTAINER, wells: selected.map((r) => r.Well), edits }),
        });
        applyPlatemapResult(result);
      } catch (err) {
        checkerPanel.textContent = `Write-and-check failed: ${err.message}`;
      } finally {
        apply.disabled = false;
        apply.textContent = "Apply to selection";
      }
    });
    selectionPanel.appendChild(apply);
  }

  // The one place that applies a platemap-shaped API response (header, rows,
  // wells, findings) to app state, so write-and-check, CSV upload, and
  // promoting a workbook sheet can't drift from each other.
  function applyPlatemapResult(result) {
    header = result.header;
    rows = result.rows;
    model.set("wells", result.wells);
    model.set("findings", result.findings);
    model.save_changes();
    renderCheckerPanel(result.findings, result.summary);
    renderSelectionPanel();
  }

  function renderCheckerPanel(findings, summary) {
    checkerPanel.replaceChildren();
    const heading = document.createElement("div");
    heading.className = "checker-heading";
    heading.textContent = summary
      ? `${summary.blocking} blocking, ${summary.warn} warn, ${summary.info} info`
      : "No check run yet.";
    checkerPanel.appendChild(heading);
    for (const f of findings ?? []) {
      const row = document.createElement("div");
      row.className = `finding finding-${f.level}`;
      const level = document.createElement("span");
      level.className = "finding-level";
      level.textContent = f.level.toUpperCase();
      row.appendChild(level);
      const msg = document.createElement("span");
      msg.textContent = f.wells.length ? `${f.message}` : f.message;
      row.appendChild(msg);
      checkerPanel.appendChild(row);
    }
  }

  model.on("change:selection", renderSelectionPanel);
  renderSelectionPanel();
  renderCheckerPanel([], null);

  // Reverses part of the 2026-10-17 decision that dropped file upload, after
  // discussion: a scientist can bring in a platemap built elsewhere through
  // a file picker, not only by placing it on disk directly. This is a
  // transport step for an already-authored file; it generates nothing.
  const uploadPlatemapBtn = document.getElementById("upload-platemap-btn");
  const uploadPlatemapInput = document.getElementById("upload-platemap-input");

  async function uploadPlatemapFile(file) {
    uploadPlatemapBtn.disabled = true;
    uploadPlatemapBtn.textContent = "Checking…";
    try {
      const csvContent = await file.text();
      const result = await api("/api/platemap/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, csv_content: csvContent }),
      });
      applyPlatemapResult(result);
    } catch (err) {
      checkerPanel.textContent = `Upload failed: ${err.message}`;
    } finally {
      uploadPlatemapBtn.disabled = false;
      uploadPlatemapBtn.textContent = "Upload platemap";
    }
  }

  uploadPlatemapBtn.addEventListener("click", () => uploadPlatemapInput.click());
  uploadPlatemapInput.addEventListener("change", () => {
    const file = uploadPlatemapInput.files[0];
    uploadPlatemapInput.value = "";
    if (file) uploadPlatemapFile(file);
  });

  // Added 2026-10-19: dragging a platemap CSV onto Design's plate pane does
  // the same thing as "Upload platemap" -- same function, same validation --
  // just without the file-picker detour. Scoped to Design's plate pane, not
  // the whole window, since a drop anywhere else on the page (the chat log,
  // the side panel) has no obvious destination for a dropped file.
  const platePane = document.getElementById("plate-pane");
  let dragDepth = 0;

  function hasFilePayload(event) {
    return Array.from(event.dataTransfer?.types ?? []).includes("Files");
  }

  // A drop outside the plate pane has nowhere to go; without this, the
  // browser's own default is to navigate away and open the dropped file.
  window.addEventListener("dragover", (event) => {
    if (hasFilePayload(event)) event.preventDefault();
  });
  window.addEventListener("drop", (event) => {
    if (hasFilePayload(event)) event.preventDefault();
  });

  platePane.addEventListener("dragenter", (event) => {
    if (!hasFilePayload(event)) return;
    event.preventDefault();
    dragDepth += 1;
    platePane.classList.add("drag-over");
  });
  platePane.addEventListener("dragover", (event) => {
    if (!hasFilePayload(event)) return;
    event.preventDefault();
  });
  platePane.addEventListener("dragleave", () => {
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) platePane.classList.remove("drag-over");
  });
  platePane.addEventListener("drop", (event) => {
    event.preventDefault();
    dragDepth = 0;
    platePane.classList.remove("drag-over");
    const file = event.dataTransfer?.files?.[0];
    if (!file) return;
    const name = file.name.toLowerCase();
    if (name.endsWith(".csv")) {
      uploadPlatemapFile(file);
    } else if (name.endsWith(".xlsx")) {
      uploadWorkbookFile(file);
    } else {
      checkerPanel.textContent =
        `"${file.name}" isn't a .csv or .xlsx file -- drop a platemap CSV or build workbook instead.`;
    }
  });

  // A scientist's own build file (a real multi-tab .xlsx), uploaded as-is
  // for review and light cell edits. Separate from the platemap pipeline
  // above: check-platemap.py only reads CSV/TSV, and nothing here writes
  // back to the original .xlsx or feeds a sheet into that checker. Per the
  // 2026-10-23 scoping discussion, the point is to see and nudge the build
  // file inside the app, not to replace the external spreadsheet tool.
  const uploadWorkbookBtn = document.getElementById("upload-workbook-btn");
  const uploadWorkbookInput = document.getElementById("upload-workbook-input");
  const plateViewBtn = document.getElementById("plate-view-btn");
  const workbookViewBtn = document.getElementById("workbook-view-btn");
  const plateView = document.getElementById("plate-view");
  const workbookView = document.getElementById("workbook-view");
  const workbookTabsEl = document.getElementById("workbook-tabs");
  const workbookGridWrap = document.getElementById("workbook-grid-wrap");
  const workbookEmpty = document.getElementById("workbook-empty");

  function showPlateView() {
    plateView.style.display = "";
    workbookView.style.display = "none";
    plateViewBtn.classList.add("active");
    workbookViewBtn.classList.remove("active");
  }
  function showWorkbookView() {
    plateView.style.display = "none";
    workbookView.style.display = "";
    plateViewBtn.classList.remove("active");
    workbookViewBtn.classList.add("active");
  }
  plateViewBtn.addEventListener("click", showPlateView);
  workbookViewBtn.addEventListener("click", showWorkbookView);

  function columnLabel(index) {
    let label = "";
    let n = index;
    do {
      label = String.fromCharCode(65 + (n % 26)) + label;
      n = Math.floor(n / 26) - 1;
    } while (n >= 0);
    return label;
  }

  function renderWorkbookTabs() {
    workbookTabsEl.replaceChildren();
    const sheets = workbook?.sheets ?? [];
    sheets.forEach((sheet, i) => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "workbook-tab" + (i === activeSheet ? " active" : "");
      tab.textContent = sheet.name;
      tab.addEventListener("click", () => {
        activeSheet = i;
        renderWorkbookTabs();
        renderWorkbookGrid();
      });
      workbookTabsEl.appendChild(tab);
    });
  }

  async function saveWorkbookCell(sheet, row, col, value) {
    try {
      await api("/api/workbook/cell", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, sheet, row, col, value }),
      });
    } catch (err) {
      workbookEmpty.style.display = "";
      workbookEmpty.textContent = `Could not save that edit: ${err.message}`;
    }
  }

  function renderWorkbookGrid() {
    workbookGridWrap.replaceChildren();
    const sheet = workbook?.sheets?.[activeSheet];
    workbookEmpty.style.display = sheet ? "none" : "";
    if (!sheet) return;

    const colCount = sheet.rows.reduce((max, row) => Math.max(max, row.length), 0);
    const table = document.createElement("table");
    table.className = "workbook-grid";

    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    headRow.appendChild(document.createElement("th"));
    for (let c = 0; c < colCount; c++) {
      const th = document.createElement("th");
      th.textContent = columnLabel(c);
      headRow.appendChild(th);
    }
    thead.appendChild(headRow);
    table.appendChild(thead);

    const tbody = document.createElement("tbody");
    sheet.rows.forEach((row, r) => {
      const tr = document.createElement("tr");
      const rowLabel = document.createElement("th");
      rowLabel.className = "workbook-row-label";
      rowLabel.textContent = String(r + 1);
      tr.appendChild(rowLabel);
      for (let c = 0; c < colCount; c++) {
        const td = document.createElement("td");
        const asText = (v) => (v === null || v === undefined ? "" : String(v));
        td.textContent = asText(row[c]);
        td.contentEditable = "true";
        td.addEventListener("blur", () => {
          if (td.textContent === asText(row[c])) return;
          row[c] = td.textContent;
          saveWorkbookCell(activeSheet, r, c, td.textContent);
        });
        tr.appendChild(td);
      }
      tbody.appendChild(tr);
    });
    table.appendChild(tbody);
    workbookGridWrap.appendChild(table);
  }

  async function uploadWorkbookFile(file) {
    uploadWorkbookBtn.disabled = true;
    uploadWorkbookBtn.textContent = "Reading…";
    try {
      const bytes = new Uint8Array(await file.arrayBuffer());
      let binary = "";
      for (const byte of bytes) binary += String.fromCharCode(byte);
      workbook = await api("/api/workbook/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, content_base64: btoa(binary) }),
      });
      activeSheet = 0;
      renderWorkbookTabs();
      renderWorkbookGrid();
      showWorkbookView();
    } catch (err) {
      workbookEmpty.style.display = "";
      workbookEmpty.textContent = `Upload failed: ${err.message}`;
    } finally {
      uploadWorkbookBtn.disabled = false;
      uploadWorkbookBtn.textContent = "Attach build notes (.xlsx)";
    }
  }

  uploadWorkbookBtn.addEventListener("click", () => uploadWorkbookInput.click());
  uploadWorkbookInput.addEventListener("change", () => {
    const file = uploadWorkbookInput.files[0];
    uploadWorkbookInput.value = "";
    if (file) uploadWorkbookFile(file);
  });

  // A sheet that is already one row per well (Sheet6-shaped) is the real
  // product this is all for -- turning it into the same CSV the existing
  // platemap pipeline already accepts needs no new backend route, just a
  // CSV serializer to go the other direction from csv.DictReader.
  function csvField(value) {
    const s = value === null || value === undefined ? "" : String(value);
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }
  function rowsToCsv(rows) {
    return rows.map((row) => row.map(csvField).join(",")).join("\r\n");
  }

  const promoteSheetBtn = document.getElementById("promote-sheet-btn");
  const promoteSheetStatus = document.getElementById("promote-sheet-status");

  async function promoteSheetToPlatemap() {
    const sheet = workbook?.sheets?.[activeSheet];
    if (!sheet || !sheet.rows.length) return;
    promoteSheetBtn.disabled = true;
    promoteSheetBtn.textContent = "Checking…";
    promoteSheetStatus.textContent = "";
    try {
      const result = await api("/api/platemap/upload", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ container: CONTAINER, csv_content: rowsToCsv(sheet.rows) }),
      });
      applyPlatemapResult(result);
      showPlateView();
    } catch (err) {
      promoteSheetStatus.textContent = `Could not use this sheet as the platemap: ${err.message}`;
    } finally {
      promoteSheetBtn.disabled = false;
      promoteSheetBtn.textContent = "Use this sheet as the platemap";
    }
  }

  promoteSheetBtn.addEventListener("click", promoteSheetToPlatemap);

  const initialWorkbook = await api(`/api/workbook?container=${encodeURIComponent(CONTAINER)}`);
  if (initialWorkbook.sheets?.length) workbook = initialWorkbook;
  renderWorkbookTabs();
  renderWorkbookGrid();

  // Pulled forward from the 'Build & measure' phase, after discussion: a
  // container built through the app had no way to reference a measurement
  // at all, so Write's CDK tool had nothing real to analyze. A source can be
  // a URL or a real local path; either way the file itself is never copied
  // into the container, only its checksum is recorded, matching how
  // measurements/*.ref already works in the real Phase 0 example.
  const measurementBtn = document.getElementById("attach-measurement-btn");
  const measurementOverlay = document.getElementById("measurement-overlay");
  const measurementSourceValue = document.getElementById("measurement-source-value");
  const measurementBrowseBtn = document.getElementById("measurement-browse-btn");
  const measurementInstrument = document.getElementById("measurement-instrument");
  const measurementInstrumentClass = document.getElementById("measurement-instrument-class");
  const measurementReadType = document.getElementById("measurement-read-type");
  const measurementAttachBtn = document.getElementById("measurement-attach-btn");
  const measurementCancelBtn = document.getElementById("measurement-cancel-btn");
  const measurementStatus = document.getElementById("measurement-status");

  // One field, no radio buttons: a value that starts with http(s):// is a
  // link, anything else is a path on this computer. Browse opens a file
  // chooser (the desktop app's own, or the operating system's through the
  // local server). A hosted deployment has no "local file": the server's disk
  // is not the visitor's computer, so there Browse is hidden and only links work.
  let appIsHosted = null;
  function currentSourceKind() {
    return /^https?:\/\//i.test(measurementSourceValue.value.trim()) ? "url" : "path";
  }
  // What a pasted link or path is, from its ending. Four kinds are handled:
  // a parquet table, a plate reader file (.txt, .csv, .tsv, .xlsx), an
  // image store (.zarr), and nothing else yet.
  function detectDataKind(value) {
    const clean = value.trim().split(/[?#]/)[0].replace(/\/+$/, "").toLowerCase();
    if (!clean) return null;
    if (clean.endsWith(".zarr") || clean.includes(".zarr/")) {
      return { kind: "image-store", label: "an image store (zarr)", readType: "image-store" };
    }
    if (clean.endsWith(".parquet")) {
      return { kind: "table", label: "a parquet table", readType: "parquet-table" };
    }
    if (/\.(txt|csv|tsv|xlsx)$/.test(clean)) {
      return { kind: "table", label: "a plate reader file", readType: "plate-reader-file" };
    }
    return null;
  }
  const measurementDetected = document.getElementById("measurement-detected");
  const DETECT_HINT = "Works with .parquet tables, plate reader files (.txt, .csv, .tsv, .xlsx) and .zarr image store links.";
  function updateDetected() {
    const value = measurementSourceValue.value.trim();
    if (!value) { measurementDetected.textContent = DETECT_HINT; return; }
    const found = detectDataKind(value);
    measurementDetected.textContent = found
      ? `Recognized as ${found.label}.`
      : `Not recognized. ${DETECT_HINT}`;
  }
  measurementSourceValue.addEventListener("input", updateDetected);
  measurementBtn.addEventListener("click", async () => {
    measurementOverlay.classList.add("open");
    measurementStatus.textContent = "";
    if (appIsHosted === null) {
      try { appIsHosted = (await api("/api/app-info")).hosted; } catch (err) { appIsHosted = false; }
    }
    document.getElementById("measurement-source-kind-row").style.display = "none";
    measurementBrowseBtn.style.display = appIsHosted ? "none" : "";
    measurementSourceValue.placeholder = appIsHosted
      ? "Paste a link, e.g. https://…/measurements.parquet"
      : "Paste a link or a file path, or click Browse";
    updateDetected();
  });
  measurementCancelBtn.addEventListener("click", () => measurementOverlay.classList.remove("open"));

  measurementBrowseBtn.addEventListener("click", async () => {
    measurementBrowseBtn.disabled = true;
    try {
      let path = null;
      if (window.pywebview?.api?.pick_measurement_file) {
        path = await window.pywebview.api.pick_measurement_file();
      } else {
        path = (await api("/api/pick-file", { method: "POST" })).path;
      }
      if (path) { measurementSourceValue.value = path; updateDetected(); }
    } catch (err) {
      measurementStatus.textContent = err.message;
    } finally {
      measurementBrowseBtn.disabled = false;
    }
  });

  measurementAttachBtn.addEventListener("click", async () => {
    const value = measurementSourceValue.value.trim();
    if (!value) {
      measurementStatus.textContent = "Paste a link or a file path, or click Browse.";
      return;
    }
    const found = detectDataKind(value);
    if (!found) {
      measurementStatus.textContent = `Not recognized. ${DETECT_HINT}`;
      return;
    }
    const isStore = found.kind === "image-store";
    if (isStore && currentSourceKind() === "path") {
      measurementStatus.textContent = "An image store needs a link (https://…). A folder on this computer is not supported yet.";
      return;
    }
    const instrument = measurementInstrument.value.trim();
    measurementAttachBtn.disabled = true;
    measurementStatus.textContent = "Adding…";
    try {
      const result = await api("/api/measurements/attach", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          container: CONTAINER,
          source_kind: isStore ? "url" : currentSourceKind(),
          source_value: isStore ? "" : value,
          instrument,
          instrument_class: currentReadout === "microscopy" ? "microscope" : "platereader",
          read_type: measurementReadType.value.trim() || found.readType,
          image_store: isStore ? value : "",
        }),
      });
      measurementOverlay.classList.remove("open");
      measurementSourceValue.value = "";
      measurementInstrument.value = "";
      measurementReadType.value = "";
      if (result.already_added) {
        showToast("Already added: this link is in the experiment and still holds the same data.");
        return;
      }
      const parts = [result.updated ? "This link was already added, and its data changed, so the record is updated." : "Added."];
      if (result.size_bytes) {
        parts.push(`Recorded the file's size (${(result.size_bytes / 1e6).toFixed(0)} MB)${result.has_etag ? " and ETag" : ""}; Pack > Check links compares them later.`);
      } else if (result.sha256) {
        parts.push("Recorded its checksum.");
      }
      if (result.image_store) {
        parts.push(
          `Image store linked${result.store_marker ? ` (marker: ${result.store_marker})` : ""}` +
          (result.wells_added ? `; ${result.wells_added} wells added to Analyze > Image viewer.` : ".")
        );
      }
      showToast(parts.join(" "));
      // The Analyze screen's "add your data" prompt and image viewer read
      // this state, so refresh both once data exists.
      loadAnalyzeState();
      loadMicroscopyState();
    } catch (err) {
      measurementStatus.textContent = `Attach failed: ${err.message}`;
    } finally {
      measurementAttachBtn.disabled = false;
    }
  });

  // Settings: the Anthropic API key the Design, Write, and Analyze chat
  // sessions use (PHASE2-SCOPE.md decision 3's "plain local key" half). A
  // real in-app way to set, see, and fix this, instead of only whatever
  // ANTHROPIC_API_KEY or `claude` CLI OAuth session happens to be present in
  // the shell that launched this app. Queried once up front and again after
  // every save or remove, so every chat pane's banner and the settings panel
  // itself always agree on the current state.
  const settingsBtn = document.getElementById("settings-btn");
  const settingsOverlay = document.getElementById("settings-overlay");
  const settingsKeyStatus = document.getElementById("settings-key-status");
  const settingsKeyInput = document.getElementById("settings-key-input");
  const settingsSaveBtn = document.getElementById("settings-save-btn");
  const settingsRemoveBtn = document.getElementById("settings-remove-btn");
  const settingsStatus = document.getElementById("settings-status");
  const settingsCloseBtn = document.getElementById("settings-close-btn");

  // Appearance: a plain local preference (no credential, no backend call),
  // so it is stored in localStorage and applied via a `data-theme` attribute
  // on <html> that index.html's CSS keys off. A matching inline script in
  // index.html's <head> applies a saved theme before first paint.
  const THEME_STORAGE_KEY = "nucleus-bench-theme";
  const settingsThemeSelect = document.getElementById("settings-theme-select");

  function applyTheme(theme) {
    if (theme === "nucleus-graph") {
      document.documentElement.setAttribute("data-theme", theme);
    } else {
      document.documentElement.removeAttribute("data-theme");
    }
  }

  settingsThemeSelect.addEventListener("change", () => {
    const theme = settingsThemeSelect.value;
    applyTheme(theme);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, theme);
    } catch (err) {}
  });

  // GitHub settings for Pack & push: the target repo and a personal access
  // token, the same "stored in credentials.json, env var as a fallback"
  // pattern as the Anthropic key above, added once pack/push needed
  // verifying against a real private repo rather than only the stand-in
  // test server.
  const settingsGithubStatus = document.getElementById("settings-github-status");
  const settingsGithubRepoInput = document.getElementById("settings-github-repo-input");
  const settingsGithubTokenInput = document.getElementById("settings-github-token-input");
  const settingsGithubSaveBtn = document.getElementById("settings-github-save-btn");
  const settingsGithubRemoveBtn = document.getElementById("settings-github-remove-btn");
  const settingsGithubStatusMsg = document.getElementById("settings-github-status-msg");

  // Each chat pane gets a banner plus its own input/send pair to disable, so
  // a missing key shows as an obvious, actionable prompt in every pane that
  // needs the credential, rather than only surfacing once chat is tried.
  const CREDENTIAL_PANES = [
    {
      banner: document.getElementById("chat-credential-banner"),
      input: document.getElementById("chat-input"),
      send: document.getElementById("chat-send"),
    },
    {
      banner: document.getElementById("write-credential-banner"),
      input: document.getElementById("write-chat-input"),
      send: document.getElementById("write-chat-send"),
    },
    {
      banner: document.getElementById("analyze-credential-banner"),
      input: document.getElementById("analyze-chat-input"),
      send: document.getElementById("analyze-chat-send"),
    },
  ];

  // The version and what is bundled, so a report of a problem can say which
  // build it came from.
  async function renderAbout() {
    const box = document.getElementById("settings-about");
    try {
      const info = await api("/api/version");
      const build = info.build || {};
      const lines = [`Nucleus Bench ${info.version}`];
      const where = [];
      if (build.commit) where.push(`build ${build.commit}${build.dirty ? " (with local changes)" : ""}`);
      if (build.built_at) where.push(build.built_at);
      if (where.length) lines.push(where.join(" · "));
      if (info.cdk_installed) lines.push(`nucleus-cdk ${info.cdk_installed}`);
      for (const c of info.components || []) {
        if (c.commit) lines.push(`${c.name}: ${c.commit.slice(0, 8)}`);
      }
      box.textContent = lines.join("\n");
      box.style.whiteSpace = "pre-line";
    } catch (err) {
      box.textContent = "Could not read the version.";
    }
  }

  function openSettings() {
    settingsOverlay.classList.add("open");
    settingsThemeSelect.value = document.documentElement.getAttribute("data-theme") || "default";
    settingsKeyInput.value = "";
    settingsStatus.textContent = "";
    settingsStatus.className = "";
    refreshCredentialStatus();
    renderAbout();
    settingsGithubTokenInput.value = "";
    settingsGithubStatusMsg.textContent = "";
    settingsGithubStatusMsg.className = "";
    refreshGithubCredentialStatus();
  }

  function renderCredentialPanes(status) {
    for (const { banner, input, send } of CREDENTIAL_PANES) {
      input.disabled = !status.configured;
      send.disabled = !status.configured;
      banner.textContent = "";
      if (status.configured) {
        banner.classList.remove("visible");
        continue;
      }
      banner.classList.add("visible");
      banner.append("No Anthropic API key configured. ");
      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.textContent = "Open Settings";
      openBtn.addEventListener("click", openSettings);
      banner.appendChild(openBtn);
    }
  }

  function renderSettingsKeyStatus(status) {
    settingsKeyStatus.textContent = "";
    if (!status.configured) {
      settingsKeyStatus.append("No key configured yet.");
      settingsRemoveBtn.style.display = "none";
      return;
    }
    const sourceLabel = status.source === "stored" ? "saved here" : "this shell's ANTHROPIC_API_KEY";
    settingsKeyStatus.append(`Configured, ${sourceLabel}: `);
    const code = document.createElement("code");
    code.textContent = status.masked;
    settingsKeyStatus.appendChild(code);
    settingsRemoveBtn.style.display = status.source === "stored" ? "" : "none";
  }

  // The Write and Analyze chats connect when their screen opens, so a key
  // saved afterwards, or a click that beat the credential check, left them
  // unconnected with no way to retry. Sending connects them on demand.
  async function chatSocketReady(connect, getWs) {
    if (!anthropicConfigured) await refreshCredentialStatus();
    if (!anthropicConfigured) return false;
    connect();
    const socket = getWs();
    if (!socket) return false;
    if (socket.readyState === WebSocket.OPEN) return true;
    if (socket.readyState !== WebSocket.CONNECTING) return false;
    return new Promise((resolve) => {
      const timer = setTimeout(() => resolve(false), 8000);
      socket.addEventListener("open", () => { clearTimeout(timer); resolve(true); }, { once: true });
      socket.addEventListener("close", () => { clearTimeout(timer); resolve(false); }, { once: true });
    });
  }

  async function refreshCredentialStatus() {
    const status = await api("/api/settings/anthropic-key").catch(
      () => ({ configured: false, source: null, masked: null })
    );
    anthropicConfigured = status.configured;
    renderCredentialPanes(status);
    renderSettingsKeyStatus(status);
    // Design's chat connects eagerly on page load and has no nav click to
    // retry on, unlike Write/Analyze, so a newly configured key reconnects
    // it directly here; connectDesignChat itself is a no-op if already open.
    if (status.configured) connectDesignChat();
    return status;
  }

  settingsBtn.addEventListener("click", openSettings);
  settingsCloseBtn.addEventListener("click", () => settingsOverlay.classList.remove("open"));

  settingsSaveBtn.addEventListener("click", async () => {
    const key = settingsKeyInput.value.trim();
    if (!key) {
      settingsStatus.textContent = "Paste a key first.";
      settingsStatus.className = "error";
      return;
    }
    settingsSaveBtn.disabled = true;
    settingsStatus.textContent = "Checking with Anthropic…";
    settingsStatus.className = "";
    try {
      const result = await api("/api/settings/anthropic-key", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ api_key: key }),
      });
      if (result.ok) {
        settingsKeyInput.value = "";
        settingsStatus.textContent = "Saved.";
        settingsStatus.className = "success";
        await refreshCredentialStatus();
      } else {
        settingsStatus.textContent = result.error ?? "Could not save this key.";
        settingsStatus.className = "error";
      }
    } catch (err) {
      settingsStatus.textContent = `Save failed: ${err.message}`;
      settingsStatus.className = "error";
    } finally {
      settingsSaveBtn.disabled = false;
    }
  });

  settingsRemoveBtn.addEventListener("click", async () => {
    settingsRemoveBtn.disabled = true;
    try {
      await api("/api/settings/anthropic-key", { method: "DELETE" });
      settingsStatus.textContent = "Removed.";
      settingsStatus.className = "success";
      await refreshCredentialStatus();
    } catch (err) {
      settingsStatus.textContent = `Remove failed: ${err.message}`;
      settingsStatus.className = "error";
    } finally {
      settingsRemoveBtn.disabled = false;
    }
  });

  function renderSettingsGithubStatus(status) {
    settingsGithubStatus.textContent = "";
    if (!status.configured) {
      settingsGithubStatus.append("No repo/token configured yet.");
      settingsGithubRemoveBtn.style.display = "none";
      return;
    }
    const sourceLabel = status.source === "stored" ? "saved here" : "this shell's environment";
    settingsGithubStatus.append(`Configured, ${sourceLabel}: `);
    const repoCode = document.createElement("code");
    repoCode.textContent = status.repo;
    settingsGithubStatus.appendChild(repoCode);
    settingsGithubStatus.append(", token ");
    const tokenCode = document.createElement("code");
    tokenCode.textContent = status.masked;
    settingsGithubStatus.appendChild(tokenCode);
    settingsGithubRemoveBtn.style.display = status.source === "stored" ? "" : "none";
  }

  async function refreshGithubCredentialStatus() {
    const status = await api("/api/settings/github").catch(
      () => ({ configured: false, source: null, masked: null, repo: null })
    );
    renderSettingsGithubStatus(status);
    return status;
  }

  settingsGithubSaveBtn.addEventListener("click", async () => {
    const token = settingsGithubTokenInput.value.trim();
    const repo = settingsGithubRepoInput.value.trim();
    if (!token || !repo) {
      settingsGithubStatusMsg.textContent = "Enter both a repo and a token first.";
      settingsGithubStatusMsg.className = "error";
      return;
    }
    settingsGithubSaveBtn.disabled = true;
    settingsGithubStatusMsg.textContent = "Checking with GitHub…";
    settingsGithubStatusMsg.className = "";
    try {
      const result = await api("/api/settings/github", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, repo }),
      });
      if (result.ok) {
        settingsGithubTokenInput.value = "";
        settingsGithubStatusMsg.textContent = "Saved.";
        settingsGithubStatusMsg.className = "success";
        await refreshGithubCredentialStatus();
      } else {
        settingsGithubStatusMsg.textContent = result.error ?? "Could not save this repo/token.";
        settingsGithubStatusMsg.className = "error";
      }
    } catch (err) {
      settingsGithubStatusMsg.textContent = `Save failed: ${err.message}`;
      settingsGithubStatusMsg.className = "error";
    } finally {
      settingsGithubSaveBtn.disabled = false;
    }
  });

  settingsGithubRemoveBtn.addEventListener("click", async () => {
    settingsGithubRemoveBtn.disabled = true;
    try {
      await api("/api/settings/github", { method: "DELETE" });
      settingsGithubStatusMsg.textContent = "Removed.";
      settingsGithubStatusMsg.className = "success";
      await refreshGithubCredentialStatus();
    } catch (err) {
      settingsGithubStatusMsg.textContent = `Remove failed: ${err.message}`;
      settingsGithubStatusMsg.className = "error";
    } finally {
      settingsGithubRemoveBtn.disabled = false;
    }
  });

  // Feedback: a corner note-to-self, stored locally only (feedback.json at
  // the repo root), nothing sent anywhere yet. Deliberately screen-agnostic
  // -- not tied to Analyze's own draft/iteration history -- per the user's
  // own ask for a general "type a message about something I want" button.
  const feedbackBtn = document.getElementById("feedback-btn");
  const feedbackOverlay = document.getElementById("feedback-overlay");
  const feedbackPositiveBtn = document.getElementById("feedback-positive-btn");
  const feedbackNegativeBtn = document.getElementById("feedback-negative-btn");
  const feedbackText = document.getElementById("feedback-text");
  const feedbackSaveBtn = document.getElementById("feedback-save-btn");
  const feedbackStatus = document.getElementById("feedback-status");
  const feedbackCloseBtn = document.getElementById("feedback-close-btn");
  let feedbackSentiment = null;

  function setFeedbackSentiment(value) {
    feedbackSentiment = feedbackSentiment === value ? null : value;
    feedbackPositiveBtn.classList.toggle("selected", feedbackSentiment === "positive");
    feedbackNegativeBtn.classList.toggle("selected", feedbackSentiment === "negative");
  }

  feedbackBtn.addEventListener("click", () => {
    feedbackOverlay.classList.add("open");
    feedbackText.value = "";
    feedbackStatus.textContent = "";
    feedbackStatus.className = "";
    setFeedbackSentiment(null);
  });
  feedbackCloseBtn.addEventListener("click", () => feedbackOverlay.classList.remove("open"));
  feedbackPositiveBtn.addEventListener("click", () => setFeedbackSentiment("positive"));
  feedbackNegativeBtn.addEventListener("click", () => setFeedbackSentiment("negative"));

  feedbackSaveBtn.addEventListener("click", async () => {
    const text = feedbackText.value.trim();
    if (!text) {
      feedbackStatus.textContent = "Type a message first.";
      feedbackStatus.className = "error";
      return;
    }
    feedbackSaveBtn.disabled = true;
    try {
      await api("/api/feedback", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          text,
          sentiment: feedbackSentiment,
          screen: document.querySelector(".screen.active")?.id ?? null,
          container: CONTAINER,
        }),
      });
      feedbackStatus.textContent = "Saved.";
      feedbackStatus.className = "success";
      feedbackText.value = "";
    } catch (err) {
      feedbackStatus.textContent = `Save failed: ${err.message}`;
      feedbackStatus.className = "error";
    } finally {
      feedbackSaveBtn.disabled = false;
    }
  });

  // First-run tour: a few quick steps, one per screen, shown once per
  // browser profile then reachable again from the toolbar's "Take a tour"
  // button -- the same local, no-backend pattern as the saved theme above.
  const ONBOARDING_STORAGE_KEY = "nucleus-bench-onboarded";
  const ONBOARDING_STEPS = [
    {
      title: "Welcome to Nucleus Bench",
      screen: "experiments",
      body: "One experiment moves through four screens: Design, Analyze, Write, and Pack & push. A quick look at each, then you are on your own.",
    },
    {
      title: "Design",
      screen: "design",
      body: 'Build or review a plate layout against this experiment\u2019s own composition and provenance files. Click a well to select it. "Apply to selection" writes real changes and runs the real checker.',
    },
    {
      title: "Analyze",
      screen: "analyze",
      body: "Ask the assistant for a plot from the platemap and measurement data, or switch to the image viewer for microscopy. Nothing is saved until you keep a figure.",
    },
    {
      title: "Write",
      screen: "write",
      body: "Draft the experiment's narrative in chat, insert generated figures and blocks, and see a rendered preview next to the Markdown you are editing.",
    },
    {
      title: "Pack & push",
      screen: "pack",
      body: "Pack freezes a numbered snapshot of the experiment inside its own folder. Nothing leaves your computer yet. Push sends that snapshot to the GitHub repository set in Settings.\nPushing is optional. To set it up, open Settings (the \u22ef menu) and enter a private repository (owner/repo) and a GitHub token with write access to it.",
    },
    {
      title: "Turn on the assistant",
      screen: "settings",
      body: "The chat assistant needs your own Anthropic API key:\n1. At console.anthropic.com, open API keys and create a key.\n2. Paste it into New key in Settings (the \u22ef menu).\n3. Click Save.\nEverything else works without a key.",
      configuredBody: "An Anthropic API key is already set, so the chat assistant is ready. You can change the key in Settings (the \u22ef menu).",
    },
  ];
  const tourBtn = document.getElementById("tour-btn");
  const onboardingOverlay = document.getElementById("onboarding-overlay");
  const onboardingTitle = document.getElementById("onboarding-title");
  const onboardingBody = document.getElementById("onboarding-body");
  const onboardingDots = document.getElementById("onboarding-dots");
  const onboardingBackBtn = document.getElementById("onboarding-back-btn");
  const onboardingNextBtn = document.getElementById("onboarding-next-btn");
  const onboardingSkipBtn = document.getElementById("onboarding-skip-btn");
  let onboardingStep = 0;
  let screenBeforeTour = "design";

  // Puts the screen a card talks about behind that card. It goes through
  // the same buttons a click would, so each screen loads its own data.
  function showTourScreen(name) {
    settingsOverlay.classList.toggle("open", false);
    if (name === "settings") openSettings();
    else if (name === "experiments") browseExperimentsBtn.click();
    else document.getElementById(`nav-${name}-btn`).click();
  }

  function needsKeyStep() {
    return ONBOARDING_STEPS[onboardingStep].screen === "settings" && !anthropicConfigured;
  }

  function renderOnboardingStep() {
    const step = ONBOARDING_STEPS[onboardingStep];
    showTourScreen(step.screen);
    onboardingOverlay.classList.toggle("docked", onboardingStep > 0);
    onboardingTitle.textContent = step.title;
    onboardingBody.textContent =
      step.screen === "settings" && anthropicConfigured ? step.configuredBody : step.body;
    onboardingDots.replaceChildren(
      ...ONBOARDING_STEPS.map((_, i) => {
        const dot = document.createElement("span");
        dot.className = `onboarding-dot${i === onboardingStep ? " active" : ""}`;
        return dot;
      })
    );
    onboardingBackBtn.disabled = onboardingStep === 0;
    onboardingNextBtn.textContent = needsKeyStep()
      ? "Enter my key"
      : onboardingStep === ONBOARDING_STEPS.length - 1 ? "Get started" : "Next";
    onboardingSkipBtn.textContent = needsKeyStep() ? "Later" : "Skip";
  }

  function openOnboarding() {
    onboardingStep = 0;
    const active = document.querySelector(
      [...NAV_SCREENS, "experiments"].map((s) => `#${s}-screen.active`).join(",")
    );
    screenBeforeTour = active ? active.id.replace("-screen", "") : "design";
    document.body.classList.add("touring");
    onboardingOverlay.classList.add("open");
    renderOnboardingStep();
  }

  // Ends the tour back on the screen it started from. keepSettings leaves
  // Settings open there, for the card that asks for an API key.
  function closeOnboarding({ keepSettings = false } = {}) {
    onboardingOverlay.classList.remove("open");
    document.body.classList.remove("touring");
    showTourScreen(screenBeforeTour);
    if (keepSettings) {
      openSettings();
      settingsKeyInput.focus();
    }
    try {
      localStorage.setItem(ONBOARDING_STORAGE_KEY, "1");
    } catch (err) {}
  }

  const moreMenu = document.getElementById("more-menu");
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#more-menu summary")) moreMenu.open = false;
  });
  tourBtn.addEventListener("click", openOnboarding);
  onboardingSkipBtn.addEventListener("click", () => closeOnboarding());
  onboardingBackBtn.addEventListener("click", () => {
    if (onboardingStep === 0) return;
    onboardingStep -= 1;
    renderOnboardingStep();
  });
  onboardingNextBtn.addEventListener("click", () => {
    if (onboardingStep === ONBOARDING_STEPS.length - 1) {
      closeOnboarding({ keepSettings: needsKeyStep() });
      return;
    }
    onboardingStep += 1;
    renderOnboardingStep();
  });

  let onboarded = true;
  try {
    onboarded = localStorage.getItem(ONBOARDING_STORAGE_KEY) === "1";
  } catch (err) {}

  // Chunk 4: the narrowed chat. It never gets a synthetic message for a
  // widget edit (decision 4's sync-point design); it only sees what the
  // scientist actually types. A "state" message back means the assistant's
  // own apply_platemap_edit tool changed something, and refreshes the same
  // way the Apply button's response already does.
  const chatLog = document.getElementById("chat-log");
  const chatForm = document.getElementById("chat-form");
  const chatInput = document.getElementById("chat-input");
  const chatSend = document.getElementById("chat-send");

  function appendChatMsg(role, text) {
    const div = document.createElement("div");
    div.className = `chat-msg ${role}`;
    div.textContent = text;
    chatLog.appendChild(div);
    chatLog.scrollTop = chatLog.scrollHeight;
    return div;
  }

  const wsProtocol = location.protocol === "https:" ? "wss:" : "ws:";
  let ws = null;
  let assistantTurnDiv = null;

  // Unlike Write/Analyze, Design's chat connects eagerly (it is the default
  // screen), so there is no nav click to retry on after fixing a missing key
  // in Settings. refreshCredentialStatus, below, calls this again once a key
  // is configured, same readyState check as Write/Analyze's own reconnect.
  function connectDesignChat() {
    if (!anthropicConfigured) return;
    if (ws && ws.readyState !== WebSocket.CLOSED) return;
    ws = new WebSocket(
      `${wsProtocol}//${location.host}/ws/chat?container=${encodeURIComponent(CONTAINER)}`
    );
    assistantTurnDiv = null;

    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.type === "text") {
        if (!assistantTurnDiv) assistantTurnDiv = appendChatMsg("assistant", "");
        assistantTurnDiv.textContent += (assistantTurnDiv.textContent ? "\n" : "") + msg.text;
      } else if (msg.type === "tool_use") {
        appendChatMsg("tool_use", `using ${msg.name}`);
      } else if (msg.type === "state") {
        header = msg.header;
        rows = msg.rows;
        model.set("wells", msg.wells);
        model.set("findings", msg.findings ?? []);
        model.save_changes();
        renderCheckerPanel(msg.findings ?? [], msg.summary ?? null);
        renderSelectionPanel();
        assistantTurnDiv = null;
        chatSend.disabled = false;
      } else if (msg.type === "error") {
        appendChatMsg("error", msg.message);
        chatSend.disabled = false;
      }
    });
    ws.addEventListener("error", () => appendChatMsg("error", "Chat connection failed."));
  }

  chatForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = chatInput.value.trim();
    if (!text) return;
    if (!(await chatSocketReady(connectDesignChat, () => ws))) {
      appendChatMsg("error", "Not connected. Add an Anthropic API key in Settings (the ··· menu), then try again.");
      return;
    }
    appendChatMsg("user", text);
    chatInput.value = "";
    chatSend.disabled = true;
    ws.send(text);
  });

  // Placed last: this is the one call that needs every chat pane (Design,
  // Write, Analyze) and the Settings panel already wired up, since a
  // configured key reconnects Design's chat immediately (see
  // connectDesignChat above), not only after Settings is opened by hand.
  await refreshCredentialStatus();

  // Home: with no ?container= in the URL the app opens on the experiments
  // catalog, not on whichever example happens to be the default, so it is
  // clear what can be opened and how to start a new one.
  document.getElementById("home-new-experiment-btn").addEventListener("click", () => newExperimentBtn.click());
  document.getElementById("home-new-project-btn").addEventListener("click", () => experimentsNewProjectBtn.click());
  if (!new URLSearchParams(location.search).has("container")) {
    document.getElementById("container-label").textContent = "";
    experimentPicker.value = "";
    browseExperimentsBtn.click();
  }
  // After Home is chosen, so the tour knows which screen to end on.
  if (!onboarded) openOnboarding();
}

main().catch((err) => {
  document.body.innerHTML = `<pre style="padding:16px;color:#b91c1c">${err.stack ?? err}</pre>`;
});

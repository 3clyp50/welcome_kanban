import { createStore, getStore } from "/js/AlpineStore.js";
import { fetchApi } from "/js/api.js";
import { store as chatAttachments } from "/components/chat/attachments/attachmentsStore.js";
import "./card-references.js";
import {
  toastFrontendError,
  toastFrontendSuccess,
} from "/components/notifications/notification-store.js";

const title = "Welcome Kanban";
const blockId = "welcome_kanban.board";
const maxAttachments = 20;
const statusLabels = { ready: "Ready", scheduled: "Scheduled", review: "Review", archived: "Archived" };
const listIcons = {
  triage: "inbox",
  todo: "check_box_outline_blank",
  running: "pending",
  blocked: "do_not_disturb_on",
  done: "check_circle",
};
const archiveLane = { id: "archived", icon: "inventory_2", label: "Archived", statuses: ["archived"] };
const validAttachmentPath = path => path.startsWith("/") && path.length <= 4096 && !/[\x00-\x1f\x7f]/.test(path);
let listPointer = null;

export async function request(data, project) {
  const isUpload = data instanceof FormData;
  if (isUpload) data.set("project", project || "");
  const response = await fetchApi("/api/plugins/welcome_kanban/board", {
    method: "POST",
    headers: isUpload ? {} : { "Content-Type": "application/json" },
    body: isUpload ? data : JSON.stringify({ ...data, project }),
  });
  if (!response?.ok) {
    const result = await response?.json().catch(() => ({}));
    throw Object.assign(new Error(result?.error || "The board request failed. Try again."), {
      status: response?.status,
    });
  }
  return ["export", "markdown"].includes(data.action) ? response.blob() : response.json();
}

export const store = createStore("welcomeKanban", {
  tasks: [],
  lists: [],
  project: "",
  projects: [],
  options: { profiles: [], enable_worker_runs: false },
  jobs: {},
  refreshTimer: null,
  ready: false,
  busy: false,
  archive: false,
  filesOpen: false,
  attachmentBrowserOpen: false,
  activeLane: null,
  draft: { title: "", body: "", assignee: "", priority: 0, status: "", attachments: [] },
  pendingAttachments: [],
  listDraft: { label: "", position: 0 },
  renaming: null,
  announcement: "",
  saveError: "",
  dragId: null,
  dropLane: null,
  dragListId: null,
  listDrop: null,
  listTooltipPoint: null,
  moving: [],
  scheduledTime: "",

  request(data) {
    return request(data, this.project);
  },
  get canDismiss() {
    return typeof getStore("welcomeStore")?.dismissSection === "function";
  },
  get hidden() {
    return getStore("welcomeStore")?.hiddenSections?.includes(blockId) ?? false;
  },
  dismiss() {
    getStore("welcomeStore").dismissSection(blockId);
  },
  mount(element) {
    try {
      if (this.canDismiss && localStorage.getItem(`welcome_hidden_${blockId}`) === "true") this.dismiss();
    } catch (error) {
      console.warn("Could not restore Welcome Kanban visibility", error);
    }
    void this.load();
    clearInterval(this.refreshTimer);
    this.refreshTimer = setInterval(() => {
      const watchingWorker = this.job?.next_run || this.job?.state === "running";
      const dialogOpen = element.querySelector("dialog[open]");
      if (element.getClientRects().length && (!dialogOpen || watchingWorker) &&
          !this.filesOpen && !this.dragId && !listPointer) void this.load(true, !dialogOpen);
    }, 15_000);
  },
  unmount() {
    clearInterval(this.refreshTimer);
    this.endListPointer();
    this.clearDrag();
    this.listTooltipPoint = null;
    this.filesOpen = false;
  },
  async selectProject(project) {
    if (this.busy || project === this.project) return;
    const previous = this.project;
    this.project = project;
    this.endListPointer();
    if (await this.load()) {
      this.archive = false;
    } else {
      this.project = previous;
    }
  },

  get groups() {
    const groups = (this.archive ? [archiveLane] : this.lists).map(lane => ({
      icon: listIcons[lane.id] || "view_column", ...lane, cards: [],
    }));
    for (const task of this.tasks) {
      groups.find(lane => lane.statuses.includes(task.status))?.cards.push(task);
    }
    return groups;
  },
  get taskLocations() {
    const options = this.lists.map(({ id, label }) => ({ id, label }));
    const current = this.draft.status;
    const currentList = this.listFor(current);
    if (currentList && current !== currentList.id) {
      options.splice(this.lists.indexOf(currentList) + 1, 0, { id: current, label: statusLabels[current] });
    }
    return [...options, archiveLane];
  },
  get canRemoveList() {
    const lane = this.lists.find(lane => lane.id === this.listDraft.id);
    return this.lists.length > 1 && lane && !this.tasks.some(task => lane.statuses.includes(task.status));
  },
  get counts() {
    const archived = this.tasks.filter(task => task.status === "archived").length;
    const done = this.tasks.filter(task => task.status === "done").length;
    return { archived, done, open: this.tasks.length - archived - done };
  },
  listFor(status) {
    return this.lists.find(lane => lane.statuses.includes(status));
  },
  statusLabel(status) {
    return statusLabels[status] || this.listFor(status)?.label || "";
  },
  setLists(lists, selected = this.activeLane) {
    this.lists = lists;
    this.activeLane = lists.some(lane => lane.id === selected) ? selected : lists[0]?.id;
  },

  async load(quiet = false, glide = false) {
    if (this.busy) return;
    this.busy = true;
    const previous = new Map(this.tasks.map(task => [task.id, task.status]));
    try {
      const { tasks, lists, projects, options, jobs } = await this.request({ action: "list" }).catch(async error => {
        if (!quiet || !this.project || error.status !== 400) throw error;
        const personal = await request({ action: "list" }, "");
        if (personal.projects.some(project => project.id === this.project)) throw error;
        this.project = "";
        this.archive = false;
        return personal;
      });
      const moved = glide ? tasks.filter(task => previous.get(task.id) !== task.status).map(task => task.id) : [];
      await this.animate(moved, () => {
        this.setLists(lists);
        this.tasks = tasks;
        this.projects = projects;
        this.options = options;
        this.jobs = jobs;
        this.ready = true;
      });
      return true;
    } catch (error) {
      if (!quiet) toastFrontendError(error.message, title);
      return false;
    } finally {
      this.busy = false;
    }
  },

  openList(dialog, lane = null) {
    if (this.busy) return;
    this.filesOpen = false;
    this.saveError = "";
    this.listDraft = lane ? {
      id: lane.id, label: lane.label, position: this.lists.findIndex(item => item.id === lane.id),
    } : { label: "", position: this.lists.length };
    dialog.returnValue = "";
    dialog.showModal();
  },

  async changeList(dialog, remove = false) {
    if (this.busy) return;
    this.busy = true;
    this.saveError = "";
    this.announcement = "";
    try {
      const result = await this.request({ action: remove ? "remove_list" : "save_list", list: this.listDraft });
      this.setLists(result.lists, result.list_id || this.activeLane);
      dialog.close(result.list_id || "");
      this.announcement = remove ? "List removed." : `Saved list ${this.listDraft.label.trim()}.`;
    } catch (error) {
      this.saveError = error.message;
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },

  async renameList(lane, value) {
    if (this.renaming !== lane.id) return;
    this.renaming = null;
    const label = value.trim();
    if (!label || label === lane.label || this.busy) return;
    this.busy = true;
    this.announcement = "";
    try {
      const result = await this.request({ action: "save_list", list: { id: lane.id, label } });
      this.setLists(result.lists);
      this.announcement = `Renamed list to ${label}.`;
    } catch (error) {
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },
  finishRename(event, lane) {
    const header = event.target.closest(".wkb-lane-header");
    if (event.key === "Enter") void this.renameList(lane, event.target.value);
    else this.renaming = null;
    globalThis.Alpine.nextTick(() => header.querySelector(".wkb-list-name")?.focus());
  },

  restoreListFocus(dialog, addList) {
    const id = dialog.returnValue;
    if (id) {
      const button = dialog.closest(".wkb")?.querySelector(`[data-lane="${CSS.escape(id)}"] .wkb-list-edit`);
      button?.focus();
    } else if (document.activeElement === document.body) {
      addList.focus();
    }
  },

  open(dialog, initialStatus = this.activeLane, task = null) {
    if (this.busy) return;
    this.filesOpen = false;
    this.saveError = "";
    this.draft = task
      ? { ...task, body: task.body || "", assignee: task.assignee || "", profile: task.profile || "",
          attachments: [...(task.attachments || [])] }
      : { title: "", body: "", assignee: "", profile: "", priority: 0, status: initialStatus, attachments: [] };
    this.pendingAttachments = [];
    this.scheduledTime = "";
    const workerPanel = dialog.querySelector(".wkb-card-work details");
    if (workerPanel) workerPanel.open = false;
    dialog.returnValue = "";
    dialog.showModal();
  },

  async save(dialog) {
    if (this.busy) return;
    const editing = Boolean(this.draft.id);
    this.saveError = "";
    const saved = await this.write("save", this.draft);
    if (!saved) {
      if (!dialog.contains(document.activeElement)) dialog.querySelector("[autofocus]")?.focus();
      return;
    }
    dialog.close(saved.id);
    this.announcement = `${editing ? "Saved" : "Added"} ${saved.title} in ${this.statusLabel(saved.status)}.`;
  },

  restoreEditorFocus(dialog, newTask, archiveButton) {
    if (dialog.open) return;
    this.pendingAttachments = [];
    const id = dialog.returnValue;
    if (!id) {
      if (document.activeElement === document.body) newTask.focus();
      return;
    }
    const card = dialog.closest(".wkb")?.querySelector(`[data-task-id="${CSS.escape(id)}"]`);
    const archived = this.tasks.some(task => task.id === id && task.status === "archived");
    const destination = card ?? (archived ? archiveButton : newTask);
    destination.focus();
  },

  get attachmentPaths() {
    return this.draft.attachments.join("\n");
  },
  set attachmentPaths(value) {
    this.draft.attachments = value.split("\n");
  },
  async openAttachmentBrowser(dialog, editor) {
    if (this.busy || dialog.open) return;
    try {
      const { createFileBrowserView } = await import("/components/modals/file-browser/file-browser-store.js");
      if (this.busy || dialog.open || !editor.open) return;
      const picker = createFileBrowserView("welcomeKanbanFilePicker", {
        embedded: true, rememberKey: "welcomeKanban.filePickerDirectory",
      });
      // Files' standalone selection flow normally filters for editable text.
      picker.isEditableFile = file => !picker.isRemote(picker.normalizePath(file.path));
      picker.closeOrRestorePicker = () => dialog.close();
      picker.resetOpenState({
        pickerMode: "text-open",
        confirmLabel: "Add selected files",
        onConfirm: ({ selectedFiles }) => this.addAttachmentPaths(selectedFiles.map(file => picker.normalizePath(file.path))),
      });
      dialog.showModal();
      this.attachmentBrowserOpen = true;
      dialog.addEventListener("close", () => {
        this.attachmentBrowserOpen = false;
        picker.destroy();
      }, { once: true });
      await picker.loadOpeningPath(this.options.workdir || "/a0/usr/workdir");
    } catch (error) {
      toastFrontendError(error.message, title);
    }
  },
  addAttachmentPaths(selectedPaths) {
    if (!selectedPaths.every(validAttachmentPath)) {
      toastFrontendError("Use an absolute Agent Zero file path for each attachment.", title);
      return false;
    }
    const paths = [...new Set([...this.draft.attachments.filter(path => path.trim()), ...selectedPaths])];
    if (paths.length + this.pendingAttachments.length > maxAttachments) {
      toastFrontendError(`A card can have up to ${maxAttachments} attachments.`, title);
      return false;
    }
    this.draft.attachments = paths;
    return true;
  },
  addAttachments(input) {
    const files = Array.from(input.files);
    input.value = "";
    if (!files.length || this.busy) return;
    if (this.draft.attachments.filter(path => path.trim()).length + this.pendingAttachments.length + files.length > maxAttachments) {
      toastFrontendError(`A card can have up to ${maxAttachments} attachments.`, title);
      return;
    }
    const batch = Array.from(crypto.getRandomValues(new Uint32Array(4)), value => value.toString(16).padStart(8, "0")).join("");
    this.pendingAttachments.push(...files.map((file, index) => ({file, name: `kanban-${batch}-${index}-${file.name}`})));
  },
  async saveAttachments() {
    const paths = [...new Set(this.draft.attachments.filter(path => path.trim()))];
    if (paths.length + this.pendingAttachments.length > maxAttachments) {
      throw new Error(`A card can have up to ${maxAttachments} attachments.`);
    }
    if (!paths.every(validAttachmentPath)) {
      throw new Error("Use an absolute Agent Zero file path for each attachment.");
    }
    if (!this.pendingAttachments.length) return paths;

    const limits = await fetchApi("/get_work_dir_files?limits=1");
    const limit = (await limits?.json().catch(() => null))?.limits?.max_file_bytes;
    if (!limits?.ok || !limit) throw new Error("Attachment size limits are unavailable.");
    const data = new FormData();
    for (const {file, name} of this.pendingAttachments) {
      if (file.size > limit) throw new Error(`${file.name} exceeds the attachment size limit.`);
      data.append("file", file, name);
    }
    const response = await fetchApi("/upload", {method: "POST", body: data});
    const receipt = await response?.json().catch(() => null);
    if (!response?.ok || receipt?.filenames?.length !== this.pendingAttachments.length) {
      throw new Error(receipt?.error || "Could not upload the task attachments.");
    }
    this.draft.attachments = [...paths, ...receipt.filenames.map(name => decodeURIComponent(chatAttachments.getServerFileUrl(name)))];
    this.pendingAttachments = [];
    return this.draft.attachments;
  },

  async write(action, task) {
    if (this.busy) return false;
    this.busy = true;
    this.announcement = "";
    try {
      const card = action === "save" ? { ...task, attachments: await this.saveAttachments() } : task;
      const result = await this.request({ action, task: card });
      const status = this.tasks.find(item => item.id === result.task.id)?.status;
      await this.animate(status === result.task.status ? [] : [result.task.id], () => {
        this.tasks = [...this.tasks.filter(item => item.id !== result.task.id), result.task]
          .sort((a, b) => b.priority - a.priority || b.created_at - a.created_at || a.id.localeCompare(b.id));
        this.activeLane = this.listFor(result.task.status)?.id || this.activeLane;
        if (result.task.status !== "archived") this.archive = false;
      });
      if (action === "move") {
        this.announcement = `${result.task.title} moved to ${this.statusLabel(result.task.status)}.`;
      }
      return result.task;
    } catch (error) {
      toastFrontendError(error.message, title);
      if (action === "save") this.saveError = error.message;
      if (error.status === 409) {
        this.busy = false;
        await this.load();
      }
      return false;
    } finally {
      this.busy = false;
    }
  },

  async saveDraftIfChanged() {
    const current = this.tasks.find(task => task.id === this.draft.id);
    if (!current) return false;
    const keys = ["title", "body", "assignee", "status", "priority", "profile"];
    if (!this.pendingAttachments.length && (current.attachments || []).join("\n") === this.attachmentPaths
        && keys.every(key => (current[key] ?? "") === this.draft[key])) return this.draft;
    const saved = await this.write("save", this.draft);
    if (saved) this.draft.revision = saved.revision;
    return saved;
  },
  async configure() {
    try {
      const { store } = await import("/components/plugins/plugin-settings-store.js");
      await store.openConfig("welcome_kanban", this.project);
      await this.load();
    } catch (error) {
      toastFrontendError(error.message, title);
    }
  },
  async openOrchestrator(dialog) {
    if (this.busy) return;
    if (dialog && !await this.saveDraftIfChanged()) return;
    this.busy = true;
    try {
      const { context_id, prompt } = await this.request({
        action: "orchestrator", id: dialog ? this.draft.id : null,
      });
      dialog?.close();
      await globalThis.Alpine.store("chats").selectChat(context_id);
      if (prompt) {
        const composer = globalThis.Alpine.store("chatInput");
        if (!composer.message.includes(prompt)) {
          composer.message = [composer.message, prompt].filter(Boolean).join("\n\n");
        }
        composer.focus();
      }
    } catch (error) {
      this.saveError = error.message;
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },
  async copyBrief() {
    try {
      if (!await this.saveDraftIfChanged()) return;
      const { markdown } = await this.request({ action: "brief", id: this.draft.id });
      await navigator.clipboard.writeText(markdown);
      toastFrontendSuccess("Markdown brief copied", title);
    } catch (error) {
      toastFrontendError(error.message, title);
    }
  },
  get job() {
    return this.jobs[this.draft.id];
  },
  get canRunWorker() {
    return this.options.enable_worker_runs && this.draft.id &&
      !["archived", "done"].includes(this.draft.status) &&
      !this.job?.next_run && !["running", "disabled"].includes(this.job?.state);
  },
  jobLabel(job) {
    if (job?.state === "scheduled") return `Scheduled · ${new Date(job.next_run).toLocaleString()}`;
    return { running: "Worker running", finished: "Worker finished", error: "Worker failed",
      disabled: "Worker disabled" }[job?.state] || "";
  },
  async workerAction(action) {
    if (this.busy) return;
    const time = new Date(this.scheduledTime);
    if (action === "schedule" && !(time.getTime() > Date.now())) {
      this.saveError = "Choose a future date and time.";
      return;
    }
    if (action !== "cancel_schedule" && !await this.saveDraftIfChanged()) return;
    this.busy = true;
    this.saveError = "";
    try {
      const { task, jobs } = await this.request({
        action, task: { id: this.draft.id, revision: this.draft.revision },
        when: action === "schedule" ? time.toISOString() : undefined,
      });
      this.tasks = this.tasks.map(item => item.id === task.id ? task : item);
      this.draft.revision = task.revision;
      this.jobs = jobs;
      this.scheduledTime = "";
    } catch (error) {
      this.saveError = error.message;
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },

  startDrag(event, task) {
    if (this.busy) {
      event.preventDefault();
      return;
    }
    this.dragId = task.id;
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", task.id);
  },
  startListPointer(event, lane, row) {
    if (!event.isPrimary || event.button !== 0 || listPointer || this.busy || this.archive || this.lists.length < 2) return;
    const grip = event.currentTarget;
    grip.setPointerCapture(event.pointerId);
    event.preventDefault();
    listPointer = {
      grip, row, laneId: lane.id, pointerId: event.pointerId,
      x: event.clientX, y: event.clientY, frame: null,
    };
    this.listTooltipPoint = { x: event.clientX, y: event.clientY };
    this.setListTooltips(row, false);
  },
  listDropTarget(row, x, y) {
    if (this.busy || this.archive) return null;
    const hit = document.elementFromPoint(x, y);
    if (!row.contains(hit)) return null;
    const source = this.lists.findIndex(item => item.id === this.dragListId);
    let target = hit.closest(".wkb-lane");
    if (!target) {
      let distance = Infinity;
      for (const lane of row.querySelectorAll(":scope > .wkb-lane")) {
        const rect = lane.getBoundingClientRect();
        const delta = Math.abs(x - (rect.left + rect.width / 2));
        if (delta < distance) {
          target = lane;
          distance = delta;
        }
      }
    }
    const position = this.lists.findIndex(item => item.id === target?.dataset.lane);
    return source < 0 || position < 0 || position === source
      ? null
      : { id: target.dataset.lane, before: position < source, position };
  },
  moveListPointer(event) {
    if (!listPointer || event.pointerId !== listPointer.pointerId) return;
    const { clientX: x, clientY: y } = event;
    const pointer = listPointer;
    if (!this.dragListId) {
      if (Math.hypot(x - pointer.x, y - pointer.y) < 4) return;
      this.dragListId = pointer.laneId;
    }
    pointer.x = x;
    pointer.y = y;
    this.listTooltipPoint = { x, y };
    if (pointer.frame === null) this.paintListPointer(pointer);
  },
  paintListPointer(pointer) {
    const { row, x, y } = pointer;
    const rect = row.getBoundingClientRect();
    if (x >= rect.left && x <= rect.right && y >= rect.top && y <= rect.bottom) {
      if (x < rect.left + 28) row.scrollLeft -= 10;
      else if (x > rect.right - 28) row.scrollLeft += 10;
    }
    const target = this.listDropTarget(row, x, y);
    if (this.listDrop?.id !== target?.id || this.listDrop?.position !== target?.position) this.listDrop = target;
    pointer.frame = requestAnimationFrame(() => this.paintListPointer(pointer));
  },
  endListPointer(event, drop = false) {
    const pointer = listPointer;
    if (!pointer || (event && event.pointerId !== pointer.pointerId)) return;
    const target = drop && this.dragListId && this.listDropTarget(pointer.row, event.clientX, event.clientY);
    if (drop) this.listTooltipPoint = { x: event.clientX, y: event.clientY };
    listPointer = null;
    if (pointer.frame !== null) cancelAnimationFrame(pointer.frame);
    if (pointer.grip.hasPointerCapture(pointer.pointerId)) {
      pointer.grip.releasePointerCapture(pointer.pointerId);
    }
    this.clearDrag();
    if (target) void this.moveList(pointer.laneId, target.position);
  },
  resumeListTooltips(event, row) {
    if (!this.listTooltipPoint || listPointer) return;
    const { x, y } = this.listTooltipPoint;
    if (Math.abs(event.clientX - x) < 2 && Math.abs(event.clientY - y) < 2) return;
    this.listTooltipPoint = null;
    this.setListTooltips(row, true);
    const grip = document.elementFromPoint(event.clientX, event.clientY)?.closest(".wkb-list-grip");
    if (grip && row?.contains(grip)) globalThis.bootstrap?.Tooltip?.getInstance(grip)?.show();
  },
  setListTooltips(row, enabled) {
    for (const grip of row?.querySelectorAll(".wkb-list-grip") ?? []) {
      const tooltip = globalThis.bootstrap?.Tooltip?.getInstance(grip);
      if (!tooltip) continue;
      tooltip.hide();
      if (enabled) tooltip.enable();
      else tooltip.disable();
    }
  },
  async moveList(id, position) {
    this.busy = true;
    this.announcement = "";
    try {
      const result = await this.request({ action: "save_list", list: { id, position } });
      await this.animate(this.lists.map(lane => lane.id), () => this.setLists(result.lists));
      const moved = result.lists.find(lane => lane.id === id);
      this.announcement = `Moved ${moved.label} to position ${position + 1}.`;
    } catch (error) {
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },
  // Names the given cards or lists for a View Transition, so they glide to where the update puts them.
  async animate(ids, update) {
    const { document, Alpine, matchMedia } = globalThis;
    if (!ids.length || !document?.startViewTransition || matchMedia?.("(prefers-reduced-motion: reduce)").matches) {
      return update();
    }
    this.moving = ids;
    await Alpine.nextTick();
    const transition = document.startViewTransition(() => {
      update();
      return Alpine.nextTick();
    });
    const settle = () => { this.moving = []; };
    transition.finished.then(settle, settle);
    return transition.updateCallbackDone;
  },
  canDrop(lane) {
    if (!this.dragId || this.busy) return false;
    const task = this.tasks.find(task => task.id === this.dragId);
    return task && !lane.statuses.includes(task.status);
  },
  dragOver(event, lane) {
    if (!this.canDrop(lane)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "move";
    this.dropLane = lane.id;
  },
  leaveLane(event, id) {
    if (event.currentTarget.contains(event.relatedTarget)) return;
    if (this.dropLane === id) this.dropLane = null;
  },
  clearDrag() {
    this.dragId = null;
    this.dropLane = null;
    this.dragListId = null;
    this.listDrop = null;
  },
  drop(event, lane) {
    if (!this.canDrop(lane)) return;
    event.preventDefault();
    const task = this.tasks.find(item => item.id === this.dragId);
    this.clearDrag();
    void this.write("move", { id: task.id, revision: task.revision, status: lane.id });
  },

  async importBoard(input) {
    const file = input.files[0];
    input.value = "";
    if (!file || this.busy) return;
    this.busy = true;
    try {
      const data = new FormData();
      data.append("board", file);
      const { imported, skipped } = await this.request(data);
      toastFrontendSuccess(`${imported} imported · ${skipped} already on the board`, title);
    } catch (error) {
      toastFrontendError(error.message, title);
      return;
    } finally {
      this.busy = false;
    }
    await this.load();
  },

  async exportBoard(action = "export") {
    if (this.busy) return;
    this.busy = true;
    try {
      const url = URL.createObjectURL(await this.request({ action }));
      const link = document.createElement("a");
      link.href = url;
      link.download = action === "markdown" ? "kanban.md" : "welcome-kanban.tar.gz";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) {
      toastFrontendError(error.message, title);
    } finally {
      this.busy = false;
    }
  },
});
